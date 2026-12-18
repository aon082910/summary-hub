import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from summary_hub import automation, backup, cli
from summary_hub.config import load_settings
from summary_hub.library import Catalog

T0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def settings(tmp_path, keep="7"):
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "SUMMARY_HUB_BACKUP_KEEP": keep,
                       "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": ""})
    cat = Catalog(s.catalog_path)
    cat.enqueue("https://youtu.be/a", None, origin="cli")
    cat.close()
    return s


def count(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("select count(*) from items").fetchone()[0]
    finally:
        c.close()


def test_make_keeps_newest_and_online_copy_is_complete(tmp_path):
    s = settings(tmp_path, keep="3")
    for i in range(5):
        backup.make(s, T0 + timedelta(days=i))
    files = backup.listing(s)
    assert len(files) == 3 and files[0].name.startswith("catalog-20261223")
    assert count(files[0]) == 1


def test_restore_swaps_catalog_and_saves_current(tmp_path):
    s = settings(tmp_path)
    old = backup.make(s, T0)
    cat = Catalog(s.catalog_path)
    cat.enqueue("https://youtu.be/b", None, origin="cli")
    cat.close()
    assert count(s.catalog_path) == 2
    backup.restore(s, old.name)
    assert count(s.catalog_path) == 1
    assert any(count(p) == 2 for p in backup.listing(s))     # the replaced catalog is kept
    with pytest.raises(ValueError):
        backup.restore(s, "nope.sqlite")
    (backup.backup_dir(s) / "catalog-bad.sqlite").write_text("junk")
    with pytest.raises(ValueError):
        backup.restore(s, "catalog-bad.sqlite")
    with pytest.raises(ValueError):
        backup.restore(s, "../../etc/passwd")


def test_scheduler_backs_up_once_a_day_and_can_be_off(tmp_path):
    s = settings(tmp_path)
    assert any(m.startswith("backup:") for m in automation.tick(s, None, now=T0))
    assert not any(m.startswith("backup:") for m in automation.tick(s, None, now=T0 + timedelta(hours=3)))
    assert any(m.startswith("backup:") for m in automation.tick(s, None, now=T0 + timedelta(days=1)))
    off = settings(tmp_path / "off", keep="0")
    assert not any(m.startswith("backup:") for m in automation.tick(off, None, now=T0))
    assert backup.listing(off) == []


def test_cli(tmp_path, capsys, monkeypatch):
    settings(tmp_path)
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    assert cli.main(["backup", "make"]) == 0
    assert cli.main(["backup", "list"]) == 0 and "1 backup(s)" in capsys.readouterr().out
    name = backup.listing(load_settings({"SUMMARY_HUB_HOME": str(tmp_path)}))[0].name
    assert cli.main(["backup", "restore", name]) == 0 and "Would restore" in capsys.readouterr().out
    assert cli.main(["backup", "restore", name, "--apply"]) == 0
