"""Channel watch: follow YouTube channels and playlists; new uploads go to the queue.

A check lists each source's newest videos and queues the ones not seen before. The first check of a
new source only queues the newest `backfill` videos (default 0), so adding a channel never floods the queue.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from . import intake, sources
from .library import Catalog

log = logging.getLogger(__name__)

LIST_LIMIT = 15


def normalize(url: str) -> str:
    """A bare channel page (youtube.com/@name) lists no videos; point it at its /videos tab."""
    url = intake.clean_url(url)
    sp = urlsplit(url)
    if re.fullmatch(r"/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/?", sp.path) and "youtube." in sp.netloc:
        url = url.rstrip("/") + "/videos"
    return url


def add(cat: Catalog, url: str, name: str = "", backfill: int = 0) -> int:
    url = normalize(url)
    if not sources.is_url(url) or not intake.is_playlist(url):
        raise ValueError("give a channel or playlist link, such as https://www.youtube.com/@name/videos")
    row = cat.db.execute("select id from watch_sources where url=?", (url,)).fetchone()
    if row:
        cat.db.execute("update watch_sources set enabled=1 where id=?", (row[0],))
        return row[0]
    cur = cat.db.execute("insert into watch_sources(url,name,backfill,added) values(?,?,?,?)",
                         (url, name.strip() or url.rstrip("/").split("/")[-2 if url.endswith("/videos") else -1],
                          max(0, backfill), Catalog._now()))
    return cur.lastrowid


def remove(cat: Catalog, source_id: int) -> bool:
    cat.db.execute("delete from watch_seen where source_id=?", (source_id,))
    return cat.db.execute("delete from watch_sources where id=?", (source_id,)).rowcount > 0


def sources_list(cat: Catalog) -> list[dict]:
    return [dict(r) for r in cat.db.execute("select * from watch_sources order by id")]


def check(cat: Catalog, *, expand=None, only: int | None = None) -> dict:
    """Look at every enabled source. Returns {'checked', 'queued', 'errors', 'per_source': {id: queued}}."""
    expand = expand or intake.expand_playlist
    rep = {"checked": 0, "queued": 0, "errors": [], "per_source": {}}
    for src in sources_list(cat):
        if not src["enabled"] or (only is not None and src["id"] != only):
            continue
        try:
            entries = expand(src["url"], limit=LIST_LIMIT)
        except Exception as e:  # noqa: BLE001 - one broken channel must not stop the others
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            # last_checked stays unset: only a successful look ends the "first check" rule
            cat.db.execute("update watch_sources set last_error=? where id=?", (msg, src["id"]))
            rep["errors"].append(f"{src['name']}: {msg}")
            continue
        rep["checked"] += 1
        seen = {r[0] for r in cat.db.execute("select url_key from watch_seen where source_id=?", (src["id"],))}
        keyed = [(sources.url_key(intake.clean_url(u)), u, t) for u, t in entries]
        if src["last_checked"] is None:
            fresh = keyed[:src["backfill"]]               # first look: only the newest few
        else:
            fresh = [k for k in keyed if k[0] not in seen]
        res = intake.enqueue_many(cat, [(u, t) for _, u, t in fresh], f"watch:{src['id']}")
        for key, _, _ in keyed:
            cat.db.execute("insert or ignore into watch_seen(source_id,url_key) values(?,?)", (src["id"], key))
        if entries or src["last_checked"] is not None:     # an empty first listing is not a real look
            cat.db.execute("update watch_sources set last_checked=?, last_error=null where id=?",
                           (Catalog._now(), src["id"]))
        rep["per_source"][src["id"]] = res.queued
        rep["queued"] += res.queued
    return rep
