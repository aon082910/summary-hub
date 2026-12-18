"""Daily copies of the catalog (the one thing that is not plain notes), and restore."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings

PREFIX = "catalog-"


def backup_dir(s: Settings) -> Path:
    return s.data_dir / "backups"


def make(s: Settings, now: datetime | None = None) -> Path:
    """Copy the catalog with SQLite's online backup, so it is safe while workers write.
    Old copies beyond SUMMARY_HUB_BACKUP_KEEP are deleted."""
    now = now or datetime.now(timezone.utc)
    if not s.catalog_path.is_file():
        raise ValueError("there is no catalog yet")
    d = backup_dir(s)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{PREFIX}{now.strftime('%Y%m%d-%H%M%S')}.sqlite"
    src = sqlite3.connect(s.catalog_path, timeout=30)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    if s.backup_keep > 0:
        for old in listing(s)[s.backup_keep:]:
            old.unlink(missing_ok=True)
    return dest


def listing(s: Settings) -> list[Path]:
    """Backups, newest first."""
    d = backup_dir(s)
    return sorted(d.glob(f"{PREFIX}*.sqlite"), reverse=True) if d.is_dir() else []


def restore(s: Settings, name: str) -> Path:
    """Put a backup in place of the catalog; the current catalog is kept as a backup first.
    Stop `serve` before restoring."""
    src = backup_dir(s) / Path(name).name
    if not src.is_file():
        raise ValueError(f"no backup named {name}; see 'summary-hub backup list'")
    try:
        c = sqlite3.connect(src)
        c.execute("select count(*) from items").fetchone()
        c.close()
    except sqlite3.DatabaseError as e:
        raise ValueError(f"{src.name} is not a usable catalog ({e})")
    if s.catalog_path.is_file():
        make(s)                                           # keeps the catalog being replaced
    for ext in ("-wal", "-shm"):
        Path(str(s.catalog_path) + ext).unlink(missing_ok=True)
    shutil.copy2(src, s.catalog_path)
    return src
