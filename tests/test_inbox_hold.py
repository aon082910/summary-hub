import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_p5 import claim  # noqa: E402

from summary_hub import cli, intake, runner, web  # noqa: E402
from summary_hub.config import load_settings  # noqa: E402
from summary_hub.library import Catalog  # noqa: E402


def settings(tmp_path, notes=True):
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": ""})
    s.library_dir.mkdir(parents=True, exist_ok=True)
    s.processing_dir.mkdir(parents=True, exist_ok=True)
    if notes:
        (s.library_dir / "videos").mkdir()
        (s.library_dir / "videos" / "a.md").write_text("# a", encoding="utf-8")
    return s


def test_fresh_catalog_next_to_notes_is_held_and_release_sticks(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    assert runner.inbox_held(s, cat) is True
    (s.library_dir / "videos" / "a.md").unlink()           # decision is remembered, not recomputed
    assert runner.inbox_held(s, cat) is True
    cat.kv_set("inbox_hold", "released")
    assert runner.inbox_held(s, cat) is False


def test_no_hold_for_empty_library_or_existing_catalog(tmp_path):
    s = settings(tmp_path / "a", notes=False)
    cat = Catalog(s.catalog_path)
    assert runner.inbox_held(s, cat) is False              # nothing to duplicate
    s2 = settings(tmp_path / "b")
    cat2 = Catalog(s2.catalog_path)
    cat2.enqueue("https://youtu.be/x", None, origin="cli")
    assert runner.inbox_held(s2, cat2) is False            # an old install with history is never held


def test_watch_does_not_scan_while_held_but_inbox_once_does(tmp_path, monkeypatch):
    s = settings(tmp_path)
    scans = []
    monkeypatch.setattr(intake, "scan_inbox", lambda *a, **k: scans.append(1) or intake.AddResult())
    stop = threading.Event()
    stop.set()
    runner.run(s, workers=1, watch=True, stop=stop)
    assert scans == []
    runner.run(s, workers=1, inbox_once=True, stop=stop)
    assert scans == [1]


def test_cli_and_web(tmp_path, capsys, monkeypatch):
    s = settings(tmp_path)
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    assert cli.main(["inbox"]) == 0 and "on hold" in capsys.readouterr().out
    app = web.create_app(s, start_worker=False)
    c = claim(app)
    assert "Inbox scan on hold" in c.get("/").text
    r = c.post("/inbox/release")
    assert r.status_code == 303
    assert "Inbox scan on hold" not in c.get("/").text
    assert cli.main(["inbox"]) == 0 and "active" in capsys.readouterr().out
