# File Secrets Spec Notes

## Purpose
Tests opt-in `<NAME>_FILE` environment-variable secret/file loading on `click.Option` for `pallets/click` `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).

## Provenance
- **Reference (`solution.patch`):** Implemented directly on `src/click/core.py` using `open(..., "rb")` and `ctx._file_envvar_sources` tracking.
- **Alternative (`solutions/alternative.patch`):** Authored by Antigravity (Gemini session; **not independent**, authored after `solution.patch`) using module-level helpers (`_load_envvar_secret_file`, `os.open` with `O_BINARY`, `codecs.decode`, and `weakref.WeakKeyDictionary`).

## Mutants
- `M1` (`R1`): Ignores `allow_file_envvar=False` (breaks opt-in).
- `M2_precedence` (`R2`): Checks `NAME_FILE` before direct `NAME` envvar.
- `M2_fallback` (`R2`): Catches failing first `NAME_FILE` and falls through to the second `NAME_FILE`.
- `M3` (`R3`): Uses `.rstrip("\r\n")` instead of stripping at most one trailing `\r\n` or `\n`.
- `M4_empty` (`R4`): Allows empty files instead of raising `BadParameter`.
- `M4_resilient` (`R4`): Fails to suppress `OSError` when `ctx.resilient_parsing=True`.
- `M5` (`R5`): Leaves `ParamType` conversion `BadParameter` unredacted for `NAME_FILE` values.
- `M6` (`R6`): Bypasses `split_envvar_value` for `NAME_FILE` values on `multiple=True`/`nargs != 1`.
