"""Daily on-box SQLite backups with simple retention.

One backup per IST calendar day at ``<data_dir>/backups/aggregator-YYYY-MM-DD.db``
(override dir with ``DB_BACKUP_DIR``). Uses SQLite's online backup API, so it
is safe while the worker holds connections open (WAL included). Keeps the
newest ``settings.db_backup_keep`` daily files.
"""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import settings
from app.database import DB_PATH

logger = logging.getLogger(__name__)

_IST = timezone(timedelta(hours=5, minutes=30))


def backup_dir_path() -> Path:
    if settings.db_backup_dir:
        return Path(settings.db_backup_dir)
    return Path(settings.data_dir) / "backups"


def create_daily_backup(
    *,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    keep: int | None = None,
    now: datetime | None = None,
) -> Path | None:
    """Create/overwrite today's DB backup and prune old daily files.

    Returns the backup path, or None when the source DB does not exist.
    """
    db_path = Path(db_path or DB_PATH)
    if not db_path.exists():
        return None

    target_dir = Path(backup_dir or backup_dir_path())
    target_dir.mkdir(parents=True, exist_ok=True)

    current = now or datetime.now(_IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_IST)
    date_str = current.astimezone(_IST).strftime("%Y-%m-%d")
    target = target_dir / f"{db_path.stem}-{date_str}.db"
    tmp_target = target_dir / f".{target.name}.tmp"

    source_conn = sqlite3.connect(str(db_path))
    target_conn = sqlite3.connect(str(tmp_target))
    try:
        source_conn.backup(target_conn)
    except Exception:
        tmp_target.unlink(missing_ok=True)
        raise
    finally:
        target_conn.close()
        source_conn.close()

    tmp_target.replace(target)

    keep = settings.db_backup_keep if keep is None else keep
    if keep and keep > 0:
        backups = sorted(target_dir.glob(f"{db_path.stem}-????-??-??.db"))
        for old in backups[:-keep]:
            try:
                old.unlink()
            except OSError as exc:
                logger.warning("Could not prune old backup %s: %s", old, exc)

    logger.info("Daily database backup written: %s", target)
    return target
