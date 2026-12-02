import click
import pytest
from click.shell_completion import ShellComplete
from click.testing import CliRunner


def rule(*rule_ids: str):
    """Attach specification rule IDs to a test without custom pytest marks."""

    def decorator(fn):
        fn._rule_ids = rule_ids  # type: ignore[attr-defined]
        return fn

    return decorator


@rule("R1")
def test_opt_in_defaults_and_type_checks_before_range_checks() -> None:
    default_opt = click.Option(["--tag"], multiple=True)
    bounded_opt = click.Option(["--tag"], multiple=True, min_count=1, max_count=3)
    zero_opt = click.Option(["--tag"], multiple=True, min_count=0, max_count=0)

    assert default_opt.min_count is None
    assert default_opt.max_count is None
    assert bounded_opt.min_count == 1
    assert bounded_opt.max_count == 3
    assert zero_opt.min_count == 0
    assert zero_opt.max_count == 0

    for bad_type in (True, False, "2", 1.5):
        with pytest.raises(TypeError):
            click.Option(["--tag"], multiple=True, min_count=bad_type)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            click.Option(["--tag"], multiple=True, max_count=bad_type)  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        click.Option(["--tag"], multiple=False, min_count=1)
    with pytest.raises(TypeError):
        click.Option(["--tag"], max_count=2)
    with pytest.raises(TypeError):
        click.Option(["--verbose"], count=True, max_count=2)

    # Combined invalid cases: TypeError must precede ValueError range checks
    with pytest.raises(TypeError):
        click.Option(["--tag"], multiple=False, min_count=-1, max_count=-5)
    with pytest.raises(TypeError):
        click.Option(["--tag"], multiple=True, min_count=True, max_count=-5)

    with pytest.raises(ValueError):
        click.Option(["--tag"], multiple=True, min_count=-1)
    with pytest.raises(ValueError):
        click.Option(["--tag"], multiple=True, max_count=-1)
    with pytest.raises(ValueError):
        click.Option(["--tag"], multiple=True, min_count=3, max_count=2)


@rule("R1")
def test_unbounded_multiple_option_behavior_unchanged() -> None:
    @click.command()
    @click.option("--tag", multiple=True, min_count=None, max_count=None)
    def cli(tag: tuple[str, ...]) -> None:
        click.echo(f"count={len(tag)}")

    runner = CliRunner()
    assert runner.invoke(cli, []).output == "count=0\n"
    assert runner.invoke(cli, ["--tag", "a", "--tag", "b", "--tag", "c"]).output == "count=3\n"


@rule("R2")
def test_inclusive_bounds_and_exact_error_messages() -> None:
    @click.command()
    @click.option("--tag", multiple=True, min_count=2, max_count=3)
    @click.option("--exact", multiple=True, min_count=2, max_count=2)
    def cli(tag: tuple[str, ...], exact: tuple[str, ...]) -> None:
        click.echo(f"tag={list(tag)},exact={list(exact)}")

    runner = CliRunner()

    # Exact lower and upper inclusive bounds succeed
    res_min = runner.invoke(cli, ["--tag", "a", "--tag", "b", "--exact", "1", "--exact", "2"])
    assert res_min.exit_code == 0
    assert res_min.stdout == "tag=['a', 'b'],exact=['1', '2']\n"

    res_max = runner.invoke(cli, ["--tag", "a", "--tag", "b", "--tag", "c"])
    assert res_max.exit_code == 0
    assert res_max.stdout == "tag=['a', 'b', 'c'],exact=[]\n"

    # Below min_count -> BadParameter (exit code 2) with exact message
    res_low = runner.invoke(cli, ["--tag", "only-one"])
    assert res_low.exit_code == 2
    assert "Requires at least 2 occurrence(s), got 1." in res_low.output

    # Above max_count -> BadParameter (exit code 2) with exact message
    res_high = runner.invoke(cli, ["--tag", "a", "--tag", "b", "--tag", "c", "--tag", "d"])
    assert res_high.exit_code == 2
    assert "Allows at most 3 occurrence(s), got 4." in res_high.output

    # Verify exact BadParameter exception instance directly via make_context
    with pytest.raises(click.BadParameter) as low_exc:
        cli.make_context("cli", ["--tag", "a"])
    assert low_exc.value.message == "Requires at least 2 occurrence(s), got 1."

    with pytest.raises(click.BadParameter) as high_exc:
        cli.make_context("cli", ["--exact", "1", "--exact", "2", "--exact", "3"])
    assert high_exc.value.message == "Allows at most 2 occurrence(s), got 3."


@rule("R2")
def test_nargs_multi_tuple_counts_occurrences_not_elements() -> None:
    @click.command()
    @click.option("--pair", nargs=2, multiple=True, type=int, min_count=2, max_count=2)
    def cli(pair: tuple[tuple[int, int], ...]) -> None:
        click.echo(f"pairs={list(pair)}")

    runner = CliRunner()

    # 1 occurrence (2 scalar elements) must fail min_count=2 with count=1
    res_one = runner.invoke(cli, ["--pair", "1", "2"])
    assert res_one.exit_code == 2
    assert "Requires at least 2 occurrence(s), got 1." in res_one.output

    # 2 occurrences (4 scalar elements) must succeed for min_count=2, max_count=2
    res_two = runner.invoke(cli, ["--pair", "1", "2", "--pair", "3", "4"])
    assert res_two.exit_code == 0
    assert res_two.stdout == "pairs=[(1, 2), (3, 4)]\n"

    # 3 occurrences (6 scalar elements) must fail max_count=2 with count=3
    res_three = runner.invoke(cli, ["--pair", "1", "2", "--pair", "3", "4", "--pair", "5", "6"])
    assert res_three.exit_code == 2
    assert "Allows at most 2 occurrence(s), got 3." in res_three.output


@rule("R3")
def test_value_sources_and_absent_optional_handling() -> None:
    # 1. Absent optional resolves cleanly to (); absent required raises MissingParameter
    @click.command()
    @click.option("--tag", multiple=True, min_count=2, max_count=3)
    @click.option("--req", multiple=True, required=True, min_count=2)
    def absent_cli(tag: tuple[str, ...], req: tuple[str, ...]) -> None:
        click.echo(f"tag={list(tag)},req={list(req)}")

    runner = CliRunner()
    res_req = runner.invoke(absent_cli, [])
    assert res_req.exit_code == 2
    assert "Missing option '--req'" in res_req.output

    res_absent_opt = runner.invoke(absent_cli, ["--req", "a", "--req", "b"])
    assert res_absent_opt.exit_code == 0
    assert res_absent_opt.stdout == "tag=[],req=['a', 'b']\n"

    # 2. Split envvar values respect min_count and max_count
    @click.command()
    @click.option("--tag", envvar="APP_TAGS", multiple=True, min_count=2, max_count=3)
    @click.option("--pair", envvar="APP_PAIRS", nargs=2, multiple=True, min_count=1, max_count=2)
    def env_cli(tag: tuple[str, ...], pair: tuple[tuple[str, str], ...]) -> None:
        click.echo(f"tag={list(tag)},pair={list(pair)}")

    assert runner.invoke(env_cli, [], env={"APP_TAGS": "x"}).exit_code == 2
    res_env_low = runner.invoke(env_cli, [], env={"APP_TAGS": "x"})
    assert "Requires at least 2 occurrence(s), got 1." in res_env_low.output

    res_env_high = runner.invoke(env_cli, [], env={"APP_TAGS": "a b c d"})
    assert res_env_high.exit_code == 2
    assert "Allows at most 3 occurrence(s), got 4." in res_env_high.output

    res_env_ok = runner.invoke(env_cli, [], env={"APP_TAGS": "a b", "APP_PAIRS": "k1 v1 k2 v2"})
    assert res_env_ok.exit_code == 0
    assert res_env_ok.stdout == "tag=['a', 'b'],pair=[('k1', 'v1'), ('k2', 'v2')]\n"

    # 3. Non-empty explicit default, explicit empty default with required=False, & default_map
    @click.command()
    @click.option("--good-def", multiple=True, default=("a", "b"), min_count=2, max_count=2)
    @click.option("--bad-def", multiple=True, default=("only",), min_count=2)
    def def_cli(good_def: tuple[str, ...], bad_def: tuple[str, ...]) -> None:
        click.echo(f"{list(good_def)}:{list(bad_def)}")

    res_bad_def = runner.invoke(def_cli, [])
    assert res_bad_def.exit_code == 2
    assert "Requires at least 2 occurrence(s), got 1." in res_bad_def.output

    res_good_map = runner.invoke(def_cli, [], default_map={"bad_def": ["x", "y"]})
    assert res_good_map.exit_code == 0
    assert res_good_map.stdout == "['a', 'b']:['x', 'y']\n"

    res_bad_map = runner.invoke(
        def_cli, [], default_map={"good_def": ["1", "2", "3"], "bad_def": ["x", "y"]}
    )
    assert res_bad_map.exit_code == 2
    assert "Allows at most 2 occurrence(s), got 3." in res_bad_map.output

    @click.command()
    @click.option("--empty-def", multiple=True, required=False, default=(), min_count=1)
    def empty_def_cli(empty_def: tuple[str, ...]) -> None:
        click.echo(f"len={len(empty_def)}")

    res_empty_def = runner.invoke(empty_def_cli, [])
    assert res_empty_def.exit_code == 2
    assert "Requires at least 1 occurrence(s), got 0." in res_empty_def.output


@rule("R4")
def test_validation_runs_after_type_conversion_and_before_callback() -> None:
    callback_calls: list[tuple[int, ...]] = []

    def _record_cb(
        ctx: click.Context, param: click.Parameter, value: tuple[int, ...]
    ) -> tuple[int, ...]:
        del ctx, param
        callback_calls.append(value)
        return value

    @click.command()
    @click.option("--num", type=int, multiple=True, min_count=2, max_count=3, callback=_record_cb)
    def cli(num: tuple[int, ...]) -> None:
        click.echo(f"sum={sum(num)}")

    runner = CliRunner()

    # Type conversion error precedes count validation
    res_bad_type = runner.invoke(cli, ["--num", "not-an-int"])
    assert res_bad_type.exit_code == 2
    assert "is not a valid integer" in res_bad_type.output
    assert "Requires at least" not in res_bad_type.output
    assert callback_calls == []

    # Invalid count must fail BEFORE callback runs
    res_too_few = runner.invoke(cli, ["--num", "10"])
    assert res_too_few.exit_code == 2
    assert "Requires at least 2 occurrence(s), got 1." in res_too_few.output
    assert callback_calls == []

    res_too_many = runner.invoke(cli, ["--num", "1", "--num", "2", "--num", "3", "--num", "4"])
    assert res_too_many.exit_code == 2
    assert "Allows at most 3 occurrence(s), got 4." in res_too_many.output
    assert callback_calls == []

    # Valid count reaches callback with converted tuple
    res_ok = runner.invoke(cli, ["--num", "4", "--num", "5"])
    assert res_ok.exit_code == 0
    assert res_ok.stdout == "sum=9\n"
    assert callback_calls == [(4, 5)]


@rule("R5")
def test_resilient_parsing_and_shell_completion_do_not_raise() -> None:
    @click.command()
    @click.option("--tag", multiple=True, min_count=2, max_count=2)
    def cli(tag: tuple[str, ...]) -> None:
        click.echo(f"tags={list(tag)}")

    with cli.make_context("cli", ["--tag", "only-one"], resilient_parsing=True) as ctx_low:
        assert ctx_low.resilient_parsing is True

    with cli.make_context(
        "cli", ["--tag", "a", "--tag", "b", "--tag", "c"], resilient_parsing=True
    ) as ctx_high:
        assert ctx_high.resilient_parsing is True

    comp = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
    completions_low = comp.get_completions(["--tag", "a"], "--")
    completions_high = comp.get_completions(["--tag", "a", "--tag", "b", "--tag", "c"], "--")
    assert isinstance(completions_low, list)
    assert isinstance(completions_high, list)


@rule("R6")
def test_no_leakage_in_info_dict_help_or_show_default() -> None:
    plain_opt = click.Option(["-t", "--tag"], multiple=True, help="Tag value.", default=["a"])
    bounded_opt = click.Option(
        ["-t", "--tag"],
        multiple=True,
        help="Tag value.",
        default=["a"],
        min_count=1,
        max_count=4,
    )
    info_plain = plain_opt.to_info_dict()
    info_bounded = bounded_opt.to_info_dict()
    assert info_bounded == info_plain
    assert "min_count" not in info_bounded
    assert "max_count" not in info_bounded

    @click.command(name="cli", context_settings={"show_default": True})
    @click.option("--tag", multiple=True, default=("a", "b"), show_default=True, help="Tags.")
    @click.option("--item", multiple=True, default=("x",), show_default="custom", help="Items.")
    def cmd_plain(**kwargs: object) -> None:
        pass

    @click.command(name="cli", context_settings={"show_default": True})
    @click.option(
        "--tag",
        multiple=True,
        default=("a", "b"),
        show_default=True,
        min_count=2,
        max_count=4,
        help="Tags.",
    )
    @click.option(
        "--item",
        multiple=True,
        default=("x",),
        show_default="custom",
        min_count=1,
        max_count=3,
        help="Items.",
    )
    def cmd_bounded(**kwargs: object) -> None:
        pass

    runner = CliRunner()
    help_plain = runner.invoke(cmd_plain, ["--help"])
    help_bounded = runner.invoke(cmd_bounded, ["--help"])
    assert help_plain.exit_code == 0
    assert help_bounded.exit_code == 0
    assert help_bounded.output == help_plain.output
    assert "min_count" not in help_bounded.output
    assert "max_count" not in help_bounded.output

    with click.Context(cmd_plain) as ctx_plain, click.Context(cmd_bounded) as ctx_bounded:
        assert ctx_bounded.to_info_dict() == ctx_plain.to_info_dict()
        for p_plain, p_bounded in zip(cmd_plain.params, cmd_bounded.params, strict=True):
            assert isinstance(p_plain, click.Option)
            assert isinstance(p_bounded, click.Option)
            assert p_bounded.get_help_spec(ctx_bounded) == p_plain.get_help_spec(ctx_plain)
            assert p_bounded.get_help_record(ctx_bounded) == p_plain.get_help_record(ctx_plain)
            assert p_bounded.get_help_extra(ctx_bounded) == p_plain.get_help_extra(ctx_plain)
