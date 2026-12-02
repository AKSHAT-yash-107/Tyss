# Implement `min_count` and `max_count` for `click.Option`

Extend `click.Option` in `pallets/click` (checked out at `/workspace`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) to accept optional `min_count` and `max_count` integer bounds limiting how many times a `multiple=True` option may be supplied.

## Requirements

Follow every numbered rule below strictly:

1. **Opt-In & Constructor Validation**
   - `click.Option.__init__` accepts `min_count: int | None = None` and `max_count: int | None = None` (forwarded automatically by `@click.option(..., min_count=..., max_count=...)`) and stores them on `self.min_count` and `self.max_count`. When both are `None`, behavior is completely unchanged.
   - Type checks run before range checks: passing a `bool`, any non-`int` (when not `None`), or passing non-`None` `min_count`/`max_count` when `multiple=False` (including `count=True` options) raises `TypeError` before any `ValueError` range check.
   - Range checks run after type checks: passing `min_count < 0`, `max_count < 0`, or `min_count > max_count` raises `ValueError`.

2. **Occurrence Counting, Inclusive Bounds, & Exact `BadParameter` Errors**
   - Count equals the number of occurrences (`len(value)`) in the converted tuple after `type_cast_value` — so with `multiple=True, nargs=2`, passing the option twice yields count `2` (two tuples), not `4`.
   - Both bounds are inclusive: `count == min_count` and `count == max_count` (including `min_count == max_count`) succeed.
   - When `min_count is not None` and `count < min_count`, raise `BadParameter` (`ctx=ctx, param=self`, CLI exit code `2`) with the exact message: `Requires at least {min_count} occurrence(s), got {count}.`
   - When `max_count is not None` and `count > max_count`, raise `BadParameter` (`ctx=ctx, param=self`, CLI exit code `2`) with the exact message: `Allows at most {max_count} occurrence(s), got {count}.`

3. **Value Sources & Absent Optional Behavior**
   - When the option is completely absent (`UNSET`: no CLI flag, `envvar`, `default`, or `default_map`) and `required=False`, no count error is raised and the parameter resolves to `()`. When absent and `required=True`, Click raises `MissingParameter`.
   - Whenever values are supplied from CLI arguments, split `envvar` values, a non-empty explicit `default`, an explicit empty `default` (`default=()`/`default=[]`) with `required=False`, or non-`None` sequence values in `default_map`, `min_count` and `max_count` apply to the converted tuple length.
   - `default=None`, `None` values in `default_map`, and `required=True` combined with an explicit empty `default` are left unspecified.

4. **Execution Order (Type Conversion -> Count Validation -> Callback)**
   - Element type conversion (`type_cast_value`) executes first so invalid element inputs (e.g., `type=int` given non-integer text) fail with the type conversion error rather than a count error.
   - Count validation executes after type conversion and before any option `callback`, so the callback never runs when the tuple count violates `min_count` or `max_count`.

5. **Resilient Parsing (Shell Completion)**
   - When `ctx.resilient_parsing` is `True` (via `make_context(..., resilient_parsing=True)` or `ShellComplete` completions), parsing raises nothing even if occurrence counts violate `min_count` or `max_count`. (Note: `R5` has no standalone mutant because `Parameter.handle_parse_result` already suppresses exceptions raised during `process_value` whenever `ctx.resilient_parsing` is `True`.)

6. **No Introspection or Help Leakage & Import Compatibility**
   - `Option.to_info_dict()` and `Context.to_info_dict()` remain completely unchanged: neither `min_count` nor `max_count` is added.
   - `--help` output, `Option.get_help_spec(ctx)`, `Option.get_help_record(ctx)`, `Option.get_help_extra(ctx)`, and `show_default` (`True`, custom string, `ctx.show_default=True`) are identical with or without `min_count`/`max_count`.
   - Keep `import click` compliant with Click's import allowlist (`tests/test_imports.py`); do not introduce disallowed top-level module imports into `click`.
