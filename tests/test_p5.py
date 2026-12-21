import json
import re

import pytest
from fastapi.testclient import TestClient

from summary_hub import auth as auth_mod
from summary_hub import library, skills, web
from test_p2 import settings

LAN = ("192.168.1.50", 50000)
WAN = ("8.8.8.8", 50000)
PW = "correct horse battery"
# What a browser on a plain-HTTP LAN address sends with the app's own forms: a real Origin and no
# Sec-Fetch-Site (browsers send Sec-Fetch-Site only to secure origins; AoN Sign-In 2.0.1, S-CSRF-6).
SAME = {"Origin": "http://testserver"}


def app_for(tmp_path, **env):
    s = settings(tmp_path)
    for k, v in env.items():
        setattr(s, k, v)
    return s, web.create_app(s, start_worker=False)


def client(app, addr=LAN):
    return TestClient(app, client=addr, follow_redirects=False, headers=SAME)


def new_code(app) -> str:
    """A fresh setup code, caught where the server would log it (S-SETUP-8: no getter)."""
    codes = []
    app.state.auth.setup.announce = codes.append
    app.state.auth.setup.renew()
    return codes[-1]


def claim(app, c=None):
    c = c or client(app)
    r = c.post("/setup", data={"code": new_code(app), "password": PW, "password2": PW})
    assert r.status_code == 303, r.text
    return c


# -- auth -------------------------------------------------------------------------

def test_everything_needs_login_except_health(tmp_path):
    _, app = app_for(tmp_path)
    c = client(app)
    assert c.get("/healthz").json()["ok"] is True
    for path in ("/", "/add", "/library", "/skills", "/cleanup", "/settings", "/skills/x"):
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/setup", path
    for path in ("/add", "/cleanup", "/worker/pause", "/items/1/retry", "/skills/x/approve", "/password"):
        assert c.post(path).status_code == 401, path


def test_first_login_rules(tmp_path):
    _, app = app_for(tmp_path)
    a = app.state.auth
    code = new_code(app)
    assert re.fullmatch(r"[0-9A-Z]{4}(-[0-9A-Z]{4}){3}", code) and not a.has_password()
    assert code not in client(app).get("/setup").text            # S-SETUP-3: log only
    # from outside the LAN: refused even with the right code
    r = client(app, WAN).post("/setup", data={"code": code, "password": PW, "password2": PW})
    assert r.status_code == 400 and "local network" in r.text and not a.has_password()
    # wrong code; short password and mismatch keep the code (S-SETUP-9)
    c = client(app)
    assert "wrong setup code" in c.post("/setup", data={"code": "nope", "password": PW, "password2": PW}).text
    assert "at least 12" in c.post("/setup", data={"code": code, "password": "short", "password2": "short"}).text
    assert "not the same" in c.post("/setup", data={"code": code, "password": PW, "password2": PW + "x"}).text
    # right (lower case, spaces): password set, signed in, code used up, setup closed
    r = c.post("/setup", data={"code": code.lower().replace("-", " "), "password": PW, "password2": PW})
    assert r.status_code == 303, r.text
    assert a.has_password() and not a.setup.active
    assert c.get("/").status_code == 200
    assert client(app).get("/setup").status_code == 303
    assert "already set" in client(app).post("/setup", data={"code": code, "password": PW, "password2": PW}).text
    stored = json.loads((tmp_path / "data" / "auth.json").read_text())
    text = json.dumps(stored)
    assert PW not in text and stored["user"] == "aon0829" and stored["pw_hash"].startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert c.cookies.get(web.COOKIE) not in text                  # only SHA-256 of the token is stored


def test_login_logout_throttle_and_password_change(tmp_path):
    _, app = app_for(tmp_path)
    claim(app)
    c = client(app, ("10.0.0.7", 1))
    assert c.post("/login", data={"user": "aon0829", "password": "wrong-password"}).status_code == 401
    assert "wrong user or password" in c.post("/login", data={"user": "nobody", "password": PW}).text
    r = c.post("/login", data={"user": "aon0829", "password": PW})
    cookie = r.headers["set-cookie"].lower()
    assert r.status_code == 303 and "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert "secure" not in cookie                                  # plain HTTP, no trusted proxy
    assert c.get("/settings").status_code == 200
    old = c.cookies.get(web.COOKIE)
    c.post("/logout")
    c.cookies.clear()
    assert c.get("/").status_code == 303
    gone = client(app, ("10.0.0.7", 2))
    gone.cookies.set(web.COOKIE, old)
    assert gone.get("/").status_code == 303                        # sign-out ends the session on the server
    # 10 bad tries in 15 minutes block this address and user, even for the right password (S-RATE-1)
    bad = client(app, ("10.0.0.8", 1))
    for _ in range(10):
        assert bad.post("/login", data={"user": "aon0829", "password": "nope-nope-nope"}).status_code == 401
    r = bad.post("/login", data={"user": "aon0829", "password": PW})
    assert r.status_code == 429 and "too many" in r.text
    assert client(app, ("10.0.0.11", 1)).post("/login", data={"user": "aon0829", "password": PW}).status_code == 303
    # password change keeps this session, ends the others (S-SESS-4)
    c2 = client(app, ("10.0.0.9", 1))
    c2.post("/login", data={"user": "aon0829", "password": PW})
    other = client(app, ("10.0.0.10", 1))
    other.post("/login", data={"user": "aon0829", "password": PW})
    assert other.get("/").status_code == 200
    assert "at%20least%2012" in c2.post("/password", data={"old": PW, "new": "short", "new2": "short"}).headers["location"]
    r = c2.post("/password", data={"old": PW, "new": "another long secret", "new2": "another long secret"})
    assert r.status_code == 303 and r.headers["location"].startswith("/settings")
    assert c2.get("/").status_code == 200 and other.get("/").status_code == 303
    assert client(app).post("/login", data={"user": "aon0829", "password": "another long secret"}).status_code == 303


def test_forged_and_cross_site(tmp_path):
    _, app = app_for(tmp_path)
    c = claim(app)
    forged = client(app)
    forged.cookies.set(web.COOKIE, c.cookies.get(web.COOKIE)[:-2] + "AA")
    assert forged.get("/").status_code == 303
    assert c.post("/worker/resume", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/worker/resume", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/worker/resume", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.post("/worker/pause", headers={"origin": "http://testserver"}).status_code == 303
    plain = TestClient(app, client=LAN, follow_redirects=False)    # no Origin, no Sec-Fetch-Site (S-CSRF-2)
    plain.cookies.set(web.COOKIE, c.cookies.get(web.COOKIE))
    assert plain.post("/worker/pause").status_code == 403
    assert plain.post("/worker/pause", headers={"X-AoN-Request": "1"}).status_code == 303
    # Origin: null with Sec-Fetch-Site same-origin passes (S-CSRF-6)
    assert c.post("/worker/pause", headers={"origin": "null", "Sec-Fetch-Site": "same-origin"}).status_code == 303
    assert c.post("/worker/pause", headers={"origin": "null"}).status_code == 403   # null alone is not same-origin


def test_reset_password(tmp_path):
    _, app = app_for(tmp_path)
    c = claim(app)
    codes = []
    app.state.auth.setup.announce = codes.append
    auth_mod.Auth(tmp_path / "data" / "auth.json", announce=None).reset()    # what the CLI does, in another process
    assert codes == []
    assert client(app).get("/healthz").status_code == 200 and len(codes) == 1   # the running server logs a new code
    assert c.get("/").status_code == 303 and len(codes) == 1      # every session ended; still one code waiting
    r = client(app).post("/setup", data={"code": codes[0], "password": PW, "password2": PW})
    assert r.status_code == 303


# -- pages --------------------------------------------------------------------------

def test_library_browser_blocks_traversal_and_escapes(tmp_path):
    s, app = app_for(tmp_path)
    c = claim(app)
    note = s.library_dir / "videos" / "Other" / "n.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Title\n<script>alert(1)</script>\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("top secret")
    assert "n.md" in c.get("/library", params={"path": "videos/Other"}).text
    page = c.get("/library", params={"path": "videos/Other/n.md"}).text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert" not in page
    for bad in ("../secret.txt", "..\\secret.txt", str(tmp_path / "secret.txt"), "videos/../../secret.txt"):
        r = c.get("/library", params={"path": bad})
        assert r.status_code == 404 and "top secret" not in r.text, bad


def test_add_links_only(tmp_path):
    s, app = app_for(tmp_path)
    c = claim(app)
    (tmp_path / "local.mp4").write_bytes(b"x")
    r = c.post("/add", data={"links": f"https://example.com/v/1?fbclid=zz\n{tmp_path / 'local.mp4'}\n"})
    assert r.status_code == 303 and "queued 1" in r.headers["location"].replace("%20", " ")
    rows = library.Catalog(s.catalog_path).rows()
    assert [r["source"] for r in rows] == ["https://example.com/v/1"]


def test_upload_goes_to_processing(tmp_path):
    s, app = app_for(tmp_path)
    c = claim(app)
    files = [("files", ("../../evil.epub", b"PK", "application/epub+zip")),
             ("files", ("clip.mp4", b"v", "video/mp4")),
             ("files", ("run.exe", b"MZ", "application/octet-stream"))]
    r = c.post("/upload", files=files)
    assert r.status_code == 303
    assert (s.processing_dir / "books" / "evil.epub").exists()
    assert (s.processing_dir / "clip.mp4").exists()
    assert not list(s.processing_dir.rglob("run.exe")) and not (tmp_path / "evil.epub").exists()
    assert "refused" in r.headers["location"]


def test_skill_review_and_approve(tmp_path):
    lib = tmp_path / "skilllib"
    lib.mkdir()
    s, app = app_for(tmp_path, skills_dir=lib)
    c = claim(app)
    d = skills.drafts_dir(s) / "good-skill"
    d.mkdir(parents=True)
    d.joinpath("SKILL.md").write_text("---\nname: good-skill\ndescription: Does a good thing. Use when testing.\n---\n"
                                      "# Good\n\n## Steps\n1. Do it\n", encoding="utf-8")
    d.joinpath("_build.json").write_text(json.dumps({"name": "good-skill", "source": "t", "steps_kept": 1,
                                                     "steps_dropped": [], "unchecked": [], "check_model": "m"}))
    bad = skills.drafts_dir(s) / "bad-skill"
    bad.mkdir()
    bad.joinpath("SKILL.md").write_text(d.joinpath("SKILL.md").read_text().replace("good-skill", "bad-skill"))
    bad.joinpath("_build.json").write_text(json.dumps({"name": "bad-skill", "source": "t", "steps_kept": 1,
                                                       "steps_dropped": [], "check_model": "unchecked",
                                                       "unchecked": [{"part": "steps", "step": "x"}]}))
    listing = c.get("/skills").text
    assert "good-skill" in listing and "never checked" in listing
    assert "Cannot be approved" in c.get("/skills/bad-skill").text
    r = c.post("/skills/bad-skill/approve")
    assert "not%20approved" in r.headers["location"] and not (lib / "bad-skill").exists()
    assert "no%20such" in c.post("/skills/..%2F..%2Fx/approve").headers.get("location", "no%20such")
    r = c.post("/skills/good-skill/approve")
    assert "approved" in r.headers["location"] and (lib / "good-skill" / "SKILL.md").exists()


def test_cleanup_deletes_only_ticked_work_folders(tmp_path):
    s, app = app_for(tmp_path)
    c = claim(app)
    cat = library.Catalog(s.catalog_path)
    paths = []
    for n in (1, 2):
        f = s.work_dir / f"item-{n}" / "media.mp4"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"x" * 1000)
        i, _ = cat.enqueue(f"https://x/{n}", f"k{n}")
        cat.update(i, status="done", media_path=str(f), cleanup="pending")
        paths.append((i, f))
    outside = tmp_path / "mine.mp4"
    outside.write_bytes(b"y")
    j, _ = cat.enqueue("https://x/3", "k3")
    cat.update(j, status="done", media_path=str(outside), cleanup="pending")
    assert "item-1" in c.get("/cleanup").text
    c.post("/cleanup", data={"ids": [str(paths[0][0]), str(j)]})
    assert not paths[0][1].exists() and paths[1][1].exists() and outside.exists()


def test_queue_page_and_worker_toggle(tmp_path):
    s, app = app_for(tmp_path)
    c = claim(app)
    cat = library.Catalog(s.catalog_path)
    i, _ = cat.enqueue("https://x/9", "k9")
    cat.update(i, status="failed", error="boom <b>")
    page = c.get("/").text
    assert "boom &lt;b&gt;" in page and "paused" in page
    c.post(f"/items/{i}/retry")
    assert cat.get(i)["status"] == "queued"
    assert re.search(r"Content-Security-Policy", str(c.get("/").headers), re.I)
