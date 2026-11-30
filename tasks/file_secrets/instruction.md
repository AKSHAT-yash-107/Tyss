# Implement Opt-In `NAME_FILE` Environment Secret Loading for `click.Option`

Extend `click.Option` in `pallets/click` (checked out at `/workspace`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) to support reading option values from files referenced by `<ENVVAR>_FILE` environment variables when explicitly opted in.

## Requirements

Follow every numbered rule below strictly:

1. **Opt-In `allow_file_envvar` Parameter & Unchanged Default Behavior**
   - Add `allow_file_envvar: bool = False` to `click.Option.__init__` (forwarded automatically by `@click.option(..., allow_file_envvar=...)`). Store it on `self.allow_file_envvar`.
   - `allow_file_envvar` must be a `bool`; passing any other type raises `TypeError`.
   - Behavior is completely unchanged unless enabled: when `allow_file_envvar=False` (the default), `<NAME>_FILE` environment variables are ignored and never opened.
   - `Option.to_info_dict()` output must remain completely unchanged (same keys and values, no new `allow_file_envvar` key) even when `allow_file_envvar=True`.

2. **Resolution Order, First-File Semantics, Precedence, and ParameterSource**
   - Candidate environment variable names are formed in exact Click order: explicit `self.envvar` (`str` or sequence elements in listed order), followed by the autoenv name `{ctx.auto_envvar_prefix}_{self.name.upper()}` when `self.allow_from_autoenv` is `True`, `ctx.auto_envvar_prefix` is not `None`, and `self.name` is set (omitting duplicates).
   - **Resolution order:** First check **all** direct names (`os.environ.get(name)`) in listed order (explicit `envvar` entries, then autoenv); the first non-empty direct value wins. Only if **every** direct name is unset or empty (`""`), check `<NAME>_FILE` in `os.environ` for the exact same candidate names in the exact same order.
   - The **first non-empty** `<NAME>_FILE` wins (an empty `<NAME>_FILE=""` is treated as unset and skipped). If reading, decoding, or validating the winning `<NAME>_FILE` fails, raise `BadParameter` immediately—do **not** fall back to any later `<NAME>_FILE` candidate, `default_map`, or `default`.
   - **Full precedence:** `CLI option > direct <NAME> envvar > <NAME>_FILE > default_map > default`. If the CLI option or a direct `<NAME>` envvar supplies the value, `<NAME>_FILE` is never opened or read.
   - A value loaded from `<NAME>_FILE` records `ParameterSource.ENVIRONMENT` in `ctx.get_parameter_source(self.name)`, so interactive prompting (`prompt=...`) does not run.

3. **Binary File Reading, CRLF Preservation, Single Trailing Newline, UTF-8 BOM, and Relative Paths**
   - Resolve relative `<NAME>_FILE` paths from the current working directory (`open(..., "rb")`).
   - Read raw bytes so CRLF (`\r\n`) inside the file is **not** silently translated to LF (`\n`).
   - Decode strictly as UTF-8 (`errors="strict"`), preserving any leading UTF-8 BOM (`\ufeff`).
   - Strip **at most one** trailing newline sequence (`\r\n` if the decoded text ends with `\r\n`, otherwise `\n` if it ends with `\n`). Preserve all leading whitespace, internal newlines/`\r\n`, and any remaining trailing newlines.

4. **Missing, Unreadable, Invalid-Encoding, Empty Files & `ctx.resilient_parsing`**
   - Missing paths, directories, or other `OSError` failures when reading the winning `<NAME>_FILE` must fail cleanly with `BadParameter`.
   - Invalid UTF-8 byte sequences (`UnicodeDecodeError`) must fail cleanly with `BadParameter`.
   - An empty file (`0` bytes, or `""` after stripping at most one trailing `\r\n` or `\n` such as a single-newline file) must fail cleanly with `BadParameter`.
   - When `ctx.resilient_parsing` is `True` (e.g., shell completion), file errors (missing, unreadable, invalid UTF-8, or empty) must **not** raise; treat the file value as unset (`None`) without trying subsequent `<NAME>_FILE` candidates. Note that in Click `8.5.1`, `Option.consume_value` executes outside `handle_parse_result`'s `process_value` exception guard, so `resilient_parsing` must suppress file errors inside envvar/file resolution.

5. **Error Redaction & Exception Cause Suppression**
   - File contents read from `<NAME>_FILE` must **never** appear in the raised `BadParameter.message`, `BadParameter.format_message()`, or CLI stdout/stderr output.
   - Every `BadParameter` raised from `<NAME>_FILE` failures—both during file reading/decoding/empty-file checks and during downstream `ParamType` / `nargs` conversion (`type_cast_value`) of `<NAME>_FILE`-sourced values—must have `__cause__ is None` and suppressed context (`raise BadParameter(...) from None`).
   - User-defined `callback` functions are out of scope for error redaction.

6. **`multiple=True`, `nargs`, Non-Boolean Flags, and Import Allowlist Compatibility**
   - Values loaded from `<NAME>_FILE` must pass through `Option.value_from_envvar` downstream handling cleanly: splitting via `self.type.split_envvar_value(rv)` when `multiple=True` or `nargs != 1` (and batching when both), as well as Click's non-boolean flag handling.
   - Keep `import click` compliant with Click's import allowlist (`tests/test_imports.py`); do not introduce disallowed top-level imports into `click`.
