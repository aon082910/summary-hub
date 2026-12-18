"""One item end to end: get media, watch or transcribe, write note, file it."""
from __future__ import annotations

import base64
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import courses, library, media, prompts, sources
from .ai import AIClient, AIError, nonce
from .config import Settings, cost_usd

log = logging.getLogger(__name__)

# yt-dlp messages that mean "you need to be logged in"; retrying will not help
LOGIN_HINTS = ("login", "log in", "cookies", "cannot parse data", "private", "not available", "sign in")
# messages that usually pass on their own
TRANSIENT_HINTS = ("timed out", "timeout", "temporar", "http error 5", "429", "connection", "reset by peer",
                   "http error 403")  # YouTube 403 on video data usually passes on a later try


@dataclass
class Outcome:
    status: str            # done | skipped | failed | retry
    note_path: Path | None = None
    message: str = ""


@dataclass
class Spend:
    usd: float = 0.0

    def add(self, s: Settings, model: str, usage: dict):
        self.usd += cost_usd(s, model, usage)


def watch_short(ai: AIClient, clip: Path, captions: str = "") -> tuple[dict, str, dict]:
    b64 = base64.b64encode(clip.read_bytes()).decode()
    text = (prompts.WATCH_VISUAL.format(nonce=nonce(), captions=captions[:20000]) if captions
            else prompts.WATCH.format(nonce=nonce()))
    messages = [{"role": "user", "content": [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": "data:video/mp4;base64," + b64}},
    ]}]
    data, res = ai.chat_json("video", messages)
    if captions:
        data["transcript"] = captions
    return data, res.model, res.usage


def write_note(ai: AIClient, s: Settings, item: sources.SourceItem, analysis: dict) -> tuple[dict, str, dict]:
    meta = {"title": item.title, "platform": item.platform, "creator": item.creator,
            "published": item.published, "duration_seconds": round(item.duration),
            "description": item.description[:800]}
    if item.cues and "transcript" in analysis:      # the writer cites times from the [MM:SS] markers
        analysis = {**analysis, "transcript": sources.timed_text(item.cues, duration=item.duration)}
    timed = bool(item.cues) or "sections" in analysis or any(
        isinstance(v, str) and "[" in v for v in analysis.get("visual_steps") or [])
    prompt = prompts.WRITE.format(meta=json.dumps(meta, ensure_ascii=False, indent=1),
                                  analysis=json.dumps(analysis, ensure_ascii=False, indent=1)[:60000],
                                  timing=prompts.TIMING_RULES if timed else "",
                                  topics=", ".join(s.topics), nonce=nonce(),
                                  existing=", ".join(library.existing_subtopics(s.library_dir)) or "(none yet)")
    data, res = ai.chat_json("writer", [{"role": "user", "content": prompt}])
    return data, res.model, res.usage


SECTION_CHARS = 20000      # transcripts longer than 1.5x this are summarized section by section
FRAME_BATCH = 8


def transcribe_parts(ai: AIClient, s: Settings, src: Path, work: Path) -> tuple[list[tuple[float, str]], str]:
    """[(start seconds, text)] per 10-minute chunk, and the model used."""
    chunks = media.audio_chunks(src, work / "audio")
    parts, model = [], ""
    for n, c in enumerate(chunks):
        res = transcribe_any(ai, s, c)
        parts.append((n * 600.0, res[0]))
        model = res[1]
    return parts, model


def transcribe_any(ai: AIClient, s: Settings, wav: Path) -> tuple[str, str]:
    """Cloud STT tiers first; local faster-whisper as the last resort (if installed)."""
    try:
        res = ai.transcribe(wav.read_bytes(), filename=wav.name)
        return res.text, res.model
    except AIError as e:
        from . import local_stt
        if not local_stt.available():
            raise
        log.warning("cloud speech to text failed (%s); using local whisper", e)
        return local_stt.transcribe(wav), local_stt.MODEL_LABEL


def read_frames(ai: AIClient, s: Settings, frames: list[tuple[float, Path]], spend: Spend) -> tuple[list[dict], str]:
    out, model = [], ""
    for i in range(0, len(frames), FRAME_BATCH):
        batch = frames[i:i + FRAME_BATCH]
        times = ", ".join(media.timestamp(t) for t, _ in batch)
        content = [{"type": "text", "text": prompts.FRAMES.format(times=times, nonce=nonce())}]
        for _, p in batch:
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()}})
        try:
            data, res = ai.chat_json("vision", [{"role": "user", "content": content}])
        except AIError as e:
            log.warning("vision tier failed for frames %s: %s", times, e)
            continue
        spend.add(s, res.model, res.usage)
        model = res.model
        out += [f for f in data.get("frames", []) if isinstance(f, dict) and str(f.get("text", "")).strip()]
    return out, model


def write_chapter(ai: AIClient, s: Settings, *, book: str, author: str, chapter: str,
                  analysis: dict) -> tuple[dict, str, dict]:
    prompt = prompts.CHAPTER.format(book=book, author=author, chapter=chapter, topics=", ".join(s.topics),
                                    analysis=json.dumps(analysis, ensure_ascii=False, indent=1)[:70000],
                                    nonce=nonce())
    data, res = ai.chat_json("writer", [{"role": "user", "content": prompt}])
    return data, res.model, res.usage


def analyze_text(ai: AIClient, s: Settings, text: str, spend: Spend, what: str) -> dict:
    """Short text goes to the writer whole; long text is summarized part by part first (nothing is cut off)."""
    if len(text) <= SECTION_CHARS * 1.5:
        return {"text": text}
    pieces, cur = [], ""
    for para in text.split("\n\n"):
        if cur and len(cur) + len(para) > SECTION_CHARS:
            pieces.append(cur)
            cur = ""
        cur += para + "\n\n"
    if cur.strip():
        pieces.append(cur)
    out = []
    for n, piece in enumerate(pieces, 1):
        for k in range(0, len(piece), SECTION_CHARS * 2):   # a single giant paragraph is cut hard
            span = f"part {n} of {len(pieces)}"
            data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.SECTION.format(
                span=span, what=what, text=piece[k:k + SECTION_CHARS * 2], nonce=nonce())}])
            spend.add(s, res.model, res.usage)
            out.append({"part": span, **data})
    return {"sections": out}


def pieces_from_cues(cues: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """Caption lines grouped into ~SECTION_CHARS pieces that start at their real time."""
    pieces, start, cur = [], 0.0, ""
    for t, line in cues:
        if cur and len(cur) + len(line) > SECTION_CHARS:
            pieces.append((start, cur))
            cur, start = "", t
        if not cur:
            start = t
        cur += (" " if cur else "") + line
    if cur:
        pieces.append((start, cur))
    return pieces


def summarize_sections(ai: AIClient, s: Settings, parts: list[tuple[float, str]], duration: float,
                       spend: Spend, cues: list[tuple[float, str]] | None = None) -> list[dict]:
    """Split a long transcript into ~SECTION_CHARS pieces and summarize each."""
    pieces: list[tuple[float, str]] = []
    if cues:
        pieces = pieces_from_cues(cues)
        parts = []
    for start, text in parts:
        step = max(1, len(text) // SECTION_CHARS + 1)
        size = len(text) // step + 1
        span = (600.0 if len(parts) > 1 else max(duration, 1.0)) / step
        for k in range(step):
            pieces.append((start + k * span, text[k * size:(k + 1) * size]))
    out = []
    for n, (start, text) in enumerate(pieces):
        end = pieces[n + 1][0] if n + 1 < len(pieces) else duration
        span = f"{media.timestamp(start)}-{media.timestamp(end)}"
        data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.SECTION.format(
            span=span, what="video transcript", text=text, nonce=nonce())}])
        spend.add(s, res.model, res.usage)
        out.append({"time": span, **data})
    return out


def analyze_long(ai: AIClient, s: Settings, item: sources.SourceItem, info: media.Probe, work: Path,
                 spend: Spend) -> tuple[dict, str, list[str]]:
    """Captions or speech to text, plus keyframes read by the vision tier."""
    used: list[str] = []
    if item.captions:
        parts, m = [(0.0, item.captions)], "captions"
    elif info.has_audio:
        parts, m = transcribe_parts(ai, s, item.path, work)
    elif info.has_video:
        parts, m = [], "no-audio"
    else:
        raise RuntimeError("file has neither audio nor video")
    used.append(m)
    transcript = " ".join(t for _, t in parts if t)
    analysis: dict = {}
    if info.has_video:
        frames = media.keyframes(item.path, work / "frames", item.duration)
        notes, vm = read_frames(ai, s, frames, spend)
        if notes:
            analysis["frames"] = notes
            used.append(vm)
    if len(transcript) > SECTION_CHARS * 1.5:
        analysis["sections"] = summarize_sections(ai, s, parts, item.duration, spend, cues=item.cues)
    else:
        analysis["transcript"] = transcript
    return analysis, transcript, used


def classify_error(e: Exception) -> tuple[bool, str]:
    """(retry?, message for the catalog)."""
    msg = f"{type(e).__name__}: {e}"
    low = msg.lower()
    if isinstance(e, (AIError, httpx.HTTPError)):
        return True, msg
    if any(h in low for h in LOGIN_HINTS) and "download" in type(e).__name__.lower() + low:
        return False, msg + " | needs a login: set SUMMARY_HUB_COOKIES to a cookies.txt (see README)"
    if any(h in low for h in TRANSIENT_HINTS):
        return True, msg
    return False, msg


def run_item(s: Settings, ai: AIClient, cat: library.Catalog, row, *, force: bool = False) -> Outcome:
    """Process one claimed catalog row (status 'running')."""
    item_id, target = row["id"], row["source"]
    is_url = sources.is_url(target)
    work = s.work_dir / f"item-{item_id}"
    spend = Spend()
    course = row["course"] if "course" in row.keys() else None
    try:
        if course and courses.kind_of(cat, course) == "book":
            return _run_chapter(s, ai, cat, row, spend)
        item = sources.download(target, work) if is_url else sources.local_item(Path(target))
        fhash = sources.file_hash(item.path)
        if not force and not course and (dup := cat.find_done(file_hash=fhash)):
            cat.update(item_id, status="skipped", file_hash=fhash, note_path=dup["note_path"],
                       media_path=str(item.path) if item.downloaded else None,
                       cleanup="pending" if item.downloaded else "keep")
            return Outcome("skipped", Path(dup["note_path"]), "already done (same file)")
        cat.update(item_id, file_hash=fhash, media_path=str(item.path) if item.downloaded else None)

        models: list[str] = []
        analysis: dict = {}
        transcript = ""
        if item.path.suffix.lower() in sources.TEXT_EXT:
            transcript = sources.read_text_lesson(item.path)
            analysis = analyze_text(ai, s, transcript, spend, "course lesson")
            models.append("text" if "text" in analysis else "text-sections")
        else:
            info = media.probe(item.path)
            item.duration = item.duration or info.duration
            clip = None
            if info.has_video and item.duration <= s.short_max_seconds:
                work.mkdir(parents=True, exist_ok=True)
                clip = media.shrink_for_inline(item.path, work / "inline.mp4", item.duration, s.inline_max_bytes)
            if clip:
                try:
                    analysis, m, usage = watch_short(ai, clip, item.captions)
                    spend.add(s, m, usage)
                    models.append(m + ("+captions" if item.captions else ""))
                    transcript = str(analysis.get("transcript") or "")
                except AIError as e:
                    log.warning("video tier failed, using long path: %s", e)
                    clip = None
            if not clip:
                analysis, transcript, used = analyze_long(ai, s, item, info, work, spend)
                models.extend(used)

        note, wmodel, usage = write_note(ai, s, item, analysis)
        spend.add(s, wmodel, usage)
        models.append(wmodel)
        topic = library.pick_topic(note.get("topic", ""), s.topics)
        note["topic"] = topic
        if course:
            path = library.lesson_path_in(courses.folder_for(s, cat, course), row["lesson_rel"])
        else:
            path = library.note_path(s.library_dir, topic=topic, subtopic=note.get("subtopic", ""),
                                     published=item.published, title=note.get("title") or item.title,
                                     platform=item.platform)
        meta = {"url": item.url, "file": "" if item.url else item.path.name, "platform": item.platform,
                "creator": item.creator, "published": item.published, "duration": item.duration,
                "title": item.title, "watched_with": models[0], "summary_model": wmodel,
                "course": course or "", "lesson": row["lesson_rel"] if course else ""}
        path = library.write_unique(path, library.render_note(meta=meta, note=note, transcript=transcript))

        cat.update(item_id, status="done", note_path=str(path), models=models, usage=usage, error=None,
                   cost_usd=round(spend.usd, 6), cleanup="pending" if item.downloaded else "keep")
        # keep the downloaded media (deleted only after approval); drop temp files
        for p in work.glob("*"):
            if p != item.path and p.is_file():
                p.unlink(missing_ok=True)
        shutil.rmtree(work / "audio", ignore_errors=True)
        shutil.rmtree(work / "frames", ignore_errors=True)
        if work.exists() and not any(work.iterdir()):
            work.rmdir()
        return Outcome("done", path)
    except Exception as e:  # noqa: BLE001 - record any failure in the catalog
        retry, msg = classify_error(e)
        log.warning("item %s (%s) failed: %s", item_id, target, msg)
        if spend.usd:
            cat.update(item_id, cost_usd=round(spend.usd, 6))
        state = cat.fail(item_id, msg, retry=retry)
        return Outcome(state, None, msg)


def _run_chapter(s: Settings, ai: AIClient, cat: library.Catalog, row, spend: Spend) -> Outcome:
    """One book chapter: the chapter text file written by `book add` becomes a note in books/<Author>/<Title>/."""
    from . import books
    course = row["course"]
    book = cat.course_get(course)
    title, ref, text = books.read_chapter_file(Path(row["source"]))
    if not text.strip():
        raise RuntimeError("chapter file is empty")
    analysis = analyze_text(ai, s, text, spend, "book chapter")
    models = ["text" if "text" in analysis else "text-sections"]
    author = book["author"] or ""
    note, wmodel, usage = write_chapter(ai, s, book=book["title"] or course, author=author, chapter=title,
                                        analysis=analysis)
    spend.add(s, wmodel, usage)
    models.append(wmodel)
    note["topic"] = library.pick_topic(note.get("topic", ""), s.topics)
    path = library.lesson_path_in(courses.folder_for(s, cat, course), row["lesson_rel"])
    meta = {"url": "", "file": Path(book["source_dir"] or "").name, "platform": "book", "creator": author,
            "title": title, "kind": "book", "course": course, "lesson": Path(row["lesson_rel"]).stem,
            "pages": ref, "watched_with": models[0], "summary_model": wmodel}
    # transcript="" : the note holds the summary, never the book's full text
    path = library.write_unique(path, library.render_note(meta=meta, note=note, transcript=""))
    cat.update(row["id"], status="done", note_path=str(path), models=models, usage=usage, error=None,
               cost_usd=round(spend.usd, 6), cleanup="keep")
    return Outcome("done", path)


def process(s: Settings, ai: AIClient, cat: library.Catalog, target: str, *,
            force: bool = False) -> Outcome:
    """Add one item and process it now (used by tests and `add --now`)."""
    ukey = sources.url_key(target) if sources.is_url(target) else None
    item_id, state = cat.enqueue(target, ukey, force=force)
    if item_id is None:
        row = cat.find_done(url_key=ukey) if state == "done" else None
        return Outcome("skipped", Path(row["note_path"]) if row else None,
                       "already done (same URL)" if row else "already in the queue")
    cat.update(item_id, status="running", attempts=1)
    return run_item(s, ai, cat, cat.get(item_id), force=force)
