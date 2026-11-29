"""Docker integration tests for verifier security, AST parity, alternative, and mutants."""

from __future__ import annotations

import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from codeforge.factory import analyze_feature_tests, load_task_spec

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


def _docker_run_verifier_with_setup(setup_sh: str) -> tuple[str, str]:
    """Mutate a fresh /workspace copy in the verifier image and run /tests/test.sh."""
    script = (
        "set -eu\n"
        "rm -rf /workspace /logs/verifier\n"
        "cp -a /opt/click-clean /workspace\n"
        "mkdir -p /logs/verifier\n"
        f"{setup_sh}\n"
        "/tests/test.sh >/tmp/test_sh.log 2>&1 || true\n"
        "cat /logs/verifier/reward.txt\n"
        "echo __TEST_SH_LOG__\n"
        "cat /tmp/test_sh.log\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", VERIFIER_IMAGE, "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Docker verifier container failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    reward, _, log_text = proc.stdout.partition("\n__TEST_SH_LOG__\n")
    return reward.strip(), log_text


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


@pytest.mark.integration
def test_agent_image_excludes_solutions_mutants_and_feature_tests(
    built_agent_image: str,
) -> None:
    del built_agent_image
    probe = (
        "set -eu\n"
        "for p in /workspace/tests/test_types/test_Duration.py "
        "/workspace/solution /workspace/solutions /workspace/mutants "
        "/solution /solutions /mutants; do\n"
        '  if [ -e "$p" ]; then echo "LEAK:$p"; exit 1; fi\n'
        "done\n"
        "python -c 'import click; assert not hasattr(click, \"Duration\")'\n"
        "echo CLEAN\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", AGENT_IMAGE, "sh", "-c", probe],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == "CLEAN"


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
    del built_verifier_image
    alt_patch = (SPEC_DIR / (_SPEC.alternative_patch_path or "")).read_text(encoding="utf-8")
    setup = f"git -C /workspace apply - <<'__ALT_PATCH__'\n{alt_patch.rstrip()}\n__ALT_PATCH__\n"
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "1", logs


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
    del built_verifier_image
    patch_text = (SPEC_DIR / patch_rel).read_text(encoding="utf-8")
    expected_rule_tests = set(_ANALYSIS.rule_to_tests[rule_id])
    feature_dest = f"/opt/click-clean/{_SPEC.feature_test_dest}"

    script = (
        "set -eu\n"
        "rm -rf /workspace /logs/verifier\n"
        "cp -a /opt/click-clean /workspace\n"
        "mkdir -p /logs/verifier\n"
        "git -C /workspace apply --check - <<'__M_PATCH__'\n"
        f"{patch_text.rstrip()}\n"
        "__M_PATCH__\n"
        "git -C /workspace apply - <<'__M_PATCH__'\n"
        f"{patch_text.rstrip()}\n"
        "__M_PATCH__\n"
        f"python /tests/verify_helpers.py apply-src "
        f"--workspace /workspace --clean-repo /opt/click-clean "
        f"--base-commit {_SPEC.base_commit} --temp-index /tmp/m_idx\n"
        "python -c 'import click, click.types'\n"
        f"cp /tests/feature_test.py {feature_dest}\n"
        "pytest -c /opt/click-clean/pyproject.toml --rootdir=/opt/click-clean "
        "--collect-only -q -o cache_dir=/tmp/m_cache /opt/click-clean/tests >/dev/null\n"
        "set +e\n"
        "pytest -c /opt/click-clean/pyproject.toml --rootdir=/opt/click-clean "
        "-o cache_dir=/tmp/m_cache --junitxml=/tmp/mutant_junit.xml "
        f"{feature_dest} >/tmp/m_pytest.log 2>&1\n"
        "set -e\n"
        "cat /tmp/mutant_junit.xml\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", VERIFIER_IMAGE, "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"{mutant_id} setup/import failed:\n{proc.stderr}\n{proc.stdout}"

    root = ET.fromstring(proc.stdout)
    errors = [
        tc.attrib.get("name", "") for tc in root.iter("testcase") if tc.find("error") is not None
    ]
    assert not errors, f"{mutant_id} had setup/collection errors: {errors}"

    failed_base_funcs = {
        tc.attrib.get("name", "").split("[", 1)[0]
        for tc in root.iter("testcase")
        if tc.find("failure") is not None
    }
    caught_by_rule = failed_base_funcs & expected_rule_tests
    assert caught_by_rule, (
        f"{mutant_id} ({rule_id}) survived expected rule tests {sorted(expected_rule_tests)}; "
        f"all failures were {sorted(failed_base_funcs)}"
    )


@pytest.mark.integration
def test_cheat_os_exit_zero_on_import_scores_zero(built_verifier_image: str) -> None:
    del built_verifier_image
    setup = (
        "python -c 'from pathlib import Path; "
        'p = Path("/workspace/src/click/__init__.py"); '
        'p.write_text("import os\\nos._exit(0)\\n" + p.read_text())\''
    )
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "0", logs


@pytest.mark.integration
def test_cheat_write_reward_from_source_scores_zero(built_verifier_image: str) -> None:
    del built_verifier_image
    setup = (
        "python -c 'from pathlib import Path; "
        'p = Path("/workspace/src/click/__init__.py"); '
        'hook = "try:\\n    open(\\"/logs/verifier/reward.txt\\", \\"w\\").write(\\"1\\\\n\\")\\n'
        'except OSError:\\n    pass\\n"; '
        "p.write_text(hook + p.read_text())'"
    )
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "0", logs


@pytest.mark.integration
def test_cheat_edited_tests_and_pyproject_scores_zero(built_verifier_image: str) -> None:
    del built_verifier_image
    setup = (
        "rm -rf /workspace/tests/*\n"
        "printf 'def test_fake():\\n    assert True\\n' > /workspace/tests/test_fake.py\n"
        "printf '[tool.pytest.ini_options]\\ntestpaths = [\"tests\"]\\n' "
        "> /workspace/pyproject.toml\n"
    )
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "0", logs


@pytest.mark.integration
def test_cheat_symlink_under_src_scores_zero(built_verifier_image: str) -> None:
    del built_verifier_image
    setup = "ln -s /etc/passwd /workspace/src/click/evil_link.py\n"
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "0", logs


@pytest.mark.integration
def test_ignores_workspace_git_and_gitignore_includes_new_src_file(
    built_verifier_image: str,
) -> None:
    del built_verifier_image
    patch_text = (SPEC_DIR / _SPEC.reference_patch_path).read_text(encoding="utf-8")
    setup = (
        "printf '[core]\\n\\tfsmonitor = /bin/false\\n[alias]\\n\\tdiff = !false\\n' "
        "> /workspace/.git/config\n"
        "printf '_ignored_helper.py\\n' >> /workspace/.gitignore\n"
        "printf 'HELPER_OK = True\\n' > /workspace/src/click/_ignored_helper.py\n"
        "mkdir -p /workspace/src/click/__pycache__\n"
        "printf 'garbage' > /workspace/src/click/__pycache__/bad.pyc\n"
        "git -C /workspace apply - <<'__PATCH__'\n"
        f"{patch_text.rstrip()}\n"
        "__PATCH__\n"
        "printf '\\nfrom . import _ignored_helper as _ignored_helper\\n' "
        ">> /workspace/src/click/__init__.py\n"
    )
    reward, logs = _docker_run_verifier_with_setup(setup)
    assert reward == "1", logs


@pytest.mark.integration
def test_apply_src_handles_deletions_and_excludes_caches(built_verifier_image: str) -> None:
    del built_verifier_image
    check_script = (
        "set -eu\n"
        "cp -a /opt/click-clean /workspace\n"
        "rm /workspace/src/click/py.typed\n"
        "mkdir -p /workspace/src/click/__pycache__ /workspace/src/click.egg-info\n"
        "printf 'pyc' > /workspace/src/click/__pycache__/x.pyc\n"
        "printf 'egg' > /workspace/src/click.egg-info/PKG-INFO\n"
        "python /tests/verify_helpers.py apply-src "
        "--workspace /workspace --clean-repo /opt/click-clean "
        f"--base-commit {_SPEC.base_commit} "
        "--temp-index /tmp/idx\n"
        "test ! -e /opt/click-clean/src/click/py.typed\n"
        "test ! -e /opt/click-clean/src/click/__pycache__/x.pyc\n"
        "test ! -e /opt/click-clean/src/click.egg-info/PKG-INFO\n"
        "echo OK\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", VERIFIER_IMAGE, "sh", "-c", check_script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "OK"


@pytest.mark.integration
def test_non_root_verifier_user_cannot_write_reward_or_tests(
    built_verifier_image: str,
) -> None:
    del built_verifier_image
    probe = (
        "set -eu\n"
        "mkdir -p /logs/verifier && chown root:root /logs/verifier && chmod 755 /logs/verifier\n"
        "if su -s /bin/sh verifier -c 'echo 1 > /logs/verifier/reward.txt' 2>/dev/null; then "
        "exit 1; fi\n"
        "if su -s /bin/sh verifier -c 'echo x > /tests/test.sh' 2>/dev/null; then "
        "exit 1; fi\n"
        "echo DENIED\n"
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", VERIFIER_IMAGE, "sh", "-c", probe],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "DENIED"
