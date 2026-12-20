"""summary-hub command line."""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

import httpx

from . import __version__
from . import courses, intake, runner, skills, sources
from .ai import AIClient
from .config import load_settings
from .library import Catalog


def _run_queue(s, args) -> int:
    stats = runner.run(s, workers=args.workers, watch=getattr(args, "watch", False),
                       inbox_every=getattr(args, "inbox_every", 60),
                       inbox_once=getattr(args, "inbox_once", False))
    print("run finished:", stats)
    return 1 if stats.failed else 0


def cmd_add(args) -> int:
    s = load_settings()
    items: list[tuple[str, str]] = []
    for t in args.items:
        if sources.is_url(t) and intake.is_playlist(t):
            found = intake.expand_playlist(t, limit=args.limit, since=args.since or "")
            print(f"playlist/channel: {len(found)} video(s) from {t}")
            items += found
        else:
            items.append((t, ""))
    if args.list:
        items += intake.read_link_list(Path(args.list).read_text(encoding="utf-8", errors="replace"))
    if not items:
        print("nothing to add")
        return 1
    cat = Catalog(s.catalog_path)
    res = intake.enqueue_many(cat, items, "list" if args.list else "cli", force=args.force)
    cat.close()
    print("added:", res)
    return 0 if args.queue_only else _run_queue(s, args)


def cmd_import_facebook(args) -> int:
    s = load_settings()
    links, ignored = intake.parse_facebook_export(Path(args.path), only_saved=not args.all_files)
    print(f"found {len(links)} video link(s); {ignored} other link(s) ignored")
    if args.dry_run:
        for url, title in links[:args.show]:
            print(f"  {url}  {title[:60]}")
        return 0
    cat = Catalog(s.catalog_path)
    from . import saved
    saved.record(cat, links)
    res = intake.enqueue_many(cat, links, "facebook-export")
    cat.close()
    print("added:", res)
    print("when it is processed, list what to remove from Facebook with: summary-hub saved")
    return 0 if not args.run else _run_queue(s, args)


def cmd_run(args) -> int:
    return _run_queue(load_settings(), args)


def cmd_status(args) -> int:
    s = load_settings()
    cat = Catalog(s.catalog_path)
    rows = cat.rows()
    for r in rows[-args.last:]:
        label = (r["title_hint"] or r["source"])[:70]
        extra = f" try {r['attempts']}" if (r["attempts"] or 0) > 1 else ""
        print(f"{r['id']:>5} {r['status']:<8} {r['cleanup']:<8} {label}{extra}")
        if r["status"] in ("failed", "queued") and r["error"]:
            print(f"       error: {r['error'][:160]}")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("totals:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "empty")
    due, later = cat.pending_count()
    if lines := courses.status_lines(cat):
        print("courses and books:")
        print("\n".join(lines))
    print(f"queue: {due} due now, {later} waiting to retry. "
          f"Spent today: ${cat.spent_today():.4f} of ${s.daily_usd_max:.2f}")
    cat.close()
    return 0


def cmd_course(args) -> int:
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "add":
            folder = Path(args.target)
            if not folder.is_dir():
                print(f"not a folder: {folder}")
                return 2
            c = courses.add_course(cat, folder, args.name, force=args.force)
            print(f"course {c['course']}: {c['lessons']} lessons; queued {c['queued']}, "
                  f"already done {c['done']}, already queued {c['open']}")
            if args.queue_only:
                return 0
            cat.close()
            return _run_queue(s, args)
        if args.action == "list":
            print("\n".join(courses.status_lines(cat)) or "no courses yet")
            return 0
        if args.action == "summarize":
            ai = AIClient(s)
            try:
                print(courses.summarize_course(s, ai, cat, args.target))
            finally:
                ai.close()
            return 0
        if args.action in ("show", "retry"):
            if not args.target or not cat.course_get(args.target):
                print("give the course or book name (see: summary-hub course list)")
                return 2
            if args.action == "show":
                p = courses.progress(s, cat, args.target)
                print(f"{p['kind']} {p['name']}: {p['status']}, {p['done']}/{p['total']} done, {p['failed']} failed, "
                      f"{p['open']} waiting, ${p['cost']:.4f}" + (f", summary {p['summary']}" if p["summary"] else ""))
                for m in p["modules"]:
                    print(f"  {m['name']}: {m['done']}/{len(m['lessons'])}")
                    for x in m["lessons"]:
                        if x["status"] not in ("done", "skipped"):
                            print(f"    {x['status']:<8} {x['lesson'][:60]} {x['error'][:80]}")
                return 0
            n = courses.retry_failed(cat, args.target)
            print(f"queued {n} failed lesson(s) again")
            if n == 0 or args.queue_only:
                return 0
            cat.close()
            return _run_queue(s, args)
    finally:
        cat.close()
    return 2


def cmd_sophub(args) -> int:
    from . import sophub
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "list":
            if msg := sophub.configured(s):
                print("not set up yet:", msg)
            rows = sophub.candidates(s, cat)
            for r in rows:
                print(f"  {'sent ' + r['sent'][:10] if r['sent'] else 'not sent':<16} [{r['type']}] {r['rel']}")
            print(f"{len(rows)} how-to and recipe note(s). Send one with: summary-hub sophub send <note path>")
            return 0
        if not args.note:
            print("give the note path (relative to the library)")
            return 2
        try:
            res = sophub.send(s, cat, args.note, again=args.again)
        except sophub.SopHubError as e:
            print(f"not sent: {e}")
            return 1
        print(f"sent as a draft guide with {res['steps']} step(s): {res['url']}")
        return 0
    finally:
        cat.close()


def cmd_book(args) -> int:
    from . import books
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "add":
            if not args.target:
                print("give the book file: summary-hub book add <file.epub|pdf|docx|md|txt>")
                return 2
            try:
                c = books.add_book(s, cat, Path(args.target), title=args.title, author=args.author, force=args.force)
            except (books.BookError, FileNotFoundError) as e:
                print(f"cannot add book: {e}")
                return 2
            if c.get("same_file"):
                print(f"already added as book {c['course']} ({c['chapters']} chapters); use --force to redo it")
                return 0
            print(f"book {c['course']} ({c['format']}): {c['chapters']} chapters; queued {c['queued']}, "
                  f"already done {c['done']}, already queued {c['open']}")
            if args.queue_only:
                return 0
            cat.close()
            return _run_queue(s, args)
        if args.action == "list":
            lines = [ln for ln in courses.status_lines(cat) if "[book]" in ln]
            print("\n".join(lines) or "no books yet")
            return 0
        if args.action == "summarize":
            ai = AIClient(s)
            try:
                print(courses.summarize_course(s, ai, cat, args.target))
            finally:
                ai.close()
            return 0
        if args.action == "chapters":     # preview the split without queueing anything
            book = books.read_book(Path(args.target))
            t, a = books.book_names(book, Path(args.target), args.title, args.author)
            print(f"{t} by {a} ({book.fmt}), {len(book.chapters)} chapters:")
            for i, ch in enumerate(book.chapters, 1):
                print(f"  {i:>3}. {ch.title[:70]:<70} {len(ch.text):>7} chars {ch.ref}")
            return 0
    finally:
        cat.close()
    return 2


def cmd_skill(args) -> int:
    s = load_settings()
    if args.action == "list":
        drafts = skills.list_drafts(s)
        for d in drafts:
            flag = f", {len(d['unchecked'])} UNCHECKED" if d.get("unchecked") else ""
            print(f"{d['name']}: {d['steps_kept']} steps ({len(d['steps_dropped'])} dropped by the check{flag}), "
                  f"from {d['source']}, ${d.get('cost_usd', 0):.4f}\n    {d['path']}")
        print(f"{len(drafts)} draft(s). Approve one with: summary-hub skill approve <name>")
        return 0
    if args.action == "build":
        cat, ai = Catalog(s.catalog_path), AIClient(s)
        try:
            if args.course:
                folder, rep = skills.build_from_course(s, ai, cat, args.course, args.name)
            else:
                paths = [Path(p) for p in args.notes]
                notes, refs = skills.notes_from_paths(paths)
                folder, rep = skills.build(s, ai, source=", ".join(p.name for p in paths), notes=notes,
                                           refs=refs, name=args.name)
                cat.add_spend(rep["cost_usd"], "skill")
        finally:
            cat.close()
            ai.close()
        print(f"draft {rep['name']}: {rep['steps_kept']} steps kept, {len(rep['steps_dropped'])} dropped, "
              f"${rep['cost_usd']:.4f}")
        if rep.get("reference_files"):
            sl = rep.get("step_links") or {}
            print(f"  {len(rep['reference_files'])} reference file(s); {sl.get('linked', 0)} step link(s), "
                  f"{sl.get('missed', 0)} not matched to a lesson")
        if rep.get("unchecked"):
            print(f"  WARNING: {len(rep['unchecked'])} line(s) could not be checked; build again before approving")
        for d in rep["steps_dropped"]:
            print(f"  dropped: {d['step'][:100]} ({d['why'][:80]})")
        print(f"review {folder / 'SKILL.md'}, then: summary-hub skill approve {rep['name']}")
        return 0
    if args.action == "approve":
        target = Path(args.to) if args.to else s.skills_dir
        if target is None:
            print("set SUMMARY_HUB_SKILLS_DIR or pass --to <skill library folder>")
            return 2
        dst = skills.approve(s, args.name, target, replace=args.replace)
        print(f"approved: {dst}")
        return 0
    return 2


def cmd_cleanup(args) -> int:
    """List downloaded media waiting for deletion; delete only the ids given with --approve."""
    s = load_settings()
    cat = Catalog(s.catalog_path)
    pending = cat.rows("cleanup='pending' and media_path is not null")
    if not args.approve:
        total = 0
        for r in pending:
            p = Path(r["media_path"])
            folder = p.parent if p.parent.name.startswith("item-") else None
            files = [f for f in folder.rglob("*") if f.is_file()] if folder and folder.exists() else \
                ([p] if p.exists() else [])
            size = sum(f.stat().st_size for f in files)
            total += size
            print(f"{r['id']:>5} {size / 1e6:8.1f} MB  {p}")
        print(f"{len(pending)} files, {total / 1e6:.1f} MB waiting. "
              f"Delete with: summary-hub cleanup --approve <id> [<id> ...] or --approve all")
        cat.close()
        return 0
    ids = {r["id"] for r in pending} if args.approve == ["all"] else {int(i) for i in args.approve}
    for r in pending:
        if r["id"] not in ids:
            continue
        p = Path(r["media_path"])
        folder = p.parent
        if folder.name.startswith("item-") and folder.parent.resolve() == s.work_dir.resolve():
            shutil.rmtree(folder, ignore_errors=True)   # Summary-Hub made this folder
            print(f"deleted {folder}")
        elif p.exists():
            p.unlink()
            print(f"deleted {p}")
        cat.update(r["id"], cleanup="deleted")
    cat.close()
    return 0


def _index(s):
    from .search import Index
    return Index(s)


def _ai_if_keys(s):
    return AIClient(s) if any(s.keys.values()) else None


def cmd_index(args) -> int:
    s = load_settings()
    idx = _index(s)
    if args.rebuild_vectors:
        idx.clear_vectors()
        print("vectors cleared; they are made again now")
    ai = None if args.no_embed else _ai_if_keys(s)
    if ai is None and not args.no_embed:
        print("no API key set: keyword index only (meaning search needs the embed tier)")
    stats = idx.update(ai)
    c = idx.counts()
    print(f"notes {stats['notes']} (added {stats['added']}, changed {stats['changed']}, removed {stats['removed']}); "
          f"embedded now {stats['embedded']}; vectors {c['embedded']}/{c['chunks']} chunks, model {c['model']}")
    if stats["embed_error"]:
        print("embedding error:", stats["embed_error"])
    return 1 if stats["embed_error"] else 0


def cmd_search(args) -> int:
    s = load_settings()
    idx = _index(s)
    idx.update(min_interval=30)
    hits = idx.search(" ".join(args.query), ai=_ai_if_keys(s), limit=args.limit, kind=args.kind)
    if not hits:
        print("no matches")
    for i, h in enumerate(hits, 1):
        sec = f" > {h.heading}" if h.heading else ""
        print(f"{i:>2}. [{h.kind}] {h.title}{sec}\n    {h.path}\n    {h.snippet}")
    return 0


def cmd_ask(args) -> int:
    from .search import ask
    s = load_settings()
    ai = _ai_if_keys(s)
    if ai is None:
        print("ask needs an API key (OMNIROUTE_API_KEY or AIHUB_API_KEY)")
        return 2
    idx = _index(s)
    idx.update(ai, min_interval=30, embed_limit=500)
    cat = Catalog(s.catalog_path)
    try:
        if cat.spent_today() >= s.daily_usd_max:
            print(f"daily budget of ${s.daily_usd_max:.2f} is used up; try again tomorrow")
            return 2
        res = ask(idx, ai, " ".join(args.question), catalog=cat)
    finally:
        cat.close()
    print(res["answer"])
    if res["sources"]:
        print("\nSources:")
        for src in res["sources"]:
            sec = f" > {src['heading']}" if src["heading"] else ""
            print(f"  [{src['n']}] {src['title']}{sec}  ({src['path']})")
    if res.get("model"):
        print(f"\n({res['model']}, ${res.get('usd', 0):.4f})")
    return 0


def cmd_obsidian(args) -> int:
    from . import obsidian
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "add":
            for rel in args.paths:
                print("chosen:", obsidian.include(s, cat, rel))
        elif args.action == "remove":
            for rel in args.paths:
                print(("removed: " if obsidian.exclude(cat, rel) else "was not chosen: ") + rel)
        elif args.action == "list":
            chosen = obsidian.includes(cat)
            print("\n".join(chosen) if chosen else "nothing chosen yet (obsidian add <note or folder>)")
            print(f"vault folder: {s.obsidian_dir or 'not set (SUMMARY_HUB_OBSIDIAN_DIR)'}")
        elif args.action == "recopy":
            for rel in args.paths:
                obsidian.forget_deleted(cat, rel.replace("\\", "/"))
                print("will copy again on the next sync:", rel)
        else:
            rep = obsidian.sync(s, cat, dry_run=args.dry_run)
            label = "would copy" if args.dry_run else "copied"
            for key, title in (("copied", label), ("updated", "updated"), ("edited_in_vault", "kept your vault edits"),
                               ("deleted_in_vault", "deleted in the vault, not copied again"),
                               ("not_ours", "a different file already has this name in the vault, skipped")):
                for rel in rep[key]:
                    print(f"{title}: {rel}")
            print(f"copied {len(rep['copied'])}, updated {len(rep['updated'])}, unchanged {len(rep['unchanged'])}, "
                  f"skipped {len(rep['edited_in_vault']) + len(rep['deleted_in_vault']) + len(rep['not_ours'])}")
    except ValueError as e:
        print(e)
        return 2
    finally:
        cat.close()
    return 0


def cmd_merge(args) -> int:
    from . import merge
    s = load_settings()
    cat = Catalog(s.catalog_path)
    ai = _ai_if_keys(s)
    try:
        if args.action == "scan":
            idx = _index(s)
            idx.update(ai, min_interval=30, embed_limit=500)
            try:
                rep = merge.scan(idx, cat, threshold=args.threshold)
            except merge.MergeError as e:
                print(e)
                return 2
            print(f"{rep['notes']} notes checked; {rep['added']} new proposal(s), {rep['pending']} waiting for you")
            args.action = "list"
        if args.action == "list":
            for prop in merge.proposals(cat, None if args.all else "pending"):
                print(f"#{prop['id']} [{prop['status']}] similarity {prop['sim']:.2f}")
                for rel, title in merge.titles(s, prop):
                    print(f"    {title}  ({rel})")
                if prop["merged_path"]:
                    print(f"    -> {prop['merged_path']}")
            print("merge one with: summary-hub merge apply <id>   (or: merge review)")
            return 0
        if args.action == "dismiss":
            for i in args.ids:
                print(f"#{i}: " + ("dismissed" if merge.dismiss(cat, i) else "not pending"))
            return 0
        if ai is None:
            print("merging needs an API key (OMNIROUTE_API_KEY or AIHUB_API_KEY)")
            return 2
        ids = args.ids
        if args.action == "review":
            ids = []
            for prop in merge.proposals(cat, "pending"):
                print(f"\n#{prop['id']} similarity {prop['sim']:.2f}")
                for rel, title in merge.titles(s, prop):
                    print(f"    {title}  ({rel})")
                ans = input("Merge these into one best-version note? [y]es / [n]ot now / [d]ismiss / [q]uit: ").strip().lower()
                if ans.startswith("q"):
                    break
                if ans.startswith("d"):
                    merge.dismiss(cat, prop["id"])
                elif ans.startswith("y"):
                    ids.append(prop["id"])
        rc = 0
        for i in ids:
            try:
                print(f"#{i}: merged into {merge.apply(s, ai, cat, i)}")
            except merge.MergeError as e:
                print(f"#{i}: {e}")
                rc = 1
        return rc
    finally:
        cat.close()


def cmd_flashcards(args) -> int:
    from . import flashcards
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "list":
            for c in flashcards.summary(s, cat):
                print(f"{c['name']} [{c['kind']}]: {c['notes']} notes, {c['cards']} cards")
            return 0
        if not args.target:
            print("give a course or book name, or a library folder or note")
            return 2
        try:
            if args.action == "export":
                label, rels = flashcards.targets(s, cat, args.target)
                files = flashcards.export(s, cat, label, rels)
                print("\n".join(files) if files else "no cards yet: run 'flashcards make' first")
                return 0
            ai = _ai_if_keys(s)
            if ai is None:
                print("making cards needs an API key (OMNIROUTE_API_KEY or AIHUB_API_KEY)")
                return 2
            rep = flashcards.make(s, ai, cat, args.target, per_note=args.per_note, force=args.force, limit=args.limit)
        except flashcards.CardError as e:
            print(e)
            return 2
        print(f"{rep['label']}: {rep['cards']} cards from {rep['notes']} notes "
              f"({rep['made']} notes asked, {rep['reused']} reused), ${rep['usd']:.4f}")
        if rep["stopped_by_budget"]:
            print(f"stopped: daily budget of ${s.daily_usd_max:.2f} used up; run again tomorrow to finish")
        for f in rep["failed"]:
            print("failed:", f)
        for f in rep["files"]:
            print("wrote", f)
        return 0
    finally:
        cat.close()


def cmd_backup(args) -> int:
    from . import backup
    s = load_settings()
    try:
        if args.action == "list":
            items = backup.listing(s)
            for p in items:
                print(f"{p.name}  {p.stat().st_size // 1024} KB")
            print(f"{len(items)} backup(s) in {backup.backup_dir(s)} (keeping {s.backup_keep or 'none'})")
        elif args.action == "make":
            print(f"saved {backup.make(s)}")
        else:
            if not args.name:
                print("give the backup file name (see 'summary-hub backup list')")
                return 2
            if not args.apply:
                print(f"Would restore {args.name} as the catalog. Stop 'serve', then add --apply "
                      "(the current catalog is saved as a backup first).")
                return 0
            print(f"restored {backup.restore(s, args.name).name}; start 'serve' again")
    except ValueError as e:
        print(e)
        return 2
    return 0


def cmd_inbox(args) -> int:
    from .runner import inbox_held
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "release":
            cat.kv_set("inbox_hold", "released")
            print("inbox scan released: files in Processing will be picked up")
            return 0
        print("inbox scan is on hold (catalog empty but the library has notes)" if inbox_held(s, cat)
              else "inbox scan is active")
    finally:
        cat.close()
    return 0


def cmd_costs(args) -> int:
    from . import costs
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        rep = costs.report(cat, days=args.days, top=args.top)
    finally:
        cat.close()
    print(f"last {rep['days']} day(s) since {rep['since']}: ${rep['total']:.4f} "
          f"(today ${rep['today']:.4f} of ${s.daily_usd_max:.2f}); average ${rep['avg_item']:.4f} per item")
    for kind, usd in rep["by_kind"]:
        print(f"  {kind:<26} ${usd:.4f}")
    if rep["top_items"]:
        print("most expensive items:")
        for it in rep["top_items"]:
            print(f"  ${it['usd']:.4f}  #{it['id']} {it['title']}")
    return 0


def cmd_import_catalog(args) -> int:
    from . import importcat
    s = load_settings()
    try:
        rep = importcat.run(s, args.catalog, library_from=args.library_from,
                            processing_from=args.processing_from, apply=args.apply, replace=args.replace)
    except ValueError as e:
        print(e)
        return 2
    print(f"{rep['items']} item(s) in the old catalog; {rep['changed']} path(s) rewritten, {rep['left']} left as they were")
    print(f"old library folder: {rep['library_from'] or 'not found'} -> {s.library_dir}")
    print(f"old processing folder: {rep['processing_from'] or 'not found'} -> {s.processing_dir}")
    for a, b in rep["examples"]:
        print(f"  {a}\n    -> {b}")
    if rep["left"]:
        print("some paths are outside both folders; give --library-from / --processing-from if they should move too")
    if not rep["applied"]:
        print(f"Nothing changed. Stop 'serve', then add --apply to put the catalog at {rep['target']}" +
              (f" (it already has {rep['existing_items']} item(s); also add --replace)" if rep["existing_items"] else ""))
        return 0
    if rep["backup"]:
        print(f"old catalog kept as {rep['backup']}")
    print("catalog imported; the search index will be rebuilt at the next start")
    return 0


def cmd_upgrade(args) -> int:
    from . import upgrade
    s = load_settings()
    try:
        plan = upgrade.plan(s, args.paths or None, force=args.force)
    except ValueError as e:
        print(e)
        return 2
    print(f"{len(plan['todo'])} note(s) to upgrade; {len(plan['current'])} already current, "
          f"{len(plan['edited'])} edited by hand (never changed), {len(plan['skip'])} not video notes")
    if not args.apply:
        for rel in plan["todo"][:args.show]:
            print("  ", rel)
        print(f"about ${len(plan['todo']) * upgrade.EST_USD:.2f} of AI cost. Nothing changed; add --apply to upgrade "
              f"(old copies go to {s.data_dir / 'note-backups'}).")
        return 0
    ai = _ai_if_keys(s)
    if ai is None:
        print("upgrading needs an API key (OMNIROUTE_API_KEY or AIHUB_API_KEY)")
        return 2
    cat = Catalog(s.catalog_path)
    try:
        rep = upgrade.run(s, ai, cat, args.paths or None, force=args.force, times=args.times, limit=args.limit)
    finally:
        cat.close()
    for rel, kind, timed in rep["upgraded"]:
        print(f"upgraded {rel}" + (f" [{kind}]" if kind else "") + (" [timed steps]" if timed else ""))
    for f in rep["failed"]:
        print("failed:", f)
    if rep["stopped_by_budget"]:
        print(f"stopped: daily budget of ${s.daily_usd_max:.2f} used up; run again tomorrow")
    print(f"{len(rep['upgraded'])} upgraded, {len(rep['failed'])} failed, ${rep['usd']:.4f}")
    return 1 if rep["failed"] else 0


def cmd_watch(args) -> int:
    from . import watch
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        if args.action == "add":
            try:
                sid = watch.add(cat, args.target or "", args.name or "", args.backfill)
            except ValueError as e:
                print(e)
                return 2
            print(f"watching #{sid}; the first check queues the newest {args.backfill} video(s) "
                  f"and remembers the rest. Check now: summary-hub watch check")
        elif args.action == "remove":
            print("removed" if watch.remove(cat, int(args.target or 0)) else "no such source")
        elif args.action == "check":
            rep = watch.check(cat)
            print(f"checked {rep['checked']} source(s); queued {rep['queued']} new video(s)")
            for e in rep["errors"]:
                print("error:", e)
            if rep["queued"] and not args.queue_only:
                cat.close()
                return _run_queue(s, args)
        else:
            for r in watch.sources_list(cat):
                print(f"#{r['id']} {r['name']}  {r['url']}  last check: {r['last_checked'] or 'never'}"
                      + (f"  ERROR {r['last_error']}" if r["last_error"] else ""))
            print(f"checked every {s.watch_every_hours:g} h while 'serve' runs")
    finally:
        cat.close()
    return 0


def cmd_digest(args) -> int:
    from . import digest
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        print("wrote", digest.write(s, cat, hours=args.hours))
    finally:
        cat.close()
    return 0


def cmd_weekly(args) -> int:
    from . import weekly
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        print("wrote", weekly.write(s, cat))
    finally:
        cat.close()
    return 0


def cmd_saved(args) -> int:
    from . import saved
    s = load_settings()
    cat = Catalog(s.catalog_path)
    try:
        rep = saved.report(s, cat)
        if not any(rep.values()):
            print("no Facebook Saved links yet: run 'summary-hub import-facebook <export>' first")
            return 2
        for key, label in saved.CATEGORIES:
            print(f"{len(rep[key]):>5}  {label}")
        for f in saved.write(s, cat, with_csv=not args.no_csv):
            print("wrote", f)
    finally:
        cat.close()
    return 0


def cmd_ideas(args) -> int:
    from . import ideas
    s = load_settings()
    path = s.library_dir / ideas.IDEAS_REL
    if args.action == "show":
        print(path.read_text(encoding="utf-8") if path.is_file() else "no ideas file yet: run 'summary-hub ideas scan'")
        return 0
    ai = _ai_if_keys(s)
    if ai is None:
        print("scanning for ideas needs an API key (OMNIROUTE_API_KEY or AIHUB_API_KEY)")
        return 2
    cat = Catalog(s.catalog_path)
    try:
        rep = ideas.scan(s, ai, cat, limit=args.limit, force=args.force)
    finally:
        cat.close()
    print(f"{rep['candidates']} business note(s) not read yet; read {rep['asked']}; {rep['ideas']} new idea(s), "
          f"${rep['usd']:.4f}")
    if rep["stopped_by_budget"]:
        print(f"stopped: daily budget of ${s.daily_usd_max:.2f} used up")
    for f in rep["failed"]:
        print("failed:", f)
    if rep["ideas"]:
        print("added to", path)
    return 0


def cmd_serve(args) -> int:
    from . import web
    web.serve(host=args.host, port=args.port, workers=args.workers)
    return 0


def cmd_reset_password(args) -> int:
    from .auth import Auth, username
    s = load_settings()
    Auth(s.data_dir / "auth.json", announce=None).reset()
    print(f"Password for {username()} removed and every session signed out. The server log shows a new setup code "
          "within a minute (or when you open the web UI); no restart needed. Unraid: Docker, then Logs.")
    return 0


def cmd_check(args) -> int:
    s = load_settings()
    print(f"library:    {s.library_dir}")
    print(f"processing: {s.processing_dir}")
    print(f"catalog:    {s.catalog_path}")
    ok = True
    for name, url in s.endpoints.items():
        key = s.keys.get(name, "")
        try:
            r = httpx.get(url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"} if key else {},
                          timeout=8)
            state = f"HTTP {r.status_code}"
            ok &= r.status_code == 200
        except httpx.HTTPError as e:
            state, ok = type(e).__name__, False
        print(f"endpoint {name:<10} {url}  key={'set' if key else 'MISSING'}  {state}")
    for tier, refs in s.tiers.items():
        print(f"tier {tier:<8} " + " -> ".join(f"{r.endpoint}:{r.model}" for r in refs))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="summary-hub", description="Videos, courses and books to notes and skills.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def workers_arg(sp):
        sp.add_argument("--workers", type=int, default=2, help="items processed at the same time (default 2)")

    a = sub.add_parser("add", help="queue URLs, files, playlists or channels, then process the queue")
    a.add_argument("items", nargs="*", help="URLs, playlist/channel URLs or file paths")
    a.add_argument("--list", help="text or CSV file with URLs or paths")
    a.add_argument("--force", action="store_true", help="process again even if already done")
    a.add_argument("--limit", type=int, default=50, help="max videos taken from a playlist or channel")
    a.add_argument("--since", help="playlist/channel: skip videos older than YYYY-MM-DD (when the date is known)")
    a.add_argument("--queue-only", action="store_true", help="only add to the queue; process later with 'run'")
    workers_arg(a)
    a.set_defaults(fn=cmd_add)

    f = sub.add_parser("import-facebook", help="queue video links from a Facebook 'Download your information' export")
    f.add_argument("path", help="the export .zip, its unzipped folder, or one saved-items .json/.html file")
    f.add_argument("--all-files", action="store_true", help="read every file, not only saved items and collections")
    f.add_argument("--dry-run", action="store_true", help="only count and show the links")
    f.add_argument("--show", type=int, default=20, help="links shown with --dry-run")
    f.add_argument("--run", action="store_true", help="process the queue after importing")
    workers_arg(f)
    f.set_defaults(fn=cmd_import_facebook)

    r = sub.add_parser("run", help="process the queue")
    workers_arg(r)
    r.add_argument("--watch", action="store_true", help="keep running and pick up new files in the Processing folder")
    r.add_argument("--inbox-every", type=int, default=60, help="seconds between inbox scans with --watch")
    r.add_argument("--inbox-once", action="store_true",
                   help="scan the Processing folder once (files must be fully copied), then process")
    r.set_defaults(fn=cmd_run)

    st = sub.add_parser("status", help="show recent items")
    st.add_argument("--last", type=int, default=20)
    st.set_defaults(fn=cmd_status)

    c = sub.add_parser("cleanup", help="list or delete downloaded media (needs approval)")
    c.add_argument("--approve", nargs="+", metavar="ID", help="ids to delete, or 'all'")
    c.set_defaults(fn=cmd_cleanup)

    co = sub.add_parser("course", help="courses: add a folder of lessons, list, or redo a summary")
    co.add_argument("action", choices=["add", "list", "summarize", "show", "retry"])
    co.add_argument("target", nargs="?", help="course folder (add) or course name (summarize, show, retry)")
    co.add_argument("--name", help="course name (default: the folder name)")
    co.add_argument("--force", action="store_true", help="redo lessons that are already done")
    co.add_argument("--queue-only", action="store_true")
    co.add_argument("--workers", type=int, default=2)
    co.set_defaults(fn=cmd_course)

    so = sub.add_parser("sophub", help="send how-to and recipe notes to SOP-Hub as draft guides")
    so.add_argument("action", choices=["list", "send"])
    so.add_argument("note", nargs="?", help="note path inside the library (send)")
    so.add_argument("--again", action="store_true", help="send a note that was sent before (makes a second guide)")
    so.set_defaults(fn=cmd_sophub)

    bk = sub.add_parser("book", help="books: add an EPUB/PDF/DOCX/MD/TXT book, preview its chapters, list, "
                                     "or redo a summary")
    bk.add_argument("action", choices=["add", "chapters", "list", "summarize"])
    bk.add_argument("target", nargs="?", help="book file (add, chapters) or book name (summarize)")
    bk.add_argument("--title", help="book title (default: from the file)")
    bk.add_argument("--author", help="author (default: from the file)")
    bk.add_argument("--force", action="store_true", help="redo a book or chapters that are already done")
    bk.add_argument("--queue-only", action="store_true")
    bk.add_argument("--workers", type=int, default=2)
    bk.set_defaults(fn=cmd_book)

    sk = sub.add_parser("skill", help="build, list or approve Claude skills made from notes")
    sk.add_argument("action", choices=["build", "list", "approve"])
    sk.add_argument("name", nargs="?", help="skill name (approve; optional for build)")
    sk.add_argument("--course", "--book", dest="course", help="build from a course's or a book's notes (its name)")
    sk.add_argument("--notes", nargs="+", default=[], help="build from note files or folders")
    sk.add_argument("--to", help="skill library folder (default SUMMARY_HUB_SKILLS_DIR)")
    sk.add_argument("--replace", action="store_true", help="replace a skill Summary-Hub made before")
    sk.set_defaults(fn=cmd_skill)

    sv = sub.add_parser("serve", help="web UI plus the queue workers (Docker runs this)")
    sv.add_argument("--host", default=os.environ.get("SUMMARY_HUB_HOST", "0.0.0.0"))
    sv.add_argument("--port", type=int, default=int(os.environ.get("SUMMARY_HUB_PORT", "20170")))
    sv.add_argument("--workers", type=int, default=None, help="default SUMMARY_HUB_WORKERS or 2")
    sv.set_defaults(fn=cmd_serve)

    rp = sub.add_parser("reset-password", help="forget the web password and end all sessions; the server log shows a new setup code")
    rp.set_defaults(fn=cmd_reset_password)

    ck = sub.add_parser("check", help="show settings and test the AI endpoints")
    ck.set_defaults(fn=cmd_check)

    ix = sub.add_parser("index", help="update the search index (keyword + meaning) of the library")
    ix.add_argument("--no-embed", action="store_true", help="keyword index only, no AI calls")
    ix.add_argument("--rebuild-vectors", action="store_true", help="drop all vectors and embed again (after changing the embed model)")
    ix.set_defaults(fn=cmd_index)

    se = sub.add_parser("search", help="search the notes")
    se.add_argument("query", nargs="+")
    se.add_argument("--kind", choices=["video", "course", "book", "skill", "merged", "other"])
    se.add_argument("--limit", type=int, default=10)
    se.set_defaults(fn=cmd_search)

    ak = sub.add_parser("ask", help="ask a question; the answer comes only from your notes, with sources")
    ak.add_argument("question", nargs="+")
    ak.set_defaults(fn=cmd_ask)

    mc = sub.add_parser("mcp", help="MCP server on stdio for Claude (search_notes, get_note, browse, list_skills, get_skill)")
    mc.set_defaults(fn=None)

    mg = sub.add_parser("merge", help="find notes about the same video and merge them into one best-version note "
                                      "(originals are kept; every merge needs your OK)")
    mg.add_argument("action", choices=["scan", "list", "apply", "review", "dismiss"])
    mg.add_argument("ids", nargs="*", type=int, help="proposal ids (apply, dismiss)")
    mg.add_argument("--threshold", type=float, default=0.86, help="scan: how alike notes must be (0-1, default 0.86)")
    mg.add_argument("--all", action="store_true", help="list: also merged and dismissed proposals")
    mg.set_defaults(fn=cmd_merge)

    fc = sub.add_parser("flashcards", help="Anki and Obsidian flashcards from course, book or other notes")
    fc.add_argument("action", choices=["make", "export", "list"])
    fc.add_argument("target", nargs="?", help="course or book name, or a folder or note in the library")
    fc.add_argument("--per-note", type=int, default=6, help="most cards per note (default 6)")
    fc.add_argument("--force", action="store_true", help="make the cards again for notes that already have them")
    fc.add_argument("--limit", type=int, help="ask about at most this many notes in this run")
    fc.set_defaults(fn=cmd_flashcards)

    bu = sub.add_parser("backup", help="daily catalog copies: list, make one now, restore")
    bu.add_argument("action", choices=["list", "make", "restore"], nargs="?", default="list")
    bu.add_argument("name", nargs="?", help="backup file name (restore)")
    bu.add_argument("--apply", action="store_true", help="really restore (stop 'serve' first)")
    bu.set_defaults(fn=cmd_backup)

    ib = sub.add_parser("inbox", help="show or release the hold on the automatic inbox scan")
    ib.add_argument("action", choices=["status", "release"], nargs="?", default="status")
    ib.set_defaults(fn=cmd_inbox)

    wk = sub.add_parser("weekly", help="write this week's review note (also written by 'serve' on Sundays)")
    wk.set_defaults(fn=cmd_weekly)

    cs = sub.add_parser("costs", help="AI spending per kind of work and the most expensive items")
    cs.add_argument("--days", type=int, default=30)
    cs.add_argument("--top", type=int, default=10)
    cs.set_defaults(fn=cmd_costs)

    ic = sub.add_parser("import-catalog", help="bring a catalog from another machine and rewrite its paths "
                                               "(plan only unless --apply; stop 'serve' first)")
    ic.add_argument("catalog", help="the old catalog.sqlite")
    ic.add_argument("--library-from", help="old Finished folder (default: found in the catalog)")
    ic.add_argument("--processing-from", help="old Processing folder (default: found in the catalog)")
    ic.add_argument("--apply", action="store_true", help="really replace this machine's catalog")
    ic.add_argument("--replace", action="store_true", help="allow replacing a catalog that already has items (a backup is kept)")
    ic.set_defaults(fn=cmd_import_catalog)

    up = sub.add_parser("upgrade", help="add ingredients, tool lists, checklists and timed steps to older notes "
                                        "(plan only unless --apply)")
    up.add_argument("paths", nargs="*", help="notes or folders in the library (default: all videos)")
    up.add_argument("--apply", action="store_true", help="really rewrite the notes (old copies are kept)")
    up.add_argument("--force", action="store_true", help="also redo notes that are already upgraded")
    up.add_argument("--times", action="store_true", help="fetch captions again so steps get clip times (YouTube etc.)")
    up.add_argument("--limit", type=int, help="upgrade at most this many notes")
    up.add_argument("--show", type=int, default=20, help="notes listed in the plan")
    up.set_defaults(fn=cmd_upgrade)

    wt = sub.add_parser("watch", help="follow YouTube channels or playlists; new uploads are queued (checked while 'serve' runs)")
    wt.add_argument("action", choices=["add", "list", "remove", "check"])
    wt.add_argument("target", nargs="?", help="channel or playlist link (add) or source id (remove)")
    wt.add_argument("--name", help="add: a short name for the digest")
    wt.add_argument("--backfill", type=int, default=0, help="add: also queue the newest N videos at the first check")
    wt.add_argument("--queue-only", action="store_true", help="check: queue only, do not process now")
    workers_arg(wt)
    wt.set_defaults(fn=cmd_watch)

    dg = sub.add_parser("digest", help="write the morning digest note (what was finished lately)")
    dg.add_argument("--hours", type=float, default=24)
    dg.set_defaults(fn=cmd_digest)

    sd = sub.add_parser("saved", help="Facebook Saved clean-up report (after import-facebook)")
    sd.add_argument("--no-csv", action="store_true")
    sd.set_defaults(fn=cmd_saved)

    ib = sub.add_parser("ideas", help="business ideas from your business and marketing notes, added to one running note")
    ib.add_argument("action", choices=["scan", "show"])
    ib.add_argument("--limit", type=int, default=10, help="notes read in this run")
    ib.add_argument("--force", action="store_true", help="read notes again that were already read")
    ib.set_defaults(fn=cmd_ideas)

    ob = sub.add_parser("obsidian", help="copy chosen notes into an Obsidian vault folder (SUMMARY_HUB_OBSIDIAN_DIR)")
    ob.add_argument("action", choices=["add", "remove", "list", "sync", "recopy"])
    ob.add_argument("paths", nargs="*", help="notes or folders, relative to the library (add, remove, recopy)")
    ob.add_argument("--dry-run", action="store_true", help="sync: only show what would be copied")
    ob.set_defaults(fn=cmd_obsidian)

    args = p.parse_args(argv)
    if args.cmd == "mcp":
        # stdout is the MCP channel: no redirect, logs go to stderr
        from .mcp_server import run
        return run()
    # Everything goes to stdout: the `uc run` key wrapper treats any stderr text as a failure.
    sys.stderr = sys.stdout
    logging.basicConfig(stream=sys.stdout, level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
