import pytest
from click.exceptions import BadParameter
from click.testing import CliRunner
import click

def rule(*rule_ids):
    def decorator(fn):
        fn._rule_ids = rule_ids
        return fn
    return decorator

@rule('R1')
def test_option_conflicts():
    @click.command()
    @click.option('--foo', is_flag=True)
    @click.option('--bar', is_flag=True, conflicts_with=['--foo'])
    def cli(foo, bar):
        click.echo(f"foo={foo}, bar={bar}")

    runner = CliRunner()
    result = runner.invoke(cli, ['--foo', '--bar'])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output
