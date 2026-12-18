"""Bring a catalog from another machine (for example Windows) onto this one.

A catalog stores full paths of notes and work files. After a move those paths point at the old
machine, and a fresh catalog would process everything left in the Processing folder again.
This copies the old catalog and rewrites the paths to this machine's library and processing folders.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
import time
from pathlib import Path

from .config import Settings

# (table, column) pairs that hold full paths
PATH_COLUMNS = [("items", "source"), ("items", "note_path"), ("items", "media_path"),
                ("inbox_seen", "path"), ("courses", "source_dir"), ("courses", "summary_path")]
LIB_RE = re.compile(r"^(.*?[\\/]Finished)(?=[\\/]|$)", re.I)
PROC_RE = re.compile(r"^(.*?[\\/]Processing)(?=[\\/]|$)", re.I)


def _norm(p: str) -> str:
    return p.replace("\\", "/").rstrip("/").lower()


def guess_roots(db: sqlite3.Connection) -> tuple[str | None, str | None]:
    """Find the old Finished and Processing folders from the stored paths."""
    lib = proc = None
    for tb, col in PATH_COLUMNS:
        try:
            rows = db.execute(f"select {col} from {tb} where {col} is not null").fetchall()
        except sqlite3.DatabaseError:
            continue
        for (v,) in rows:
            if not isinstance(v, str):
                continue
            if lib is None and (m := LIB_RE.match(v)):
                lib = m.group(1)
            if proc is None and (m := PROC_RE.match(v)):
                proc = m.group(1)
        if lib and proc:
            break
    return lib, proc


def rewrite(value, rules: list[tuple[str, Path]]):
    """Replace an old root by the new folder; None when the value is not under any old root."""
    if not isinstance(value, str):
        return None
    norm = value.replace("\\", "/")
    for old, new in rules:
        o = _norm(old)
        if norm.lower() == o or norm.lower().startswith(o + "/"):
            rest = [x for x in norm[len(o):].split("/") if x]
            return str(Path(new, *rest))
    return None


def run(s: Settings, src: Path, *, library_from: str | None = None, processing_from: str | None = None,
        apply: bool = False, replace: bool = False) -> dict:
    src = Path(src)
    if not src.is_file():
        raise ValueError(f"no such catalog file: {src}")
    work = s.data_dir / f"_import-{int(time.time())}.sqlite"
    s.data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, work)
    db = sqlite3.connect(work)
    try:
        try:
            n_items = db.execute("select count(*) from items").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise ValueError(f"{src} is not a Summary-Hub catalog ({e})")
        glib, gproc = guess_roots(db)
        library_from = library_from or glib
        processing_from = processing_from or gproc
        rules = []
        if library_from:
            rules.append((library_from, Path(s.library_dir)))
        if processing_from:
            rules.append((processing_from, Path(s.processing_dir)))
        changed = left = 0
        examples: list[tuple[str, str]] = []
        for tb, col in PATH_COLUMNS:
            try:
                rows = db.execute(f"select rowid, {col} from {tb} where {col} is not null").fetchall()
            except sqlite3.DatabaseError:
                continue
            for rid, v in rows:
                nv = rewrite(v, rules)
                if nv is None:
                    if isinstance(v, str) and re.match(r"^([A-Za-z]:|\\\\|/)", v):
                        left += 1
                    continue
                changed += 1
                if len(examples) < 3:
                    examples.append((v, nv))
                db.execute(f"update {tb} set {col}=? where rowid=?", (nv, rid))
        db.commit()
        db.execute("pragma wal_checkpoint(truncate)")
        db.close()
        db = None
        target = s.catalog_path
        have = 0
        if target.exists():
            c = sqlite3.connect(target)
            try:
                have = c.execute("select count(*) from items").fetchone()[0]
            except sqlite3.DatabaseError:
                pass
            c.close()
        rep = {"items": n_items, "changed": changed, "left": left, "examples": examples,
               "library_from": library_from, "processing_from": processing_from,
               "target": str(target), "existing_items": have, "applied": False, "backup": None}
        if not apply:
            return rep
        if have and not replace:
            raise ValueError(f"{target} already has {have} item(s); add --replace to swap it "
                             "(the old file is kept as a backup)")
        if target.exists():
            bak = target.with_name(f"{target.name}.before-import-{int(time.time())}")
            shutil.copy2(target, bak)
            rep["backup"] = str(bak)
        for ext in ("-wal", "-shm"):
            Path(str(target) + ext).unlink(missing_ok=True)
        shutil.copy2(work, target)
        # the search index is rebuilt from the library on the next start
        for name in ("search.db", "search.db-wal", "search.db-shm"):
            (s.data_dir / name).unlink(missing_ok=True)
        rep["applied"] = True
        return rep
    finally:
        if db is not None:
            db.close()
        work.unlink(missing_ok=True)
