"""MCP server (stdio): lets any Claude session search and read the Summary-Hub library.

Run with `summary-hub mcp`. Read-only: it never changes notes, skills or the queue.
Search is keyword search, plus meaning search when an embedding key is set
(OMNIROUTE_API_KEY / AIHUB_API_KEY). Logs go to stderr; stdout is the MCP channel.
"""
from __future__ import annotations

import logging
import re
import sys

from .config import Settings, load_settings
from .search import Index, find_skill, safe_rel, skill_dirs, split_front

INSTRUCTIONS = (
    "Summary-Hub is the user's library of Markdown notes made from videos (Facebook reels, YouTube), "
    "course lessons and book chapters, plus Claude skills built from them. Use search_notes first, then "
    "get_note for the full note. Notes are summaries: cite the note title and its source link when you use one. "
    "Skills: list_skills and get_skill. Drafts are not checked by the user yet; say so if you use one."
)

MAX_NOTE_CHARS = 60000


def _strip_transcript(text: str) -> str:
    return re.sub(r"\n## Transcript\n.*", "\n(Transcript left out; call get_note with include_transcript=true.)\n",
                  text, flags=re.S)


def build(s: Settings | None = None):
    from mcp.server.mcpserver import MCPServer

    s = s or load_settings()
    index = Index(s)
    ai = None
    if any(s.keys.values()):
        from .ai import AIClient
        ai = AIClient(s)
    server = MCPServer(name="summary-hub", instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool()
    def search_notes(query: str, kind: str | None = None, limit: int = 8) -> list[dict]:
        """Search the library. kind: video, course, book or skill (optional). Returns the best
        matching notes with title, path, topics, the matching section and a short snippet."""
        index.update(min_interval=60)
        limit = max(1, min(int(limit), 25))
        kind = kind if kind in ("video", "course", "book", "skill", "other") else None
        return [{"path": h.path, "title": h.title, "kind": h.kind, "topics": h.topics,
                 "section": h.heading, "snippet": h.snippet}
                for h in index.search(query, ai=ai, limit=limit, kind=kind)]

    @server.tool()
    def get_note(path: str, include_transcript: bool = False) -> str:
        """Full text of one note (path as returned by search_notes or browse). The transcript is
        left out unless include_transcript is true."""
        p = safe_rel(s.library_dir, path)
        if p is None or not p.is_file() or p.suffix != ".md":
            return f"No note at '{path}'. Use search_notes or browse to find paths."
        text = p.read_text(encoding="utf-8", errors="replace")
        if not include_transcript:
            text = _strip_transcript(text)
        if len(text) > MAX_NOTE_CHARS:
            text = text[:MAX_NOTE_CHARS] + "\n\n(cut: note is longer)"
        return text

    @server.tool()
    def browse(path: str = "") -> dict:
        """List folders and notes in a library folder. Empty path = top level
        (videos, courses, books, skills)."""
        root = s.library_dir
        p = root if not path.strip("/\\") else safe_rel(root, path)
        if p is None or not p.is_dir():
            return {"error": f"no folder '{path}'"}
        folders, notes = [], []
        for c in sorted(p.iterdir(), key=lambda c: c.name.lower()):
            if c.name.startswith((".", "_work")):
                continue
            rel = c.relative_to(root).as_posix()
            if c.is_dir():
                folders.append(rel)
            elif c.suffix == ".md":
                notes.append(rel)
        return {"path": p.relative_to(root).as_posix() if p != root else "", "folders": folders,
                "notes": notes[:300], "more_notes": max(0, len(notes) - 300)}

    @server.tool()
    def list_skills() -> list[dict]:
        """Skills built by Summary-Hub: name, state (drafts, review or approved) and description."""
        out = []
        for state, d in skill_dirs(s):
            front, _ = split_front((d / "SKILL.md").read_text(encoding="utf-8", errors="replace"))
            out.append({"name": d.name, "state": state, "description": str(front.get("description", ""))[:400]})
        return out

    @server.tool()
    def get_skill(name: str) -> str:
        """SKILL.md of one skill plus the names of its reference files (approved copy first)."""
        found = find_skill(s, name)
        if not found:
            return f"No skill named '{name}'. Use list_skills."
        state, d = found
        text = (d / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        refs = sorted(f.relative_to(d).as_posix() for f in d.rglob("*") if f.is_file() and f.name != "SKILL.md")
        extra = ("\n\nReference files: " + ", ".join(refs)) if refs else ""
        return f"(state: {state})\n\n{text}{extra}"

    return server


MIN_TOKEN = 24


def http_app(s: Settings, server=None):
    """ASGI app for the MCP tools over HTTP at /mcp (stateless, plain JSON answers). The web server
    checks the bearer token before a request gets here. Returns (asgi app, server)."""
    from mcp.server.transport_security import TransportSecuritySettings

    server = server or build(s)
    # The token is the protection; the host-name allow list of the SDK would refuse aon-server.local.
    app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                     transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    return app, server


def run() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    build().run("stdio")
    return 0
