import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from logging import getLogger
from pathlib import Path

from ..lifecycle.deadlines import as_utc, parse_instant, validate_policy
from ..migrations.utils import current_version, table_exists
from ..models import User, Secret, Remote
from ..run_utils import get_seeqret_dir
from ..seeqrypt.aes_fernet import encrypt_string
from ..seeqrypt.utils import load_symetric_key
from .storage import Storage

logger = getLogger(__name__)


class UpgradeRequired(RuntimeError):
    """The vault needs a schema upgrade before this write.
    """


def one_line(txt):
    res = txt.replace('\n', ' ').strip()
    return re.sub(r'\s+', ' ', res).strip()


def glob_to_sql(glob_pattern: str) -> str:
    """
    Convert a glob-like pattern (with * and ?) to a SQL WHERE clause string
    and parameters.

    Args:
        glob_pattern (str): Glob pattern to convert.

    Returns:
        tuple: A tuple with a SQL WHERE clause and parameter list.
    """
    sql_pattern = glob_pattern.replace("*", "%").replace("?", "_")
    return sql_pattern


class SqliteStorage(Storage):
    def __init__(self, fname='seeqrets.db'):
        super().__init__('sqlite')
        self.fname = fname

    def storage_location(self):
        return os.path.join(get_seeqret_dir(), self.fname)

    @contextmanager
    def connection(self, *, mode: str | None = None) -> Iterator[sqlite3.Connection]:
        """Open a transaction, optionally requiring an existing database.
        """
        path = self.storage_location()
        logger.debug('Connecting to SQLite: %s', path)
        if mode is not None:
            path = f'{Path(path).resolve().as_uri()}?mode={mode}'
        with closing(sqlite3.connect(path, uri=mode is not None)) as cn, cn:
            yield cn
        logger.debug('Closed connection to SQLite: %s', path)

    def _where_field(self, field: str, value: str) -> tuple[str, list]:
        op = 'like' if re.search(r'[\[.*]', value) else '='
        return f"{field} {op} ? ", [glob_to_sql(value) if op == 'like' else value]

    def _where_field_or(self, field: str, values: list) -> tuple[str, list]:
        where = []
        params = []
        for v in values:
            if v == '*':
                where_clause = f"{field} = ?"
                params.append(v)
            else:
                where_clause, where_params = self._where_field(field, v)
                params.extend(where_params)
            where.append(where_clause)
        return '(' + ' or '.join(where) + ')', params

    def _where_clause(self, filters: dict) -> tuple[str, list]:
        where = []
        params = []
        if filters:
            for k, v in filters.items():
                if ',' in v:
                    where_clause, where_params = self._where_field_or(k, v.split(','))
                else:
                    where_clause, where_params = self._where_field(k, v)
                where.append(where_clause)
                params.extend(where_params)
            return ' where ' + ' and '.join(where), params
        return '', []

    def execute_sql(self, sql, **filters):
        with self.connection() as cn:
            order_by = ""
            if isinstance(sql, tuple):
                sql, order_by = sql
            where, params = self._where_clause(filters)
            sql += where + order_by
            logger.debug('Executing SQL: %s params: %s',
                         one_line(sql), params)
            res = cn.execute(sql, params).fetchall()
            logger.info('Retrieved: %d records', len(res))
            logger.debug('Result: %s', res)
            return res

    # ---- User helpers ------------------------------------------------

    _USER_COLS_V5 = (
        "username, email, pubkey, "
        "slack_handle, slack_key_fingerprint, slack_verified_at, "
        "name"
    )
    _USER_COLS_V3 = (
        "username, email, pubkey, "
        "slack_handle, slack_key_fingerprint, slack_verified_at"
    )
    _USER_COLS_V2 = "username, email, pubkey"

    @staticmethod
    def _user_from_row(rec):
        """Hydrate a User from a row of any column layout.

           Rows may or may not include the ``slack_*`` columns (v3+)
           and the ``name`` column (v5+), depending on how far the
           vault has been migrated.
        """
        if len(rec) == 3:
            return User(*rec)
        return User(
            rec[0], rec[1], rec[2],
            slack_handle=rec[3],
            slack_key_fingerprint=rec[4],
            slack_verified_at=rec[5],
            name=rec[6] if len(rec) > 6 else None,
        )

    def _has_slack_columns(self, cn) -> bool:
        """Cached check for the presence of migration v3 columns.

           Used so the storage layer stays backward-compatible on
           vaults that have not yet run ``seeqret upgrade`` --
           otherwise every CLI command would crash on an unavoidable
           ``validate_current_user()`` call before the operator ever
           gets a chance to upgrade.
        """
        if getattr(self, '_slack_cols_present', None) is None:
            row = cn.execute(
                "select count(*) from pragma_table_info('users')"
                " where name='slack_handle'"
            ).fetchone()
            self._slack_cols_present = bool(row and row[0])
        return self._slack_cols_present

    def _has_name_column(self, cn) -> bool:
        """Cached check for the presence of the migration v5 column.
        """
        if getattr(self, '_name_col_present', None) is None:
            row = cn.execute(
                "select count(*) from pragma_table_info('users')"
                " where name='name'"
            ).fetchone()
            self._name_col_present = bool(row and row[0])
        return self._name_col_present

    def _user_cols(self, cn) -> str:
        """Return the SELECT column list appropriate for the schema.
        """
        if self._has_name_column(cn):
            return self._USER_COLS_V5
        return self._USER_COLS_V3 if self._has_slack_columns(cn) \
            else self._USER_COLS_V2

    def add_user(self, user: User):
        with self.connection() as cn:
            c = cn.cursor()
            if self._has_name_column(cn):
                c.execute('''
                    insert into users (username, email, pubkey, name)
                    values (?, ?, ?, ?);
                ''', (
                    user.username,
                    user.email,
                    user.pubkey,
                    getattr(user, 'name', None),
                ))
            else:
                c.execute('''
                    insert into users (username, email, pubkey)
                    values (?, ?, ?);
                ''', (
                    user.username,
                    user.email,
                    user.pubkey
                ))
            cn.commit()

        return self.fetch_users(username=user.username)

    def remove_user(self, username: str):
        """Delete the user with the given username from the vault.

           Returns the number of rows deleted (0 if no such user).
        """
        with self.connection() as cn:
            cur = cn.execute(
                "delete from users where username = ?",
                (username,),
            )
            cn.commit()
            return cur.rowcount

    def fetch_user(self, username: str):
        """Fetch a single user by username.

           Returns a ``User`` instance or ``None`` if no user with
           that username exists.
        """
        logger.debug('fetch_user: %s', username)
        with self.connection(mode='ro') as cn:
            cols = self._user_cols(cn)
            rec = cn.execute(f"""
                select {cols}
                from users
                where username = ?
            """, (username,)).fetchone()
        if rec is None:
            return None
        return self._user_from_row(rec)

    def fetch_users(self, **filters):
        logger.debug('fetch_users: %s', filters)
        with self.connection() as cn:
            cols = self._user_cols(cn)
        sql = (f"""
            select {cols}
            from users
        """, " order by username ")
        return [self._user_from_row(rec)
                for rec in self.execute_sql(sql, **filters)]

    def update_user_slack(self, username: str,
                          slack_handle=None,
                          slack_key_fingerprint=None,
                          slack_verified_at=None):
        """Persist the Slack identity binding on a user row.

           All three ``slack_*`` fields are written together so the
           binding stays internally consistent: a stored handle
           always matches its verified fingerprint and timestamp.
        """
        with self.connection() as cn:
            cn.execute("""
                update users
                set slack_handle = ?,
                    slack_key_fingerprint = ?,
                    slack_verified_at = ?
                where username = ?
            """, (
                slack_handle,
                slack_key_fingerprint,
                slack_verified_at,
                username,
            ))
            cn.commit()

    # ---- Encrypted key-value store ----------------------------------

    def kv_get(self, key: str) -> bytes | None:
        """Fetch a raw encrypted blob from the kv table.

           Callers are responsible for Fernet-unwrapping the
           returned value. Returns ``None`` when no row exists.
        """
        with self.connection(mode='ro') as cn:
            rec = cn.execute(
                "select encrypted_value from kv where key = ?",
                (key,),
            ).fetchone()
        if rec is None:
            return None
        return bytes(rec[0]) if rec[0] is not None else None

    def kv_set(self, key: str, encrypted_value: bytes) -> None:
        """Upsert a kv row.

           The value must already be Fernet-encrypted; this method
           does not touch the vault's symmetric key.
        """
        import time
        now = int(time.time())
        with self.connection() as cn:
            cn.execute("""
                insert into kv (key, encrypted_value, updated_at)
                values (?, ?, ?)
                on conflict(key) do update set
                    encrypted_value = excluded.encrypted_value,
                    updated_at = excluded.updated_at
            """, (key, encrypted_value, now))
            cn.commit()

    def kv_delete(self, key: str) -> None:
        """Delete a single kv row by key.
        """
        with self.connection() as cn:
            cn.execute("delete from kv where key = ?", (key,))
            cn.commit()

    def kv_delete_prefix(self, prefix: str) -> None:
        """Delete every kv row whose key starts with *prefix*.

           Used by ``seeqret slack logout`` to wipe all ``slack.*``
           entries in a single call.
        """
        with self.connection() as cn:
            cn.execute("delete from kv where key like ?", (prefix + '%',))
            cn.commit()

    def kv_list_prefix(self, prefix: str):
        """List ``(key, updated_at)`` pairs with a given prefix.
        """
        with self.connection() as cn:
            return cn.execute(
                "select key, updated_at from kv"
                " where key like ? order by key",
                (prefix + '%',),
            ).fetchall()

    # ---- SSH remote targets ------------------------------------------

    def _has_remotes_table(self, cn) -> bool:
        """Cached check for the presence of the migration v7 table,
           so the tool keeps working against a vault that has not run
           ``seeqret upgrade`` yet (mirrors ``_has_name_column``).
        """
        if getattr(self, '_remotes_present', None) is None:
            row = cn.execute(
                "select count(*) from sqlite_master"
                " where type='table' and name='remotes'"
            ).fetchone()
            self._remotes_present = bool(row and row[0])
        return self._remotes_present

    def upsert_remote(self, remote: Remote):
        """Insert an ssh remote, or overwrite an existing alias.
        """
        now = int(time.time())
        with self.connection() as cn:
            if not self._has_remotes_table(cn):
                raise RuntimeError(
                    "The remotes table is missing -- "
                    "run `seeqret upgrade` first."
                )
            cn.execute("""
                insert into remotes (alias, username, hostname,
                                     set_cmd, get_cmd,
                                     created_at, updated_at)
                values (?, ?, ?, ?, ?, ?, ?)
                on conflict(alias) do update set
                    username = excluded.username,
                    hostname = excluded.hostname,
                    set_cmd = excluded.set_cmd,
                    get_cmd = excluded.get_cmd,
                    updated_at = excluded.updated_at
            """, (
                remote.alias,
                remote.username,
                remote.hostname,
                remote.set_cmd,
                remote.get_cmd,
                now,
                now,
            ))
            cn.commit()

    def fetch_remote(self, alias: str) -> Remote | None:
        """Fetch a single ssh remote by alias (None if not found).
        """
        with self.connection() as cn:
            if not self._has_remotes_table(cn):
                return None
            rec = cn.execute("""
                select alias, username, hostname, set_cmd, get_cmd
                from remotes
                where alias = ?
            """, (alias,)).fetchone()
        if rec is None:
            return None
        return Remote(*rec)

    def fetch_remotes(self) -> list[Remote]:
        """Fetch all ssh remotes, ordered by alias.
        """
        with self.connection() as cn:
            if not self._has_remotes_table(cn):
                return []
            recs = cn.execute("""
                select alias, username, hostname, set_cmd, get_cmd
                from remotes
                order by alias
            """).fetchall()
        return [Remote(*rec) for rec in recs]

    def remove_remote(self, alias: str) -> int:
        """Delete an ssh remote by alias; returns rows deleted.
        """
        with self.connection() as cn:
            if not self._has_remotes_table(cn):
                return 0
            cur = cn.execute(
                "delete from remotes where alias = ?", (alias,),
            )
            cn.commit()
            return cur.rowcount

    # ---- Local lifecycle metadata -----------------------------------

    _SECRET_DATES = ('expires_at', 'rotated_at')
    _LIFECYCLE_FIELDS = (
        'owner', 'provider', 'rotate_before_days', 'rotate_every_days',
        'issued_at', 'expiry_kind', 'expiry_source',
    )
    _ENCRYPTED_FIELDS = ('resource', 'token_id')
    _LIFECYCLE_QUERY = """
        select s.app, s.env, s.key, s.expires_at, s.rotated_at,
               l.owner, l.provider, l.rotate_before_days, l.rotate_every_days,
               l.issued_at, coalesce(l.expiry_kind, 'unknown') as expiry_kind,
               l.expiry_source, l.revision
        from secrets s left join secret_lifecycle l on l.secret_id = s.id
    """

    @staticmethod
    def _has_lifecycle(cn: sqlite3.Connection) -> bool:
        if table_exists(cn, 'secret_lifecycle'):
            return True
        if current_version(cn) >= 8:
            raise sqlite3.DatabaseError('Missing lifecycle metadata table.')
        return False

    def fetch_lifecycle(self) -> list[dict]:
        """Read only the public metadata needed for an offline report.

           A vault predating migration 008 has no tracked secrets.
        """
        with self.connection(mode='ro') as cn:
            cn.row_factory = sqlite3.Row
            if not self._has_lifecycle(cn):
                empty = dict.fromkeys(self._SECRET_DATES + self._LIFECYCLE_FIELDS)
                empty.update(tracked=False, expiry_kind='unknown', revision=None)
                rows = cn.execute('select app, env, key from secrets')
                return [dict(row, **empty) for row in rows]

            rows = cn.execute(self._LIFECYCLE_QUERY)
            return [dict(row, tracked=row['revision'] is not None) for row in rows]

    def track_secret(self, app: str, env: str, key: str, **changes: str | int | None) -> None:
        """Patch metadata for exactly one secret without reading its value.

           Omitted fields are unchanged. Pass None to clear a nullable field.
           Provider identifiers are encrypted independently so correcting one
           requires no decryption of the other.
        """
        if any(not part.strip() or re.search(r'[:*?,\[\]]', part)
               for part in (app, env, key)):
            raise ValueError('Expected an exact app:env:key without wildcards or lists.')
        fields = self._LIFECYCLE_FIELDS + self._ENCRYPTED_FIELDS
        if changes.keys() - set(self._SECRET_DATES + fields):
            raise ValueError('Unknown lifecycle field.')

        for field in (*self._SECRET_DATES, 'issued_at'):
            if changes.get(field) is not None:
                try:
                    changes[field] = as_utc(parse_instant(str(changes[field])))
                except (ValueError, OverflowError) as exc:
                    raise ValueError(f'Invalid {field}. Use a date or zoned timestamp.') from exc

        with self.connection(mode='rw') as cn:
            # Serialize the lookup and both writes with other vault writers.
            cn.execute('begin immediate')
            if not self._has_lifecycle(cn):
                raise UpgradeRequired('Run `seeqret upgrade` before tracking secrets.')
            ids = cn.execute("""
                select id from secrets where app = ? and env = ? and key = ?
            """, (app, env, key)).fetchall()
            if len(ids) != 1:
                raise ValueError(f'Expected one secret for {app}:{env}:{key}, found {len(ids)}.')
            secret_id = ids[0][0]
            cn.execute("""
                insert into secret_lifecycle (secret_id) values (?)
                on conflict(secret_id) do nothing
            """, (secret_id,))
            patch: dict[str, str | int | bytes | None] = {**changes}
            private = [k for k in self._ENCRYPTED_FIELDS if patch.get(k) is not None]
            if private:
                keyfile = Path(self.storage_location()).with_name('seeqret.key')
                try:
                    cipher = load_symetric_key(keyfile)
                except ValueError as exc:
                    raise OSError('Invalid vault key.') from exc
                for name in private:
                    patch[name] = encrypt_string(cipher, str(patch[name]).encode())

            # Only names from the fixed field lists enter SQL.
            for table, pk, columns in (
                ('secrets', 'id', self._SECRET_DATES),
                ('secret_lifecycle', 'secret_id', fields),
            ):
                names = [name for name in columns if name in patch]
                if names:
                    assignments = ', '.join(f'{name} = ?' for name in names)
                    cn.execute(
                        f'update {table} set {assignments} where {pk} = ?',
                        [patch[name] for name in names] + [secret_id],
                    )

            # Verify the combined policy before committing either table.
            cn.row_factory = sqlite3.Row
            row = cn.execute(self._LIFECYCLE_QUERY + ' where s.id = ?', (secret_id,)).fetchone()
            validate_policy(dict(row))

    def _has_secret_updated_at(self, cn) -> bool:
        """Cached check for the presence of the migration v6 column,
           so the tool keeps working against a vault that has not run
           ``seeqret upgrade`` yet (mirrors ``_has_name_column``).
        """
        if getattr(self, '_secret_ts_present', None) is None:
            row = cn.execute(
                "select count(*) from pragma_table_info('secrets')"
                " where name='updated_at'"
            ).fetchone()
            self._secret_ts_present = bool(row and row[0])
        return self._secret_ts_present

    @staticmethod
    def _secret_stamp(secret: Secret) -> int:
        """Timestamp to store for a secret write: the secret's own
           value (imports preserve the sender's modification time) or
           now.
        """
        if secret.updated_at is not None:
            return secret.updated_at
        return int(time.time())

    def update_secret(self, secret: Secret):
        # The LOCAL-modification path (edit commands), so updated_at
        # always stamps now -- unlike add/upsert, which honor the
        # timestamp carried by imports.
        with self.connection() as cn:
            if self._has_secret_updated_at(cn):
                cn.execute('''
                    UPDATE secrets SET value = ?, updated_at = ?
                    WHERE app = ? AND env = ? AND key = ?;
                ''', (
                    secret._value, int(time.time()),
                    secret.app, secret.env, secret.key
                ))
            else:
                cn.execute('''
                    UPDATE secrets SET value = ?
                    WHERE app = ? AND env = ? AND key = ?;
                ''', (
                    secret._value,
                    secret.app, secret.env, secret.key
                ))
            cn.commit()

    def add_secret(self, secret: Secret):
        with self.connection() as cn:
            if self._has_secret_updated_at(cn):
                sql = """
                    insert into secrets (app, env, key, value, type,
                                         updated_at)
                    values (?, ?, ?, ?, ?, ?);
                """
                cn.execute(sql, (
                    secret.app,
                    secret.env,
                    secret.key,
                    secret._value,
                    secret.type,
                    self._secret_stamp(secret),
                ))
            else:
                sql = """
                    insert into secrets (app, env, key, value, type)
                    values (?, ?, ?, ?, ?);
                """
                cn.execute(sql, (
                    secret.app,
                    secret.env,
                    secret.key,
                    secret._value,
                    secret.type
                ))
            cn.commit()

    def upsert_secret(self, secret: Secret):
        """Insert a secret, or overwrite the value/type if one already
           exists for the same ``(app, env, key)``.
        """
        with self.connection() as cn:
            if self._has_secret_updated_at(cn):
                cn.execute("""
                    insert into secrets (app, env, key, value, type,
                                         updated_at)
                    values (?, ?, ?, ?, ?, ?)
                    on conflict(app, env, key) do update set
                        value = excluded.value,
                        type = excluded.type,
                        updated_at = excluded.updated_at
                """, (
                    secret.app,
                    secret.env,
                    secret.key,
                    secret._value,
                    secret.type,
                    self._secret_stamp(secret),
                ))
            else:
                cn.execute("""
                    insert into secrets (app, env, key, value, type)
                    values (?, ?, ?, ?, ?)
                    on conflict(app, env, key) do update set
                        value = excluded.value,
                        type = excluded.type
                """, (
                    secret.app,
                    secret.env,
                    secret.key,
                    secret._value,
                    secret.type,
                ))
            cn.commit()

    def fetch_secrets(self, **filters):
        logger.debug('fetch_secrets: %s', filters)
        with self.connection() as cn:
            has_ts = self._has_secret_updated_at(cn)
        if has_ts:
            sql = """
                select app, env, key, value, type, updated_at
                from secrets
            """
            return [Secret(app=rec[0], env=rec[1], key=rec[2],
                           value=rec[3], type=rec[4], updated_at=rec[5])
                    for rec in self.execute_sql(sql, **filters)]
        sql = """
            select app, env, key, value, type
            from secrets
        """
        return [Secret(*rec)
                for rec in self.execute_sql(sql, **filters)]

    def remove_secrets(self, **filters):
        sql = """
            delete from secrets
        """
        self.execute_sql(sql, **filters)

    def fetch_admin(self):
        logger.debug('fetch_admin: %s', self)
        with self.connection() as cn:
            cols = self._user_cols(cn)
            admin_rec = cn.execute(f"""
                select {cols}
                from users
                where id = 1
            """).fetchone()
        if admin_rec is None:
            return None
        return self._user_from_row(admin_rec)
