"""P6 group 3: channel watch, morning digest, Facebook Saved report, business ideas, scheduler."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from summary_hub import automation, digest, generated, ideas, intake, saved, sources, watch, web
from summary_hub.ai import AIResult
from summary_hub.library import Catalog
from test_p2 import settings
from test_p5 import claim

NOTE = """---
title: {title}
source: {url}
platform: youtube
creator: Chan
topics: [{topic}]
tags: [{tags}]
note_type: howto
---
# {title}

**TL;DR:** {tldr}

## Key points
{points}

## Steps
1. do it
"""
THIN = """---
title: Thin one
platform: facebook
topics: [Funny]
tags: [meme]
---
# Thin one

**TL;DR:** A joke.

## Key points
- lol
"""


def make_note(s, rel, **kw):
    kw = {"title": "T", "url": "https://youtu.be/a", "topic": "Home Repair", "tags": "x", "tldr": "A useful long summary of the video here.",
          "points": "- one\n- two\n- three", **kw}
    p = s.library_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(NOTE.format(**kw), encoding="utf-8")
    return p


def done_item(cat, source, note, origin="cli", status="done", title="", error=None):
    iid, _ = cat.enqueue(source, sources.url_key(source) if sources.is_url(source) else None, origin=origin, title_hint=title)
    cat.update(iid, status=status, note_path=str(note) if note else None, error=error)
    return iid


# -- shared helper ------------------------------------------------------------------------

def test_write_generated_keeps_edited_file(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    p = tmp_path / "out" / "r.md"
    assert generated.write_generated(cat, p, "one\n") == p
    assert generated.write_generated(cat, p, "two\n") == p and p.read_text() == "two\n"     # still ours: rewritten
    p.write_text("my edit\n")
    q = generated.write_generated(cat, p, "three\n")
    assert q.name == "r (new).md" and p.read_text() == "my edit\n" and q.read_text() == "three\n"
    (tmp_path / "out" / "foreign.md").write_text("not ours")
    assert generated.write_generated(cat, tmp_path / "out" / "foreign.md", "x").name == "foreign (new).md"


# -- channel watch ------------------------------------------------------------------------

def fake_expand(entries):
    calls = []

    def expand(url, limit=50, since=""):
        calls.append((url, limit))
        return list(entries[url])
    expand.calls = calls
    return expand


def test_watch_add_normalizes_and_rejects(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    a = watch.add(cat, "https://www.youtube.com/@ThisOldHouse?si=x", backfill=2)
    assert watch.sources_list(cat)[0]["url"] == "https://www.youtube.com/@ThisOldHouse/videos"
    assert watch.sources_list(cat)[0]["name"] == "@ThisOldHouse"
    assert watch.add(cat, "https://www.youtube.com/@ThisOldHouse/videos") == a            # same source
    for bad in ("not a url", "https://www.youtube.com/watch?v=abc", "https://example.com/page"):
        with pytest.raises(ValueError):
            watch.add(cat, bad)
    assert watch.remove(cat, a) and not watch.remove(cat, a)


def test_watch_first_check_takes_only_backfill_then_new_videos(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    url = "https://www.youtube.com/@x/videos"
    vids = [(f"https://www.youtube.com/watch?v=v{i}", f"Video {i}") for i in (5, 4, 3, 2, 1)]
    sid = watch.add(cat, url, "X channel", backfill=2)
    exp = fake_expand({url: vids})
    rep = watch.check(cat, expand=exp)
    assert rep["queued"] == 2 and rep["per_source"] == {sid: 2} and exp.calls == [(url, watch.LIST_LIMIT)]
    assert [r["title_hint"] for r in cat.rows()] == ["Video 5", "Video 4"]
    assert cat.rows()[0]["origin"] == f"watch:{sid}"
    assert watch.check(cat, expand=exp)["queued"] == 0                       # nothing new; old ones are remembered
    exp2 = fake_expand({url: [("https://www.youtube.com/watch?v=v6", "Video 6")] + vids})
    assert watch.check(cat, expand=exp2)["queued"] == 1
    assert cat.rows()[-1]["title_hint"] == "Video 6"


def test_watch_zero_backfill_queues_nothing_at_first(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    url = "https://www.youtube.com/@x/videos"
    watch.add(cat, url)
    assert watch.check(cat, expand=fake_expand({url: [("https://www.youtube.com/watch?v=a", "A")]}))["queued"] == 0
    assert cat.rows() == []


def test_watch_error_is_recorded_and_other_sources_still_run(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    bad, good = "https://www.youtube.com/@bad/videos", "https://www.youtube.com/@good/videos"
    b, g = watch.add(cat, bad), watch.add(cat, good, backfill=1)

    def expand(url, limit=50):
        if url == bad:
            raise RuntimeError("channel gone")
        return [("https://www.youtube.com/watch?v=z", "Z")]
    rep = watch.check(cat, expand=expand)
    assert rep["checked"] == 1 and rep["queued"] == 1 and "channel gone" in rep["errors"][0]
    assert "channel gone" in [r for r in watch.sources_list(cat) if r["id"] == b][0]["last_error"]


def test_watch_failed_first_check_does_not_flood_later(tmp_path):
    cat = Catalog(tmp_path / "c.sqlite")
    url = "https://www.youtube.com/@x/videos"
    watch.add(cat, url)

    def boom(url, limit=50):
        raise RuntimeError("HTTP 429")
    assert watch.check(cat, expand=boom)["errors"]
    vids = [(f"https://www.youtube.com/watch?v=v{i}", f"V{i}") for i in range(5)]
    assert watch.check(cat, expand=fake_expand({url: vids}))["queued"] == 0         # still the first look
    assert watch.check(cat, expand=fake_expand({url: [("https://www.youtube.com/watch?v=new", "N")] + vids}))["queued"] == 1
    # an empty first listing is not a real look either
    u2 = "https://www.youtube.com/@y/videos"
    watch.add(cat, u2)
    assert watch.check(cat, expand=fake_expand({u2: []}), only=2)["queued"] == 0
    assert watch.check(cat, expand=fake_expand({u2: vids}), only=2)["queued"] == 0


# -- morning digest -----------------------------------------------------------------------

def test_digest_groups_by_channel_and_lists_failures(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    sid = watch.add(cat, "https://www.youtube.com/@x/videos", "This Old House")
    n1 = make_note(s, "videos/Home Repair/Drywall/a.md", title="Patch drywall", tldr="Use mesh for big holes in the wall.")
    n2 = make_note(s, "videos/Cooking/b.md", title="Pasta | fast", url="https://youtu.be/b", topic="Cooking")
    done_item(cat, "https://youtu.be/a", n1, origin=f"watch:{sid}")
    done_item(cat, "https://youtu.be/b", n2)
    done_item(cat, "https://youtu.be/c", None, status="failed", title="Broken video", error="HTTP 403")
    iid, _ = cat.enqueue("/c/lesson.md", None, course="Course A", lesson_rel="l.md")
    cat.update(iid, status="done", note_path=str(n1))
    date, text = digest.build(s, cat)
    assert "2 new note(s)" in text and "1 lesson or chapter note(s)" in text and "1 failed" in text
    assert text.index("## Channel: This Old House") < text.index("## Other")
    assert "[[a|Patch drywall]] (youtube, Chan) [howto]\n  Use mesh for big holes in the wall.\n  https://youtu.be/a" in text
    assert "[[b|Pasta - fast]]" in text and "- Course A: 1 note(s)" in text
    assert "Broken video: HTTP 403" in text and "spent today" in text
    old = digest.build(s, cat, now=datetime.now(timezone.utc) + timedelta(days=3))[1]
    assert "0 new note(s)" in old


def test_digest_write_never_overwrites_edit(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    p = digest.write(s, cat)
    assert p.parent.name == "digests" and p.name.endswith("Morning digest.md")
    p.write_text(p.read_text(encoding="utf-8") + "\nmy notes\n", encoding="utf-8")
    q = digest.write(s, cat)
    assert q != p and "my notes" in p.read_text(encoding="utf-8")


# -- Facebook Saved report ----------------------------------------------------------------

def test_saved_report_categories(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    u = {k: f"https://www.facebook.com/reel/{k}" for k in "kdtfwx"}
    assert saved.record(cat, [(v, f"title {k}") for k, v in u.items()]) == 6
    assert saved.record(cat, [(u["k"] + "?mibextid=zz", "again")]) == 0           # same link after clean-up
    good = make_note(s, "videos/Home Repair/good.md", title="Good one")
    thin = tmp_path / "thin.md"
    thin.write_text(THIN, encoding="utf-8")
    done_item(cat, u["k"], good)
    done_item(cat, u["d"], good, status="skipped", error="already done (same file)")
    done_item(cat, u["t"], thin)
    done_item(cat, u["f"], None, status="failed", error="needs a login: Cannot parse data")
    done_item(cat, u["w"], None, status="queued")                                  # u["x"] has no item at all
    rep = saved.report(s, cat)
    assert [len(rep[k]) for k in ("kept", "duplicate", "thin", "failed", "waiting")] == [1, 1, 1, 1, 2]
    assert rep["kept"][0]["title"] == "Good one" and rep["kept"][0]["note"] == "videos/Home Repair/good.md"
    assert "no real summary" in rep["thin"][0]["why"] and "needs a login" in rep["failed"][0]["why"]
    md = saved.markdown(rep)
    assert "- [ ] Good one -> [[good]]" in md and u["f"] in md and "6 saved link(s)" in md
    files = saved.write(s, cat)
    assert [f.name for f in files] == ["Facebook Saved clean-up.md", "Facebook Saved clean-up.csv"]
    assert files[1].read_text(encoding="utf-8").splitlines()[0] == "category,url,title,note,why"


def test_thin_reason():
    assert saved.thin_reason(THIN)
    good = NOTE.format(title="T", url="u", topic="x", tags="y", tldr="A long enough summary of what the video shows.", points="- a\n- b")
    assert saved.thin_reason(good) == ""
    one_point = NOTE.format(title="T", url="u", topic="x", tags="y", tldr="A long enough summary of what the video shows.", points="- a").replace("## Steps\n1. do it", "")
    assert "1 key point" in saved.thin_reason(one_point)


# -- business ideas -----------------------------------------------------------------------

class IdeaAI:
    def __init__(self, ideas_=None):
        self.prompts, self.ideas = [], ideas_ if ideas_ is not None else [
            {"idea": "List a 3D printed organizer on Etsy", "why": "the note says organizers sell"}]

    def chat_json(self, tier, messages, **kw):
        self.prompts.append(messages[0]["content"])
        return {"ideas": self.ideas}, AIResult(text="{}", model="deepseek/deepseek-flash",
                                               usage={"prompt_tokens": 1000, "completion_tokens": 100})


def biz_lib(tmp_path):
    s = settings(tmp_path)
    make_note(s, "videos/Business/Etsy/e.md", title="Etsy tips", topic="Business", tags="etsy, seo")
    make_note(s, "videos/Marketing/m.md", title="Email list", topic="Other", tags="email marketing")
    make_note(s, "videos/Cooking/c.md", title="Pasta", topic="Cooking", tags="pasta")
    make_note(s, "courses/Biz Course/lesson 1.md", title="lesson", topic="Business", tags="x")      # lesson: not read
    make_note(s, "courses/Biz Course/_Course Summary.md", title="Biz Course", topic="Business", tags="x")
    return s, Catalog(s.catalog_path)


def test_ideas_candidates_and_append_only_note(tmp_path):
    s, cat = biz_lib(tmp_path)
    assert ideas.candidates(s, cat) == ["videos/Business/Etsy/e.md", "videos/Marketing/m.md", "courses/Biz Course/_Course Summary.md"]
    ai = IdeaAI()
    rep = ideas.scan(s, ai, cat, limit=2)
    assert rep["asked"] == 2 and rep["ideas"] == 1 and rep["usd"] > 0           # the second note repeats the first idea
    path = s.library_dir / ideas.IDEAS_REL
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\ntitle: AllorNothingHQ ideas") and "- [ ] List a 3D printed organizer on Etsy \u2014 the note says organizers sell ([[e]])" in text
    assert "List a 3D printed organizer on Etsy" in ai.prompts[1] and "(none yet)" in ai.prompts[0]
    path.write_text(text.replace("- [ ] List", "- [x] List") + "\nmy own line\n", encoding="utf-8")
    ai2 = IdeaAI([{"idea": "Try a price test on the Etsy organizer", "why": ""}])
    rep = ideas.scan(s, ai2, cat)
    assert rep["asked"] == 1 and rep["candidates"] == 1 and ideas.candidates(s, cat) == []
    final = path.read_text(encoding="utf-8")
    assert "- [x] List a 3D printed" in final and "my own line" in final                    # earlier text untouched
    assert final.count("## Added") == 2 and "- [ ] Try a price test on the Etsy organizer ([[_Course Summary]])" in final
    assert "\n- List a 3D printed organizer on Etsy\n" in ai2.prompts[0]                    # ticked ideas count as known
    assert ideas.scan(s, ai2, cat)["asked"] == 0
    assert ideas.scan(s, ai2, cat, force=True)["asked"] == 3


def test_ideas_budget_and_no_ideas(tmp_path):
    s, cat = biz_lib(tmp_path)
    cat.add_spend(s.daily_usd_max, "x")
    ai = IdeaAI()
    assert ideas.scan(s, ai, cat)["stopped_by_budget"] and not ai.prompts
    s.daily_usd_max += 5
    rep = ideas.scan(s, IdeaAI([]), cat)
    assert rep["asked"] == 3 and rep["ideas"] == 0 and not (s.library_dir / ideas.IDEAS_REL).exists()


# -- scheduler ----------------------------------------------------------------------------

def test_automation_tick_runs_each_job_once(tmp_path, monkeypatch):
    s, cat = biz_lib(tmp_path)
    s.digest_hour, s.watch_every_hours, s.backup_keep = 0, 6, 0
    watch.add(cat, "https://www.youtube.com/@x/videos")
    monkeypatch.setattr(intake, "expand_playlist", lambda url, limit=50, since="": [])
    monkeypatch.setattr(watch, "check", lambda cat, **kw: {"checked": 1, "queued": 0, "errors": [], "per_source": {}})
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    ai = IdeaAI()
    msgs = automation.tick(s, ai, now=now)
    assert any(m.startswith("watch:") for m in msgs) and any(m.startswith("ideas:") for m in msgs)
    assert any(m.startswith("digest:") for m in msgs)
    assert [m for m in automation.tick(s, ai, now=now + timedelta(minutes=10)) if not m.startswith("weekly")] == []                     # nothing due again
    later = automation.tick(s, ai, now=now + timedelta(hours=7))
    assert [m[:6] for m in later if not m.startswith("weekly")] == ["watch:"]
    s.digest_hour = -1
    assert [m[:6] for m in automation.tick(s, ai, now=now + timedelta(days=2, hours=7)) if not m.startswith("weekly")] == ["watch:"]   # digest off


def test_automation_without_ai_still_writes_digest(tmp_path):
    s = settings(tmp_path)
    s.digest_hour, s.backup_keep = 0, 0
    msgs = automation.tick(s, None, now=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
    assert msgs == ["digest: nothing new, no note written"] and not (s.library_dir / "digests").exists()
    cat = Catalog(s.catalog_path)
    done_item(cat, "https://youtu.be/q", make_note(s, "videos/x/q.md"))
    s.digest_hour = 0
    cat.kv_set("digest_last", "")
    msgs = [m for m in automation.tick(s, None, now=datetime.now(timezone.utc)) if not m.startswith("weekly")]
    assert len(msgs) == 1 and msgs[0].startswith("digest: ") and "Morning digest.md" in msgs[0]


# -- web ----------------------------------------------------------------------------------

def test_web_pages(tmp_path, monkeypatch):
    s, cat = biz_lib(tmp_path)
    app = web.create_app(s, start_worker=False)
    app.state.control._ai, app.state.control._ai_made = IdeaAI(), True
    c = claim(app)
    for path in ("/watch", "/saved", "/ideas"):
        assert c.get(path).status_code == 200
    assert "no Saved links yet" in c.get("/saved").text
    r = c.post("/watch/add", data={"url": "nonsense"})
    assert r.status_code == 303 and "channel" in r.headers["location"]
    c.post("/watch/add", data={"url": "https://www.youtube.com/@x", "name": "X <b>", "backfill": "1"})
    assert "X &lt;b&gt;" in c.get("/watch").text
    monkeypatch.setattr(intake, "expand_playlist", lambda url, limit=50, since="": [("https://www.youtube.com/watch?v=q", "Q")])
    r = c.post("/watch/check")
    assert r.status_code == 303 and "1%20new%20video" in r.headers["location"]
    assert c.post("/watch/digest").status_code == 303
    assert list((s.library_dir / "digests").glob("*.md"))
    r = c.post("/ideas/scan")
    assert r.status_code == 303 and "3%20note" in r.headers["location"]
    assert "List a 3D printed organizer on Etsy" in c.get("/ideas").text
    saved.record(Catalog(s.catalog_path), [("https://www.facebook.com/reel/9", "Reel 9")])
    assert "Reel 9" in c.get("/saved").text
    assert c.post("/saved/write").status_code == 303 and (s.library_dir / "reports/Facebook Saved clean-up.md").exists()
    sid = watch.sources_list(Catalog(s.catalog_path))[0]["id"]
    assert c.post(f"/watch/{sid}/remove").status_code == 303 and watch.sources_list(Catalog(s.catalog_path)) == []


# -- CLI ----------------------------------------------------------------------------------

def test_cli_watch_digest_saved_ideas(tmp_path, monkeypatch, capsys):
    from summary_hub import cli
    for k in ("OMNIROUTE_API_KEY", "AIHUB_API_KEY", "UC_OMNIROUTE_APIKEY", "UC_AI_HUB_PI_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    assert cli.main(["watch", "add", "https://www.youtube.com/@x", "--name", "Ex"]) == 0
    assert cli.main(["watch", "add", "nope"]) == 2
    assert cli.main(["watch", "list"]) == 0 and "Ex" in capsys.readouterr().out
    assert cli.main(["digest"]) == 0 and "Morning digest" in capsys.readouterr().out
    assert cli.main(["saved"]) == 2 and "import-facebook" in capsys.readouterr().out
    assert cli.main(["ideas", "scan"]) == 2 and "API key" in capsys.readouterr().out
    assert cli.main(["ideas", "show"]) == 0
    assert cli.main(["watch", "remove", "1"]) == 0 and "removed" in capsys.readouterr().out


def test_split_front_survives_bom():
    from summary_hub.search import split_front
    front, body = split_front("\ufeff---\ntitle: A\n---\n# A\n")
    assert front == {"title": "A"} and body.startswith("# A")
