"""Where the AI money went: per day, per kind of work, and the most expensive items."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .library import Catalog


def _title(row) -> str:
    if row["course"]:
        return f"{row['course']} / {row['lesson_rel'] or row['title_hint'] or row['source']}"
    return row["title_hint"] or row["note_path"] or row["source"] or f"item {row['id']}"


def report(cat: Catalog, days: int = 30, top: int = 10, today: datetime | None = None) -> dict:
    """Totals from the items table (cost of each finished item) and the spend table (ask, merge,
    digests, skills ...). Days are UTC, the same as the daily budget."""
    days = max(1, min(int(days), 366))
    now = today or datetime.now(timezone.utc)
    first = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    day_of = "substr(coalesce(finished,updated),1,10)"
    per_day: dict[str, dict] = {}

    def slot(day: str) -> dict:
        return per_day.setdefault(day, {"day": day, "items": 0.0, "other": 0.0, "n": 0})

    for r in cat.db.execute(f"select {day_of} d, sum(cost_usd) c, count(*) n from items "
                            f"where cost_usd>0 and {day_of}>=? group by d", (first,)):
        slot(r["d"])["items"] += r["c"]
        slot(r["d"])["n"] += r["n"]
    for r in cat.db.execute("select day d, sum(usd) c from spend where day>=? group by d", (first,)):
        slot(r["d"])["other"] += r["c"]
    rows = sorted(per_day.values(), key=lambda x: x["day"], reverse=True)
    for r in rows:
        r["total"] = r["items"] + r["other"]

    kinds: dict[str, float] = {}
    for r in cat.db.execute(f"select course is not null as crs, sum(cost_usd) c from items "
                            f"where cost_usd>0 and {day_of}>=? group by crs", (first,)):
        kinds["course and book lessons" if r["crs"] else "videos"] = r["c"]
    for r in cat.db.execute("select coalesce(what,'other') w, sum(usd) c from spend where day>=? group by w", (first,)):
        kinds[r["w"]] = kinds.get(r["w"], 0.0) + r["c"]

    best = [{"id": r["id"], "title": _title(r)[:120], "usd": r["cost_usd"], "status": r["status"]}
            for r in cat.db.execute(f"select * from items where cost_usd>0 and {day_of}>=? "
                                    "order by cost_usd desc limit ?", (first, top))]
    total = sum(r["total"] for r in rows)
    n_items = sum(r["n"] for r in rows)
    return {"days": days, "since": first, "total": total, "per_day": rows,
            "by_kind": sorted(kinds.items(), key=lambda kv: -kv[1]), "top_items": best,
            "avg_item": (sum(r["items"] for r in rows) / n_items) if n_items else 0.0,
            "today": cat.spent_today()}
