"""Lifecycle metadata across upgrades and writers unaware of migration 008.
"""
import sqlite3
from pathlib import Path

import pytest

from seeqret.migrations.db_v_008 import init_db_v_008
from seeqret.migrations.initialize_database import init_db
from seeqret.models import Secret
from seeqret.seeqrypt.aes_fernet import decrypt_string
from seeqret.seeqrypt.utils import generate_symetric_key, load_symetric_key
from seeqret.storage.sqlite_storage import SqliteStorage, UpgradeRequired


REF = ('app', 'dev', 'API_KEY')
DEADLINE = '2027-01-12T00:00:00Z'


@pytest.fixture
def legacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SqliteStorage:
    """Create the subset of the shared migration 007 schema used here.
    """
    monkeypatch.setenv('SEEQRET', str(tmp_path))
    storage = SqliteStorage()
    with storage.connection() as cn:
        cn.executescript("""
            create table migrations (id integer primary key, version integer not null);
            insert into migrations (version) values (7);
            create table secrets (
                id integer primary key, app text not null, env text not null,
                key text not null, value text not null, type text default 'str',
                updated bool default false, updated_at integer, unique(app, env, key)
            );
        """)
    storage.add_secret(Secret(*REF, value=b'opaque', updated_at=42))
    return storage


@pytest.fixture
def tracked(legacy: SqliteStorage, tmp_path: Path) -> SqliteStorage:
    """Upgrade a populated vault and record both policy and observations.
    """
    generate_symetric_key(tmp_path / 'seeqret.key')
    init_db_v_008(tmp_path)
    legacy.track_secret(
        *REF, provider='gitlab-group', owner='alice', resource='our-group',
        token_id='12345', rotate_before_days=30, rotate_every_days=90,
        expires_at=DEADLINE, expiry_kind='date', expiry_source='manual',
        issued_at='2026-09-01T00:00:00Z', rotated_at='2026-10-01T00:00:00Z',
    )
    return legacy


def test_upgrade(legacy: SqliteStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Old vaults read as untracked before and after idempotent upgrade.
    """
    before = legacy.fetch_lifecycle()
    assert len(before) == 1 and not before[0]['tracked']
    with pytest.raises(UpgradeRequired, match='seeqret upgrade'):
        legacy.track_secret(*REF, owner='alice')
    monkeypatch.chdir(tmp_path.parent)
    init_db(tmp_path.name, 'test', 'test@example.com')
    init_db_v_008(tmp_path)
    assert legacy.fetch_lifecycle() == before
    with legacy.connection() as cn:
        assert cn.execute('select version from migrations order by id').fetchall() == [(7,), (8,)]
        columns = cn.execute("pragma table_info('secrets')").fetchall()
        assert [(c[1], c[2], c[3]) for c in columns[-2:]] == [
            ('expires_at', 'TEXT', 0), ('rotated_at', 'TEXT', 0),
        ]


def test_damaged_vault(tracked: SqliteStorage, tmp_path: Path) -> None:
    """Failed writes leave metadata intact and broken schemas fail loudly.
    """
    before = tracked.fetch_lifecycle()
    (tmp_path / 'seeqret.key').write_bytes(b'bad key')
    with pytest.raises(OSError):
        tracked.track_secret(*REF, owner='new', resource='group')
    assert tracked.fetch_lifecycle() == before
    with tracked.connection() as cn:
        cn.execute('drop table secret_lifecycle')
    with pytest.raises(sqlite3.DatabaseError):
        tracked.fetch_lifecycle()


def test_missing_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither lifecycle command may silently create an empty database.
    """
    monkeypatch.setenv('SEEQRET', str(tmp_path))
    storage = SqliteStorage()
    with pytest.raises(sqlite3.OperationalError):
        storage.fetch_lifecycle()
    with pytest.raises(sqlite3.OperationalError):
        storage.track_secret(*REF)
    assert not (tmp_path / 'seeqrets.db').exists()


def test_metadata_only(tracked: SqliteStorage, tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Deny SQL reads of values and encrypted configuration at the engine.
    """
    with tracked.connection() as cn:
        resource, token = cn.execute('select resource, token_id from secret_lifecycle').fetchone()
        assert cn.execute('select value, updated_at from secrets').fetchone() == (b'opaque', 42)
    keyfile = tmp_path / 'seeqret.key'
    cipher = load_symetric_key(keyfile)
    assert decrypt_string(cipher, resource) == b'our-group'
    assert decrypt_string(cipher, token) == b'12345'
    keyfile.unlink()
    connect = sqlite3.connect

    def guarded_connect(*args, **kwargs) -> sqlite3.Connection:
        cn = connect(*args, **kwargs)
        cn.set_authorizer(lambda action, table, column, db, trigger: (
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ
            and column in ('value', 'resource', 'token_id') else sqlite3.SQLITE_OK
        ))
        return cn

    monkeypatch.setattr(sqlite3, 'connect', guarded_connect)
    before, = tracked.fetch_lifecycle()
    tracked.track_secret(*REF, owner='bob', rotated_at=None)
    after, = tracked.fetch_lifecycle()
    assert after == dict(before, owner='bob', rotated_at=None)
    assert after['expires_at'] == DEADLINE
    assert after['tracked'] and after['expiry_kind'] == 'date'
    assert after['expiry_source'] == 'manual'


@pytest.mark.parametrize('writer', ['edit', 'import', 'legacy'])
def test_replacement(tracked: SqliteStorage, monkeypatch: pytest.MonkeyPatch,
                     writer: str) -> None:
    """Invalidate on changed ciphertext even with same-second or older stamps.
    """
    before, = tracked.fetch_lifecycle()
    with tracked.connection() as cn:
        cn.execute('update secrets set value = value')
    assert tracked.fetch_lifecycle() == [before]
    if writer == 'edit':
        monkeypatch.setattr('seeqret.storage.sqlite_storage.time.time', lambda: 42)
        tracked.update_secret(Secret(*REF, value=b'changed'))
    elif writer == 'import':
        tracked.upsert_secret(Secret(*REF, value=b'changed', updated_at=1))
    else:
        with tracked.connection() as cn:
            cn.execute('update secrets set value = ?', (b'changed',))

    after, = tracked.fetch_lifecycle()
    assert after['revision'] and after['revision'] != before['revision']
    assert after == dict(
        before, revision=after['revision'], expires_at=None, rotated_at=None,
        issued_at=None, expiry_source=None, expiry_kind='unknown',
    )
    with tracked.connection() as cn:
        resource, token = cn.execute('select resource, token_id from secret_lifecycle').fetchone()
        assert resource and token is None
        stamp, = cn.execute('select updated_at from secrets').fetchone()
        assert stamp == (1 if writer == 'import' else 42)


@pytest.mark.parametrize('method', ['bulk', 'replace', 'reuse_id'])
def test_recreated_secret_is_untracked(tracked: SqliteStorage, method: str) -> None:
    """A replacement row must never inherit policy or a credential revision.
    """
    if method == 'bulk':
        tracked.add_secret(Secret('app', 'dev', 'OTHER', value=b'other'))
        tracked.track_secret('app', 'dev', 'OTHER', owner='bob')
        tracked.remove_secrets(app='app')
        tracked.add_secret(Secret(*REF, value=b'restored'))
    else:
        with tracked.connection() as cn:
            cn.execute('pragma recursive_triggers = off')
            cn.execute("""
                insert or replace into secrets (id, app, env, key, value)
                values (?, ?, ?, ?, ?)
            """, (1 if method == 'reuse_id' else None, *REF, b'restored'))
    with tracked.connection() as cn:
        assert cn.execute('select count(*) from secret_lifecycle').fetchone() == (0,)
    row, = tracked.fetch_lifecycle()
    assert not row['tracked'] and row['owner'] is None


def test_exact_metadata_write(tracked: SqliteStorage) -> None:
    """Literal underscores in an exact key cannot select a similar key.
    """
    tracked.add_secret(Secret('app', 'dev', 'APIXKEY', value=b'other'))
    tracked.track_secret(*REF, owner='alice')
    rows = {row['key']: row for row in tracked.fetch_lifecycle()}
    assert rows['API_KEY']['owner'] == 'alice'
    assert not rows['APIXKEY']['tracked']
    with pytest.raises(ValueError):
        tracked.track_secret(*REF, value='unrecognized')
    with pytest.raises(ValueError):
        tracked.track_secret('app', 'dev', 'ABSENT', owner='nobody')


def test_ambiguous_reference(legacy: SqliteStorage, tmp_path: Path) -> None:
    """Reject duplicated references in a vault missing its unique constraint.
    """
    with legacy.connection() as cn:
        cn.executescript("""
            alter table secrets rename to old_secrets;
            create table secrets as select * from old_secrets;
            insert into secrets select * from old_secrets;
        """)
    init_db_v_008(tmp_path)
    with pytest.raises(ValueError, match='found 2'):
        legacy.track_secret(*REF, owner='nobody')
    assert not any(row['tracked'] for row in legacy.fetch_lifecycle())


def test_metadata_write_atomic(tracked: SqliteStorage) -> None:
    """A rejected policy correction rolls back its matching date change.
    """
    before = tracked.fetch_lifecycle()
    with tracked.connection() as cn:
        cn.execute("""
            create trigger reject_policy before update on secret_lifecycle
            begin select raise(abort, 'policy write failed'); end
        """)
    with pytest.raises(sqlite3.IntegrityError, match='policy write failed'):
        tracked.track_secret(*REF, expires_at=None, expiry_kind='never')
    assert tracked.fetch_lifecycle() == before
