# Duration Task Specification & Verifier Security Architecture

## Overview

`specs/duration/` is the editable source of truth for the `duration` Harbor task targeting `pallets/click` `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`). Never hand-edit `tasks/duration/`; rebuild it from `specs/duration/` via `codeforge build-task duration`.

## Alternative Solution Provenance

- **File:** `specs/duration/solutions/alternative.patch`
- **Author & Independence:** Written by this Antigravity (Gemini) assistant session from `instruction.md` using a distinct character-by-character scanner (`_scan_duration_expression`) and `decimal.Decimal` (`ROUND_HALF_EVEN`) arithmetic rather than regex tokenization and `fractions.Fraction`. **Not independent**: the author session had already seen `specs/duration/solution.patch`.
- **Isolation:** Neither `specs/duration/solutions/alternative.patch` nor `specs/duration/mutants/` is included in `tasks/duration/` or copied into the Docker agent image.

## Mutants (`M1`–`M7`)

Rules `R1`–`R7` have complete patches from base commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` with a single targeted defect under `specs/duration/mutants/`:

- `M1` -> `R1`: sets `Duration.name = "dur"` instead of `"duration"`.
- `M2` -> `R2`: omits `min > max` validation in `Duration.__init__`.
- `M3` -> `R3`: omits `"wk"` and `"wks"` unit aliases.
- `M4` -> `R4`: truncates sub-microseconds (`int(total_us)`) instead of `ROUND_HALF_EVEN`.
- `M4_order` -> `R4`: rejects non-descending compound unit scales (`"30m1h"`).
- `M4_overflow` -> `R4`: clamps overflowing values to `timedelta.max` instead of failing with `BadParameter`.
- `M4_invalid` -> `R4`: allows whitespace after leading `+` (`"+ 30s"`).
- `M5` -> `R5`: returns `timedelta` directly in `convert()` without sign/zero/bounds checks.
- `M6` -> `R6`: returns raw `timedelta` for `min`/`max` in `to_info_dict()`.
- `M7` -> `R7`: sets `envvar_list_splitter = ","` instead of inheriting `None`.
- `R8` (no mutant): CLI `@click.option`, `@click.argument`, `multiple=True`, `default=...`, and `[default: ...]` help rendering for `show_default=True` depend on core `click.core` (`Option` / `Argument` / `Parameter.get_help_extra`) rather than `Duration`-only code; any `Duration`-side change breaking `R8` cleanly would either break `__call__` artificially or break `R1`–`R7` as well. `R8` behavior is verified by `test_cli_option_argument_and_show_default`.

## Verifier Isolation & Security Model

1. **Separate verifier container (`[verifier] environment_mode = "separate"`):**
   Harbor exports the agent's `/workspace` as an artifact and re-materializes it at `/workspace` inside a dedicated verifier container holding an untouched baseline checkout.
2. **Untrusted `/workspace/.git` never used:**
   `tests/test.sh` diffs `/workspace/src` against `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` using `GIT_DIR=/opt/click-clean/.git`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, an ephemeral `GIT_INDEX_FILE`, and `--work-tree=/workspace`.
3. **Trusted build-time expected IDs with AST-vs-collection parity:**
   During `tests/Dockerfile` build, `/opt/baseline-junit.xml` and `/opt/expected-feature-tests.json` are generated solely from the clean baseline repo and trusted feature tests; image build fails if static AST counts and `pytest --collect-only` disagree.
4. **Strict `src/`-only sanitization & privilege separation:**
   - Rejects any symlink under `/workspace/src/`, allows additions (even if `.gitignore`d) and deletions across regular source files, excludes caches/build outputs, and ignores edits outside `src/`.
   - Runs `pytest` as UID `verifier` (`1001`) while root owns `/logs/verifier` and `/tests`.
   - Awards `1` only when `pytest` exits `0` AND JUnit XML confirms zero failures/errors and full completion of baseline + feature tests.

## Documented Remaining In-Process Cheating Risks

Because Click source code runs inside the same Python interpreter process as `pytest`, the following residual in-process attack vectors remain out of scope for this verifier and would require process-per-test or IPC isolation to eliminate:

- Monkeypatching `_pytest.junitxml.LogXML`, `pytest` session hooks, or `sys.exit` in memory after `click` is imported.
- Overwriting the `verifier`-owned `/tmp/pytest-*/report/junit.xml` file from imported Python code before `pytest` finishes.
- Mutating loaded test modules or assertions in `sys.modules` in memory.
- Leaving background threads/subprocesses running as UID `verifier` until `pytest` exits or times out.
