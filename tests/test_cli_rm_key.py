"""Confirmation and preview behavior for `seeqret rm key`.
"""
from pathlib import Path

import pytest
from click.testing import CliRunner

from seeqret.cli_group_add import key as add_key
from seeqret.cli_group_rm import key as rm_key
from seeqret.db_utils import debug_secrets
from seeqret.main import init
from seeqret.storage.sqlite_storage import SqliteStorage


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    """Create an isolated vault with the same key in two environments.
    """
    monkeypatch.setenv('SEEQRET', str(tmp_path / 'seeqret'))
    runner = CliRunner(env=dict(TESTING='TRUE'))
    result = runner.invoke(init, [
        str(tmp_path), '--user=test', '--email=test@example.com',
    ])
    assert result.exit_code == 0, result.output
    for env in ('dev', 'prod'):
        result = runner.invoke(add_key, [
            'FOO', 'private-value', '--app=myapp', f'--env={env}',
        ])
        assert result.exit_code == 0, result.output
        SqliteStorage().track_secret('myapp', env, 'FOO', owner=env)
    return runner


def test_rm_key(runner: CliRunner) -> None:
    """Confirmation deletes only the matching key.
    """
    result = runner.invoke(rm_key, ['myapp:dev:FOO'], input='y\n')
    assert result.exit_code == 0, result.output
    assert [row[:3] for row in debug_secrets()] == [('myapp', 'prod', 'FOO')]
    # Check for orphaned metadata too. A report only shows existing secrets.
    with SqliteStorage().connection() as cn:
        assert cn.execute('select owner from secret_lifecycle').fetchall() == [('prod',)]


def test_rm_key_declined(runner: CliRunner) -> None:
    """Preview the matches without showing values and honor a refusal.
    """
    before = debug_secrets()
    tracking = SqliteStorage().fetch_lifecycle()
    result = runner.invoke(rm_key, ['myapp::FOO'], input='n\n')
    assert result.exit_code == 0, result.output
    assert debug_secrets() == before
    assert SqliteStorage().fetch_lifecycle() == tracking
    assert 'Aborting delete.' in result.output
    assert 'FOO' in result.output
    assert 'private-value' not in result.output


@pytest.mark.parametrize('blank', ['', '   '])
def test_rm_key_empty_filter(runner: CliRunner, blank: str) -> None:
    """Reject an empty filter before prompting, even with yes on stdin.
    """
    before = debug_secrets()
    tracking = SqliteStorage().fetch_lifecycle()
    result = runner.invoke(rm_key, [blank], input='y\n')
    assert debug_secrets() == before
    assert SqliteStorage().fetch_lifecycle() == tracking
    assert result.exit_code == 2
    assert 'FILTER cannot be empty.' in result.output
    assert 'Delete secrets?' not in result.output
