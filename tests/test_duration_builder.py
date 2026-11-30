"""Offline unit tests for Phase 2 schemas, spec validation, and generic builder."""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from codeforge.config import Settings
from codeforge.factory import (
    analyze_feature_tests,
    build_task,
    load_task_spec,
    render_instruction_md,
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


def test_rebuild_twice_is_byte_identical(tmp_path: Path) -> None:
    out_a = tmp_path / "run_a" / "duration"
    out_b = tmp_path / "run_b" / "duration"
    spec_dir = PROJECT_ROOT / "specs" / "duration"

    res_a = build_task(spec_dir, out_a)
    res_b = build_task(spec_dir, out_b)

    assert res_a.validation == res_b.validation
    tree_a = _sha256_tree(out_a)
    tree_b = _sha256_tree(out_b)
    assert tree_a == tree_b


def test_duration_spec_validation_instruction_parity_and_isolation(tmp_path: Path) -> None:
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
