"""Get media: download a URL with yt-dlp, or take a local file."""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

MEDIA_EXT = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus"}
TEXT_EXT = {".md", ".txt", ".html", ".htm"}       # text lessons in courses (PDF comes with books, P4)
CAPTION_EXT = (".srt", ".vtt")


@dataclass
class SourceItem:
    path: Path
    title: str
    url: str = ""
    platform: str = "local"
    creator: str = ""
    published: str = ""          # YYYY-MM-DD
    duration: float = 0.0
    description: str = ""
    captions: str = ""           # plain text from subtitles, when found
    downloaded: bool = False     # True when Summary-Hub made the file (eligible for cleanup)
    extra: dict = field(default_factory=dict)


def is_url(s: str) -> bool:
    return bool(re.match(r"^https?://", s.strip(), re.I))


def url_key(url: str) -> str:
    return hashlib.sha256(url.strip().encode()).hexdigest()[:16]


def file_hash(path: Path, limit: int = 32 * 1024 * 1024) -> str:
    """sha256 of the first 32 MB plus the size: fast and good enough for duplicate checks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(limit))
    h.update(str(path.stat().st_size).encode())
    return h.hexdigest()[:16]


def local_item(path: Path) -> SourceItem:
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    title = re.sub(r"[_]+", " ", path.stem).strip()
    mtime = date.fromtimestamp(path.stat().st_mtime).isoformat()
    captions = ""
    for ext in CAPTION_EXT:   # course downloads often ship "lesson.srt" next to "lesson.mp4"
        for cand in path.parent.glob(f"{glob_escape(path.stem)}*{ext}"):
            captions = vtt_to_text(cand.read_text(encoding="utf-8", errors="replace"))
            if captions:
                break
        if captions:
            break
    return SourceItem(path=path, title=title, platform="local", published=mtime, captions=captions)


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def read_text_lesson(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"&nbsp;", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


_VTT_TAG = re.compile(r"<[^>]+>")
_VTT_TIME = re.compile(r"^\d{2}:\d{2}[:.]\d{2}.*-->")


def vtt_to_text(vtt: str) -> str:
    """Plain text from WebVTT/SRT; drops timing lines and the repeated lines of auto captions."""
    out: list[str] = []
    for line in vtt.splitlines():
        line = line.strip()
        if not line or line == "WEBVTT" or line.isdigit() or _VTT_TIME.match(line):
            continue
        if line.startswith(("Kind:", "Language:", "NOTE")):
            continue
        line = _VTT_TAG.sub("", line).strip()
        if line and (not out or out[-1] != line):
            out.append(line)
    return " ".join(out)


class _YdlLog:
    """Send yt-dlp messages to logging (stdout), never to stderr."""
    _log = __import__("logging").getLogger("yt_dlp")

    def debug(self, msg):
        if not msg.startswith("[debug] "):
            self._log.debug(msg)

    def info(self, msg):
        self._log.debug(msg)

    def warning(self, msg):
        self._log.info(msg)

    def error(self, msg):
        self._log.warning(msg)


def _ydl_opts(work: Path, subtitles: bool = True) -> dict:
    opts = {
        "logger": _YdlLog(),
        "outtmpl": str(work / "media.%(ext)s"),
        "format": "bv*[height<=720]+ba/b[height<=720]/b",
        "merge_output_format": "mp4",
        "writesubtitles": subtitles,
        "writeautomaticsub": subtitles,
        "subtitleslangs": ["en", "en-US", "en-orig", "en.*"],
        "subtitlesformat": "vtt/srt/best",
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 3,
    }
    cookies = os.environ.get("SUMMARY_HUB_COOKIES")          # path to a cookies.txt (Unraid)
    browser = os.environ.get("SUMMARY_HUB_COOKIES_BROWSER")  # e.g. "chrome" (Windows)
    if cookies and Path(cookies).is_file():
        opts["cookiefile"] = cookies
    elif browser:
        opts["cookiesfrombrowser"] = (browser,)
    return opts


def download(url: str, work: Path) -> SourceItem:
    import yt_dlp  # imported here so tests and CLI help start fast

    work.mkdir(parents=True, exist_ok=True)
    try:
        with yt_dlp.YoutubeDL(_ydl_opts(work)) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        if "subtitle" not in str(e).lower():
            raise
        # captions are optional: try again without them (YouTube often rate-limits subtitle files)
        with yt_dlp.YoutubeDL(_ydl_opts(work, subtitles=False)) as ydl:
            info = ydl.extract_info(url, download=True)
    if info.get("_type") == "playlist":
        raise ValueError("playlists are not supported yet; add the videos one by one")

    media = [p for p in work.glob("media.*") if p.suffix.lower() in MEDIA_EXT]
    if not media:
        raise RuntimeError("yt-dlp finished but no media file was found")
    captions = ""
    for sub in sorted(work.glob("media.*.vtt")) + sorted(work.glob("media.*.srt")):
        captions = vtt_to_text(sub.read_text(encoding="utf-8", errors="replace"))
        if captions:
            break

    up = info.get("upload_date") or ""
    published = f"{up[:4]}-{up[4:6]}-{up[6:8]}" if len(up) == 8 else date.today().isoformat()
    extractor = (info.get("extractor_key") or info.get("extractor") or "web").lower()
    platform = extractor.split(":")[0].replace("youtubetab", "youtube")
    return SourceItem(
        path=max(media, key=lambda p: p.stat().st_size),
        title=(info.get("title") or "Untitled").strip(),
        url=url,
        platform=platform,
        creator=info.get("uploader") or info.get("channel") or info.get("creator") or "",
        published=published,
        duration=float(info.get("duration") or 0.0),
        description=(info.get("description") or "")[:2000],
        captions=captions,
        downloaded=True,
        extra={"id": info.get("id"), "extractor": extractor, "webpage_url": info.get("webpage_url")},
    )
