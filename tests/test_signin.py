"""Summary-Hub on the AoN Sign-In Spec 1.0.2: old hashes, tunnels and proxies, settings."""
import hashlib
import json
import secrets

import pytest
from fastapi.testclient import TestClient

from summary_hub import auth as auth_mod
from summary_hub import web
from test_p2 import settings
from test_p5 import LAN, PW, SAME, claim, client, new_code

CF = {"Cf-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}


def old_auth_json(path, password):
    """auth.json exactly as Summary-Hub 0.5.x wrote it (scrypt n=2**14, r=8, p=1, hex)."""
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"secret": secrets.token_hex(32), "epoch": 2, "user": "aon0829",
                                "salt": salt.hex(), "hash": key}), encoding="utf-8")


def test_old_scrypt_hash_signs_in_and_is_upgraded(tmp_path):
    s = settings(tmp_path)
    path = s.data_dir / "auth.json"
    old_pw = "ten chars!"                      # 0.5.x allowed 10; old passwords still work (policy is for new ones)
    old_auth_json(path, old_pw)
    codes = []
    app = web.create_app(s, start_worker=False, announce=codes.append)
    assert codes == [] and app.state.auth.has_password()          # claimed: no setup code
    c = client(app)
    assert c.get("/").status_code == 303                           # old signed cookies are gone: log in once
    assert c.post("/login", data={"user": "aon0829", "password": "wrong password"}).status_code == 401
    assert "hash" in json.loads(path.read_text())                  # a failed try changes nothing
    assert c.post("/login", data={"user": "aon0829", "password": old_pw}).status_code == 303
    data = json.loads(path.read_text())
    assert data["pw_hash"].startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert "hash" not in data and "salt" not in data               # 0.5.x would now ask for a new setup code
    assert data["secret"] and c.get("/").status_code == 200
    c.post("/logout")
    assert client(app).post("/login", data={"user": "aon0829", "password": old_pw}).status_code == 303


def test_legacy_phc_form():
    salt, key = "00" * 16, "ab" * 32
    phc = auth_mod.legacy_to_phc(salt, key)
    assert phc.startswith("$scrypt$ln=14,r=8,p=1$") and "=" not in phc.split("$", 3)[3]


def test_broken_old_hash_stays_claimed(tmp_path):
    s = settings(tmp_path)
    path = s.data_dir / "auth.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"salt": "zz", "hash": "not hex"}), encoding="utf-8")
    codes = []
    app = web.create_app(s, start_worker=False, announce=codes.append)
    assert codes == [] and app.state.auth.has_password()          # never reopens the first login by itself
    assert client(app).post("/login", data={"user": "aon0829", "password": "x" * 12}).status_code == 401


def test_cloudflared_on_this_host_is_not_local(tmp_path, monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    s = settings(tmp_path)
    codes = []
    app = web.create_app(s, start_worker=False, announce=codes.append)
    for peer in (("127.0.0.1", 1), ("172.17.0.1", 1)):
        tunnel = TestClient(app, client=peer, follow_redirects=False, headers={**SAME, **CF})
        r = tunnel.post("/setup", data={"code": codes[-1], "password": PW, "password2": PW})
        assert r.status_code == 400 and "local network" in r.text, peer
    assert not app.state.auth.has_password()
    # the same peer with no forwarding headers is local
    assert client(app, ("127.0.0.1", 1)).post("/setup", data={"code": codes[-1], "password": PW,
                                                              "password2": PW}).status_code == 303


def test_trusted_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "172.18.0.2, not-an-ip")
    s = settings(tmp_path)
    app = web.create_app(s, start_worker=False)
    proxy = TestClient(app, client=("172.18.0.2", 1), follow_redirects=False, headers=SAME)
    # forwarded from the internet: not local, and the cookie gets Secure from X-Forwarded-Proto
    r = proxy.post("/setup", headers=CF, data={"code": new_code(app), "password": PW, "password2": PW})
    assert r.status_code == 400 and "local network" in r.text
    # forwarded from a LAN address: local
    lan = {"X-Forwarded-For": "192.168.1.20", "X-Forwarded-Proto": "https"}
    r = proxy.post("/setup", headers=lan, data={"code": new_code(app), "password": PW, "password2": PW})
    assert r.status_code == 303 and "secure" in r.headers["set-cookie"].lower()
    # rate limit counts the forwarded client, not the proxy
    for _ in range(10):
        proxy.post("/login", headers=CF, data={"user": "aon0829", "password": "wrong password!"})
    assert proxy.post("/login", headers=CF, data={"user": "aon0829", "password": PW}).status_code == 429
    assert proxy.post("/login", headers=lan, data={"user": "aon0829", "password": PW}).status_code == 303


def test_auth_username(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_USERNAME", "joseph")
    _, app = (lambda s: (s, web.create_app(s, start_worker=False)))(settings(tmp_path))
    claim(app)
    assert json.loads((tmp_path / "data" / "auth.json").read_text())["user"] == "joseph"
    assert client(app).post("/login", data={"user": "aon0829", "password": PW}).status_code == 401
    assert client(app).post("/login", data={"user": "Joseph", "password": PW}).status_code == 303


def test_cors_origins(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://phone.example")
    app = web.create_app(settings(tmp_path), start_worker=False)
    c = claim(app)
    h = {"Origin": "https://phone.example", "Sec-Fetch-Site": "cross-site"}
    assert c.post("/worker/pause", headers=h).status_code == 303
    assert c.post("/worker/pause", headers={**h, "Origin": "https://evil.example"}).status_code == 403


def test_serve_turns_off_proxy_headers(monkeypatch):
    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(web, "create_app", lambda **kw: object())
    web.serve()
    assert seen["proxy_headers"] is False                          # the socket peer is the real peer


def test_mcp_token_still_works_through_a_tunnel(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    from summary_hub.config import load_settings
    token = "m" * 40
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": "",
                       "SUMMARY_HUB_MCP_TOKEN": token})
    s.library_dir.mkdir(parents=True, exist_ok=True)
    app = web.create_app(s, start_worker=False)
    head = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            "Authorization": f"Bearer {token}", "Origin": "https://claude.ai", "Sec-Fetch-Site": "cross-site", **CF}
    with TestClient(app, client=("127.0.0.1", 1)) as c:
        r = c.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                               "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                          "clientInfo": {"name": "t", "version": "1"}}})
        assert r.status_code == 200                                # bearer only: no cross-site check (S-CSRF-3)
