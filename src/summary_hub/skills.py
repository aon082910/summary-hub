"""Skill builder: notes -> draft SKILL.md -> step check against sources -> approve into the skill library.

Drafts live in <library>/skills/_drafts/<name>/. Nothing reaches the skill library until Joseph runs
`summary-hub skill approve <name>`.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import courses, library, prompts
from .ai import AIClient, AIError, nonce
from .config import Settings, cost_usd

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"[^a-z0-9-]+")
NOTES_LIMIT = 50000


def slug(name: str) -> str:
    s = NAME_RE.sub("-", (name or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)[:50].strip("-") or "summary-hub-skill"


def drafts_dir(s: Settings) -> Path:
    return s.library_dir / "skills" / "_drafts"


def notes_from_paths(paths: list[Path]) -> tuple[str, list[str]]:
    """Read study notes (files or folders of .md) without their transcripts."""
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files += sorted((f for f in p.rglob("*.md") if not f.name.startswith("_")), key=courses.natural_key)
        elif p.suffix.lower() == ".md":
            files.append(p)
    parts, refs = [], []
    for f in files:
        front, body = courses._read_note(f)
        title = str(front.get("title") or f.stem)
        refs.append(f"{title} ({front.get('source') or f.name})")
        parts.append(f"### Note: {title}\n{body}")
    text = "\n\n".join(parts)
    if len(text) > NOTES_LIMIT:
        per = max(1000, NOTES_LIMIT // max(1, len(parts)))
        text = "\n\n".join(p[:per] for p in parts)
    return text, refs


def build(s: Settings, ai: AIClient, *, source: str, notes: str, refs: list[str],
          name: str | None = None, references: list[dict] | None = None) -> tuple[Path, dict]:
    """Write a draft skill. Returns (draft folder, report)."""
    if not notes.strip():
        raise ValueError("no notes to build a skill from")
    spent = 0.0
    data, res = ai.chat_json("skill", [{"role": "user", "content": prompts.SKILL.format(
        source=source, notes=notes, nonce=nonce())}], max_tokens=SKILL_MAX_TOKENS)
    spent += cost_usd(s, res.model, res.usage)
    steps = [str(x).strip() for x in data.get("steps") or [] if str(x).strip()]
    if not steps:
        raise AIError("the skill model returned no steps")
    # every claim is checked: steps, gotchas and "when not to use" lines
    lines = [("steps", x) for x in steps]
    for key in ("gotchas", "when_not"):
        lines += [(key, str(x).strip()) for x in data.get(key) or [] if str(x).strip()]
    checks, vmodel, vusd = verify(s, ai, [t for _, t in lines], notes)
    spent += vusd
    supported = {}
    for c in checks.get("checks", []):
        if isinstance(c, dict):
            try:
                supported[int(c.get("step"))] = c
            except (TypeError, ValueError):
                pass
    kept: dict[str, list[str]] = {"steps": [], "gotchas": [], "when_not": []}
    dropped, unchecked = [], []
    for i, (key, text) in enumerate(lines, 1):
        c = supported.get(i)
        if c is None:
            unchecked.append({"part": key, "step": text})
            kept[key].append(text)
        elif c.get("supported", True) not in (False, "false", "no"):
            kept[key].append(text)
        else:
            dropped.append({"part": key, "step": text, "why": str(c.get("why", ""))})
    data.update(kept)
    skill_name = slug(name or data.get("name") or source)
    folder = drafts_dir(s) / skill_name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    links = link_steps(data, references or [])
    (folder / "SKILL.md").write_text(render_skill(skill_name, data, refs, references), encoding="utf-8", newline="\n")
    for ref in references or []:
        (folder / "references").mkdir(exist_ok=True)
        (folder / "references" / ref["file"]).write_text(ref["text"], encoding="utf-8", newline="\n")
    report = {"name": skill_name, "source": source, "built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "writer_model": res.model, "check_model": vmodel, "steps_kept": len(kept["steps"]),
              "steps_dropped": dropped, "unchecked": unchecked, "sources": refs, "cost_usd": round(spent, 6),
              "reference_files": [r["file"] for r in references or []], "step_links": links}
    (folder / "_build.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return folder, report


VERIFY_BATCH = 12
SKILL_MAX_TOKENS = 12000      # 6000 cut long course answers off in the middle of the JSON
VERIFY_MAX_TOKENS = 8000


def verify(s: Settings, ai: AIClient, steps: list[str], notes: str) -> tuple[dict, str, float]:
    """Second model checks each line against the notes, in small batches so the answer is never cut off.

    Lines of a batch that fails twice get no check; the draft then lists them as unchecked and
    `skill approve` refuses it until it is built again.
    """
    checks, models, usd = [], [], 0.0
    for start in range(0, len(steps), VERIFY_BATCH):
        batch = steps[start:start + VERIFY_BATCH]
        numbered = "\n".join(f"{i}. {st}" for i, st in enumerate(batch, start + 1))
        for attempt in (1, 2):
            try:
                data, res = ai.chat_json("writer", [{"role": "user", "content": prompts.VERIFY.format(
                    steps=numbered, notes=notes, nonce=nonce())}], max_tokens=VERIFY_MAX_TOKENS)
            except AIError as e:
                log.warning("skill check of lines %d-%d failed (try %d): %s",
                            start + 1, start + len(batch), attempt, e)
                continue
            usd += cost_usd(s, res.model, res.usage)
            models.append(res.model)
            checks += [c for c in data.get("checks", []) if isinstance(c, dict)]
            break
    model = ", ".join(sorted(set(models))) or "unchecked"
    return {"checks": checks}, model, usd


def _yaml_str(v: str) -> str:
    return yaml.safe_dump(v, allow_unicode=True, width=10_000).strip().removesuffix("...").strip()


def render_skill(name: str, data: dict, refs: list[str], references: list[dict] | None = None) -> str:
    desc = re.sub(r"\s+", " ", str(data.get("description") or "")).strip()[:400]
    out = ["---", f"name: {name}", f"description: {_yaml_str(desc)}", "---", "",
           f"# {data.get('title') or name}", ""]
    if data.get("overview"):
        out += [str(data["overview"]).strip(), ""]
    out += ["## Steps", ""] + [f"{i}. {re.sub(r'^[0-9]+[.)] *', '', st)}" for i, st in enumerate(data["steps"], 1)]
    out.append("")
    gotchas = [str(g) for g in data.get("gotchas") or [] if str(g).strip()]
    if gotchas:
        out += ["## Gotchas", ""] + [f"- {g}" for g in gotchas] + [""]
    when_not = [str(g) for g in data.get("when_not") or [] if str(g).strip()]
    if when_not:
        out += ["## When not to use", ""] + [f"- {g}" for g in when_not] + [""]
    if references:
        out += ["## Reference files", "",
                "The full lesson notes are in these files. Read one when a step needs the detail.", ""]
        for r in references:
            titles = ", ".join(r["titles"][:6]) + (" ..." if len(r["titles"]) > 6 else "")
            out.append(f"- [{r['module']}](references/{r['file']}): {titles}")
        out.append("")
    out += ["## Sources", "", "Built by Summary-Hub from these notes:", ""] + [f"- {r}" for r in refs]
    return "\n".join(out).rstrip() + "\n"


REF_MAX_LESSON_CHARS = 6000
REF_CHUNK = 8
REF_MAX_MODULE = 12          # a module with more lessons than this is cut into parts
REF_RE = re.compile(r"\[ref:\s*([^\]]+)\]")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _demote(body: str) -> str:
    """Headings inside a lesson note go one level down, under the lesson's own heading."""
    return re.sub(r"^(#{1,5}) ", r"#\1 ", body, flags=re.M)


def course_references(s: Settings, cat: library.Catalog, course: str) -> list[dict]:
    """One reference file per module (flat courses and books: per 8 lessons). Built from the lesson notes
    themselves, no transcript and no AI call. Returns [{file, module, titles, keys, text}]."""
    groups: dict[str, list[dict]] = {}
    for row in cat.course_lessons(course):
        if row["status"] not in ("done", "skipped") or not row["note_path"] or not Path(row["note_path"]).exists():
            continue
        front, body = courses._read_note(Path(row["note_path"]))
        title = str(front.get("title") or Path(row["lesson_rel"] or "").stem)
        groups.setdefault(courses.module_of(row["lesson_rel"]), []).append({
            "title": title, "body": body[:REF_MAX_LESSON_CHARS],
            "keys": {_norm(title), _norm(Path(row["lesson_rel"] or "").stem)} - {""}})
    if not groups:
        return []
    split: dict[str, list[dict]] = {}
    for module, lessons in groups.items():     # no module folders, or one huge folder: parts of REF_CHUNK lessons
        if module and len(lessons) <= REF_MAX_MODULE:
            split[module] = lessons
            continue
        for i in range(0, len(lessons), REF_CHUNK):
            end = min(i + REF_CHUNK, len(lessons))
            label = f"{module or 'Lessons'} {i + 1}" + (f"-{end}" if end > i + 1 else "")
            split[label] = lessons[i:i + REF_CHUNK]
    groups = split
    out = []
    for n, (module, lessons) in enumerate(groups.items(), 1):
        fname = f"{n:02d}-{slug(module or 'lessons')[:40]}.md"
        text = "\n\n".join([f"# {module or 'Lessons'}", f"Notes of {len(lessons)} lesson(s) from {course}."] +
                            [f"## {x['title']}\n\n{_demote(x['body'])}" for x in lessons]) + "\n"
        out.append({"file": fname, "module": module or "Lessons", "titles": [x["title"] for x in lessons],
                    "keys": set().union(*(x["keys"] for x in lessons)), "text": text})
    return out


def link_steps(data: dict, references: list[dict]) -> dict:
    """Turn `[ref: Lesson title]` in each step into a link to the reference file holding that lesson.
    A ref that matches no lesson stays as plain text and is counted."""
    linked = missed = 0
    if not references:
        return {"linked": 0, "missed": 0}

    def one(title: str) -> str:
        nonlocal linked, missed
        key = _norm(title)
        for r in references:
            if key and key in r["keys"]:
                linked += 1
                return f"[ref: {title.strip()}](references/{r['file']})"
        missed += 1
        return f"[ref: {title.strip()}]"

    def fix(m):                                # "[ref: A; B]" names two lessons
        return ", ".join(one(t) for t in m.group(1).split(";") if t.strip())
    for key in ("steps", "gotchas", "when_not"):
        data[key] = [REF_RE.sub(fix, str(st)) for st in data.get(key) or []]
    return {"linked": linked, "missed": missed}


def build_from_course(s: Settings, ai: AIClient, cat: library.Catalog, course: str,
                      name: str | None = None) -> tuple[Path, dict]:
    """Build a draft skill from a course's lesson notes or a book's chapter notes."""
    kind = courses.kind_of(cat, course)
    folder = courses.folder_for(s, cat, course)
    if not folder.is_dir():
        raise ValueError(f"no notes for {kind} {course!r} in {folder}")
    notes, refs = notes_from_paths([folder])
    summary = folder / courses.summary_name(kind)
    if summary.exists():
        _, body = courses._read_note(summary)
        notes = f"### {kind.capitalize()} summary\n{body}\n\n{notes}"
    out, report = build(s, ai, source=f"{kind}: {course}", notes=notes, refs=refs, name=name,
                        references=course_references(s, cat, course))
    cat.add_spend(report["cost_usd"], "skill")          # counts toward the daily budget
    if cat.course_get(course):
        cat.course_update(course, skill_name=report["name"])
    return out, report


def list_drafts(s: Settings) -> list[dict]:
    out = []
    root = drafts_dir(s)
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        rep = d / "_build.json"
        if rep.exists():
            out.append(json.loads(rep.read_text(encoding="utf-8")) | {"path": str(d)})
    return out


def check_draft(folder: Path) -> list[str]:
    """Format problems that would stop the skill from loading."""
    problems = []
    md = folder / "SKILL.md"
    if not md.exists():
        return ["SKILL.md missing"]
    text = md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return ["no frontmatter"]
    front = yaml.safe_load(text[3:text.find("\n---", 3)]) or {}
    if front.get("name") != folder.name:
        problems.append(f"name {front.get('name')!r} does not match folder {folder.name!r}")
    if not 20 <= len(str(front.get("description", ""))) <= 1024:
        problems.append("description must be 20-1024 characters")
    if "## Steps" not in text:
        problems.append("no Steps section")
    for link in sorted(set(re.findall(r"\]\((references/[^)\s]+)\)", text))):
        if not (folder / link).is_file():
            problems.append(f"{link} is linked but missing")
    rep = folder / "_build.json"
    if rep.exists():
        report = json.loads(rep.read_text(encoding="utf-8"))
        if report.get("unchecked") or report.get("check_model") == "unchecked":
            problems.append(f"{len(report.get('unchecked') or [])} line(s) were never checked against the notes; "
                            "run skill build again")
    return problems


def approve(s: Settings, name: str, skills_dir: Path, *, replace: bool = False) -> Path:
    """Copy a checked draft into the skill library, with _source.json and an INDEX.md line."""
    src = drafts_dir(s) / name
    if not src.is_dir():
        raise ValueError(f"no draft named {name!r}")
    problems = check_draft(src)
    if problems:
        raise ValueError("draft has problems: " + "; ".join(problems))
    dst = skills_dir / name
    if dst.exists():
        mine = (dst / "_source.json").exists() and json.loads(
            (dst / "_source.json").read_text(encoding="utf-8")).get("author") == "Summary-Hub"
        if not (replace and mine):
            raise ValueError(f"{dst} already exists" + ("" if mine else " and was not made by Summary-Hub"))
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    shutil.copy2(src / "SKILL.md", dst / "SKILL.md")
    files = ["SKILL.md"]
    if (src / "references").is_dir():
        shutil.copytree(src / "references", dst / "references")
        files += sorted(f"references/{f.name}" for f in (dst / "references").iterdir() if f.is_file())
    report = json.loads((src / "_build.json").read_text(encoding="utf-8"))
    (dst / "_source.json").write_text(json.dumps({
        "slug": name, "name": name, "source_url": report.get("source", ""), "author": "Summary-Hub",
        "grade": "-", "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files, "sources": report.get("sources", [])}, indent=1, ensure_ascii=False), encoding="utf-8")
    _index_line(skills_dir, name, (src / "SKILL.md").read_text(encoding="utf-8"))
    return dst


def _index_line(skills_dir: Path, name: str, skill_md: str) -> None:
    index = skills_dir / "INDEX.md"
    if not index.exists():
        return
    front = yaml.safe_load(skill_md[3:skill_md.find("\n---", 3)]) or {}
    desc = str(front.get("description", ""))
    line = f"- [{name}]({name}/SKILL.md) [-] {name} - {desc[:150]}{'…' if len(desc) > 150 else ''}"
    text = index.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not ln.startswith(f"- [{name}](")]
    head = "## summary-hub"
    if head not in lines:
        lines += ["", head]
    lines.insert(lines.index(head) + 1, line)
    index.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
