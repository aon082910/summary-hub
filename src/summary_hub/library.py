"""Library folders, note rendering and the catalog database."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(s: str, limit: int = 90) -> str:
    s = _BAD.sub(" ", s or "")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s[:limit].rstrip(" .") or "Untitled")


def pick_topic(topic: str, topics: list[str]) -> str:
    lookup = {t.lower(): t for t in topics}
    return lookup.get((topic or "").strip().lower(), "Other" if "Other" in topics else topics[-1])


def existing_subtopics(library: Path, limit: int = 300) -> list[str]:
    """'Topic/Subtopic' folders already in the library, so the writer reuses them."""
    root = library / "videos"
    if not root.is_dir():
        return []
    out = [f"{t.name}/{s.name}" for t in sorted(root.iterdir()) if t.is_dir()
           for s in sorted(t.iterdir()) if s.is_dir()]
    return out[:limit]


def note_path(library: Path, *, topic: str, subtopic: str, published: str, title: str,
              platform: str) -> Path:
    folder = library / "videos" / safe_name(topic, 40)
    if subtopic:
        folder = folder / safe_name(subtopic, 40)
    name = f"{published} {safe_name(title, 80)} ({safe_name(platform, 20)}).md"
    path = folder / name
    n = 2
    while path.exists():
        path = folder / name.replace(".md", f" {n}.md")
        n += 1
    return path


def write_unique(path: Path, text: str) -> Path:
    """Create the note without overwriting; adds ' 2', ' 3'... if the name is taken.

    Exclusive create ('x') makes this safe when several workers finish at once.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    stem, n = path.stem, 2
    while True:
        try:
            with path.open("x", encoding="utf-8", newline="\n") as f:
                f.write(text)
            return path
        except FileExistsError:
            path = path.with_name(f"{stem} {n}{path.suffix}")
            n += 1


def course_dir(library: Path, course: str) -> Path:
    return library / "courses" / safe_name(course, 80)


def lesson_path(library: Path, course: str, lesson_rel: str) -> Path:
    """Mirror the course's own folders: courses/<Course>/<Module>/<Lesson>.md"""
    return lesson_path_in(course_dir(library, course), lesson_rel)


def lesson_path_in(folder: Path, lesson_rel: str) -> Path:
    """<folder>/<lesson folders>/<lesson>.md (books: <folder>/chapters/NN Title.md)."""
    rel = Path(lesson_rel)
    parts = [safe_name(p, 80) for p in rel.parent.parts]
    return folder.joinpath(*parts, safe_name(rel.stem, 100) + ".md")


def _chapters(items) -> str:
    out = []
    for c in items:
        if isinstance(c, dict):
            head = " ".join(x for x in (str(c.get("time", "")).strip(), str(c.get("title", "")).strip()) if x)
            out.append(f"- **{head}**: {str(c.get('summary', '')).strip()}".rstrip(": "))
    return "\n".join(out)


_EMPTY = {"", "false", "true", "none", "null", "n/a", "na", "[]", "-"}


def _items(items) -> list:
    """Model lists, without placeholder answers such as false or "none"."""
    if not isinstance(items, (list, tuple)):
        return []
    return [i for i in items if str(i).strip().strip('"').lower() not in _EMPTY]


def _bullets(items) -> str:
    return "\n".join(f"- {str(i).strip()}" for i in _items(list(items)))


def _numbered(items) -> str:
    out = []
    for n, i in enumerate(_items(items), 1):
        out.append(f"{n}. {re.sub(r'^\s*\d+[.)]\s*', '', str(i)).strip()}")
    return "\n".join(out)


def _ts(seconds: float) -> str:
    s = int(seconds or 0)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def render_note(*, meta: dict, note: dict, transcript: str) -> str:
    front = {
        "title": note.get("title") or meta.get("title"),
        "source": meta.get("url") or meta.get("file") or "",
        "platform": meta.get("platform"),
        "creator": meta.get("creator") or "",
        "published": meta.get("published"),
        "duration": _ts(meta.get("duration", 0)),
        "topics": [note.get("topic")] + ([note["subtopic"]] if note.get("subtopic") else []),
        "tags": note.get("tags") or [],
        "skill_candidate": bool(note.get("skill_candidate")),
        **({"course": meta["course"], "lesson": meta.get("lesson", "")}
           if meta.get("course") and meta.get("kind") != "book" else {}),
        **({"book": meta["course"], "author": meta.get("creator", ""), "chapter": meta.get("lesson", ""),
            "pages": meta.get("pages", "")} if meta.get("kind") == "book" else {}),
        "watched_with": meta.get("watched_with", ""),
        "summary_model": meta.get("summary_model", ""),
        "processed": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    if meta.get("kind") == "book":
        for k in ("duration", "published", "creator"):
            front.pop(k, None)
        if not front.get("pages"):
            front.pop("pages", None)
    parts = ["---", yaml.safe_dump(front, sort_keys=False, allow_unicode=True).strip(), "---",
             f"# {front['title']}", "", f"**TL;DR:** {note.get('tldr', '').strip()}", ""]
    if front["source"].startswith("http"):
        parts += [f"Source: [{meta.get('platform')}]({front['source']})", ""]
    sections = [("Key points", _bullets(note.get("key_points") or [])),
                ("Steps", _numbered(note.get("steps") or [])),
                ("Chapters", _chapters(note.get("chapters") or [])),
                ("Worth keeping (lists, tables, definitions)" if meta.get("kind") == "book"
                 else "What is shown on screen", _bullets(note.get("on_screen") or [])),
                ("Quotes worth keeping", _bullets(f'"{q}"' for q in _items(note.get("quotes"))))]
    for head, body in sections:
        if body:
            parts += [f"## {head}", body, ""]
    if transcript.strip():
        parts += ["## Transcript", "<details><summary>Show transcript</summary>", "",
                  transcript.strip(), "", "</details>", ""]
    return "\n".join(parts).rstrip() + "\n"


# -- catalog ---------------------------------------------------------------

SCHEMA = """
create table if not exists items (
  id integer primary key,
  source text not null,          -- URL or local path
  url_key text,                  -- hash of the URL
  file_hash text,                -- hash of the media file
  status text not null,          -- queued | running | done | skipped | failed
  note_path text,
  media_path text,               -- downloaded file, kept until cleanup is approved
  cleanup text default 'keep',   -- keep | pending | deleted
  models text,                   -- JSON list of models used
  usage text,                    -- JSON token counts
  error text,
  created text not null,
  updated text not null
);
create index if not exists items_url on items(url_key);
create index if not exists items_hash on items(file_hash);
create table if not exists courses (
  name text primary key,         -- folder name under library/courses
  source_dir text,
  status text not null,          -- lessons | summarized | failed
  summary_path text,
  skill_name text,               -- draft skill built from it, if any
  cost_usd real default 0,
  error text,
  created text not null,
  updated text not null
);
create table if not exists inbox_seen (
  path text primary key,
  size integer,
  mtime real,
  item_id integer,
  seen text
);
"""

# columns added after P1; added to old databases on open
MIGRATIONS = {
    "origin": "text default 'cli'",       # cli | list | playlist | facebook-export | inbox
    "title_hint": "text",                 # title from the export or playlist, for status lists
    "attempts": "integer default 0",
    "next_try": "text",                   # ISO time; retry not before this
    "cost_usd": "real default 0",
    "finished": "text",                   # ISO time the item reached done/skipped/failed
    "course": "text",                     # P3: course name when the item is a lesson
    "lesson_rel": "text",                 # P3: lesson path inside the course folder
}

# P4: books share the courses table (chapters are queued like lessons)
COURSE_MIGRATIONS = {
    "kind": "text default 'course'",      # course | book
    "lib_rel": "text",                    # folder under the library (books: books/<Author>/<Title>)
    "author": "text",
    "title": "text",
    "file_hash": "text",                  # books: hash of the book file, so a copy is not done twice
}

MAX_ATTEMPTS = 3


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Catalog:
    path: Path

    def __post_init__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # one connection per thread; timeout lets parallel workers wait for the write lock
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("pragma table_info(items)")}
        for col, decl in MIGRATIONS.items():
            if col not in have:
                self.db.execute(f"alter table items add column {col} {decl}")
        have = {r["name"] for r in self.db.execute("pragma table_info(courses)")}
        for col, decl in COURSE_MIGRATIONS.items():
            if col not in have:
                self.db.execute(f"alter table courses add column {col} {decl}")
        self.db.execute("create index if not exists items_status on items(status)")
        self.db.execute("create index if not exists items_course on items(course)")

    def close(self):
        self.db.close()

    @staticmethod
    def _now() -> str:
        return _now_dt().isoformat(timespec="seconds")

    def get(self, item_id: int):
        return self.db.execute("select * from items where id=?", (item_id,)).fetchone()

    def find_done(self, *, url_key: str | None = None, file_hash: str | None = None):
        if url_key:
            row = self.db.execute("select * from items where url_key=? and status='done'", (url_key,)).fetchone()
            if row:
                return row
        if file_hash:
            return self.db.execute("select * from items where file_hash=? and status='done'", (file_hash,)).fetchone()
        return None

    def find_open(self, url_key: str):
        """A queued or running item for this URL (so a list can be added twice safely)."""
        return self.db.execute("select * from items where url_key=? and status in ('queued','running')",
                               (url_key,)).fetchone()

    def enqueue(self, source: str, url_key: str | None, *, origin: str = "cli",
                title_hint: str = "", force: bool = False, course: str | None = None,
                lesson_rel: str | None = None) -> tuple[int | None, str]:
        """Add one item. Returns (id, 'queued'|'done'|'open'); id is None when nothing was added."""
        if url_key and not force:
            if self.find_done(url_key=url_key):
                return None, "done"
            if self.find_open(url_key):
                return None, "open"
        if course and not force:
            row = self.db.execute("select status from items where course=? and lesson_rel=? "
                                  "and status!='failed' order by id desc limit 1", (course, lesson_rel)).fetchone()
            if row:
                return None, "done" if row["status"] in ("done", "skipped") else "open"
        now = self._now()
        cur = self.db.execute(
            "insert into items(source,url_key,status,origin,title_hint,course,lesson_rel,created,updated) "
            "values(?,?,?,?,?,?,?,?,?)",
            (source, url_key, "queued", origin, title_hint or None, course, lesson_rel, now, now))
        return cur.lastrowid, "queued"

    # -- courses --
    def course_upsert(self, name: str, source_dir: str, *, kind: str = "course", lib_rel: str | None = None,
                      author: str | None = None, title: str | None = None, file_hash: str | None = None) -> None:
        now = self._now()
        self.db.execute(
            "insert into courses(name,source_dir,status,kind,lib_rel,author,title,file_hash,created,updated) "
            "values(?,?,'lessons',?,?,?,?,?,?,?) "
            "on conflict(name) do update set status='lessons', source_dir=excluded.source_dir, kind=excluded.kind, "
            "lib_rel=excluded.lib_rel, author=excluded.author, title=excluded.title, "
            "file_hash=excluded.file_hash, updated=excluded.updated",
            (name, source_dir, kind, lib_rel, author, title, file_hash, now, now))

    def book_by_hash(self, file_hash: str):
        return self.db.execute("select * from courses where kind='book' and file_hash=?", (file_hash,)).fetchone()

    def course_get(self, name: str):
        return self.db.execute("select * from courses where name=?", (name,)).fetchone()

    def course_update(self, name: str, **fields) -> None:
        fields["updated"] = self._now()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"update courses set {cols} where name=?", (*fields.values(), name))

    def courses(self):
        return self.db.execute("select * from courses order by created").fetchall()

    def course_lessons(self, name: str):
        """Latest row per lesson, in natural lesson order ("2 Intro" before "10 Outro")."""
        rows = self.db.execute(
            "select * from items where id in (select max(id) from items where course=? group by lesson_rel)",
            (name,)).fetchall()
        key = lambda r: [int(t) if t.isdigit() else t.lower()  # noqa: E731
                         for t in re.split(r"(\d+)", r["lesson_rel"] or "")]
        return sorted(rows, key=key)

    def courses_ready(self) -> list[str]:
        """Courses whose lessons are all finished but that have no summary yet."""
        out = []
        for c in self.db.execute("select name from courses where status='lessons'").fetchall():
            open_ = self.db.execute("select count(*) from items where course=? and status in ('queued','running')",
                                    (c["name"],)).fetchone()[0]
            done = self.db.execute("select count(*) from items where course=? and status='done'",
                                   (c["name"],)).fetchone()[0]
            if open_ == 0 and done > 0:
                out.append(c["name"])
        return out

    # P1 name kept for callers that process at once
    def start(self, source: str, url_key: str | None) -> int:
        item_id, _ = self.enqueue(source, url_key, force=True)
        return item_id

    def claim(self):
        """Take the next queued item that is due, atomically. None when the queue is empty."""
        now = self._now()
        self.db.execute("begin immediate")
        try:
            row = self.db.execute(
                "select * from items where status='queued' and (next_try is null or next_try<=?) "
                "order by id limit 1", (now,)).fetchone()
            if row:
                self.db.execute("update items set status='running', attempts=attempts+1, updated=? where id=?",
                                (now, row["id"]))
            self.db.execute("commit")
        except Exception:
            self.db.execute("rollback")
            raise
        return self.get(row["id"]) if row else None

    def pending_count(self) -> tuple[int, int]:
        """(due now, waiting for a retry time)."""
        now = self._now()
        due = self.db.execute("select count(*) from items where status='queued' and (next_try is null or next_try<=?)",
                              (now,)).fetchone()[0]
        later = self.db.execute("select count(*) from items where status='queued' and next_try>?", (now,)).fetchone()[0]
        return due, later

    def update(self, item_id: int, **fields):
        for k in ("models", "usage"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        fields["updated"] = self._now()
        if fields.get("status") in ("done", "skipped", "failed"):
            fields.setdefault("finished", fields["updated"])
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"update items set {cols} where id=?", (*fields.values(), item_id))

    def fail(self, item_id: int, error: str, *, retry: bool) -> str:
        """Record a failure. Retryable errors go back to the queue with a growing wait."""
        row = self.get(item_id)
        attempts = row["attempts"] or 1
        cleanup = "pending" if row["media_path"] else row["cleanup"]
        if retry and attempts < MAX_ATTEMPTS:
            wait = timedelta(minutes=10 * attempts)
            self.update(item_id, status="queued", error=error[:1000], cleanup=cleanup,
                        next_try=(_now_dt() + wait).isoformat(timespec="seconds"))
            return "retry"
        self.update(item_id, status="failed", error=error[:1000], cleanup=cleanup)
        return "failed"

    def requeue_running(self) -> int:
        """Items left 'running' by a run that was killed go back to the queue."""
        cur = self.db.execute("update items set status='queued', updated=? where status='running'", (self._now(),))
        return cur.rowcount

    # P1 name
    mark_interrupted = requeue_running

    def spent_today(self) -> float:
        day = _now_dt().strftime("%Y-%m-%d")
        return float(self.db.execute("select coalesce(sum(cost_usd),0) from items where substr(coalesce(finished,updated),1,10)=?",
                                     (day,)).fetchone()[0])

    def rows(self, where: str = "1=1", args: tuple = ()):
        return self.db.execute(f"select * from items where {where} order by id", args).fetchall()

    # -- inbox --------------------------------------------------------------
    def inbox_known(self, path: str, size: int, mtime: float) -> bool:
        row = self.db.execute("select size, mtime from inbox_seen where path=?", (path,)).fetchone()
        return bool(row and row["size"] == size and abs(row["mtime"] - mtime) < 1)

    def inbox_mark(self, path: str, size: int, mtime: float, item_id: int | None):
        self.db.execute("insert or replace into inbox_seen(path,size,mtime,item_id,seen) values(?,?,?,?,?)",
                        (path, size, mtime, item_id, self._now()))
