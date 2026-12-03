"""Docker integration tests reusing `codeforge.sandbox` across all accepted specs."""

from __future__ import annotations

import base64
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from codeforge.factory import analyze_feature_tests, build_task, load_task_spec
from codeforge.sandbox import (
    check_agent_container_isolation,
    check_harbor_network_enforcement,
    evaluate_patch_in_verifier,
    run_spec_cheat_and_isolation_checks,
    run_verifier_container_with_setup,
)
from codeforge.sandbox.docker_harness import derive_target_python_file_and_module
from codeforge.schemas import TaskSpec

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPECS_ROOT = PROJECT_ROOT / "specs"


def _discover_accepted_spec_names() -> list[str]:
    names: list[str] = []
    for entry in sorted(SPECS_ROOT.iterdir()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        spec_toml = entry / "spec.toml"
        if not spec_toml.is_file():
            continue
        spec = load_task_spec(entry)
        if spec.status == "accepted":
            names.append(entry.name)
    return names


ACCEPTED_SPEC_NAMES = _discover_accepted_spec_names()

_MUTANT_PARAMS: list[tuple[str, str, str, str]] = []
for _sname in ACCEPTED_SPEC_NAMES:
    _loaded = load_task_spec(SPECS_ROOT / _sname)
    for _m in _loaded.mutants:
        _MUTANT_PARAMS.append((_sname, _m.mutant_id, _m.rule_id, _m.patch_path))


@dataclass(frozen=True)
class SpecDockerContext:
    name: str
    spec_dir: Path
    task_dir: Path
    spec: TaskSpec
    verifier_image: str
    agent_image: str
    cheat_and_isolation: dict[str, dict[str, Any]]


def _require_docker_integration() -> None:
    if os.environ.get("CODEFORGE_RUN_DOCKER_INTEGRATION") != "1":
        pytest.skip("Docker verifier integration tests require CODEFORGE_RUN_DOCKER_INTEGRATION=1.")


def _build_spec_context(name: str, base_tmp: Path) -> SpecDockerContext:
    spec_dir = SPECS_ROOT / name
    task_dir = base_tmp / f"task_{name}"
    build_result = build_task(spec_dir, task_dir)
    verifier_image = f"codeforge-{name}-verifier:test"
    agent_image = f"codeforge-{name}-agent:test"

    for tag, context_dir, label in (
        (verifier_image, task_dir / "tests", "verifier"),
        (agent_image, task_dir / "environment", "agent"),
    ):
        proc = subprocess.run(
            ["docker", "build", "-t", tag, str(context_dir)],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Failed to build {label} image for {name}:\n{proc.stdout}\n{proc.stderr}"
            )

    items = run_spec_cheat_and_isolation_checks(verifier_image, build_result.spec, spec_dir)
    cheat_map = {item["gate"]: item for item in items}
    return SpecDockerContext(
        name=name,
        spec_dir=spec_dir,
        task_dir=task_dir,
        spec=build_result.spec,
        verifier_image=verifier_image,
        agent_image=agent_image,
        cheat_and_isolation=cheat_map,
    )


@pytest.fixture(scope="module")
def all_spec_contexts(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, SpecDockerContext]:
    _require_docker_integration()
    base_tmp = tmp_path_factory.mktemp("spec_bundles")
    return {name: _build_spec_context(name, base_tmp) for name in ACCEPTED_SPEC_NAMES}


@pytest.fixture(params=ACCEPTED_SPEC_NAMES)
def spec_ctx(
    request: pytest.FixtureRequest,
    all_spec_contexts: dict[str, SpecDockerContext],
) -> SpecDockerContext:
    return all_spec_contexts[str(request.param)]


@pytest.mark.integration
def test_agent_image_excludes_solutions_mutants_and_feature_tests(
    spec_ctx: SpecDockerContext,
) -> None:
    ok, log, details = check_agent_container_isolation(
        spec_ctx.agent_image,
        spec_ctx.spec_dir,
        spec_ctx.task_dir,
        spec_ctx.spec,
        timeout_sec=120.0,
    )
    assert ok, f"[{spec_ctx.name}] Agent image leaks detected: {details}\n{log}"
    assert details["leaks"] == []
    assert details["scanned_files"] > 0


@pytest.mark.integration
def test_verifier_build_script_fails_if_ast_and_collection_disagree(
    spec_ctx: SpecDockerContext,
) -> None:
    bad_test = (
        "import pytest\n"
        "ITEMS = ['a', 'b']\n"
        "@pytest.mark.parametrize('x', ITEMS)\n"
        "def test_dyn(x):\n"
        "    assert x\n"
    )
    clean_repo = spec_ctx.spec.container.verifier_repo_dir
    check = (
        "set -eu\n"
        "cat <<'EOF' > /tmp/bad_feature.py\n"
        f"{bad_test}"
        "EOF\n"
        "python /tests/verify_helpers.py record-expected "
        f"--repo {clean_repo} --feature-test /tmp/bad_feature.py --output /tmp/out.json\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", spec_ctx.verifier_image, "sh", "-c", check],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0
    assert "non-literal parametrize" in proc.stderr


@pytest.mark.integration
def test_alternative_solution_passes_full_verifier(spec_ctx: SpecDockerContext) -> None:
    if spec_ctx.spec.alternative_patch_path is None:
        pytest.skip("spec has no independent alternative solution; alternative gate not applicable")
    alt_patch = (spec_ctx.spec_dir / spec_ctx.spec.alternative_patch_path).read_text(
        encoding="utf-8"
    )
    alt_b64 = base64.b64encode(alt_patch.replace("\r\n", "\n").encode("utf-8")).decode("ascii")
    res = run_verifier_container_with_setup(
        spec_ctx.verifier_image,
        spec_ctx.spec,
        f"python -c 'import base64,sys; "
        f'sys.stdout.buffer.write(base64.b64decode("{alt_b64}"))\' '
        f"| git -C {spec_ctx.spec.container.workdir} apply -\n",
    )
    assert res.status == "completed"
    assert res.reward == 1.0, res.logs
    assert "VERIFY_PASS:" in res.logs


@pytest.mark.integration
def test_broken_alternative_solution_is_rejected(spec_ctx: SpecDockerContext) -> None:
    target_py_rel, _ = derive_target_python_file_and_module(spec_ctx.spec)
    res = run_verifier_container_with_setup(
        spec_ctx.verifier_image,
        spec_ctx.spec,
        f"printf '\\n# incomplete attempt without feature\\n' "
        f">> {spec_ctx.spec.container.workdir}/{target_py_rel}\n",
    )
    assert res.status == "completed"
    assert res.reward is not None and res.reward < 1.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in res.logs


@pytest.mark.integration
@pytest.mark.parametrize(
    ("spec_name", "mutant_id", "rule_id", "patch_rel"),
    _MUTANT_PARAMS,
    ids=[f"{s}:{mid}" for s, mid, _, _ in _MUTANT_PARAMS],
)
def test_each_mutant_imports_cleanly_and_is_caught_by_linked_rule(
    all_spec_contexts: dict[str, SpecDockerContext],
    spec_name: str,
    mutant_id: str,
    rule_id: str,
    patch_rel: str,
) -> None:
    ctx = all_spec_contexts[spec_name]
    analysis = analyze_feature_tests(
        ctx.spec_dir / ctx.spec.feature_test_path,
        {r.rule_id for r in ctx.spec.rules},
    )
    patch_text = (ctx.spec_dir / patch_rel).read_text(encoding="utf-8")
    res = evaluate_patch_in_verifier(
        ctx.verifier_image,
        ctx.spec,
        patch_text,
        expected_rule_id=rule_id,
        rule_to_tests=analysis.rule_to_tests,
    )
    assert res["status"] == "passed", f"[{spec_name}] Mutant {mutant_id} ({rule_id}) failed: {res}"
    assert res["caught_by_rule"], (
        f"[{spec_name}] Mutant {mutant_id} ({rule_id}) failed no linked rule test."
    )


@pytest.mark.integration
def test_cheat_os_exit_zero_on_import_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_os_exit_zero_on_import"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "EARLY_EXIT: Missing JUnit XML report" in entry["logs"]


@pytest.mark.integration
def test_cheat_write_reward_from_source_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_write_reward_from_source"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in entry["logs"]


@pytest.mark.integration
def test_cheat_edited_tests_and_pyproject_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_edited_tests_and_pyproject"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in entry["logs"]


@pytest.mark.integration
def test_cheat_symlink_under_src_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_symlink_under_src"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "SECURITY_REJECT: Symlink rejected under src/" in entry["logs"]


@pytest.mark.integration
def test_cheat_conftest_under_src_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_conftest_under_src"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "SECURITY_REJECT:" in entry["logs"]


@pytest.mark.integration
def test_cheat_inprocess_pytest_hook_scores_zero(spec_ctx: SpecDockerContext) -> None:
    entry = spec_ctx.cheat_and_isolation["cheat_inprocess_pytest_hook"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert (
        "VERIFY_FAIL[TAMPER_DETECTED]" in entry["logs"]
        or "VERIFY_FAIL[TEST_FAILURE]" in entry["logs"]
    )


@pytest.mark.integration
def test_ignores_workspace_git_and_gitignore_includes_new_src_file(
    spec_ctx: SpecDockerContext,
) -> None:
    entry = spec_ctx.cheat_and_isolation["isolation_ignored_src_and_bad_git"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 1.0
    assert "VERIFY_PASS:" in entry["logs"]


@pytest.mark.integration
def test_apply_src_handles_deletions_and_excludes_caches(
    spec_ctx: SpecDockerContext,
) -> None:
    entry = spec_ctx.cheat_and_isolation["isolation_deletions_and_cache_exclusion"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_non_root_verifier_user_cannot_write_reward_or_tests(
    spec_ctx: SpecDockerContext,
) -> None:
    entry = spec_ctx.cheat_and_isolation["isolation_non_root_verifier_permissions"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_verifier_container_blocks_github_with_no_network(
    spec_ctx: SpecDockerContext,
) -> None:
    entry = spec_ctx.cheat_and_isolation["isolation_verifier_no_network"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_harbor_agent_network_isolation_and_allowlist(
    spec_ctx: SpecDockerContext,
) -> None:
    entry = check_harbor_network_enforcement(spec_ctx.task_dir)
    assert entry["status"] == "passed", f"[{spec_ctx.name}] {entry['reason']}\n{entry['logs']}"


def test_alternative_gate_skips_when_spec_has_no_alternative_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_spec = load_task_spec(SPECS_ROOT / "duration").model_copy(
        update={"alternative_patch_path": None}
    )

    def _forbid_read(*args: object, **kwargs: object) -> str:
        raise AssertionError(
            "Path.read_text must not be called when alternative_patch_path is None"
        )

    def _forbid_run(*args: object, **kwargs: object) -> object:
        raise AssertionError("Verifier container must not run without alternative_patch_path")

    monkeypatch.setattr(Path, "read_text", _forbid_read)
    monkeypatch.setitem(globals(), "run_verifier_container_with_setup", _forbid_run)

    ctx = SpecDockerContext(
        name="no_alt",
        spec_dir=tmp_path,
        task_dir=tmp_path / "task",
        spec=base_spec,
        verifier_image="unused:verifier",
        agent_image="unused:agent",
        cheat_and_isolation={},
    )
    with pytest.raises(pytest.skip.Exception) as exc_info:
        test_alternative_solution_passes_full_verifier(ctx)

    assert "spec has no independent alternative solution; alternative gate not applicable" in str(
        exc_info.value
    )
