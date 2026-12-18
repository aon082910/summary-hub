"""Business-ideas note: ideas from business, marketing and money notes, appended to one running file.

The file `ideas/AllorNothingHQ Ideas.md` is only ever appended to, so ticked boxes and your own edits stay.
Each note is read once. Cost counts toward the daily budget.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

from . import prompts
from .ai import nonce
from .config import Settings, cost_usd
from .library import Catalog
from .search import split_front

IDEAS_REL = "ideas/AllorNothingHQ Ideas.md"
TOPICS = {"business", "marketing", "money"}
KEYWORDS = ("etsy", "shopify", "gumroad", "ecommerce", "e-commerce", "selling", "sales", "marketing", "business",
            "seo", "pricing", "dropship", "side hustle", "startup", "branding", "passive income", "print on demand",
            "entrepreneur", "customer", "listing", "revenue")
HEADER = """---
title: AllorNothingHQ ideas
type: ideas
---
# AllorNothingHQ ideas

Ideas from your business, marketing and money notes. Summary-Hub only adds new ideas at the end; tick a box
when you try one. Edit freely: this file is never rewritten.
"""
NOTE_CHARS = 9000


def is_business_note(front: dict) -> bool:
    topics = front.get("topics") or []
    topics = topics if isinstance(topics, list) else [topics]
    if any(str(t).strip().lower() in TOPICS for t in topics):
        return True
    tags = front.get("tags") or []
    tags = tags if isinstance(tags, list) else [tags]
    return any(k in str(t).lower() for t in tags for k in KEYWORDS)


def candidates(s: Settings, cat: Catalog, *, force: bool = False) -> list[str]:
    """Business notes not read yet (video notes and course or book summaries), oldest first."""
    seen = {r[0] for r in cat.db.execute("select note_rel from ideas_seen")}
    out = []
    root = s.library_dir
    for sub in ("videos", "courses", "books"):
        base = root / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.md")):
            if sub != "videos" and not p.name.startswith("_") :
                continue                          # courses and books: the summary page only
            rel = p.relative_to(root).as_posix()
            if rel in seen and not force:
                continue
            front, _ = split_front(p.read_text(encoding="utf-8", errors="replace"))
            if is_business_note(front):
                out.append(rel)
    return out


def existing_ideas(path: Path, limit: int = 80) -> list[str]:
    if not path.is_file():
        return []
    lines = [re.sub(r"\s*\(\[\[.*$", "", ln[6:]).split(" \u2014 ")[0].strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
             if re.match(r"- \[[ xX]\] ", ln)]
    return lines[-limit:]


def scan(s: Settings, ai, cat: Catalog, *, limit: int = 10, force: bool = False) -> dict:
    rep = {"candidates": 0, "asked": 0, "ideas": 0, "usd": 0.0, "stopped_by_budget": False, "failed": []}
    todo = candidates(s, cat, force=force)
    rep["candidates"] = len(todo)
    path = s.library_dir / IDEAS_REL
    new_lines: list[str] = []
    known = existing_ideas(path)
    for rel in todo[:limit]:
        if cat.spent_today() >= s.daily_usd_max:
            rep["stopped_by_budget"] = True
            break
        text = (s.library_dir / rel).read_text(encoding="utf-8", errors="replace")
        front, body = split_front(text)
        body = re.sub(r"\n## Transcript\b.*", "", body, flags=re.S).strip()
        title = str(front.get("title") or Path(rel).stem)
        try:
            data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.IDEAS.format(
                existing="\n".join(f"- {k}" for k in known) or "(none yet)", title=title,
                note=body[:NOTE_CHARS], nonce=nonce())}])
        except Exception as e:  # noqa: BLE001
            rep["failed"].append(f"{rel}: {str(e)[:120]}")
            continue
        usd = cost_usd(s, res.model, res.usage)
        cat.add_spend(usd, "ideas")
        rep["usd"] += usd
        rep["asked"] += 1
        for item in (data.get("ideas") if isinstance(data.get("ideas"), list) else [])[:3]:
            if not isinstance(item, dict) or not str(item.get("idea", "")).strip():
                continue
            idea = " ".join(str(item["idea"]).split())
            if idea.lower() in {k.lower() for k in known}:
                continue
            why = " ".join(str(item.get("why", "")).split())
            new_lines.append(f"- [ ] {idea}" + (f" \u2014 {why}" if why else "") + f" ([[{Path(rel).stem}]])")
            known.append(idea)
            rep["ideas"] += 1
        cat.db.execute("insert or replace into ideas_seen(note_rel,hash,added) values(?,?,?)",
                       (rel, hashlib.sha256(body.encode()).hexdigest()[:16], Catalog._now()))
    if new_lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(HEADER, encoding="utf-8", newline="\n")
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## Added {date.today().isoformat()}\n" + "\n".join(new_lines) + "\n")
    return rep
