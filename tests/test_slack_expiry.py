"""Aggregate expiry alerts, using a temporary vault and a fake Slack API.
"""
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from seeqret import cli_group_slack
from seeqret.lifecycle.deadlines import parse_instant
from seeqret.main import cli
from seeqret.models import Secret
from seeqret.run_utils import current_user
from seeqret.slack import client
from seeqret.slack.config import SLACK_KEYS, slack_config_set
from seeqret.slack.expiry import notify_expiry
from seeqret.storage.sqlite_storage import SqliteStorage


_ARGS = ['slack', 'notify-expiry', '--channel', 'C1']


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Set up an approved channel and two credentials with the same deadline.
    """
    api = Mock()
    monkeypatch.setattr(client, 'WebClient', Mock(return_value=api))
    api.conversations_info.return_value = {
        'ok': True, 'channel': {'id': 'C1', 'is_private': True, 'is_member': True},
    }
    api.chat_postMessage.return_value = {'ok': True, 'channel': 'C1', 'ts': '1'}
    monkeypatch.setenv('SEEQRET', str(tmp_path / 'seeqret'))
    result = CliRunner(env={'TESTING': 'TRUE'}).invoke(cli, [
        'init', str(tmp_path), '--user', current_user(), '--email=test@example.com',
    ])
    assert result.exit_code == 0, result.output
    storage = SqliteStorage()
    config = dict(channel_id='C1', user_token='private-token',
                  mfa_attested_at=time.time(), token_created_at=time.time())
    for name, value in config.items():
        slack_config_set(storage, SLACK_KEYS[name], value)
    for key in ('KEY1', 'KEY2'):
        # Deliberately unreadable ciphertext catches accidental value access.
        storage.add_secret(Secret('app', 'prod', key, value=b'unreadable'))
        storage.track_secret(
            'app', 'prod', key, owner='private-owner', expiry_kind='date',
            expires_at='2027-03-03', rotate_before_days=2,
        )
    clock = Mock()
    clock.now.return_value = parse_instant('2027-03-03')
    monkeypatch.setattr(cli_group_slack, 'datetime', clock)
    return api


def test_thresholds_and_recovery(web: Mock) -> None:
    """Send each crossing once, then confirm recovery without disclosing details.
    """
    runner = CliRunner()
    clock = cli_group_slack.datetime.now
    deadline = parse_instant('2027-03-01')
    clock.return_value = deadline - timedelta(days=30, seconds=1)
    assert runner.invoke(cli, _ARGS).exit_code == 0
    web.conversations_info.assert_not_called()
    for days, label in [(30, 'due within 30d'), (7, 'due within 7d'),
                        (1, 'due within 1d'), (0, 'due'), (-2, 'expired')]:
        clock.return_value = deadline - timedelta(days=days)
        for _ in range(2):
            result = runner.invoke(cli, _ARGS)
            assert result.exit_code == 0, result.output
        web.chat_postMessage.assert_called_once_with(
            channel='C1', text=f'Seeqret deadline update (2 {label}).',
        )
        web.reset_mock()

    storage = SqliteStorage()
    assert b'KEY1' not in storage.kv_get('slack.expiry_markers')
    storage.update_secret(Secret('app', 'prod', 'KEY1', value=b'replaced'))
    assert runner.invoke(cli, _ARGS).exit_code == 0
    web.chat_postMessage.assert_not_called()
    storage.track_secret('app', 'prod', 'KEY1', expiry_kind='date', expires_at='2028-01-01')
    for _ in range(2):
        assert runner.invoke(cli, _ARGS).exit_code == 0
    web.chat_postMessage.assert_called_once_with(
        channel='C1', text='Seeqret deadline update (1 recovered).',
    )


def test_changed_revision_or_deadline(web: Mock) -> None:
    """Re-alert on replacement and corrected dates within the same threshold.
    """
    runner = CliRunner()
    storage = SqliteStorage()
    assert runner.invoke(cli, _ARGS).exit_code == 0
    web.reset_mock()
    storage.update_secret(Secret('app', 'prod', 'KEY1', value=b'replaced'))
    storage.track_secret('app', 'prod', 'KEY1', expiry_kind='date', expires_at='2027-03-03')
    storage.track_secret('app', 'prod', 'KEY2', expires_at='2027-03-02')
    assert runner.invoke(cli, _ARGS).exit_code == 0
    web.chat_postMessage.assert_called_once_with(
        channel='C1', text='Seeqret deadline update (2 expired).',
    )


def test_skip_untracked_and_invalid(web: Mock) -> None:
    """Bad or missing observations must not result in alerts or recoveries.
    """
    storage = SqliteStorage()
    with storage.connection() as cn:
        cn.execute('delete from secret_lifecycle where secret_id = 1')
        cn.execute("update secrets set expires_at = 'bad-date' where id = 2")
    sent = notify_expiry(storage, client.SlackClient('test'), 'C1', parse_instant('2027-03-03'))
    assert not sent
    web.conversations_info.assert_not_called()
    web.chat_postMessage.assert_not_called()
    assert storage.kv_get('slack.expiry_markers') is None


def test_guard_channel_and_preflight(web: Mock) -> None:
    """Require explicit opt-in, a healthy session and a still-private destination.
    """
    runner = CliRunner()
    assert runner.invoke(cli, _ARGS[:2]).exit_code == 2
    assert runner.invoke(cli, _ARGS[:-1] + ['C2']).exit_code == 1
    web.conversations_info.assert_not_called()
    web.conversations_info.return_value['channel']['is_private'] = False
    assert runner.invoke(cli, _ARGS).exit_code == 1
    slack_config_set(SqliteStorage(), SLACK_KEYS['mfa_attested_at'], 0)
    assert runner.invoke(cli, _ARGS).exit_code == 1
    SqliteStorage().kv_set(SLACK_KEYS['user_token'], b'bad-config')
    result = runner.invoke(cli, _ARGS)
    assert result.exit_code == 1
    assert 'Cannot read Slack configuration.' in result.output
    web.conversations_info.assert_called_once_with(channel='C1')
    web.chat_postMessage.assert_not_called()


def test_failed_delivery_is_redacted_and_retried(web: Mock) -> None:
    """Leave markers untouched after failed or unconfirmed posts.
    """
    runner = CliRunner()
    web.chat_postMessage.side_effect = [
        RuntimeError('private-token'), {'ok': False}, web.chat_postMessage.return_value,
    ]
    for _ in range(2):
        result = runner.invoke(cli, _ARGS)
        assert result.exit_code == 1
        assert 'private-token' not in result.output
        assert SqliteStorage().kv_get('slack.expiry_markers') is None
    assert runner.invoke(cli, _ARGS).exit_code == 0
    assert web.chat_postMessage.call_count == 3
