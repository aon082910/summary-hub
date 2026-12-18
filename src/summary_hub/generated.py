"""Files Summary-Hub writes for you (reports, digests): never overwrite one you changed."""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import library
from .library import Catalog


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:20]


def _untouched_note(path: Path, text: str) -> bool:
    """A file from before Summary-Hub recorded its writes: ours and unedited when its `processed` time is
    newer than the file's last change (same rule as `upgrade`)."""
    from . import upgrade
    from .search import split_front
    front, _ = split_front(text)
    return not upgrade.edited_by_hand(front, path)


def write_generated(cat: Catalog, path: Path, text: str, *, untouched_ok: bool = False) -> Path:
    """Write `text` to `path`. If the file exists and is no longer what Summary-Hub wrote
    (edited in Obsidian, or not ours), keep it and write `<name> (new).<ext>` beside it instead."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        row = cat.db.execute("select hash from generated_files where path=?", (str(path),)).fetchone()
        current = path.read_text(encoding="utf-8", errors="replace")
        ours = (row[0] == _hash(current)) if row else (untouched_ok and _untouched_note(path, current))
        if not ours:
            path = library.write_unique(path.with_name(f"{path.stem} (new){path.suffix}"), text)
            cat.db.execute("insert or replace into generated_files(path,hash,written) values(?,?,?)",
                           (str(path), _hash(text), Catalog._now()))
            return path
    path.write_text(text, encoding="utf-8", newline="\n")
    cat.db.execute("insert or replace into generated_files(path,hash,written) values(?,?,?)",
                   (str(path), _hash(text), Catalog._now()))
    return path
