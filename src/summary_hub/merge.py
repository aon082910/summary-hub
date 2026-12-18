"""Merge near-duplicate video notes into one "best version" note.

`scan` finds groups of notes whose meaning vectors are close and stores them as proposals.
Nothing is written until someone confirms a proposal (`apply`). The originals are never
changed or deleted; the merged note lists them as sources.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from . import library, prompts
from .ai import nonce
from .config import Settings, cost_usd
from .library import Catalog
from .search import Index, safe_rel, split_front

DEFAULT_THRESHOLD = 0.86
MAX_GROUP = 8
NOTE_CHARS = 6000


class MergeError(RuntimeError):
    pass


def find_groups(vectors: dict, threshold: float) -> list[tuple[list[str], float]]:
    """Groups of paths whose vectors are all close to the group's seed; (paths, mean pairwise similarity)."""
    import numpy as np
    paths = sorted(vectors)
    if len(paths) < 2:
        return []
    mat = np.vstack([vectors[p] for p in paths])
    sim = mat @ mat.T
    left = set(range(len(paths)))
    out = []
    while len(left) > 1:
        seed = max(left, key=lambda i: sum(1 for j in left if j != i and sim[i, j] >= threshold))
        members = [seed] + sorted((j for j in left if j != seed and sim[seed, j] >= threshold),
                                  key=lambda j: -sim[seed, j])[:MAX_GROUP - 1]
        left.discard(seed)
        if len(members) < 2:
            continue
        left -= set(members)
        pair = [sim[a, b] for n, a in enumerate(members) for b in members[n + 1:]]
        out.append(([paths[i] for i in sorted(members)], float(sum(pair) / len(pair))))
    return out


def _key(paths: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(paths)).encode()).hexdigest()[:16]


def scan(index: Index, cat: Catalog, *, threshold: float = DEFAULT_THRESHOLD) -> dict:
    """Store new proposals. Groups already proposed, merged or dismissed are not added again."""
    vectors, _ = index.note_vectors(kind="video")
    if not vectors:
        raise MergeError("no note vectors yet: run 'summary-hub index' first (it needs an API key for meaning search)")
    now = Catalog._now()
    added = 0
    for paths, sim in find_groups(vectors, threshold):
        cur = cat.db.execute("insert or ignore into merge_proposals(key,paths,sim,status,created,updated) "
                             "values(?,?,?,'pending',?,?)", (_key(paths), json.dumps(paths), round(sim, 4), now, now))
        added += cur.rowcount
    return {"notes": len(vectors), "added": added, "pending": len(proposals(cat, "pending"))}


def proposals(cat: Catalog, status: str | None = None) -> list[dict]:
    rows = cat.db.execute("select * from merge_proposals" + (" where status=?" if status else "") + " order by id",
                          (status,) if status else ()).fetchall()
    return [{**dict(r), "paths": json.loads(r["paths"])} for r in rows]


def get(cat: Catalog, pid: int) -> dict | None:
    r = cat.db.execute("select * from merge_proposals where id=?", (pid,)).fetchone()
    return {**dict(r), "paths": json.loads(r["paths"])} if r else None


def titles(s: Settings, prop: dict) -> list[tuple[str, str]]:
    """[(path, title)] of a proposal's notes (a note that was removed shows its file name)."""
    out = []
    for rel in prop["paths"]:
        p = safe_rel(s.library_dir, rel)
        title = Path(rel).stem
        if p is not None and p.is_file():
            title = str(split_front(p.read_text(encoding="utf-8", errors="replace"))[0].get("title") or title)
        out.append((rel, title))
    return out


def dismiss(cat: Catalog, pid: int) -> bool:
    cur = cat.db.execute("update merge_proposals set status='dismissed', updated=? where id=? and status='pending'",
                         (Catalog._now(), pid))
    return cur.rowcount > 0


def _note_for_prompt(p: Path) -> tuple[str, str, str]:
    front, body = split_front(p.read_text(encoding="utf-8", errors="replace"))
    body = re.sub(r"\n## Transcript\b.*", "", body, flags=re.S).strip()
    return str(front.get("title") or p.stem), str(front.get("source") or ""), body[:NOTE_CHARS]


def apply(s: Settings, ai, cat: Catalog, pid: int) -> Path:
    """Write the merged note for a pending proposal (the caller has the user's confirmation)."""
    prop = get(cat, pid)
    if not prop:
        raise MergeError(f"no merge proposal {pid}")
    if prop["status"] != "pending":
        raise MergeError(f"proposal {pid} is already {prop['status']}")
    if cat.spent_today() >= s.daily_usd_max:
        raise MergeError(f"the daily budget of ${s.daily_usd_max:.2f} is used up")
    notes = []
    for rel in prop["paths"]:
        p = safe_rel(s.library_dir, rel)
        if p is not None and p.is_file():
            notes.append((rel, *_note_for_prompt(p)))
    if len(notes) < 2:
        raise MergeError("fewer than two of the notes still exist")
    block = "\n\n".join(f"=== Note {n}: {title} ===\n{body}" for n, (_, title, _, body) in enumerate(notes, 1))
    data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.MERGE.format(
        n=len(notes), notes=block, topics=", ".join(s.topics), nonce=nonce())}])
    cat.add_spend(cost_usd(s, res.model, res.usage), "merge")
    data["topic"] = library.pick_topic(data.get("topic", ""), s.topics)
    title = str(data.get("title") or notes[0][1]).strip()
    data["title"] = title
    meta = {"platform": "merged", "title": title, "published": date.today().isoformat(),
            "summary_model": res.model, "watched_with": "merged notes",
            "extra_front": {"merged_from": [r for r, *_ in notes]}}
    text = library.render_note(meta=meta, note=data, transcript="").rstrip("\n")
    diffs = library._bullets(data.get("differences") or [])
    if diffs:
        text += f"\n\n## How the notes differ\n{diffs}"
    text += "\n\n## Sources\n" + "\n".join(
        f"- [[{Path(rel).stem}]]" + (f" ({src})" if src else "") for rel, _, src, _ in notes) + "\n"
    folder = s.library_dir / "merged" / library.safe_name(data["topic"], 40)
    path = library.write_unique(folder / f"{library.safe_name(title, 80)} (merged).md", text)
    cat.db.execute("update merge_proposals set status='merged', merged_path=?, updated=? where id=?",
                   (path.relative_to(s.library_dir).as_posix(), Catalog._now(), pid))
    return path
