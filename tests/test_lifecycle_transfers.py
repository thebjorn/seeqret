"""Check that replacement invalidates observations and policy stays local.
"""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from seeqret.main import cli
from seeqret.models import Secret
from seeqret.run_utils import current_user, seeqret_dir
from seeqret.seeqrypt.nacl_backend import load_private_key
from seeqret.serializers.jsoncrypt_serializer import JsonCryptSerializer
from seeqret.storage.sqlite_storage import SqliteStorage


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    """Track one synthetic credential in an isolated vault.
    """
    monkeypatch.setenv('SEEQRET', str(tmp_path / 'seeqret'))
    runner = CliRunner(env=dict(TESTING='TRUE'))
    result = runner.invoke(cli, [
        'init', str(tmp_path), '--user', current_user(), '--email=test@example.com',
    ])
    assert result.exit_code == 0, result.output
    storage = SqliteStorage()
    storage.add_secret(Secret('app', 'prod', 'API_KEY', plaintext_value='original'))
    storage.track_secret(
        'app', 'prod', 'API_KEY', owner='local-owner', rotate_before_days=14,
        provider='gitlab-group', resource='local-group', token_id='123',
        expires_at='2027-01-01T00:00:00Z', expiry_kind='date', expiry_source='manual',
        issued_at='2026-01-01T00:00:00Z', rotated_at='2026-06-01T00:00:00Z',
    )
    return runner


def _assert_replaced() -> None:
    storage = SqliteStorage()
    assert storage.fetch_secrets(key='API_KEY')[0].value == 'replacement'
    row, = storage.fetch_lifecycle()
    assert row['owner'] == 'local-owner'
    assert row['provider'] == 'gitlab-group'
    assert row['rotate_before_days'] == 14
    assert row['expiry_kind'] == 'unknown'
    for field in ('expiry_source', 'expires_at', 'issued_at', 'rotated_at'):
        assert row[field] is None


@pytest.mark.parametrize('args', [
    ['edit', 'value', 'app:prod:API_KEY', 'replacement'],
    ['add', 'key', 'API_KEY', 'replacement', '--app=app', '--env=prod', '--force'],
    ['importenv', '.env', '--app=app', '--env=prod', '--update'],
])
def test_local_replacement(runner: CliRunner, args: list[str]) -> None:
    """Local changes cannot establish the new credential's dates.
    """
    with runner.isolated_filesystem():
        Path('.env').write_text('API_KEY=replacement\n', encoding='utf-8')
        result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    _assert_replaced()


def test_load_keeps_policy_local(runner: CliRunner) -> None:
    """Import a real encrypted value with old and untrusted metadata.
    """
    storage = SqliteStorage()
    with storage.connection() as cn:
        resource, = cn.execute('select resource from secret_lifecycle').fetchone()
    with seeqret_dir():
        admin = storage.fetch_admin()
        serializer = JsonCryptSerializer(
            sender=admin, receiver=admin, sender_private_key=load_private_key('private.key'),
        )
        payload = json.loads(serializer.dumps([
            Secret('app', 'prod', 'API_KEY', plaintext_value='replacement', updated_at=1234),
        ], 'linux'))
    payload['secrets'][0].update(
        expires_at='2030-01-01T00:00:00Z', owner='foreign-owner',
        provider='manual', resource='foreign-group', token_id='999', rotate_before_days=1,
    )
    result = runner.invoke(cli, ['load', '-u', admin.username, '-v', json.dumps(payload)])
    assert result.exit_code == 0, result.output
    assert storage.fetch_secrets()[0].updated_at == 1234
    with storage.connection() as cn:
        row = cn.execute('select resource, token_id from secret_lifecycle').fetchone()
        assert row == (resource, None)
    _assert_replaced()


@pytest.mark.parametrize('serializer', ['json-crypt', 'backup'])
def test_export_omits_tracking(runner: CliRunner, tmp_path: Path, serializer: str) -> None:
    """JSON transfers and the HTML backup payload keep the v006 wire fields.
    """
    path = tmp_path / 'export.json'
    result = runner.invoke(cli, [
        'export', '--to=self', '-f', 'app:prod:API_KEY', '-s', serializer, '-o', str(path),
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(path.read_text(encoding='utf-8'))
    secret, = payload['secrets']
    assert set(secret) == {'app', 'env', 'key', 'type', 'value', 'updated_at'}
    assert 'local-owner' not in json.dumps(payload)


def test_list_env_omits_tracking(runner: CliRunner) -> None:
    """The .env output remains usable without local lifecycle metadata.
    """
    result = runner.invoke(cli, ['list', '--env'])
    assert result.exit_code == 0, result.output
    assert result.output == 'API_KEY="original"\n'
