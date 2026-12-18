"""Flashcards from notes (course lessons, book chapters, any library note).

`make` asks the writer model for question/answer cards, one call per note, and keeps them in the
catalog keyed by the note's hash, so a note that did not change is never paid for twice.
Exports go to <library>/flashcards/<name>/: an Anki TSV and CSV, and a Markdown file for Obsidian
(`Q::A` lines, read by the Spaced Repetition plugin).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import Path

from . import courses, library, prompts
from .ai import nonce
from .config import Settings, cost_usd
from .library import Catalog
from .search import safe_rel, split_front

NOTE_CHARS = 12000
MAX_Q, MAX_A = 300, 700


class CardError(RuntimeError):
    pass


def targets(s: Settings, cat: Catalog, target: str) -> tuple[str, list[str]]:
    """(label, note paths relative to the library) for a course or book name, or a library folder or note."""
    root = s.library_dir.resolve()
    row = cat.course_get(target)
    if row:
        base, label = courses.folder_for(s, cat, target), target
    else:
        base = safe_rel(s.library_dir, target)
        if base is None or not base.exists():
            raise CardError(f"no course, book, folder or note called {target!r}")
        label = base.stem if base.is_file() else (base.name or "library")
    files = [base] if base.is_file() else sorted(base.rglob("*.md"), key=lambda p: courses.natural_key(p))
    rels = []
    for p in files:
        rel = p.resolve().relative_to(root).as_posix()
        if any(part.startswith(".") for part in rel.split("/")) or rel.startswith(("flashcards/", "skills/")):
            continue
        rels.append(rel)
    if not rels:
        raise CardError(f"no notes found for {target!r}")
    return label, rels


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:20]


def _clean_cards(raw, limit: int) -> list[dict]:
    out, seen = [], set()
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        q, a = " ".join(str(c.get("q", "")).split()), " ".join(str(c.get("a", "")).split())
        if len(q) < 5 or not a or q.lower() in seen:
            continue
        seen.add(q.lower())
        out.append({"q": q[:MAX_Q], "a": a[:MAX_A]})
    return out[:limit]


def cards_for(cat: Catalog, rel: str) -> list[dict]:
    row = cat.db.execute("select cards from flashcards where note_rel=?", (rel,)).fetchone()
    return json.loads(row[0]) if row else []


def make(s: Settings, ai, cat: Catalog, target: str, *, per_note: int = 6, force: bool = False,
         limit: int | None = None) -> dict:
    """Make (or reuse) cards for every note of the target, then export. Stops at the daily budget."""
    label, rels = targets(s, cat, target)
    rep = {"label": label, "notes": len(rels), "made": 0, "reused": 0, "cards": 0, "failed": [],
           "stopped_by_budget": False, "usd": 0.0, "files": []}
    calls = 0
    for rel in rels:
        text = (s.library_dir / rel).read_text(encoding="utf-8", errors="replace")
        front, body = split_front(text)
        body = re.sub(r"\n## Transcript\b.*", "", body, flags=re.S).strip()
        h = _hash(body)
        row = cat.db.execute("select note_hash from flashcards where note_rel=?", (rel,)).fetchone()
        if row and row[0] == h and not force:
            rep["reused"] += 1
            continue
        if len(body) < 200:                     # too little to ask about
            continue
        if limit is not None and calls >= limit:
            break
        if cat.spent_today() >= s.daily_usd_max:
            rep["stopped_by_budget"] = True
            break
        title = str(front.get("title") or Path(rel).stem)
        calls += 1
        try:
            data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.FLASHCARDS.format(
                title=title, n=per_note, note=body[:NOTE_CHARS], nonce=nonce())}])
        except Exception as e:  # noqa: BLE001 - one bad note must not stop the batch
            rep["failed"].append(f"{rel}: {str(e)[:120]}")
            continue
        usd = cost_usd(s, res.model, res.usage)
        cat.add_spend(usd, "flashcards")
        rep["usd"] += usd
        cards = _clean_cards(data.get("cards"), per_note)
        cat.db.execute("insert or replace into flashcards(note_rel,note_hash,cards,model,created) values(?,?,?,?,?)",
                       (rel, h, json.dumps(cards, ensure_ascii=False), res.model, Catalog._now()))
        rep["made"] += 1
    rep["cards"] = sum(len(cards_for(cat, r)) for r in rels)
    if rep["cards"]:
        rep["files"] = export(s, cat, label, rels)
    return rep


def _tag(text: str) -> str:
    return re.sub(r"[^\w\-]+", "_", text.strip()).strip("_") or "notes"


def tsv_text(rows: list[tuple[str, str, str]]) -> str:
    """Anki import file: front, back, tags, tab separated (Anki reads the # header lines)."""
    one = lambda x: re.sub(r"[\t\r\n]+", " ", x).strip()  # noqa: E731
    lines = ["#separator:tab", "#html:false", "#tags column:3"]
    lines += [f"{one(q)}\t{one(a)}\t{one(t)}" for q, a, t in rows]
    return "\n".join(lines) + "\n"


def csv_text(rows: list[tuple[str, str, str, str]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Front", "Back", "Tags", "Source"])
    w.writerows(rows)
    return buf.getvalue()


def markdown_text(label: str, groups: list[tuple[str, str, list[dict]]]) -> str:
    out = ["---", "tags: [flashcards]", "generated_by: summary-hub", "---", f"# Flashcards: {label}", "",
           f"#flashcards/{_tag(label)}", ""]
    for title, rel, cards in groups:
        out += [f"## {title}", f"Source: [[{Path(rel).stem}]]", ""]
        out += [f"{c['q'].replace('::', ':')}::{c['a'].replace('::', ':')}" for c in cards]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def export(s: Settings, cat: Catalog, label: str, rels: list[str]) -> list[str]:
    """Write the Anki TSV, CSV and Obsidian Markdown. Returns the paths (relative to the library).

    TSV and CSV are plain import files and are rewritten each time. The Markdown file may be edited in
    Obsidian, so it is only rewritten while it is still what Summary-Hub wrote; otherwise a new file is made.
    """
    folder = s.library_dir / "flashcards" / library.safe_name(label, 80)
    folder.mkdir(parents=True, exist_ok=True)
    tag = _tag(label)
    tsv, csv_rows, groups = [], [], []
    for rel in rels:
        cards = cards_for(cat, rel)
        if not cards:
            continue
        front, _ = split_front((s.library_dir / rel).read_text(encoding="utf-8", errors="replace"))
        title = str(front.get("title") or Path(rel).stem)
        for c in cards:
            tsv.append((c["q"], c["a"], f"summary-hub {tag}"))
            csv_rows.append((c["q"], c["a"], f"summary-hub {tag}", title))
        groups.append((title, rel, cards))
    files = []
    for name, text in ((f"{label} (Anki).tsv", tsv_text(tsv)), (f"{label}.csv", csv_text(csv_rows))):
        p = folder / library.safe_name(name, 120).replace(" .", ".")
        p.write_text(text, encoding="utf-8", newline="\n")
        files.append(p)
    md = folder / (library.safe_name(f"{label} flashcards", 100) + ".md")
    text = markdown_text(label, groups)
    key = "export:" + md.relative_to(s.library_dir).as_posix()
    written = False
    if md.exists():
        row = cat.db.execute("select note_hash from flashcards where note_rel=?", (key,)).fetchone()
        if not row or row[0] != _hash(md.read_text(encoding="utf-8", errors="replace")):
            # edited in Obsidian, or not written by Summary-Hub: keep it and write beside it
            md = library.write_unique(md.with_name(md.stem + " (new).md"), text)
            key = "export:" + md.relative_to(s.library_dir).as_posix()
            written = True
    if not written:
        md.write_text(text, encoding="utf-8", newline="\n")
    cat.db.execute("insert or replace into flashcards(note_rel,note_hash,cards,model,created) values(?,?,?,?,?)",
                   (key, _hash(md.read_text(encoding="utf-8")), "[]", "", Catalog._now()))
    files.append(md)
    return [p.relative_to(s.library_dir).as_posix() for p in files]


def summary(s: Settings, cat: Catalog) -> list[dict]:
    """Courses and books with their card counts, for the web page and `flashcards list`."""
    out = []
    for c in cat.courses():
        try:
            label, rels = targets(s, cat, c["name"])
        except CardError:
            continue
        n = sum(len(cards_for(cat, r)) for r in rels)
        out.append({"name": c["name"], "kind": c["kind"] or "course", "notes": len(rels), "cards": n})
    return out
