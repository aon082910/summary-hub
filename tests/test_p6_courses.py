"""P6 group 4: course progress and retry, skill reference files, SOP-Hub link."""
import json
from pathlib import Path

import httpx
import pytest

from summary_hub import cli, courses, generated, runner, skills, sophub, web
from summary_hub.ai import AIResult
from summary_hub.config import load_settings
from summary_hub.library import Catalog
from test_p2 import settings
from test_p5 import claim

LESSON = """---
title: {title}
source: https://x/{n}
note_type: {nt}
---
# {title}

**TL;DR:** {title} in short.

## Tools and materials
- trowel
- mud

## Steps
1. [01:05](https://youtu.be/a&t=65s) Spread the mud thin. It dries fast.
2. Sand it smooth.

## Checklist
- [ ] dust gone

## Transcript
SECRET TRANSCRIPT
"""


def lesson(cat, s, course, rel, status="done", title=None, nt="howto"):
    title = title or Path(rel).stem
    p = s.library_dir / "courses" / course / rel.replace(".mp4", ".md")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(LESSON.format(title=title, n=abs(hash(rel)) % 999, nt=nt), encoding="utf-8")
    iid, _ = cat.enqueue(f"/in/{rel}", None, origin="course", course=course, lesson_rel=rel)
    cat.update(iid, status=status, note_path=str(p) if status == "done" else None,
               error="boom: it broke" if status == "failed" else None, cost_usd=0.001)
    return iid


def make_course(s, cat, rels, name="Plaster", status="lessons"):
    cat.course_upsert(name, "/in")
    cat.course_update(name, status=status)
    return {rel: lesson(cat, s, name, rel, "failed" if rel.startswith("BAD") or "/BAD" in rel else "done") for rel in rels}


# -- progress and retry --------------------------------------------------------------------

def test_progress_groups_by_module_and_retry_reopens_summary(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    ids = make_course(s, cat, ["Module 1/a.mp4", "Module 1/BAD b.mp4", "Module 2/c.mp4"], status="summarized")
    p = courses.progress(s, cat, "Plaster")
    assert (p["done"], p["failed"], p["total"], p["open"]) == (2, 1, 3, 0)
    assert [m["name"] for m in p["modules"]] == ["Module 1", "Module 2"] and p["modules"][0]["done"] == 1
    bad = [x for x in p["modules"][0]["lessons"] if x["status"] == "failed"][0]
    assert "boom" in bad["error"]
    assert courses.progress(s, cat, "nope") is None
    assert cat.courses_ready() == []                                  # summarized already
    assert courses.retry_failed(cat, "Plaster") == 1
    assert cat.course_get("Plaster")["status"] == "lessons"           # summary is written again later
    assert cat.get(ids["Module 1/BAD b.mp4"])["status"] == "queued"
    assert courses.retry_failed(cat, "Plaster") == 0                  # finished lessons are never touched
    cat.update(ids["Module 1/BAD b.mp4"], status="done", note_path=str(s.library_dir / "x.md"))
    assert cat.courses_ready() == ["Plaster"]


def test_retry_item_only_failed(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    ids = make_course(s, cat, ["a.mp4"])
    assert cat.retry_item(ids["a.mp4"]) is False


# -- write_generated for old summaries -----------------------------------------------------

def test_old_unrecorded_summary_is_replaced_only_if_untouched(tmp_path):
    import os
    cat = Catalog(tmp_path / "c.sqlite")
    p = tmp_path / "_Course Summary.md"
    p.write_text("---\ntitle: A\nprocessed: 2026-12-01 10:00 UTC\n---\nold\n", encoding="utf-8")
    ts = 1796119200      # 2026-12-01 10:00 UTC
    os.utime(p, (ts, ts))
    assert generated.write_generated(cat, p, "new\n", untouched_ok=True) == p and p.read_text() == "new\n"
    q = tmp_path / "_Other.md"
    q.write_text("---\ntitle: A\nprocessed: 2026-12-01 10:00 UTC\n---\nedited by me\n", encoding="utf-8")
    os.utime(q, (ts + 3600, ts + 3600))
    out = generated.write_generated(cat, q, "new\n", untouched_ok=True)
    assert out.name == "_Other (new).md" and "edited by me" in q.read_text()
    r = tmp_path / "plain.md"
    r.write_text("no front matter", encoding="utf-8")
    assert generated.write_generated(cat, r, "x", untouched_ok=True).name == "plain (new).md"


# -- skill reference files -----------------------------------------------------------------

class SkillAI:
    def chat_json(self, tier, messages, **kw):
        if tier == "skill":
            data = {"name": "plaster-method", "title": "Plaster", "description": "Plaster a wall. Use when plastering.",
                    "overview": "How.", "gotchas": ["dries fast"], "when_not": [],
                    "steps": ["Spread the mud thin [ref: Module 1 - Intro].", "Sand it [ref: Sanding].",
                              "Clean up [ref: A lesson that does not exist]."]}
        else:
            data = {"checks": [{"step": i, "supported": True, "why": ""} for i in range(1, 12)]}
        return data, AIResult(text="{}", model="deepseek/deepseek-flash", usage={"prompt_tokens": 100000, "completion_tokens": 50000})


def build_course_skill(tmp_path, rels):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    make_course(s, cat, rels)
    folder, rep = skills.build_from_course(s, SkillAI(), cat, "Plaster")
    return s, cat, folder, rep


def test_skill_has_reference_file_per_module_and_linked_steps(tmp_path):
    s, cat, folder, rep = build_course_skill(tmp_path, [
        "Module 1/Module 1 - Intro.mp4", "Module 1/Mixing.mp4", "Module 2/Sanding.mp4"])
    refs = sorted(p.name for p in (folder / "references").iterdir())
    assert refs == ["01-module-1.md", "02-module-2.md"]
    r1 = (folder / "references" / "01-module-1.md").read_text(encoding="utf-8")
    assert "## Module 1 - Intro" in r1 and "## Mixing" in r1 and "Spread the mud thin" in r1 and "SECRET TRANSCRIPT" not in r1
    md = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert "## Reference files" in md and "(references/01-module-1.md)" in md
    assert "[ref: Module 1 - Intro](references/01-module-1.md)" in md and "[ref: Sanding](references/02-module-2.md)" in md
    assert "[ref: A lesson that does not exist]" in md                       # no match: plain text, no link
    assert rep["step_links"] == {"linked": 2, "missed": 1} and rep["reference_files"] == refs
    assert skills.check_draft(folder) == []
    # approve copies the references and lists them
    lib = tmp_path / "AI Skills"
    lib.mkdir()
    dst = skills.approve(s, "plaster-method", lib)
    assert (dst / "references" / "02-module-2.md").is_file()
    meta = json.loads((dst / "_source.json").read_text(encoding="utf-8"))
    assert meta["files"] == ["SKILL.md", "references/01-module-1.md", "references/02-module-2.md"]
    # a missing reference file blocks approval
    (folder / "references" / "01-module-1.md").unlink()
    assert any("01-module-1.md" in x for x in skills.check_draft(folder))
    with pytest.raises(ValueError):
        skills.approve(s, "plaster-method", lib, replace=True)


def test_flat_course_is_cut_into_parts_of_eight(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    make_course(s, cat, [f"L{i:02d}.mp4" for i in range(1, 11)])
    refs = skills.course_references(s, cat, "Plaster")
    assert [r["module"] for r in refs] == ["Lessons 1-8", "Lessons 9-10"]
    assert [r["file"] for r in refs] == ["01-lessons-1-8.md", "02-lessons-9-10.md"]
    assert skills.link_steps({"steps": ["x"]}, []) == {"linked": 0, "missed": 0}


def test_auto_draft_never_replaces_a_draft_in_review(tmp_path, monkeypatch):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    make_course(s, cat, ["a.mp4"])
    (skills.drafts_dir(s) / "plaster-method").mkdir(parents=True)
    cat.course_update("Plaster", skill_name="plaster-method")
    summ = s.library_dir / "courses" / "Plaster" / "_Course Summary.md"
    summ.write_text("---\ncourse: Plaster\nskill_worthy: true\n---\n# P\n", encoding="utf-8")
    monkeypatch.setattr(courses, "summarize_ready", lambda *a, **k: [summ])
    monkeypatch.setattr(cat, "courses_ready", lambda: ["Plaster"])
    monkeypatch.setattr(runner, "AIClient", lambda s: type("A", (), {"close": lambda self: None})())
    called = []
    monkeypatch.setattr(skills, "build_from_course", lambda *a, **k: called.append(1) or (None, {}))
    runner.finish_courses(s, cat, runner.RunStats())
    assert called == []


# -- SOP-Hub -------------------------------------------------------------------------------

class FakeSop:
    def __init__(self, workspaces=None, status=200):
        self.calls, self.status = [], status
        self.workspaces = workspaces if workspaces is not None else [{"id": "w1", "name": "Main"}]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, req.url.path, req.headers.get("authorization"), body))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "nope"})
        if (req.method, req.url.path) == ("GET", "/workspaces"):
            return httpx.Response(200, json={"workspaces": self.workspaces})
        if (req.method, req.url.path) == ("POST", "/guides"):
            return httpx.Response(201, json={"guide": {"id": "g1", **body}})
        if (req.method, req.url.path) == ("POST", "/steps"):
            return httpx.Response(201, json={"step": {"id": f"s{len(self.calls)}"}})
        return httpx.Response(404, json={"error": "no route"})


def sop_settings(tmp_path, **extra):
    env = {"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "k", "AIHUB_API_KEY": "k",
           "SUMMARY_HUB_SOPHUB_URL": "http://sop.test:8080/", "SUMMARY_HUB_SOPHUB_TOKEN": "tok123", **extra}
    return load_settings(env)


def howto(s, rel="videos/Home Repair/Drywall/patch.md", ntype="howto"):
    p = s.library_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(LESSON.format(title="Patch drywall", n=1, nt=ntype).replace("source: https://x/1", "source: https://youtu.be/a"),
                 encoding="utf-8")
    return rel


def test_sophub_parse_and_send(tmp_path, monkeypatch):
    s = sop_settings(tmp_path)
    cat = Catalog(s.catalog_path)
    rel = howto(s)
    monkeypatch.setattr(sophub, "_transport", httpx.MockTransport(fake := FakeSop()))
    assert [c["rel"] for c in sophub.candidates(s, cat)] == [rel]
    res = sophub.send(s, cat, rel)
    assert res == {"guide_id": "g1", "url": "http://sop.test:8080/guides/g1", "steps": 4}
    assert all(c[2] == "Bearer tok123" for c in fake.calls)
    guide = [c for c in fake.calls if c[1] == "/guides"][0][3]
    assert guide["workspaceId"] == "w1" and guide["title"] == "Patch drywall" and "Source: https://youtu.be/a" in guide["description"]
    steps = [c[3] for c in fake.calls if c[1] == "/steps"]
    assert [x["title"] for x in steps][0] == "Tools and materials" and steps[0]["instruction"] == "- trowel\n- mud"
    assert steps[1]["title"].startswith("Step 1: ") and steps[1]["instruction"].startswith("01:05 Spread the mud thin")
    assert steps[3]["title"] == "Check before you finish" and "SECRET" not in json.dumps(steps)
    assert sophub.candidates(s, cat)[0]["sent"]
    with pytest.raises(sophub.SopHubError, match="already sent"):
        sophub.send(s, cat, rel)
    assert sophub.send(s, cat, rel, again=True)["guide_id"] == "g1"


def test_sophub_errors(tmp_path, monkeypatch):
    s = sop_settings(tmp_path)
    cat = Catalog(s.catalog_path)
    rel = howto(s)
    with pytest.raises(sophub.SopHubError, match="SOPHUB_URL"):
        sophub.send(load_settings({"SUMMARY_HUB_HOME": str(tmp_path), "OMNIROUTE_API_KEY": "k", "AIHUB_API_KEY": "k"}), cat, rel)
    monkeypatch.setattr(sophub, "_transport", httpx.MockTransport(FakeSop(status=401)))
    with pytest.raises(sophub.SopHubError, match="paste a new"):
        sophub.send(s, cat, rel)
    two = [{"id": "w1", "name": "Main"}, {"id": "w2", "name": "Team"}]
    monkeypatch.setattr(sophub, "_transport", httpx.MockTransport(FakeSop(workspaces=two)))
    with pytest.raises(sophub.SopHubError, match="2 workspaces"):
        sophub.send(s, cat, rel)
    fake = FakeSop(workspaces=two)
    monkeypatch.setattr(sophub, "_transport", httpx.MockTransport(fake))
    assert sophub.send(sop_settings(tmp_path, SUMMARY_HUB_SOPHUB_WORKSPACE="Team"), cat, rel)["guide_id"] == "g1"
    assert [c for c in fake.calls if c[1] == "/guides"][0][3]["workspaceId"] == "w2"
    with pytest.raises(sophub.SopHubError, match="not a note"):
        sophub.send(s, cat, "../etc/passwd")
    (s.library_dir / "videos" / "x.md").write_text("---\ntitle: X\nnote_type: other\n---\n# X\n", encoding="utf-8")
    with pytest.raises(sophub.SopHubError, match="no steps"):
        sophub.send(s, cat, "videos/x.md", again=True)
    assert "tok123" not in str(sophub.SopHubError("x"))


# -- web and CLI ---------------------------------------------------------------------------

def test_web_pages_and_cli(tmp_path, monkeypatch, capsys):
    s = sop_settings(tmp_path)
    cat = Catalog(s.catalog_path)
    ids = make_course(s, cat, ["Module 1/a.mp4", "Module 1/BAD b.mp4"], status="summarized")
    howto(s)
    monkeypatch.setattr(sophub, "_transport", httpx.MockTransport(fake := FakeSop()))
    app = web.create_app(s, start_worker=False)
    c = claim(app)
    assert "Plaster" in c.get("/courses").text
    page = c.get("/courses/Plaster").text
    assert "Module 1" in page and "boom: it broke" in page and "Try the 1 failed again" in page
    r = c.get("/courses/zzz")
    assert r.status_code == 303 and "no%20such" in r.headers["location"]
    bad = ids["Module 1/BAD b.mp4"]
    assert c.post("/courses/Plaster/retry/999").status_code == 303
    r = c.post(f"/courses/Plaster/retry/{bad}")
    assert r.status_code == 303 and Catalog(s.catalog_path).get(bad)["status"] == "queued"
    assert "Patch drywall" in c.get("/sophub").text
    r = c.post("/sophub/send", data={"note": "videos/Home Repair/Drywall/patch.md"})
    assert r.status_code == 303 and "4%20step" in r.headers["location"]
    assert "sent " in c.get("/sophub").text
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIROUTE_API_KEY", "k")
    monkeypatch.setenv("AIHUB_API_KEY", "k")
    assert cli.main(["course", "show", "Plaster"]) == 0
    assert "Module 1: 1/2" in capsys.readouterr().out
    assert cli.main(["sophub", "list"]) == 0
    assert "sent" in capsys.readouterr().out


def test_refs_in_gotchas_and_multi_refs_and_big_module(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    make_course(s, cat, [f"Big/L{i:02d}.mp4" for i in range(1, 15)] + ["Small/Z.mp4"])
    refs = skills.course_references(s, cat, "Plaster")
    assert [r["module"] for r in refs] == ["Big 1-8", "Big 9-14", "Small"]
    assert "### Key points" not in refs[0]["text"] and "## Tools and materials" not in refs[0]["text"].replace("### Tools", "")
    data = {"steps": ["a [ref: L01; Z]"], "gotchas": ["g [ref: L09]"], "when_not": ["w [ref: nope]"]}
    assert skills.link_steps(data, refs) == {"linked": 3, "missed": 1}
    assert data["steps"] == ["a [ref: L01](references/01-big-1-8.md), [ref: Z](references/03-small.md)"]
    assert data["gotchas"] == ["g [ref: L09](references/02-big-9-14.md)"] and data["when_not"] == ["w [ref: nope]"]


def test_course_summary_and_skill_count_toward_budget_and_respect_cap(tmp_path, monkeypatch):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    make_course(s, cat, ["a.mp4"])
    before = cat.spent_today()
    skills.build_from_course(s, SkillAI(), cat, "Plaster")
    assert cat.spent_today() > before
    s.daily_usd_max = 0.0
    app = web.create_app(s, start_worker=False)
    app.state.control._ai, app.state.control._ai_made = SkillAI(), True
    c = claim(app)
    for route in ("summary", "skill"):
        r = c.post(f"/courses/Plaster/{route}")
        assert r.status_code == 303 and "budget" in r.headers["location"]


def test_note_view_renders_markdown_safely(tmp_path):
    from summary_hub import mdview
    text = ("\ufeff---\r\ntitle: A\r\n---\r\n# A\r\n\r\n## Steps\r\n1. [01:05](https://youtu.be/a&t=65s) Go\r\n"
            "2. see [other](../b/Other%20note.md) and [[wiki|Wiki]] <script>alert(1)</script> [x](javascript:alert(1))\r\n\r\n"
            "## Transcript\r\n<details><summary>Show</summary>\r\n\r\nsaid <b>this</b>\r\n\r\n</details>\r\n")
    h = mdview.render(text, "videos/a/note.md")
    assert 'href="https://youtu.be/a&amp;t=65s"' in h and 'target="_blank"' in h
    assert 'href="/library?path=videos/b/Other%20note.md"' in h and "<strong>Wiki</strong>" in h
    assert "<script>" not in h and "href=\"javascript" not in h and "&lt;script&gt;" in h
    assert "Front matter" in h and "title: A" in h and "said &lt;b&gt;this&lt;/b&gt;" in h
    s = settings(tmp_path)
    s.library_dir.mkdir(parents=True, exist_ok=True)
    (s.library_dir / "n.md").write_bytes(text.encode("utf-8"))
    c = claim(web.create_app(s, start_worker=False))
    page = c.get("/library?path=n.md").text
    assert 'class="md"' in page and "Show the raw text" in page
    raw = c.get("/library?path=n.md&raw=1").text
    assert 'class="md"' not in raw and "Show it formatted" in raw
