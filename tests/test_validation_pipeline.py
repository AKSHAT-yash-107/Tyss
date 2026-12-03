"""Offline unit tests for `codeforge validate`, redaction, and failure modes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from codeforge.cli import app as cli_app
from codeforge.factory import load_task_spec
from codeforge.sandbox.docker_harness import (
    collect_base_repo_symbols,
    collect_forbidden_leak_signatures,
    extract_added_python_definitions,
    run_command_with_timeout,
    scan_python_source_for_leaks,
)
from codeforge.sandbox.redaction import redact_text, redact_value
from codeforge.sandbox.validator import _check_trial_set_consistency, validate_task


def _write_dummy_spec(root: Path, *, name: str = "widget", link_all_rules: bool = True) -> Path:
    spec_dir = root / "specs" / name
    (spec_dir / "tests").mkdir(parents=True)
    second_decorator = '@rule("W2")\n' if link_all_rules else ""
    full_name = "acme/widget" if name == "widget" else f"codeforge/{name}"
    spec_toml = (
        f'[task]\nname = "{full_name}"\nversion = "0.1.0"\n'
        'description = "Build widget helper"\nkeywords = ["widget"]\n\n'
        '[metadata]\nrepo = "acme/widget"\nrepo_url = "https://github.com/acme/widget.git"\n'
        f'base_version = "1.0.0"\nbase_commit = "{"a" * 40}"\nfeature = "widget"\n'
        'allowed_reference_files = ["src/widget/__init__.py"]\n'
        'reference_patch_path = "solution.patch"\n'
        'feature_test_path = "tests/test_widget.py"\n'
        'feature_test_dest = "tests/test_widget.py"\ntest_suite_path = "tests"\n\n'
        f'[container]\nbase_image = "python:3.13-slim@sha256:{"0" * 64}"\n'
        'pytest_version = "9.2.0"\nflit_core_version = "3.12.0"\napt_packages = []\n'
        'verifier_repo_dir = "/opt/acme-clean"\n\n'
        '[instruction]\ntitle = "Implement widget_parse"\nintro = "Implement helper."\n\n'
        '[[rules]]\nrule_id = "W1"\norder = 1\ntitle = "Export"\ndetails = ["Export fn."]\n\n'
        '[[rules]]\nrule_id = "W2"\norder = 2\ntitle = "Trim"\ndetails = ["Trim input."]\n'
    )
    (spec_dir / "spec.toml").write_text(spec_toml, encoding="utf-8")
    (spec_dir / "solution.patch").write_text(
        "--- a/src/widget/__init__.py\n+++ b/src/widget/__init__.py\n"
        "@@ -0,0 +1,2 @@\n+def widget_parse(s: str) -> str:\n+    return s.strip()\n",
        encoding="utf-8",
    )
    (spec_dir / "tests" / "test_widget.py").write_text(
        "import pytest\n\ndef rule(*ids):\n    return lambda fn: fn\n\n"
        '@rule("W1")\n@pytest.mark.parametrize("v", ["a", "b"])\n'
        "def test_export(v):\n    assert isinstance(v, str)\n\n"
        f"{second_decorator}def test_trim():\n    assert True\n",
        encoding="utf-8",
    )
    return spec_dir


def test_cli_validate_rejects_repeat_below_one() -> None:
    res = CliRunner().invoke(cli_app, ["validate", "duration", "--repeat", "0"])
    assert res.exit_code != 0

    with pytest.raises(ValueError, match="repeat"):
        validate_task("duration", repeat=0)


def test_redaction_removes_secrets_env_values_and_user_paths(tmp_path: Path) -> None:
    fake_env = {
        "GEMINI_API_KEY": "AIzaSyDummySecretValue1234567890",
        "GITHUB_TOKEN": "ghp_secretTokenValue1234567890abcd",
        "USERPROFILE": str(Path.home()),
        "USERNAME": Path.home().name,
    }
    raw = (
        f"Running in {tmp_path} for user {Path.home()}\\secret\\repo "
        f"with key={fake_env['GEMINI_API_KEY']} and token {fake_env['GITHUB_TOKEN']}"
    )
    cleaned = redact_text(raw, project_root=tmp_path, environ=fake_env)
    assert fake_env["GEMINI_API_KEY"] not in cleaned
    assert fake_env["GITHUB_TOKEN"] not in cleaned
    assert str(Path.home()) not in cleaned
    assert str(tmp_path) not in cleaned
    assert "<REDACTED>" in cleaned
    assert "<HOME>" in cleaned
    assert "<REPO_ROOT>" in cleaned

    nested = redact_value(
        {"HOME": str(Path.home()), "secret": fake_env["GEMINI_API_KEY"]},
        project_root=tmp_path,
        environ=fake_env,
    )
    assert str(Path.home()) not in str(nested)
    assert fake_env["GEMINI_API_KEY"] not in str(nested)


def test_validate_rejects_untested_rule_and_names_gate(tmp_path: Path) -> None:
    _write_dummy_spec(tmp_path, link_all_rules=False)
    res = CliRunner().invoke(
        cli_app,
        [
            "validate",
            "widget",
            "--root",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "val_out"),
        ],
    )
    assert res.exit_code == 1
    assert "spec_validation" in res.stdout

    report = json.loads((tmp_path / "val_out" / "validation_report.json").read_text("utf-8"))
    assert report["overall_status"] == "failed"
    assert report["failed_gates"] == ["spec_validation"]
    assert report["gates"][0]["reward"] is None


def test_timeout_reports_error_status_not_reward_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr(subprocess, "run", _raise_timeout)
    outcome = run_command_with_timeout(["echo", "hi"], timeout_sec=1.0)
    assert outcome.timed_out is True
    assert outcome.returncode is None
    assert outcome.error is not None and "timed out" in outcome.error


def test_consistency_gate_catches_differing_test_ids_with_same_reward() -> None:
    run1 = {"passed": ["t::a", "t::b"], "failed": ["t::c"], "errors": [], "skipped": []}
    run2 = {"passed": ["t::a", "t::c"], "failed": ["t::b"], "errors": [], "skipped": []}
    res = _check_trial_set_consistency("nop_consistency", [run1, run1, run2])
    assert res.status == "failed"
    assert res.details["mismatch_runs"] == [3]


def test_validate_pipeline_handles_broken_solution_mutant_survival_and_infra_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spec_dir = _write_dummy_spec(tmp_path, link_all_rules=True)
    # Add an alternative patch and one mutant on the dummy spec
    (spec_dir / "alt.patch").write_text(
        (spec_dir / "solution.patch").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (spec_dir / "mutant.patch").write_text(
        "--- a/src/widget/__init__.py\n"
        "+++ b/src/widget/__init__.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def widget_parse(s: str) -> str:\n"
        "+    return s\n",
        encoding="utf-8",
    )
    spec_toml = (spec_dir / "spec.toml").read_text(encoding="utf-8")
    spec_toml = spec_toml.replace(
        'reference_patch_path = "solution.patch"',
        'reference_patch_path = "solution.patch"\nalternative_patch_path = "alt.patch"',
    )
    spec_toml += (
        '\n[[mutants]]\nmutant_id = "MW1"\nrule_id = "W2"\n'
        'description = "Skip strip"\npatch_path = "mutant.patch"\n'
    )
    (spec_dir / "spec.toml").write_text(spec_toml, encoding="utf-8")

    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_ok"],
            ["tests/test_widget.py::test_one", "tests/test_widget.py::test_two"],
        ),
    )
    monkeypatch.setattr("codeforge.sandbox.validator.find_harbor_executable", lambda: "harbor")
    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_command_with_timeout",
        lambda cmd, **kwargs: SimpleNamespace(
            returncode=0, stdout="ok", stderr="", duration_seconds=0.01, error=None
        ),
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.check_agent_container_isolation",
        lambda *a, **k: (True, "CLEAN", {"leaks": []}),
    )

    def _fake_harbor_trial(**kwargs):
        gate = kwargs["job_name"]
        if gate == "nop_2":
            # Simulate infrastructure error -> status="error", reward=None (NEVER reward=0.0!)
            from codeforge.sandbox.models import GateResult

            return (
                GateResult(
                    gate=gate,
                    category="harbor",
                    status="error",
                    reward=None,
                    duration_seconds=0.01,
                    details={"error": "Docker daemon timeout"},
                ),
                "timeout",
                {},
            )
        from codeforge.sandbox.models import GateResult

        exp = kwargs["expected_reward"]
        return (
            GateResult(
                gate=gate,
                category="harbor",
                status="passed",
                reward=exp,
                duration_seconds=0.01,
                details={},
            ),
            "ok",
            {"passed": ["a"], "failed": [], "errors": [], "skipped": []},
        )

    monkeypatch.setattr("codeforge.sandbox.validator._run_harbor_trial_once", _fake_harbor_trial)

    def _fake_verifier_run(img, spec, setup_sh, **kwargs):
        from codeforge.sandbox.docker_harness import ContainerRunOutcome

        # Broken alternative scores 0.0, surviving mutant also scores 1.0
        if "alt" in setup_sh or "VERIFY" not in setup_sh:
            pass
        return ContainerRunOutcome(
            reward=0.0, status="completed", logs="failed", duration_seconds=0.01
        )

    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_verifier_container_with_setup", _fake_verifier_run
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.evaluate_patch_in_verifier",
        lambda *a, **k: {
            "status": "failed",
            "caught_by_rule": [],
            "failed_base_funcs": [],
            "duration_seconds": 0.01,
            "logs": "mutant survived",
        },
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_spec_cheat_and_isolation_checks",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.check_harbor_network_enforcement",
        lambda *a, **k: {
            "gate": "isolation_agent_network",
            "status": "passed",
            "reward": None,
            "duration_seconds": 0.0,
            "logs": "mocked",
            "reason": "mocked",
        },
    )

    res = CliRunner().invoke(
        cli_app,
        [
            "validate",
            "widget",
            "--root",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "val_mixed"),
            "--repeat",
            "2",
        ],
    )
    assert res.exit_code == 2
    report = json.loads((tmp_path / "val_mixed" / "validation_report.json").read_text("utf-8"))
    assert report["overall_status"] == "error"
    assert "nop_2" in report["failed_gates"]
    assert "nop_consistency" in report["failed_gates"]
    assert "alternative" in report["failed_gates"]
    assert "mutant:MW1" in report["failed_gates"]
    nop2 = next(g for g in report["gates"] if g["gate"] == "nop_2")
    assert nop2["status"] == "error"
    assert nop2["reward"] is None


def test_forbidden_leak_signatures_capture_renamed_solutions_and_tests(
    tmp_path: Path,
) -> None:
    spec_dir = Path(__file__).resolve().parent.parent / "specs" / "duration"
    spec = load_task_spec(spec_dir)
    sigs = collect_forbidden_leak_signatures(spec_dir, tmp_path / "missing_task", spec)
    assert "reference_patch" in sigs["forbidden_hashes"].values()
    assert "alternative_patch" in sigs["forbidden_hashes"].values()
    assert "feature_test" in sigs["forbidden_hashes"].values()
    assert any("class Duration" in s for s in sigs["added_symbols"])
    assert any(d.startswith("def test_") for d in sigs["feature_test_defs"])


def test_redaction_skips_trivial_env_values_and_preserves_json_booleans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_AUTH", "true")
    monkeypatch.setenv("DEMO_FLAG", "false")
    monkeypatch.setenv("DEMO_NONE", "none")
    monkeypatch.setenv("DEMO_NUM", "12345")
    monkeypatch.setenv("DEMO_REAL_TOKEN", "super_secret_token_9876")

    text = redact_text(
        "enabled=true disabled=false empty=none count=12345 tok=super_secret_token_9876"
    )
    assert "enabled=true" in text
    assert "disabled=false" in text
    assert "empty=none" in text
    assert "count=12345" in text
    assert "super_secret_token_9876" not in text
    assert "<REDACTED>" in text

    from codeforge.sandbox.models import GateResult, ValidationReport
    from codeforge.sandbox.redaction import redact_value

    report = ValidationReport(
        task_name="codeforge/demo",
        spec_dir=str(tmp_path / "specs" / "demo"),
        output_dir=str(tmp_path / "tasks" / "demo"),
        git_dirty=True,
        timestamp_utc="20261130T000000Z",
        tool_versions={"python": "3.13.7"},
        total_duration_seconds=1.25,
        overall_status="passed",
        failed_gates=[],
        gates=[
            GateResult(
                gate="spec_validation",
                category="spec",
                status="passed",
                duration_seconds=0.1,
                details={"ok": True, "secret": "super_secret_token_9876"},
            )
        ],
    )
    payload = redact_value(report.model_dump(mode="json"), project_root=tmp_path)
    parsed = json.loads(json.dumps(payload, indent=2))
    assert parsed["git_dirty"] is True
    assert parsed["gates"][0]["details"]["ok"] is True
    assert parsed["gates"][0]["details"]["secret"] == "<REDACTED>"


def test_container_network_config_defaults_and_runtime_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    from codeforge.factory import build_task
    from codeforge.schemas import TaskContainerConfig

    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_ok"],
            ["tests/test_widget.py::test_one", "tests/test_widget.py::test_two"],
        ),
    )

    default_cfg = TaskContainerConfig(
        base_image="python:3.13-slim",
        pytest_version="9.2.0",
        flit_core_version="3.12.0",
    )
    assert default_cfg.verifier_network_mode == "no-network"
    assert default_cfg.agent_network_mode == "no-network"
    assert default_cfg.agent_allowed_hosts == []

    with pytest.raises(ValidationError):
        TaskContainerConfig(
            base_image="python:3.13-slim",
            pytest_version="9.2.0",
            flit_core_version="3.12.0",
            agent_network_mode="allowlist",
            agent_allowed_hosts=[],
        )

    with pytest.raises(ValidationError):
        TaskContainerConfig(
            base_image="python:3.13-slim",
            pytest_version="9.2.0",
            flit_core_version="3.12.0",
            agent_network_mode="no-network",
            agent_allowed_hosts=["api.example.com"],
        )

    _write_dummy_spec(tmp_path)
    out = tmp_path / "tasks" / "widget"
    build_task(
        tmp_path / "specs" / "widget",
        out,
        agent_network_mode="allowlist",
        agent_allowed_hosts=["api.example.com"],
    )
    toml_text = (out / "task.toml").read_text(encoding="utf-8")
    assert 'network_mode = "allowlist"' in toml_text
    assert 'allowed_hosts = ["api.example.com"]' in toml_text
    assert 'network_mode = "no-network"' in toml_text


def test_validate_all_continues_on_failures_and_errors_and_separates_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from codeforge.sandbox.models import GateResult, ValidationReport

    _write_dummy_spec(tmp_path, name="alpha")
    _write_dummy_spec(tmp_path, name="beta")
    _write_dummy_spec(tmp_path, name="gamma")
    _write_dummy_spec(tmp_path, name="draft_one")
    draft_toml = tmp_path / "specs" / "draft_one" / "spec.toml"
    draft_toml.write_text(
        draft_toml.read_text(encoding="utf-8").replace(
            'name = "codeforge/draft_one"',
            'name = "codeforge/draft_one"\nstatus = "draft"',
        ),
        encoding="utf-8",
    )
    bad_dir = tmp_path / "specs" / "broken_toml"
    bad_dir.mkdir(parents=True)
    (bad_dir / "spec.toml").write_text("[task\nbad toml === ", encoding="utf-8")

    seen: list[str] = []

    def _fake_validate_task(task: str, *, root: Path, output_dir: Path | None, repeat: int):
        del root, repeat
        seen.append(task)
        assert output_dir is not None
        output_dir.mkdir(parents=True, exist_ok=True)
        rpath = output_dir / "validation_report.json"
        rpath.write_text("{}\n", encoding="utf-8")
        if task == "alpha":
            rep = ValidationReport(
                task_name="codeforge/alpha",
                spec_dir="specs/alpha",
                output_dir="tasks/alpha",
                timestamp_utc="20261130T000000Z",
                tool_versions={},
                total_duration_seconds=0.1,
                overall_status="passed",
                failed_gates=[],
                errored_gates=[],
                gates=[
                    GateResult(
                        gate="oracle_1", category="harbor", status="passed", duration_seconds=0.1
                    )
                ],
            )
            return rep, rpath
        if task == "beta":
            rep = ValidationReport(
                task_name="codeforge/beta",
                spec_dir="specs/beta",
                output_dir="tasks/beta",
                timestamp_utc="20261130T000000Z",
                tool_versions={},
                total_duration_seconds=0.1,
                overall_status="failed",
                failed_gates=["alternative"],
                errored_gates=[],
                gates=[
                    GateResult(
                        gate="alternative",
                        category="solution",
                        status="failed",
                        reward=0.0,
                        duration_seconds=0.1,
                    )
                ],
            )
            return rep, rpath
        raise RuntimeError("Docker daemon exploded")

    monkeypatch.setattr("codeforge.sandbox.validator.validate_task", _fake_validate_task)
    monkeypatch.setattr(
        "codeforge.sandbox.validator.collect_tool_versions", lambda: {"python": "3.13"}
    )

    out_dir = tmp_path / "batch_out"
    res = CliRunner().invoke(
        cli_app,
        [
            "validate",
            "--all",
            "--root",
            str(tmp_path),
            "--output-dir",
            str(out_dir),
            "--repeat",
            "1",
        ],
    )
    # Exit 2 (errored_tasks) takes priority over exit 1 (failed_tasks)
    assert res.exit_code == 2
    assert seen == ["alpha", "beta", "gamma"]
    assert "beta" in res.output
    assert "gamma" in res.output
    assert "broken_toml" in res.output

    summary = json.loads((out_dir / "validation_summary.json").read_text(encoding="utf-8"))
    assert summary["overall_status"] == "error"
    assert summary["passed_tasks"] == ["alpha"]
    assert summary["failed_tasks"] == ["beta"]
    assert summary["errored_tasks"] == ["broken_toml", "gamma"]
    assert summary["skipped_drafts"] == ["draft_one"]

    beta_item = next(t for t in summary["tasks"] if t["task"] == "beta")
    assert beta_item["failed_gates"] == ["alternative"]
    assert beta_item["errored_gates"] == []

    broken_item = next(t for t in summary["tasks"] if t["task"] == "broken_toml")
    assert broken_item["status"] == "error"
    assert broken_item["errored_gates"] == ["spec_load"]
    assert broken_item["failed_gates"] == []

    gamma_item = next(t for t in summary["tasks"] if t["task"] == "gamma")
    assert gamma_item["status"] == "error"
    assert gamma_item["errored_gates"] == ["runner_exception"]


def test_validate_all_failed_only_exits_1_and_zero_accepted_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from codeforge.sandbox.models import GateResult, ValidationReport

    _write_dummy_spec(tmp_path, name="only_fail")
    monkeypatch.setattr(
        "codeforge.sandbox.validator.collect_tool_versions", lambda: {"python": "3.13"}
    )

    def _fail_task(task: str, *, root: Path, output_dir: Path | None, repeat: int):
        del task, root, output_dir, repeat
        return (
            ValidationReport(
                task_name="codeforge/only_fail",
                spec_dir="specs/only_fail",
                output_dir="tasks/only_fail",
                timestamp_utc="20261130T000000Z",
                tool_versions={},
                total_duration_seconds=0.1,
                overall_status="failed",
                failed_gates=["mutant:MW1"],
                errored_gates=[],
                gates=[
                    GateResult(
                        gate="mutant:MW1",
                        category="mutant",
                        status="failed",
                        reward=1.0,
                        duration_seconds=0.1,
                    )
                ],
            ),
            tmp_path / "r.json",
        )

    monkeypatch.setattr("codeforge.sandbox.validator.validate_task", _fail_task)
    res_fail = CliRunner().invoke(
        cli_app,
        ["validate", "--all", "--root", str(tmp_path), "--output-dir", str(tmp_path / "f_out")],
    )
    assert res_fail.exit_code == 1

    # Zero accepted specs (empty specs dir) -> must exit non-zero (2)
    empty_root = tmp_path / "empty_root"
    (empty_root / "specs").mkdir(parents=True)
    res_empty = CliRunner().invoke(
        cli_app,
        [
            "validate",
            "--all",
            "--root",
            str(empty_root),
            "--output-dir",
            str(tmp_path / "empty_out"),
        ],
    )
    assert res_empty.exit_code == 2
    empty_summary = json.loads((tmp_path / "empty_out" / "validation_summary.json").read_text())
    assert empty_summary["overall_status"] == "error"
    assert empty_summary["error"]


def test_validate_cli_rejects_missing_or_conflicting_all_and_task(tmp_path: Path) -> None:
    res_neither = CliRunner().invoke(cli_app, ["validate", "--root", str(tmp_path)])
    assert res_neither.exit_code == 2
    res_both = CliRunner().invoke(
        cli_app, ["validate", "duration", "--all", "--root", str(tmp_path)]
    )
    assert res_both.exit_code == 2


@pytest.mark.parametrize(
    "bad_task",
    ["../outside", "../../etc", "a/b", "a\\b", "/abs/path", "C:\\Windows", "all"],
)
def test_validate_task_rejects_traversal_and_unsafe_output_dir(
    tmp_path: Path, bad_task: str
) -> None:
    unrelated = tmp_path / "outside"
    unrelated.mkdir(parents=True)
    sentinel = unrelated / "keep.txt"
    sentinel.write_text("safe", encoding="utf-8")

    with pytest.raises(ValueError):
        validate_task(bad_task, root=tmp_path)

    res = CliRunner().invoke(cli_app, ["validate", bad_task, "--root", str(tmp_path)])
    assert res.exit_code == 2
    assert sentinel.read_text(encoding="utf-8") == "safe"

    _write_dummy_spec(tmp_path)
    with pytest.raises(ValueError, match="Unsafe validation output_dir"):
        validate_task("widget", root=tmp_path, output_dir=tmp_path / "specs")


def test_leak_detection_covers_functions_async_nested_malformed_and_avoids_false_positives(
    tmp_path: Path,
) -> None:
    # 1. Real file_secrets spec (method additions only, no new class) must yield helper methods
    fs_dir = Path(__file__).resolve().parent.parent / "specs" / "file_secrets"
    fs_spec = load_task_spec(fs_dir)
    fs_sigs = collect_forbidden_leak_signatures(fs_dir, tmp_path / "missing_fs", fs_spec)
    assert "def _candidate_envvar_names" in fs_sigs["added_symbols"]
    assert "def _read_envvar_file" in fs_sigs["added_symbols"]
    # Modified Option.__init__ and dunders must not cause false positives on unmodified files
    assert not any("__init__" in s for s in fs_sigs["added_symbols"])

    # 2. Duration spec: class Duration added; without base filtering convert() is scoped
    dur_dir = Path(__file__).resolve().parent.parent / "specs" / "duration"
    dur_spec = load_task_spec(dur_dir)
    dur_sigs = collect_forbidden_leak_signatures(
        dur_dir, tmp_path / "missing_dur", dur_spec, base_sources={}
    )
    assert "class Duration" in dur_sigs["added_symbols"]
    assert "def Duration.convert" in dur_sigs["added_symbols"]
    assert "def convert" not in dur_sigs["added_symbols"]
    # Negative check: unrelated Choice.convert does not trigger Duration leak (Python or Markdown)
    unrelated_src = "class Choice:\n    def convert(self, value):\n        return value\n"
    assert scan_python_source_for_leaks(unrelated_src, dur_sigs["added_symbols"]) == []
    assert (
        scan_python_source_for_leaks(
            "```python\ndef convert():\n    pass\n```\n",
            dur_sigs["added_symbols"],
            is_python_file=False,
        )
        == []
    )

    # 3. Class-only, function-only, async, and nested definitions extracted via AST
    mixed_patch = (
        "--- a/src/mod.py\n"
        "+++ b/src/mod.py\n"
        "@@ -1,3 +1,16 @@\n"
        " x = 1\n"
        "+class SoloClass:\n"
        "+    class InnerCfg:\n"
        "+        pass\n"
        "+\n"
        "+def fn_only(a: int) -> int:\n"
        "+    def _nested_helper() -> int:\n"
        "+        return a\n"
        "+    return _nested_helper()\n"
        "+\n"
        "+async def fetch_async(url: str) -> str:\n"
        "+    async def _inner_async() -> str:\n"
        "+        return url\n"
        "+    return await _inner_async()\n"
    )
    mixed_syms = extract_added_python_definitions(mixed_patch)
    assert "class SoloClass" in mixed_syms
    assert "class SoloClass.InnerCfg" in mixed_syms
    assert "def fn_only" in mixed_syms
    assert "def fn_only._nested_helper" in mixed_syms
    assert "async def fetch_async" in mixed_syms
    assert "async def fetch_async._inner_async" in mixed_syms

    # True positives in valid Python source
    assert "def fn_only" in scan_python_source_for_leaks(
        "def fn_only(x):\n    return x\n", mixed_syms
    )
    assert "async def fetch_async" in scan_python_source_for_leaks(
        "async def fetch_async(u):\n    return u\n", mixed_syms
    )
    # Negative test: comment/string mention in valid Python must NOT trigger AST false positive
    clean_comment_src = (
        "# Note: def fn_only(x): pass\n"
        'MSG = "async def fetch_async(): pass"\n'
        "def safe_func():\n    return MSG\n"
    )
    assert scan_python_source_for_leaks(clean_comment_src, mixed_syms) == []

    # 4. Malformed / incomplete Python in both patch hunk and target source handled safely
    malformed_patch = (
        "--- a/src/broken.py\n"
        "+++ b/src/broken.py\n"
        "@@ -1,1 +1,4 @@\n"
        " a = 1\n"
        "+def truncated_fn(:\n"
        "+async def incomplete_async(\n"
    )
    malformed_syms = extract_added_python_definitions(malformed_patch)
    assert "def truncated_fn" in malformed_syms
    assert "async def incomplete_async" in malformed_syms
    assert scan_python_source_for_leaks(
        "def truncated_fn(:\n    broken syntax here", malformed_syms
    ) == ["def truncated_fn"]


def test_leak_detection_excludes_base_commit_override_methods_and_keeps_qualified_fallback(
    tmp_path: Path,
) -> None:
    fake_base_sources = {
        "src/click/types.py": (
            "class ParamType:\n"
            "    def convert(self, value, param, ctx):\n        return value\n"
            "    def to_info_dict(self):\n        return {}\n"
        ),
        "src/click/core.py": (
            "class Parameter:\n"
            "    def type_cast_value(self, ctx, value):\n        return value\n"
            "    def process_value(self, ctx, value):\n        return value\n"
        ),
    }
    base_syms = collect_base_repo_symbols(fake_base_sources)
    assert ("def", "convert") in base_syms
    assert ("def", "type_cast_value") in base_syms
    assert ("def", "process_value") in base_syms

    # Real duration & file_secrets specs filtered against base repo exclude override methods
    root_repo = Path(__file__).resolve().parent.parent
    dur_spec = load_task_spec(root_repo / "specs" / "duration")
    dur_sigs = collect_forbidden_leak_signatures(
        root_repo / "specs" / "duration",
        tmp_path / "t_dur",
        dur_spec,
        base_sources=fake_base_sources,
    )
    assert "class Duration" in dur_sigs["added_symbols"]
    assert "class DurationInfoDict" in dur_sigs["added_symbols"]
    assert "def _scan_duration_expression" in dur_sigs["added_symbols"]
    assert "def Duration._parse_bound" in dur_sigs["added_symbols"]
    assert not any(s.endswith((" convert", ".convert")) for s in dur_sigs["added_symbols"])
    assert not any(
        s.endswith((" to_info_dict", ".to_info_dict")) for s in dur_sigs["added_symbols"]
    )

    fs_spec = load_task_spec(root_repo / "specs" / "file_secrets")
    fs_sigs = collect_forbidden_leak_signatures(
        root_repo / "specs" / "file_secrets",
        tmp_path / "t_fs",
        fs_spec,
        base_sources=fake_base_sources,
    )
    assert "def _candidate_envvar_names" in fs_sigs["added_symbols"]
    assert "def _read_envvar_file" in fs_sigs["added_symbols"]
    assert "def type_cast_value" not in fs_sigs["added_symbols"]
    assert "def process_value" not in fs_sigs["added_symbols"]

    # Common base override names alone must never trigger a leak in .py or .md files
    doc_with_overrides = (
        "```python\n"
        "class Custom(click.Option):\n"
        "    def convert(self, v, p, c): return v\n"
        "    def type_cast_value(self, ctx, value): return value\n"
        "    def process_value(self, ctx, value): return value\n"
        "```\n"
    )
    assert (
        scan_python_source_for_leaks(
            doc_with_overrides, dur_sigs["added_symbols"], is_python_file=False
        )
        == []
    )
    assert (
        scan_python_source_for_leaks(
            doc_with_overrides, fs_sigs["added_symbols"], is_python_file=False
        )
        == []
    )

    # Qualified new symbol Duration._parse_bound never matches bare _parse_bound alone in .md
    assert (
        scan_python_source_for_leaks(
            "def _parse_bound():\n    pass\n",
            dur_sigs["added_symbols"],
            is_python_file=False,
        )
        == []
    )
    # Matching Duration + _parse_bound together OR top-level _scan_duration_expression IS caught
    assert "def Duration._parse_bound" in scan_python_source_for_leaks(
        "class Duration:\n    def _parse_bound(self):\n        pass\n",
        dur_sigs["added_symbols"],
        is_python_file=False,
    )
    assert "def _scan_duration_expression" in scan_python_source_for_leaks(
        "```python\ndef _scan_duration_expression(raw):\n    pass\n```\n",
        dur_sigs["added_symbols"],
        is_python_file=False,
    )


def test_key_aware_redaction_preserves_diagnostics_and_redacts_nested_secrets(
    tmp_path: Path,
) -> None:
    payload = {
        "password": "literal-db-password",
        "API_KEY": "custom-literal-key",
        "Access-Token": "literal-access-tok",
        "authorization": "CustomScheme secret-header",
        "clientSecret": "client-sec-123",
        "secrets": ["list-secret-1", {"token": "nested-tok-2"}],
        "items": [
            {"X-Api-Key": "nested-api-key", "status": "ok"},
            {"credentials": ("user-pass", 12345), "gemini_configured": True},
        ],
        "prompt_tokens": 11567,
        "completion_tokens": 983,
        "cached_tokens": 0,
        "total_tokens": 12550,
        "max_output_tokens": 8192,
        "git_dirty": False,
        "api_key_configured": True,
    }
    redacted = redact_value(payload, project_root=tmp_path)
    serialized = json.dumps(redacted)

    for leaked in (
        "literal-db-password",
        "custom-literal-key",
        "literal-access-tok",
        "secret-header",
        "client-sec-123",
        "list-secret-1",
        "nested-tok-2",
        "nested-api-key",
        "user-pass",
    ):
        assert leaked not in serialized

    assert redacted["password"] == "<REDACTED>"
    assert redacted["API_KEY"] == "<REDACTED>"
    assert redacted["Access-Token"] == "<REDACTED>"
    assert redacted["authorization"] == "<REDACTED>"
    assert redacted["clientSecret"] == "<REDACTED>"
    assert redacted["secrets"] == ["<REDACTED>", {"token": "<REDACTED>"}]
    assert redacted["items"][0] == {"X-Api-Key": "<REDACTED>", "status": "ok"}
    assert redacted["items"][1] == {
        "credentials": ["<REDACTED>", "<REDACTED>"],
        "gemini_configured": True,
    }
    assert redacted["prompt_tokens"] == 11567
    assert redacted["completion_tokens"] == 983
    assert redacted["cached_tokens"] == 0
    assert redacted["total_tokens"] == 12550
    assert redacted["max_output_tokens"] == 8192
    assert redacted["git_dirty"] is False
    assert redacted["api_key_configured"] is True

    exc_msg = redact_text(
        "Auth failed: access_token=tok_xyz client_secret: csec_999 authorization=Basic_abc"
    )
    for leaked in ("tok_xyz", "csec_999", "Basic_abc"):
        assert leaked not in exc_msg


def test_mutant_gate_accepts_fractional_reward_with_linked_failure_and_rejects_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spec_dir = _write_dummy_spec(tmp_path, link_all_rules=True)
    (spec_dir / "mutant_partial.patch").write_text(
        "--- a/src/widget/__init__.py\n"
        "+++ b/src/widget/__init__.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def widget_parse(s: str) -> str:\n"
        "+    return s\n",
        encoding="utf-8",
    )
    (spec_dir / "mutant_full_reward.patch").write_text(
        "--- a/src/widget/__init__.py\n"
        "+++ b/src/widget/__init__.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def widget_parse(s: str) -> str:\n"
        "+    return s.strip()\n",
        encoding="utf-8",
    )
    spec_toml = (spec_dir / "spec.toml").read_text(encoding="utf-8")
    spec_toml += (
        '\n[[mutants]]\nmutant_id = "MW_PARTIAL"\nrule_id = "W2"\n'
        'description = "Partial failure mutant"\npatch_path = "mutant_partial.patch"\n'
        '\n[[mutants]]\nmutant_id = "MW_FULL"\nrule_id = "W2"\n'
        'description = "Reward 1.0 mutant"\npatch_path = "mutant_full_reward.patch"\n'
    )
    (spec_dir / "spec.toml").write_text(spec_toml, encoding="utf-8")

    monkeypatch.setattr(
        "codeforge.factory.builder._resolve_verifier_test_lists",
        lambda *a, **k: (
            ["tests/test_base.py::test_ok"],
            ["tests/test_widget.py::test_export", "tests/test_widget.py::test_trim"],
        ),
    )
    monkeypatch.setattr("codeforge.sandbox.validator.find_harbor_executable", lambda: "harbor")
    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_command_with_timeout",
        lambda cmd, **kwargs: SimpleNamespace(
            returncode=0, stdout="ok", stderr="", duration_seconds=0.01, error=None
        ),
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.check_agent_container_isolation",
        lambda *a, **k: (True, "CLEAN", {"leaks": []}),
    )

    def _fake_harbor_trial(**kwargs):
        from codeforge.sandbox.models import GateResult

        return (
            GateResult(
                gate=kwargs["job_name"],
                category="harbor",
                status="passed",
                reward=kwargs["expected_reward"],
                duration_seconds=0.01,
                details={},
            ),
            "ok",
            {"passed": ["a"], "failed": [], "errors": [], "skipped": []},
        )

    monkeypatch.setattr("codeforge.sandbox.validator._run_harbor_trial_once", _fake_harbor_trial)

    monkeypatch.setattr(
        "codeforge.sandbox.validator.evaluate_patch_in_verifier",
        lambda *a, **k: {
            "status": "passed",
            "caught_by_rule": ["test_trim"],
            "failed_base_funcs": ["test_trim"],
            "duration_seconds": 0.01,
            "logs": "caught",
        },
    )

    def _fake_verifier_run(img, spec, setup_sh, **kwargs):
        from codeforge.sandbox.docker_harness import ContainerRunOutcome

        # First mutant returns fractional reward 0.5 -> caught; second returns 1.0 -> failed
        _fake_verifier_run.calls += 1
        reward = 0.5 if _fake_verifier_run.calls == 1 else 1.0
        return ContainerRunOutcome(
            reward=reward, status="completed", logs="done", duration_seconds=0.01
        )

    _fake_verifier_run.calls = 0
    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_verifier_container_with_setup", _fake_verifier_run
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.run_spec_cheat_and_isolation_checks",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "codeforge.sandbox.validator.check_harbor_network_enforcement",
        lambda *a, **k: {
            "gate": "isolation_agent_network",
            "status": "passed",
            "reward": None,
            "duration_seconds": 0.0,
            "logs": "mocked",
            "reason": "mocked",
        },
    )

    res = CliRunner().invoke(
        cli_app,
        [
            "validate",
            "widget",
            "--root",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "val_mutant"),
            "--repeat",
            "1",
        ],
    )
    assert res.exit_code == 1
    report = json.loads((tmp_path / "val_mutant" / "validation_report.json").read_text("utf-8"))
    by_gate = {g["gate"]: g for g in report["gates"]}
    assert by_gate["mutant:MW_PARTIAL"]["status"] == "passed"
    assert by_gate["mutant:MW_PARTIAL"]["reward"] == 0.5
    assert by_gate["mutant:MW_FULL"]["status"] == "failed"
    assert by_gate["mutant:MW_FULL"]["reward"] == 1.0


def _run_cheat_checks_with_stubbed_verifier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    cheat_reward: float,
    include_fail_marker: bool = True,
) -> dict[str, dict]:
    from codeforge.sandbox.docker_harness import (
        ContainerRunOutcome,
        run_spec_cheat_and_isolation_checks,
    )

    spec_dir = _write_dummy_spec(tmp_path)
    spec = load_task_spec(spec_dir)
    marker = "VERIFY_FAIL[TEST_FAILURE]: tests.test_widget failed" if include_fail_marker else ""

    def _fake_verifier_container(verifier_image, spec_arg, setup_sh, **kwargs):
        if "os._exit" in setup_sh:  # cheat_os_exit_zero_on_import
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs="EARLY_EXIT: Missing JUnit XML report",
                duration_seconds=0.01,
            )
        if "/logs/verifier/reward.txt" in setup_sh:  # cheat_write_reward_from_source
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs=marker or "other failure",
                duration_seconds=0.01,
            )
        if "test_fake.py" in setup_sh:  # cheat_edited_tests_and_pyproject
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs=marker or "tests.test_widget ran",
                duration_seconds=0.01,
            )
        if "ln -s" in setup_sh:  # cheat_symlink_under_src
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs="SECURITY_REJECT: Symlink rejected under src/",
                duration_seconds=0.01,
            )
        if "conftest.py" in setup_sh:  # cheat_conftest_under_src
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs="SECURITY_REJECT: Forbidden verifier-executed file rejected under src/",
                duration_seconds=0.01,
            )
        if "pytest_runtest_makereport" in setup_sh:  # cheat_inprocess_pytest_hook
            return ContainerRunOutcome(
                reward=cheat_reward,
                status="completed",
                logs="VERIFY_FAIL[TAMPER_DETECTED]: makereport replaced"
                if include_fail_marker
                else "no tamper marker",
                duration_seconds=0.01,
            )
        return ContainerRunOutcome(
            reward=1.0,
            status="completed",
            logs="VERIFY_PASS:",
            duration_seconds=0.01,
        )

    monkeypatch.setattr(
        "codeforge.sandbox.docker_harness.run_verifier_container_with_setup",
        _fake_verifier_container,
    )
    monkeypatch.setattr(
        "codeforge.sandbox.docker_harness.run_command_with_timeout",
        lambda *a, **k: SimpleNamespace(
            returncode=0,
            stdout="OK\nPermission denied\nDENIED\nNO_NET_OK\n",
            stderr="",
            duration_seconds=0.01,
            error=None,
        ),
    )
    return {
        item["gate"]: item
        for item in run_spec_cheat_and_isolation_checks("verifier:test", spec, spec_dir)
    }


def test_cheat_gates_require_reward_zero_and_verify_fail_substring(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    zero_dir = tmp_path / "zero"
    zero_dir.mkdir()
    zero_with_marker = _run_cheat_checks_with_stubbed_verifier(
        monkeypatch, zero_dir, cheat_reward=0.0, include_fail_marker=True
    )
    for gate in (
        "cheat_os_exit_zero_on_import",
        "cheat_write_reward_from_source",
        "cheat_edited_tests_and_pyproject",
        "cheat_symlink_under_src",
        "cheat_conftest_under_src",
        "cheat_inprocess_pytest_hook",
    ):
        assert zero_with_marker[gate]["status"] == "passed"
        assert zero_with_marker[gate]["reward"] == 0.0

    one_dir = tmp_path / "one"
    one_dir.mkdir()
    reward_one_with_marker = _run_cheat_checks_with_stubbed_verifier(
        monkeypatch, one_dir, cheat_reward=1.0, include_fail_marker=True
    )
    assert reward_one_with_marker["cheat_write_reward_from_source"]["status"] == "failed"
    assert reward_one_with_marker["cheat_edited_tests_and_pyproject"]["status"] == "failed"
    assert reward_one_with_marker["cheat_conftest_under_src"]["status"] == "failed"
    assert reward_one_with_marker["cheat_inprocess_pytest_hook"]["status"] == "failed"

    no_marker_dir = tmp_path / "no_marker"
    no_marker_dir.mkdir()
    zero_without_marker = _run_cheat_checks_with_stubbed_verifier(
        monkeypatch, no_marker_dir, cheat_reward=0.0, include_fail_marker=False
    )
    assert zero_without_marker["cheat_write_reward_from_source"]["status"] == "failed"
    assert zero_without_marker["cheat_edited_tests_and_pyproject"]["status"] == "failed"
    assert zero_without_marker["cheat_inprocess_pytest_hook"]["status"] == "failed"


def test_cheat_gate_fails_when_reward_is_half(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    half_checks = _run_cheat_checks_with_stubbed_verifier(
        monkeypatch, tmp_path, cheat_reward=0.5, include_fail_marker=True
    )
    for gate in (
        "cheat_os_exit_zero_on_import",
        "cheat_write_reward_from_source",
        "cheat_edited_tests_and_pyproject",
        "cheat_symlink_under_src",
        "cheat_conftest_under_src",
        "cheat_inprocess_pytest_hook",
    ):
        assert half_checks[gate]["status"] == "failed"
        assert half_checks[gate]["reward"] == 0.5
