import json
from pathlib import Path

import httpx
import pytest

from summary_hub import courses, library, media, pipeline, runner, skills, sources
from summary_hub.ai import AIClient, AIError
from test_core import HAS_FFMPEG, make_clip
from test_p2 import settings


def fake_ai(calls: list):
    """Answer by prompt type, so one mock serves every stage of the pipeline."""
    def handler(req):
        if req.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "spoken words"})
        body = json.loads(req.content)
        msg = body["messages"][0]["content"]
        text = msg if isinstance(msg, str) else msg[0]["text"]
        if text.startswith("These are still frames"):
            kind, out = "frames", {"frames": [{"time": "00:00:01", "text": "slide: Step one"}]}
        elif text.startswith("Summarize this part"):
            kind, out = "section", {"summary": "part", "points": ["p"]}
        elif text.startswith("You are writing the summary page for a course"):
            kind, out = "course", {"title": "Mini Course", "overview": "Teaches X.", "topic": "Other",
                                   "tags": ["x"], "outcomes": ["do x"], "skill_worthy": True,
                                   "module_summaries": [{"module": "M1", "summary": "s"}],
                                   "key_concepts": [{"term": "x", "meaning": "y"}]}
        elif text.startswith("Write a Claude Code skill"):
            kind, out = "skill", {"name": "Do X Method", "title": "Do X",
                                  "description": "Runs the X method. Use when doing X.",
                                  "steps": ["Open it [ref: L1]", "Invent things [ref: none]"],
                                  "gotchas": ["careful"], "when_not": ["made-up case"]}
        elif text.startswith("Check each numbered step"):
            kind, out = "verify", {"checks": [{"step": 1, "supported": True, "why": "L1"},
                                              {"step": 2, "supported": False, "why": "not in notes"},
                                              {"step": 3, "supported": True, "why": "L1"},
                                              {"step": "4", "supported": False, "why": "not in notes"}]}
        elif text.startswith("You are watching") or body["model"] == "summary-video":
            kind, out = "watch", {"transcript": "t", "key_points": ["k"]}
        else:
            kind, out = "write", {"title": "Lesson", "tldr": "x", "topic": "Other", "subtopic": "Tests",
                                  "tags": ["t"], "key_points": ["k"], "steps": [], "on_screen": [], "quotes": [],
                                  "chapters": [{"time": "00:00:00-00:10:00", "title": "Intro", "summary": "s"}]}
        calls.append(kind)
        return httpx.Response(200, json={"model": "deepseek-flash",
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 100},
                                         "choices": [{"message": {"content": json.dumps(out)}}]})
    return httpx.MockTransport(handler)


# -- media -----------------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_keyframes(tmp_path):
    clip = make_clip(tmp_path / "c.mp4", 6)
    frames = media.keyframes(clip, tmp_path / "frames", 6, min_gap=1)
    assert 1 <= len(frames) <= 60
    assert all(p.exists() and p.suffix == ".jpg" for _, p in frames)
    assert [t for t, _ in frames] == sorted(t for t, _ in frames)


def test_timestamp():
    assert media.timestamp(3725.4) == "01:02:05"


# -- courses ----------------------------------------------------------------------

def make_course(root: Path, clip_maker=None) -> Path:
    c = root / "My Course"
    (c / "Module 10 - End").mkdir(parents=True)
    (c / "Module 2 - Start").mkdir(parents=True)
    (c / "_extras").mkdir()
    (c / "Module 2 - Start" / "1 Notes.md").write_text("# Lesson one\nOpen it first.")
    (c / "Module 10 - End" / "readme.html").write_text("<html><script>x</script><p>Wrap up &nbsp;now</p></html>")
    (c / "_extras" / "skip.md").write_text("no")
    if clip_maker:
        clip_maker(c / "Module 2 - Start" / "2 Demo.mp4")
        (c / "Module 2 - Start" / "2 Demo.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nhello demo\n")
        (c / "Module 2 - Start" / "2 Demo.txt").write_text("transcript of the demo")
    return c


def test_lesson_files_natural_order_and_skips(tmp_path):
    c = make_course(tmp_path, clip_maker=lambda p: p.write_bytes(b"v"))
    rels = [p.relative_to(c).as_posix() for p in courses.lesson_files(c)]
    assert rels == ["Module 2 - Start/1 Notes.md", "Module 2 - Start/2 Demo.mp4", "Module 10 - End/readme.html"]


def test_sibling_captions_and_html_lesson(tmp_path):
    c = make_course(tmp_path, clip_maker=lambda p: p.write_bytes(b"v"))
    item = sources.local_item(c / "Module 2 - Start" / "2 Demo.mp4")
    assert item.captions == "hello demo"
    assert sources.read_text_lesson(c / "Module 10 - End" / "readme.html") == "Wrap up now"


def test_add_course_dedupes_and_ready(tmp_path):
    cat = library.Catalog(tmp_path / "c.sqlite")
    c = make_course(tmp_path)
    first = courses.add_course(cat, c)
    assert (first["lessons"], first["queued"]) == (2, 2)
    again = courses.add_course(cat, c)
    assert (again["queued"], again["open"]) == (0, 2)
    assert cat.courses_ready() == []
    for row in cat.course_lessons("My Course"):
        cat.update(row["id"], status="done")
    assert cat.courses_ready() == ["My Course"]


def test_lesson_path_mirrors_course(tmp_path):
    p = library.lesson_path(tmp_path, "My: Course", "Module 2/3 Intro?.mp4")
    assert p == tmp_path / "courses" / "My Course" / "Module 2" / "3 Intro.md"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_course_end_to_end(tmp_path, monkeypatch):
    calls: list = []
    real = runner.AIClient
    monkeypatch.setattr(runner, "AIClient", lambda s: real(s, transport=fake_ai(calls)))
    s = settings(tmp_path)
    cat = library.Catalog(s.catalog_path)
    c = make_course(tmp_path / "src", clip_maker=lambda p: make_clip(p, 2))
    courses.add_course(cat, c)
    stats = runner.run(s, workers=2)
    assert (stats.done, stats.failed, stats.courses) == (3, 0, 1)
    out = library.course_dir(s.library_dir, "My Course")
    assert (out / "Module 2 - Start" / "1 Notes.md").exists()
    assert (out / "Module 2 - Start" / "2 Demo.md").exists()
    assert (out / "Module 10 - End" / "readme.md").exists()
    summary = (out / courses.SUMMARY_NAME).read_text(encoding="utf-8")
    assert "# Mini Course" in summary and "](<Module 2 - Start/1 Notes.md>)" in summary
    lesson = (out / "Module 2 - Start" / "1 Notes.md").read_text(encoding="utf-8")
    assert "course: My Course" in lesson and "## Chapters" in lesson
    # skill_worthy course -> draft skill, unsupported step dropped by the check
    draft = skills.drafts_dir(s) / "do-x-method"
    text = (draft / "SKILL.md").read_text(encoding="utf-8")
    assert "Open it" in text and "Invent things" not in text
    assert "careful" in text and "made-up case" not in text and "When not to use" not in text
    assert cat.course_get("My Course")["skill_name"] == "do-x-method"
    assert cat.course_get("My Course")["status"] == "summarized"
    assert calls.count("course") == 1 and calls.count("skill") == 1 and calls.count("verify") == 1


# -- long videos ----------------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg missing")
def test_long_path_sections_and_frames(tmp_path):
    calls: list = []
    s = settings(tmp_path)
    ai = AIClient(s, transport=fake_ai(calls))
    clip = make_clip(tmp_path / "c.mp4", 4)
    item = sources.SourceItem(path=clip, title="t", platform="local", captions="word " * 12000, duration=4)
    analysis, transcript, used = pipeline.analyze_long(ai, s, item, media.probe(clip), tmp_path / "w",
                                                       pipeline.Spend())
    assert used[0] == "captions" and "frames" in analysis and "sections" in analysis
    assert "transcript" not in analysis and len(transcript) > 50000
    assert calls.count("section") >= 2 and calls.count("frames") == 1


def test_local_stt_fallback(tmp_path, monkeypatch):
    from summary_hub import local_stt
    s = settings(tmp_path)

    def broken(req):
        return httpx.Response(500, text="down")
    ai = AIClient(s, transport=httpx.MockTransport(broken))
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    monkeypatch.setattr(local_stt, "available", lambda: True)
    monkeypatch.setattr(local_stt, "transcribe", lambda p: "local words")
    assert pipeline.transcribe_any(ai, s, wav) == ("local words", local_stt.MODEL_LABEL)
    monkeypatch.setattr(local_stt, "available", lambda: False)
    with pytest.raises(AIError):
        pipeline.transcribe_any(ai, s, wav)


# -- skills ----------------------------------------------------------------------

def test_slug_and_render():
    assert skills.slug("Do X: The Method!") == "do-x-the-method"
    md = skills.render_skill("do-x", {"title": "Do X", "description": "Does x: fast. Use when x.",
                                      "steps": ["1. First", "Second"]}, ["Note A"])
    assert md.startswith("---\nname: do-x\ndescription: 'Does x: fast. Use when x.'\n---")
    assert "1. First\n2. Second" in md and "- Note A" in md


def test_build_from_notes_and_approve(tmp_path):
    calls: list = []
    s = settings(tmp_path)
    ai = AIClient(s, transport=fake_ai(calls))
    n = tmp_path / "notes"
    n.mkdir()
    (n / "a.md").write_text("---\ntitle: Note A\nsource: https://x/a\n---\n# A\nOpen it.\n## Transcript\nlong")
    notes, refs = skills.notes_from_paths([n])
    assert "Open it" in notes and "long" not in notes and refs == ["Note A (https://x/a)"]
    folder, rep = skills.build(s, ai, source="notes", notes=notes, refs=refs)
    assert rep["steps_kept"] == 1 and [d["part"] for d in rep["steps_dropped"]] == ["steps", "when_not"]
    assert skills.check_draft(folder) == []
    lib = tmp_path / "AI Skills"
    lib.mkdir()
    (lib / "INDEX.md").write_text("# Skill library index\n\n## ads\n- [a](a/SKILL.md) x\n")
    dst = skills.approve(s, "do-x-method", lib)
    assert (dst / "SKILL.md").exists()
    assert json.loads((dst / "_source.json").read_text())["author"] == "Summary-Hub"
    index = (lib / "INDEX.md").read_text()
    assert "## summary-hub\n- [do-x-method](do-x-method/SKILL.md)" in index
    with pytest.raises(ValueError):
        skills.approve(s, "do-x-method", lib)            # exists: needs --replace
    skills.approve(s, "do-x-method", lib, replace=True)
    assert (lib / "INDEX.md").read_text().count("[do-x-method]") == 1
    (lib / "other").mkdir()
    (lib / "other" / "SKILL.md").write_text("x")
    (skills.drafts_dir(s) / "other").mkdir()
    for f in ("SKILL.md", "_build.json"):
        (skills.drafts_dir(s) / "other" / f).write_text((folder / f).read_text().replace("do-x-method", "other"))
    with pytest.raises(ValueError, match="not made by Summary-Hub"):
        skills.approve(s, "other", lib, replace=True)
