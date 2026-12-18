"""The /mcp endpoint: off without a token, bearer token only, tools answer over HTTP."""
import json

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient

from summary_hub import web
from summary_hub.config import load_settings

TOKEN = "t" * 40
HEAD = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def app_for(tmp_path, token=TOKEN):
    env = {"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": ""}
    if token:
        env["SUMMARY_HUB_MCP_TOKEN"] = token
    s = load_settings(env)
    s.library_dir.mkdir(parents=True, exist_ok=True)
    note = s.library_dir / "videos" / "Home" / "n.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\ntitle: Patch drywall\nsource: https://x/1\ntopics: [Home]\n---\n# Patch drywall\n\n"
                    "**TL;DR:** Use mesh tape and joint compound on a hole.\n\n## Transcript\nSECRET\n", encoding="utf-8")
    return s, web.create_app(s, start_worker=False)


def rpc(c, method, params=None, token=TOKEN, id_=1):
    h = dict(HEAD)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}})


def test_off_without_token(tmp_path):
    _, app = app_for(tmp_path, token="")
    with TestClient(app) as c:
        assert c.post("/mcp", headers=HEAD, json={}).status_code == 404


def test_short_token_keeps_it_off(tmp_path):
    _, app = app_for(tmp_path, token="short")
    with TestClient(app) as c:
        assert c.post("/mcp", headers=HEAD, json={}).status_code == 404


def test_token_required_and_tools_work(tmp_path):
    s, app = app_for(tmp_path)
    with TestClient(app) as c:
        assert rpc(c, "tools/list", token=None).status_code == 401
        assert rpc(c, "tools/list", token="x" * 40).status_code == 401
        init = rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}})
        assert init.status_code == 200 and init.json()["result"]["serverInfo"]["name"] == "summary-hub"
        tools = {t["name"] for t in rpc(c, "tools/list").json()["result"]["tools"]}
        assert {"search_notes", "get_note", "browse", "list_skills", "get_skill"} <= tools
        got = rpc(c, "tools/call", {"name": "get_note", "arguments": {"path": "videos/Home/n.md"}}).json()["result"]
        text = json.dumps(got)
        assert "mesh tape" in text and "SECRET" not in text
        out = rpc(c, "tools/call", {"name": "browse", "arguments": {"path": ""}}).json()["result"]
        assert "videos" in json.dumps(out)
        bad = rpc(c, "tools/call", {"name": "get_note", "arguments": {"path": "../../etc/passwd"}}).json()["result"]
        assert "No note" in json.dumps(bad)
        # the web pages still need the login, and the token does not open them
        assert c.get("/courses", headers={"Authorization": f"Bearer {TOKEN}"}, follow_redirects=False).status_code == 303


def test_wrong_tokens_are_throttled(tmp_path):
    _, app = app_for(tmp_path)
    with TestClient(app) as c:
        codes = [rpc(c, "tools/list", token="y" * 40).status_code for _ in range(12)]
        assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
        assert rpc(c, "tools/list").status_code == 429          # even the right token waits out the lock
