import typing as t
from collections.abc import Callable
from datetime import timedelta

import click
import click.types
import pytest
from click.testing import CliRunner

_F = t.TypeVar("_F", bound=Callable[..., t.Any])


def rule(*rule_ids: str) -> Callable[[_F], _F]:
    """Attach specification rule IDs to a test without custom pytest marks."""

    def decorator(fn: _F) -> _F:
        fn._rule_ids = rule_ids  # type: ignore[attr-defined]
        return fn

    return decorator


@rule("R1")
def test_export_and_type_identity():
    assert click.Duration is click.types.Duration
    dur = click.Duration()
    assert isinstance(dur, click.ParamType)
    assert dur.name == "duration"
    assert repr(dur) == "Duration"


@rule("R3")
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0s", timedelta(0)),
        ("30s", timedelta(seconds=30)),
        ("30sec", timedelta(seconds=30)),
        ("30secs", timedelta(seconds=30)),
        ("30second", timedelta(seconds=30)),
        ("30seconds", timedelta(seconds=30)),
        ("500ms", timedelta(milliseconds=500)),
        ("500msec", timedelta(milliseconds=500)),
        ("500msecs", timedelta(milliseconds=500)),
        ("500millisecond", timedelta(milliseconds=500)),
        ("500milliseconds", timedelta(milliseconds=500)),
        ("5m", timedelta(minutes=5)),
        ("5min", timedelta(minutes=5)),
        ("5mins", timedelta(minutes=5)),
        ("5minute", timedelta(minutes=5)),
        ("5minutes", timedelta(minutes=5)),
        ("2h", timedelta(hours=2)),
        ("2hr", timedelta(hours=2)),
        ("2hrs", timedelta(hours=2)),
        ("2hour", timedelta(hours=2)),
        ("2hours", timedelta(hours=2)),
        ("3d", timedelta(days=3)),
        ("3day", timedelta(days=3)),
        ("3days", timedelta(days=3)),
        ("2w", timedelta(weeks=2)),
        ("2wk", timedelta(weeks=2)),
        ("2wks", timedelta(weeks=2)),
        ("2week", timedelta(weeks=2)),
        ("2weeks", timedelta(weeks=2)),
    ],
)
def test_supported_units(raw, expected):
    assert click.Duration().convert(raw, None, None) == expected


@rule("R4")
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("30m1h", timedelta(hours=1, minutes=30)),
        ("1h 30m", timedelta(hours=1, minutes=30)),
        ("1 h 30 m", timedelta(hours=1, minutes=30)),
        ("1h30m15m", timedelta(hours=1, minutes=45)),
        ("500ms 2s 500ms", timedelta(seconds=3)),
        ("  +2d 4h 30m 15s  ", timedelta(days=2, hours=4, minutes=30, seconds=15)),
        ("+30s", timedelta(seconds=30)),
        ("1H 30MIN 200MS", timedelta(hours=1, minutes=30, milliseconds=200)),
        ("2Days", timedelta(days=2)),
    ],
)
def test_compound_order_repetition_spaces_and_case(raw, expected):
    assert click.Duration().convert(raw, None, None) == expected


@rule("R4")
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (".5s", timedelta(milliseconds=500)),
        ("1.s", timedelta(seconds=1)),
        ("+.5s", timedelta(milliseconds=500)),
        ("1.5h", timedelta(hours=1, minutes=30)),
        ("0.0000004s", timedelta(0)),
        ("0.0000006s", timedelta(microseconds=1)),
        ("0.0005ms", timedelta(0)),
        ("0.0015ms", timedelta(microseconds=2)),
        ("999999999d 23h 59m 59s 999.999ms", timedelta.max),
        ("999999999d 23h 59m 59s 999.9994ms", timedelta.max),
    ],
)
def test_decimals_and_sub_microsecond_rounding(raw, expected):
    assert click.Duration().convert(raw, None, None) == expected


@rule("R4")
@pytest.mark.parametrize(
    ("default_unit", "raw", "expected"),
    [
        ("s", "30", timedelta(seconds=30)),
        ("s", "+1.5", timedelta(seconds=1, milliseconds=500)),
        ("s", ".5", timedelta(milliseconds=500)),
        ("s", "1.", timedelta(seconds=1)),
        ("minutes", "2.5", timedelta(minutes=2, seconds=30)),
        ("HOURS", "2", timedelta(hours=2)),
        ("ms", "250", timedelta(milliseconds=250)),
    ],
)
def test_bare_numbers_with_default_unit(default_unit, raw, expected):
    assert click.Duration(default_unit=default_unit).convert(raw, None, None) == expected


@rule("R4")
def test_bare_number_rejected_when_default_unit_none():
    dur = click.Duration(default_unit=None)
    assert dur.convert("30s", None, None) == timedelta(seconds=30)
    with pytest.raises(click.BadParameter):
        dur.convert("30", None, None)


@rule("R4")
@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        ".",
        ".s",
        "-5s",
        "-1",
        "1h -30m",
        "+ 30s",
        "+1h +30m",
        "1m 30",
        "1h 2m 3",
        "10foo",
        "1e3s",
        "nan",
        "inf",
        "1_000s",
        "\u0661s",
        "1000000000d",
        "999999999d 24h",
        "999999999d 23h 59m 59s 999.9995ms",
        "999999999d 23h 59m 59s 999.9996ms",
        "1" + "0" * 50 + "s",
    ],
)
def test_invalid_strings_and_overflow(raw):
    with pytest.raises(click.BadParameter):
        click.Duration().convert(raw, None, None)


@rule("R5")
@pytest.mark.parametrize("bad_value", [10, 1.5, True, False, [], {}])
def test_invalid_non_str_non_timedelta_types(bad_value):
    with pytest.raises(click.BadParameter):
        click.Duration().convert(bad_value, None, None)


@rule("R5")
def test_timedelta_inputs_follow_sign_zero_and_bounds():
    dur = click.Duration(min="1s", max="10s")
    assert dur.convert(timedelta(seconds=1), None, None) == timedelta(seconds=1)
    assert dur.convert(timedelta(seconds=5), None, None) == timedelta(seconds=5)
    assert dur.convert(timedelta(seconds=10), None, None) == timedelta(seconds=10)

    with pytest.raises(click.BadParameter):
        dur.convert(timedelta(seconds=-1), None, None)
    with pytest.raises(click.BadParameter):
        dur.convert(timedelta(milliseconds=999), None, None)
    with pytest.raises(click.BadParameter):
        dur.convert(timedelta(seconds=10, microseconds=1), None, None)

    nonzero = click.Duration(allow_zero=False)
    with pytest.raises(click.BadParameter):
        nonzero.convert(timedelta(0), None, None)
    with pytest.raises(click.BadParameter):
        nonzero.convert("0s", None, None)
    with pytest.raises(click.BadParameter):
        nonzero.convert("0.0000004s", None, None)
    assert nonzero.convert("0.0000006s", None, None) == timedelta(microseconds=1)


@rule("R2")
def test_constructor_validation():
    equal_bounds = click.Duration(min="5s", max=timedelta(seconds=5))
    assert equal_bounds.convert("5000ms", None, None) == timedelta(seconds=5)

    with pytest.raises(ValueError):
        click.Duration(min="10s", max="5s")
    with pytest.raises(ValueError):
        click.Duration(min=timedelta(seconds=-1))
    with pytest.raises(ValueError):
        click.Duration(max="-1s")
    with pytest.raises(ValueError):
        click.Duration(min="bad")
    with pytest.raises(ValueError):
        click.Duration(default_unit="fortnight")
    with pytest.raises(ValueError):
        click.Duration(default_unit="")

    with pytest.raises(TypeError):
        click.Duration(min=10)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        click.Duration(max=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        click.Duration(default_unit=10)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        click.Duration(allow_zero=1)  # type: ignore[arg-type]


@rule("R6")
def test_to_info_dict():
    assert click.Duration().to_info_dict() == {
        "param_type": "Duration",
        "name": "duration",
        "min": None,
        "max": None,
        "allow_zero": True,
        "default_unit": "s",
    }
    custom = click.Duration(
        min="500ms",
        max="1h",
        allow_zero=False,
        default_unit="minutes",
    )
    assert custom.to_info_dict() == {
        "param_type": "Duration",
        "name": "duration",
        "min": 0.5,
        "max": 3600.0,
        "allow_zero": False,
        "default_unit": "m",
    }
    assert click.Duration(default_unit=None).to_info_dict()["default_unit"] is None


@rule("R7")
def test_envvar_single_and_multiple():
    @click.command()
    @click.option("--span", type=click.Duration(), envvar="TEST_SPAN")
    @click.option(
        "--retries",
        "retry_windows",
        type=click.Duration(),
        multiple=True,
        envvar="TEST_RETRIES",
    )
    def cli(span, retry_windows):
        click.echo(
            f"{span.total_seconds() if span is not None else 'none'}|"
            f"{[w.total_seconds() for w in retry_windows]}"
        )

    runner = CliRunner()

    single = runner.invoke(cli, [], env={"TEST_SPAN": "2d 4h"})
    assert single.exit_code == 0
    assert single.output.strip() == "187200.0|[]"

    multi_split = runner.invoke(cli, [], env={"TEST_RETRIES": "2d 4h"})
    assert multi_split.exit_code == 0
    assert multi_split.output.strip() == "none|[172800.0, 14400.0]"

    multi_compound = runner.invoke(cli, [], env={"TEST_RETRIES": "2d4h 1h30m"})
    assert multi_compound.exit_code == 0
    assert multi_compound.output.strip() == "none|[187200.0, 5400.0]"


@rule("R8")
def test_cli_option_argument_and_show_default():
    @click.command()
    @click.option(
        "--timeout",
        type=click.Duration(min="1s", max="2h"),
        default="1h30m",
        show_default=True,
    )
    @click.option(
        "--delay",
        type=click.Duration(),
        default=timedelta(minutes=90),
        show_default=True,
    )
    @click.option("--retries", "retry_windows", type=click.Duration(), multiple=True)
    @click.argument("wait", type=click.Duration(), required=False)
    def cli(timeout, delay, retry_windows, wait):
        click.echo(
            f"{timeout.total_seconds()}|{delay.total_seconds()}|"
            f"{[w.total_seconds() for w in retry_windows]}|"
            f"{wait.total_seconds() if wait is not None else 'none'}"
        )

    runner = CliRunner()

    help_res = runner.invoke(cli, ["--help"])
    assert help_res.exit_code == 0
    assert "[default: 1h30m]" in help_res.output
    assert "[default: 1:30:00]" in help_res.output

    invoked = runner.invoke(cli, ["--retries", "1m", "--retries", "2m", "45s"])
    assert invoked.exit_code == 0
    assert invoked.output.strip() == "5400.0|5400.0|[60.0, 120.0]|45.0"
