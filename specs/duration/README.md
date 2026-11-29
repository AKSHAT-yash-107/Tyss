# Duration Task Specification & Verifier Security Architecture

## Overview

`specs/duration/` is the editable source of truth for the `duration` Harbor task targeting `pallets/click` `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`). Never hand-edit `tasks/duration/`; rebuild it from `specs/duration/` via `codeforge.factory.builder`.

## Verifier Isolation & Security Model

1. **Separate verifier container (`[verifier] environment_mode = "separate"`):**
   Harbor exports the agent's `/workspace` as an artifact and re-materializes it at `/workspace` inside a dedicated verifier container that keeps an untouched baseline Click checkout at `/opt/click-clean`.
2. **Untrusted `/workspace/.git` never used:**
   `tests/test.sh` diffs `/workspace/src` against `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` using `GIT_DIR=/opt/click-clean/.git`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, an ephemeral `GIT_INDEX_FILE`, and `--work-tree=/workspace`. Neither `/workspace/.git` nor its config/hooks is ever read.
3. **Strict `src/`-only file sanitization:**
   - Rejects any symlink at `/workspace`, `/workspace/src`, or anywhere beneath `/workspace/src`.
   - Allows modifications, deletions, and newly added regular files under `/workspace/src` even if matched by `.gitignore` (`git add -f`).
   - Excludes caches and build outputs (`__pycache__`, `*.pyc`, `*.pyo`, `*.pyd`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.egg-info`, `build`, `dist`, `.git`).
   - Never applies changes outside `src/`, so agent edits to `tests/`, `pyproject.toml`, or `conftest.py` have no effect.
4. **Privilege separation & completion verification:**
   - `/logs/verifier` and `/tests` are owned by `root` and non-writable by the unprivileged `verifier` user (`UID 1001`).
   - `pytest` executes as `verifier` and writes JUnit XML to an ephemeral `verifier`-owned report path.
   - Only root-owned `test.sh` writes `/logs/verifier/reward.txt`, and awards `1` only when:
     - `pytest` exits `0`,
     - the JUnit XML report parses cleanly with `0` errors and `0` failures,
     - every expected feature test from `/tests/test_duration.py` is recorded as passed (not skipped/omitted),
     - the total executed test count reaches at least the baked baseline Click suite count plus all expected feature tests (and skips do not exceed the baseline skip count).
     - Consequently, early termination tricks such as `os._exit(0)` on import score `0`.

## Documented Remaining In-Process Cheating Risks

Because Click source code runs inside the same Python process as `pytest`, full OS-level isolation of individual test assertions is not active during `pytest` execution. The following residual in-process attack vectors remain out of scope for the current verifier and would require process-per-test or out-of-process IPC evaluation to eliminate:

- **JUnit XML / pytest hook monkeypatching:** Malicious `click` code imported during collection or testing could monkeypatch `_pytest.junitxml.LogXML`, `pytest` session hooks, or `sys.exit` in memory to forge passing JUnit entries or skip real assertions.
- **Direct overwrite of `/tmp/pytest-report/junit.xml`:** Because `pytest` runs as user `verifier` and must write JUnit XML to a `verifier`-writable location, imported code runs under the same UID and could overwrite or forge that report file unless written over a write-only pipe or read from an isolated subprocess.
- **In-memory test module mutation:** Code imported from `/opt/click-clean/src` can inspect loaded `sys.modules["test_*"]` objects or alter `tests` functions in memory during execution.
- **Background threads/subprocesses left behind as UID `verifier`:** Background CPU/memory activity from imported code runs in the `verifier` container until `pytest` exits or times out.
