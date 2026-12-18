"""Copy chosen notes into an Obsidian vault folder.

You choose notes or folders (`obsidian add`, or the button on a note in the web UI).
`obsidian sync` copies them to <vault folder>/<same path>. It never deletes anything in
the vault, and it never overwrites a note that was changed in the vault after the last copy.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .library import Catalog
from .search import safe_rel


def _hash(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def includes(cat: Catalog) -> list[str]:
    return [r[0] for r in cat.db.execute("select rel from obsidian_include order by rel")]


def include(s: Settings, cat: Catalog, rel: str) -> str:
    p = safe_rel(s.library_dir, rel)
    if p is None or not p.exists():
        raise ValueError(f"not in the library: {rel}")
    rel = p.relative_to(s.library_dir.resolve()).as_posix()
    cat.db.execute("insert or ignore into obsidian_include(rel, added) values(?,?)", (rel, _now()))
    return rel


def exclude(cat: Catalog, rel: str) -> bool:
    rel = rel.replace("\\", "/").strip("/")
    return cat.db.execute("delete from obsidian_include where rel=?", (rel,)).rowcount > 0


def is_included(cat: Catalog, rel: str) -> bool:
    rel = rel.strip("/")
    for inc in includes(cat):
        if rel == inc or rel.startswith(inc + "/"):
            return True
    return False


def _chosen_files(s: Settings, cat: Catalog) -> list[str]:
    lib = s.library_dir.resolve()
    out: set[str] = set()
    for rel in includes(cat):
        p = safe_rel(lib, rel)
        if p is None:
            continue
        if p.is_file() and p.suffix == ".md":
            out.add(rel)
        elif p.is_dir():
            for f in p.rglob("*.md"):
                r = f.relative_to(lib).as_posix()
                if not any(part.startswith((".", "_work")) for part in r.split("/")):
                    out.add(r)
    return sorted(out)


def sync(s: Settings, cat: Catalog, *, dry_run: bool = False) -> dict[str, list[str]]:
    if not s.obsidian_dir:
        raise ValueError("set SUMMARY_HUB_OBSIDIAN_DIR to the vault folder that should receive the notes")
    vault = s.obsidian_dir
    if not dry_run:
        vault.mkdir(parents=True, exist_ok=True)
    report: dict[str, list[str]] = {"copied": [], "updated": [], "unchanged": [],
                                    "edited_in_vault": [], "deleted_in_vault": [], "not_ours": []}
    state = {r["rel"]: r for r in cat.db.execute("select * from obsidian_sync")}
    for rel in _chosen_files(s, cat):
        src = s.library_dir / rel
        dst = vault / rel
        src_hash = _hash(src)
        rec = state.get(rel)
        if rec is None:
            if dst.exists():
                if _hash(dst) == src_hash:
                    if not dry_run:
                        _record(cat, rel, src_hash, src_hash)
                    report["unchanged"].append(rel)
                else:
                    report["not_ours"].append(rel)      # a vault file with this name that we did not write
                continue
            key = "copied"
        else:
            if not dst.exists():
                report["deleted_in_vault"].append(rel)  # respect the deletion
                continue
            if _hash(dst) != rec["dst_hash"]:
                report["edited_in_vault"].append(rel)   # keep the user's edits
                continue
            if src_hash == rec["src_hash"]:
                report["unchanged"].append(rel)
                continue
            key = "updated"
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".summary-hub-tmp")
            tmp.write_bytes(src.read_bytes())
            os.replace(tmp, dst)
            _record(cat, rel, src_hash, _hash(dst))
        report[key].append(rel)
    return report


def _record(cat: Catalog, rel: str, src_hash: str, dst_hash: str) -> None:
    cat.db.execute("insert into obsidian_sync(rel, src_hash, dst_hash, synced) values(?,?,?,?) "
                   "on conflict(rel) do update set src_hash=excluded.src_hash, dst_hash=excluded.dst_hash, "
                   "synced=excluded.synced", (rel, src_hash, dst_hash, _now()))


def forget_deleted(cat: Catalog, rel: str) -> None:
    """Let a note deleted in the vault be copied again on the next sync."""
    cat.db.execute("delete from obsidian_sync where rel=?", (rel,))
