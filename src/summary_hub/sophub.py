"""Send a how-to or recipe note to SOP-Hub as a draft guide.

Uses SOP-Hub's own API with a login token Joseph pastes into SUMMARY_HUB_SOPHUB_TOKEN. Summary-Hub never asks
for a password and never prints the token. Nothing is sent unless a command or a button asks for it.
"""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from .config import Settings
from .library import Catalog
from .search import safe_rel, split_front

TYPES = ("howto", "recipe")
_transport: httpx.BaseTransport | None = None      # tests put a fake server here


class SopHubError(RuntimeError):
    pass


def configured(s: Settings) -> str:
    """'' when ready, else what is missing."""
    if not s.sophub_url:
        return "set SUMMARY_HUB_SOPHUB_URL (for example http://aon-server.local:8080)"
    if not s.sophub_token:
        return ("set SUMMARY_HUB_SOPHUB_TOKEN: log in to SOP-Hub in a browser, open the developer tools, "
                "copy the value of localStorage 'sophub_token' into the container setting")
    return ""


def _client(s: Settings) -> httpx.Client:
    return httpx.Client(base_url=s.sophub_url, headers={"Authorization": f"Bearer {s.sophub_token}"},
                        timeout=30, transport=_transport)


def _call(c: httpx.Client, method: str, path: str, **kw) -> dict:
    try:
        r = c.request(method, path, **kw)
    except httpx.HTTPError as e:
        raise SopHubError(f"cannot reach SOP-Hub ({type(e).__name__})") from None
    if r.status_code == 401:
        raise SopHubError("SOP-Hub refused the token (tokens last 30 days): log in again and paste a new "
                          "SUMMARY_HUB_SOPHUB_TOKEN")
    if r.status_code >= 400:
        raise SopHubError(f"SOP-Hub answered {r.status_code} for {method} {path}: {r.text[:150]}")
    try:
        return r.json()
    except ValueError:
        raise SopHubError(f"SOP-Hub sent no JSON for {method} {path}") from None


def workspace_id(c: httpx.Client, wanted: str = "") -> str:
    spaces = _call(c, "GET", "/workspaces").get("workspaces") or []
    if wanted:
        for w in spaces:
            if wanted in (w.get("id"), w.get("name")):
                return w["id"]
        raise SopHubError(f"no SOP-Hub workspace named {wanted!r}")
    if len(spaces) == 1:
        return spaces[0]["id"]
    raise SopHubError("SOP-Hub has " + ("no workspace" if not spaces else
                      f"{len(spaces)} workspaces: set SUMMARY_HUB_SOPHUB_WORKSPACE to one of "
                      + ", ".join(w.get("name", "?") for w in spaces)))


def _section(body: str, *heads: str) -> list[str]:
    m = re.search(rf"^## (?:{'|'.join(heads)})\s*$(.*?)(?=^## |\Z)", body, re.M | re.S)
    if not m:
        return []
    items = []
    for ln in m.group(1).splitlines():
        ln = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*(?:\[[ xX]\]\s*)?", "", ln).strip()
        if ln:
            items.append(ln)
    return items


def parse_note(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    front, body = split_front(text)
    body = body.split("## Transcript")[0]
    tldr = re.search(r"\*\*TL;DR:\*\*\s*(.+)", body)
    return {"title": str(front.get("title") or path.stem), "type": front.get("note_type", ""),
            "source": str(front.get("source") or ""), "tldr": tldr.group(1).strip() if tldr else "",
            "tools": _section(body, "Tools and materials", "Ingredients"),
            "steps": _section(body, "Steps", "Method"), "checklist": _section(body, "Checklist")}


def candidates(s: Settings, cat: Catalog) -> list[dict]:
    """How-to and recipe notes, newest first, with whether they were sent already."""
    sent = {r["note_rel"]: r for r in cat.db.execute("select * from sophub_sent")}
    out = []
    root = s.library_dir
    for p in sorted(root.rglob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        rel = p.relative_to(root).as_posix()
        if rel.split("/")[0] in ("skills", "flashcards", "reports", "digests", "ideas", "merged") or p.name.startswith("_"):
            continue
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:1500]
        except OSError:
            continue
        front, _ = split_front(head)
        if front.get("note_type") in TYPES:
            out.append({"rel": rel, "title": str(front.get("title") or p.stem), "type": front["note_type"],
                        "sent": sent[rel]["sent"] if rel in sent else "", "url": sent[rel]["url"] if rel in sent else ""})
    return out


def send(s: Settings, cat: Catalog, rel: str, *, again: bool = False) -> dict:
    """Create a draft guide for the note. Returns {guide_id, url, steps}."""
    if msg := configured(s):
        raise SopHubError(msg)
    path = safe_rel(s.library_dir, rel)
    if path is None or not path.is_file():
        raise SopHubError(f"not a note in the library: {rel}")
    rel = path.resolve().relative_to(s.library_dir.resolve()).as_posix()
    prior = cat.db.execute("select * from sophub_sent where note_rel=?", (rel,)).fetchone()
    if prior and not again:
        raise SopHubError(f"already sent on {prior['sent'][:10]} ({prior['url']}); send again with --again")
    note = parse_note(path)
    if not note["steps"] and not note["tools"] and not note["checklist"]:
        raise SopHubError("this note has no steps, tools or checklist to turn into a guide")
    steps: list[tuple[str, str]] = []
    if note["tools"]:
        steps.append(("Tools and materials" if note["type"] != "recipe" else "Ingredients",
                      "\n".join(f"- {t}" for t in note["tools"])))
    for i, st in enumerate(note["steps"], 1):
        st = re.sub(r"^\[(\d+:\d\d(?::\d\d)?)\]\(<?[^)]*>?\)\s*", r"\1 ", st)     # keep the time, drop the link
        title = re.split(r"(?<=[.!?])\s", st, maxsplit=1)[0][:90]
        steps.append((f"Step {i}: {title}" if title else f"Step {i}", st))
    if note["checklist"]:
        steps.append(("Check before you finish", "\n".join(f"- [ ] {t}" for t in note["checklist"])))
    desc = note["tldr"] + (f"\n\nSource: {note['source']}" if note["source"].startswith("http") else "")
    with _client(s) as c:
        ws = workspace_id(c, s.sophub_workspace)
        guide = _call(c, "POST", "/guides", json={"workspaceId": ws, "title": note["title"][:200],
                                                   "description": desc[:2000]}).get("guide") or {}
        gid = guide.get("id")
        if not gid:
            raise SopHubError("SOP-Hub did not return the new guide")
        for title, text in steps:
            _call(c, "POST", "/steps", json={"guideId": gid, "title": title[:200], "instruction": text})
    url = f"{s.sophub_url}/guides/{gid}"
    cat.db.execute("insert or replace into sophub_sent(note_rel,guide_id,url,sent) values(?,?,?,?)",
                   (rel, gid, url, Catalog._now()))
    return {"guide_id": gid, "url": url, "steps": len(steps)}
