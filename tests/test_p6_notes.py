"""P6 group 2: recipe/repair cards, clip timestamps, merge, flashcards, upgrade."""
import csv
import io
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from summary_hub import flashcards, library, merge, pipeline, search, sources, upgrade, web
from summary_hub.ai import AIResult
from summary_hub.library import Catalog, render_note, time_url
from test_p2 import settings
from test_p5 import claim
from test_p6_library import DRYWALL, RICE, FakeAI, lib

META = {"url": "https://www.youtube.com/watch?v=abc", "platform": "youtube", "title": "T", "published": "2026-01-01",
        "duration": 90}


# -- 1. recipe cards and repair checklists --------------------------------------------

def test_recipe_note_has_ingredients_and_method():
    note = {"title": "Pasta", "tldr": "x", "topic": "Cooking", "note_type": "Recipe",
            "ingredients": ["200 g spaghetti", "2 cloves garlic"], "steps": ["Boil the pasta", "2. Fry the garlic"],
            "key_points": ["Salt the water"], "tools_materials": ["a pan"], "checklist": ["ignored for recipes"]}
    text = render_note(meta=META, note=note, transcript="")
    assert "note_type: recipe" in text and "note_version: 2" in text
    assert "## Ingredients\n- 200 g spaghetti\n- 2 cloves garlic" in text
    assert "## Method\n1. Boil the pasta\n2. Fry the garlic" in text
    assert "## Steps" not in text and "Tools and materials" not in text and "## Checklist" not in text
    assert text.index("## Key points") < text.index("## Ingredients") < text.index("## Method")


def test_howto_note_has_tools_and_checklist():
    note = {"title": "Patch", "tldr": "x", "topic": "Home Repair", "note_type": "repair",
            "tools_materials": ["putty knife", "mesh patch"], "steps": ["Sand the hole"],
            "checklist": ["Turn off the power", "- [x] Wear a mask", "[ ] Sand"]}
    text = render_note(meta=META, note=note, transcript="")
    assert "note_type: howto" in text
    assert "## Tools and materials\n- putty knife\n- mesh patch" in text
    assert "## Checklist\n- [ ] Turn off the power\n- [ ] Wear a mask\n- [ ] Sand" in text
    assert "## Steps\n1. Sand the hole" in text and "## Ingredients" not in text


def test_note_type_needs_content_and_plain_notes_stay_plain():
    assert library.note_type_of({"note_type": "recipe", "ingredients": []}) == ""
    assert library.note_type_of({"note_type": "other", "ingredients": ["x"]}) == ""
    text = render_note(meta=META, note={"title": "A", "tldr": "t", "note_type": "recipe", "steps": ["do"]}, transcript="")
    assert "note_type" not in text and "## Steps" in text and "## Method" not in text


# -- 2. clip timestamps -----------------------------------------------------------------

def test_time_url_by_site():
    assert time_url("https://www.youtube.com/watch?v=abc", 65) == "https://www.youtube.com/watch?v=abc&t=65s"
    assert time_url("https://youtu.be/abc?t=5", 65) == "https://youtu.be/abc?t=65s"
    assert time_url("https://vimeo.com/123", 9) == "https://vimeo.com/123#t=9s"
    assert time_url("https://www.facebook.com/watch/?v=1", 7) == "https://www.facebook.com/watch/?v=1&t=7"
    assert time_url("https://www.facebook.com/reel/1", 7) == ""
    assert time_url("https://tiktok.com/@a/video/1", 7) == "" and time_url("clip.mp4", 7) == ""


def test_steps_and_chapters_get_links_or_plain_times():
    note = {"title": "T", "tldr": "x", "steps": ["[01:05] Cut the board", "No time here", "[1:02:10] Late"],
            "key_points": ["[00:10] Hook"], "chapters": [{"time": "00:00:30-00:01:00", "title": "Part", "summary": "s"}]}
    text = render_note(meta=META, note=note, transcript="")
    assert "1. [01:05](https://www.youtube.com/watch?v=abc&t=65s) Cut the board" in text
    assert "2. No time here" in text and "3. [1:02:10](https://www.youtube.com/watch?v=abc&t=3730s) Late" in text
    assert "- [00:10](https://www.youtube.com/watch?v=abc&t=10s) Hook" in text
    assert "**[00:00:30-00:01:00](https://www.youtube.com/watch?v=abc&t=30s) Part**" in text
    local = render_note(meta={**META, "url": "", "file": "clip.mp4", "platform": "local"}, note=note, transcript="")
    assert "1. `01:05` Cut the board" in local and "](" not in local.split("## Steps")[1].split("##")[0]
    other = render_note(meta={**META, "url": "https://tiktok.com/x"}, note=note, transcript="")
    assert "`01:05` Cut the board" in other


VTT = """WEBVTT

00:00:01.000 --> 00:00:03.000
hello there

00:00:03.000 --> 00:00:05.000
hello there
now we start

00:01:10.500 --> 00:01:12.000
cut the <c>board</c>
"""


def test_parse_cues_and_timed_text():
    cues = sources.parse_cues(VTT)
    assert cues == [(1.0, "hello there"), (3.0, "now we start"), (70.0, "cut the board")]
    assert sources.vtt_to_text(VTT) == "hello there now we start cut the board"
    assert sources.timed_text(cues) == "[00:01] hello there now we start [01:10] cut the board"
    assert sources.clock(3725) == "1:02:05"
    # a short reel gets a marker every 5 s, a long video every 20 s
    reel = [(float(i), f"w{i}") for i in range(0, 33, 1)]
    assert sources.marker_gap(33) == 5.0 and sources.marker_gap(3600) == 20.0 and sources.marker_gap(0) == 20.0
    assert sources.timed_text(reel, duration=33).count("[") == 7
    assert sources.timed_text(reel, duration=3600).count("[") == 2


def test_local_item_keeps_cues(tmp_path):
    (tmp_path / "lesson.mp4").write_bytes(b"x")
    (tmp_path / "lesson.srt").write_text("1\n00:00:02,000 --> 00:00:04,000\nhi there\n", encoding="utf-8")
    item = sources.local_item(tmp_path / "lesson.mp4")
    assert item.captions == "hi there" and item.cues == [(2.0, "hi there")]


class WriterAI:
    def __init__(self, data):
        self.data, self.prompts = data, []

    def chat_json(self, tier, messages, **kw):
        self.prompts.append(messages[0]["content"])
        return dict(self.data), AIResult(text="{}", model="deepseek/deepseek-flash",
                                         usage={"prompt_tokens": 1000, "completion_tokens": 100})


def test_write_note_sends_timed_captions(tmp_path):
    s = settings(tmp_path)
    ai = WriterAI({"title": "t"})
    item = sources.SourceItem(path=tmp_path / "a.mp4", title="A", cues=sources.parse_cues(VTT), captions="x")
    pipeline.write_note(ai, s, item, {"transcript": "plain text"})
    assert "[01:10] cut the board" in ai.prompts[0] and "plain text" not in ai.prompts[0]
    assert "Time markers" in ai.prompts[0] and '"note_type"' in ai.prompts[0]
    ai2 = WriterAI({})
    pipeline.write_note(ai2, s, sources.SourceItem(path=tmp_path / "a.mp4", title="A"), {"transcript": "plain text"})
    assert "plain text" in ai2.prompts[0] and "Time markers" not in ai2.prompts[0]


def test_long_captions_sections_start_at_cue_times():
    cues = [(0.0, "a" * 15000), (400.0, "b" * 15000), (900.0, "c" * 100)]
    pieces = pipeline.pieces_from_cues(cues)
    assert [round(t) for t, _ in pieces] == [0, 400]


# -- 3. merge ---------------------------------------------------------------------------

DRYWALL2 = DRYWALL.replace("How to Patch Drywall Holes", "Fixing a Hole in Drywall").replace("youtu.be/abc", "youtu.be/zzz")


def merge_lib(tmp_path):
    s = lib(tmp_path)
    (s.library_dir / "videos/Home Repair/Drywall/2022 Fix Drywall Hole (youtube).md").write_text(DRYWALL2, encoding="utf-8")
    return s


class MergeAI(FakeAI):
    def chat_json(self, tier, messages, **kw):
        self.chats.append(messages)
        return ({"title": "Patch a Drywall Hole", "tldr": "Best way.", "topic": "Home Repair", "subtopic": "Drywall",
                 "tags": ["drywall"], "key_points": ["Use mesh patch"], "steps": ["Sand", "Patch"],
                 "differences": ["One uses spackle only"], "note_type": "other"},
                AIResult(text="{}", model="deepseek/deepseek-flash", usage={"prompt_tokens": 1000, "completion_tokens": 100}))


def test_find_groups_clusters_close_vectors():
    import numpy as np
    v = lambda *x: np.array(x, dtype=np.float32) / np.linalg.norm(x)  # noqa: E731
    groups = merge.find_groups({"a": v(1, 0, 0), "b": v(1, .05, 0), "c": v(0, 1, 0), "d": v(0, 1, .05), "e": v(0, 0, 1)}, 0.9)
    assert sorted(sorted(g) for g, _ in groups) == [["a", "b"], ["c", "d"]]
    assert merge.find_groups({"a": v(1, 0, 0)}, 0.5) == []


def test_scan_apply_keeps_originals_and_counts_spend(tmp_path):
    s = merge_lib(tmp_path)
    ai, idx, cat = MergeAI(), search.Index(s), Catalog(s.catalog_path)
    with pytest.raises(merge.MergeError, match="index"):
        merge.scan(idx, cat)
    idx.update(ai)
    rep = merge.scan(idx, cat)
    assert rep["added"] == 1 and rep["pending"] == 1
    assert merge.scan(idx, cat)["added"] == 0                     # same group is not proposed twice
    prop = merge.proposals(cat, "pending")[0]
    assert len(prop["paths"]) == 2 and not any("Rice" in p for p in prop["paths"])
    before = {p: (s.library_dir / p).read_bytes() for p in prop["paths"]}
    spent = cat.spent_today()
    out = merge.apply(s, ai, cat, prop["id"])
    assert out.parent.parent.name == "merged" and out.name.endswith("(merged).md")
    text = out.read_text(encoding="utf-8")
    assert "merged_from:" in text and "## Sources" in text and "[[2021 Patch Drywall (youtube)]]" in text
    assert "## How the notes differ\n- One uses spackle only" in text and "https://youtu.be/zzz" in text
    assert {p: (s.library_dir / p).read_bytes() for p in prop["paths"]} == before    # originals untouched
    assert cat.spent_today() > spent
    with pytest.raises(merge.MergeError, match="already merged"):
        merge.apply(s, ai, cat, prop["id"])
    idx.update()
    assert idx.search("patch", kind="merged")[0].path.startswith("merged/")
    assert merge.scan(idx, cat)["added"] == 0                     # merged notes are not scanned again


def test_apply_refuses_over_budget_and_dismiss(tmp_path):
    s = merge_lib(tmp_path)
    ai, idx, cat = MergeAI(), search.Index(s), Catalog(s.catalog_path)
    idx.update(ai)
    merge.scan(idx, cat)
    pid = merge.proposals(cat)[0]["id"]
    cat.add_spend(s.daily_usd_max, "test")
    with pytest.raises(merge.MergeError, match="budget"):
        merge.apply(s, ai, cat, pid)
    assert not ai.chats
    assert merge.dismiss(cat, pid) and not merge.dismiss(cat, pid)
    assert merge.scan(idx, cat)["added"] == 0                     # dismissed stays dismissed
    with pytest.raises(merge.MergeError, match="dismissed"):
        merge.apply(s, ai, cat, pid)


def test_web_merge_page(tmp_path):
    s = merge_lib(tmp_path)
    app = web.create_app(s, start_worker=False)
    ai = MergeAI()
    app.state.control._ai, app.state.control._ai_made = ai, True
    c = claim(app)
    assert c.get("/merge").status_code == 200
    r = c.post("/merge/scan")
    assert r.status_code == 303
    page_ = c.get("/merge").text
    assert "Fixing a Hole in Drywall" in page_ and "Merge these" in page_ and not ai.chats
    pid = merge.proposals(Catalog(s.catalog_path))[0]["id"]
    r = c.post(f"/merge/{pid}/apply")
    assert r.status_code == 303 and "merged" in r.headers["location"]
    assert "Open the merged note" in c.get("/merge").text
    assert c.post("/merge/999/apply").status_code == 303


# -- 4. flashcards ----------------------------------------------------------------------

LESSON = """---
title: Lesson One
course: Test Course
---
# Lesson One

## Key points
""" + "\n".join(f"- Fact number {i} about wood joints and glue strength." for i in range(8)) + "\n"


class CardAI:
    def __init__(self):
        self.calls = 0

    def chat_json(self, tier, messages, **kw):
        self.calls += 1
        return ({"cards": [{"q": "What glues wood best?", "a": "PVA\tglue"}, {"q": "What glues wood best?", "a": "dup"},
                           {"q": "Joint with tabs: name it?", "a": "Dovetail"}, {"q": "x", "a": "too short question"}]},
                AIResult(text="{}", model="deepseek/deepseek-flash", usage={"prompt_tokens": 1000, "completion_tokens": 100}))


def course_lib(tmp_path):
    s = settings(tmp_path)
    cat = Catalog(s.catalog_path)
    d = library.course_dir(s.library_dir, "Test Course")
    d.mkdir(parents=True)
    (d / "Lesson One.md").write_text(LESSON, encoding="utf-8")
    (d / "Lesson Two.md").write_text(LESSON.replace("Lesson One", "Lesson Two").replace("wood", "metal"), encoding="utf-8")
    cat.course_upsert("Test Course", str(tmp_path))
    return s, cat


def test_flashcards_make_cache_export(tmp_path):
    s, cat = course_lib(tmp_path)
    ai = CardAI()
    rep = flashcards.make(s, ai, cat, "Test Course")
    assert rep["made"] == 2 and rep["cards"] == 4 and ai.calls == 2 and rep["usd"] > 0     # dup and short dropped
    folder = s.library_dir / "flashcards" / "Test Course"
    tsv = (folder / "Test Course (Anki).tsv").read_text(encoding="utf-8").splitlines()
    assert tsv[:3] == ["#separator:tab", "#html:false", "#tags column:3"]
    assert tsv[3] == "What glues wood best?\tPVA glue\tsummary-hub Test_Course" and len(tsv) == 7
    rows = list(csv.reader(io.StringIO((folder / "Test Course.csv").read_text(encoding="utf-8"))))
    assert rows[0] == ["Front", "Back", "Tags", "Source"] and rows[1][3] == "Lesson One"
    md = (folder / "Test Course flashcards.md").read_text(encoding="utf-8")
    assert "#flashcards/Test_Course" in md and "What glues wood best?::PVA glue" in md and "[[Lesson One]]" in md
    again = flashcards.make(s, ai, cat, "Test Course")
    assert again["made"] == 0 and again["reused"] == 2 and ai.calls == 2                  # cached, no cost
    (s.library_dir / "courses/Test Course/Lesson One.md").write_text(LESSON + "- new fact about nails and screws here.\n", encoding="utf-8")
    assert flashcards.make(s, ai, cat, "Test Course")["made"] == 1                         # only the changed note
    assert flashcards.make(s, ai, cat, "Test Course", force=True)["made"] == 2
    assert flashcards.summary(s, cat) == [{"name": "Test Course", "kind": "course", "notes": 2, "cards": 4}]


def test_flashcards_budget_stop_and_edited_markdown_kept(tmp_path):
    s, cat = course_lib(tmp_path)
    ai = CardAI()
    cat.add_spend(s.daily_usd_max, "x")
    rep = flashcards.make(s, ai, cat, "Test Course")
    assert rep["stopped_by_budget"] and ai.calls == 0 and rep["files"] == []
    s.daily_usd_max += 1.0
    flashcards.make(s, ai, cat, "Test Course", limit=1)
    md = s.library_dir / "flashcards/Test Course/Test Course flashcards.md"
    md.write_text(md.read_text(encoding="utf-8") + "\nmy own note\n", encoding="utf-8")
    flashcards.make(s, ai, cat, "Test Course")
    assert "my own note" in md.read_text(encoding="utf-8")                                # never overwritten
    assert (md.parent / "Test Course flashcards (new).md").exists()


def test_flashcards_targets_and_errors(tmp_path):
    s, cat = course_lib(tmp_path)
    assert flashcards.targets(s, cat, "courses/Test Course")[1][0] == "courses/Test Course/Lesson One.md"
    assert flashcards.targets(s, cat, "courses/Test Course/Lesson Two.md")[1] == ["courses/Test Course/Lesson Two.md"]
    for bad in ("nope", "../x", "C:/Windows"):
        with pytest.raises(flashcards.CardError):
            flashcards.targets(s, cat, bad)


def test_web_flashcards(tmp_path):
    s, cat = course_lib(tmp_path)
    app = web.create_app(s, start_worker=False)
    app.state.control._ai, app.state.control._ai_made = CardAI(), True
    c = claim(app)
    assert "Make cards" in c.get("/flashcards").text
    r = c.post("/flashcards/make", data={"target": "Test Course"})
    assert r.status_code == 303 and "4%20cards" in r.headers["location"]
    page_ = c.get("/flashcards").text
    assert "Anki .tsv" in page_
    r = c.get("/flashcards/download", params={"name": "Test Course", "fmt": "tsv"})
    assert r.status_code == 200 and r.text.startswith("#separator:tab")
    assert c.get("/flashcards/download", params={"name": "../x", "fmt": "tsv"}).status_code == 404
    assert c.get("/flashcards/download", params={"name": "Test Course", "fmt": "exe"}).status_code == 400


# -- 5. upgrade -------------------------------------------------------------------------

OLD = """---
title: Garlic Pasta
source: https://www.youtube.com/watch?v=abc
platform: youtube
topics: [Cooking, Pasta]
processed: 2026-12-01 10:00 UTC
---
# Garlic Pasta

**TL;DR:** Simple pasta.

## Key points
- Salt the water.

## Steps
1. Boil the pasta.
2. Fry the garlic.

## Transcript
<details><summary>Show transcript</summary>

boil 200 g spaghetti and fry two cloves of garlic

</details>
"""


def old_lib(tmp_path, text=OLD, name="2026 Garlic Pasta (youtube).md", edited=False):
    s = settings(tmp_path)
    p = s.library_dir / "videos/Cooking/Pasta" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    when = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp() + (86400 if edited else 5)
    os.utime(p, (when, when))
    return s, p


class UpgradeAI(WriterAI):
    def __init__(self):
        super().__init__({"note_type": "recipe", "ingredients": ["200 g spaghetti", "2 cloves garlic"],
                          "steps": ["[00:20] Boil the pasta.", "[01:10] Fry the garlic."]})


def test_upgrade_plan_and_classes(tmp_path):
    s, p = old_lib(tmp_path)
    (p.parent / "edited.md").write_text(OLD, encoding="utf-8")     # file time is "now": looks edited by hand
    (p.parent / "current.md").write_text(OLD.replace("processed:", "note_version: 2\nprocessed:"), encoding="utf-8")
    os.utime(p.parent / "current.md", (1_790_000_000, 1_790_000_000))
    plan = upgrade.plan(s)
    assert plan["todo"] == ["videos/Cooking/Pasta/2026 Garlic Pasta (youtube).md"]
    assert plan["edited"] == ["videos/Cooking/Pasta/edited.md"] and plan["current"] == ["videos/Cooking/Pasta/current.md"]
    assert upgrade.classify(s, "videos/Cooking/Pasta/edited.md", force=True) == "edited"
    with pytest.raises(ValueError):
        upgrade.plan(s, ["../x"])


def test_upgrade_run_adds_sections_keeps_old_and_backs_up(tmp_path):
    s, p = old_lib(tmp_path)
    cat, ai = Catalog(s.catalog_path), UpgradeAI()
    rep = upgrade.run(s, ai, cat)
    assert len(rep["upgraded"]) == 1 and rep["usd"] > 0 and cat.spent_today() > 0
    text = p.read_text(encoding="utf-8")
    assert "note_type: recipe" in text and "note_version: 2" in text
    assert "## Ingredients\n- 200 g spaghetti\n- 2 cloves garlic" in text
    assert "## Method\n1. Boil the pasta.\n2. Fry the garlic." in text and "## Steps" not in text   # steps kept as they were
    assert "[[" not in text and "boil 200 g spaghetti" in text and "## Key points\n- Salt the water." in text
    assert (s.data_dir / "note-backups" / "videos/Cooking/Pasta/2026 Garlic Pasta (youtube).md").read_text(encoding="utf-8") == OLD
    assert "Time markers" not in ai.prompts[0] and "always []" in ai.prompts[0]
    again = upgrade.run(s, UpgradeAI(), cat)
    assert again["upgraded"] == [] and len(again["current"]) == 1
    assert len(upgrade.run(s, UpgradeAI(), cat, force=True)["upgraded"]) == 1
    # the search index still reads the note
    assert search.split_front(text)[0]["note_type"] == "recipe"


def test_upgrade_never_touches_edited_notes_and_stops_at_budget(tmp_path):
    s, p = old_lib(tmp_path, edited=True)
    cat, ai = Catalog(s.catalog_path), UpgradeAI()
    rep = upgrade.run(s, ai, cat)
    assert rep["upgraded"] == [] and len(rep["edited"]) == 1 and not ai.prompts and p.read_text(encoding="utf-8") == OLD
    s2, p2 = old_lib(tmp_path / "b")
    cat2 = Catalog(s2.catalog_path)
    cat2.add_spend(s2.daily_usd_max, "x")
    rep = upgrade.run(s2, UpgradeAI(), cat2)
    assert rep["stopped_by_budget"] and rep["upgraded"] == [] and p2.read_text(encoding="utf-8") == OLD


def test_upgrade_with_times_rewrites_steps_with_links(tmp_path, monkeypatch):
    s, p = old_lib(tmp_path)
    monkeypatch.setattr(sources, "fetch_cues", lambda url, work: [(20.0, "boil the pasta"), (70.0, "fry the garlic")])
    ai = UpgradeAI()
    rep = upgrade.run(s, ai, Catalog(s.catalog_path), times=True)
    assert rep["upgraded"][0][2] is True
    text = p.read_text(encoding="utf-8")
    assert "1. [00:20](https://www.youtube.com/watch?v=abc&t=20s) Boil the pasta." in text
    assert "[00:20] boil the pasta" in ai.prompts[0] and "never invent a time" in ai.prompts[0]


def test_split_sections_roundtrip():
    head, secs = library.split_sections("intro\n\n## A\none\n\n## B\ntwo\nthree")
    assert head == "intro" and secs == [["A", "one"], ["B", "two\nthree"]]


# -- CLI --------------------------------------------------------------------------------

def test_cli_upgrade_plan_merge_and_flashcards_without_keys(tmp_path, monkeypatch, capsys):
    from summary_hub import cli
    s, p = old_lib(tmp_path)
    for k in ("OMNIROUTE_API_KEY", "AIHUB_API_KEY", "UC_OMNIROUTE_APIKEY", "UC_AI_HUB_PI_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SUMMARY_HUB_HOME", str(tmp_path))
    assert cli.main(["upgrade"]) == 0
    out = capsys.readouterr().out
    assert "1 note(s) to upgrade" in out and "Nothing changed" in out and p.read_text(encoding="utf-8") == OLD
    assert cli.main(["upgrade", "--apply"]) == 2 and "API key" in capsys.readouterr().out
    assert cli.main(["merge", "scan"]) == 2 and "index" in capsys.readouterr().out
    assert cli.main(["merge", "list"]) == 0
    assert cli.main(["flashcards", "make", "videos"]) == 2
    assert cli.main(["flashcards", "export", "nope"]) == 2
    assert cli.main(["flashcards", "list"]) == 0
