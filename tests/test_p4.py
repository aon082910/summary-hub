import json
import zipfile
from pathlib import Path

import httpx
import pytest

from summary_hub import books, courses, intake, library, pipeline, runner, skills
from summary_hub.ai import AIClient
from test_p2 import settings
from test_p3 import fake_ai

PARA = "This paragraph explains how to measure twice and cut once, with numbers 12 and 34. " * 30   # ~2.5k chars


def book_ai(calls: list):
    """Book prompts first; everything else answered like the P3 mock."""
    inner = fake_ai(calls).handler

    def handler(req):
        body = json.loads(req.content)
        msg = body["messages"][0]["content"]
        text = msg if isinstance(msg, str) else msg[0]["text"]
        if text.startswith("You turn one book chapter"):
            calls.append("chapter")
            out = {"title": "Chapter note", "tldr": "x", "topic": "Other", "subtopic": "Woodwork", "tags": ["t"],
                   "key_points": ["k"], "steps": ["Measure [ref: c1]"], "on_screen": [], "quotes": [],
                   "chapters": [], "skill_candidate": True}
        elif text.startswith("You are writing the summary page for a book"):
            calls.append("book")
            out = {"title": "Shop Basics", "overview": "Teaches measuring.", "topic": "Other", "tags": ["wood"],
                   "outcomes": ["measure"], "module_summaries": [], "skill_worthy": True,
                   "key_concepts": [{"term": "kerf", "meaning": "cut width"}]}
        else:
            return inner(req)
        return httpx.Response(200, json={"model": "deepseek-flash",
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 100},
                                         "choices": [{"message": {"content": json.dumps(out)}}]})
    return httpx.MockTransport(handler)


# -- builders -----------------------------------------------------------------------

def _xhtml(title: str, body: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head>'
            f"<title>{title}</title><style>p{{x}}</style></head><body>{body}</body></html>")


def make_epub(path: Path, *, nav: bool = True, drm: bool = False, fonts_only: bool = False) -> Path:
    docs = {
        "cover.xhtml": _xhtml("Cover", "<h1>Cover</h1><p>Shop Basics</p>"),
        "c1.xhtml": _xhtml("c1", f"<h1>Measuring</h1><p>{PARA}</p><p>Tom&nbsp;&amp; Jerry</p>"),
        "c1b.xhtml": _xhtml("c1b", f"<p>Continued: {PARA}</p>"),
        "c2.xhtml": _xhtml("c2", f"<h2>Cutting</h2><ul><li>saw</li><li>clamp</li></ul><p>{PARA}</p>"),
        "index.xhtml": _xhtml("Index", f"<h1>Index</h1><p>{PARA}</p>"),
    }
    order = ["cover", "c1", "c1b", "c2", "index"]
    manifest = "".join(f'<item id="{k}" href="text/{k}.xhtml" media-type="application/xhtml+xml"/>' for k in order)
    if nav:
        manifest += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    else:
        manifest += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Shop Basics</dc:title>'
           '<dc:creator>Ann Smith</dc:creator></metadata>'
           f'<manifest>{manifest}</manifest><spine{"" if nav else " toc=\"ncx\""}>'
           + "".join(f'<itemref idref="{k}"/>' for k in order) + "</spine></package>")
    entries = [("text/cover.xhtml", "Cover"), ("text/c1.xhtml", "1. Measuring"),
               ("text/c2.xhtml#start", "2. Cutting"), ("text/index.xhtml", "Index")]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        for k, html in docs.items():
            z.writestr(f"OEBPS/text/{k}", html)
        if nav:
            lis = "".join(f'<li><a href="{h}">{t}</a><ol><li><a href="{h}#s">sub</a></li></ol></li>'
                          for h, t in entries)
            z.writestr("OEBPS/nav.xhtml", _xhtml("toc", f'<nav epub:type="landmarks"><ol><li><a href="x">L</a>'
                                                        f'</li></ol></nav><nav epub:type="toc"><ol>{lis}</ol></nav>'))
        else:
            pts = "".join(f'<navPoint id="n{i}"><navLabel><text>{t}</text></navLabel><content src="{h}"/></navPoint>'
                          for i, (h, t) in enumerate(entries))
            z.writestr("OEBPS/toc.ncx", f'<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/">'
                                        f"<navMap>{pts}</navMap></ncx>")
        if drm or fonts_only:
            target = "OEBPS/fonts/a.ttf" if fonts_only else "OEBPS/text/c1.xhtml"
            z.writestr("META-INF/encryption.xml",
                       '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
                       'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:CipherData>'
                       f'<enc:CipherReference URI="{target}"/></enc:CipherData></enc:EncryptedData></encryption>')
    return path


def make_docx(path: Path) -> Path:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def para(text, style=""):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"
    body = (para("Shop Basics", "Title") + para("Measuring", "Heading1") + para(PARA) + para("Tools", "Heading2")
            + para(PARA) + para("Cutting", "Heading1") + para(PARA))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
        z.writestr("word/styles.xml", f'<w:styles xmlns:w="{w}">'
                   f'<w:style w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
                   f'<w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
                   f'<w:style w:styleId="Title"><w:name w:val="Title"/></w:style></w:styles>')
        z.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="x" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   "<dc:creator>Bob Jones</dc:creator></cp:coreProperties>")
    return path


# -- readers --------------------------------------------------------------------------

def test_html_to_text():
    text, head = books.html_to_text("<html><head><title>x</title></head><body><h1>Big  Title</h1>"
                                    "<p>a&amp;b&nbsp;c</p><script>bad()</script><ul><li>one</li></ul></body></html>")
    assert head == "Big Title"
    assert text.startswith("# Big Title") and "a&b c" in text and "- one" in text and "bad" not in text


@pytest.mark.parametrize("nav", [True, False])
def test_read_epub_chapters(tmp_path, nav):
    book = books.read_book(make_epub(tmp_path / "b.epub", nav=nav))
    assert (book.title, book.author, book.fmt) == ("Shop Basics", "Ann Smith", "epub")
    assert [c.title for c in book.chapters] == ["1. Measuring", "2. Cutting"]      # cover + index dropped
    first = book.chapters[0].text
    assert "Continued:" in first and "Tom & Jerry" in first                          # split file merged in
    assert "- saw" in book.chapters[1].text


def test_split_at_anchors_and_names():
    html = (f'<body><p id="pre">{PARA}</p><h2 id="c1">CHAPTER I</h2><h3>THE SAW</h3><p>{PARA}</p>'
            f'<div><a name="c2"></a><h2>CHAPTER II</h2><p>{PARA}</p></div></body>')
    parts = books._split_at_anchors(html, [("c1", "CHAPTER I"), ("c2", "CHAPTER II")])
    assert [t for t, _ in parts] == [None, "CHAPTER I", "CHAPTER II"]
    assert books._split_at_anchors(html, [("gone", "Whole")])[0][0] == "Whole"
    out = books.clean_chapters([books.Chapter(t, x) for t, x in parts[1:]])
    assert [c.title for c in out] == ["CHAPTER I - THE SAW", "CHAPTER II"]
    assert books._main_title("Carpentry for Boys / In a Simple Language") == "Carpentry for Boys"


def test_epub_drm_refused_but_font_obfuscation_ok(tmp_path):
    with pytest.raises(books.BookError, match="DRM"):
        books.read_book(make_epub(tmp_path / "d.epub", drm=True))
    assert books.read_book(make_epub(tmp_path / "f.epub", fonts_only=True)).chapters


def test_read_docx(tmp_path):
    book = books.read_book(make_docx(tmp_path / "b.docx"))
    assert (book.title, book.author) == ("Shop Basics", "Bob Jones")
    assert [c.title for c in book.chapters] == ["Measuring", "Cutting"]
    assert "## Tools" in book.chapters[0].text


def test_split_pages_outline_chapter_lines_and_blocks():
    pages = [f"page {i} " + "words " * 50 for i in range(30)]
    by_outline = books.split_pages(pages, [("Intro", 2), ("Body", 10), ("Body dup", 10)])
    assert [(c.title, c.ref) for c in by_outline] == [("Front matter", "pages 1-2"), ("Intro", "pages 3-10"),
                                                      ("Body", "pages 11-30")]
    pages[4] = "CHAPTER ONE\nThe start\n" + pages[4]
    pages[15] = "\n Chapter 2: Going on\n" + pages[15]
    by_lines = books.split_pages(pages, [])
    assert [c.title for c in by_lines] == ["Front matter", "CHAPTER ONE", "Chapter 2: Going on"]
    plain = [f"p{i}" for i in range(45)]
    assert [c.ref for c in books.split_pages(plain, [])] == ["pages 1-20", "pages 21-40", "pages 41-45"]


def test_scanned_pdf_refused(tmp_path):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(3):
        w.add_blank_page(612, 792)
    p = tmp_path / "scan.pdf"
    with p.open("wb") as f:
        w.write(f)
    with pytest.raises(books.BookError, match="OCR"):
        books.read_book(p)


def test_read_plain_md_and_txt(tmp_path):
    md = tmp_path / "Shop Notes.md"
    md.write_text(f"intro\n# One\n{PARA}\n# Two\n{PARA}\n", encoding="utf-8")
    assert [c.title for c in books.read_book(md).chapters] == ["One", "Two"]     # short intro merged forward
    txt = tmp_path / "t.txt"
    txt.write_text(f"Chapter 1\n{PARA}\nChapter 2 Saws\n{PARA}\n", encoding="utf-8")
    assert [c.title for c in books.read_book(txt).chapters] == ["Chapter 1", "Chapter 2 Saws"]


def test_clean_chapters_merges_small_and_splits_big():
    chs = [books.Chapter("Copyright", "c" * 3000), books.Chapter("Part I", "Part one"),
           books.Chapter("A", "a " * 2000), books.Chapter("B", "b\n\n" * (books.MAX_CHARS // 2)),
           books.Chapter("Tail", "end")]
    out = books.clean_chapters(chs)
    assert out[0].title == "A" and out[0].text.startswith("Part one")
    assert len(out) >= 4 and [c.title for c in out[1:]] == [f"B (part {i})" for i in range(1, len(out))]
    assert out[-1].text.endswith("end")
    assert all(len(c.text) <= books.MAX_CHARS for c in out)


def test_analyze_text_sections_keep_everything(tmp_path):
    calls: list = []
    s = settings(tmp_path)
    ai = AIClient(s, transport=fake_ai(calls))
    short = pipeline.analyze_text(ai, s, "short text", pipeline.Spend(), "book chapter")
    assert short == {"text": "short text"} and calls == []
    long = "\n\n".join([PARA] * 30)                                                  # ~75k chars
    out = pipeline.analyze_text(ai, s, long, pipeline.Spend(), "book chapter")
    assert "sections" in out and calls.count("section") == len(out["sections"]) >= 3


def test_course_lessons_natural_order(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    for rel in ("10 End.md", "2 Middle.md", "1 Start.md"):
        cat.enqueue(f"/x/{rel}", None, course="C", lesson_rel=rel)
    assert [r["lesson_rel"] for r in cat.course_lessons("C")] == ["1 Start.md", "2 Middle.md", "10 End.md"]


# -- end to end -------------------------------------------------------------------------

def test_book_end_to_end(tmp_path, monkeypatch):
    calls: list = []
    real = runner.AIClient
    monkeypatch.setattr(runner, "AIClient", lambda s: real(s, transport=book_ai(calls)))
    s = settings(tmp_path)
    cat = library.Catalog(s.catalog_path)
    epub = make_epub(tmp_path / "src.epub")
    c = books.add_book(s, cat, epub)
    assert (c["course"], c["chapters"], c["queued"]) == ("Ann Smith - Shop Basics", 2, 2)
    work = next(s.work_dir.glob("book-*"))
    assert sorted(p.name for p in work.iterdir()) == ["01 1. Measuring.md", "02 2. Cutting.md"]

    stats = runner.run(s, workers=2)
    assert (stats.done, stats.failed, stats.courses) == (2, 0, 1)
    folder = s.library_dir / "books" / "Ann Smith" / "Shop Basics"
    note = (folder / "chapters" / "01 1. Measuring.md").read_text(encoding="utf-8")
    assert "book: Ann Smith - Shop Basics" in note and "author: Ann Smith" in note
    assert "## Transcript" not in note and "measure twice" not in note            # no book text in notes
    assert "duration" not in note
    summary = (folder / courses.BOOK_SUMMARY_NAME).read_text(encoding="utf-8")
    assert "*by Ann Smith*" in summary and "## Chapters" in summary and "](<chapters/02 2. Cutting.md>)" in summary
    assert not work.exists()                                                       # temp chapter files removed
    assert epub.exists()                                                           # the book itself is kept
    row = cat.course_get("Ann Smith - Shop Basics")
    assert (row["kind"], row["status"], row["skill_name"]) == ("book", "summarized", "do-x-method")
    assert calls.count("chapter") == 2 and calls.count("book") == 1
    rep = json.loads((skills.drafts_dir(s) / "do-x-method" / "_build.json").read_text(encoding="utf-8"))
    assert rep["source"] == "book: Ann Smith - Shop Basics"
    # the same file again (even renamed) is not redone
    copy = tmp_path / "renamed.epub"
    copy.write_bytes(epub.read_bytes())
    again = books.add_book(s, cat, copy)
    assert again["same_file"] and again["course"] == "Ann Smith - Shop Basics"


def test_failed_check_blocks_approve(tmp_path):
    calls: list = []
    inner = fake_ai(calls).handler

    def handler(req):
        text = json.loads(req.content)["messages"][0]["content"]
        if isinstance(text, str) and text.startswith("Check each numbered step"):
            calls.append("verify-bad")
            return httpx.Response(200, json={"model": "m", "usage": {},
                                             "choices": [{"message": {"content": "sorry, no json"}}]})
        return inner(req)
    s = settings(tmp_path)
    ai = AIClient(s, transport=httpx.MockTransport(handler))
    folder, rep = skills.build(s, ai, source="x", notes="Open it.", refs=[])
    assert rep["check_model"] == "unchecked" and len(rep["unchecked"]) == 4
    assert calls.count("verify-bad") >= 2                                         # tried again
    assert any("never checked" in p for p in skills.check_draft(folder))
    with pytest.raises(ValueError, match="never checked"):
        skills.approve(s, rep["name"], tmp_path / "lib")


def test_inbox_picks_up_books(tmp_path):
    s = settings(tmp_path)
    cat = library.Catalog(s.catalog_path)
    (s.processing_dir / "books").mkdir(parents=True)
    make_epub(s.processing_dir / "books" / "a.epub")
    make_docx(s.processing_dir / "loose.docx")                                    # root level book too
    (s.processing_dir / "books" / "bad.pdf").write_bytes(b"not a pdf")
    res = intake.scan_inbox(cat, s.processing_dir, wait_stable=False, settings=s)
    assert res.queued == 4 and res.ignored == 1
    kinds = {c["name"]: c["kind"] for c in cat.courses()}
    assert kinds == {"Ann Smith - Shop Basics": "book", "Bob Jones - Shop Basics": "book"}
    assert intake.scan_inbox(cat, s.processing_dir, wait_stable=False, settings=s).queued == 0
