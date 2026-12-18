"""Upgrade notes written before P6 group 2: ingredients, tools, checklists and timed steps.

Opt in only. `plan` lists what would change without any AI call. `run` makes one writer call per note,
keeps a copy of the old note in <data>/note-backups/, and never touches a note that was edited by hand.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import library, prompts, sources
from .ai import nonce
from .config import Settings, cost_usd
from .library import NOTE_VERSION, Catalog
from .search import safe_rel, split_front

EDIT_GRACE_SECONDS = 120
NOTE_CHARS = 12000
CAPTION_CHARS = 30000
EST_USD = 0.002          # rough price of one upgrade call, for the plan only


def _processed(front: dict) -> datetime | None:
    raw = str(front.get("processed") or "")
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def edited_by_hand(front: dict, path: Path) -> bool:
    """True when the file is newer than the time Summary-Hub wrote it (or has no write time)."""
    done = _processed(front)
    if done is None:
        return True
    return path.stat().st_mtime > done.timestamp() + EDIT_GRACE_SECONDS


def candidates(s: Settings, paths: list[str] | None = None) -> list[str]:
    """Video notes (or the given notes and folders), relative to the library."""
    root = s.library_dir.resolve()
    bases = []
    for rel in paths or ["videos"]:
        p = safe_rel(s.library_dir, rel)
        if p is None or not p.exists():
            raise ValueError(f"not in the library: {rel}")
        bases.append(p)
    out = []
    for b in bases:
        for p in ([b] if b.is_file() else sorted(b.rglob("*.md"))):
            rel = p.resolve().relative_to(root).as_posix()
            if not any(part.startswith(".") for part in rel.split("/")) and not rel.startswith(("skills/", "flashcards/")):
                out.append(rel)
    return sorted(set(out))


def classify(s: Settings, rel: str, *, force: bool) -> str:
    """'todo', 'current' (already version 2), 'edited' (changed by hand) or 'skip' (not a Summary-Hub note)."""
    p = s.library_dir / rel
    front, _ = split_front(p.read_text(encoding="utf-8", errors="replace"))
    if not front.get("title") or front.get("platform") == "merged" or front.get("book"):
        return "skip"
    if edited_by_hand(front, p):
        return "edited"
    if int(front.get("note_version") or 1) >= NOTE_VERSION and not force:
        return "current"
    return "todo"


def plan(s: Settings, paths: list[str] | None = None, *, force: bool = False) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"todo": [], "current": [], "edited": [], "skip": []}
    for rel in candidates(s, paths):
        out[classify(s, rel, force=force)].append(rel)
    return out


def _apply(text: str, extra: dict, *, url: str, new_steps: list | None) -> str:
    """Put the new sections into the note text; every old section stays."""
    front, body = split_front(text)
    head, secs = library.split_sections(body)
    ntype = library.note_type_of(extra)
    byname = {h: i for i, (h, _) in enumerate(secs)}

    def put(name: str, content: str, after: tuple[str, ...]):
        if not content or name in byname:
            return
        at = 0
        for a in after:
            if a in byname:
                at = max(at, byname[a] + 1)
        secs.insert(at, [name, content])
        byname.clear()
        byname.update({h: i for i, (h, _) in enumerate(secs)})

    if ntype == "recipe":
        put("Ingredients", library._bullets(extra.get("ingredients") or []), ("Key points",))
    elif ntype == "howto":
        put("Tools and materials", library._bullets(extra.get("tools_materials") or []), ("Key points",))
    step_name = "Method" if ntype == "recipe" else "Steps"
    if "Steps" in byname and ntype == "recipe":
        secs[byname["Steps"]][0] = "Method"
        byname["Method"] = byname.pop("Steps")
    if new_steps:
        numbered = library._numbered(new_steps, url)
        if step_name in byname:
            secs[byname[step_name]][1] = numbered
        else:
            put(step_name, numbered, ("Key points", "Ingredients", "Tools and materials"))
    if ntype == "howto":
        put("Checklist", library._checklist(extra.get("checklist") or []), ("Steps", "Tools and materials", "Key points"))
    if ntype:
        front["note_type"] = ntype
    front["note_version"] = NOTE_VERSION
    front["processed"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    parts = ["---", yaml.safe_dump(front, sort_keys=False, allow_unicode=True).strip(), "---"]
    if head:
        parts.append(head)
    for h, c in secs:
        parts += [f"## {h}", c, ""]
    return "\n".join(parts).rstrip() + "\n"


def upgrade_one(s: Settings, ai, cat: Catalog, rel: str, *, times: bool = False) -> dict:
    """Upgrade one note. Returns {'changed': bool, 'usd': float, 'type': str, 'timed': bool}."""
    p = s.library_dir / rel
    text = p.read_text(encoding="utf-8", errors="replace")
    front, body = split_front(text)
    shown = re.sub(r"\n## Transcript\b.*", "", body, flags=re.S).strip()[:NOTE_CHARS]
    url = str(front.get("source") or "")
    cues = []
    if times and url.startswith("http"):
        work = s.work_dir / "upgrade-captions"
        try:
            cues = sources.fetch_cues(url, work)
        except Exception:  # noqa: BLE001 - times are optional
            cues = []
        shutil.rmtree(work, ignore_errors=True)
    captions = (f"Timed captions:\n{sources.timed_text(cues, duration=cues[-1][0] + 5)[:CAPTION_CHARS]}\n" if cues else "")
    prompt = prompts.UPGRADE.format(
        steps_rule=prompts.UPGRADE_STEPS_TIMED if cues else prompts.UPGRADE_STEPS_PLAIN,
        note=shown, captions=captions, nonce=nonce())
    data, res = ai.chat_json("writer", [{"role": "user", "content": prompt}])
    usd = cost_usd(s, res.model, res.usage)
    cat.add_spend(usd, "upgrade")
    new_steps = data.get("steps") if cues and isinstance(data.get("steps"), list) and data.get("steps") else None
    new_text = _apply(text, data, url=url, new_steps=new_steps)
    backup = s.data_dir / "note-backups" / rel
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        shutil.copy2(p, backup)
    p.write_text(new_text, encoding="utf-8", newline="\n")
    return {"changed": new_text != text, "usd": usd, "type": library.note_type_of(data), "timed": bool(new_steps)}


def run(s: Settings, ai, cat: Catalog, paths: list[str] | None = None, *, force: bool = False,
        times: bool = False, limit: int | None = None) -> dict:
    rep = {"upgraded": [], "failed": [], "usd": 0.0, "stopped_by_budget": False, **{
        k: v for k, v in plan(s, paths, force=force).items() if k != "todo"}}
    todo = plan(s, paths, force=force)["todo"]
    if limit is not None:
        todo = todo[:limit]
    for rel in todo:
        if cat.spent_today() >= s.daily_usd_max:
            rep["stopped_by_budget"] = True
            break
        try:
            r = upgrade_one(s, ai, cat, rel, times=times)
        except Exception as e:  # noqa: BLE001
            rep["failed"].append(f"{rel}: {str(e)[:120]}")
            continue
        rep["usd"] += r["usd"]
        rep["upgraded"].append((rel, r["type"], r["timed"]))
    return rep
