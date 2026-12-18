import sqlite3

import pytest

from summary_hub import importcat
from summary_hub.config import load_settings
from summary_hub.library import Catalog


def make_old(path):
    c = Catalog(path)
    c.db.execute("insert into items(source,url_key,file_hash,status,note_path,media_path,created,updated) values(?,?,?,?,?,?,?,?)",
                 (r"\\aon-server.local\AI\Summary-Hub\Processing\clip.mp4", "k", "h", "done",
                  r"\\aon-server.local\AI\Summary-Hub\Finished\videos\Home\a note.md",
                  r"\\aon-server.local\AI\Summary-Hub\Processing\_work\item-1\media.mp4", "t", "t"))
    c.db.execute("insert into items(source,url_key,file_hash,status,created,updated) values(?,?,?,?,?,?)",
                 ("https://youtu.be/x", "k2", "h2", "done", "t", "t"))
    c.close()


def settings(tmp_path):
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path / "new")})
    return s


def test_plan_changes_nothing_and_finds_roots(tmp_path):
    old = tmp_path / "old.sqlite"
    make_old(old)
    s = settings(tmp_path)
    rep = importcat.run(s, old)
    assert rep["items"] == 2 and rep["changed"] == 3 and not rep["applied"]
    assert rep["library_from"].endswith("Finished") and rep["processing_from"].endswith("Processing")
    assert not s.catalog_path.exists()


def test_apply_rewrites_paths_and_drops_search_index(tmp_path):
    old = tmp_path / "old.sqlite"
    make_old(old)
    s = settings(tmp_path)
    s.data_dir.mkdir(parents=True, exist_ok=True)
    (s.data_dir / "search.db").write_text("stale")
    rep = importcat.run(s, old, apply=True)
    assert rep["applied"] and not (s.data_dir / "search.db").exists()
    row = sqlite3.connect(s.catalog_path).execute("select source,note_path,media_path from items order by id").fetchall()
    assert row[0][1].replace("\\", "/").endswith("/videos/Home/a note.md")
    assert row[0][1].startswith(str(s.library_dir))
    assert row[0][2].startswith(str(s.processing_dir)) and "_work" in row[0][2]
    assert row[1][0] == "https://youtu.be/x"            # URLs stay
    assert not list(s.data_dir.glob("_import-*"))


def test_existing_catalog_needs_replace_and_is_backed_up(tmp_path):
    old = tmp_path / "old.sqlite"
    make_old(old)
    s = settings(tmp_path)
    make_old(s.catalog_path)
    with pytest.raises(ValueError, match="--replace"):
        importcat.run(s, old, apply=True)
    rep = importcat.run(s, old, apply=True, replace=True)
    assert rep["backup"] and (s.data_dir / rep["backup"].split("\\")[-1].split("/")[-1]).exists()


def test_bad_inputs(tmp_path):
    s = settings(tmp_path)
    with pytest.raises(ValueError):
        importcat.run(s, tmp_path / "missing.sqlite")
    bad = tmp_path / "bad.sqlite"
    bad.write_text("not a database")
    with pytest.raises(ValueError):
        importcat.run(s, bad)


def test_explicit_roots_and_posix_old_paths(tmp_path):
    old = tmp_path / "old.sqlite"
    c = Catalog(old)
    c.db.execute("insert into items(source,url_key,file_hash,status,note_path,created,updated) values(?,?,?,?,?,?,?)",
                 ("/mnt/x/in/a.mp4", "k", "h", "done", "/mnt/x/out/videos/n.md", "t", "t"))
    c.close()
    s = settings(tmp_path)
    rep = importcat.run(s, old, library_from="/mnt/x/out", processing_from="/mnt/x/in", apply=True)
    assert rep["changed"] == 2
