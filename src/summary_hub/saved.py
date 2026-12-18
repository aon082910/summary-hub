"""Facebook Saved clean-up report: what happened to every link from `import-facebook`.

So the Saved list on Facebook can be emptied by hand: each link is sorted into kept as a note,
already in the library, nothing useful (a guess, with the reason), could not open, or still waiting.
No AI call.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from . import intake, sources
from .config import Settings
from .generated import write_generated
from .library import Catalog
from .search import split_front

CATEGORIES = [("kept", "Kept as a note"), ("duplicate", "Already in the library (duplicate)"),
              ("thin", "Nothing useful (a guess: check before you delete)"),
              ("failed", "Could not open (private, removed or needs a login)"), ("waiting", "Still waiting in the queue")]


def record(cat: Catalog, links: list[tuple[str, str]]) -> int:
    """Remember the links of an import, even those that are already done (they never reach the queue)."""
    n = 0
    for url, title in links:
        url = intake.clean_url(url)
        n += cat.db.execute("insert or ignore into saved_links(url_key,url,title,added) values(?,?,?,?)",
                            (sources.url_key(url), url, title, Catalog._now())).rowcount
    return n


def thin_reason(text: str) -> str:
    """Why a note holds little of use, or "" when it looks worth keeping."""
    front, body = split_front(text)
    body = re.sub(r"\n## Transcript\b.*", "", body, flags=re.S)
    m = re.search(r"\*\*TL;DR:\*\*\s*(.*)", body)
    tldr = m.group(1).strip() if m else ""
    sec = re.search(r"## Key points\n(.*?)(?:\n## |\Z)", body, re.S)
    points = len(re.findall(r"^- ", sec.group(1), re.M)) if sec else 0
    has_method = bool(re.search(r"^## (Steps|Method|Ingredients|Checklist|Tools and materials)\b", body, re.M))
    if len(tldr) < 40:
        return "no real summary"
    if points <= 1 and not has_method:
        return f"{points} key point(s) and no steps"
    return ""


def report(s: Settings, cat: Catalog) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k, _ in CATEGORIES}
    for link in cat.db.execute("select * from saved_links order by added, rowid").fetchall():
        item = cat.db.execute("select * from items where url_key=? order by id desc limit 1", (link["url_key"],)).fetchone()
        row = {"url": link["url"], "title": link["title"] or "", "note": "", "why": ""}
        if item is None:
            out["waiting"].append({**row, "why": "not queued yet"})
            continue
        row["title"] = row["title"] or item["title_hint"] or ""
        note = Path(item["note_path"]) if item["note_path"] else None
        if note and note.is_file():
            try:
                row["note"] = note.resolve().relative_to(s.library_dir.resolve()).as_posix()
            except ValueError:
                row["note"] = note.name
        if item["status"] == "done":
            why = thin_reason(note.read_text(encoding="utf-8", errors="replace")) if row["note"] else ""
            if row["note"]:
                row["title"] = str(split_front(note.read_text(encoding="utf-8", errors="replace"))[0].get("title") or row["title"])
            row["why"] = why
            out["thin" if why else "kept"].append(row)
        elif item["status"] == "skipped":
            row["why"] = item["error"] or "same video already done"
            out["duplicate"].append(row)
        elif item["status"] == "failed":
            row["why"] = (item["error"] or "failed")[:160]
            out["failed"].append(row)
        else:
            row["why"] = item["status"]
            out["waiting"].append(row)
    return out


def markdown(rep: dict[str, list[dict]]) -> str:
    total = sum(len(v) for v in rep.values())
    lines = ["---", "title: Facebook Saved clean-up", "type: report", "generated_by: summary-hub", "---",
             "# Facebook Saved clean-up", "",
             f"{total} saved link(s). Tick a box when you have removed the item from your Saved list on Facebook.", ""]
    lines.append("| " + " | ".join(label.split(" (")[0] for _, label in CATEGORIES) + " |")
    lines.append("|" + "---|" * len(CATEGORIES))
    lines.append("| " + " | ".join(str(len(rep[k])) for k, _ in CATEGORIES) + " |")
    lines.append("")
    for key, label in CATEGORIES:
        if not rep[key]:
            continue
        lines += [f"## {label} ({len(rep[key])})", ""]
        for r in rep[key]:
            note = f" -> [[{Path(r['note']).stem}]]" if r["note"] else ""
            why = f" ({r['why']})" if r["why"] else ""
            lines.append(f"- [ ] {r['title'] or r['url']}{note}{why}\n  {r['url']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def csv_text(rep: dict[str, list[dict]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["category", "url", "title", "note", "why"])
    for key, _ in CATEGORIES:
        for r in rep[key]:
            w.writerow([key, r["url"], r["title"], r["note"], r["why"]])
    return buf.getvalue()


def write(s: Settings, cat: Catalog, *, with_csv: bool = True) -> list[Path]:
    rep = report(s, cat)
    folder = s.library_dir / "reports"
    files = [write_generated(cat, folder / "Facebook Saved clean-up.md", markdown(rep))]
    if with_csv:
        (folder / "Facebook Saved clean-up.csv").write_text(csv_text(rep), encoding="utf-8", newline="\n")
        files.append(folder / "Facebook Saved clean-up.csv")
    return files
