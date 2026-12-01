# Implement `deprecated_alias` for `click.Option`

Extend `click.Option` in `pallets/click` (checked out at `/workspace`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) to accept a `deprecated_alias` parameter listing legacy option spellings that continue to work while emitting a deprecation warning pointing to the canonical option name.

## Requirements

Follow every numbered rule below strictly:

1. **Opt-In `deprecated_alias` Parameter & Validation**
   - `click.Option.__init__` accepts `deprecated_alias: cabc.Sequence[str] | None = None` (forwarded automatically by `@click.option(..., deprecated_alias=...)`). Store the normalized list on `self.deprecated_alias` (`[]` when `None`).
   - Passing a bare `str`/`bytes`, a non-sequence object, or any non-`str` item raises `TypeError`.
   - Passing an empty string, an option containing whitespace, slash/semicolon boolean-split syntax, an option missing a non-alphanumeric prefix, or an alias that duplicates any flag in `self.opts` or `self.secondary_opts` raises `ValueError`.
   - Duplicate entries inside `deprecated_alias` are deduplicated while preserving first-seen order. When omitted, `None`, or `[]`, option behavior is completely unchanged.

2. **Alias Resolution, Warning Message Format, & Timing**
   - Every flag in `deprecated_alias` parses into the canonical option parameter across long options (`--old val`, `--old=val`), short options (`-O val`, `-Oval`, stacked short flags), boolean/valued flags (`is_flag=True`, `flag_value`), `multiple=True`, `count=True`, `nargs`, `is_eager=True`, `expose_value=False`, and `ctx.token_normalize_func`.
   - Whenever a CLI invocation supplies an option via one of its `deprecated_alias` flags (and `not ctx.resilient_parsing`), emit to `stderr` via `click.echo(style(message, fg="red"), err=True)`:
     `DeprecationWarning: Option '{alias}' is deprecated; use '{canonical}' instead.`
     where `{canonical}` is the first `--...` flag in `self.opts` (or `self.opts[0]` when only short flags exist).
   - Emit the alias warning before parameter `process_value`/type-conversion errors so invalid values passed to a deprecated alias still print the deprecation warning before raising `BadParameter`.
   - Supplying the option via canonical flags, `default`, `default_map`, or `envvar`, or parsing under `ctx.resilient_parsing=True`, must never emit an alias deprecation warning.

3. **Interaction with Existing `deprecated` Parameter & Option Validation**
   - Setting `deprecated_alias` when `deprecated=False` marks only the aliases deprecated, not the canonical option: `required=True` and `prompt=...` are allowed with `deprecated_alias`, canonical `--help` receives no `(DEPRECATED)` label, and invoking the canonical option emits no warning.
   - When both `deprecated` (`True` or non-empty `str`) and `deprecated_alias` are set, all existing `deprecated` rules remain intact (`required=True` and `prompt=...` raise `ValueError`, `(DEPRECATED...)` appears in help, canonical invocation emits Click's option deprecation warning), and invoking via a `deprecated_alias` emits both the alias warning pointing to `{canonical}` and Click's option-level `DeprecationWarning`.

4. **`to_info_dict()` Output Unaffected**
   - `Option.to_info_dict()` and `Context.to_info_dict()` must produce output identical to the same option without `deprecated_alias`: no `deprecated_alias` key may be added, and `opts`, `secondary_opts`, `help`, `default`, `flag_value`, `is_flag`, `count`, and `hidden` remain untouched.

5. **Canonical Help Text & `show_default` Unaffected**
   - Deprecated aliases must never appear in `--help`, `Option.get_help_spec(ctx)`, `Option.get_help_record(ctx)`, or `Option.get_error_hint(ctx)`.
   - `show_default` (`True`, custom string, `ctx.show_default=True`, and boolean secondary flags) must produce identical help formatting and `Option.get_help_extra(ctx)` output with or without `deprecated_alias`.

6. **Multiple Aliases, Precedence, & Import Allowlist Compatibility**
   - Multiple short and/or long aliases in `deprecated_alias` all work and may be mixed in a single invocation (`multiple=True`, `count=True`), collecting all values while emitting at most one warning per distinct deprecated alias used in that invocation.
   - Passing a deprecated alias records `ParameterSource.COMMANDLINE` and overrides `envvar`, `default_map`, and `default`.
   - Keep `import click` compliant with Click's import allowlist (`tests/test_imports.py`); do not introduce disallowed top-level imports into `click`.
