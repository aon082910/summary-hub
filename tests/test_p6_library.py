"""P6 group 1: note index and search, ask, MCP tools, Obsidian sync, web search."""
import asyncio
import hashlib
import os
import re

import numpy as np
import pytest

from summary_hub import obsidian, search, web
from summary_hub.ai import AIResult
from summary_hub.library import Catalog
from test_p2 import settings
from test_p5 import claim, client

DRYWALL = """---
title: How to Patch Drywall Holes
source: https://youtu.be/abc
topics:
- Home Repair
- Drywall
tags:
- drywall
- spackle
---
# How to Patch Drywall Holes

**TL;DR:** Small holes take spackle, big holes need a patch.

## Key points
- Use lightweight spackle for nail holes.
- A mesh patch covers holes up to 6 inches.

## Transcript
<details><summary>Show transcript</summary>

today we fix a hole in the wall with joint compound and a mesh patch

</details>
"""

RICE = """---
title: Crispy Rice Salad
topics: [Cooking, Rice Salad]
tags: [rice, salad]
---
# Crispy Rice Salad

## Key points
- Fry leftover rice until crisp.
- Dress with lime and curry paste.
"""


def lib(tmp_path):
    s = settings(tmp_path)
    (s.library_dir / "videos/Home Repair/Drywall").mkdir(parents=True)
    (s.library_dir / "videos/Cooking/Rice").mkdir(parents=True)
    (s.library_dir / "videos/Home Repair/Drywall/2021 Patch Drywall (youtube).md").write_text(DRYWALL, encoding="utf-8")
    (s.library_dir / "videos/Cooking/Rice/2026 Crispy Rice Salad (facebook).md").write_text(RICE, encoding="utf-8")
    return s


WORDS = ["drywall", "wall", "hole", "patch", "spackle", "compound", "rice", "salad", "lime", "crisp", "fix", "repair"]


class FakeAI:
    """Bag-of-words embedder and an echoing chat model."""

    def __init__(self, model="fake-embed"):
        self.model, self.embed_calls, self.chats = model, 0, []

    def embed(self, texts, *, tier="embed", model=None):
        if model and model != self.model:
            raise RuntimeError("wrong model")
        self.embed_calls += 1
        out = []
        for t in texts:
            low = t.lower()
            v = [float(low.count(w)) for w in WORDS]
            if "fix" in low or "repair" in low:        # "repair" means the same as "patch" for this fake
                v[WORDS.index("patch")] += 1
            out.append(v)
        return out, self.model

    def chat(self, tier, messages, **kw):
        self.chats.append(messages)
        return AIResult(text="Use a mesh patch [1].", model="deepseek/deepseek-flash",
                        usage={"prompt_tokens": 1000, "completion_tokens": 100})


# -- parsing and chunks -------------------------------------------------------------

def test_chunk_note_splits_headings_and_drops_details_tags():
    front, body = search.split_front(DRYWALL)
    assert front["title"] == "How to Patch Drywall Holes"
    parts = search.chunk_note(body)
    heads = [h for h, _ in parts]
    assert heads[0] == "" and "Key points" in heads and "Transcript" in heads
    assert not any("<details>" in t or "<summary>" in t for _, t in parts)
    long = "## A\n\n" + ("word " * 1000)
    pieces = search.chunk_note(long)
    assert len(pieces) >= 3 and all(len(t) <= search.CHUNK_CHARS for _, t in pieces)


def test_safe_rel_refuses_escape(tmp_path):
    for bad in ("../x.md", "..\\x.md", "C:/Windows/win.ini", "a/../../x", ""):
        assert search.safe_rel(tmp_path, bad) is None, bad
    assert search.safe_rel(tmp_path, "videos/a.md") == (tmp_path / "videos/a.md").resolve()
    # a leading slash stays inside the root
    assert search.safe_rel(tmp_path, "/etc/passwd") == (tmp_path / "etc/passwd").resolve()


# -- index ----------------------------------------------------------------------

def test_index_add_change_remove_and_keyword_search(tmp_path):
    s = lib(tmp_path)
    idx = search.Index(s)
    st = idx.update()
    assert st["added"] == 2 and st["notes"] == 2
    hits = idx.search("spackle nail holes")
    assert hits and hits[0].title == "How to Patch Drywall Holes" and hits[0].kind == "video"
    assert "**" in hits[0].snippet
    assert idx.search("lime", kind="book") == []
    assert idx.update()["added"] == 0                           # nothing changed
    note = s.library_dir / "videos/Cooking/Rice/2026 Crispy Rice Salad (facebook).md"
    note.write_text(RICE.replace("lime", "lemon zest"), encoding="utf-8")
    os.utime(note, (1, 1))
    assert idx.update()["changed"] == 1
    assert not idx.search("lime") and idx.search("zest")[0].title == "Crispy Rice Salad"
    note.unlink()
    assert idx.update()["removed"] == 1 and idx.counts()["notes"] == 1
    assert idx.search("rice") == []
    # work folders are never indexed
    (s.library_dir / "_work").mkdir()
    (s.library_dir / "_work/x.md").write_text("# rice", encoding="utf-8")
    assert idx.update()["added"] == 0


def test_meaning_search_and_vectors_never_mix(tmp_path):
    s = lib(tmp_path)
    idx = search.Index(s)
    ai = FakeAI()
    st = idx.update(ai)
    assert st["embedded"] == idx.counts()["chunks"] and idx.counts()["model"] == "fake-embed"
    # "fix wall damage": no keyword hit on "damage", the fake embedder maps fix -> patch
    hits = idx.search("fix wall", ai=ai)
    assert hits[0].title == "How to Patch Drywall Holes"
    # a different embed model is not used for this index
    other = FakeAI("other-model")
    assert idx._semantic("fix wall", other, 10) == []
    # new notes are embedded with the index's model only
    (s.library_dir / "videos/Home Repair/Drywall/new.md").write_text("# Wall repair\n\nfix a hole", encoding="utf-8")
    assert idx.update(other)["embed_error"]
    assert idx.update(ai)["embedded"] >= 1
    idx.clear_vectors()
    assert idx.counts()["embedded"] == 0 and idx.counts()["model"] == "none"


def test_ask_cites_sources_and_counts_spend(tmp_path):
    s = lib(tmp_path)
    idx = search.Index(s)
    ai = FakeAI()
    idx.update(ai)
    cat = Catalog(s.catalog_path)
    res = search.ask(idx, ai, "how do I patch a big hole in drywall?", catalog=cat)
    assert res["answer"] == "Use a mesh patch [1]."
    assert res["sources"][0]["title"] == "How to Patch Drywall Holes"
    user_msg = ai.chats[0][1]["content"]
    assert user_msg.startswith("Question:") and "[1] How to Patch Drywall Holes" in user_msg
    assert res["usd"] > 0 and cat.spent_today() == pytest.approx(res["usd"])
    nothing = search.ask(idx, ai, "zzqx", catalog=cat)
    assert nothing["sources"] == [] and len(ai.chats) == 1   # no AI call when nothing matches


# -- MCP --------------------------------------------------------------------------

def _call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    blocks = res[0] if isinstance(res, tuple) else getattr(res, "content", res)
    text = "\n".join(getattr(b, "text", "") for b in blocks)
    return text


def test_mcp_tools(tmp_path):
    pytest.importorskip("mcp")
    from summary_hub import mcp_server
    s = lib(tmp_path)
    d = s.library_dir / "skills/_drafts/drywall-basics"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: drywall-basics\ndescription: Patch drywall.\n---\n# Drywall\n", encoding="utf-8")
    (d / "references").mkdir()
    (d / "references/holes.md").write_text("x", encoding="utf-8")
    s.keys = {k: "" for k in s.keys}                     # no key: keyword search only
    server = mcp_server.build(s)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"search_notes", "get_note", "browse", "list_skills", "get_skill"} <= names
    found = _call(server, "search_notes", {"query": "spackle"})
    assert "How to Patch Drywall Holes" in found
    path = "videos/Home Repair/Drywall/2021 Patch Drywall (youtube).md"
    note = _call(server, "get_note", {"path": path})
    assert "mesh patch" in note and "joint compound" not in note and "Transcript left out" in note
    assert "joint compound" in _call(server, "get_note", {"path": path, "include_transcript": True})
    assert "No note" in _call(server, "get_note", {"path": "../../secret.md"})
    top = _call(server, "browse", {})
    assert "videos" in top and "skills" in top
    assert "No folder" in _call(server, "browse", {"path": "../"}) or "no folder" in _call(server, "browse", {"path": "../"})
    assert "drywall-basics" in _call(server, "list_skills", {})
    sk = _call(server, "get_skill", {"name": "drywall-basics"})
    assert "state: drafts" in sk and "references/holes.md" in sk
    assert "No skill" in _call(server, "get_skill", {"name": "../etc"})


# -- Obsidian ---------------------------------------------------------------------

def test_obsidian_sync_keeps_vault_edits_and_deletions(tmp_path):
    s = lib(tmp_path)
    s.obsidian_dir = tmp_path / "vault" / "Summary-Hub"
    cat = Catalog(s.catalog_path)
    with pytest.raises(ValueError):
        obsidian.include(s, cat, "../outside")
    obsidian.include(s, cat, "videos/Home Repair")
    assert obsidian.is_included(cat, "videos/Home Repair/Drywall/2021 Patch Drywall (youtube).md")
    assert not obsidian.is_included(cat, "videos/Cooking")
    dry = obsidian.sync(s, cat, dry_run=True)
    assert len(dry["copied"]) == 1 and not s.obsidian_dir.exists()
    rep = obsidian.sync(s, cat)
    rel = rep["copied"][0]
    dst = s.obsidian_dir / rel
    assert dst.read_text(encoding="utf-8") == DRYWALL
    assert obsidian.sync(s, cat)["unchanged"] == [rel]
    # library note changed, vault copy untouched: updated
    src = s.library_dir / rel
    src.write_text(DRYWALL + "\nmore", encoding="utf-8")
    assert obsidian.sync(s, cat)["updated"] == [rel]
    # edited in the vault: kept, even when the library changes again
    dst.write_text("my own notes", encoding="utf-8")
    src.write_text(DRYWALL + "\nmore again", encoding="utf-8")
    assert obsidian.sync(s, cat)["edited_in_vault"] == [rel] and dst.read_text(encoding="utf-8") == "my own notes"
    # deleted in the vault: not copied back until asked
    dst.unlink()
    assert obsidian.sync(s, cat)["deleted_in_vault"] == [rel] and not dst.exists()
    obsidian.forget_deleted(cat, rel)
    assert obsidian.sync(s, cat)["copied"] == [rel]
    # a vault file we did not write is never overwritten
    obsidian.include(s, cat, "videos/Cooking/Rice/2026 Crispy Rice Salad (facebook).md")
    other = s.obsidian_dir / "videos/Cooking/Rice/2026 Crispy Rice Salad (facebook).md"
    other.parent.mkdir(parents=True)
    other.write_text("hand written", encoding="utf-8")
    assert obsidian.sync(s, cat)["not_ours"] == ["videos/Cooking/Rice/2026 Crispy Rice Salad (facebook).md"]
    assert obsidian.exclude(cat, "videos/Home Repair") and not obsidian.exclude(cat, "videos/Home Repair")


def test_obsidian_needs_a_vault_folder(tmp_path):
    s = lib(tmp_path)
    with pytest.raises(ValueError, match="SUMMARY_HUB_OBSIDIAN_DIR"):
        obsidian.sync(s, Catalog(s.catalog_path))


# -- web ----------------------------------------------------------------------------

def test_web_search_ask_and_obsidian_button(tmp_path):
    s = lib(tmp_path)
    s.obsidian_dir = tmp_path / "vault"
    app = web.create_app(s, start_worker=False)
    ai = FakeAI()
    app.state.control._ai, app.state.control._ai_made = ai, True
    c = claim(app)
    assert c.get("/search?q=x").status_code == 200
    r = c.get("/search", params={"q": "spackle <script>"})
    assert r.status_code == 200 and "How to Patch Drywall Holes" in r.text and "<script>" not in r.text
    r = c.post("/ask", data={"q": "patch a hole"})
    assert r.status_code == 200 and "Use a mesh patch [1]." in r.text and "Sources" in r.text
    path = "videos/Home Repair/Drywall/2021 Patch Drywall (youtube).md"
    r = c.get("/library", params={"path": path})
    assert "Copy this note to Obsidian" in r.text
    r = c.post("/obsidian", data={"path": path, "action": "add"})
    assert r.status_code == 303 and "copied%201" in r.headers["location"]
    assert (s.obsidian_dir / path).exists()
    assert "Stop copying to Obsidian" in c.get("/library", params={"path": path}).text
    assert c.post("/obsidian", data={"path": "../x", "action": "add"}).status_code == 303
    # budget used up: no AI call
    Catalog(s.catalog_path).add_spend(s.daily_usd_max, "test")
    before = len(ai.chats)
    r = c.post("/ask", data={"q": "patch"})
    assert r.status_code == 303 and "budget" in r.headers["location"] and len(ai.chats) == before


def test_mcp_ask_notes(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    from summary_hub import ai as ai_mod, mcp_server
    s = lib(tmp_path)
    # no key: ask_notes explains instead of failing
    s.keys = {k: "" for k in s.keys}
    server = mcp_server.build(s)
    assert "needs an API key" in _call(server, "ask_notes", {"question": "drywall?"})
    # with a key: answer plus numbered sources, spend counted
    fake = FakeAI()
    monkeypatch.setattr(ai_mod, "AIClient", lambda settings: fake)
    s.keys = {**s.keys, next(iter(s.keys)): "k"}
    server = mcp_server.build(s)
    out = _call(server, "ask_notes", {"question": "how do I patch a big hole in drywall?"})
    assert "Use a mesh patch [1]." in out and "[1] How to Patch Drywall Holes" in out
    cat = Catalog(s.catalog_path)
    assert cat.spent_today() > 0
    # used-up budget: no AI call
    calls = len(fake.chats)
    s.daily_usd_max = 0.0
    assert "budget" in _call(server, "ask_notes", {"question": "drywall?"})
    assert len(fake.chats) == calls
    assert not _call(server, "ask_notes", {"question": "  "}).startswith("Use a mesh")
    assert "ask_notes" in {t.name for t in asyncio.run(server.list_tools())}
