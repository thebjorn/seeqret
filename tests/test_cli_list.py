"""Display and export behavior for seeqret list.
"""
from pathlib import Path

import pytest
from click.testing import CliRunner

from seeqret.cli_group_add import key
from seeqret.console_utils import abbreviate_secret
from seeqret.main import get, init, list as list_secrets


def test_abbreviate_secret() -> None:
    """Show at most half of a value, including at the 16-character boundary.
    """
    assert abbreviate_secret('0123456789abcdef') == '0123...cdef'
    assert abbreviate_secret('0123456789abcde') == '...'
    assert abbreviate_secret('') == '...'
    assert abbreviate_secret(5432) == '...'


@pytest.mark.parametrize(('value', 'preview'), [
    ('4bfe0123456789004abe', '4bfe...4abe'),
    ('short-secret', '...'),
    ('abcd01234567[/u]', 'abcd...[/u]'),
])
def test_list_abbreviates_values(tmp_path: Path, value: str, preview: str) -> None:
    """Render previews literally and keep full values for --env and get.
    """
    runner = CliRunner(env=dict(TESTING='TRUE', SEEQRET=str(tmp_path / 'seeqret')))
    result = runner.invoke(init, [
        str(tmp_path), '--user=test', '--email=test@example.com',
    ])
    assert result.exit_code == 0, result.output
    result = runner.invoke(key, ['FOO', value, '--app=a', '--env=dev'])
    assert result.exit_code == 0, result.output

    result = runner.invoke(list_secrets)
    assert result.exit_code == 0, result.output
    assert preview in result.output
    assert value not in result.output

    result = runner.invoke(list_secrets, ['--env'])
    assert result.exit_code == 0, result.output
    assert result.output == f'FOO="{value}"\n'

    result = runner.invoke(get, ['a:dev:FOO'])
    assert result.exit_code == 0, result.output
    assert result.output == f'{value}\n'
