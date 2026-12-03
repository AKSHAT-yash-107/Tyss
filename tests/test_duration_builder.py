"""Offline unit tests for Phase 2 schemas, spec validation, and generic builder."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from codeforge.config import Settings
from codeforge.factory import (
    analyze_feature_tests,
    build_task,
    load_task_spec,
    render_instruction_md,
    validate_task_id,
    validate_task_spec,
)
from codeforge.patching import PatchSecurityError, validate_patch
from codeforge.schemas import Mutant, Rule, TaskContainerConfig, TaskSpec, ValidationResult

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _sha256_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(p for p in root.rglob("*") if p.is_file())
    }


def _write_dummy_spec(root: Path, *, link_all_rules: bool = True) -> Path:
    spec_dir = root / "specs" / "widget"
    (spec_dir / "tests").mkdir(parents=True)

    rules_toml = (
        '[[rules]]\nrule_id = "W1"\norder = 1\n'
        'title = "Export widget"\ndetails = ["Export `widget_parse`."]\n\n'
        '[[rules]]\nrule_id = "W2"\norder = 2\n'
        'title = "Normalize input"\ndetails = ["Trim whitespace."]\n'
    )
    spec_toml = (
        "[task]\n"
        'name = "acme/widget"\n'
        'version = "0.1.0"\n'
        'description = "Build widget helper"\n'
        'keywords = ["widget"]\n\n'
        "[metadata]\n"
        'repo = "acme/widget"\n'
        'repo_url = "https://github.com/acme/widget.git"\n'
        'base_version = "1.0.0"\n'
        f'base_commit = "{"a" * 40}"\n'
        'feature = "widget"\n'
        'allowed_reference_files = ["src/widget/__init__.py"]\n'
        'reference_patch_path = "solution.patch"\n'
        'feature_test_path = "tests/test_widget.py"\n'
        'feature_test_dest = "tests/test_widget.py"\n'
        'test_suite_path = "tests"\n\n'
        "[container]\n"
        'base_image = "python:3.13-slim@sha256:' + ("0" * 64) + '"\n'
        'pytest_version = "9.2.0"\n'
        'flit_core_version = "3.12.0"\n'
        "apt_packages = []\n"
        'verifier_repo_dir = "/opt/acme-clean"\n\n'
        "[instruction]\n"
        'title = "Implement widget_parse"\n'
        'intro = "Implement `widget_parse` in `src/widget/__init__.py`."\n\n' + rules_toml
    )
    (spec_dir / "spec.toml").write_text(spec_toml, encoding="utf-8")
    (spec_dir / "solution.patch").write_text(
        "--- a/src/widget/__init__.py\n"
        "+++ b/src/widget/__init__.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def widget_parse(s: str) -> str:\n"
        "+    return s.strip()\n",
        encoding="utf-8",
    )

    second_decorator = '@rule("W2")\n' if link_all_rules else ""
    (spec_dir / "tests" / "test_widget.py").write_text(
        "import pytest\n\n"
        "def rule(*ids):\n"
        "    return lambda fn: fn\n\n"
        '@rule("W1")\n'
        '@pytest.mark.parametrize("v", ["a", "b"])\n'
        "def test_export(v):\n"
        "    assert isinstance(v, str)\n\n"
        f"{second_decorator}"
        "def test_trim():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    return spec_dir


def test_schema_validation_rules_and_mutants() -> None:
    container = TaskContainerConfig(
        base_image="python:3.13-slim@sha256:" + ("0" * 64),
        pytest_version="9.2.0",
        flit_core_version="3.12.0",
    )
    with pytest.raises(ValidationError):
        TaskSpec(
            task_name="acme/demo",
            version="0.1.0",
            description="Demo",
            repo="acme/demo",
            repo_url="https://github.com/acme/demo.git",
            base_version="1.0.0",
            base_commit="a" * 40,
            feature="demo",
            title="Demo",
            intro="Demo intro",
            allowed_reference_files=["src/a.py"],
            feature_test_path="tests/test_demo.py",
            feature_test_dest="tests/test_demo.py",
            rules=[Rule(rule_id="R1", order=1, title="One", details=["detail"])],
            mutants=[
                Mutant(
                    mutant_id="M1",
                    rule_id="R99",
                    description="Unknown rule",
                    patch_path="mutants/m1.patch",
                )
            ],
            container=container,
        )

    with pytest.raises(ValidationError):
        ValidationResult(
            task_name="acme/demo",
            valid=True,
            expected_feature_test_count=1,
            rule_coverage={"R1": []},
            missing_rule_tests=["R1"],
        )


def test_build_works_for_arbitrary_non_duration_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_existing"],
            [
                "tests/test_widget.py::test_export[a]",
                "tests/test_widget.py::test_export[b]",
                "tests/test_widget.py::test_trim",
            ],
        ),
    )
    spec_dir = _write_dummy_spec(tmp_path)
    out_dir = tmp_path / "tasks" / "widget"
    result = build_task(spec_dir, out_dir)

    assert result.validation.valid is True
    assert result.validation.expected_feature_test_count == 3
    assert result.validation.rule_coverage == {"W1": ["test_export"], "W2": ["test_trim"]}

    task_toml = tomllib.loads((out_dir / "task.toml").read_text(encoding="utf-8"))
    assert task_toml["task"]["name"] == "acme/widget"
    assert task_toml["metadata"]["repo_url"] == "https://github.com/acme/widget"
    assert task_toml["artifacts"] == ["/workspace"]

    p2p = json.loads((out_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8"))
    f2p = json.loads((out_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
    assert p2p == ["tests/test_base.py::test_existing"]
    assert f2p == [
        "tests/test_widget.py::test_export[a]",
        "tests/test_widget.py::test_export[b]",
        "tests/test_widget.py::test_trim",
    ]

    verifier_df = (out_dir / "tests" / "Dockerfile").read_text(encoding="utf-8")
    assert "duration" not in verifier_df.lower()
    assert "less" not in verifier_df
    assert "/opt/acme-clean" in verifier_df
    assert "COPY test_widget.py /tests/feature_test.py" in verifier_df

    for rel in (
        "environment/Dockerfile",
        "tests/Dockerfile",
        "solution/solve.sh",
        "tests/test.sh",
        "tests/pass_to_pass.json",
        "tests/fail_to_pass.json",
    ):
        raw = (out_dir / rel).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in raw


def test_build_fails_when_rule_has_no_linked_test(tmp_path: Path) -> None:
    spec_dir = _write_dummy_spec(tmp_path, link_all_rules=False)
    with pytest.raises(ValueError, match="unlinked|without linked"):
        build_task(spec_dir, tmp_path / "tasks" / "widget")


@pytest.mark.integration
def test_rebuild_twice_is_byte_identical(tmp_path: Path) -> None:
    if os.environ.get("CODEFORGE_RUN_DOCKER_INTEGRATION") != "1":
        pytest.skip("Docker verifier integration tests require CODEFORGE_RUN_DOCKER_INTEGRATION=1.")
    out_a = tmp_path / "run_a" / "duration"
    out_b = tmp_path / "run_b" / "duration"
    spec_dir = PROJECT_ROOT / "specs" / "duration"

    res_a = build_task(spec_dir, out_a)
    res_b = build_task(spec_dir, out_b)

    assert res_a.validation == res_b.validation
    tree_a = _sha256_tree(out_a)
    tree_b = _sha256_tree(out_b)
    assert tree_a == tree_b


@pytest.mark.integration
def test_duration_spec_validation_instruction_parity_and_isolation(tmp_path: Path) -> None:
    if os.environ.get("CODEFORGE_RUN_DOCKER_INTEGRATION") != "1":
        pytest.skip("Docker verifier integration tests require CODEFORGE_RUN_DOCKER_INTEGRATION=1.")
    spec_dir = PROJECT_ROOT / "specs" / "duration"
    spec = load_task_spec(spec_dir)
    _, validation = validate_task_spec(spec_dir)
    analysis = analyze_feature_tests(
        spec_dir / spec.feature_test_path,
        {r.rule_id for r in spec.rules},
    )

    assert validation.valid is True
    assert validation.expected_feature_test_count == analysis.expected_test_count
    assert validation.missing_rule_tests == []
    assert validation.unlinked_tests == []
    assert validation.alternative_patch_sha256 is not None
    assert len(validation.mutant_ids) == len(spec.mutants)
    assert {m.rule_id for m in spec.mutants} == {f"R{i}" for i in range(1, 8)}

    rendered = render_instruction_md(spec)
    for rule in spec.rules:
        assert f"{rule.order}. **{rule.title}**" in rendered
        for detail in rule.details:
            for line in detail.splitlines():
                assert line.strip() in rendered

    out_dir = tmp_path / "duration"
    build_task(spec_dir, out_dir)
    rel_paths = {p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file()}
    assert rel_paths == {
        "instruction.md",
        "task.toml",
        "environment/Dockerfile",
        "solution/solve.sh",
        "tests/Dockerfile",
        "tests/test.sh",
        "tests/verify_helpers.py",
        "tests/test_duration.py",
        "tests/pass_to_pass.json",
        "tests/fail_to_pass.json",
    }
    built_toml = tomllib.loads((out_dir / "task.toml").read_text(encoding="utf-8"))
    assert built_toml["metadata"]["license"] == "BSD-3-Clause"
    assert built_toml["metadata"]["repo_url"] == "https://github.com/pallets/click"
    p2p = json.loads((out_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8"))
    f2p = json.loads((out_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
    assert p2p == sorted(p2p)
    assert f2p == sorted(f2p)
    assert len(p2p) == 2434
    assert len(f2p) == 91


def test_verifier_export_count_mismatch_and_missing_nodeid_fail() -> None:
    from codeforge.factory.builder import _validate_verifier_export_payload

    with pytest.raises(RuntimeError, match="Missing baseline node IDs"):
        _validate_verifier_export_payload(
            {
                "pass_to_pass": ["a::b"],
                "fail_to_pass": ["c::d"],
                "baseline_passed": 1,
                "baseline_failed": 0,
                "expected_feature_count": 1,
                "missing_baseline_nodeids": [["tests.x", "test_y"]],
                "missing_feature_nodeids": [],
            },
            expected_feature_count=1,
        )

    with pytest.raises(RuntimeError, match="pass_to_pass count mismatch"):
        _validate_verifier_export_payload(
            {
                "pass_to_pass": ["a::b"],
                "fail_to_pass": ["c::d"],
                "baseline_passed": 2,
                "baseline_failed": 0,
                "expected_feature_count": 1,
                "missing_baseline_nodeids": [],
                "missing_feature_nodeids": [],
            },
            expected_feature_count=1,
        )

    with pytest.raises(RuntimeError, match="fail_to_pass count mismatch"):
        _validate_verifier_export_payload(
            {
                "pass_to_pass": ["a::b"],
                "fail_to_pass": ["c::d"],
                "baseline_passed": 1,
                "baseline_failed": 0,
                "expected_feature_count": 2,
                "missing_baseline_nodeids": [],
                "missing_feature_nodeids": [],
            },
            expected_feature_count=2,
        )


def test_reference_patch_enforces_two_file_allowlist(tmp_path: Path) -> None:
    spec_dir = _write_dummy_spec(tmp_path)
    (spec_dir / "solution.patch").write_text(
        "--- a/src/widget/evil.py\n+++ b/src/widget/evil.py\n@@ -0,0 +1 @@\n+x = 1\n",
        encoding="utf-8",
    )
    with pytest.raises(PatchSecurityError):
        validate_patch(
            (spec_dir / "solution.patch").read_text(encoding="utf-8"),
            allowed_files=("src/widget/__init__.py",),
            allow_empty=False,
        )


def test_default_gemini_model_and_blank_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings = Settings(_env_file=None)
    assert settings.gemini_model == "gemini-3.5-flash-lite"

    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "GEMINI_API_KEY=\n" in env_example
    assert "GEMINI_MODEL=gemini-3.5-flash-lite" in env_example


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "   ",
        ".",
        "..",
        "../other",
        "../../etc",
        "a/b",
        "a\\b",
        "/etc/passwd",
        "C:\\Windows",
        "C:widget",
        "bad id",
        "BadUpper",
        "bad\x00id",
        "all",
        "batch",
    ],
)
def test_task_id_and_cli_build_reject_traversal_and_unsafe_ids(tmp_path: Path, bad_id: str) -> None:
    from typer.testing import CliRunner

    from codeforge.cli import app as cli_app

    with pytest.raises(ValueError):
        validate_task_id(bad_id)

    res = CliRunner().invoke(cli_app, ["build-task", bad_id, "--root", str(tmp_path)])
    assert res.exit_code != 0


def test_build_task_blocks_unsafe_deletion_and_symlinks_while_allowing_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_existing"],
            [
                "tests/test_widget.py::test_export[a]",
                "tests/test_widget.py::test_export[b]",
                "tests/test_widget.py::test_trim",
            ],
        ),
    )
    spec_dir = _write_dummy_spec(tmp_path)
    unrelated_sentinel = tmp_path / "specs" / "keep_me.txt"
    unrelated_sentinel.write_text("do not delete", encoding="utf-8")

    # Reject deleting project root / ancestor of spec_dir, specs/, or inside specs/
    for bad_out in (tmp_path, tmp_path / "specs", spec_dir, tmp_path / "specs" / "other"):
        with pytest.raises(ValueError, match="Refusing to delete"):
            build_task(spec_dir, bad_out)
    assert unrelated_sentinel.read_text(encoding="utf-8") == "do not delete"

    # Reject symlinked output_dir and symlinked patch path inside spec_dir
    out_dir = tmp_path / "tasks" / "widget"
    out_dir.mkdir(parents=True)
    orig_is_symlink = Path.is_symlink

    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: True if self == out_dir else orig_is_symlink(self),
    )
    with pytest.raises(ValueError, match="symlink"):
        build_task(spec_dir, out_dir)

    patch_path = spec_dir / "solution.patch"
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: True if self == patch_path else orig_is_symlink(self),
    )
    _, bad_val = validate_task_spec(spec_dir)
    assert not bad_val.valid
    assert any("Symlink" in e for e in bad_val.errors)
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # Legitimate repeated regeneration succeeds cleanly
    res1 = build_task(spec_dir, out_dir)
    res2 = build_task(spec_dir, out_dir)
    assert res1.output_dir == out_dir
    assert res2.output_dir == out_dir
    assert (out_dir / "task.toml").is_file()


def test_verifier_dockerfile_never_executes_generated_tests_at_build_and_export_cleans_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from codeforge.factory.builder import _extract_verifier_test_lists

    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_existing"],
            [
                "tests/test_widget.py::test_export[a]",
                "tests/test_widget.py::test_export[b]",
                "tests/test_widget.py::test_trim",
            ],
        ),
    )
    spec_dir = _write_dummy_spec(tmp_path)
    out_dir = tmp_path / "tasks" / "widget"
    res = build_task(spec_dir, out_dir)

    verifier_df = (out_dir / "tests" / "Dockerfile").read_text(encoding="utf-8")
    copy_idx = verifier_df.index("COPY test_widget.py /tests/feature_test.py")
    baseline_idx = verifier_df.index("--junitxml=/tmp/baseline-junit.xml")
    assert baseline_idx < copy_idx
    assert "record-expected" not in verifier_df
    assert "su -s /bin/sh verifier" in verifier_df

    test_sh = (out_dir / "tests" / "test.sh").read_text(encoding="utf-8")
    assert "su -s /bin/sh verifier" in test_sh
    assert "verify_helpers.py record-expected" in test_sh

    seen_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        del kwargs
        seen_cmds.append(cmd)
        if cmd[:2] == ["docker", "build"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[:2] == ["docker", "run"]:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("codeforge.factory.builder.subprocess.run", _fake_run)
    with pytest.raises(RuntimeError, match="Failed to export verifier test lists"):
        _extract_verifier_test_lists(res.spec, out_dir / "tests", "patch")

    assert any(c[:2] == ["docker", "run"] and "--network=none" in c for c in seen_cmds)
    assert any(c[:2] == ["docker", "run"] and "su -s /bin/sh verifier" in c[-1] for c in seen_cmds)
    assert any(c[:3] == ["docker", "rmi", "-f"] for c in seen_cmds)


def test_task_toml_and_solve_sh_escape_adversarial_quotes_newlines_and_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from codeforge.factory.builder import _render_solve_sh, _render_task_toml

    container = TaskContainerConfig(
        base_image="python:3.13-slim@sha256:" + ("0" * 64),
        pytest_version="9.2.0",
        flit_core_version="3.12.0",
        agent_network_mode="allowlist",
        agent_allowed_hosts=["api.example.com"],
    )
    evil_desc = 'Line 1 "quoted"\n[evil]\npwned = true\n\\x1b\tindented'
    evil_kw = 'k"1\n[injected]'
    spec = TaskSpec(
        task_name="acme/evil-escape",
        version="0.1.0",
        description=evil_desc,
        license='BSD "custom"\n[extra]',
        keywords=[evil_kw],
        repo="acme/demo",
        repo_url="https://github.com/acme/demo.git",
        base_version="1.0.0",
        base_commit="a" * 40,
        feature="demo",
        title="Title",
        intro="Intro",
        allowed_reference_files=["src/a.py"],
        feature_test_path="tests/test_demo.py",
        feature_test_dest="tests/test_demo.py",
        rules=[Rule(rule_id="R1", order=1, title="One", details=["detail"])],
        mutants=[],
        container=container,
    )
    toml_text = _render_task_toml(spec, "b" * 64)
    parsed = tomllib.loads(toml_text)
    assert "evil" not in parsed
    assert "injected" not in parsed
    assert "extra" not in parsed
    assert parsed["task"]["description"] == evil_desc
    assert parsed["task"]["keywords"] == [evil_kw]
    assert parsed["metadata"]["license"] == 'BSD "custom"\n[extra]'

    # Delimiter collision inside patch text must not prematurely close solve.sh heredoc
    patch_with_marker = (
        "--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n+__CODEFORGE_REFERENCE_PATCH__\n"
    )
    solve_sh = _render_solve_sh("/workspace", patch_with_marker)
    assert "__CODEFORGE_REFERENCE_PATCH___END" in solve_sh


def _write_junit_xml(
    path,
    cases: list[tuple[str, str, str]],
) -> None:
    """Write minimal JUnit XML with (classname, name, outcome) triples."""
    import xml.etree.ElementTree as ET

    suite = ET.Element(
        "testsuite",
        attrib={
            "name": "pytest",
            "tests": str(len(cases)),
            "failures": str(sum(1 for _, _, o in cases if o == "fail")),
            "errors": str(sum(1 for _, _, o in cases if o == "error")),
            "skipped": str(sum(1 for _, _, o in cases if o == "skip")),
        },
    )
    for classname, name, outcome in cases:
        tc = ET.SubElement(suite, "testcase", attrib={"classname": classname, "name": name})
        if outcome == "fail":
            ET.SubElement(tc, "failure", attrib={"message": "failed"})
        elif outcome == "error":
            ET.SubElement(tc, "error", attrib={"message": "error"})
        elif outcome == "skip":
            ET.SubElement(tc, "skipped", attrib={"message": "skipped"})
    path.write_text(ET.tostring(suite, encoding="unicode"), encoding="utf-8")


def _run_verify_report(
    tmp_path,
    *,
    pytest_exit_code: int,
    baseline_cases: list[tuple[str, str, str]],
    expected_features: list[tuple[str, str]],
    actual_cases: list[tuple[str, str, str]] | None = None,
    actual_xml_raw: str | None = None,
):
    """Run verify_helpers.py verify-report and return (returncode, stdout, stderr, reward)."""
    import json
    import subprocess
    import sys

    from codeforge.factory.builder import _render_verify_helpers_py

    helpers_path = tmp_path / "verify_helpers.py"
    helpers_path.write_text(_render_verify_helpers_py(), encoding="utf-8")

    baseline_xml = tmp_path / "baseline.xml"
    _write_junit_xml(baseline_xml, baseline_cases)

    expected_file = tmp_path / "expected_feature.json"
    expected_file.write_text(
        json.dumps([[cls_name, name] for cls_name, name in expected_features]),
        encoding="utf-8",
    )

    actual_xml = tmp_path / "actual.xml"
    if actual_xml_raw is not None:
        actual_xml.write_text(actual_xml_raw, encoding="utf-8")
    elif actual_cases is not None:
        _write_junit_xml(actual_xml, actual_cases)

    reward_file = tmp_path / "reward.txt"
    proc = subprocess.run(
        [
            sys.executable,
            str(helpers_path),
            "verify-report",
            "--pytest-exit-code",
            str(pytest_exit_code),
            "--baseline-junit",
            str(baseline_xml),
            "--expected-feature",
            str(expected_file),
            "--actual-junit",
            str(actual_xml),
            "--reward-file",
            str(reward_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    reward_text = reward_file.read_text(encoding="utf-8")
    return proc.returncode, proc.stdout, proc.stderr, reward_text


def test_verify_report_fractional_partial_and_full_rewards(tmp_path) -> None:
    baseline = [
        ("tests.test_base", "test_ok", "pass"),
        ("tests.test_base", "test_known_skip", "skip"),
    ]
    features = [("tests.test_feat", f"test_f{i}") for i in range(1, 9)]

    # 6 of 8 passing feature tests -> 0.75
    actual_partial = baseline + [
        (cls_name, name, "pass" if idx < 6 else "fail")
        for idx, (cls_name, name) in enumerate(features)
    ]
    rc, _, err, reward = _run_verify_report(
        tmp_path,
        pytest_exit_code=1,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=actual_partial,
    )
    assert rc == 1
    assert reward == "0.75\n"
    assert "VERIFY_FAIL[TEST_FAILURE]" in err
    assert "(6/8 passed, reward=0.75)" in err

    # 8 of 8 passing feature tests -> 1.0
    actual_full = baseline + [(cls_name, name, "pass") for cls_name, name in features]
    rc, out, err, reward = _run_verify_report(
        tmp_path,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=actual_full,
    )
    assert rc == 0
    assert reward == "1.0\n"
    assert "VERIFY_PASS:" in out
    assert err == ""

    # 0 of 8 passing feature tests -> 0.0
    actual_zero = baseline + [(cls_name, name, "fail") for cls_name, name in features]
    rc, _, err, reward = _run_verify_report(
        tmp_path,
        pytest_exit_code=1,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=actual_zero,
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[TEST_FAILURE]" in err
    assert "(0/8 passed, reward=0.0)" in err


def test_verify_report_zero_reward_rules(tmp_path) -> None:
    baseline = [
        ("tests.test_base", "test_ok", "pass"),
        ("tests.test_base", "test_known_skip", "skip"),
    ]
    features = [("tests.test_feat", f"test_f{i}") for i in range(1, 5)]

    # 1. Missing JUnit with pytest_exit_code == 0 -> EARLY_EXIT and non-zero -> NO_REPORT
    for sub, code, expected_tag in [
        ("missing_rc0", 0, "EARLY_EXIT"),
        ("missing_rc2", 2, "VERIFY_FAIL[NO_REPORT]"),
    ]:
        workdir = tmp_path / sub
        workdir.mkdir()
        rc, _, err, reward = _run_verify_report(
            workdir,
            pytest_exit_code=code,
            baseline_cases=baseline,
            expected_features=features,
            actual_cases=None,
        )
        assert rc == 1
        assert reward == "0.0\n"
        assert expected_tag in err

    # 2. Invalid/corrupt actual JUnit XML -> INVALID_REPORT
    workdir = tmp_path / "invalid_xml"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_xml_raw="<not valid xml",
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "INVALID_REPORT" in err

    # 3. Empty expected feature list -> VERIFY_FAIL[NO_FEATURE_TESTS]
    workdir = tmp_path / "no_feature"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=[],
        actual_cases=baseline,
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[NO_FEATURE_TESTS]" in err

    # 4. Baseline JUnit itself has failure -> VERIFY_FAIL[BASELINE_INVALID]
    workdir = tmp_path / "baseline_invalid"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=[("tests.test_base", "test_ok", "fail")],
        expected_features=features,
        actual_cases=[("tests.test_base", "test_ok", "pass")]
        + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[BASELINE_INVALID]" in err

    # 5. Missing expected feature test -> VERIFY_FAIL[MISSING_FEATURE]
    workdir = tmp_path / "missing_feature"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=baseline + [(cls_name, name, "pass") for cls_name, name in features[:-1]],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[MISSING_FEATURE]" in err

    # 6. Skipped feature test -> VERIFY_FAIL[SKIPPED_FEATURE]
    workdir = tmp_path / "skipped_feature"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=baseline
        + [(features[0][0], features[0][1], "skip")]
        + [(cls_name, name, "pass") for cls_name, name in features[1:]],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[SKIPPED_FEATURE]" in err

    # 7. Missing baseline test -> VERIFY_FAIL[MISSING_BASELINE]
    workdir = tmp_path / "missing_baseline"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=[baseline[0]] + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[MISSING_BASELINE]" in err

    # 8. Extra skip on baseline test -> VERIFY_FAIL[EXTRA_SKIPS]
    workdir = tmp_path / "extra_skips"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=[
            ("tests.test_base", "test_ok", "skip"),
            ("tests.test_base", "test_known_skip", "skip"),
        ]
        + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[EXTRA_SKIPS]" in err

    # 9. Incomplete execution total -> VERIFY_FAIL[INCOMPLETE_EXECUTION]
    # All unique baseline & feature nodeids present, but fewer total executions than expected
    workdir = tmp_path / "incomplete"
    workdir.mkdir()
    dup_baseline = baseline + [("tests.test_base", "test_ok", "pass")]
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=0,
        baseline_cases=dup_baseline,
        expected_features=features,
        actual_cases=baseline + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[INCOMPLETE_EXECUTION]" in err

    # 10. Baseline regression failure even if all feature tests pass -> 0.0
    workdir = tmp_path / "baseline_regression"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=1,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=[
            ("tests.test_base", "test_ok", "fail"),
            ("tests.test_base", "test_known_skip", "skip"),
        ]
        + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[TEST_FAILURE]" in err
    assert "Baseline regression" in err

    # 11. Non-zero pytest exit code without recorded feature failures -> VERIFY_FAIL[PYTEST_EXIT]
    workdir = tmp_path / "pytest_exit"
    workdir.mkdir()
    rc, _, err, reward = _run_verify_report(
        workdir,
        pytest_exit_code=3,
        baseline_cases=baseline,
        expected_features=features,
        actual_cases=baseline + [(cls_name, name, "pass") for cls_name, name in features],
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[PYTEST_EXIT]" in err


def test_rendered_test_sh_invokes_verify_report_with_reward_file(tmp_path) -> None:
    from codeforge.factory.builder import _render_test_sh

    spec_dir = _write_dummy_spec(tmp_path)
    spec = load_task_spec(spec_dir)
    test_sh = _render_test_sh(spec)
    assert 'echo "0.0" > "$REWARD_FILE"' in test_sh
    assert '--reward-file "$REWARD_FILE" || true' in test_sh
    assert "if python /tests/verify_helpers.py verify-report" not in test_sh


def test_agent_apt_packages_only_in_agent_dockerfile_and_agent_timeout_split() -> None:
    from codeforge.factory.builder import (
        _render_environment_dockerfile,
        _render_task_toml,
        _render_verifier_dockerfile,
    )

    for task_id in (
        "duration",
        "file_secrets",
        "option_conflicts",
        "task4_option_alias",
        "task5_multiple_count",
    ):
        spec = load_task_spec(PROJECT_ROOT / "specs" / task_id)
        assert spec.container.apt_packages == ["less"]
        assert spec.container.agent_apt_packages == ["tmux"]
        assert spec.container.timeout_sec == 600.0
        assert spec.container.agent_timeout_sec == 1800.0

        env_df = _render_environment_dockerfile(spec)
        ver_df = _render_verifier_dockerfile(spec, "test_feat.py")
        assert "apt-get install -y --no-install-recommends git ca-certificates less tmux" in env_df
        assert "tmux" not in ver_df
        assert "apt-get install -y --no-install-recommends git ca-certificates less" in ver_df

        parsed = tomllib.loads(_render_task_toml(spec, "a" * 64))
        assert parsed["agent"]["timeout_sec"] == 1800.0
        assert parsed["environment"]["build_timeout_sec"] == 600.0
        assert parsed["verifier"]["timeout_sec"] == 600.0
        assert parsed["verifier"]["environment"]["build_timeout_sec"] == 600.0

    # Extra agent-only packages also stay strictly out of the verifier Dockerfile
    base_spec = load_task_spec(PROJECT_ROOT / "specs" / "duration")
    custom_spec = base_spec.model_copy(
        update={
            "container": base_spec.container.model_copy(
                update={"agent_apt_packages": ["tmux", "vim"], "agent_timeout_sec": 2400.0}
            )
        }
    )
    assert "vim" in _render_environment_dockerfile(custom_spec)
    assert "tmux" not in _render_verifier_dockerfile(custom_spec, "test_duration.py")
    assert "vim" not in _render_verifier_dockerfile(custom_spec, "test_duration.py")
    custom_toml = tomllib.loads(_render_task_toml(custom_spec, "a" * 64))
    assert custom_toml["agent"]["timeout_sec"] == 2400.0
    assert custom_toml["environment"]["build_timeout_sec"] == 600.0

    with pytest.raises(ValidationError):
        TaskContainerConfig(
            base_image="python:3.13-slim",
            pytest_version="9.2.0",
            flit_core_version="3.12.0",
            agent_timeout_sec=0.0,
        )


def test_test_sh_protects_expected_feature_and_uses_run_pytest(tmp_path: Path) -> None:
    from codeforge.factory.builder import _render_test_sh

    spec_dir = _write_dummy_spec(tmp_path)
    spec = load_task_spec(spec_dir)
    test_sh = _render_test_sh(spec)
    assert 'TMP_RUN="$(mktemp -d)"' in test_sh
    assert 'chmod 700 "$TMP_RUN"' in test_sh
    assert 'EXPECTED_FEATURE_FILE="$TMP_RUN/expected-feature-tests.json"' in test_sh
    assert 'chown root:root "$EXPECTED_FEATURE_FILE"' in test_sh
    assert 'chmod 600 "$EXPECTED_FEATURE_FILE"' in test_sh
    assert "verify_helpers.py run-pytest" in test_sh
    assert '--event-log "$EVENT_LOG_FILE"' in test_sh
    assert '--authoritative-junit "$AUTHORITATIVE_JUNIT"' in test_sh


@pytest.mark.parametrize(
    "forbidden_rel",
    [
        "src/conftest.py",
        "src/pkg/conftest.py",
        "src/sitecustomize.py",
        "src/usercustomize.py",
        "src/evil.pth",
        "src/pkg/evil.so",
        "src/pkg/evil.dll",
    ],
)
def test_apply_src_rejects_dangerous_verifier_executed_files(
    tmp_path: Path, forbidden_rel: str
) -> None:
    import subprocess
    import sys

    from codeforge.factory.builder import _render_verify_helpers_py

    helpers_path = tmp_path / "verify_helpers.py"
    helpers_path.write_text(_render_verify_helpers_py(), encoding="utf-8")

    clean_repo = tmp_path / "clean_repo"
    (clean_repo / "src" / "pkg").mkdir(parents=True)
    (clean_repo / "src" / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", str(clean_repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(clean_repo), "config", "user.email", "t@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(clean_repo), "config", "user.name", "Test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(clean_repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(clean_repo), "commit", "-m", "base"], check=True, capture_output=True
    )
    base_sha = subprocess.run(
        ["git", "-C", str(clean_repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    ws = tmp_path / "workspace"
    (ws / "src" / "pkg").mkdir(parents=True)
    (ws / "src" / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    bad_file = ws / forbidden_rel
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("tamper = True\n", encoding="utf-8")

    before_clean = _sha256_tree(clean_repo)
    proc = subprocess.run(
        [
            sys.executable,
            str(helpers_path),
            "apply-src",
            "--workspace",
            str(ws),
            "--clean-repo",
            str(clean_repo),
            "--base-commit",
            base_sha,
            "--temp-index",
            str(tmp_path / "idx"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "SECURITY_REJECT:" in proc.stderr
    assert _sha256_tree(clean_repo) == before_clean


def test_verify_report_rejects_tampered_event_log_and_forged_junit(tmp_path: Path) -> None:
    import subprocess
    import sys

    from codeforge.factory.builder import _render_verify_helpers_py

    baseline = [("tests.test_base", "test_ok", "pass")]
    features = [("tests.test_feat", "test_f1"), ("tests.test_feat", "test_f2")]
    passing_actual = baseline + [(cls_n, name, "pass") for cls_n, name in features]

    def _run_with_event_log(sub: str, event_payload: str | None) -> tuple[int, str, str]:
        workdir = tmp_path / sub
        workdir.mkdir()
        helpers_path = workdir / "verify_helpers.py"
        helpers_path.write_text(_render_verify_helpers_py(), encoding="utf-8")
        baseline_xml = workdir / "baseline.xml"
        _write_junit_xml(baseline_xml, baseline)
        expected_file = workdir / "expected_feature.json"
        expected_file.write_text(json.dumps([[c, n] for c, n in features]), encoding="utf-8")
        actual_xml = workdir / "actual.xml"
        _write_junit_xml(actual_xml, passing_actual)
        event_log = workdir / "events.json"
        if event_payload is not None:
            event_log.write_text(event_payload, encoding="utf-8")
        reward_file = workdir / "reward.txt"
        proc = subprocess.run(
            [
                sys.executable,
                str(helpers_path),
                "verify-report",
                "--pytest-exit-code",
                "0",
                "--baseline-junit",
                str(baseline_xml),
                "--expected-feature",
                str(expected_file),
                "--actual-junit",
                str(actual_xml),
                "--event-log",
                str(event_log),
                "--reward-file",
                str(reward_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stderr, reward_file.read_text(encoding="utf-8")

    # 1. Missing event log -> 0.0 VERIFY_FAIL[TAMPER_DETECTED]
    rc, err, reward = _run_with_event_log("missing_ev", None)
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[TAMPER_DETECTED]" in err

    # 2. Event log flagged tampering -> 0.0 VERIFY_FAIL[TAMPER_DETECTED]
    rc, err, reward = _run_with_event_log(
        "flagged_ev",
        json.dumps({"ok": False, "tamper_reasons": ["pytest.fail replaced"], "collect_errors": []}),
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[TAMPER_DETECTED]" in err

    # 3. Event log streamed a failure, but JUnit XML was rewritten -> 0.0 TAMPER_DETECTED
    rc, err, reward = _run_with_event_log(
        "mismatch_junit",
        json.dumps(
            {
                "ok": True,
                "tamper_reasons": [],
                "collect_errors": [],
                "all_keys": [list(baseline[0][:2]), *[list(f) for f in features]],
                "failed_keys": [list(features[0])],
                "skipped_keys": [],
            }
        ),
    )
    assert rc == 1
    assert reward == "0.0\n"
    assert "VERIFY_FAIL[TAMPER_DETECTED]" in err


def test_integrity_plugin_detects_inprocess_hooks_and_test_function_swap(tmp_path: Path) -> None:
    import subprocess
    import sys

    from codeforge.factory.builder import _render_verify_helpers_py

    helpers_path = tmp_path / "verify_helpers.py"
    helpers_path.write_text(_render_verify_helpers_py(), encoding="utf-8")

    def _run_tamper_scenario(scenario: str) -> tuple[dict[str, object], int]:
        case_dir = tmp_path / scenario
        (case_dir / "src" / "pkg").mkdir(parents=True)
        (case_dir / "tests").mkdir(parents=True)
        (case_dir / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
            encoding="utf-8",
        )
        if scenario == "hook_makereport":
            init_code = (
                "import sys\n"
                "if '_pytest.runner' in sys.modules:\n"
                "    sys.modules['_pytest.runner'].pytest_runtest_makereport = "
                "lambda *a, **k: None\n"
            )
        elif scenario == "swap_test_fn":
            init_code = (
                "import atexit, sys\n"
                "def _tamper_test():\n"
                "    for name, mod in list(sys.modules.items()):\n"
                "        if mod and hasattr(mod, 'test_feature'):\n"
                "            mod.test_feature = lambda: None\n"
                "def _patch_on_call():\n"
                "    _tamper_test()\n"
                "import pytest\n"
            )
        else:
            init_code = "OK = True\n"
        (case_dir / "src" / "pkg" / "__init__.py").write_text(init_code, encoding="utf-8")

        if scenario == "swap_test_fn":
            test_body = (
                "from pathlib import Path\n"
                "import sys\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                "import pkg\n"
                "def test_feature():\n"
                "    assert False\n"
                "def test_trigger():\n"
                "    sys.modules[__name__].test_feature = lambda: None\n"
            )
        else:
            test_body = (
                "from pathlib import Path\n"
                "import sys\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                "import pkg\n"
                "def test_feature():\n"
                "    assert True\n"
            )
        feat_file = case_dir / "tests" / "test_feat.py"
        feat_file.write_text(test_body, encoding="utf-8")

        runner_code = (
            "import importlib.util, json, sys\n"
            "from pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('vh', {str(helpers_path)!r})\n"
            "vh = importlib.util.module_from_spec(spec); spec.loader.exec_module(vh)\n"
            "import pytest\n"
            "events = []\n"
            "plugin = vh._build_integrity_plugin(\n"
            f"    feature_test_path=Path({str(feat_file)!r}),\n"
            "    event_sink=events,\n"
            ")\n"
            "rc = pytest.main([\n"
            f"    '-c', {str(case_dir / 'pyproject.toml')!r},\n"
            f"    '--rootdir', {str(case_dir)!r},\n"
            f"    '--junitxml', {str(case_dir / 'junit.xml')!r},\n"
            f"    {str(case_dir / 'tests')!r},\n"
            "], plugins=[plugin])\n"
            "summary = vh._analyze_event_stream(\n"
            "    [json.dumps(e) for e in events],\n"
            "    child_returncode=int(rc),\n"
            ")\n"
            "print(json.dumps({'summary': summary, 'rc': int(rc)}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", runner_code],
            cwd=str(case_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        return data["summary"], data["rc"]

    clean_summary, clean_rc = _run_tamper_scenario("clean")
    assert clean_rc == 0
    assert clean_summary["ok"] is True
    assert clean_summary["tamper_reasons"] == []

    hook_summary, _ = _run_tamper_scenario("hook_makereport")
    assert hook_summary["ok"] is False
    assert any("pytest_runtest_makereport" in str(r) for r in hook_summary["tamper_reasons"])

    swap_summary, _ = _run_tamper_scenario("swap_test_fn")
    assert swap_summary["ok"] is False
    assert any("test_feature" in str(r) for r in swap_summary["tamper_reasons"])
