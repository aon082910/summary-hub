"""Note index and search: keyword search (SQLite FTS5) plus embeddings, and Ask-the-library.

The index is a cache built from the Markdown files in the library. It lives in
<data>/search.db, so every machine (Unraid container, Windows CLI, MCP server)
keeps its own copy. Deleting it is safe: the next update rebuilds it.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import Settings, cost_usd

log = logging.getLogger(__name__)

INDEX_NAME = "search.db"
CHUNK_CHARS = 1400
EMBED_BATCH = 32
RRF_K = 60
# question words that match nearly every note; dropped from keyword search (meaning search still sees them)
STOPWORDS = set("""a an the and or but if then so of to in on at by for with from into about as is are was were be been
being do does did doing have has had having i me my we our you your he she it its they them their this that these those
what which who whom whose when where why how can could should would will shall may might must not no yes there here
any some all more most very just also than too up out over under again get got make makes made thing things way""".split())
KINDS = {"videos": "video", "courses": "course", "books": "book", "skills": "skill", "merged": "merged"}

SCHEMA = """
create table if not exists notes (
  path text primary key,          -- posix path relative to the library
  mtime real, size integer,
  title text, kind text, topics text, tags text, source text
);
create table if not exists chunks (
  id integer primary key,
  path text not null,
  ord integer not null,
  heading text,
  text text not null,
  model text,                     -- embedding model, null until embedded
  vec blob                        -- float32 vector
);
create index if not exists chunks_path on chunks(path);
create index if not exists chunks_unembedded on chunks(model) where vec is null;
create table if not exists meta (k text primary key, v text);
"""
FTS = "create virtual table if not exists fts using fts5(title, heading, text, tags, tokenize='porter unicode61')"


# -- parsing -----------------------------------------------------------------

def split_front(text: str) -> tuple[dict, str]:
    text = text.lstrip("\ufeff")          # a note saved by a Windows editor may start with a BOM
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            try:
                front = yaml.safe_load(text[3:end]) or {}
            except yaml.YAMLError:
                front = {}
            if isinstance(front, dict):
                return front, text[end + 4:].lstrip("\n")
    return {}, text


def note_title(front: dict, body: str, path: str) -> str:
    for key in ("title", "name", "course", "book"):
        if front.get(key):
            return str(front[key])
    m = re.search(r"^# (.+)$", body, re.M)
    return m.group(1).strip() if m else Path(path).stem


def kind_of(rel: str) -> str:
    return KINDS.get(rel.split("/", 1)[0], "other")


def _pack(paragraphs: list[str], limit: int = CHUNK_CHARS) -> list[str]:
    out, cur = [], ""
    for p in paragraphs:
        p = p.strip()
        if not p:
            continue
        while len(p) > limit:                      # one huge paragraph: cut on a space
            cut = p.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if cur and len(cur) + len(p) + 2 > limit:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def chunk_note(body: str) -> list[tuple[str, str]]:
    """(heading, text) pieces of a note body, cut at `## ` headings and about CHUNK_CHARS."""
    body = re.sub(r"</?details>|<summary>.*?</summary>", "", body)
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in body.splitlines():
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        else:
            sections[-1][1].append(line)
    out = []
    for heading, lines in sections:
        for piece in _pack("\n".join(lines).split("\n\n")):
            out.append((heading, piece))
    return out


def safe_rel(root: Path, rel: str) -> Path | None:
    """Path inside root, or None. Refuses absolute paths and `..`."""
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or "\x00" in rel:
        return None
    try:
        p = (root / rel).resolve()
        p.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return p


# -- index ----------------------------------------------------------------------

@dataclass
class Hit:
    path: str
    title: str
    kind: str
    heading: str
    snippet: str
    score: float
    topics: str = ""
    chunk_id: int = 0
    text: str = ""


@dataclass
class Index:
    settings: Settings
    path: Path | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self):
        self.path = self.path or self.settings.data_dir / INDEX_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        self.db.execute(FTS)

    def close(self):
        self.db.close()

    @property
    def library(self) -> Path:
        return self.settings.library_dir

    def meta(self, k: str, default: str = "") -> str:
        row = self.db.execute("select v from meta where k=?", (k,)).fetchone()
        return row[0] if row else default

    def set_meta(self, k: str, v: str) -> None:
        self.db.execute("insert into meta(k,v) values(?,?) on conflict(k) do update set v=excluded.v", (k, v))

    # -- building ------------------------------------------------------------
    def _files(self):
        lib = self.library
        if not lib.is_dir():
            return
        for p in lib.rglob("*.md"):
            rel = p.relative_to(lib).as_posix()
            if any(part.startswith((".", "_work")) for part in rel.split("/")):
                continue
            yield rel, p

    def update(self, ai=None, *, min_interval: float = 0, embed_limit: int | None = None) -> dict:
        """Add new and changed notes, drop removed ones, then embed what has no vector yet."""
        stats = {"notes": 0, "added": 0, "changed": 0, "removed": 0, "embedded": 0, "embed_error": ""}
        with self._lock:
            last = float(self.meta("last_scan", "0") or 0)
            if min_interval and time.time() - last < min_interval:
                stats["notes"] = self.db.execute("select count(*) from notes").fetchone()[0]
                stats["skipped"] = True
                return stats
            known = {r["path"]: (r["mtime"], r["size"]) for r in self.db.execute("select path, mtime, size from notes")}
            seen = set()
            for rel, p in self._files():
                seen.add(rel)
                try:
                    st = p.stat()
                except OSError:
                    continue
                old = known.get(rel)
                if old and abs(old[0] - st.st_mtime) < 0.001 and old[1] == st.st_size:
                    continue
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError as e:
                    log.warning("index: cannot read %s: %s", rel, e)
                    continue
                self._put(rel, text, st.st_mtime, st.st_size)
                stats["changed" if old else "added"] += 1
            for rel in set(known) - seen:
                self._drop(rel)
                stats["removed"] += 1
            self.set_meta("last_scan", str(time.time()))
            stats["notes"] = len(seen)
        if ai is not None:
            try:
                stats["embedded"] = self.embed_missing(ai, limit=embed_limit)
            except Exception as e:  # noqa: BLE001 - keyword search still works without vectors
                stats["embed_error"] = str(e)[:300]
                log.warning("index: embedding failed: %s", e)
        return stats

    def _drop(self, rel: str) -> None:
        ids = [r[0] for r in self.db.execute("select id from chunks where path=?", (rel,))]
        self.db.execute("begin")
        try:
            self.db.executemany("delete from fts where rowid=?", [(i,) for i in ids])
            self.db.execute("delete from chunks where path=?", (rel,))
            self.db.execute("delete from notes where path=?", (rel,))
            self.db.execute("commit")
        except Exception:
            self.db.execute("rollback")
            raise

    def _put(self, rel: str, text: str, mtime: float, size: int) -> None:
        front, body = split_front(text)
        title = note_title(front, body, rel)
        topics = ", ".join(str(t) for t in (front.get("topics") or []) if t) if isinstance(front.get("topics"), list) else str(front.get("topics") or "")
        tags = " ".join(str(t) for t in (front.get("tags") or []) if t) if isinstance(front.get("tags"), list) else str(front.get("tags") or "")
        source = str(front.get("source") or front.get("book") or front.get("course") or "")
        self._drop(rel)
        self.db.execute("begin")
        try:
            self.db.execute("insert into notes(path, mtime, size, title, kind, topics, tags, source) values(?,?,?,?,?,?,?,?)",
                            (rel, mtime, size, title, kind_of(rel), topics, tags, source))
            for i, (heading, piece) in enumerate(chunk_note(body)):
                cur = self.db.execute("insert into chunks(path, ord, heading, text) values(?,?,?,?)",
                                      (rel, i, heading, piece))
                self.db.execute("insert into fts(rowid, title, heading, text, tags) values(?,?,?,?,?)",
                                (cur.lastrowid, title, heading, piece, f"{tags} {topics}"))
            self.db.execute("commit")
        except Exception:
            self.db.execute("rollback")
            raise

    def embed_missing(self, ai, *, limit: int | None = None) -> int:
        """Embed chunks without a vector. Uses the model the index already has, so vectors never mix."""
        import numpy as np
        done = 0
        model = self.meta("embed_model") or None
        while limit is None or done < limit:
            rows = self.db.execute(
                "select c.id, c.heading, c.text, n.title from chunks c join notes n on n.path=c.path "
                "where c.vec is null order by c.id limit ?", (EMBED_BATCH,)).fetchall()
            if not rows:
                break
            texts = [f"{r['title']}\n{r['heading']}\n{r['text']}".strip()[:6000] for r in rows]
            vecs, used = ai.embed(texts, model=model)
            if not model:
                model = used
                self.set_meta("embed_model", used)
            self.db.execute("begin")
            for r, v in zip(rows, vecs):
                a = np.asarray(v, dtype=np.float32)
                n = float(np.linalg.norm(a)) or 1.0
                self.db.execute("update chunks set model=?, vec=? where id=?", (used, (a / n).tobytes(), r["id"]))
            self.db.execute("commit")
            done += len(rows)
            self._vec_cache = None
        return done

    def note_vectors(self, kind: str | None = None) -> tuple[dict, dict]:
        """({path: unit vector}, {path: title}): the mean of a note's part vectors (the transcript part is left out)."""
        import numpy as np
        model = self.meta("embed_model")
        if not model:
            return {}, {}
        sql = ("select c.path, c.vec, n.title from chunks c join notes n on n.path=c.path "
               "where c.vec is not null and c.model=? and c.heading != 'Transcript'")
        args: list = [model]
        if kind:
            sql += " and n.kind=?"
            args.append(kind)
        sums: dict[str, "np.ndarray"] = {}
        titles: dict[str, str] = {}
        for path, blob, title in self.db.execute(sql, args):
            v = np.frombuffer(blob, dtype=np.float32)
            sums[path] = sums[path] + v if path in sums else v.copy()
            titles[path] = title
        out = {}
        for path, v in sums.items():
            n = float(np.linalg.norm(v)) or 1.0
            out[path] = v / n
        return out, titles

    def clear_vectors(self) -> None:
        self.db.execute("update chunks set vec=null, model=null")
        self.db.execute("delete from meta where k='embed_model'")
        self._vec_cache = None

    def counts(self) -> dict:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {"notes": q("select count(*) from notes"), "chunks": q("select count(*) from chunks"),
                "embedded": q("select count(*) from chunks where vec is not null"),
                "model": self.meta("embed_model") or "none"}

    # -- searching -----------------------------------------------------------
    @staticmethod
    def _fts_query(query: str) -> str:
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1]
        content = [w for w in words if w not in STOPWORDS]
        words = content or words
        return " OR ".join(f'"{w}"' for w in words[:24])

    def _keyword(self, query: str, n: int) -> list[int]:
        q = self._fts_query(query)
        if not q:
            return []
        try:
            return [r[0] for r in self.db.execute(
                "select rowid from fts where fts match ? order by bm25(fts, 6.0, 3.0, 1.0, 3.0) limit ?", (q, n))]
        except sqlite3.OperationalError as e:
            log.warning("keyword search failed: %s", e)
            return []

    _vec_cache = None

    def _vectors(self):
        import numpy as np
        model = self.meta("embed_model")
        if not model:
            return None, None, None
        key = (model, self.db.execute("select count(*), max(id) from chunks where vec is not null").fetchone()[:])
        if self._vec_cache and self._vec_cache[0] == key:
            return self._vec_cache[1:]
        rows = self.db.execute("select id, vec from chunks where vec is not null and model=?", (model,)).fetchall()
        if not rows:
            return None, None, None
        ids = [r[0] for r in rows]
        mat = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        self._vec_cache = (key, ids, mat, model)
        return ids, mat, model

    def _semantic(self, query: str, ai, n: int) -> list[int]:
        import numpy as np
        ids, mat, model = self._vectors()
        if ids is None:
            return []
        try:
            qv, _ = ai.embed([query], model=model)
        except Exception as e:  # noqa: BLE001
            log.warning("query embedding failed, keyword search only: %s", e)
            return []
        q = np.asarray(qv[0], dtype=np.float32)
        q /= float(np.linalg.norm(q)) or 1.0
        scores = mat @ q
        top = np.argsort(-scores)[:n]
        return [ids[i] for i in top if scores[i] > 0.2]

    def search_chunks(self, query: str, *, ai=None, limit: int = 20, kind: str | None = None) -> list[Hit]:
        """Chunks ranked by keyword and meaning together (reciprocal rank fusion)."""
        pool = max(limit * 4, 40)
        score: dict[int, float] = {}
        for ranked in (self._keyword(query, pool), self._semantic(query, ai, pool) if ai is not None else []):
            for rank, cid in enumerate(ranked):
                score[cid] = score.get(cid, 0.0) + 1.0 / (RRF_K + rank)
        if not score:
            return []
        q = self._fts_query(query)
        snippets = {}
        if q:
            try:
                snippets = {r[0]: r[1] for r in self.db.execute(
                    "select rowid, snippet(fts, 2, '**', '**', ' ... ', 18) from fts where fts match ?", (q,))}
            except sqlite3.OperationalError:
                pass
        ids = sorted(score, key=score.get, reverse=True)
        rows = {r["id"]: r for r in self.db.execute(
            f"select c.id, c.path, c.heading, c.text, n.title, n.kind, n.topics from chunks c "
            f"join notes n on n.path=c.path where c.id in ({','.join('?' * len(ids))})", ids)}
        hits = []
        for cid in ids:
            r = rows.get(cid)
            if not r or (kind and r["kind"] != kind):
                continue
            snip = snippets.get(cid) or (r["text"][:240] + ("..." if len(r["text"]) > 240 else ""))
            hits.append(Hit(path=r["path"], title=r["title"], kind=r["kind"], heading=r["heading"] or "",
                            snippet=" ".join(snip.split()), score=round(score[cid] * 1000, 2),
                            topics=r["topics"] or "", chunk_id=cid, text=r["text"]))
            if len(hits) >= limit:
                break
        return hits

    def search(self, query: str, *, ai=None, limit: int = 10, kind: str | None = None) -> list[Hit]:
        """Best chunk per note."""
        out, seen = [], set()
        for h in self.search_chunks(query, ai=ai, limit=limit * 5, kind=kind):
            if h.path in seen:
                continue
            seen.add(h.path)
            out.append(h)
            if len(out) >= limit:
                break
        return out


# -- ask ------------------------------------------------------------------------

ASK_SYSTEM = (
    "You answer questions using only the numbered notes given to you. They are summaries of videos, "
    "course lessons and book chapters from the user's own library. Cite every fact with its number, "
    "like [2]. If the notes do not answer the question, say so plainly and do not guess. "
    "Answer in short plain English: a direct answer first, then steps or bullets if they help."
)


def ask(index: Index, ai, question: str, *, k: int = 8, catalog=None) -> dict:
    hits, per_note = [], {}
    for h in index.search_chunks(question, ai=ai, limit=k * 3):
        if per_note.get(h.path, 0) >= 2:
            continue
        per_note[h.path] = per_note.get(h.path, 0) + 1
        hits.append(h)
        if len(hits) >= k:
            break
    if not hits:
        return {"answer": "Nothing in the library matches that question.", "sources": [], "model": ""}
    blocks = []
    for i, h in enumerate(hits, 1):
        head = f" / {h.heading}" if h.heading else ""
        blocks.append(f"[{i}] {h.title}{head}\n{h.text}")
    msgs = [{"role": "system", "content": ASK_SYSTEM},
            {"role": "user", "content": f"Question: {question}\n\nNotes:\n\n" + "\n\n".join(blocks)}]
    res = ai.chat("writer", msgs, max_tokens=1200)
    usd = cost_usd(index.settings, res.model, res.usage)
    if catalog is not None:
        catalog.add_spend(usd, "ask")
    return {"answer": res.text.strip(), "model": res.model, "usd": usd,
            "sources": [{"n": i, "path": h.path, "title": h.title, "heading": h.heading}
                        for i, h in enumerate(hits, 1)]}


# -- skills -----------------------------------------------------------------------

def skill_dirs(s: Settings) -> list[tuple[str, Path]]:
    """(state, folder) for every Summary-Hub skill: drafts and review copies in the library,
    and approved copies in the skill library when it is set."""
    out = []
    root = s.library_dir / "skills"
    if root.is_dir():
        for sub in sorted(root.iterdir()):
            if sub.is_dir():
                for d in sorted(sub.iterdir()):
                    if (d / "SKILL.md").is_file():
                        out.append((sub.name.strip("_") or "draft", d))
    if s.skills_dir and s.skills_dir.is_dir():
        names = {d.name for _, d in out}
        for name in names:
            d = s.skills_dir / name
            if (d / "SKILL.md").is_file():
                out.append(("approved", d))
    return out


def find_skill(s: Settings, name: str) -> tuple[str, Path] | None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", name or ""):
        return None
    order = {"approved": 0, "review": 1, "drafts": 2}
    matches = [(state, d) for state, d in skill_dirs(s) if d.name == name]
    matches.sort(key=lambda m: order.get(m[0], 3))
    return matches[0] if matches else None
