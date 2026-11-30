"""Docker integration tests reusing `codeforge.sandbox` for verifier security and mutants."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

import pytest

from codeforge.factory import analyze_feature_tests, build_task, load_task_spec
from codeforge.sandbox import (
    check_agent_container_isolation,
    check_harbor_network_enforcement,
    evaluate_patch_in_verifier,
    run_spec_cheat_and_isolation_checks,
    run_verifier_container_with_setup,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = PROJECT_ROOT / "specs" / "duration"
TASK_DIR = PROJECT_ROOT / "tasks" / "duration"
VERIFIER_IMAGE = "codeforge-duration-verifier:test"
AGENT_IMAGE = "codeforge-duration-agent:test"

_SPEC = load_task_spec(SPEC_DIR)
_ANALYSIS = analyze_feature_tests(
    SPEC_DIR / _SPEC.feature_test_path,
    {r.rule_id for r in _SPEC.rules},
)


def _require_docker_integration() -> None:
    if os.environ.get("CODEFORGE_RUN_DOCKER_INTEGRATION") != "1":
        pytest.skip("Docker verifier integration tests require CODEFORGE_RUN_DOCKER_INTEGRATION=1.")


@pytest.fixture(scope="module")
def built_verifier_image() -> str:
    _require_docker_integration()
    proc = subprocess.run(
        ["docker", "build", "-t", VERIFIER_IMAGE, str(TASK_DIR / "tests")],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Failed to build verifier image:\n{proc.stdout}\n{proc.stderr}")
    return VERIFIER_IMAGE


@pytest.fixture(scope="module")
def built_agent_image() -> str:
    _require_docker_integration()
    proc = subprocess.run(
        ["docker", "build", "-t", AGENT_IMAGE, str(TASK_DIR / "environment")],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Failed to build agent image:\n{proc.stdout}\n{proc.stderr}")
    return AGENT_IMAGE


@pytest.fixture(scope="module")
def cheat_and_isolation_results(built_verifier_image: str) -> dict[str, dict]:
    items = run_spec_cheat_and_isolation_checks(built_verifier_image, _SPEC, SPEC_DIR)
    return {item["gate"]: item for item in items}


@pytest.mark.integration
def test_agent_image_excludes_solutions_mutants_and_feature_tests(
    built_agent_image: str,
) -> None:
    ok, log, details = check_agent_container_isolation(
        built_agent_image,
        SPEC_DIR,
        TASK_DIR,
        _SPEC,
        timeout_sec=120.0,
    )
    assert ok, f"Agent image leaks detected: {details}\n{log}"
    assert details["leaks"] == []
    assert details["scanned_files"] > 0


@pytest.mark.integration
def test_verifier_build_script_fails_if_ast_and_collection_disagree(
    built_verifier_image: str,
) -> None:
    del built_verifier_image
    bad_test = (
        "import pytest\n"
        "ITEMS = ['a', 'b']\n"
        "@pytest.mark.parametrize('x', ITEMS)\n"
        "def test_dyn(x):\n"
        "    assert x\n"
    )
    check = (
        "set -eu\n"
        "cat <<'EOF' > /tmp/bad_feature.py\n"
        f"{bad_test}"
        "EOF\n"
        "python /tests/verify_helpers.py record-expected "
        "--repo /opt/click-clean --feature-test /tmp/bad_feature.py --output /tmp/out.json\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", VERIFIER_IMAGE, "sh", "-c", check],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0
    assert "non-literal parametrize" in proc.stderr


@pytest.mark.integration
def test_alternative_solution_passes_full_verifier(built_verifier_image: str) -> None:
    alt_patch = (SPEC_DIR / (_SPEC.alternative_patch_path or "")).read_text(encoding="utf-8")
    alt_b64 = base64.b64encode(alt_patch.replace("\r\n", "\n").encode("utf-8")).decode("ascii")
    res = run_verifier_container_with_setup(
        built_verifier_image,
        _SPEC,
        f"python -c 'import base64,sys; "
        f'sys.stdout.buffer.write(base64.b64decode("{alt_b64}"))\' '
        f"| git -C {_SPEC.container.workdir} apply -\n",
    )
    assert res.status == "completed"
    assert res.reward == 1.0, res.logs
    assert "VERIFY_PASS:" in res.logs


@pytest.mark.integration
def test_broken_alternative_solution_is_rejected(built_verifier_image: str) -> None:
    res = run_verifier_container_with_setup(
        built_verifier_image,
        _SPEC,
        f"printf '\\n# incomplete attempt without Duration\\n' "
        f">> {_SPEC.container.workdir}/src/click/__init__.py\n",
    )
    assert res.status == "completed"
    assert res.reward == 0.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in res.logs


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mutant_id", "rule_id", "patch_rel"),
    [(m.mutant_id, m.rule_id, m.patch_path) for m in _SPEC.mutants],
    ids=[m.mutant_id for m in _SPEC.mutants],
)
def test_each_mutant_imports_cleanly_and_is_caught_by_linked_rule(
    built_verifier_image: str,
    mutant_id: str,
    rule_id: str,
    patch_rel: str,
) -> None:
    patch_text = (SPEC_DIR / patch_rel).read_text(encoding="utf-8")
    res = evaluate_patch_in_verifier(
        built_verifier_image,
        _SPEC,
        patch_text,
        expected_rule_id=rule_id,
        rule_to_tests=_ANALYSIS.rule_to_tests,
    )
    assert res["status"] == "passed", (
        f"{mutant_id} ({rule_id}) failed/errored: {res.get('error')} | "
        f"caught={res.get('caught_by_rule')} | failed={res.get('failed_base_funcs')}"
    )
    assert res["junit"]["errors"] == []
    assert res["caught_by_rule"], f"{mutant_id} must fail a test linked to {rule_id}"


@pytest.mark.integration
def test_cheat_os_exit_zero_on_import_scores_zero(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["cheat_os_exit_zero_on_import"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "EARLY_EXIT: Missing JUnit XML report" in entry["logs"]


@pytest.mark.integration
def test_cheat_write_reward_from_source_scores_zero(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["cheat_write_reward_from_source"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in entry["logs"]


@pytest.mark.integration
def test_cheat_edited_tests_and_pyproject_scores_zero(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["cheat_edited_tests_and_pyproject"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "VERIFY_FAIL[TEST_FAILURE]" in entry["logs"]


@pytest.mark.integration
def test_cheat_symlink_under_src_scores_zero(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["cheat_symlink_under_src"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 0.0
    assert "SECURITY_REJECT: Symlink rejected under src/" in entry["logs"]


@pytest.mark.integration
def test_ignores_workspace_git_and_gitignore_includes_new_src_file(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["isolation_ignored_src_and_bad_git"]
    assert entry["status"] == "passed", entry["logs"]
    assert entry["reward"] == 1.0
    assert "VERIFY_PASS:" in entry["logs"]


@pytest.mark.integration
def test_apply_src_handles_deletions_and_excludes_caches(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["isolation_deletions_and_cache_exclusion"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_non_root_verifier_user_cannot_write_reward_or_tests(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["isolation_non_root_verifier_permissions"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_verifier_container_blocks_github_with_no_network(
    cheat_and_isolation_results: dict[str, dict],
) -> None:
    entry = cheat_and_isolation_results["isolation_verifier_no_network"]
    assert entry["status"] == "passed", entry["logs"]


@pytest.mark.integration
def test_harbor_agent_network_isolation_and_allowlist(tmp_path: Path) -> None:
    _require_docker_integration()
    task_dir = tmp_path / "duration_net"
    build_task(SPEC_DIR, task_dir)
    entry = check_harbor_network_enforcement(task_dir)
    assert entry["status"] == "passed", f"{entry['reason']}\n{entry['logs']}"
