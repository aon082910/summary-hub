"""Books: EPUB, PDF, DOCX, Markdown and text books are split into chapters.

Each chapter is written as a text file in the work area and queued as one item, the same way a
course lesson is, so parallel workers, retries and the daily budget work for books too. When all
chapters are done, the book summary page is written (see courses.summarize_course).

EPUB and DOCX are read with the standard library (they are zip files of XML/HTML). PDF uses pypdf
(pure Python, so it installs the same way on Windows, Unraid and the Pi).
"""
from __future__ import annotations

import logging
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

from . import library, sources

log = logging.getLogger(__name__)

BOOK_EXT = {".epub", ".pdf", ".docx"}
BOOK_INBOX_EXT = BOOK_EXT | {".md", ".txt"}      # in Processing/books/ plain text books are fine too
MIN_CHARS = 1500          # smaller pieces are merged into the next chapter
MAX_CHARS = 120000        # bigger chapters are cut into parts (one note each)
PDF_BLOCK = 20            # pages per part when a PDF has no outline and no "Chapter N" pages
MIN_PDF_CHARS_PER_PAGE = 120

# front and back matter that makes no useful note
SKIP_TITLE = re.compile(
    r"^\s*(cover|cover page|title page|half title|copyright( page)?|contents|table of contents|toc|"
    r"dedication|epigraph|acknowledge?ments?|about the authors?|about the publisher|also by\b.*|"
    r"other (books|titles) by\b.*|praise for\b.*|index|notes|endnotes|bibliography|references|"
    r"further reading|colophon|imprint|.*project gutenberg.*licen[cs]e.*)\s*$", re.I)
_BARE_CHAPTER = re.compile(r"^(chapter|part|book)\s+[\divxlc]+\.?$", re.I)


class BookError(Exception):
    """A book that cannot be read (DRM, password, scanned). Not retried."""


@dataclass
class Chapter:
    title: str
    text: str
    ref: str = ""            # "pages 12-30" for PDFs


@dataclass
class Book:
    title: str
    author: str
    chapters: list[Chapter] = field(default_factory=list)
    fmt: str = ""


# -- HTML to text --------------------------------------------------------------

class _HtmlText(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "br", "tr", "blockquote", "pre", "figure", "table", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.heading: str | None = None
        self.first_heading = ""
        self._head_buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.heading = tag
            self._head_buf = []
            self.out.append("\n\n" + "#" * min(int(tag[1]), 3) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag == self.heading:
            if not self.first_heading:
                self.first_heading = " ".join("".join(self._head_buf).split())
            self.heading = None
            self.out.append("\n\n")
        elif tag in self.BLOCK or tag == "li":
            self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        self.out.append(data)
        if self.heading:
            self._head_buf.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    """(plain text with '#' headings, first heading)."""
    p = _HtmlText()
    p.feed(html)
    p.close()
    return tidy("".join(p.out)), p.first_heading


def tidy(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.replace("\r", "").split("\n")]
    lines = [ln for ln in lines if not re.fullmatch(r"#+", ln)]     # empty headings
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# -- EPUB ------------------------------------------------------------------------

class _NavParser(HTMLParser):
    """Anchors of the EPUB 3 nav toc as (depth, href, text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_toc = False
        self.depth = 0
        self.href: str | None = None
        self.buf: list[str] = []
        self.items: list[tuple[int, str, str]] = []
        self._nav_depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            self._nav_depth += 1
            kind = a.get("epub:type", "") or a.get("type", "") or a.get("role", "")
            if "toc" in kind or (not self.items and not self.in_toc and "landmarks" not in kind
                                 and "page-list" not in kind):
                self.in_toc = True
        elif self.in_toc and tag == "ol":
            self.depth += 1
        elif self.in_toc and tag == "a":
            self.href, self.buf = a.get("href", ""), []

    def handle_endtag(self, tag):
        if tag == "nav" and self.in_toc:
            self.in_toc = False
        elif self.in_toc and tag == "ol":
            self.depth -= 1
        elif self.in_toc and tag == "a" and self.href is not None:
            self.items.append((self.depth, self.href, " ".join("".join(self.buf).split())))
            self.href = None

    def handle_data(self, data):
        if self.href is not None:
            self.buf.append(data)


def _top_entries(items: list[tuple[int, str, str]]) -> list[tuple[str, str]]:
    """Top-level toc entries; one level deeper when the top level is only a few parts."""
    if not items:
        return []
    top = min(d for d, _, _ in items)
    level = [(h, t) for d, h, t in items if d == top]
    if len(level) < 3:
        level = [(h, t) for d, h, t in items if d <= top + 1]
    return level


def _ncx_entries(xml: bytes) -> list[tuple[str, str]]:
    root = ET.fromstring(xml)
    nav_map = root.find("{*}navMap")
    if nav_map is None:
        return []
    items: list[tuple[int, str, str]] = []

    def walk(node, depth):
        for np_ in node.findall("{*}navPoint"):
            label = np_.find("{*}navLabel/{*}text")
            content = np_.find("{*}content")
            if content is not None:
                items.append((depth, content.get("src", ""), " ".join((label.text or "").split())
                              if label is not None else ""))
            walk(np_, depth + 1)

    walk(nav_map, 1)
    return _top_entries(items)


def _drm_protected(z: zipfile.ZipFile) -> bool:
    """encryption.xml is also used for font obfuscation; DRM means text files are encrypted."""
    try:
        root = ET.fromstring(z.read("META-INF/encryption.xml"))
    except KeyError:
        return False
    for ref in root.iter():
        if ref.tag.endswith("CipherReference"):
            uri = ref.get("URI", "").lower()
            if uri.endswith((".html", ".xhtml", ".htm", ".xml")):
                return True
    return False


def read_epub(path: Path) -> Book:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise BookError(f"not a valid EPUB file: {e}") from e
    with z:
        if _drm_protected(z):
            raise BookError("EPUB is DRM protected; Summary-Hub cannot read it")
        container = ET.fromstring(z.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None:
            raise BookError("EPUB has no package file")
        opf_path = rootfile.get("full-path", "")
        base = posixpath.dirname(opf_path)
        opf = ET.fromstring(z.read(opf_path))

        def full(href: str) -> str:
            href = unescape(href.split("#")[0])
            return posixpath.normpath(posixpath.join(base, href)) if base else posixpath.normpath(href)

        meta = opf.find("{*}metadata")
        title = author = ""
        if meta is not None:
            t, c = meta.find("{*}title"), meta.find("{*}creator")
            title = " ".join((t.text or "").split()) if t is not None else ""
            author = " ".join((c.text or "").split()) if c is not None else ""
        manifest = {}
        for it in opf.iterfind("{*}manifest/{*}item"):
            manifest[it.get("id")] = (it.get("href", ""), it.get("media-type", ""), it.get("properties", ""))
        spine = opf.find("{*}spine")
        idrefs = [i.get("idref") for i in spine.iterfind("{*}itemref")] if spine is not None else []

        def resolve(rel_dir: str, entries: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
            out = []
            for h, t in entries:
                if not h:
                    continue
                path, _, frag = unescape(h).partition("#")
                out.append((posixpath.normpath(posixpath.join(rel_dir, path)), frag, t))
            return out

        entries: list[tuple[str, str, str]] = []          # (document, anchor id, title) in book order
        nav = next((v for v in manifest.values() if "nav" in v[2].split()), None)
        if nav:
            np_ = _NavParser()
            np_.feed(z.read(full(nav[0])).decode("utf-8", "replace"))
            entries = resolve(posixpath.dirname(full(nav[0])), _top_entries(np_.items))
        if not entries and spine is not None and spine.get("toc") in manifest:
            ncx_href = full(manifest[spine.get("toc")][0])
            entries = resolve(posixpath.dirname(ncx_href), _ncx_entries(z.read(ncx_href)))
        toc: dict[str, list[tuple[str, str]]] = {}         # document -> [(anchor, title)]
        for doc, frag, t in entries:
            if (frag, t) not in toc.setdefault(doc, []):
                toc[doc].append((frag, t))

        chapters: list[Chapter] = []
        for idref in idrefs:
            if idref not in manifest:
                continue
            href, mtype, _ = manifest[idref]
            if "html" not in mtype:
                continue
            doc = full(href)
            try:
                html = z.read(doc).decode("utf-8", "replace")
            except KeyError:
                continue
            if not toc:                      # no table of contents: one piece per file
                text, head = html_to_text(html)
                chapters.append(Chapter(head or "Front matter", text))
                continue
            for title_, text in _split_at_anchors(html, toc.get(doc, [])):
                if title_ is None and chapters:
                    chapters[-1].text = (chapters[-1].text + "\n\n" + text).strip()
                else:
                    chapters.append(Chapter(title_ or html_to_text(html)[1] or "Front matter", text))
    return Book(title=_main_title(title), author=author, chapters=chapters, fmt="epub")


def _main_title(title: str) -> str:
    """'Carpentry for Boys / In a Simple Language, ...' -> 'Carpentry for Boys' (subtitles make long folders)."""
    return re.split(r"\s+/\s+|\s*;\s+", title, maxsplit=1)[0].strip() or title


def _split_at_anchors(html: str, marks: list[tuple[str, str]]) -> list[tuple[str | None, str]]:
    """Cut one HTML file where table-of-contents entries point into it.

    Returns [(title or None, text)]; None means "continues the previous chapter".
    """
    if not marks:
        return [(None, html_to_text(html)[0])]
    cuts: list[tuple[int, str]] = []
    head_title = None
    for frag, t in marks:
        if not frag:
            head_title = head_title or t
            continue
        m = re.search(r"""\b(?:id|name)\s*=\s*["']%s["']""" % re.escape(frag), html)
        if not m:                       # anchor not in the file: the entry starts at the top of the file
            head_title = head_title or t
            continue
        start = html.rfind("<", 0, m.start())
        if start >= 0 and all(c != start for c, _ in cuts):
            cuts.append((start, t))
    cuts.sort()
    out: list[tuple[str | None, str]] = []
    pos = 0
    first_title = head_title
    for start, t in cuts:
        piece = html_to_text(html[pos:start])[0]
        if piece:
            out.append((first_title, piece))
        elif first_title and not out:
            pass                                    # empty lead-in: the title moves to the first cut
        pos, first_title = start, t
    out.append((first_title, html_to_text(html[pos:])[0]))
    return [(t, x) for t, x in out if x]


# -- PDF -------------------------------------------------------------------------

_CHAPTER_LINE = re.compile(
    r"^(chapter|part|book|section)\s+([0-9]{1,3}|[ivxlc]{1,7}|one|two|three|four|five|six|seven|eight|nine|"
    r"ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\b.{0,80}$", re.I)


def split_pages(pages: list[str], outline: list[tuple[str, int]]) -> list[Chapter]:
    """Cut page texts into chapters: by the PDF outline, else by "Chapter N" pages, else fixed blocks."""
    n = len(pages)
    starts = sorted(((p, t) for t, p in outline if 0 <= p < n), key=lambda x: x[0])   # stable: first entry wins
    dedup: list[tuple[int, str]] = []
    for p, t in starts:
        if dedup and dedup[-1][0] == p:
            continue
        dedup.append((p, t))
    if len(dedup) < 2:
        dedup = []
        for i, text in enumerate(pages):
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:3]
            hit = next((ln for ln in lines if _CHAPTER_LINE.match(ln)), None)
            if hit:
                dedup.append((i, hit))
        if len(dedup) < 2:
            dedup = [(i, "") for i in range(0, n, PDF_BLOCK)]
    out: list[Chapter] = []
    if dedup and dedup[0][0] > 0:
        dedup.insert(0, (0, "Front matter"))
    for k, (p, t) in enumerate(dedup):
        end = dedup[k + 1][0] if k + 1 < len(dedup) else n
        if end <= p:
            continue
        ref = f"pages {p + 1}-{end}" if end - p > 1 else f"page {p + 1}"
        text = tidy("\n\n".join(pages[p:end]))
        out.append(Chapter(t or ref.capitalize(), text, ref))
    return out


def _pdf_outline(reader) -> list[tuple[str, int]]:
    out = []
    try:
        items = reader.outline
    except Exception:  # noqa: BLE001 - broken outlines are common
        return out
    for it in items:
        if isinstance(it, list):          # children of the previous entry
            continue
        try:
            out.append((str(it.title).strip(), reader.get_destination_page_number(it)))
        except Exception:  # noqa: BLE001
            continue
    return out


def _junk_title(t: str) -> bool:
    t = t.strip().lower()
    return (not t or t.startswith(("microsoft word", "untitled")) or t.endswith((".doc", ".docx", ".pdf", ".indd"))
            or len(t) < 3)


def read_pdf(path: Path) -> Book:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(str(path))
    except PdfReadError as e:
        raise BookError(f"not a readable PDF: {e}") from e
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception:  # noqa: BLE001
            ok = 0
        if not ok:
            raise BookError("PDF is password protected")
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one bad page should not stop the book
            pages.append("")
    if not pages or sum(len(p.strip()) for p in pages) < MIN_PDF_CHARS_PER_PAGE * len(pages) * 0.5:
        raise BookError("PDF has almost no text (a scanned book?); OCR is not supported yet")
    meta = reader.metadata or {}
    title = str(meta.get("/Title") or "").strip()
    author = str(meta.get("/Author") or "").strip()
    return Book(title="" if _junk_title(title) else title, author=author,
                chapters=split_pages(pages, _pdf_outline(reader)), fmt="pdf")


# -- DOCX ------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_docx(path: Path) -> Book:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise BookError(f"not a valid DOCX file (password protected?): {e}") from e
    with z:
        doc = ET.fromstring(z.read("word/document.xml"))
        names = {}
        if "word/styles.xml" in z.namelist():
            for st in ET.fromstring(z.read("word/styles.xml")).iter(_W + "style"):
                nm = st.find(_W + "name")
                names[st.get(_W + "styleId")] = (nm.get(_W + "val") if nm is not None else "") or ""
        title = author = ""
        if "docProps/core.xml" in z.namelist():
            core = ET.fromstring(z.read("docProps/core.xml"))
            t, c = core.find("{*}title"), core.find("{*}creator")
            title = (t.text or "").strip() if t is not None else ""
            author = (c.text or "").strip() if c is not None else ""
    paras: list[tuple[int, str]] = []       # (heading level or 0, text)
    for p in doc.iter(_W + "p"):
        text = "".join(t.text or "" for t in p.iter(_W + "t")).strip()
        if not text:
            continue
        ps = p.find(f"{_W}pPr/{_W}pStyle")
        sid = ps.get(_W + "val") if ps is not None else ""
        name = (names.get(sid) or sid or "").lower().replace(" ", "")
        m = re.fullmatch(r"heading([1-3])", name)
        if name == "title" and not title:
            title = text
            continue
        paras.append((int(m.group(1)) if m else 0, text))
    level = next((lv for lv in (1, 2) if sum(1 for h, _ in paras if h == lv) >= 2), 0)
    chapters: list[Chapter] = []
    for h, text in paras:
        if level and h == level:
            chapters.append(Chapter(text, ""))
        else:
            if not chapters:
                chapters.append(Chapter("Front matter", ""))
            line = ("#" * h + " " + text) if h else text
            chapters[-1].text += line + "\n\n"
    for c in chapters:
        c.text = c.text.strip()
    return Book(title=title, author=author, chapters=chapters, fmt="docx")


# -- Markdown and text -----------------------------------------------------------

def read_plain(path: Path) -> Book:
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r", "")
    lines = text.split("\n")
    if path.suffix.lower() == ".md":
        level = next((lv for lv in (1, 2) if sum(1 for ln in lines if re.match(rf"^#{{{lv}}}\s+\S", ln)) >= 2), 0)
        is_head = (lambda ln: re.match(rf"^#{{{level}}}\s+\S", ln)) if level else (lambda ln: False)
        title_of = lambda ln: ln.lstrip("#").strip()  # noqa: E731
    else:
        is_head = lambda ln: bool(_CHAPTER_LINE.match(ln.strip()))  # noqa: E731
        title_of = lambda ln: ln.strip()  # noqa: E731
    chapters: list[Chapter] = []
    for ln in lines:
        if is_head(ln):
            chapters.append(Chapter(title_of(ln), ""))
        else:
            if not chapters:
                chapters.append(Chapter("Front matter", ""))
            chapters[-1].text += ln + "\n"
    for c in chapters:
        c.text = tidy(c.text)
    return Book(title="", author="", chapters=chapters, fmt=path.suffix.lower().lstrip("."))


# -- common ----------------------------------------------------------------------

def _split_big(ch: Chapter) -> list[Chapter]:
    if len(ch.text) <= MAX_CHARS:
        return [ch]
    paras = ch.text.split("\n\n")
    parts, cur = [], ""
    target = MAX_CHARS // 2
    for p in paras:
        if cur and len(cur) + len(p) > target:
            parts.append(cur)
            cur = ""
        cur += p + "\n\n"
    if cur.strip():
        parts.append(cur)
    return [Chapter(f"{ch.title} (part {i})", t.strip(), ch.ref) for i, t in enumerate(parts, 1)]


def _name_bare_chapter(c: Chapter) -> Chapter:
    """'CHAPTER IV' -> 'CHAPTER IV - How to Use the Plane' when the next heading names it."""
    if not _BARE_CHAPTER.match(c.title.strip()):
        return c
    for ln in [x.strip() for x in c.text.split("\n") if x.strip()][:4]:
        name = ln.lstrip("#").strip()
        if ln.startswith("#") and name and name.lower() != c.title.strip().lower() and len(name) <= 80:
            return Chapter(f"{c.title.strip()} - {name}", c.text, c.ref)
    return c


def clean_chapters(chapters: list[Chapter]) -> list[Chapter]:
    """Drop front/back matter, merge tiny pieces into the next chapter, cut huge ones."""
    kept = [_name_bare_chapter(c) for c in chapters if c.text.strip() and not SKIP_TITLE.match(c.title or "")]
    merged: list[Chapter] = []
    carry: Chapter | None = None
    for c in kept:
        if carry:
            # a short piece (part title page, epigraph) belongs to the chapter after it
            c = Chapter(c.title if len(carry.text) < 400 or carry.title.lower() == "front matter" else carry.title,
                        carry.text + "\n\n" + c.text, carry.ref or c.ref)
            carry = None
        if len(c.text) < MIN_CHARS:
            carry = c
            continue
        merged.append(c)
    if carry:
        if merged:
            merged[-1].text += "\n\n" + carry.text
        else:
            merged.append(carry)
    out: list[Chapter] = []
    for c in merged:
        out += _split_big(c)
    return out


def read_book(path: Path) -> Book:
    suffix = path.suffix.lower()
    if suffix == ".epub":
        book = read_epub(path)
    elif suffix == ".pdf":
        book = read_pdf(path)
    elif suffix == ".docx":
        book = read_docx(path)
    elif suffix in (".md", ".txt"):
        book = read_plain(path)
    else:
        raise BookError(f"not a book format Summary-Hub reads: {suffix} (use EPUB, PDF, DOCX, MD or TXT)")
    book.chapters = clean_chapters(book.chapters)
    if not book.chapters:
        raise BookError("no readable text found in the book")
    return book


def book_names(book: Book, path: Path, title: str | None = None, author: str | None = None) -> tuple[str, str]:
    t = (title or book.title or re.sub(r"[_]+", " ", path.stem)).strip()
    a = (author or book.author or "Unknown Author").strip()
    return t, a


def add_book(s, cat: library.Catalog, path: Path, *, title: str | None = None, author: str | None = None,
             force: bool = False) -> dict:
    """Split a book into chapter files and queue them. Returns counts (like add_course)."""
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    fhash = sources.file_hash(path)
    if not force and (old := cat.book_by_hash(fhash)):
        lessons = cat.course_lessons(old["name"])
        return {"course": old["name"], "chapters": len(lessons), "queued": 0, "done": len(lessons), "open": 0,
                "same_file": True}
    book = read_book(path)
    t, a = book_names(book, path, title, author)
    name = library.safe_name(t if a == "Unknown Author" else f"{a} - {t}", 100)
    other = cat.course_get(name)
    if other and (other["kind"] or "course") != "book":
        name = library.safe_name(name + " (book)", 110)
    lib_rel = f"books/{library.safe_name(a, 60)}/{library.safe_name(t, 80)}"
    work = s.work_dir / f"book-{fhash}"
    work.mkdir(parents=True, exist_ok=True)
    width = 3 if len(book.chapters) > 99 else 2
    cat.course_upsert(name, str(path), kind="book", lib_rel=lib_rel, author=a, title=t, file_hash=fhash)
    counts = {"course": name, "chapters": len(book.chapters), "queued": 0, "done": 0, "open": 0,
              "format": book.fmt}
    for i, ch in enumerate(book.chapters, 1):
        stem = f"{i:0{width}d} {library.safe_name(ch.title, 80)}"
        f = work / f"{stem}.md"
        head = f"# {ch.title}\n" + (f"Source: {ch.ref}\n" if ch.ref else "") + "\n"
        f.write_text(head + ch.text + "\n", encoding="utf-8", newline="\n")
        _, state = cat.enqueue(str(f), None, origin="book", title_hint=ch.title, force=force,
                               course=name, lesson_rel=f"chapters/{stem}.md")
        counts[state] += 1
    return counts


def read_chapter_file(path: Path) -> tuple[str, str, str]:
    """(chapter title, page reference, text) from a chapter file written by add_book."""
    text = path.read_text(encoding="utf-8", errors="replace")
    title, ref = path.stem, ""
    lines = text.split("\n")
    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        lines = lines[1:]
    if lines and lines[0].startswith("Source: "):
        ref = lines[0][8:].strip()
        lines = lines[1:]
    return title, ref, "\n".join(lines).strip()
