"""Offline lifecycle commands against isolated vaults."""
import json
import socket
from pathlib import Path

import pytest
from click.testing import CliRunner
from cryptography.fernet import Fernet

from seeqret import cli_group_lifecycle
from seeqret.lifecycle.deadlines import parse_instant
from seeqret.main import cli
from seeqret.models import Secret
from seeqret.run_utils import current_user
from seeqret.storage.sqlite_storage import SqliteStorage


REF = 'app:prod:GITLAB_PAT'


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    """Deny network access and decryption throughout CLI execution.
    """
    def forbidden(*args, **kwargs) -> None:
        pytest.fail('Unexpected decryption or network access.')

    monkeypatch.setenv('SEEQRET', str(tmp_path / 'seeqret'))
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(Fernet, 'decrypt', forbidden)
    runner = CliRunner(env={'TESTING': 'TRUE'})
    result = runner.invoke(cli, [
        'init', str(tmp_path), '--user', current_user(), '--email=test@example.com',
    ])
    assert result.exit_code == 0, result.output
    storage = SqliteStorage()
    for name in ('GITLAB_PAT', 'DD_API_KEY', 'CRON_SECRET'):
        storage.add_secret(Secret('app', 'prod', name, value=b'unreadable'))
    return runner


@pytest.fixture
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the UTC clock where the expected status depends on the date.
    """
    monkeypatch.setattr(cli_group_lifecycle, '_now', lambda: parse_instant('2026-12-31'))


def _report(runner: CliRunner, *args: str, code: int = 0) -> dict:
    result = runner.invoke(cli, ['expiry', '--json', *args])
    assert result.exit_code == code, result.output
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.usefixtures('fixed_clock')
def test_report(runner: CliRunner, tmp_path: Path) -> None:
    """The plan's examples work with no secret decryption or network calls.
    """
    for args in [
        [REF, '--provider', 'gitlab-group', '--resource', 'private-group',
         '--token-id', 'private-id', '--expires', '2027-01-12',
         '--rotate-before', '30d', '--owner', 'alex'],
        ['app:prod:DD_API_KEY', '--provider', 'datadog-eu', '--no-expiry',
         '--issued-at', '2026-09-01', '--rotate-every', '90d', '--owner', 'alex'],
    ]:
        result = runner.invoke(cli, ['track', *args])
        assert result.exit_code == 0, result.output
        assert 'private-' not in result.output

    (tmp_path / 'seeqret' / 'seeqret.key').unlink()
    result = runner.invoke(cli, ['expiry', 'app:prod:*'])
    assert result.exit_code == 0, result.output
    assert [line.split() for line in result.stdout.splitlines()[1:4]] == [
        ['app:prod:DD_API_KEY', 'never', '2026-11-30', 'unchecked', 'alex', 'due'],
        [REF, '2027-01-12', '2026-12-13', 'unchecked', 'alex', 'due'],
        ['app:prod:CRON_SECRET', 'unknown', 'unknown', 'unchecked', '-', 'untracked'],
    ]
    report = _report(runner, '--within', '30d', '--strict', code=1)
    assert 'private-' not in json.dumps(report)
    assert 'unreadable' not in json.dumps(report)
    assert report['summary']['untracked'] == report['summary']['unknown'] == 1
    assert report['summary']['shown'] == report['summary']['due'] == 2
    dd, gl = report['entries']
    assert dd['expiry_kind'] == 'never' and dd['expires_at'] is None
    assert gl['expires_at'] == '2027-01-12T00:00:00Z'
    assert gl['expiry_source'] == 'manual' and gl['checked_at'] is None
    assert _report(runner, '::CRON_*', '--strict')['summary']['untracked'] == 1
    assert _report(runner, ':prod:DD_*,GITLAB_?AT')['entries'] == [dd, gl]
    assert _report(runner, ':dev:', '--strict')['entries'] == []


@pytest.mark.usefixtures('fixed_clock')
def test_corrections(runner: CliRunner) -> None:
    """A partial update preserves the baseline, policy and owner unless cleared.
    """
    def track(*args: str) -> None:
        result = runner.invoke(cli, ['track', REF, *args])
        assert result.exit_code == 0, result.output

    track('--owner', 'alex', '--rotate-every', '30d', '--no-expiry')
    result = runner.invoke(cli, ['expiry', REF])
    assert 'incomplete (missing baseline)' in result.stdout
    report = _report(runner, REF, '--strict', '--within', '0d', code=1)
    assert report['entries'] == [] and report['summary']['incomplete'] == 1
    track('--rotated-at', '2026-12-31T01:00:00+01:00')
    entry, = _report(runner, REF, '--within', '30d', '--strict', code=1)['entries']
    assert entry['owner'] == 'alex' and entry['provider'] == 'manual'
    assert entry['rotated_at'] == '2026-12-31T00:00:00Z'
    assert entry['status'] == 'upcoming'
    track('--clear', 'rotate-every', '--expires', '2026-12-31')
    entry, = _report(runner, REF, '--strict', code=1)['entries']
    assert entry['status'] == 'expired' and entry['rotate_every_days'] is None
    track('--unknown-expiry')
    entry, = _report(runner, REF, '--strict', code=1)['entries']
    assert entry['expiry_kind'] == 'unknown' and entry['expires_at'] is None
    track('--no-expiry')
    assert _report(runner, REF, '--strict')['summary']['ok'] == 1


@pytest.mark.parametrize('args', [
    ['track', 'GITLAB_PAT'], ['track', 'app::GITLAB_PAT'], ['track', 'a:b:c:d'],
    ['track', 'app:prod:*'], ['track', 'app:prod:GITLAB_?AT'], ['track', 'app:[p]:K'],
    ['track', 'app:prod:A,B'], ['track', 'app:prod:NONEXISTENT'],
    ['track', REF, '--no-expiry', '--expires', '2027-01-01'],
    ['track', REF, '--rotated-at', '2026-12-30T09:00'],
    ['track', REF, '--owner', 'me', '--clear', 'owner'],
    ['track', REF, '--owner', '  '],
    ['track', REF, '--rotate-every', '0d'], ['track', REF, '--rotate-before', '-1d'],
    ['track', REF, '--expires', '2020-04-01', '--rotate-before', '740000d'],
    ['expiry', '--within', 'today'], ['expiry', '--within', '3652058d'],
    ['expiry', 'a:b:c:d', '--json'],
])
def test_usage_error(runner: CliRunner, args: list[str]) -> None:
    """Usage errors go to stderr without registering even a partial policy.
    """
    result = runner.invoke(cli, args)
    assert result.exit_code == 2, result.output
    assert not result.stdout and result.stderr
    assert not any(row['tracked'] for row in SqliteStorage().fetch_lifecycle())


def test_invalid_metadata(runner: CliRunner) -> None:
    """A malformed row is a strict finding, not a broken JSON stream.
    """
    assert runner.invoke(cli, ['track', REF, '--expires', '2027-01-01']).exit_code == 0
    with SqliteStorage().connection() as cn:
        cn.execute('update secrets set expires_at = ? where key = ?', (b'corrupt', 'GITLAB_PAT'))
    report = _report(runner, '--strict', code=1)
    assert report['summary']['invalid'] == 1
    assert 'corrupt' not in json.dumps(report)
    assert _report(runner, '--within', '30d')['summary']['invalid'] == 1
    result = runner.invoke(cli, ['expiry'])
    assert result.exit_code == 0 and 'invalid' in result.output


def test_unreadable_reference(runner: CliRunner) -> None:
    """A reference that cannot be filtered makes the whole report unreliable.
    """
    with SqliteStorage().connection() as cn:
        cn.execute('update secrets set key = ? where key = ?', (b'bad-key', 'GITLAB_PAT'))
    result = runner.invoke(cli, ['expiry', '--json'])
    assert result.exit_code == 3
    assert not result.stdout and 'bad-key' not in result.stderr


def test_no_vault(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Help works without configuration and upgrade never creates a vault.
    """
    monkeypatch.delenv('SEEQRET', raising=False)
    monkeypatch.setenv('CI', 'true')
    runner = CliRunner()
    assert runner.invoke(cli, ['expiry', '--help']).exit_code == 0
    result = runner.invoke(cli, ['expiry', '--json'])
    assert result.exit_code == 3 and not result.stdout
    monkeypatch.setenv('SEEQRET', str(tmp_path))
    result = runner.invoke(cli, ['upgrade'])
    assert result.exit_code == 1 and 'No vault to upgrade' in result.stderr
    assert not (tmp_path / 'seeqrets.db').exists()


def test_upgrade_requires_owner(runner: CliRunner) -> None:
    """A valid non-owner cannot upgrade a vault missing its owner row.
    """
    with SqliteStorage().connection() as cn:
        cn.execute('update users set id = 2 where id = 1')
    result = runner.invoke(cli, ['upgrade'])
    assert result.exit_code == 1 and 'without an owner' in result.stderr


def test_upgrade_relative_vault(runner: CliRunner, tmp_path: Path,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Read a v007 vault before upgrading it, then track without a key file.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('SEEQRET', 'seeqret')
    (tmp_path / 'seeqret' / 'seeqret.key').unlink()
    with SqliteStorage().connection() as cn:
        cn.executescript("""
            drop trigger lifecycle_value_changed;
            drop trigger lifecycle_deleted;
            drop trigger lifecycle_inserted;
            drop table secret_lifecycle;
            alter table secrets drop column expires_at;
            alter table secrets drop column rotated_at;
            delete from migrations where version = 8;
        """)
    assert _report(runner, '--strict')['summary']['untracked'] == 3
    args = ['track', REF, '--expires', '2027-01-12']
    result = runner.invoke(cli, args)
    assert result.exit_code == 3 and 'seeqret upgrade' in result.stderr
    assert runner.invoke(cli, ['upgrade']).exit_code == 0
    result = runner.invoke(cli, ['track', REF, '--token-id', 'private-id'])
    assert result.exit_code == 3 and 'private-id' not in result.output
    assert runner.invoke(cli, args).exit_code == 0
    assert _report(runner)['summary']['tracked'] == 1
    before, = _report(runner, REF)['entries']
    result = runner.invoke(cli, ['track', REF, '--owner', 'new', '--rotate-before', '900000d'])
    assert result.exit_code == 2
    assert _report(runner, REF)['entries'] == [before]


def test_vault_errors(runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing, unauthorized and unreadable vaults are operational errors.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('SEEQRET', 'seeqret')
    assert _report(runner, '--strict')['summary']['untracked'] == 3
    with SqliteStorage().connection() as cn:
        cn.execute('delete from users')
    result = runner.invoke(cli, ['list'])
    assert result.exit_code == 2 and 'not a valid user' in result.stderr
    for state in ('unauthorized', 'missing', 'unreadable'):
        if state == 'missing':
            monkeypatch.setenv('SEEQRET', str(tmp_path))
        elif state == 'unreadable':
            (tmp_path / 'seeqrets.db').write_bytes(b'corrupt database')
        result = runner.invoke(cli, ['expiry', '--json', '--strict'])
        assert result.exit_code == 3, result.output
        assert not result.stdout and result.stderr
