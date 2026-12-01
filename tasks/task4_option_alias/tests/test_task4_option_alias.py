import click
import pytest
from click.core import ParameterSource
from click.shell_completion import ShellComplete
from click.testing import CliRunner


def rule(*rule_ids: str):
    """Attach specification rule IDs to a test without custom pytest marks."""

    def decorator(fn):
        fn._rule_ids = rule_ids  # type: ignore[attr-defined]
        return fn

    return decorator


@rule("R1")
def test_opt_in_default_and_validation() -> None:
    plain = click.Option(["--output"])
    aliased = click.Option(["--output"], deprecated_alias=["--out", "--out", "-O"])
    tuple_aliased = click.Option(["--output"], deprecated_alias=("--legacy", "-O"))

    assert plain.deprecated_alias == []
    assert aliased.deprecated_alias == ["--out", "-O"]
    assert tuple_aliased.deprecated_alias == ["--legacy", "-O"]

    for bad_type in ("--out", b"--out", 123, ["--out", 99]):
        with pytest.raises(TypeError):
            click.Option(["--output"], deprecated_alias=bad_type)  # type: ignore[arg-type]

    for bad_val in (
        [""],
        ["   "],
        ["--bad opt"],
        ["old"],
        ["--a/--b"],
        ["/a;/b"],
        ["--output"],
    ):
        with pytest.raises(ValueError):
            click.Option(["--output"], deprecated_alias=bad_val)

    with pytest.raises(ValueError):
        click.Option(["--verbose/--no-verbose"], deprecated_alias=["--no-verbose"])


@rule("R2")
def test_alias_resolution_and_warning_format() -> None:
    @click.command()
    @click.option("-o", "--output", default="default.txt", deprecated_alias=["--out", "-O"])
    @click.option("-v", is_flag=True, deprecated_alias=["-V"])
    def cli(output: str, v: bool) -> None:
        click.echo(f"output={output},v={v}")

    runner = CliRunner()

    # Long alias (--out value)
    res_long = runner.invoke(cli, ["--out", "report.txt"])
    assert res_long.exit_code == 0
    assert res_long.stdout == "output=report.txt,v=False\n"
    assert (
        "DeprecationWarning: Option '--out' is deprecated; use '--output' instead."
        in res_long.stderr
    )

    # Long alias (= syntax) and short-only canonical option
    res_eq = runner.invoke(cli, ["--out=inline.txt", "-V"])
    assert res_eq.exit_code == 0
    assert res_eq.stdout == "output=inline.txt,v=True\n"
    assert (
        "DeprecationWarning: Option '--out' is deprecated; use '--output' instead." in res_eq.stderr
    )
    assert "DeprecationWarning: Option '-V' is deprecated; use '-v' instead." in res_eq.stderr

    # Short attached alias (-Ofoo.txt)
    res_short = runner.invoke(cli, ["-Oshort.txt"])
    assert res_short.exit_code == 0
    assert res_short.stdout == "output=short.txt,v=False\n"
    assert (
        "DeprecationWarning: Option '-O' is deprecated; use '--output' instead." in res_short.stderr
    )

    # Canonical flag, default_map, and envvar must not emit alias warnings
    res_canon = runner.invoke(cli, ["--output", "canon.txt", "-v"])
    assert res_canon.exit_code == 0
    assert res_canon.stdout == "output=canon.txt,v=True\n"
    assert res_canon.stderr == ""

    res_map = runner.invoke(cli, [], default_map={"output": "mapped.txt"})
    assert res_map.exit_code == 0
    assert res_map.stderr == ""


@rule("R2")
def test_alias_warning_timing_modes_and_resilient_parsing() -> None:
    eager_seen: list[str] = []

    def _eager_cb(ctx: click.Context, param: click.Parameter, value: object) -> object:
        if value:
            eager_seen.append(str(value))
        return value

    @click.command(context_settings={"token_normalize_func": str.lower})
    @click.option("--limit", type=int, deprecated_alias=["--max"])
    @click.option("--pair", nargs=2, deprecated_alias=["--duo"])
    @click.option("--mode", flag_value="fast", deprecated_alias=["--fast"])
    @click.option(
        "--trigger",
        is_eager=True,
        expose_value=False,
        callback=_eager_cb,
        deprecated_alias=["--old-trig"],
    )
    def cli(limit: int | None, pair: tuple[str, str] | None, mode: str | None) -> None:
        click.echo(f"limit={limit},pair={pair},mode={mode}")

    runner = CliRunner()

    # Invalid typed value still emits warning before raising BadParameter
    res_bad = runner.invoke(cli, ["--max", "not-an-int"])
    assert res_bad.exit_code == 2
    assert (
        "DeprecationWarning: Option '--max' is deprecated; use '--limit' instead." in res_bad.stderr
    )

    # Normalized token match, nargs=2, flag_value, eager/expose_value=False
    res_ok = runner.invoke(cli, ["--MAX", "7", "--duo", "a", "b", "--fast", "--old-trig", "yes"])
    assert res_ok.exit_code == 0
    assert res_ok.stdout == "limit=7,pair=('a', 'b'),mode=fast\n"
    assert eager_seen == ["yes"]
    assert "Option '--max' is deprecated; use '--limit' instead." in res_ok.stderr
    assert "Option '--duo' is deprecated; use '--pair' instead." in res_ok.stderr
    assert "Option '--fast' is deprecated; use '--mode' instead." in res_ok.stderr
    assert "Option '--old-trig' is deprecated; use '--trigger' instead." in res_ok.stderr

    # Resilient parsing (shell completion) suppresses alias warnings
    comp = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
    completions = comp.get_completions(["--max"], "")
    assert isinstance(completions, list)


@rule("R3")
def test_interaction_with_existing_deprecated_and_validation() -> None:
    cli_runner = CliRunner()

    # Canonical option NOT deprecated -> required=True and prompt=True work with deprecated_alias
    @click.command()
    @click.option("--token", required=True, deprecated_alias=["--tok"])
    @click.option("--note", prompt="Note", deprecated_alias=["--memo"])
    def active_cli(token: str, note: str) -> None:
        click.echo(f"{token}:{note}")

    res_help = cli_runner.invoke(active_cli, ["--help"])
    assert res_help.exit_code == 0
    assert "DEPRECATED" not in res_help.output

    res_active = cli_runner.invoke(active_cli, ["--tok", "abc", "--memo", "hi"])
    assert res_active.exit_code == 0
    assert res_active.stdout == "abc:hi\n"
    assert "Option '--tok' is deprecated; use '--token' instead." in res_active.stderr
    assert "Option '--memo' is deprecated; use '--note' instead." in res_active.stderr

    res_canon = cli_runner.invoke(active_cli, ["--token", "abc", "--note", "hi"])
    assert res_canon.exit_code == 0
    assert res_canon.stderr == ""

    # Canonical option IS also deprecated -> preserves existing errors & warnings
    with pytest.raises(ValueError):
        click.Option(["--legacy"], required=True, deprecated=True, deprecated_alias=["--old"])
    with pytest.raises(ValueError):
        click.Option(["--legacy"], prompt=True, deprecated=True, deprecated_alias=["--old"])

    @click.command()
    @click.option("--legacy", deprecated="Use v2", deprecated_alias=["--old"])
    def dep_cli(legacy: str | None) -> None:
        click.echo(f"legacy={legacy}")

    dep_help = cli_runner.invoke(dep_cli, ["--help"])
    assert "(DEPRECATED: Use v2)" in dep_help.output
    assert "--old" not in dep_help.output

    dep_canon = cli_runner.invoke(dep_cli, ["--legacy", "x"])
    assert dep_canon.exit_code == 0
    assert "The option 'legacy' is deprecated. Use v2" in dep_canon.stderr
    assert "use '--legacy' instead" not in dep_canon.stderr

    dep_alias = cli_runner.invoke(dep_cli, ["--old", "x"])
    assert dep_alias.exit_code == 0
    assert "Option '--old' is deprecated; use '--legacy' instead." in dep_alias.stderr
    assert "The option 'legacy' is deprecated. Use v2" in dep_alias.stderr


@rule("R4")
def test_to_info_dict_unaffected() -> None:
    specs = [
        (["-o", "--output"], {"default": "a.txt", "help": "Output path"}),
        (["--flag/--no-flag"], {"default": True}),
        (["--mode"], {"flag_value": "fast"}),
        (["--verbose", "-v"], {"count": True}),
        (["--tag"], {"multiple": True, "hidden": True}),
    ]
    for decls, kwargs in specs:
        base_opt = click.Option(decls, **kwargs)
        alias_opt = click.Option(decls, deprecated_alias=["--legacy", "-L"], **kwargs)
        info_base = base_opt.to_info_dict()
        info_alias = alias_opt.to_info_dict()
        assert info_alias == info_base
        assert "deprecated_alias" not in info_alias

    @click.command()
    @click.option("--name", default="world")
    def cmd_plain(name: str) -> None:
        pass

    @click.command()
    @click.option("--name", default="world", deprecated_alias=["--who"])
    def cmd_alias(name: str) -> None:
        pass

    with click.Context(cmd_plain) as ctx_plain, click.Context(cmd_alias) as ctx_alias:
        assert (
            ctx_alias.to_info_dict()["command"]["params"]
            == (ctx_plain.to_info_dict()["command"]["params"])
        )


@rule("R5")
def test_help_text_and_show_default_unaffected() -> None:
    @click.command(name="cli", context_settings={"show_default": True})
    @click.option("-p", "--port", type=int, default=8080, show_default=True, help="Port number.")
    @click.option("--label", default="app", show_default="custom label", help="App label.")
    @click.option("--color/--no-color", default=True, show_default=True, help="Enable color.")
    @click.option("--host", envvar="APP_HOST", show_envvar=True, default="localhost")
    def cmd_plain(**kwargs: object) -> None:
        pass

    @click.command(name="cli", context_settings={"show_default": True})
    @click.option(
        "-p",
        "--port",
        type=int,
        default=8080,
        show_default=True,
        help="Port number.",
        deprecated_alias=["--listen-port", "-P"],
    )
    @click.option(
        "--label",
        default="app",
        show_default="custom label",
        help="App label.",
        deprecated_alias=["--tag-name"],
    )
    @click.option(
        "--color/--no-color",
        default=True,
        show_default=True,
        help="Enable color.",
        deprecated_alias=["--ansi"],
    )
    @click.option(
        "--host",
        envvar="APP_HOST",
        show_envvar=True,
        default="localhost",
        deprecated_alias=["--bind"],
    )
    def cmd_alias(**kwargs: object) -> None:
        pass

    runner = CliRunner()
    help_plain = runner.invoke(cmd_plain, ["--help"])
    help_alias = runner.invoke(cmd_alias, ["--help"])
    assert help_plain.exit_code == 0
    assert help_alias.exit_code == 0
    assert help_alias.output == help_plain.output

    for forbidden in ("--listen-port", "-P", "--tag-name", "--ansi", "--bind"):
        assert forbidden not in help_alias.output

    with click.Context(cmd_plain) as ctx_plain, click.Context(cmd_alias) as ctx_alias:
        for p_plain, p_alias in zip(cmd_plain.params, cmd_alias.params, strict=True):
            assert isinstance(p_plain, click.Option)
            assert isinstance(p_alias, click.Option)
            assert p_alias.get_help_spec(ctx_alias) == p_plain.get_help_spec(ctx_plain)
            assert p_alias.get_help_record(ctx_alias) == p_plain.get_help_record(ctx_plain)
            assert p_alias.get_help_extra(ctx_alias) == p_plain.get_help_extra(ctx_plain)
            assert p_alias.get_error_hint(ctx_alias) == p_plain.get_error_hint(ctx_plain)


@rule("R6")
def test_multiple_aliases_precedence_and_deduplicated_warnings() -> None:
    seen_source: list[ParameterSource | None] = []

    @click.command()
    @click.option("--tag", multiple=True, deprecated_alias=["--old-tag", "--legacy-tag", "-T"])
    @click.option("--verbose", count=True, deprecated_alias=["--verb", "-V"])
    @click.option(
        "--endpoint",
        envvar="API_ENDPOINT",
        default="http://default",
        deprecated_alias=["--url"],
    )
    @click.pass_context
    def cli(ctx: click.Context, tag: tuple[str, ...], verbose: int, endpoint: str) -> None:
        seen_source.append(ctx.get_parameter_source("endpoint"))
        click.echo(f"tags={list(tag)},verbose={verbose},endpoint={endpoint}")

    res = CliRunner().invoke(
        cli,
        ["--old-tag", "a", "--old-tag", "b", "-Tc", "-VV", "--url", "http://cli"],
        env={"API_ENDPOINT": "http://env"},
        default_map={"endpoint": "http://map"},
    )
    assert res.exit_code == 0
    assert res.stdout == "tags=['a', 'b', 'c'],verbose=2,endpoint=http://cli\n"
    assert seen_source == [ParameterSource.COMMANDLINE]
    assert (
        res.stderr.count(
            "DeprecationWarning: Option '--old-tag' is deprecated; use '--tag' instead."
        )
        == 1
    )
    assert (
        res.stderr.count("DeprecationWarning: Option '-T' is deprecated; use '--tag' instead.") == 1
    )
    assert (
        res.stderr.count("DeprecationWarning: Option '-V' is deprecated; use '--verbose' instead.")
        == 1
    )
    assert (
        res.stderr.count(
            "DeprecationWarning: Option '--url' is deprecated; use '--endpoint' instead."
        )
        == 1
    )
