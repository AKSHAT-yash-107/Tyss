"""Docker integration tests for separate verifier security and cheat resistance."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TASK_DIR = PROJECT_ROOT / "tasks" / "duration"
VERIFIER_IMAGE = "codeforge-duration-verifier:test"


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
        [
            "docker",
            "build",
            "-t",
            VERIFIER_IMAGE,
            str(TASK_DIR / "tests"),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Failed to build verifier image:\n{proc.stdout}\n{proc.stderr}")
    return VERIFIER_IMAGE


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
    patch_text = (PROJECT_ROOT / "specs" / "duration" / "solution.patch").read_text(
        encoding="utf-8"
    )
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
    # Delete a non-exported or tracked file and verify apply-src propagates the deletion
    # to /opt/click-clean while NOT copying __pycache__/.pyc artifacts.
    check_script = (
        "set -eu\n"
        "cp -a /opt/click-clean /workspace\n"
        "rm /workspace/src/click/py.typed\n"
        "mkdir -p /workspace/src/click/__pycache__ /workspace/src/click.egg-info\n"
        "printf 'pyc' > /workspace/src/click/__pycache__/x.pyc\n"
        "printf 'egg' > /workspace/src/click.egg-info/PKG-INFO\n"
        "python /tests/verify_helpers.py apply-src "
        "--workspace /workspace --clean-repo /opt/click-clean "
        "--base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 "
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
