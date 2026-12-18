"""Weekly review: one note on what the week produced and what still waits for you. No AI call."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import costs, ideas
from .config import Settings
from .generated import write_generated
from .library import Catalog
from .search import skill_dirs


def _topic(note_path: str, library: Path) -> str:
    """First folder under videos/ (the note's topic), or the top folder."""
    try:
        parts = Path(note_path).relative_to(library).parts
    except (ValueError, TypeError):
        return "other"
    return parts[1] if len(parts) > 2 and parts[0] == "videos" else (parts[0] if parts else "other")


def build(s: Settings, cat: Catalog, *, now: datetime | None = None, days: int = 7) -> tuple[str, str]:
    """(ISO week label, markdown)."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
    iso = now.astimezone().isocalendar()
    label = f"{iso.year}-W{iso.week:02d}"
    rows = cat.db.execute("select * from items where status='done' and finished>=?", (cutoff,)).fetchall()
    lessons = sum(1 for r in rows if r["course"])
    topics: dict[str, int] = {}
    for r in rows:
        if not r["course"] and r["note_path"]:
            t = _topic(r["note_path"], s.library_dir)
            topics[t] = topics.get(t, 0) + 1
    failed = cat.db.execute("select * from items where status='failed'").fetchall()
    open_courses = cat.db.execute("select name, status from courses where status!='summarized' order by name").fetchall()
    drafts = [d.name for state, d in skill_dirs(s) if state in ("draft", "drafts", "review")]
    unchecked = 0
    p = s.library_dir / ideas.IDEAS_REL
    if p.is_file():
        unchecked = sum(1 for line in p.read_text(encoding="utf-8", errors="replace").splitlines()
                        if line.lstrip().startswith("- [ ]"))
    saved_n = cat.db.execute("select count(*) from saved_links").fetchone()[0]
    rep = costs.report(cat, days=days, today=now)
    watched = cat.db.execute("select count(*) from watch_sources").fetchone()[0]

    out = ["---", f"title: Weekly review {label}", "type: weekly-review", f"week: {label}",
           "generated_by: summary-hub", "---", f"# Weekly review {label}", "",
           f"{len(rows) - lessons} new note(s) and {lessons} course or book note(s) in the last {days} days; "
           f"AI spending ${rep['total']:.2f}.", ""]
    if topics:
        out += ["## By topic", *[f"- {t}: {n}" for t, n in sorted(topics.items(), key=lambda kv: (-kv[1], kv[0]))], ""]
    waiting = []
    if drafts:
        waiting.append(f"{len(drafts)} skill draft(s) not approved yet: " + ", ".join(sorted(drafts)[:8]))
    if unchecked:
        waiting.append(f"{unchecked} business idea(s) not ticked off")
    if open_courses:
        waiting.append(f"{len(open_courses)} course or book not finished: " + ", ".join(r['name'] for r in open_courses[:6]))
    if failed:
        waiting.append(f"{len(failed)} item(s) failed: " + "; ".join(
            (r["title_hint"] or r["source"])[:50] for r in failed[:5]))
    if saved_n:
        waiting.append(f"{saved_n} Facebook Saved link(s) recorded (see the Saved report)")
    out += ["## Waiting for you", *([f"- {w}" for w in waiting] or ["- nothing"]), ""]
    if rep["by_kind"]:
        out += ["## Spending", *[f"- {k}: ${v:.4f}" for k, v in rep["by_kind"]], ""]
    out += ["## Setup", f"- {watched} watched channel(s)", ""]
    return label, "\n".join(out).rstrip() + "\n"


def write(s: Settings, cat: Catalog, *, now: datetime | None = None) -> Path:
    label, text = build(s, cat, now=now)
    return write_generated(cat, s.library_dir / "digests" / f"{label} Weekly review.md", text)
