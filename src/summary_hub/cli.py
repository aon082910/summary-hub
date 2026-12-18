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
    res = intake.enqueue_many(cat, links, "facebook-export")
    cat.close()
    print("added:", res)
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
    finally:
        cat.close()
    return 2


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
        finally:
            cat.close()
            ai.close()
        print(f"draft {rep['name']}: {rep['steps_kept']} steps kept, {len(rep['steps_dropped'])} dropped, "
              f"${rep['cost_usd']:.4f}")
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


def cmd_serve(args) -> int:
    from . import web
    web.serve(host=args.host, port=args.port, workers=args.workers)
    return 0


def cmd_reset_password(args) -> int:
    from .auth import USER, Auth
    s = load_settings()
    Auth(s.data_dir / "auth.json").reset()
    print(f"password for {USER} removed. Restart 'summary-hub serve'; it prints a new setup code for the first login.")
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
    co.add_argument("action", choices=["add", "list", "summarize"])
    co.add_argument("target", nargs="?", help="course folder (add) or course name (summarize)")
    co.add_argument("--name", help="course name (default: the folder name)")
    co.add_argument("--force", action="store_true", help="redo lessons that are already done")
    co.add_argument("--queue-only", action="store_true")
    co.add_argument("--workers", type=int, default=2)
    co.set_defaults(fn=cmd_course)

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

    rp = sub.add_parser("reset-password", help="forget the web password; the next start prints a new setup code")
    rp.set_defaults(fn=cmd_reset_password)

    ck = sub.add_parser("check", help="show settings and test the AI endpoints")
    ck.set_defaults(fn=cmd_check)

    args = p.parse_args(argv)
    # Everything goes to stdout: the `uc run` key wrapper treats any stderr text as a failure.
    sys.stderr = sys.stdout
    logging.basicConfig(stream=sys.stdout, level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
