"""What `serve` does by itself: channel checks, business ideas and the morning digest."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import backup, digest, ideas, watch, weekly
from .config import Settings
from .library import Catalog

log = logging.getLogger(__name__)
IDEAS_PER_DAY = 10


def tick(s: Settings, ai=None, *, now: datetime | None = None) -> list[str]:
    """Run whatever is due; returns short messages about what ran. Safe to call often."""
    now = now or datetime.now(timezone.utc)
    done: list[str] = []
    cat = Catalog(s.catalog_path)
    try:
        last = cat.kv_get("watch_last")
        if watch.sources_list(cat) and (not last or (now - datetime.fromisoformat(last)).total_seconds()
                                        >= s.watch_every_hours * 3600):
            rep = watch.check(cat)
            cat.kv_set("watch_last", now.isoformat(timespec="seconds"))
            done.append(f"watch: {rep['checked']} source(s), {rep['queued']} new video(s) queued"
                        + (f", {len(rep['errors'])} error(s)" if rep["errors"] else ""))
        utc_day = now.strftime("%Y-%m-%d")
        if s.backup_keep > 0 and cat.kv_get("backup_last") != utc_day:
            try:
                path = backup.make(s, now)
                cat.kv_set("backup_last", utc_day)
                done.append(f"backup: {path.name}")
            except Exception as e:  # noqa: BLE001 - a failed copy must not stop the rest
                log.warning("catalog backup failed: %s", e)
        local = now.astimezone()
        today = local.strftime("%Y-%m-%d")
        if s.digest_hour >= 0 and local.hour >= s.digest_hour and cat.kv_get("digest_last") != today:
            if ai is not None:
                try:
                    r = ideas.scan(s, ai, cat, limit=IDEAS_PER_DAY)
                    if r["asked"]:
                        done.append(f"ideas: {r['ideas']} new idea(s) from {r['asked']} note(s)")
                except Exception as e:  # noqa: BLE001 - the digest still gets written
                    log.warning("ideas scan failed: %s", e)
            path = digest.write(s, cat, now=now, skip_empty=True)     # no empty digests on quiet days
            cat.kv_set("digest_last", today)
            done.append(f"digest: {path}" if path else "digest: nothing new, no note written")
        # Sunday after the digest hour (or any day after a missed Sunday): one weekly review note per ISO week
        iso = local.isocalendar()
        week = f"{iso.year}-W{iso.week:02d}"
        if (s.digest_hour >= 0 and local.weekday() == 6 and local.hour >= s.digest_hour
                and cat.kv_get("weekly_last") != week):
            try:
                path = weekly.write(s, cat, now=now)
                cat.kv_set("weekly_last", week)
                done.append(f"weekly review: {path}")
            except Exception as e:  # noqa: BLE001
                log.warning("weekly review failed: %s", e)
    finally:
        cat.close()
    return done
