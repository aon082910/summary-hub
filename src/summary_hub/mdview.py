"""Show a note in the web UI as readable Markdown: clickable time links, headings, lists, tables.

Raw HTML in a note is never passed through (markdown-it with html off), links with unsafe schemes are dropped
by markdown-it itself, and relative links to other notes become library links.
"""
from __future__ import annotations

import html
import posixpath
import re
from urllib.parse import quote, unquote

from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": False, "breaks": False}).enable(["table", "strikethrough"])
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_WIKI = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def _split(text: str) -> tuple[str, str, str]:
    """(front matter text, body, transcript text)."""
    front = ""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")      # editors on Windows add a BOM and CRLF
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            front, text = text[3:end].strip(), text[end + 4:].lstrip("\n")
    body, sep, transcript = text.partition("## Transcript")
    if sep:
        transcript = re.sub(r"</?details>|<summary>.*?</summary>", "", transcript, flags=re.S).strip()
    return front, body, transcript


def render(text: str, note_rel: str = "") -> str:
    """HTML for a note. `note_rel` (path inside the library) resolves relative links."""
    front, body, transcript = _split(text)
    body = _WIKI.sub(lambda m: f"**{m.group(2) or m.group(1)}**", body)       # [[wikilinks]]: shown as bold text
    tokens = _md.parse(body)
    folder = posixpath.dirname(note_rel)
    for tok in tokens:
        for ch in tok.children or []:
            if ch.type != "link_open":
                continue
            href = ch.attrGet("href") or ""
            if href.startswith("#"):
                continue
            if _SCHEME.match(href):
                ch.attrSet("target", "_blank")
                ch.attrSet("rel", "noreferrer noopener")
            else:                                          # relative link to another note in the library
                target = posixpath.normpath(posixpath.join(folder, unquote(href.split("#")[0])))
                ch.attrSet("href", "/library?path=" + quote(target))
    out = [f'<div class="md">{_md.renderer.render(tokens, _md.options, {})}</div>']
    if front:
        out.insert(0, f'<details class="front"><summary>Front matter</summary><pre class="note">{html.escape(front)}</pre></details>')
    if transcript:
        out.append(f'<details class="front"><summary>Transcript</summary><pre class="note">{html.escape(transcript)}</pre></details>')
    return "\n".join(out)
