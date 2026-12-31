import sqlite3
from pathlib import Path

from seeqret.migrations.utils import current_version
from ..run_utils import cd

from . import (
    db_v_001,
    db_v_002,
    db_v_003,
    db_v_004,
    db_v_005,
    db_v_006,
    db_v_007,
    db_v_008,
)


def init_db(vault_dir: str | Path, user: str, email: str) -> None:
    """Apply all pending migrations, resolving relative paths before changing directory.
    """
    vault_dir = Path(vault_dir).resolve()
    with cd(vault_dir):
        cn = sqlite3.connect('seeqrets.db')
        with cn:
            cur = current_version(cn)
            if cur < 1:
                db_v_001.init_db_v_001(vault_dir, user, email)
            if cur < 2:
                db_v_002.init_db_v_002(vault_dir)
            if cur < 3:
                db_v_003.init_db_v_003(vault_dir)
            if cur < 4:
                db_v_004.init_db_v_004(vault_dir)
            if cur < 5:
                db_v_005.init_db_v_005(vault_dir)
            if cur < 6:
                db_v_006.init_db_v_006(vault_dir)
            if cur < 7:
                db_v_007.init_db_v_007(vault_dir)
            if cur < 8:
                db_v_008.init_db_v_008(vault_dir)
        cn.close()
