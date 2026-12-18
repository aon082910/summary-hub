"""Ways to fill the queue: link lists, playlists/channels, Facebook exports, the inbox folder."""
from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import sources
from .library import Catalog

log = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s\"'<>,\\]+", re.I)

# Facebook links that point at a video or reel
FB_VIDEO_RE = re.compile(
    r"https?://(?:www\.|m\.|web\.)?(?:facebook\.com/(?:reel/|watch/?\?v=|watch\?v=|[^/\s]+/videos/|"
    r"share/[vr]/|video\.php\?v=|groups/[^/\s]+/permalink/|[^/\s]+/posts/)|fb\.watch/)[^\s\"'<>\\]*",
    re.I)
# other sites yt-dlp handles well; anything else in an export is ignored
OTHER_VIDEO_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch|shorts/)|youtu\.be/|instagram\.com/(?:reel|p)/|"
    r"tiktok\.com/|vimeo\.com/\d)[^\s\"'<>\\]*", re.I)

PLAYLIST_RE = re.compile(r"(youtube\.com/(?:playlist\?|@|channel/|c/|user/)|/videos/?$|/shorts/?$)", re.I)


@dataclass
class AddResult:
    queued: int = 0
    already_done: int = 0
    already_queued: int = 0
    ignored: int = 0

    def add(self, state: str):
        if state == "queued":
            self.queued += 1
        elif state == "done":
            self.already_done += 1
        elif state == "open":
            self.already_queued += 1

    def __str__(self):
        return (f"queued {self.queued}, already done {self.already_done}, "
                f"already queued {self.already_queued}, ignored {self.ignored}")


TRACKING = {"mibextid", "rdid", "s", "fs", "__cft__[0]", "__tn__", "ref", "sfnsn", "si", "fbclid",
            "utm_source", "utm_medium", "utm_campaign", "feature", "pp"}


def clean_url(url: str) -> str:
    """Trim stray punctuation and drop tracking parameters that change per share."""
    url = url.strip().rstrip(").,;]").replace("\\/", "/")
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if k.lower() not in TRACKING])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def enqueue_many(cat: Catalog, items: list[tuple[str, str]], origin: str, force: bool = False) -> AddResult:
    res = AddResult()
    seen: set[str] = set()
    for target, title in items:
        target = clean_url(target) if sources.is_url(target) else target
        if target in seen:
            res.already_queued += 1
            continue
        seen.add(target)
        ukey = sources.url_key(target) if sources.is_url(target) else None
        if not ukey:
            p = Path(target)
            if not p.is_file():
                res.ignored += 1
                log.warning("not a file or URL: %s", target)
                continue
            target = str(p.resolve())
        _, state = cat.enqueue(target, ukey, origin=origin, title_hint=title, force=force)
        res.add(state)
    return res


def read_link_list(text: str) -> list[tuple[str, str]]:
    """One URL or path per line; also finds URLs inside CSV or pasted text."""
    out = []
    for line in text.splitlines():
        line = line.strip().lstrip("ï»¿")
        if not line or line.startswith("#"):
            continue
        urls = URL_RE.findall(line)
        if urls:
            out.extend((u, "") for u in urls)
        else:
            out.append((line.strip('"'), ""))
    return out


# -- playlists and channels ---------------------------------------------------

def is_playlist(url: str) -> bool:
    return bool(PLAYLIST_RE.search(url))


def expand_playlist(url: str, *, limit: int = 50, since: str = "") -> list[tuple[str, str]]:
    """Video URLs from a playlist or channel, newest first as the site lists them.

    since: YYYY-MM-DD. Entries with a known date older than this are dropped; flat
    listings often have no date, and those are kept.
    """
    import yt_dlp

    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True, "playlistend": limit,
            "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = list(_walk_entries(info))
    since_key = since.replace("-", "")
    out = []
    for e in entries[:limit]:
        u = e.get("url") or e.get("webpage_url")
        if not u:
            continue
        if not u.startswith("http") and e.get("ie_key", "").lower().startswith("youtube"):
            u = f"https://www.youtube.com/watch?v={u}"
        date = e.get("upload_date") or ""
        if since_key and date and date < since_key:
            continue
        out.append((u, e.get("title") or ""))
    return out


def _walk_entries(info):
    for e in info.get("entries") or []:
        if not e:
            continue
        if e.get("_type") == "playlist" or (e.get("entries") is not None):
            yield from _walk_entries(e)  # channel tabs (Videos, Shorts) are nested playlists
        else:
            yield e


# -- Facebook "Download your information" export ------------------------------

def _fix_mojibake(s: str) -> str:
    """Facebook JSON exports store UTF-8 bytes as latin-1 escapes ('ÃƒÂ©' for 'Ã©')."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _iter_export_files(path: Path):
    """(name, text) for every .json/.html file in a zip, a folder or one file."""
    if path.is_file() and path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.lower().endswith((".json", ".html")):
                    yield n, io.TextIOWrapper(z.open(n), encoding="utf-8", errors="replace").read()
    elif path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.suffix.lower() in (".json", ".html") and p.is_file():
                yield str(p.relative_to(path)), p.read_text(encoding="utf-8", errors="replace")
    elif path.is_file():
        yield path.name, path.read_text(encoding="utf-8", errors="replace")
    else:
        raise FileNotFoundError(path)


def _walk_json(obj, title=""):
    """Yield (url, title) for every string URL, carrying the nearest 'title' down."""
    if isinstance(obj, dict):
        t = obj.get("title") if isinstance(obj.get("title"), str) else title
        for v in obj.values():
            yield from _walk_json(v, t)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_json(v, title)
    elif isinstance(obj, str):
        for u in URL_RE.findall(obj):
            yield u, title


def parse_facebook_export(path: Path, *, only_saved: bool = True) -> tuple[list[tuple[str, str]], int]:
    """Video links from a Facebook export (zip, folder, or one file).

    only_saved: read only files under saved_items / collections (recommended).
    Returns (links, number of non-video links ignored).
    """
    found: dict[str, str] = {}
    ignored = 0
    for name, text in _iter_export_files(path):
        low = name.lower().replace("\\", "/")
        is_bundle = path.is_dir() or path.suffix.lower() == ".zip"
        if only_saved and is_bundle and not ("saved" in low or "collection" in low):
            continue
        if low.endswith(".json"):
            try:
                pairs = list(_walk_json(json.loads(text)))
            except json.JSONDecodeError:
                pairs = [(u, "") for u in URL_RE.findall(text)]
        else:
            pairs = [(u, "") for u in URL_RE.findall(text)]
        for url, title in pairs:
            url = clean_url(url.replace("&amp;", "&"))
            if FB_VIDEO_RE.match(url) or OTHER_VIDEO_RE.match(url):
                found.setdefault(url, _fix_mojibake(title or ""))
            else:
                ignored += 1
    return list(found.items()), ignored


# -- inbox folder ---------------------------------------------------------------

_last_sizes: dict[str, int] = {}


def scan_inbox(cat: Catalog, inbox: Path, *, wait_stable: bool = True, settings=None) -> AddResult:
    """Queue new media files and link lists dropped in the inbox.

    Skips the _work folder and folders starting with '_' or '.'. Course and book
    folders (P3/P4) are left alone for now. With wait_stable, a file is taken only
    when its size is the same as at the previous scan, so half-copied files wait.
    (Windows keeps the original modified time when copying, so time alone is not enough.)
    """
    res = AddResult()
    if not inbox.is_dir():
        return res
    from . import books
    _scan_courses(cat, inbox, res, wait_stable)
    for p in sorted(inbox.rglob("*")):
        rel = p.relative_to(inbox)
        if any(part.startswith(("_", ".")) for part in rel.parts) or not p.is_file():
            continue
        top = rel.parts[0].lower() if len(rel.parts) > 1 else ""
        if top == "courses":
            continue  # handled by _scan_courses
        suffix = p.suffix.lower()
        is_book = suffix in books.BOOK_EXT or (top == "books" and suffix in books.BOOK_INBOX_EXT)
        if top == "books" and not is_book:
            continue
        st = p.stat()
        if cat.inbox_known(str(p), st.st_size, st.st_mtime):
            continue
        if wait_stable and _last_sizes.get(str(p)) != st.st_size:
            _last_sizes[str(p)] = st.st_size  # check again next scan
            continue
        _last_sizes.pop(str(p), None)
        if is_book:
            _add_book(cat, p, res, settings)
            cat.inbox_mark(str(p), st.st_size, st.st_mtime, None)
        elif suffix in sources.MEDIA_EXT:
            item_id, state = cat.enqueue(str(p.resolve()), None, origin="inbox", title_hint=p.stem)
            res.add(state)
            cat.inbox_mark(str(p), st.st_size, st.st_mtime, item_id)
        elif suffix in (".txt", ".csv", ".url"):
            sub = enqueue_many(cat, read_link_list(p.read_text(encoding="utf-8", errors="replace")), "inbox-list")
            res.queued += sub.queued
            res.already_done += sub.already_done
            res.already_queued += sub.already_queued
            cat.inbox_mark(str(p), st.st_size, st.st_mtime, None)
        else:
            res.ignored += 1
            cat.inbox_mark(str(p), st.st_size, st.st_mtime, None)
    return res


def _add_book(cat: Catalog, path: Path, res: AddResult, settings=None) -> None:
    """EPUB/PDF/DOCX anywhere in the inbox, and MD/TXT inside Processing/books/, become books."""
    from . import books
    from .config import load_settings
    try:
        counts = books.add_book(settings or load_settings(), cat, path)
    except Exception as e:  # noqa: BLE001 - a bad book must not stop the scan
        log.warning("book %s not added: %s", path.name, e)
        res.ignored += 1
        return
    res.queued += counts["queued"]
    res.already_done += counts["done"]
    res.already_queued += counts["open"]


def _scan_courses(cat: Catalog, inbox: Path, res: AddResult, wait_stable: bool) -> None:
    """Each folder in Processing/courses/ is one course. Queued when its file count and size stop changing."""
    from . import courses
    root = next((d for d in inbox.iterdir() if d.is_dir() and d.name.lower() == "courses"), None)
    if root is None:
        return
    for d in sorted(x for x in root.iterdir() if x.is_dir() and not x.name.startswith(("_", "."))):
        files = courses.lesson_files(d)
        sig = (len(files), sum(f.stat().st_size for f in files))
        if not files or cat.inbox_known(str(d), sig[1], float(sig[0])):
            continue
        key = "course:" + str(d)
        if wait_stable and _last_sizes.get(key) != hash(sig):
            _last_sizes[key] = hash(sig)
            continue
        _last_sizes.pop(key, None)
        counts = courses.add_course(cat, d)
        res.queued += counts["queued"]
        res.already_done += counts["done"]
        res.already_queued += counts["open"]
        cat.inbox_mark(str(d), sig[1], float(sig[0]), None)
