"""Morning digest: one note listing what was finished since yesterday. No AI call."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Settings
from .generated import write_generated
from .library import Catalog
from .search import split_front


def _tldr(body: str) -> str:
    m = re.search(r"\*\*TL;DR:\*\*\s*(.+)", body)
    return m.group(1).strip() if m else ""


def _label(cat: Catalog, origin: str) -> str:
    if origin and origin.startswith("watch:"):
        row = cat.db.execute("select name from watch_sources where id=?", (origin.split(":", 1)[1],)).fetchone()
        return f"Channel: {row[0]}" if row else "Watched channels"
    return "Other (links, inbox, imports)"


def build(s: Settings, cat: Catalog, *, hours: float = 24, now: datetime | None = None) -> tuple[str, str]:
    """(date, markdown) for everything finished in the last `hours`."""
    date, text, _ = build_counted(s, cat, hours=hours, now=now)
    return date, text


def build_counted(s: Settings, cat: Catalog, *, hours: float = 24,
                  now: datetime | None = None) -> tuple[str, str, int]:
    """(date, markdown, number of items worth reporting: new notes, lesson notes and failures)."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    rows = cat.db.execute("select * from items where status='done' and finished>=? order by finished", (cutoff,)).fetchall()
    groups: dict[str, list[str]] = {}
    chapters: dict[str, int] = {}
    for r in rows:
        if r["course"]:
            chapters[r["course"]] = chapters.get(r["course"], 0) + 1
            continue
        p = Path(r["note_path"] or "")
        if not p.is_file():
            continue
        front, body = split_front(p.read_text(encoding="utf-8", errors="replace"))
        title = str(front.get("title") or p.stem).replace("|", "-").replace("]", ")").replace("[", "(")
        line = f"- [[{p.stem}|{title}]] ({front.get('platform', '')}"
        line += f", {front['creator']}" if front.get("creator") else ""
        line += ")"
        if front.get("note_type"):
            line += f" [{front['note_type']}]"
        if tl := _tldr(body):
            line += f"\n  {tl}"
        if str(front.get("source", "")).startswith("http"):
            line += f"\n  {front['source']}"
        groups.setdefault(_label(cat, r["origin"]), []).append(line)
    failed = cat.db.execute("select * from items where status='failed' and finished>=? order by finished", (cutoff,)).fetchall()
    due, later = cat.pending_count()
    date = now.astimezone().strftime("%Y-%m-%d")
    count = sum(len(v) for v in groups.values())
    out = ["---", f"title: Morning digest {date}", "type: digest", f"date: {date}", "generated_by: summary-hub", "---",
           f"# Morning digest {date}", "",
           f"{count} new note(s) in the last {hours:g} hours"
           + (f", {sum(chapters.values())} lesson or chapter note(s)" if chapters else "")
           + (f", {len(failed)} failed" if failed else "") + ".", ""]
    for label in sorted(groups, key=lambda k: (k.startswith("Other"), k)):
        out += [f"## {label}", *groups[label], ""]
    if chapters:
        out += ["## Courses and books", *[f"- {n}: {c} note(s)" for n, c in sorted(chapters.items())], ""]
    if failed:
        out += ["## Needs a look", *[f"- {(r['title_hint'] or r['source'])[:90]}: {(r['error'] or '')[:120]}" for r in failed], ""]
    out += ["## Queue", f"- waiting: {due} now, {later} later; spent today ${cat.spent_today():.4f} of ${s.daily_usd_max:.2f}", ""]
    return date, "\n".join(out).rstrip() + "\n", count + sum(chapters.values()) + len(failed)


def write(s: Settings, cat: Catalog, *, hours: float = 24, now: datetime | None = None,
          skip_empty: bool = False) -> Path | None:
    """Write the digest note. With skip_empty, a day with nothing to report writes nothing (returns None)."""
    date, text, n = build_counted(s, cat, hours=hours, now=now)
    if skip_empty and n == 0:
        return None
    return write_generated(cat, s.library_dir / "digests" / f"{date} Morning digest.md", text)
