import json
import zipfile
from pathlib import Path

import httpx
import pytest

from summary_hub import intake, library, pipeline, runner
from summary_hub.ai import AIClient
from summary_hub.config import cost_usd, load_settings
from test_core import HAS_FFMPEG, make_clip


def settings(tmp_path):
    return load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "k", "AIHUB_API_KEY": "k"})


# -- catalog queue ------------------------------------------------------------

def test_enqueue_dedupes_and_claims_in_order(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    a, st = cat.enqueue("https://x/1", "k1")
    assert st == "queued"
    assert cat.enqueue("https://x/1", "k1") == (None, "open")
    b, _ = cat.enqueue("https://x/2", "k2")
    row = cat.claim()
    assert row["id"] == a and row["status"] == "running" and row["attempts"] == 1
    cat.update(a, status="done", note_path="n.md")
    assert cat.enqueue("https://x/1", "k1") == (None, "done")
    assert cat.claim()["id"] == b
    assert cat.claim() is None


def test_fail_retries_then_gives_up(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    i, _ = cat.enqueue("https://x/1", "k1")
    for attempt in range(1, library.MAX_ATTEMPTS + 1):
        cat.update(i, status="running", attempts=attempt, next_try=None)
        state = cat.fail(i, "boom", retry=True)
        assert state == ("retry" if attempt < library.MAX_ATTEMPTS else "failed")
    row = cat.get(i)
    assert row["status"] == "failed" and row["finished"]


def test_retry_waits_for_next_try(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    i, _ = cat.enqueue("https://x/1", "k1")
    cat.claim()
    cat.fail(i, "429", retry=True)
    assert cat.claim() is None
    assert cat.pending_count() == (0, 1)


def test_requeue_running_and_spend(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    i, _ = cat.enqueue("https://x/1", "k1")
    cat.claim()
    assert cat.requeue_running() == 1
    assert cat.get(i)["status"] == "queued"
    cat.update(i, status="done", cost_usd=0.012)
    assert cat.spent_today() == pytest.approx(0.012)


def test_old_p1_database_is_migrated(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "old.sqlite")
    db.executescript(library.SCHEMA)
    db.execute("insert into items(source,status,created,updated) values('a','done','t','t')")
    db.commit()
    db.close()
    cat = library.Catalog(tmp_path / "old.sqlite")
    row = cat.rows()[0]
    assert row["attempts"] == 0 and row["origin"] == "cli"


def test_cost_usd(tmp_path):
    s = settings(tmp_path)
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
    assert cost_usd(s, "summary-text:deepseek-flash", usage) == pytest.approx(1.5)
    assert cost_usd(s, "summary-video:gemini-3.1-flash-lite", usage) == 0
    assert cost_usd(s, "deepseek-v4-pro", {}) == 0


# -- intake -----------------------------------------------------------------------

def test_clean_url_drops_tracking_only():
    assert intake.clean_url("https://www.facebook.com/reel/123?mibextid=abc&s=1") == "https://www.facebook.com/reel/123"
    assert intake.clean_url("https://www.youtube.com/watch?v=abc&si=zz&t=10") == "https://www.youtube.com/watch?v=abc&t=10"
    assert intake.clean_url("https://youtu.be/abc).") == "https://youtu.be/abc"


def test_read_link_list_handles_csv_and_comments():
    text = "# my list\nhttps://a.com/1\n\"title\",https://fb.watch/xyz/,2026\nC:\\videos\\a.mp4\n"
    assert intake.read_link_list(text) == [("https://a.com/1", ""), ("https://fb.watch/xyz/", ""),
                                           ("C:\\videos\\a.mp4", "")]


def test_playlist_detection():
    assert intake.is_playlist("https://www.youtube.com/playlist?list=PL123")
    assert intake.is_playlist("https://www.youtube.com/@ThisOldHouse")
    assert intake.is_playlist("https://www.youtube.com/@ThisOldHouse/videos")
    assert not intake.is_playlist("https://www.youtube.com/watch?v=abc")
    assert not intake.is_playlist("https://www.facebook.com/reel/123")


def test_facebook_export_zip(tmp_path):
    saved = {"saves_v2": [
        {"timestamp": 1, "title": "Joseph saved Tasty\u00c3\u00a9's reel",
         "attachments": [{"data": [{"external_context": {"url": "https://www.facebook.com/reel/111?mibextid=x"}}]}]},
        {"timestamp": 2, "title": "a link", "attachments": [{"data": [{"external_context": {
            "url": "https://example.com/article"}}]}]},
        {"timestamp": 3, "title": "yt", "attachments": [{"data": [{"external_context": {
            "url": "https://www.youtube.com/watch?v=abc"}}]}]},
        {"timestamp": 4, "title": "video", "attachments": [{"data": [{"external_context": {
            "url": "https://www.facebook.com/SomePage/videos/222/"}}]}]},
    ]}
    z = tmp_path / "facebook-export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("your_facebook_activity/saved_items_and_collections/your_saved_items.json", json.dumps(saved))
        f.writestr("your_facebook_activity/posts/your_posts.json",
                   json.dumps({"x": "https://www.facebook.com/reel/999"}))
    links, ignored = intake.parse_facebook_export(z)
    urls = [u for u, _ in links]
    assert urls == ["https://www.facebook.com/reel/111", "https://www.youtube.com/watch?v=abc",
                    "https://www.facebook.com/SomePage/videos/222/"]
    assert ignored == 1
    assert links[0][1] == "Joseph saved Tasty\u00e9's reel"  # mojibake fixed
    links_all, _ = intake.parse_facebook_export(z, only_saved=False)
    assert "https://www.facebook.com/reel/999" in [u for u, _ in links_all]


def test_facebook_export_html(tmp_path):
    p = tmp_path / "your_saved_items.html"
    p.write_text('<a href="https://www.facebook.com/watch/?v=555&amp;ref=sharing">v</a>'
                 '<a href="https://www.facebook.com/groups/1/about">g</a>')
    links, ignored = intake.parse_facebook_export(p)
    assert [u for u, _ in links] == ["https://www.facebook.com/watch/?v=555"]
    assert ignored == 1


def test_enqueue_many_skips_dupes_and_missing_files(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    res = intake.enqueue_many(cat, [("https://fb.watch/1?mibextid=z", ""), ("https://fb.watch/1", ""),
                                    (str(f), ""), (str(tmp_path / "missing.mp4"), "")], "list")
    assert (res.queued, res.already_queued, res.ignored) == (2, 1, 1)


def test_scan_inbox_waits_for_stable_size(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    inbox = tmp_path / "Processing"
    (inbox / "_work").mkdir(parents=True)
    (inbox / "_work" / "x.mp4").write_bytes(b"x")
    (inbox / "courses" / "C1").mkdir(parents=True)
    (inbox / "courses" / "C1" / "l1.mp4").write_bytes(b"x")
    clip = inbox / "clip.mp4"
    clip.write_bytes(b"abc")
    (inbox / "links.txt").write_text("https://youtu.be/a\nhttps://youtu.be/b\n")
    first = intake.scan_inbox(cat, inbox)
    assert first.queued == 0            # first sighting: wait one scan
    second = intake.scan_inbox(cat, inbox)
    assert second.queued == 4           # clip + 2 links + 1 course lesson
    third = intake.scan_inbox(cat, inbox)
    assert third.queued == 0            # already known
    origins = sorted(r["origin"] for r in cat.rows())
    assert origins == ["course", "inbox", "inbox-list", "inbox-list"]


# -- pipeline -------------------------------------------------------------------

def test_error_classification():
    from summary_hub.ai import AIError
    assert pipeline.classify_error(AIError("x"))[0] is True

    class DownloadError(Exception):
        pass

    retry, msg = pipeline.classify_error(DownloadError("ERROR: [facebook] 1: Cannot parse data"))
    assert retry is False and "SUMMARY_HUB_COOKIES" in msg
    assert pipeline.classify_error(DownloadError("HTTP Error 503"))[0] is True
    assert pipeline.classify_error(DownloadError("unable to download video data: HTTP Error 403: Forbidden"))[0] is True
    assert pipeline.classify_error(ValueError("bad"))[0] is False


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_watch_uses_captions_prompt(tmp_path):
    clip = make_clip(tmp_path / "c.mp4", 2)
    seen = {}

    def handler(req):
        body = json.loads(req.content)
        seen["text"] = body["messages"][0]["content"][0]["text"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"key_points": ["k"]}'}}]})

    ai = AIClient(settings(tmp_path), transport=httpx.MockTransport(handler))
    data, _, _ = pipeline.watch_short(ai, clip, captions="hello from captions")
    assert "Known captions" in seen["text"] and "hello from captions" in seen["text"]
    assert data["transcript"] == "hello from captions"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_runner_processes_queue_in_parallel(tmp_path, monkeypatch):
    clips = [make_clip(tmp_path / f"clip{i}.mp4", 2 + i) for i in range(3)]

    def handler(req):
        body = json.loads(req.content)
        if body["model"] == "summary-video":
            content = {"transcript": "t", "key_points": ["k"]}
        else:
            content = {"title": "Clip", "tldr": "x", "topic": "Other", "subtopic": "Tests", "tags": ["t"],
                       "key_points": ["k"], "steps": [], "on_screen": [], "quotes": []}
        return httpx.Response(200, json={"model": "deepseek-flash", "usage": {"prompt_tokens": 1000,
                                                                              "completion_tokens": 1000},
                                         "choices": [{"message": {"content": json.dumps(content)}}]})

    real = runner.AIClient
    monkeypatch.setattr(runner, "AIClient", lambda s: real(s, transport=httpx.MockTransport(handler)))
    s = settings(tmp_path)
    cat = library.Catalog(s.catalog_path)
    intake.enqueue_many(cat, [(str(c), "") for c in clips], "cli")
    stats = runner.run(s, workers=2)
    assert (stats.done, stats.failed) == (3, 0)
    assert all(r["status"] == "done" for r in cat.rows())
    assert cat.spent_today() > 0
    notes = list((s.library_dir / "videos" / "Other" / "Tests").glob("*.md"))
    assert len(notes) == 3


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_runner_stops_at_budget(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.daily_usd_max = 0.001
    cat = library.Catalog(s.catalog_path)
    i, _ = cat.enqueue("https://x/old", "k0")
    cat.update(i, status="done", cost_usd=0.5)
    clip = make_clip(tmp_path / "c.mp4", 2)
    intake.enqueue_many(cat, [(str(clip), "")], "cli")
    stats = runner.run(s, workers=1)
    assert stats.stopped_for_budget and stats.done == 0
    assert cat.pending_count() == (1, 0)
