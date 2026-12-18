from datetime import datetime, timezone

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_p5 import claim  # noqa: E402

from summary_hub import costs, web
from summary_hub.config import load_settings
from summary_hub.library import Catalog

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def seed(cat):
    for src, status, usd, fin, course in [("https://y/1", "done", 0.02, "2026-12-19T03:00:00+00:00", None),
                                          ("https://y/2", "done", 0.05, "2026-12-18T03:00:00+00:00", None),
                                          ("lesson.mp4", "done", 0.01, "2026-12-18T05:00:00+00:00", "Course A"),
                                          ("https://y/old", "done", 0.9, "2026-10-01T03:00:00+00:00", None)]:
        cat.db.execute("insert into items(source,url_key,file_hash,status,cost_usd,finished,course,created,updated) "
                       "values(?,?,?,?,?,?,?,?,?)", (src, src, src, status, usd, fin, course, fin, fin))
    cat.db.execute("insert into spend(day,usd,what) values('2026-12-19',0.003,'ask')")
    cat.db.execute("insert into spend(day,usd,what) values('2026-12-18',0.004,'merge')")


def test_report_groups_by_day_kind_and_item(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    seed(cat)
    r = costs.report(cat, days=30, today=NOW)
    assert round(r["total"], 4) == 0.087                      # old item is outside 30 days
    days = {d["day"]: d for d in r["per_day"]}
    assert round(days["2026-12-18"]["total"], 4) == 0.064 and round(days["2026-12-19"]["other"], 4) == 0.003
    kinds = dict(r["by_kind"])
    assert round(kinds["videos"], 4) == 0.07 and round(kinds["course and book lessons"], 4) == 0.01
    assert kinds["ask"] == 0.003 and kinds["merge"] == 0.004
    assert r["top_items"][0]["usd"] == 0.05 and abs(r["avg_item"] - 0.08 / 3) < 1e-9
    assert costs.report(cat, days=1, today=NOW)["total"] < 0.03
    assert costs.report(Catalog(tmp_path / "empty.sqlite"), today=NOW)["per_day"] == []


def test_costs_page_and_cli(tmp_path, capsys, monkeypatch):
    env = {"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "", "AIHUB_API_KEY": ""}
    s = load_settings(env)
    cat = Catalog(s.catalog_path)
    seed(cat)
    cat.close()
    app = web.create_app(s, start_worker=False)
    c = claim(app)
    page = c.get("/costs")
    assert page.status_code == 200 and "By kind of work" in page.text and "$0.0030" in page.text
    assert c.get("/costs?days=9999").status_code == 200 and c.get("/costs?days=7").status_code == 200
    assert "Costs" in c.get("/").text                            # nav link
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    from summary_hub import cli
    assert cli.main(["costs", "--days", "400"]) == 0
    out = capsys.readouterr().out
    assert "most expensive items" in out and "videos" in out
