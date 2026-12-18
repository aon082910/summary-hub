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


def app_for(tmp_path, **env):
    s = settings(tmp_path)
    for k, v in env.items():
        setattr(s, k, v)
    return s, web.create_app(s, start_worker=False)


def client(app, addr=LAN):
    return TestClient(app, client=addr, follow_redirects=False)


def claim(app, c=None):
    c = c or client(app)
    r = c.post("/setup", data={"code": app.state.auth.setup_code, "password": PW, "password2": PW})
    assert r.status_code == 303, r.text
    return c


# -- auth -------------------------------------------------------------------------

def test_is_lan():
    assert auth_mod.is_lan("192.168.1.9") and auth_mod.is_lan("10.0.0.2") and auth_mod.is_lan("127.0.0.1")
    assert auth_mod.is_lan("::1") and auth_mod.is_lan("::ffff:192.168.1.9") and auth_mod.is_lan("fe80::1%eth0")
    assert not auth_mod.is_lan("8.8.8.8") and not auth_mod.is_lan("testclient") and not auth_mod.is_lan(None)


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
    code = a.setup_code
    assert code and not a.has_password()
    # from outside the LAN: refused even with the right code
    r = client(app, WAN).post("/setup", data={"code": code, "password": PW, "password2": PW})
    assert r.status_code == 400 and "local network" in r.text and not a.has_password()
    # wrong code, short password, mismatch
    c = client(app)
    assert "wrong setup code" in c.post("/setup", data={"code": "nope", "password": PW, "password2": PW}).text
    assert "at least" in c.post("/setup", data={"code": code, "password": "short", "password2": "short"}).text
    assert "not the same" in c.post("/setup", data={"code": code, "password": PW, "password2": PW + "x"}).text
    # right: password set, signed in, code gone, setup closed
    c = claim(app)
    assert a.has_password() and a.setup_code is None
    assert c.get("/").status_code == 200
    assert client(app).get("/setup").status_code == 303
    assert "already set" in client(app).post("/setup", data={"code": code, "password": PW, "password2": PW}).text
    stored = json.loads((tmp_path / "data" / "auth.json").read_text())
    assert PW not in json.dumps(stored) and stored["user"] == "aon0829"


def test_login_logout_throttle_and_password_change(tmp_path):
    _, app = app_for(tmp_path)
    claim(app)
    c = client(app, ("10.0.0.7", 1))
    assert c.post("/login", data={"user": "aon0829", "password": "wrong-password"}).status_code == 401
    r = c.post("/login", data={"user": "aon0829", "password": PW})
    assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()
    assert c.get("/settings").status_code == 200
    c.post("/logout")
    c.cookies.clear()
    assert c.get("/").status_code == 303
    # 5 bad tries lock this address, even for the right password
    bad = client(app, ("10.0.0.8", 1))
    for _ in range(5):
        bad.post("/login", data={"user": "aon0829", "password": "nope-nope-nope"})
    assert "too many" in bad.post("/login", data={"user": "aon0829", "password": PW}).text
    # change password ends old sessions
    c2 = client(app, ("10.0.0.9", 1))
    c2.post("/login", data={"user": "aon0829", "password": PW})
    old_cookie = dict(c2.cookies)
    r = c2.post("/password", data={"old": PW, "new": "another long secret", "new2": "another long secret"})
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    c3 = client(app, ("10.0.0.10", 1))
    c3.cookies.update(old_cookie)
    assert c3.get("/").status_code == 303


def test_forged_and_cross_site(tmp_path):
    _, app = app_for(tmp_path)
    c = claim(app)
    token = c.cookies.get(web.COOKIE)
    user, expiry, epoch, mac = token.split("|")
    forged = client(app)
    forged.cookies.set(web.COOKIE, f"{user}|{int(expiry) + 999999}|{epoch}|{mac}")
    assert forged.get("/").status_code == 303
    r = c.post("/worker/resume", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.post("/worker/pause", headers={"origin": "http://testserver"}).status_code == 303


def test_reset_password(tmp_path):
    _, app = app_for(tmp_path)
    claim(app)
    a = auth_mod.Auth(tmp_path / "data" / "auth.json")
    a.reset()
    assert not a.has_password() and a.setup_code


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
