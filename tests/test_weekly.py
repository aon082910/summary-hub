from datetime import datetime, timedelta, timezone

from summary_hub import automation, cli, weekly
from summary_hub.config import load_settings
from summary_hub.library import Catalog

NOW = datetime(2026, 12, 20, 12, 0).astimezone()       # a Sunday in local time
assert NOW.weekday() == 6


def lib(tmp_path):
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": ""})
    (s.library_dir / "videos/Home Repair/Drywall").mkdir(parents=True)
    note = s.library_dir / "videos/Home Repair/Drywall/a.md"
    note.write_text("# a", encoding="utf-8")
    (s.library_dir / "skills/_drafts/patch-skill").mkdir(parents=True)
    (s.library_dir / "skills/_drafts/patch-skill/SKILL.md").write_text("---\nname: patch-skill\n---\n", encoding="utf-8")
    (s.library_dir / "ideas").mkdir()
    (s.library_dir / "ideas/AllorNothingHQ Ideas.md").write_text("- [ ] one\n- [x] two\n- [ ] three\n", encoding="utf-8")
    cat = Catalog(s.catalog_path)
    fin = (NOW - timedelta(days=1)).isoformat(timespec="seconds")
    cat.db.execute("insert into items(source,url_key,file_hash,status,note_path,cost_usd,finished,created,updated) "
                   "values(?,?,?,?,?,?,?,?,?)", ("u1", "u1", "h", "done", str(note), 0.02, fin, fin, fin))
    cat.db.execute("insert into items(source,url_key,file_hash,status,course,cost_usd,finished,created,updated) "
                   "values(?,?,?,?,?,?,?,?,?)", ("l1", "l1", "h", "done", "Course A", 0.01, fin, fin, fin))
    cat.db.execute("insert into items(source,url_key,file_hash,status,error,created,updated) values(?,?,?,?,?,?,?)",
                   ("https://bad", "bad", "h", "failed", "boom", fin, fin))
    return s, cat


def test_build_lists_week_and_waiting_items(tmp_path):
    s, cat = lib(tmp_path)
    label, text = weekly.build(s, cat, now=NOW)
    assert label.startswith("2026-W") and "# Weekly review" in text
    assert "1 new note(s) and 1 course or book note(s)" in text
    assert "- Home Repair: 1" in text
    assert "1 skill draft(s) not approved yet: patch-skill" in text
    assert "2 business idea(s) not ticked off" in text
    assert "1 item(s) failed" in text and "AI spending $0.03" in text


def test_scheduler_writes_once_per_week_on_sunday(tmp_path):
    s, cat = lib(tmp_path)
    s.digest_hour, s.backup_keep = 7, 0
    msgs = automation.tick(s, None, now=NOW)
    assert any(m.startswith("weekly review:") for m in msgs)
    assert not any(m.startswith("weekly review:") for m in automation.tick(s, None, now=NOW + timedelta(hours=2)))
    assert not any(m.startswith("weekly review:") for m in automation.tick(s, None, now=NOW - timedelta(days=1)))
    assert list((s.library_dir / "digests").glob("*Weekly review.md"))
    s.digest_hour = -1
    cat.kv_set("weekly_last", "")
    assert not any(m.startswith("weekly review:") for m in automation.tick(s, None, now=NOW + timedelta(days=7)))


def test_cli(tmp_path, capsys, monkeypatch):
    s, cat = lib(tmp_path)
    cat.close()
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    assert cli.main(["weekly"]) == 0 and "Weekly review" in capsys.readouterr().out
