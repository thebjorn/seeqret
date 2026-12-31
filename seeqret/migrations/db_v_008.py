"""Migration 008 adds local expiry observations and rotation policy.

   Both clients can change a secret without knowing about lifecycle data.
   SQLite invalidates observations in the same transaction as the change.
"""
import sqlite3
from contextlib import closing
from pathlib import Path

import click

from .utils import column_exists


def init_db_v_008(vault_dir: str | Path) -> None:
    """Upgrade a vault without changing existing secrets or their timestamps.
    """
    click.echo(f'Initializing database version 0.0.8 in {vault_dir}')
    with closing(sqlite3.connect(Path(vault_dir) / 'seeqrets.db')) as cn, cn:
        # Start before the DDL so an interrupted upgrade rolls back as a unit.
        cn.execute('begin immediate')
        for name in ('expires_at', 'rotated_at'):
            if not column_exists(cn, 'secrets', name):
                cn.execute(f'alter table secrets add column {name} text')

        cn.execute("""
            create table if not exists secret_lifecycle (
                secret_id integer primary key references secrets(id) on delete cascade,
                owner text,
                provider text not null default 'manual',
                resource blob,
                rotate_before_days integer,
                rotate_every_days integer,
                token_id blob,
                issued_at text,
                expiry_kind text not null default 'unknown',
                expiry_source text,
                revision text not null default (lower(hex(randomblob(16))))
            )
        """)
        cn.execute("""
            create trigger if not exists lifecycle_value_changed
            after update of value on secrets
            when old.value is not new.value
            begin
                update secrets set expires_at = null, rotated_at = null
                where id = new.id and (expires_at is not null or rotated_at is not null);
                update secret_lifecycle
                set token_id = null, issued_at = null, expiry_kind = 'unknown',
                    expiry_source = null, revision = lower(hex(randomblob(16)))
                where secret_id = new.id;
            end
        """)
        # Older writers don't enable SQLite foreign keys. REPLACE can also
        # skip DELETE triggers, leaving an orphan or reusing the old row ID.
        cn.execute("""
            create trigger if not exists lifecycle_deleted
            after delete on secrets
            begin
                delete from secret_lifecycle where secret_id = old.id;
            end
        """)
        cn.execute("""
            create trigger if not exists lifecycle_inserted
            after insert on secrets
            begin
                delete from secret_lifecycle
                where secret_id = new.id
                   or not exists (select 1 from secrets where id = secret_id);
            end
        """)
        cn.execute("""
            insert into migrations (version)
            select 8 where not exists (select 1 from migrations where version = 8)
        """)
