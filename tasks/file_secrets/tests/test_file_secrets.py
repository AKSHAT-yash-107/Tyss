from pathlib import Path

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


def _write_bytes(path: Path, data: bytes) -> str:
    path.write_bytes(data)
    return str(path)


@rule("R1")
def test_opt_in_default_false_ignores_file_and_validates_bool(tmp_path):
    secret_file = tmp_path / "ignored.txt"
    secret_file.write_bytes(b"marker-unused-val\n")

    @click.command()
    @click.option("--secret", envvar="APP_SECRET")
    def cli_default(secret):
        click.echo(f"secret={secret}")

    res = CliRunner().invoke(cli_default, [], env={"APP_SECRET_FILE": str(secret_file)})
    assert res.exit_code == 0
    assert res.output == "secret=None\n"

    opt_default = click.Option(["--secret"], envvar="APP_SECRET")
    opt_enabled = click.Option(["--secret"], envvar="APP_SECRET", allow_file_envvar=True)
    assert opt_default.allow_file_envvar is False
    assert opt_enabled.allow_file_envvar is True
    assert opt_enabled.to_info_dict() == opt_default.to_info_dict()

    with pytest.raises(TypeError):
        click.Option(["--bad"], allow_file_envvar=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        click.Option(["--bad"], allow_file_envvar="true")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        click.Option(["--bad"], allow_file_envvar=None)  # type: ignore[arg-type]


@rule("R1")
def test_opt_in_decorator_and_manual_option_load_file(tmp_path):
    secret_file = tmp_path / "secret.txt"
    secret_file.write_bytes(b"alpha-beta-701\n")

    @click.command()
    @click.option("--token", envvar="MY_TOKEN", allow_file_envvar=True)
    def cli(token):
        click.echo(token)

    res = CliRunner().invoke(cli, [], env={"MY_TOKEN_FILE": str(secret_file)})
    assert res.exit_code == 0
    assert res.output == "alpha-beta-701\n"

    manual_opt = click.Option(["--manual"], envvar="MANUAL_VAR", allow_file_envvar=True)
    manual_cmd = click.Command("m", params=[manual_opt], callback=lambda manual: manual)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("MANUAL_VAR_FILE", str(secret_file))
        assert manual_cmd.main([], standalone_mode=False) == "alpha-beta-701"


@rule("R2")
def test_resolution_order_direct_before_any_file_and_autoenv(tmp_path):
    missing_file = tmp_path / "does_not_exist.txt"
    second_file = tmp_path / "second.txt"
    auto_file = tmp_path / "auto.txt"
    second_file.write_bytes(b"from-second-file\n")
    auto_file.write_bytes(b"from-auto-file\n")

    @click.command(context_settings={"auto_envvar_prefix": "SVC"})
    @click.option(
        "--api",
        envvar=["FIRST_ENV", "SECOND_ENV"],
        allow_file_envvar=True,
    )
    def cli(api):
        click.echo(api)

    # All direct names (explicit list + autoenv) are checked BEFORE any *_FILE.
    res_direct_second = CliRunner().invoke(
        cli,
        [],
        env={
            "FIRST_ENV": "",
            "SECOND_ENV": "direct-second-wins",
            "FIRST_ENV_FILE": str(missing_file),
        },
    )
    assert res_direct_second.exit_code == 0
    assert res_direct_second.output == "direct-second-wins\n"

    res_direct_auto = CliRunner().invoke(
        cli,
        [],
        env={
            "FIRST_ENV": "",
            "SECOND_ENV": "",
            "SVC_API": "direct-auto-wins",
            "FIRST_ENV_FILE": str(missing_file),
        },
    )
    assert res_direct_auto.exit_code == 0
    assert res_direct_auto.output == "direct-auto-wins\n"

    # Empty *_FILE is skipped; first non-empty *_FILE wins.
    res_second_file = CliRunner().invoke(
        cli,
        [],
        env={
            "FIRST_ENV_FILE": "",
            "SECOND_ENV_FILE": str(second_file),
            "SVC_API_FILE": str(auto_file),
        },
    )
    assert res_second_file.exit_code == 0
    assert res_second_file.output == "from-second-file\n"

    # When explicit *_FILE vars are empty/unset, autoenv *_FILE resolves.
    res_auto_file = CliRunner().invoke(
        cli,
        [],
        env={
            "SVC_API_FILE": str(auto_file),
        },
    )
    assert res_auto_file.exit_code == 0
    assert res_auto_file.output == "from-auto-file\n"


@rule("R2")
def test_first_non_empty_file_failure_does_not_fallback(tmp_path):
    missing_first = tmp_path / "missing_first.txt"
    valid_second = tmp_path / "valid_second.txt"
    valid_second.write_bytes(b"should-not-be-used\n")

    @click.command()
    @click.option(
        "--tok",
        envvar=["ONE", "TWO"],
        default="fallback-default",
        allow_file_envvar=True,
    )
    def cli(tok):
        click.echo(tok)

    res = CliRunner().invoke(
        cli,
        [],
        env={
            "ONE_FILE": str(missing_first),
            "TWO_FILE": str(valid_second),
        },
        default_map={"tok": "from-default-map"},
    )
    assert res.exit_code != 0
    assert "ONE_FILE" in res.output
    assert "should-not-be-used" not in res.output

    # Even with default_map, failing ONE_FILE must raise rather than fall back.
    with pytest.raises(click.BadParameter), pytest.MonkeyPatch.context() as mp:
        mp.setenv("ONE_FILE", str(missing_first))
        mp.setenv("TWO_FILE", str(valid_second))
        cli.main([], default_map={"tok": "mapped"}, standalone_mode=False)


@rule("R2")
def test_full_precedence_parameter_source_and_no_prompt(tmp_path):
    valid_file = tmp_path / "val.txt"
    valid_file.write_bytes(b"from-file-env\n")
    missing_file = tmp_path / "never_opened.txt"

    seen_sources = []

    @click.command()
    @click.option(
        "--item",
        envvar="ITEM_ENV",
        default="from-default",
        allow_file_envvar=True,
    )
    @click.pass_context
    def cli(ctx, item):
        seen_sources.append(ctx.get_parameter_source("item"))
        click.echo(item)

    runner = CliRunner()

    # 1. CLI beats everything and never reads missing_file
    r_cli = runner.invoke(
        cli,
        ["--item", "from-cli"],
        env={"ITEM_ENV": "from-direct", "ITEM_ENV_FILE": str(missing_file)},
        default_map={"item": "from-map"},
    )
    assert r_cli.exit_code == 0
    assert r_cli.output == "from-cli\n"
    assert seen_sources[-1] is ParameterSource.COMMANDLINE

    # 2. Direct env beats *_FILE and never reads missing_file
    r_env = runner.invoke(
        cli,
        [],
        env={"ITEM_ENV": "from-direct", "ITEM_ENV_FILE": str(missing_file)},
        default_map={"item": "from-map"},
    )
    assert r_env.exit_code == 0
    assert r_env.output == "from-direct\n"
    assert seen_sources[-1] is ParameterSource.ENVIRONMENT

    # 3. *_FILE beats default_map and records ParameterSource.ENVIRONMENT
    r_file = runner.invoke(
        cli,
        [],
        env={"ITEM_ENV_FILE": str(valid_file)},
        default_map={"item": "from-map"},
    )
    assert r_file.exit_code == 0
    assert r_file.output == "from-file-env\n"
    assert seen_sources[-1] is ParameterSource.ENVIRONMENT

    # 4. default_map beats default
    r_map = runner.invoke(cli, [], env={}, default_map={"item": "from-map"})
    assert r_map.exit_code == 0
    assert r_map.output == "from-map\n"
    assert seen_sources[-1] is ParameterSource.DEFAULT_MAP

    # 5. default when nothing else set
    r_def = runner.invoke(cli, [], env={})
    assert r_def.exit_code == 0
    assert r_def.output == "from-default\n"
    assert seen_sources[-1] is ParameterSource.DEFAULT

    # 6. Prompt is suppressed when *_FILE provides value
    @click.command()
    @click.option("--pw", envvar="PW_ENV", prompt=True, allow_file_envvar=True)
    def prompt_cli(pw):
        click.echo(pw)

    r_prompt = runner.invoke(
        prompt_cli, [], env={"PW_ENV_FILE": str(valid_file)}, input="interactive-input\n"
    )
    assert r_prompt.exit_code == 0
    assert r_prompt.output == "from-file-env\n"


@rule("R3")
@pytest.mark.parametrize(
    ("raw_bytes", "expected"),
    [
        (b"plain-marker\n", "plain-marker"),
        (b"crlf-marker\r\n", "crlf-marker"),
        (b"two-lf\n\n", "two-lf\n"),
        (b"two-crlf\r\n\r\n", "two-crlf\r\n"),
        (b"line1\r\nline2\n", "line1\r\nline2"),
        (b"line1\r\nline2\r\n", "line1\r\nline2"),
        (b"line1\r\nline2", "line1\r\nline2"),
        (b"  kept-spaces  \n", "  kept-spaces  "),
        (b"\xef\xbb\xbfbom-marker-12\n", "\ufeffbom-marker-12"),
    ],
)
def test_binary_crlf_single_trailing_newline_and_bom_preserved(tmp_path, raw_bytes, expected):
    secret_file = tmp_path / "payload.dat"
    secret_file.write_bytes(raw_bytes)

    opt = click.Option(["--val"], envvar="PAYLOAD_VAL", allow_file_envvar=True)
    cmd = click.Command("c", params=[opt], callback=lambda val: val)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PAYLOAD_VAL_FILE", str(secret_file))
        assert cmd.main([], standalone_mode=False) == expected


@rule("R3")
def test_relative_path_resolves_from_cwd(tmp_path, monkeypatch):
    sub = tmp_path / "nested"
    sub.mkdir()
    (sub / "rel_secret.txt").write_bytes(b"rel-value-314\n")
    monkeypatch.chdir(tmp_path)

    @click.command()
    @click.option("--key", envvar="REL_KEY", allow_file_envvar=True)
    def cli(key):
        click.echo(key)

    res = CliRunner().invoke(cli, [], env={"REL_KEY_FILE": "nested/rel_secret.txt"})
    assert res.exit_code == 0
    assert res.output == "rel-value-314\n"


@rule("R4")
def test_missing_directory_invalid_utf8_and_empty_files_fail(tmp_path):
    missing_path = tmp_path / "nope.txt"
    dir_path = tmp_path / "subdir"
    dir_path.mkdir()
    bad_utf8 = tmp_path / "bad_utf8.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x80marker")
    empty_zero = tmp_path / "zero.txt"
    empty_zero.write_bytes(b"")
    empty_lf = tmp_path / "only_lf.txt"
    empty_lf.write_bytes(b"\n")
    empty_crlf = tmp_path / "only_crlf.txt"
    empty_crlf.write_bytes(b"\r\n")

    @click.command()
    @click.option("--tok", envvar="TOK", allow_file_envvar=True)
    def cli(tok):
        return tok

    for bad_target in (missing_path, dir_path, bad_utf8, empty_zero, empty_lf, empty_crlf):
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("TOK_FILE", str(bad_target))
            with pytest.raises(click.BadParameter):
                cli.main([], standalone_mode=False)


@rule("R4")
def test_resilient_parsing_treats_file_errors_as_unset(tmp_path):
    missing = tmp_path / "missing.txt"
    dir_path = tmp_path / "dir_target"
    dir_path.mkdir()
    bad_utf8 = tmp_path / "bad.bin"
    bad_utf8.write_bytes(b"\xff\xfe")
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    fallback_file = tmp_path / "second.txt"
    fallback_file.write_bytes(b"unused-second\n")

    @click.command()
    @click.option(
        "--tok",
        envvar=["FIRST", "SECOND"],
        default="safe-default",
        allow_file_envvar=True,
    )
    def cli(tok):
        return tok

    for bad_target in (missing, dir_path, bad_utf8, empty):
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("FIRST_FILE", str(bad_target))
            mp.setenv("SECOND_FILE", str(fallback_file))
            ctx = cli.make_context("cli", [], resilient_parsing=True)
            assert ctx.params["tok"] == "safe-default"
            sc = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
            assert isinstance(sc.get_completions([], ""), list)


@rule("R5")
def test_errors_redact_file_contents_and_suppress_cause(tmp_path):
    sentinel = "private-marker-88421"
    bad_int_file = tmp_path / "bad_int.txt"
    bad_int_file.write_bytes(f"{sentinel}\n".encode())
    bad_choice_file = tmp_path / "bad_choice.txt"
    bad_choice_file.write_bytes(f"{sentinel}-choice\n".encode())
    bad_multi_file = tmp_path / "bad_multi.txt"
    bad_multi_file.write_bytes(f"10 {sentinel}\n".encode())
    bad_nargs_file = tmp_path / "bad_nargs.txt"
    bad_nargs_file.write_bytes(f"{sentinel}\n".encode())
    bad_utf8_file = tmp_path / "bad_utf8.bin"
    bad_utf8_file.write_bytes(b"\xff\xfe" + sentinel.encode("utf-8"))
    dir_path = tmp_path / "dir_unreadable"
    dir_path.mkdir()
    missing_path = tmp_path / "missing_secret.txt"
    empty_file = tmp_path / "empty.txt"
    empty_file.write_bytes(b"")

    @click.command()
    @click.option("--port", type=click.INT, envvar="PORT_VAR", allow_file_envvar=True)
    def int_cli(port):
        click.echo(port)

    @click.command()
    @click.option(
        "--mode", type=click.Choice(["fast", "safe"]), envvar="MODE_VAR", allow_file_envvar=True
    )
    def choice_cli(mode):
        click.echo(mode)

    @click.command()
    @click.option(
        "--nums", type=click.INT, multiple=True, envvar="NUMS_VAR", allow_file_envvar=True
    )
    def multi_cli(nums):
        click.echo(nums)

    @click.command()
    @click.option("--pair", type=click.INT, nargs=2, envvar="PAIR_VAR", allow_file_envvar=True)
    def nargs_cli(pair):
        click.echo(pair)

    checks = [
        (int_cli, "PORT_VAR_FILE", bad_int_file),
        (choice_cli, "MODE_VAR_FILE", bad_choice_file),
        (multi_cli, "NUMS_VAR_FILE", bad_multi_file),
        (nargs_cli, "PAIR_VAR_FILE", bad_nargs_file),
        (int_cli, "PORT_VAR_FILE", bad_utf8_file),
        (int_cli, "PORT_VAR_FILE", dir_path),
        (int_cli, "PORT_VAR_FILE", missing_path),
        (int_cli, "PORT_VAR_FILE", empty_file),
    ]

    runner = CliRunner()
    for cmd, env_key, target in checks:
        res = runner.invoke(cmd, [], env={env_key: str(target)})
        assert res.exit_code != 0
        assert sentinel not in res.output

        with pytest.MonkeyPatch.context() as mp:
            mp.setenv(env_key, str(target))
            with pytest.raises(click.BadParameter) as exc_info:
                cmd.main([], standalone_mode=False)
        exc = exc_info.value
        assert exc.__cause__ is None
        assert exc.__suppress_context__ is True
        assert sentinel not in exc.message
        assert sentinel not in exc.format_message()


@rule("R6")
def test_multiple_nargs_and_non_bool_flag_from_file(tmp_path):
    multi_file = tmp_path / "multi.txt"
    multi_file.write_bytes(b"10 20 30\n")
    pair_file = tmp_path / "pair.txt"
    pair_file.write_bytes(b"4 5\n")
    batch_file = tmp_path / "batch.txt"
    batch_file.write_bytes(b"1 2 3 4\n")
    flag_file = tmp_path / "flag.txt"
    flag_file.write_bytes(b"yes\n")
    exact_flag_file = tmp_path / "exact_flag.txt"
    exact_flag_file.write_bytes(b"custom-mode\n")

    @click.command()
    @click.option("--nums", type=click.INT, multiple=True, envvar="M_VAR", allow_file_envvar=True)
    @click.option("--pair", type=click.INT, nargs=2, envvar="P_VAR", allow_file_envvar=True)
    @click.option(
        "--pairs",
        type=click.INT,
        nargs=2,
        multiple=True,
        envvar="B_VAR",
        allow_file_envvar=True,
    )
    @click.option(
        "--shout",
        flag_value="custom-mode",
        envvar="F_VAR",
        allow_file_envvar=True,
    )
    def cli(nums, pair, pairs, shout):
        return (nums, pair, pairs, shout)

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("M_VAR_FILE", str(multi_file))
        mp.setenv("P_VAR_FILE", str(pair_file))
        mp.setenv("B_VAR_FILE", str(batch_file))
        mp.setenv("F_VAR_FILE", str(flag_file))
        assert cli.main([], standalone_mode=False) == (
            (10, 20, 30),
            (4, 5),
            ((1, 2), (3, 4)),
            "custom-mode",
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("F_VAR_FILE", str(exact_flag_file))
        assert cli.main([], standalone_mode=False) == ((), None, (), "custom-mode")
