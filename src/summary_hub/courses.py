"""Courses: a folder of lessons becomes one note per lesson plus a course summary page."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import library, sources
from .ai import AIClient, nonce
from .config import Settings, cost_usd
from . import prompts

log = logging.getLogger(__name__)

SKIP_DIRS = {"__macosx", ".git", "_work"}
SUMMARY_NAME = "_Course Summary.md"


def natural_key(path: Path) -> list:
    """Sort "2 - intro" before "10 - outro"."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(path))]


def lesson_files(folder: Path) -> list[Path]:
    exts = sources.MEDIA_EXT | sources.TEXT_EXT
    out = []
    for p in folder.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel = p.relative_to(folder)
        if any(part.lower() in SKIP_DIRS or part.startswith((".", "_")) for part in rel.parts):
            continue
        out.append(p)
    # a text file next to a video with the same name is its transcript, not a lesson
    media_stems = {(p.parent, p.stem.lower()) for p in out if p.suffix.lower() in sources.MEDIA_EXT}
    out = [p for p in out if p.suffix.lower() in sources.MEDIA_EXT or (p.parent, p.stem.lower()) not in media_stems]
    return sorted(out, key=lambda p: natural_key(p.relative_to(folder)))


def add_course(cat: library.Catalog, folder: Path, name: str | None = None, *, force: bool = False) -> dict:
    """Queue every lesson of a course folder. Returns counts."""
    folder = folder.resolve()
    name = library.safe_name(name or folder.name, 80)
    files = lesson_files(folder)
    cat.course_upsert(name, str(folder))
    counts = {"course": name, "lessons": len(files), "queued": 0, "done": 0, "open": 0}
    for f in files:
        rel = f.relative_to(folder).as_posix()
        _, state = cat.enqueue(str(f), None, origin="course", title_hint=f.stem, force=force,
                               course=name, lesson_rel=rel)
        counts[state] += 1
    return counts


def _read_note(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    front = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        front = yaml.safe_load(text[3:end]) or {}
        text = text[end + 4:]
    body = text.split("## Transcript")[0].strip()
    return front, body


def lesson_digest(cat: library.Catalog, name: str, limit: int = 60000) -> tuple[str, list[dict]]:
    """Lesson notes joined for the course prompt (without transcripts), plus a lesson index."""
    parts, index = [], []
    for row in cat.course_lessons(name):
        if row["status"] not in ("done", "skipped") or not row["note_path"]:
            index.append({"lesson": row["lesson_rel"], "note": None, "status": row["status"]})
            continue
        p = Path(row["note_path"])
        if not p.exists():
            continue
        front, body = _read_note(p)
        index.append({"lesson": row["lesson_rel"], "note": p, "title": front.get("title", p.stem),
                      "status": "done"})
        parts.append(f"### {Path(row['lesson_rel']).stem}\n{body}")
    text = "\n\n".join(parts)
    if len(text) > limit:  # keep every lesson, trimmed evenly
        per = max(800, limit // max(1, len(parts)))
        text = "\n\n".join(p[:per] for p in parts)
    return text, index


def kind_of(cat: library.Catalog, name: str) -> str:
    row = cat.course_get(name)
    return (row["kind"] if row and row["kind"] else "course")


def folder_for(s: Settings, cat: library.Catalog, name: str) -> Path:
    """Library folder of a course (courses/<Course>) or a book (books/<Author>/<Title>)."""
    row = cat.course_get(name)
    if row and row["kind"] == "book" and row["lib_rel"]:
        return s.library_dir.joinpath(*row["lib_rel"].split("/"))
    return library.course_dir(s.library_dir, name)


def summary_name(kind: str) -> str:
    return BOOK_SUMMARY_NAME if kind == "book" else SUMMARY_NAME


BOOK_SUMMARY_NAME = "_Book Summary.md"


def summarize_course(s: Settings, ai: AIClient, cat: library.Catalog, name: str) -> Path:
    kind = kind_of(cat, name)
    unit = "chapter" if kind == "book" else "lesson"
    digest, index = lesson_digest(cat, name)
    if not digest:
        raise RuntimeError(f"{kind} {name!r} has no finished {unit}s")
    prompt = prompts.COURSE.format(course=name, lessons=digest, topics=", ".join(s.topics), nonce=nonce(),
                                   kind=kind, Kind=kind.capitalize(), unit=unit, Unit=unit.capitalize())
    data, res = ai.chat_json("writer", [{"role": "user", "content": prompt}], max_tokens=6000)
    usd = cost_usd(s, res.model, res.usage)
    folder = folder_for(s, cat, name)
    path = folder / summary_name(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = cat.course_get(name)
    from .generated import write_generated
    path = write_generated(cat, path, render_course(name, data, index, folder, res.model, kind=kind,
                                                    author=(row["author"] or "") if row else ""), untouched_ok=True)
    cat.add_spend(usd, "course summary")                # counts toward the daily budget
    lesson_cost = sum(r["cost_usd"] or 0 for r in cat.course_lessons(name))
    cat.course_update(name, status="summarized", summary_path=str(path), cost_usd=round(lesson_cost + usd, 6),
                      error=None)
    if kind == "book" and row and row["file_hash"]:
        _drop_chapter_files(s, cat, name, row["file_hash"])
    return path


def _drop_chapter_files(s: Settings, cat: library.Catalog, name: str, fhash: str) -> None:
    """The chapter text files are Summary-Hub's own temp files; remove them once every chapter is done."""
    import shutil
    if any(r["status"] != "done" for r in cat.course_lessons(name)):
        return      # keep them so failed chapters can be retried
    work = s.work_dir / f"book-{fhash}"
    if work.parent.resolve() == s.work_dir.resolve():
        shutil.rmtree(work, ignore_errors=True)


def render_course(name: str, data: dict, index: list[dict], folder: Path, model: str, *,
                  kind: str = "course", author: str = "") -> str:
    topic = data.get("topic") or "Other"
    unit = "chapters" if kind == "book" else "lessons"
    front = {"title": data.get("title") or name, "type": kind, kind: name,
             **({"author": author} if author else {}), "topics": [topic],
             "tags": [str(t).lower() for t in (data.get("tags") or [])][:10],
             unit: len(index), "skill_worthy": bool(data.get("skill_worthy")),
             "summary_model": model,
             "processed": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    out = ["---", yaml.safe_dump(front, sort_keys=False, allow_unicode=True).strip(), "---",
           f"# {front['title']}", ""]
    if author:
        out += [f"*by {author}*", ""]
    out += [str(data.get("overview", "")).strip(), ""]
    if data.get("outcomes"):
        out += [f"## What you can do after this {kind}"] + [f"- {o}" for o in data["outcomes"]] + [""]
    mods = [m for m in data.get("module_summaries") or [] if isinstance(m, dict)]
    if mods:
        out += ["## Parts" if kind == "book" else "## Modules"]
        out += [f"- **{m.get('module', '')}**: {m.get('summary', '')}" for m in mods] + [""]
    concepts = [c for c in data.get("key_concepts") or [] if isinstance(c, dict)]
    if concepts:
        out += ["## Key concepts"] + [f"- **{c.get('term', '')}**: {c.get('meaning', '')}" for c in concepts] + [""]
    out += [f"## {unit.capitalize()}"]
    for i in index:
        if i.get("note"):
            rel = Path(i["note"]).relative_to(folder).as_posix()
            out.append(f"- [{i['title']}](<{rel}>)")
        else:
            out.append(f"- {i['lesson']} ({i['status']})")
    return "\n".join(out).rstrip() + "\n"


def summarize_ready(s: Settings, ai: AIClient, cat: library.Catalog, say=print) -> list[Path]:
    """Write the summary page for every course whose lessons are all finished."""
    done = []
    for name in cat.courses_ready():
        try:
            p = summarize_course(s, ai, cat, name)
            say(f"course summary: {p}")
            done.append(p)
        except Exception as e:  # noqa: BLE001
            log.warning("course %s summary failed: %s", name, e)
            cat.course_update(name, status="failed", error=f"{type(e).__name__}: {e}"[:500])
    return done


def status_lines(cat: library.Catalog) -> list[str]:
    lines = []
    for c in cat.courses():
        rows = cat.course_lessons(c["name"])
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        kind = c["kind"] or "course"
        unit = "chapters" if kind == "book" else "lessons"
        lines.append(f"  [{kind}] {c['name']}: {c['status']}, {unit} " + json.dumps(counts) +
                     (f", ${c['cost_usd']:.4f}" if c["cost_usd"] else "") +
                     (f", skill {c['skill_name']}" if c["skill_name"] else ""))
    return lines


def module_of(lesson_rel: str | None) -> str:
    """First folder of a lesson path ("Module 1/Intro.mp4" -> "Module 1"); "" for a flat course."""
    parts = (lesson_rel or "").replace("\\", "/").split("/")
    return parts[0] if len(parts) > 1 else ""


def progress(s: Settings, cat: library.Catalog, name: str) -> dict | None:
    """Everything the progress page shows for one course or book."""
    c = cat.course_get(name)
    if not c:
        return None
    kind = c["kind"] or "course"
    counts: dict[str, int] = {}
    mods: dict[str, list[dict]] = {}
    for r in cat.course_lessons(name):
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        note = Path(r["note_path"]) if r["note_path"] else None
        mods.setdefault(module_of(r["lesson_rel"]) or ("Chapters" if kind == "book" else "Lessons"), []).append({
            "id": r["id"], "lesson": Path(r["lesson_rel"] or "").stem or r["lesson_rel"], "status": r["status"],
            "error": (r["error"] or "")[:300], "cost": r["cost_usd"] or 0, "attempts": r["attempts"] or 0,
            "note": note.relative_to(s.library_dir).as_posix() if note and note.is_relative_to(s.library_dir) else ""})
    total = sum(counts.values())
    summary = c["summary_path"]
    return {"name": name, "kind": kind, "status": c["status"], "counts": counts, "total": total,
            "done": counts.get("done", 0) + counts.get("skipped", 0), "failed": counts.get("failed", 0),
            "open": counts.get("queued", 0) + counts.get("running", 0), "cost": c["cost_usd"] or 0,
            "error": c["error"] or "", "skill": c["skill_name"] or "",
            "summary": (Path(summary).relative_to(s.library_dir).as_posix()
                        if summary and Path(summary).is_relative_to(s.library_dir) else ""),
            "modules": [{"name": m, "lessons": rows, "done": sum(1 for x in rows if x["status"] in ("done", "skipped"))}
                        for m, rows in mods.items()]}


def retry_failed(cat: library.Catalog, name: str) -> int:
    """Queue every failed lesson of a course again. Finished lessons are never touched."""
    n = 0
    for r in cat.course_lessons(name):
        if r["status"] == "failed" and cat.retry_item(r["id"]):
            n += 1
    return n
