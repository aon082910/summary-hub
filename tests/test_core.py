import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from summary_hub import library, media, pipeline, sources
from summary_hub.ai import AIClient, AIError, extract_json
from summary_hub.config import ModelRef, load_settings

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def settings(tmp_path, **tiers):
    s = load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "k", "AIHUB_API_KEY": "k2"})
    if tiers:
        s.tiers.update(tiers)
    return s


# -- config ----------------------------------------------------------------

def test_defaults_load_and_blocklist(tmp_path):
    s = settings(tmp_path)
    assert s.tiers["video"][0].model == "summary-video"
    assert "Other" in s.topics
    for refs in s.tiers.values():
        for r in refs:
            assert not r.model.startswith(("opencode-go/", "dva/", "cxa/"))


def test_blocked_model_rejected(tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "models.yaml").write_text(
        "endpoints: {omniroute: http://x}\nblocked_prefixes: [opencode-go/]\n"
        "tiers:\n  writer:\n    - {endpoint: omniroute, model: opencode-go/kimi-k3.1-pro}\n")
    with pytest.raises(ValueError, match="blocked"):
        load_settings({"SUMMARY_HUB_CONFIG": str(cfg)})


# -- ai client --------------------------------------------------------------

def test_chat_falls_back_on_error_and_empty(tmp_path):
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body["model"])
        if body["model"] == "a":
            return httpx.Response(429, json={"error": "rate"})
        if body["model"] == "b":
            return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 3}})

    s = settings(tmp_path, writer=[ModelRef("omniroute", m) for m in ("a", "b", "c")])
    ai = AIClient(s, transport=httpx.MockTransport(handler))
    res = ai.chat("writer", [{"role": "user", "content": "hi"}])
    assert res.text == "ok" and res.model == "c" and calls == ["a", "b", "c"]
    assert res.attempts == ["a: HTTP 429", "b: empty answer"]


def test_chat_json_moves_on_after_bad_json(tmp_path):
    def handler(req):
        m = json.loads(req.content)["model"]
        text = "not json" if m == "a" else '```json\n{"x": 1}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    s = settings(tmp_path, writer=[ModelRef("omniroute", "a"), ModelRef("omniroute", "b")])
    data, res = AIClient(s, transport=httpx.MockTransport(handler)).chat_json("writer", [])
    assert data == {"x": 1} and res.model == "b"


def test_all_fail_raises(tmp_path):
    s = settings(tmp_path, writer=[ModelRef("omniroute", "a")])
    ai = AIClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(AIError, match="every model failed"):
        ai.chat("writer", [])


def test_transcribe_sends_fields_before_file(tmp_path):
    seen = {}

    def handler(req):
        body = req.content
        seen["order"] = body.index(b'name="language"') < body.index(b'name="file"')
        return httpx.Response(200, json={"text": " hello "})

    s = settings(tmp_path, stt=[ModelRef("local", "whisper"), ModelRef("omniroute", "cohere/x")])
    res = AIClient(s, transport=httpx.MockTransport(handler)).transcribe(b"RIFF")
    assert res.text == "hello" and seen["order"]


def test_chat_reads_sse_stream(tmp_path):
    sse = (
        'data: {"model":"gemini-3.1-flash-lite","choices":[{"delta":{"content":"Hel"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
        'data: {"choices":[],"usage":{"total_tokens":7}}\n\n'
        'data: [DONE]\n\n'
    )

    def handler(req):
        assert json.loads(req.content)["stream"] is True
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    s = settings(tmp_path, video=[ModelRef("omniroute", "summary-video")])
    res = AIClient(s, transport=httpx.MockTransport(handler)).chat("video", [])
    assert res.text == "Hello"
    assert res.model == "summary-video:gemini-3.1-flash-lite"
    assert res.usage == {"total_tokens": 7}


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Here:\n```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('text {"a": 3} more') == {"a": 3}
    with pytest.raises(ValueError):
        extract_json("nothing")


# -- library ------------------------------------------------------------------

def test_safe_name_and_topic():
    assert library.safe_name('a/b:c*"d"?') == "a b c d"
    assert library.pick_topic("cooking", ["Cooking", "Other"]) == "Cooking"
    assert library.pick_topic("Space Lasers", ["Cooking", "Other"]) == "Other"


def test_note_path_unique(tmp_path):
    kw = dict(topic="Cooking", subtopic="Pasta", published="2026-12-17", title="Best: pasta?", platform="youtube")
    p1 = library.note_path(tmp_path, **kw)
    assert p1 == tmp_path / "videos" / "Cooking" / "Pasta" / "2026-12-17 Best pasta (youtube).md"
    p1.parent.mkdir(parents=True)
    p1.write_text("x")
    assert library.note_path(tmp_path, **kw).name.endswith("(youtube) 2.md")


def test_render_note_sections():
    md = library.render_note(
        meta={"url": "https://y.t/1", "platform": "youtube", "published": "2026-12-17", "duration": 75,
              "watched_with": "gemini/x", "summary_model": "deepseek/y"},
        note={"title": "T", "tldr": "short", "topic": "Cooking", "subtopic": "Pasta", "tags": ["a"],
              "key_points": ["k1"], "steps": ["1. boil", "salt"], "on_screen": [], "quotes": ["q"]},
        transcript="hello world")
    assert md.startswith("---\ntitle: T")
    assert "duration: 00:01:15" in md
    assert "1. boil\n2. salt" in md
    assert "What is shown on screen" not in md
    assert "<details>" in md and "hello world" in md


def test_catalog_roundtrip(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    i = cat.start("https://x", "k1")
    assert cat.find_done(url_key="k1") is None
    cat.update(i, status="done", file_hash="h", models=["m"], note_path="n.md")
    assert cat.find_done(url_key="k1")["note_path"] == "n.md"
    assert cat.find_done(file_hash="h")["id"] == i
    cat.close()


# -- sources --------------------------------------------------------------

def test_vtt_to_text_dedupes():
    vtt = "WEBVTT\nKind: captions\n\n00:00:00.000 --> 00:00:01.000\n<c>Hello</c> there\n\n" \
          "00:00:01.000 --> 00:00:02.000\nHello there\n\n00:00:02.000 --> 00:00:03.000\nworld\n"
    assert sources.vtt_to_text(vtt) == "Hello there world"


def test_url_detection():
    assert sources.is_url("https://www.facebook.com/reel/123")
    assert not sources.is_url(r"C:\videos\a.mp4")


# -- media ----------------------------------------------------------------------

def test_bitrate_math():
    assert media.video_kbps_for(60, 2_500_000) == int(2_500_000 * 8 * 0.9 / 60 / 1000 - 32)
    assert media.video_kbps_for(0, 1) == 0


def make_clip(path: Path, seconds: int, size="320x240"):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440",
                    "-t", str(seconds), "-c:v", "libx264", "-b:v", "3000k", "-c:a", "aac", str(path)], check=True)
    return path


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_shrink_and_chunks(tmp_path):
    src = make_clip(tmp_path / "big.mp4", 20, "1280x720")
    assert src.stat().st_size > 2_000_000
    out = media.shrink_for_inline(src, tmp_path / "small.mp4", 20, 1_000_000)
    assert out and out.stat().st_size <= 1_000_000
    assert media.probe(out).has_video
    assert media.shrink_for_inline(src, tmp_path / "x.mp4", 20, 50_000) is None
    chunks = media.audio_chunks(src, tmp_path / "a", chunk_seconds=8)
    assert len(chunks) == 3


# -- pipeline (mocked AI) -----------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_process_local_short_video(tmp_path):
    clip = make_clip(tmp_path / "My_clip.mp4", 3)

    def handler(req):
        body = json.loads(req.content)
        if body["model"] == "summary-video":
            content = json.dumps({"transcript": "the word is pineapple", "on_screen_text": ["SLIDE 7"],
                                  "visual_steps": [], "key_points": ["k"], "is_howto": False})
        else:
            content = json.dumps({"title": "Pineapple test", "tldr": "A test.", "topic": "cooking",
                                  "subtopic": "Fruit", "tags": ["test"], "key_points": ["k"], "steps": [],
                                  "on_screen": ["SLIDE 7"], "quotes": [], "skill_candidate": False})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    s = settings(tmp_path)
    ai = AIClient(s, transport=httpx.MockTransport(handler))
    cat = library.Catalog(s.catalog_path)
    out = pipeline.process(s, ai, cat, str(clip))
    assert out.status == "done", out.message
    assert out.note_path.parent == s.library_dir / "videos" / "Cooking" / "Fruit"
    text = out.note_path.read_text(encoding="utf-8")
    assert "pineapple" in text and "watched_with: summary-video" in text
    assert clip.exists()  # local files are never deleted
    again = pipeline.process(s, ai, cat, str(clip))
    assert again.status == "skipped"
    cat.close()


def test_blocked_model_behind_combo_is_dropped(tmp_path):
    def handler(req):
        m = json.loads(req.content)["model"]
        used = "opencode-go/kimi-k3.1-pro" if m == "summary-text" else "deepseek-flash"
        return httpx.Response(200, json={"model": used, "choices": [{"message": {"content": "x"}}]})

    s = settings(tmp_path, writer=[ModelRef("omniroute", "summary-text"), ModelRef("aihub", "auto:smart")])
    res = AIClient(s, transport=httpx.MockTransport(handler)).chat("writer", [])
    assert res.model == "deepseek-flash"
    assert "blocked model" in res.attempts[0]
