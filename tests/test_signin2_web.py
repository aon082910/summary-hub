"""The second step and single sign-on through Summary-Hub's pages (AoN Sign-In 2.1.0, aon_signin/one_account.py), and the
auth.json store behind them.

Every client posts like a browser on a plain-HTTP LAN address: a real Origin, no Sec-Fetch-Site."""

from __future__ import annotations

import json
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

import oidc_fake
from summary_hub import auth as auth_mod, web
from summary_hub.aon_signin import totp_code
from summary_hub.aon_signin.sso import SSOSettings
from test_p2 import settings
from test_p5 import LAN, PW, SAME, app_for, claim, client

WRONG_CODE = "12345a"


@pytest.fixture
def app(tmp_path):
    return app_for(tmp_path)[1]


@pytest.fixture
def logged_in(app):
    return claim(app)


def login(c: TestClient, password: str = PW):
    return c.post("/login", data={"user": "aon0829", "password": password})


def sign_out(c: TestClient) -> None:
    c.post("/logout")


def code_step(c: TestClient, code: str):
    return c.post("/login/code", data={"code": code})


def enrol(c: TestClient) -> tuple[str, list[str]]:
    r = c.post("/settings/security/on", data={"password": PW})
    assert r.status_code == 200, r.text
    secret = re.search(r'<code class="wrap">([A-Z2-7]{32})</code>', r.text).group(1)
    assert "data:image/svg+xml" in r.text                       # QR code
    r = c.post("/settings/security/confirm", data={"code": totp_code(secret, time.time() - 30)})
    codes = re.findall(r"<li><code>([0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4})</code></li>", r.text)
    assert len(codes) == 10, r.text
    return secret, codes


def test_security_page_posts_like_a_lan_browser(logged_in):
    """The form pages keep the real Origin (S-CSRF-6) and their posts pass without Sec-Fetch-Site."""
    for path in ("/settings/security", "/settings", "/login/code"):
        r = logged_in.get(path)
        assert r.headers["referrer-policy"] == "same-origin", path
    assert "sec-fetch-site" not in {k.lower() for k in logged_in.headers}
    secret, _ = enrol(logged_in)
    assert secret


def test_cross_site_security_post_is_refused(logged_in, app):
    r = logged_in.post("/settings/security/on", data={"password": PW}, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403 and "security" not in json.loads(app.state.auth.path.read_text())


def test_sign_in_with_the_second_step(logged_in, app):
    secret, codes = enrol(logged_in)
    sign_out(logged_in)
    r = login(logged_in)
    assert r.status_code == 303 and r.headers["location"] == "/login/code"
    assert web.COOKIE not in r.cookies                          # no session before the code (S-2FA-5)
    cookie = r.headers["set-cookie"]
    assert web.STEP_COOKIE in cookie and "httponly" in cookie.lower() and "Max-Age=300" in cookie
    assert logged_in.get("/").status_code == 303                # still signed out
    assert logged_in.get("/login/code").status_code == 200
    assert code_step(logged_in, WRONG_CODE).status_code == 401
    code = totp_code(secret)
    r = code_step(logged_in, code)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert logged_in.get("/").status_code == 200
    # the same code does not open a second sign-in (S-2FA-1)
    sign_out(logged_in)
    login(logged_in)
    assert code_step(logged_in, code).status_code == 401           # the same code string, even in a later step
    assert code_step(logged_in, codes[0]).status_code == 303   # a backup code works once
    assert app.state.auth.security.backup_left() == 9


def test_code_post_from_another_site_is_refused(logged_in):
    secret, _ = enrol(logged_in)
    sign_out(logged_in)
    login(logged_in)
    r = logged_in.post("/login/code", data={"code": totp_code(secret)}, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403 and web.COOKIE not in r.cookies


def test_cancel_and_no_pending_step(logged_in):
    assert logged_in.get("/login/code").headers["location"] == "/login"
    enrol(logged_in)
    sign_out(logged_in)
    login(logged_in)
    assert logged_in.post("/login/code", data={"cancel": "1"}).headers["location"] == "/login"
    assert logged_in.get("/login/code").headers["location"] == "/login"


def test_wrong_password_with_second_step_shows_no_code_page(logged_in):
    enrol(logged_in)
    sign_out(logged_in)
    r = login(logged_in, password="wrong password here")
    assert r.status_code == 401 and web.STEP_COOKIE not in r.headers.get("set-cookie", "")


def test_limiter_counts_password_and_codes(logged_in):
    """Two rounds of a right password plus four wrong codes block the next password (S-2FA-5)."""
    enrol(logged_in)
    sign_out(logged_in)
    for _ in range(2):
        assert login(logged_in).status_code == 303
        for _ in range(4):
            code_step(logged_in, WRONG_CODE)
    assert login(logged_in).status_code == 429


def test_turn_off_and_new_backup_codes_need_password_and_code(logged_in, app):
    secret, codes = enrol(logged_in)
    assert logged_in.post("/settings/security/backup", data={"password": PW, "code": WRONG_CODE}).status_code == 400
    r = logged_in.post("/settings/security/backup", data={"password": PW, "code": codes[1]})
    new = re.findall(r"<li><code>([0-9A-Z-]{19})</code></li>", r.text)
    assert len(new) == 10 and app.state.auth.security.backup_left() == 10
    r = logged_in.post("/settings/security/off", data={"password": "not the password", "code": new[0]})
    assert r.status_code == 400 and app.state.auth.security.is_on()
    r = logged_in.post("/settings/security/off", data={"password": PW, "code": new[0]})
    assert r.status_code == 303 and not app.state.auth.security.is_on()
    sign_out(logged_in)
    assert login(logged_in).headers["location"] == "/"          # one step again


def test_turn_off_while_sso_is_linked_shows_the_message(logged_in, app):
    """2.1: turn_off() raises SecondStepError while the link exists; the page shows it (S-2FA-3), no 500."""
    secret, codes = enrol(logged_in)
    app.state.auth.security.bind("https://idp.example|u-1")
    r = logged_in.post("/settings/security/off", data={"password": PW, "code": codes[0]})
    assert r.status_code == 400 and "Remove the single sign-on link first." in r.text
    assert app.state.auth.security.is_on() and app.state.auth.security.oidc_key()
    app.state.auth.security.unbind()
    r = logged_in.post("/settings/security/off", data={"password": PW, "code": codes[1]})
    assert r.status_code == 303 and not app.state.auth.security.is_on()


def test_too_many_waiting_second_steps_show_a_message(logged_in, app, monkeypatch):
    """2.1: begin_step can answer BUSY (no token). The page says so; it sets no step cookie and no session."""
    enrol(logged_in)
    sign_out(logged_in)
    from summary_hub.aon_signin import PendingFullError
    monkeypatch.setattr(app.state.auth.two.steps, "begin", lambda account: (_ for _ in ()).throw(PendingFullError()))
    r = login(logged_in)
    assert r.status_code == 503 and "Too many sign-ins are waiting" in r.text
    assert web.STEP_COOKIE not in r.headers.get("set-cookie", "") and web.COOKIE not in r.cookies


def test_no_backup_codes_left_sends_to_the_security_page(logged_in, app):
    secret, codes = enrol(logged_in)
    for c in codes:
        assert app.state.auth.security.check(c) == "backup code"
    sign_out(logged_in)
    login(logged_in)
    r = code_step(logged_in, totp_code(secret))
    assert r.headers["location"].startswith("/settings/security?msg=")


def test_secret_is_sealed_and_key_file_is_outside_auth_json(logged_in, app, tmp_path):
    secret, _ = enrol(logged_in)
    raw = app.state.auth.path.read_text()
    assert "security" in json.loads(raw) and secret not in raw
    key = app.state.auth.path.with_name("signin.key")
    assert key.exists() and key.stat().st_size == 32


def test_reset_removes_the_second_step_and_the_link(logged_in, app, tmp_path):
    enrol(logged_in)
    app.state.auth.security.bind("https://idp.example|u-1")
    auth_mod.Auth(tmp_path / "data" / "auth.json", announce=None).reset()    # what the CLI does
    assert "security" not in json.loads(app.state.auth.path.read_text())
    c = claim(app, client(app))
    assert c.get("/").status_code == 200
    assert not app.state.auth.security.is_on() and app.state.auth.security.oidc_key() == ""


def test_old_auth_json_sessions_count_as_password_sessions(tmp_path):
    """auth.json from 0.6.x: no "security" key, sessions without "method"."""
    _, app = app_for(tmp_path)
    c = claim(app)
    data = json.loads(app.state.auth.path.read_text())
    for v in data["sessions"].values():
        v.pop("method", None)
    app.state.auth.path.write_text(json.dumps(data))
    assert app.state.auth.session_method(c.cookies.get(web.COOKIE)) == "password"
    assert c.get("/settings/security").status_code == 200


def test_file_store_swap_wins_once_across_20_threads(tmp_path):
    """Compare-and-swap on auth.json: 20 threads race to replace the same value; exactly one wins and the
    file stays valid JSON with the other keys kept."""
    a = auth_mod.Auth(tmp_path / "auth.json", announce=None)
    a._save({"pw_hash": "$argon2id$x", "sessions": {}})
    store = auth_mod.FileStore(a)
    assert store.swap(None, "start")
    wins: list[int] = []
    gate = threading.Barrier(20)

    def race(i: int):
        gate.wait()
        if store.swap("start", f"winner-{i}"):
            wins.append(i)

    threads = [threading.Thread(target=race, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1
    data = json.loads(a.path.read_text())
    assert data["security"] == f"winner-{wins[0]}" and data["pw_hash"] == "$argon2id$x"
    assert not store.swap("start", "late")


def test_one_code_wins_once_across_20_threads(tmp_path):
    """Twenty pending second steps race one right code through the real auth.json store (S-2FA-1)."""
    a = auth_mod.Auth(tmp_path / "auth.json", announce=None)
    sec = a.security
    secret, _ = sec.begin()
    assert sec.confirm(totp_code(secret, time.time() - 30))
    code = totp_code(secret)
    results: list[str | None] = []
    gate = threading.Barrier(20)

    def race():
        gate.wait()
        results.append(sec.check(code))

    threads = [threading.Thread(target=race) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("code") == 1 and results.count(None) == 19


# ---- single sign-on ---------------------------------------------------------------------------------

def test_sso_routes_answer_404_while_off(logged_in):
    for path in ("/auth/oidc/start", "/auth/oidc/callback", "/auth/oidc/link"):
        assert logged_in.get(path).status_code == 404
    assert logged_in.post("/settings/security/link", data={"password": PW, "code": "1"}).status_code == 404
    sign_out(logged_in)
    assert "single sign-on" not in logged_in.get("/login").text


@pytest.fixture
def provider():
    return oidc_fake.FakeProvider()


@pytest.fixture
def sso_app(tmp_path, provider):
    s = settings(tmp_path)
    s.sso = SSOSettings.from_env(oidc_fake.sso_env())
    return web.create_app(s, start_worker=False, sso_http=provider)


@pytest.fixture
def sso_client(sso_app):
    return claim(sso_app)


def callback(c, query, **extra):
    return c.get("/auth/oidc/callback", params={**query, **extra})


def test_sso_hand_bind_then_sign_in(sso_client, sso_app, provider):
    c = sso_client
    sign_out(c)
    assert "/auth/oidc/start" in c.get("/login").text
    q = oidc_fake.begin(c, provider)
    r = callback(c, q)                                           # not linked: refused, no session
    assert r.headers["location"].startswith("/login") and web.COOKIE not in r.cookies
    assert login(c).status_code == 303
    # the link needs the second step on, the password and a current authenticator code
    r = c.post("/settings/security/link", data={"password": PW, "code": "000000"})
    assert r.status_code == 400 and "second step on first" in r.text
    secret, codes = enrol(c)
    r = c.post("/settings/security/link", data={"password": PW, "code": codes[0]})
    assert r.status_code == 400                                  # a backup code is not enough
    assert c.get("/auth/oidc/link").headers["location"].startswith("/settings/security")  # no grant yet
    r = c.post("/settings/security/link", data={"password": PW, "code": totp_code(secret)})
    assert r.status_code == 200 and 'href="/auth/oidc/link"' in r.text
    q = oidc_fake.begin(c, provider, "/auth/oidc/link")
    r = callback(c, q)
    assert r.headers["location"].startswith("/settings/security")
    assert sso_app.state.auth.security.oidc_key() == f"{oidc_fake.ISSUER}|u-123"
    # SSO sign-in now: the app's own second step still follows (OIDC_PROVIDER_2FA off)
    sign_out(c)
    q = oidc_fake.begin(c, provider)
    r = callback(c, q)
    assert r.headers["location"] == "/login/code" and web.COOKIE not in r.cookies
    r = code_step(c, totp_code(secret, time.time() + 30))
    assert r.status_code == 303 and c.get("/").status_code == 200
    # an SSO-made session cannot link or re-link
    r = c.post("/settings/security/link", data={"password": PW, "code": totp_code(secret)})
    assert r.status_code == 403


def test_sso_callback_without_binding_cookie_is_refused(sso_client, sso_app, provider):
    sso_app.state.auth.security.bind(f"{oidc_fake.ISSUER}|u-123")
    c = sso_client
    sign_out(c)
    q = oidc_fake.begin(c, provider)
    c.cookies.delete(web.OIDC_COOKIE)
    r = callback(c, q)
    assert r.headers["location"].startswith("/login") and web.COOKIE not in r.cookies


def test_link_from_another_session_is_refused(sso_client, sso_app, provider):
    """The link callback binds only for the same password session that started it (S-OIDC-8)."""
    c = sso_client
    secret, _ = enrol(c)
    c.post("/settings/security/link", data={"password": PW, "code": totp_code(secret)})
    q = oidc_fake.begin(c, provider, "/auth/oidc/link")
    binding = c.cookies.get(web.OIDC_COOKIE)
    other = TestClient(sso_app, client=("192.168.1.51", 1), follow_redirects=False, headers=SAME)
    other.cookies.set(web.OIDC_COOKIE, binding)
    r = other.get("/auth/oidc/callback", params=q)
    assert r.headers["location"].startswith("/login")
    assert sso_app.state.auth.security.oidc_key() == ""
