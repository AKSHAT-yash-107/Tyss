# Implement `click.Duration` Parameter Type

Implement a `Duration` parameter type for `pallets/click` (checked out at `/workspace`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) that parses human-readable duration strings and `datetime.timedelta` values into non-negative `datetime.timedelta` objects.

## Requirements

Follow every numbered rule below strictly:

1. **Class Definition & Public Export**
   - Define `Duration` in `src/click/types.py` as a subclass of `ParamType[timedelta]` with `name = "duration"`.
   - Export `Duration` from `src/click/__init__.py` as `click.Duration`.
   - Keep `import click` compliant with Click's existing import-allowlist test (`tests/test_imports.py`): do not introduce disallowed top-level module imports into `click`.

2. **Initializer Signature & Argument Validation**
   - Signature:
     `Duration(min: timedelta | str | None = None, max: timedelta | str | None = None, allow_zero: bool = True, default_unit: str | None = "s")`
   - `allow_zero` must be a `bool`; passing any other type raises `TypeError`. Store on `self.allow_zero`.
   - `default_unit` must be `None` or a supported case-insensitive unit alias (with surrounding whitespace trimmed). Passing a non-`str` / non-`None` value raises `TypeError`; passing an empty or unrecognized string raises `ValueError`. Store the normalized canonical short unit string (`"w"`, `"d"`, `"h"`, `"m"`, `"s"`, or `"ms"`) or `None` on `self.default_unit`.
   - `min` and `max` may each be `None`, `datetime.timedelta`, or a valid duration `str` (parsed using the same unit rules and `default_unit` setting). Passing any other type raises `TypeError`. Passing a negative `timedelta`, invalid duration string, or overflowing value raises `ValueError`.
   - Store resolved bounds on `self.min` and `self.max` as `timedelta | None`.
   - If both `min` and `max` are set and `self.min > self.max`, raise `ValueError`. Equality (`min == max`) is allowed; bounds are **inclusive** (`min <= value <= max`).

3. **Supported Units (Case-Insensitive)**
   - Weeks (`604,800` seconds): `"w"`, `"wk"`, `"wks"`, `"week"`, `"weeks"`
   - Days (`86,400` seconds): `"d"`, `"day"`, `"days"`
   - Hours (`3,600` seconds): `"h"`, `"hr"`, `"hrs"`, `"hour"`, `"hours"`
   - Minutes (`60` seconds): `"m"`, `"min"`, `"mins"`, `"minute"`, `"minutes"`
   - Seconds (`1` second): `"s"`, `"sec"`, `"secs"`, `"second"`, `"seconds"`
   - Milliseconds (`0.001` seconds): `"ms"`, `"msec"`, `"msecs"`, `"millisecond"`, `"milliseconds"`

4. **Duration String Grammar, Ordering, Spaces, Decimals, Rounding, and Overflow**
   - Leading and trailing whitespace is trimmed.
   - An optional single leading `+` immediately before the first digit or `.` is accepted (`"+30s"`, `"+.5"`), while `"+ 30s"` and any `-` sign anywhere fail with `BadParameter`. Empty or whitespace-only strings fail with `BadParameter`.
   - Number syntax accepts ASCII digits only (`[0-9]`): integers (`10`), standard decimals (`1.5`), leading-dot decimals (`".5"`), and trailing-dot decimals (`"1."`). Bare `"."`, underscores (`1_000`), scientific notation (`1e3`), `nan`, `inf`, and non-ASCII digits fail with `BadParameter`.
   - Whitespace between a number and its unit is allowed (`"10 s"`, `"500 ms"`, `"1 h 30 m"`). Adjacent `<number><unit>` tokens may appear with or without separating whitespace (`"1h30m"`, `"1h 30m"`).
   - **Unit order and repeated units:** Units in a compound expression may appear in any order (`"30m1h"` equals `"1h30m"`), and units may repeat (`"1h30m15m"` equals `timedelta(hours=1, minutes=45)`); all components sum additively.
   - **Bare numbers:** A bare number without a unit is allowed only when it constitutes the entire trimmed input (`"30"`, `".5"`, `"1."`, `"+2.5"`). When `self.default_unit` is set, the bare number is interpreted in that unit; when `self.default_unit is None`, bare numbers fail with `BadParameter`. Compound strings where any token omits a unit (e.g., `"1m 30"`, `"1h 2m 3"`) fail with `BadParameter`.
   - **Sub-microsecond rounding:** Compute the sum in exact decimal microseconds and round to the nearest integer microsecond using Python's round-half-to-even (`ROUND_HALF_EVEN`), e.g. `"0.0000004s"` -> `timedelta(0)`, `"0.0000006s"` -> `timedelta(microseconds=1)`, `"0.0005ms"` -> `timedelta(0)`, `"0.0015ms"` -> `timedelta(microseconds=2)`. If rounding yields `timedelta(0)` while `allow_zero=False`, raise `BadParameter`.
   - **Huge / overflowing values:** The `datetime.timedelta.max` overflow limit applies **after** sub-microsecond `ROUND_HALF_EVEN` rounding: any string whose rounded value is `<= datetime.timedelta.max` succeeds (e.g., `"999999999d 23h 59m 59s 999.9994ms"` rounds down to `datetime.timedelta.max`), while any string whose rounded value exceeds `datetime.timedelta.max` (including exact half-microsecond ties above odd `datetime.timedelta.max`, e.g., `"999999999d 23h 59m 59s 999.9995ms"` and `"999999999d 23h 59m 59s 999.9996ms"`) must fail cleanly with `BadParameter` (`self.fail(..., param, ctx)`), never raising an uncaught `OverflowError`.

5. **`timedelta` and Other Input Values in `convert(value, param, ctx)`**
   - Only `str` and `datetime.timedelta` values are accepted; other types (including `int`, `float`, `bool`) fail with `BadParameter`.
   - `datetime.timedelta` inputs follow the exact same sign, `allow_zero`, and inclusive `min`/`max` rules as parsed strings: negative values fail with `BadParameter`, `timedelta(0)` fails when `allow_zero=False`, and values `< self.min` or `> self.max` fail with `BadParameter`.

6. **`to_info_dict()` Contract**
   - Return a JSON-serializable dictionary merging `super().to_info_dict()` (`"param_type": "Duration"`, `"name": "duration"`) with exact keys and value formats:
     - `"min"`: `self.min.total_seconds()` (`float`) if `self.min is not None` else `None`
     - `"max"`: `self.max.total_seconds()` (`float`) if `self.max is not None` else `None`
     - `"allow_zero"`: `self.allow_zero` (`bool`)
     - `"default_unit"`: `self.default_unit` (normalized canonical short unit `str`, or `None`)

7. **Environment Variables with `multiple=True`**
   - `Duration` inherits `ParamType.split_envvar_value` unchanged (`envvar_list_splitter = None`, splitting on whitespace only when `multiple=True`).
   - With `multiple=False`, `ENVVAR="2d 4h"` passes `"2d 4h"` intact and produces `timedelta(days=2, hours=4)`.
   - With `multiple=True`, Click splits `ENVVAR="2d 4h"` on whitespace into `["2d", "4h"]`, producing `(timedelta(days=2), timedelta(hours=4))`; space-free tokens such as `"2d4h 1h30m"` yield `(timedelta(days=2, hours=4), timedelta(hours=1, minutes=30))`.

8. **CLI Options, Arguments, Defaults, and `show_default` Help Format**
   - Work cleanly with `@click.option`, `@click.argument`, `multiple=True`, `default=...` (`str` or `timedelta`), `show_default=True`, and `envvar`.
   - With `show_default=True`, Click renders `[default: <str(default)>]`: e.g., `default="1h30m"` produces `[default: 1h30m]`, and `default=timedelta(minutes=90)` produces `[default: 1:30:00]`.
