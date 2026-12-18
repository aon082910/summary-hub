"""Drain the queue with a few worker threads; optionally keep watching the inbox."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from . import intake
from .ai import AIClient
from .config import Settings
from .library import Catalog
from .pipeline import run_item

log = logging.getLogger(__name__)


@dataclass
class RunStats:
    done: int = 0
    skipped: int = 0
    failed: int = 0
    retry: int = 0
    courses: int = 0
    stopped_for_budget: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def count(self, status: str):
        with self.lock:
            setattr(self, status, getattr(self, status) + 1)

    def __str__(self):
        s = f"done {self.done}, skipped {self.skipped}, failed {self.failed}, retry later {self.retry}"
        if self.courses:
            s += f", course/book summaries {self.courses}"
        return s + (" (stopped: daily budget reached)" if self.stopped_for_budget else "")


def _say(msg: str):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def worker(s: Settings, stats: RunStats, stop: threading.Event, *, name: str, keep_waiting: bool):
    cat, ai = Catalog(s.catalog_path), AIClient(s)
    try:
        while not stop.is_set():
            if cat.spent_today() >= s.daily_usd_max:
                if not stats.stopped_for_budget:
                    _say(f"daily budget ${s.daily_usd_max:.2f} reached; pausing until tomorrow (UTC)")
                stats.stopped_for_budget = True
                if not keep_waiting:
                    return
                stop.wait(300)
                continue
            row = cat.claim()
            if row is None:
                if not keep_waiting:
                    return
                stop.wait(10)
                continue
            label = row["title_hint"] or row["source"]
            _say(f"[{name}] start #{row['id']} {label[:90]}")
            t0 = time.time()
            out = run_item(s, ai, cat, row)
            stats.count(out.status)
            extra = f" -> {out.note_path}" if out.note_path else ""
            if out.message and out.status != "done":
                extra += f" ({out.message[:160]})"
            _say(f"[{name}] {out.status} #{row['id']} in {time.time() - t0:.0f}s{extra}")
    finally:
        cat.close()
        ai.close()


def finish_courses(s: Settings, cat: Catalog, stats: RunStats) -> None:
    """Course summary pages, then a draft skill for courses that teach a method."""
    from . import courses, skills
    if not cat.courses_ready() or cat.spent_today() >= s.daily_usd_max:
        return
    ai = AIClient(s)
    try:
        for path in courses.summarize_ready(s, ai, cat, say=_say):
            stats.count("courses")
            front, _ = courses._read_note(path)
            name = front.get("course") or front.get("book")
            row = cat.course_get(name) if name else None
            has_draft = bool(row and row["skill_name"] and (skills.drafts_dir(s) / row["skill_name"]).exists())
            if front.get("skill_worthy") and s.auto_skill_drafts and name and not has_draft:   # never replace a draft in review
                try:
                    folder, rep = skills.build_from_course(s, ai, cat, name)
                    _say(f"draft skill {rep['name']}: {rep['steps_kept']} steps, "
                         f"{len(rep['steps_dropped'])} dropped -> {folder}")
                except Exception as e:  # noqa: BLE001
                    _say(f"draft skill for {name} failed: {e}")
    finally:
        ai.close()


def inbox_held(s: Settings, cat: Catalog) -> bool:
    """True while the automatic inbox scan is held back.

    A brand new catalog that sits next to a library full of notes (a new install, or a catalog
    that was lost) would treat every file left in Processing as new and write the notes again.
    The first check decides once and remembers: hold when the catalog has no items and no inbox
    history but the library already has notes; otherwise release. `summary-hub inbox release`
    (or the button on the Queue page) lifts a hold.
    """
    state = cat.kv_get("inbox_hold")
    if state in ("held", "released"):
        return state == "held"
    fresh = (cat.db.execute("select count(*) from items").fetchone()[0] == 0
             and cat.db.execute("select count(*) from inbox_seen").fetchone()[0] == 0)
    has_notes = s.library_dir.is_dir() and next(s.library_dir.rglob("*.md"), None) is not None
    state = "held" if fresh and has_notes else "released"
    cat.kv_set("inbox_hold", state)
    if state == "held":
        _say("inbox scan is on hold: this catalog is empty but the library already has notes, so files in "
             "Processing might be processed again. Import the old catalog (summary-hub import-catalog) or "
             "run 'summary-hub inbox release'")
    return state == "held"


def run(s: Settings, *, workers: int = 2, watch: bool = False, inbox_every: int = 60,
        inbox_once: bool = False, stop: threading.Event | None = None) -> RunStats:
    """Process everything due. With watch=True, keep running and scan the inbox every inbox_every s."""
    cat = Catalog(s.catalog_path)
    if n := cat.requeue_running():
        _say(f"put {n} interrupted item(s) back in the queue")
    stats = RunStats()
    stop = stop or threading.Event()   # the web server passes its own, to stop the workers on shutdown
    threads = [threading.Thread(target=worker, args=(s, stats, stop),
                                kwargs={"name": f"w{i + 1}", "keep_waiting": watch}, daemon=True)
               for i in range(max(1, workers))]
    try:
        if inbox_once:  # files are already fully copied: no need to wait a scan
            res = intake.scan_inbox(cat, s.processing_dir, wait_stable=False, settings=s)
            _say(f"inbox: {res}")
        elif watch and not inbox_held(s, cat):
            res = intake.scan_inbox(cat, s.processing_dir, settings=s)
            if res.queued:
                _say(f"inbox: {res}")
        for t in threads:
            t.start()
        last_scan = time.time()
        while any(t.is_alive() for t in threads):
            stop.wait(1)
            if watch and not stop.is_set() and time.time() - last_scan >= inbox_every:
                last_scan = time.time()
                if inbox_held(s, cat):
                    continue
                res = intake.scan_inbox(cat, s.processing_dir, settings=s)
                if res.queued:
                    _say(f"inbox: {res}")
                finish_courses(s, cat, stats)
        if not stop.is_set():
            finish_courses(s, cat, stats)
    except KeyboardInterrupt:
        _say("stopping after the current items...")
        stop.set()
        for t in threads:
            t.join()
    finally:
        cat.close()
    c2 = Catalog(s.catalog_path)
    _, later = c2.pending_count()
    c2.close()
    if later:
        _say(f"{later} item(s) wait for a retry later; run again after that")
    return stats
