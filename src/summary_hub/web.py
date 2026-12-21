"""Web UI: queue, add links, upload files, library browser, skill review, cleanup approval, settings.

Run with `summary-hub serve` (default port 20170). The same process runs the queue workers in the
background (watch mode), so one container does everything.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape

from . import __version__, books, courses, intake, mdview, runner, skills, sources
from . import auth as auth_mod
from .aon_signin import OIDC_STATE_TTL, SECOND_STEP_TTL, Proxies, SESSION_MAX_AGE, hash_token, session_cookie
from .auth import MIN_PASSWORD, SESSION_SECONDS, STEP, Auth
from .aon_signin.one_account import (BLOCKED as S_BLOCKED, BUSY, DONE, ENDED, LINKED, STEP as S_STEP,
                                     SecondStepError, qr_data_uri)
from .config import Settings, load_settings
from .library import Catalog

log = logging.getLogger(__name__)

COOKIE = "summary_hub_session"
STEP_COOKIE = "summary_hub_step"   # pending second step (S-2FA-5), 5 minutes
OIDC_COOKIE = "summary_hub_oidc"   # single sign-on browser binding (S-OIDC-3), 10 minutes
PUBLIC = {"/healthz", "/login", "/login/code", "/setup", "/favicon.ico", "/auth/oidc/start", "/auth/oidc/callback"}
UPLOAD_EXT = sources.MEDIA_EXT | books.BOOK_INBOX_EXT | {".csv", ".url"}
MAX_UPLOAD = int(os.environ.get("SUMMARY_HUB_MAX_UPLOAD_MB", "4096")) * 1024 * 1024


# -- background workers --------------------------------------------------------

class WorkerControl:
    """Runs runner.run(watch=True) in a thread; pause stops it after the current items."""

    def __init__(self, s: Settings, workers: int):
        self.s, self.workers = s, workers
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.started: float | None = None
        self._index = None
        self._ai = None
        self._ai_made = False
        self.index_thread: threading.Thread | None = None

    def index(self):
        """Shared search index (one SQLite connection, guarded by the index's own lock)."""
        if self._index is None:
            from .search import Index
            self._index = Index(self.s)
        return self._index

    def ai(self):
        """AI client when a key is set, else None (keyword search only)."""
        if not self._ai_made:
            self._ai_made = True
            if any(self.s.keys.values()):
                from .ai import AIClient
                self._ai = AIClient(self.s)
        return self._ai

    def start_indexer(self, every: float = 300):
        """Keep the search index current: new notes are added and embedded every few minutes."""
        if self.index_thread and self.index_thread.is_alive():
            return

        def loop():

            while True:
                try:
                    st = self.index().update(self.ai())
                    if st.get("added") or st.get("changed") or st.get("embedded"):
                        print(f"index: {st['notes']} notes, +{st['added']} new, {st['changed']} changed, "
                              f"{st['embedded']} parts embedded", flush=True)
                except Exception:  # noqa: BLE001
                    log.exception("index update failed")
                if self._indexer_stop.wait(every):
                    return

        self._indexer_stop = threading.Event()
        self.index_thread = threading.Thread(target=loop, name="summary-hub-indexer", daemon=True)
        self.index_thread.start()

    def start_scheduler(self, every: float = 600):
        """Channel checks, business ideas and the morning digest (see automation.tick)."""
        if not self.s.automation or (self.sched_thread and self.sched_thread.is_alive()):
            return
        from . import automation

        def loop():
            if self._sched_stop.wait(30):
                return
            while True:
                try:
                    for msg in automation.tick(self.s, self.ai()):
                        print(f"automation: {msg}", flush=True)
                except Exception:  # noqa: BLE001
                    log.exception("automation tick failed")
                if self._sched_stop.wait(every):
                    return

        self._sched_stop = threading.Event()
        self.sched_thread = threading.Thread(target=loop, name="summary-hub-scheduler", daemon=True)
        self.sched_thread.start()

    sched_thread = None
    _sched_stop = threading.Event()

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self):
        if self.running:
            return
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="summary-hub-runner", daemon=True)
        self.started = time.time()
        self.thread.start()

    def _run(self):
        try:
            runner.run(self.s, workers=self.workers, watch=True, stop=self.stop_event)
        except Exception:  # noqa: BLE001 - keep the web UI up and show the state
            log.exception("queue runner stopped with an error")

    def stop(self, wait: float = 0):
        self.stop_event.set()
        if wait and self.thread:
            self.thread.join(wait)


# -- templates -----------------------------------------------------------------

BASE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} - Summary-Hub</title>
<style>
/* Layout: Readwise Reader. Colors: our own. Rules in DESIGN.md. */
:root{--bg:#fff;--side:#f7f7f8;--card:#fff;--soft:#f2f3f5;--line:#e6e7ea;--control:#8b9099;--ink:#1b1f24;--muted:#5f6670;--accent:#2f5bd3;--solid:#10161d;--solid-ink:#fff;--brand:#5b8def;--ok:#1a7f4b;--bad:#b42318;--on-bad:#fff;--serif:Charter,"Bitstream Charter",Georgia,"Times New Roman",serif;--mono:ui-monospace,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#10161d;--side:#151c23;--card:#1a222b;--soft:#222c36;--line:#2a353f;--control:#6b7785;--ink:#e8eaed;--muted:#9aa5b1;--accent:#8fb0ff;--solid:#e8eaed;--solid-ink:#10161d;--ok:#6fcf97;--bad:#f28b82;--on-bad:#10161d}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
body.shell{display:flex;min-height:100vh}
aside.side{flex:none;width:220px;background:var(--side);border-right:1px solid var(--line);padding:20px 12px;position:sticky;top:0;height:100vh;overflow-y:auto;display:flex;flex-direction:column}
.brandname{font:600 18px var(--serif);padding:0 10px 16px;display:flex;align-items:center;gap:8px}.brandname .dot{width:10px;height:10px;border-radius:50%;background:var(--brand)}
aside.side nav{display:flex;flex-direction:column;gap:1px}
aside.side nav a{color:var(--ink);text-decoration:none;padding:6px 10px;border-radius:6px}aside.side nav a:hover{background:var(--soft)}
aside.side nav a.on{background:var(--soft);font-weight:600;box-shadow:inset 3px 0 0 var(--brand)}
aside.side .logout{margin-top:auto;padding:12px 2px 0}
main{flex:1;min-width:0;max-width:1100px;margin:0 auto;padding:32px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:20px;margin-bottom:16px}
h1,h2{font-family:var(--serif);font-weight:600}h1{font-size:26px;margin:0 0 14px}h2{font-size:18px;margin:0 0 10px}
table{width:100%;border-collapse:collapse}td,th{padding:8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;font-size:14px}
th{color:var(--muted);font-weight:500;font-size:13px}.muted{color:var(--muted)}.bad{color:var(--bad)}.ok{color:var(--ok)}
.stats{display:flex;gap:12px;flex-wrap:wrap}.stat{background:var(--soft);border-radius:6px;padding:10px 14px;min-width:110px;color:var(--muted);font-size:13px}
.stat b{display:block;font-size:20px;font-weight:600;color:var(--ink)}
input[type=text],input[type=password],textarea{width:100%;padding:8px 10px;border:1px solid var(--control);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit}
input:focus,textarea:focus,select:focus,button:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
button{padding:7px 16px;border-radius:999px;border:1px solid var(--solid);background:var(--solid);color:var(--solid-ink);font:inherit;font-weight:500;cursor:pointer}
button.plain{background:transparent;color:var(--ink);border-color:var(--line)}button.plain:hover{background:var(--soft)}button.danger{background:var(--bad);border-color:var(--bad);color:var(--on-bad)}
form.inline{display:inline}.md{font:17px/1.7 var(--serif);max-width:40em}.md h1{font-size:1.6em}.md h2{font-size:1.25em;margin-top:1.4em}.md ul,.md ol{padding-left:1.4em}.md code{font:.85em var(--mono);background:var(--soft);padding:1px 5px;border-radius:4px}.md table{border-collapse:collapse;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}.md th,.md td{border:1px solid var(--line);padding:4px 8px}details.front{margin:10px 0}details.front summary{cursor:pointer;color:var(--muted)}
ul.codes{columns:2;list-style:none;padding:0}ul.codes li{margin:3px 0}img.qr{background:#fff;padding:8px}code.wrap{word-break:break-all}
pre.note{white-space:pre-wrap;word-wrap:break-word;font:14px/1.55 var(--mono);margin:0}
.msg{padding:10px 14px;border-radius:6px;background:var(--soft);border-left:3px solid var(--brand);margin-bottom:16px}
a{color:var(--accent)}
@media (max-width:760px){body.shell{display:block}aside.side{position:static;width:auto;height:auto;border-right:0;border-bottom:1px solid var(--line);padding:12px}aside.side nav{flex-direction:row;flex-wrap:wrap}.brandname{padding-bottom:8px}aside.side .logout{padding-top:8px}main{padding:16px}}
</style></head><body{% if nav %} class="shell"{% endif %}>
{% if nav %}<aside class="side"><div class="brandname"><span class="dot"></span>Summary-Hub</div><nav>
{% for href, label in [("/", "Queue"), ("/add", "Add"), ("/search", "Search"), ("/library", "Library"), ("/courses", "Courses"), ("/merge", "Merge"), ("/flashcards", "Flashcards"), ("/watch", "Watch"), ("/saved", "Saved"), ("/ideas", "Ideas"), ("/sophub", "SOP-Hub"), ("/skills", "Skills"), ("/costs", "Costs"), ("/cleanup", "Cleanup"), ("/settings", "Settings")] %}
<a href="{{ href }}" class="{{ 'on' if active == href else '' }}">{{ label }}</a>{% endfor %}
</nav><form class="inline logout" method="post" action="/logout"><button class="plain">Log out</button></form>
</aside>{% endif %}
<main>{% if msg %}<div class="msg">{{ msg }}</div>{% endif %}{% block body %}{% endblock %}</main></body></html>"""

T = {
    "base.html": BASE,
    "login.html": """{% extends "base.html" %}{% block body %}<div class="card" style="max-width:380px;margin:60px auto">
<h1>Log in</h1><form method="post" action="/login">
<p><label>User<input type="text" name="user" value="{{ user }}" autocomplete="username"></label></p>
<p><label>Password<input type="password" name="password" autocomplete="current-password" autofocus></label></p>
<button>Log in</button></form>
{% if sso %}<p style="margin-top:12px"><a href="/auth/oidc/start">Log in with single sign-on</a></p>{% endif %}</div>{% endblock %}""",
    "code.html": """{% extends "base.html" %}{% block body %}<div class="card" style="max-width:380px;margin:60px auto">
<h1>Second step</h1><p>Enter the 6-digit code from your authenticator app, or one of your backup codes.</p>
<form method="post" action="/login/code">
<p><label>Code<input type="text" name="code" autocomplete="one-time-code" maxlength="40" autofocus></label></p>
<button>Log in</button></form>
<form method="post" action="/login/code" style="margin-top:10px"><button class="plain" name="cancel" value="1">Cancel</button></form>
</div>{% endblock %}""",
    "security.html": """{% extends "base.html" %}{% block body %}
{% if codes %}<div class="card" style="max-width:560px"><h1>Your backup codes</h1>
<p>Write these down or print them now. Each one works once, in place of an authenticator code. They are not shown again.</p>
<ul class="codes">{% for c in codes %}<li><code>{{ c }}</code></li>{% endfor %}</ul>
<p><a href="/settings/security">Done</a></p></div>
{% elif enrol %}<div class="card" style="max-width:560px"><h1>Add Summary-Hub to your authenticator app</h1>
{% if enrol.qr %}<p><img class="qr" src="{{ enrol.qr }}" alt="QR code for your authenticator app" width="220" height="220"></p>{% endif %}
<p>Scan the code, or type this key into the app by hand:</p><p><code class="wrap">{{ enrol.secret }}</code></p>
<p class="muted">Address for apps that take one: <code class="wrap">{{ enrol.uri }}</code></p>
<p>The key is shown only now. Then enter the 6-digit code the app shows:</p>
<form method="post" action="/settings/security/confirm">
<p><label>Code<input type="text" name="code" autocomplete="one-time-code" inputmode="numeric" maxlength="10" autofocus></label></p>
<button>Turn on</button></form>
<form method="post" action="/settings/security/cancel" style="margin-top:10px"><button class="plain">Cancel</button></form></div>
{% else %}<div class="card" style="max-width:560px"><h1>Second step</h1>
{% if on %}<p>The second step is <b>on</b>. After your password, Summary-Hub asks for a code from your authenticator app.
Backup codes left: <b>{{ backup_left }}</b>.</p>
<h2>New backup codes</h2><p class="muted">Replaces every unused backup code.</p>
<form method="post" action="/settings/security/backup">
<p><label>Password<input type="password" name="password" autocomplete="current-password"></label></p>
<p><label>Authenticator or backup code<input type="text" name="code" autocomplete="one-time-code" maxlength="40"></label></p>
<button>Make new backup codes</button></form>
<h2 style="margin-top:16px">Turn off</h2><form method="post" action="/settings/security/off">
<p><label>Password<input type="password" name="password" autocomplete="current-password"></label></p>
<p><label>Authenticator or backup code<input type="text" name="code" autocomplete="one-time-code" maxlength="40"></label></p>
<button class="danger">Turn the second step off</button></form>
{% else %}<p>The second step is <b>off</b>. With it on, logging in needs your password and a code from an authenticator
app on your phone (for example Aegis, 2FAS, Google Authenticator or 1Password).</p>
<form method="post" action="/settings/security/on">
<p><label>Password<input type="password" name="password" autocomplete="current-password"></label></p>
<button>Set up the second step</button></form>{% endif %}</div>
{% if sso %}<div class="card" style="max-width:560px"><h1>Single sign-on</h1>
{% if link_ready %}<p>Confirmed. Log in at your provider as the person who should open this account.</p>
<p><a href="/auth/oidc/link">Continue to the provider</a></p>
{% elif linked %}<p>Single sign-on is <b>linked</b> to this account.
{% if provider_2fa %}Logging in that way skips Summary-Hub's own second step (OIDC_PROVIDER_2FA is on).
{% else %}Summary-Hub still asks for its own second step after it.{% endif %}</p>
<form method="post" action="/settings/security/unlink">
<p><label>Password<input type="password" name="password" autocomplete="current-password"></label></p>
<p><label>Authenticator code<input type="text" name="code" autocomplete="one-time-code" maxlength="10"></label></p>
<button>Remove the link</button></form>
{% elif not on %}<p>Single sign-on is set up but not linked to this account. Turn the second step on first.</p>
{% elif not password_session %}<p>Log in with your password to link single sign-on.</p>
{% else %}<p>Link this account to your sign-in at the provider. Confirm with your password and a current authenticator
code (a backup code does not work here).</p>
<form method="post" action="/settings/security/link">
<p><label>Password<input type="password" name="password" autocomplete="current-password"></label></p>
<p><label>Authenticator code<input type="text" name="code" autocomplete="one-time-code" inputmode="numeric" maxlength="10"></label></p>
<button>Link single sign-on</button></form>{% endif %}</div>{% endif %}
{% endif %}{% endblock %}""",
    "setup.html": """{% extends "base.html" %}{% block body %}<div class="card" style="max-width:460px;margin:60px auto">
<h1>First login</h1>
<p>Choose the password for <b>{{ user }}</b>. You need the setup code that Summary-Hub printed in its log when it
started, in the form XXXX-XXXX-XXXX-XXXX (Unraid: Docker, then the container's Logs; Windows: the terminal;
Pi: <code>docker compose logs</code>). This page works only from your local network.</p>
<form method="post" action="/setup">
<p><label>Setup code<input type="text" name="code" autocomplete="off" autofocus></label></p>
<p><label>New password (at least {{ min_len }} characters)<input type="password" name="password" autocomplete="new-password"></label></p>
<p><label>Password again<input type="password" name="password2" autocomplete="new-password"></label></p>
<button>Set password</button></form></div>{% endblock %}""",
    "queue.html": """{% extends "base.html" %}{% block body %}
{% if held %}<div class="card"><p class="bad"><b>Inbox scan on hold.</b> This catalog is empty but the library already has notes, so files left in Processing might be processed again.
Move the old catalog over (<code>summary-hub import-catalog</code>) or release the hold.</p>
<form class="inline" method="post" action="/inbox/release"><button>Release the hold</button></form></div>{% endif %}
<div class="card"><div class="stats">
{% for k, v in counts %}<div class="stat"><span class="muted">{{ k }}</span><b>{{ v }}</b></div>{% endfor %}
<div class="stat"><span class="muted">spent today</span><b>${{ "%.4f"|format(spent) }}</b><span class="muted">of ${{ "%.2f"|format(budget) }}</span></div>
<div class="stat"><span class="muted">workers</span><b class="{{ 'ok' if running else 'bad' }}">{{ "running" if running else "paused" }}</b></div>
</div>
<p style="margin:12px 0 0"><form class="inline" method="post" action="/worker/{{ 'pause' if running else 'resume' }}">
<button class="plain">{{ "Pause after current items" if running else "Resume" }}</button></form>
<span class="muted">{{ due }} due now, {{ later }} waiting to retry.</span></p></div>
{% if groups %}<div class="card"><h2>Courses and books</h2><table><tr><th>Name</th><th>Kind</th><th>Status</th><th>Parts</th><th>Cost</th></tr>
{% for g in groups %}<tr><td>{% if g.summary %}<a href="/library?path={{ g.summary|urlq }}">{{ g.name }}</a>{% else %}{{ g.name }}{% endif %}</td>
<td>{{ g.kind }}</td><td>{{ g.status }}</td><td>{{ g.parts }}</td><td>{{ "$%.4f"|format(g.cost) if g.cost else "" }}</td></tr>{% endfor %}</table></div>{% endif %}
<div class="card"><h2>Recent items</h2><table><tr><th>#</th><th>Status</th><th>Item</th><th></th></tr>
{% for r in rows %}<tr><td>{{ r.id }}</td><td class="{{ 'bad' if r.status == 'failed' else ('ok' if r.status == 'done' else '') }}">{{ r.status }}</td>
<td>{% if r.note %}<a href="/library?path={{ r.note|urlq }}">{{ r.label }}</a>{% else %}{{ r.label }}{% endif %}
{% if r.error %}<div class="muted">{{ r.error }}</div>{% endif %}</td>
<td>{% if r.status == 'failed' %}<form class="inline" method="post" action="/items/{{ r.id }}/retry"><button class="plain">Retry</button></form>{% endif %}</td></tr>{% endfor %}
</table></div>{% endblock %}""",
    "add.html": """{% extends "base.html" %}{% block body %}
<div class="card"><h1>Add links</h1><form method="post" action="/add">
<p>One link per line (videos, reels, YouTube playlists or channels). Text or CSV with links in it works too.</p>
<textarea name="links" rows="8" placeholder="https://www.youtube.com/watch?v=..."></textarea>
<p><label><input type="checkbox" name="force" value="1"> Process again even if already done</label></p>
<button>Add to queue</button></form></div>
<div class="card"><h1>Upload files</h1><form method="post" action="/upload" enctype="multipart/form-data">
<p>Videos, audio, books (EPUB, PDF, DOCX) or link lists. They are saved in the Processing folder and picked up within a minute.
Markdown and text files are treated as books only when "Book" is ticked.</p>
<input type="file" name="files" multiple>
<p><label><input type="checkbox" name="as_book" value="1"> Book</label></p>
<button>Upload</button></form>
<p class="muted">For a course, copy its folder into <code>Processing/courses/</code> on the share.</p></div>{% endblock %}""",
    "library.html": """{% extends "base.html" %}{% block body %}<div class="card">
<h1>{% for name, rel in crumbs %}{% if not loop.first %} / {% endif %}<a href="/library?path={{ rel|urlq }}">{{ name }}</a>{% endfor %}</h1>
{% if entries is not none %}<table>{% for e in entries %}<tr><td>{{ "📁" if e.dir else "📄" }}
<a href="/library?path={{ e.rel|urlq }}">{{ e.name }}</a></td><td class="muted">{{ e.info }}</td></tr>{% endfor %}
{% if not entries %}<tr><td class="muted">empty</td></tr>{% endif %}</table>
{% elif html %}<p class="muted"><a href="/library?path={{ crumbs[-1][1]|urlq }}&raw=1">Show the raw text</a></p>{{ html|safe }}
{% else %}{% if crumbs|length > 1 and crumbs[-1][0].endswith(".md") %}<p class="muted"><a href="/library?path={{ crumbs[-1][1]|urlq }}">Show it formatted</a></p>{% endif %}<pre class="note">{{ text }}</pre>{% endif %}
{% if obsidian_on and crumbs|length > 1 %}<form method="post" action="/obsidian" style="margin-top:14px">
<input type="hidden" name="path" value="{{ crumbs[-1][1] }}">
{% if in_vault %}<input type="hidden" name="action" value="remove"><span class="muted">Chosen for Obsidian.</span> <button class="plain">Stop copying to Obsidian</button>
{% else %}<input type="hidden" name="action" value="add"><button>Copy {{ "this folder" if entries is not none else "this note" }} to Obsidian</button>{% endif %}
</form>{% endif %}</div>{% endblock %}""",
    "search.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Search the library</h1>
<form method="get" action="/search"><input name="q" value="{{ q }}" placeholder="what did that reel say about drywall patches?" style="width:70%" autofocus>
<select name="kind"><option value="">all</option>{% for k in ["video", "course", "book", "skill"] %}<option value="{{ k }}" {{ "selected" if kind == k else "" }}>{{ k }}</option>{% endfor %}</select>
<button>Search</button></form>
<p class="muted">{{ stats.notes }} notes, {{ stats.embedded }}/{{ stats.chunks }} parts with meaning search ({{ stats.model }}).</p></div>
{% if q %}<div class="card"><form method="post" action="/ask"><input type="hidden" name="q" value="{{ q }}">
<button>Ask: answer from these notes</button> <span class="muted">uses the writer model; counts toward the daily budget</span></form></div>{% endif %}
{% if answer %}<div class="card"><h2>Answer</h2><pre class="note">{{ answer.answer }}</pre>
{% if answer.sources %}<p><b>Sources</b></p><ol>{% for src in answer.sources %}<li><a href="/library?path={{ src.path|urlq }}">{{ src.title }}</a>{% if src.heading %} <span class="muted">&gt; {{ src.heading }}</span>{% endif %}</li>{% endfor %}</ol>{% endif %}
{% if answer.model %}<p class="muted">{{ answer.model }}, ${{ "%.4f"|format(answer.usd or 0) }}</p>{% endif %}</div>{% endif %}
{% if hits is not none %}<div class="card"><table>{% for h in hits %}<tr><td><span class="muted">{{ h.kind }}</span></td>
<td><a href="/library?path={{ h.path|urlq }}">{{ h.title }}</a>{% if h.heading %} <span class="muted">&gt; {{ h.heading }}</span>{% endif %}<br>
<span class="muted">{{ h.snippet }}</span></td></tr>{% endfor %}
{% if not hits %}<tr><td class="muted">no matches</td></tr>{% endif %}</table></div>{% endif %}{% endblock %}""",
    "merge.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Merge similar videos</h1>
<p class="muted">Notes that say nearly the same thing. A merge writes one best-version note in <code>merged/</code> and links all of them;
the originals stay. It uses the writer model and counts toward the daily budget.</p>
<form class="inline" method="post" action="/merge/scan"><button>Look for similar notes</button></form>
 <span class="muted">{{ stats.pending }} waiting</span></div>
{% for p in props %}<div class="card"><b>#{{ p.id }}</b> <span class="muted">similarity {{ "%.2f"|format(p.sim) }} · {{ p.status }}</span>
<ul>{% for rel, title in p.titles %}<li><a href="/library?path={{ rel|urlq }}">{{ title }}</a></li>{% endfor %}</ul>
{% if p.status == "pending" %}<form class="inline" method="post" action="/merge/{{ p.id }}/apply"><button>Merge these</button></form>
<form class="inline" method="post" action="/merge/{{ p.id }}/dismiss"><button class="plain">Not the same</button></form>
{% elif p.merged_path %}<a href="/library?path={{ p.merged_path|urlq }}">Open the merged note</a>{% endif %}</div>{% endfor %}
{% if not props %}<div class="card muted">no proposals yet</div>{% endif %}{% endblock %}""",
    "flashcards.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Flashcards</h1>
<p class="muted">Question and answer cards from course and book notes. Files go to <code>flashcards/&lt;name&gt;/</code> in the library:
an Anki import file (.tsv), a .csv, and a Markdown file for Obsidian. Making cards uses the writer model (counts toward the daily budget);
notes that did not change are not asked again.</p>
<table><tr><th>Name</th><th>Kind</th><th>Notes</th><th>Cards</th><th></th></tr>
{% for c in rows %}<tr><td>{{ c.name }}</td><td>{{ c.kind }}</td><td>{{ c.notes }}</td><td>{{ c.cards }}</td><td>
<form class="inline" method="post" action="/flashcards/make"><input type="hidden" name="target" value="{{ c.name }}"><button>{{ "Update" if c.cards else "Make cards" }}</button></form>
{% if c.cards %}<a href="/flashcards/download?name={{ c.name|urlq }}&fmt=tsv">Anki .tsv</a> · <a href="/flashcards/download?name={{ c.name|urlq }}&fmt=csv">.csv</a>
· <a href="/library?path=flashcards/{{ c.name|urlq }}">Markdown</a>{% endif %}</td></tr>{% endfor %}
{% if not rows %}<tr><td class="muted" colspan="5">no courses or books yet</td></tr>{% endif %}</table></div>{% endblock %}""",
    "courses.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Courses and books</h1>
<p class="muted">Progress of every lesson or chapter. A failed lesson can be tried again here; finished notes are never redone.</p>
<table><tr><th>Name</th><th>Kind</th><th>Done</th><th>Failed</th><th>Waiting</th><th>Cost</th><th>Status</th></tr>
{% for c in rows %}<tr><td><a href="/courses/{{ c.name|urlq }}">{{ c.name }}</a></td><td>{{ c.kind }}</td>
<td>{{ c.done }}/{{ c.total }} <progress max="{{ c.total or 1 }}" value="{{ c.done }}"></progress></td>
<td>{% if c.failed %}<span class="bad">{{ c.failed }}</span>{% else %}0{% endif %}</td><td>{{ c.open }}</td><td>${{ "%.3f"|format(c.cost) }}</td><td>{{ c.status }}</td></tr>{% endfor %}
{% if not rows %}<tr><td class="muted" colspan="7">no courses or books yet</td></tr>{% endif %}</table></div>{% endblock %}""",
    "course.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>{{ p.name }}</h1>
<p class="muted">{{ p.kind }} · {{ p.status }} · {{ p.done }}/{{ p.total }} done · {{ p.failed }} failed · {{ p.open }} waiting · ${{ "%.3f"|format(p.cost) }}
{% if p.summary %} · <a href="/library?path={{ p.summary|urlq }}">summary page</a>{% endif %}
{% if p.skill %} · <a href="/skills/{{ p.skill|urlq }}">skill draft {{ p.skill }}</a>{% endif %}</p>
{% if p.error %}<p class="bad">{{ p.error }}</p>{% endif %}
{% if p.failed %}<form class="inline" method="post" action="/courses/{{ p.name|urlq }}/retry"><button>Try the {{ p.failed }} failed again</button></form>{% endif %}
<form class="inline" method="post" action="/courses/{{ p.name|urlq }}/summary"><button class="plain">Write the summary page again</button></form>
<form class="inline" method="post" action="/courses/{{ p.name|urlq }}/skill"><button class="plain">Build a skill draft (replaces the current one)</button></form>
<p class="muted">The summary and the skill draft use the writer model and count toward the daily budget. A summary page you edited is kept; the new one is saved beside it.</p></div>
{% for m in p.modules %}<div class="card"><h2>{{ m.name }} ({{ m.done }}/{{ m.lessons|length }})</h2><table>
{% for x in m.lessons %}<tr><td>{% if x.note %}<a href="/library?path={{ x.note|urlq }}">{{ x.lesson }}</a>{% else %}{{ x.lesson }}{% endif %}</td>
<td style="width:6em">{% if x.status == "failed" %}<span class="bad">failed</span>{% else %}{{ x.status }}{% endif %}</td>
<td class="muted">{{ x.error }}</td><td>{% if x.status == "failed" %}<form class="inline" method="post" action="/courses/{{ p.name|urlq }}/retry/{{ x.id }}"><button class="plain">Try again</button></form>{% endif %}</td></tr>{% endfor %}</table></div>{% endfor %}{% endblock %}""",
    "sophub.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>SOP-Hub</h1>
<p class="muted">Turn a how-to or recipe note into a draft guide in your SOP-Hub. Nothing is sent until you press a button, and each note is sent once.
{% if problem %}<br><span class="bad">Not set up: {{ problem }}</span>{% else %}<br>Sending to <code>{{ url }}</code>.{% endif %}</p></div>
<div class="card"><table>
{% for r in rows %}<tr><td><a href="/library?path={{ r.rel|urlq }}">{{ r.title }}</a> <span class="muted">{{ r.type }}</span></td>
<td>{% if r.sent %}<span class="ok">sent {{ r.sent[:10] }}</span> <a href="{{ r.url }}" rel="noreferrer noopener">open</a>{% elif not problem %}
<form class="inline" method="post" action="/sophub/send"><input type="hidden" name="note" value="{{ r.rel }}"><button>Send to SOP-Hub</button></form>{% endif %}</td></tr>{% endfor %}
{% if not rows %}<tr><td class="muted">no how-to or recipe notes yet</td></tr>{% endif %}</table></div>{% endblock %}""",
    "watch.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Channel watch</h1>
<p class="muted">New uploads of the channels and playlists below are queued every {{ every }} hours while this server runs (the daily budget still applies).
A morning digest note ({{ digest_hour }}) lists what was finished.</p>
<form method="post" action="/watch/add"><input type="text" name="url" placeholder="https://www.youtube.com/@ThisOldHouse" style="width:55%">
<input type="text" name="name" placeholder="name (optional)" style="width:18%"> <label>newest to take now <input type="text" name="backfill" value="0" style="width:3em"></label>
<button>Watch</button></form></div>
<div class="card"><table><tr><th>Name</th><th>Link</th><th>Last check</th><th></th></tr>
{% for r in rows %}<tr><td>{{ r.name }}</td><td class="muted">{{ r.url }}</td><td>{{ r.last_checked or "never" }}{% if r.last_error %}<br><span class="bad">{{ r.last_error }}</span>{% endif %}</td>
<td><form class="inline" method="post" action="/watch/{{ r.id }}/remove"><button class="plain">Stop</button></form></td></tr>{% endfor %}
{% if not rows %}<tr><td class="muted" colspan="4">nothing watched yet</td></tr>{% endif %}</table>
<form class="inline" method="post" action="/watch/check"><button>Check now</button></form>
<form class="inline" method="post" action="/watch/digest"><button class="plain">Write the digest now</button></form></div>{% endblock %}""",
    "saved.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Facebook Saved clean-up</h1>
<p class="muted">What happened to every link from <code>import-facebook</code>. Remove items from your Saved list on Facebook by hand; the report is also written to
<code>reports/Facebook Saved clean-up.md</code> and <code>.csv</code>.</p>
<form class="inline" method="post" action="/saved/write"><button>Write the report files</button></form></div>
{% for key, label, items in cats %}{% if items %}<div class="card"><h2>{{ label }} ({{ items|length }})</h2><table>
{% for r in items[:200] %}<tr><td>{% if r.note %}<a href="/library?path={{ r.note|urlq }}">{{ r.title or r.url }}</a>{% else %}{{ r.title or "(no title)" }}{% endif %}
<span class="muted">{{ r.why }}</span><br><a class="muted" href="{{ r.url }}" rel="noreferrer noopener">{{ r.url }}</a></td></tr>{% endfor %}</table>
{% if items|length > 200 %}<p class="muted">first 200 shown; the report file has all.</p>{% endif %}</div>{% endif %}{% endfor %}
{% if empty %}<div class="card muted">no Saved links yet: run <code>summary-hub import-facebook &lt;export&gt;</code></div>{% endif %}{% endblock %}""",
    "costs.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>AI spending</h1>
<p class="muted">Last {{ r.days }} days (UTC days, like the daily budget). Today ${{ "%.4f"|format(r.today) }} of ${{ "%.2f"|format(cap) }}.
Total ${{ "%.4f"|format(r.total) }}; average ${{ "%.4f"|format(r.avg_item) }} per finished item.
<a href="/costs?days=7">7 days</a> | <a href="/costs?days=30">30</a> | <a href="/costs?days=90">90</a></p></div>
<div class="card"><h2>By kind of work</h2><table><tr><th>Kind</th><th>USD</th></tr>
{% for k, v in r.by_kind %}<tr><td>{{ k }}</td><td>${{ "%.4f"|format(v) }}</td></tr>{% endfor %}
{% if not r.by_kind %}<tr><td class="muted" colspan="2">nothing spent</td></tr>{% endif %}</table></div>
<div class="card"><h2>By day</h2><table><tr><th>Day</th><th>Items</th><th>Items USD</th><th>Other USD</th><th>Total</th></tr>
{% for d in r.per_day %}<tr><td>{{ d.day }}</td><td>{{ d.n }}</td><td>${{ "%.4f"|format(d['items']) }}</td><td>${{ "%.4f"|format(d.other) }}</td><td>${{ "%.4f"|format(d.total) }}</td></tr>{% endfor %}
{% if not r.per_day %}<tr><td class="muted" colspan="5">no spending yet</td></tr>{% endif %}</table></div>
<div class="card"><h2>Most expensive items</h2><table><tr><th>USD</th><th>Item</th><th>Status</th></tr>
{% for i in r.top_items %}<tr><td>${{ "%.4f"|format(i.usd) }}</td><td>#{{ i.id }} {{ i.title }}</td><td>{{ i.status }}</td></tr>{% endfor %}
</table></div>{% endblock %}""",
    "ideas.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Business ideas</h1>
<p class="muted">{{ waiting }} business or marketing note(s) not read yet. Reading a note uses the writer model and counts toward the daily budget.
Ideas are only added at the end of <code>{{ rel }}</code>; tick them there.</p>
<form class="inline" method="post" action="/ideas/scan"><button>Look for new ideas</button></form></div>
<div class="card"><pre class="note">{{ text }}</pre></div>{% endblock %}""",
    "skills.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Skill drafts</h1>
<p class="muted">{% if skills_dir %}Approve copies a draft into <code>{{ skills_dir }}</code> and adds it to INDEX.md.
{% else %}No skill library is mounted here, so approve from Windows: <code>summary-hub skill approve &lt;name&gt; --to "D:\\AI Skills"</code>
(or set SUMMARY_HUB_SKILLS_DIR / mount /skills).{% endif %}</p>
<table><tr><th>Name</th><th>From</th><th>Steps</th><th>Check</th><th></th></tr>
{% for d in drafts %}<tr><td><a href="/skills/{{ d.name|urlq }}">{{ d.name }}</a></td><td>{{ d.source }}</td><td>{{ d.steps_kept }}</td>
<td>{% if d.problems %}<span class="bad">{{ d.problems|join("; ") }}</span>{% else %}<span class="ok">ok</span>, {{ d.steps_dropped|length }} dropped{% endif %}</td>
<td>{% if skills_dir and not d.problems %}<form class="inline" method="post" action="/skills/{{ d.name|urlq }}/approve"><button>Approve</button></form>{% endif %}</td></tr>{% endfor %}
{% if not drafts %}<tr><td class="muted" colspan="5">no drafts</td></tr>{% endif %}</table></div>{% endblock %}""",
    "skill.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>{{ name }}</h1>
{% if problems %}<p class="bad">Cannot be approved: {{ problems|join("; ") }}</p>{% endif %}
{% if dropped %}<h2>Dropped by the check</h2><ul>{% for d in dropped %}<li>{{ d.step }} <span class="muted">({{ d.why }})</span></li>{% endfor %}</ul>{% endif %}
{% if unchecked %}<h2 class="bad">Not checked</h2><ul>{% for d in unchecked %}<li>{{ d.step }}</li>{% endfor %}</ul>{% endif %}
<h2>SKILL.md</h2><pre class="note">{{ text }}</pre>
{% if skills_dir and not problems %}<form method="post" action="/skills/{{ name|urlq }}/approve"><p><label><input type="checkbox" name="replace" value="1"> Replace a version Summary-Hub made before</label></p><button>Approve</button></form>{% endif %}
</div>{% endblock %}""",
    "cleanup.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Downloaded media waiting for deletion</h1>
<p class="muted">Summary-Hub keeps every file it downloaded until you approve deleting it. Your own files are never deleted.</p>
<form method="post" action="/cleanup"><table><tr><th></th><th>#</th><th>Size</th><th>File</th></tr>
{% for r in rows %}<tr><td><input type="checkbox" name="ids" value="{{ r.id }}"></td><td>{{ r.id }}</td><td>{{ "%.1f"|format(r.mb) }} MB</td><td>{{ r.path }}</td></tr>{% endfor %}
{% if not rows %}<tr><td colspan="4" class="muted">nothing waiting</td></tr>{% endif %}</table>
{% if rows %}<p>Total {{ "%.1f"|format(total) }} MB. <button class="danger">Delete the ticked files</button></p>{% endif %}</form></div>{% endblock %}""",
    "settings.html": """{% extends "base.html" %}{% block body %}<div class="card"><h1>Settings</h1><table>
{% for k, v in info %}<tr><th>{{ k }}</th><td>{{ v }}</td></tr>{% endfor %}</table>
<p class="muted">Settings come from environment variables (see the README). API keys are never shown.</p></div>
<div class="card" style="max-width:460px"><h2>Sign-in security</h2><p>Second step with an authenticator app, backup codes and
single sign-on: <a href="/settings/security">Sign-in security</a>.</p></div>
<div class="card"><h2>Model tiers</h2><table>{% for t, refs in tiers %}<tr><th>{{ t }}</th><td>{{ refs }}</td></tr>{% endfor %}</table></div>
<div class="card" style="max-width:460px"><h2>Change password</h2><form method="post" action="/password">
<p><label>Current password<input type="password" name="old" autocomplete="current-password"></label></p>
<p><label>New password (at least {{ min_len }} characters)<input type="password" name="new" autocomplete="new-password"></label></p>
<p><label>New password again<input type="password" name="new2" autocomplete="new-password"></label></p>
<button>Change password</button></form></div>{% endblock %}""",
}

_env = Environment(loader=DictLoader(T), autoescape=select_autoescape(default=True, default_for_string=True))
_env.filters["urlq"] = lambda v: quote(str(v), safe="")


def page(template: str, request: Request, status: int = 200, **ctx) -> HTMLResponse:
    ctx.setdefault("nav", True)
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    ctx.setdefault("active", request.url.path)
    ctx.setdefault("title", template.split(".")[0].capitalize())
    return HTMLResponse(_env.get_template(template).render(**ctx), status_code=status)


def back(path: str, msg: str = "") -> RedirectResponse:
    sep = "&" if "?" in path else "?"
    return RedirectResponse(path + (f"{sep}msg={quote(msg)}" if msg else ""), status_code=303)


# -- app -----------------------------------------------------------------------

def create_app(s: Settings | None = None, *, start_worker: bool = True, workers: int | None = None,
               announce: Callable[[str], None] | None = None, sso_http=None) -> FastAPI:
    """announce receives each new setup code; the default prints it to the log (tests pass their own).
    sso_http replaces the provider requests of single sign-on (tests)."""
    s = s or load_settings()
    auth = Auth(s.data_dir / "auth.json", announce=announce or auth_mod.announce_code, key_file=s.key_file,
                sso=s.sso, sso_http=sso_http)
    if auth.sealer.ensure():               # the key for authenticator secrets, made at first start (S-2FA-2)
        auth_mod.log(f"made a new key file {auth.sealer.path} for the authenticator secret: back it up with "
                     "auth.json, or every authenticator must be set up again")
        try:
            on = auth.security.is_on()
        except SecondStepError:
            on = False
        if on:
            auth_mod.log("the second step is on but its key file was missing: the old secret cannot be opened; "
                         "sign in with a backup code, or run reset-password")
    if s.sso.problem:
        auth_mod.log(f"single sign-on is off: {s.sso.problem}")
    elif not s.sso.enabled:
        auth_mod.log("single sign-on is off (OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_REDIRECT_URL are not all set)")
    proxies, bad = Proxies.parse(os.environ.get("TRUSTED_PROXIES", ""))   # S-NET-1: empty = trust nobody
    for b in bad:
        auth_mod.log(f"TRUSTED_PROXIES: ignored {b!r} (not an IP address or CIDR)")
    cors = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
    auth.ensure_setup()                    # S-SETUP-3: the code is in the log as soon as the server starts
    control = WorkerControl(s, workers or int(os.environ.get("SUMMARY_HUB_WORKERS", "2")))

    mcp_app, mcp_server_obj, mcp_fails = None, None, {}
    if s.mcp_token:
        if len(s.mcp_token) < 24:
            print("SUMMARY_HUB_MCP_TOKEN is shorter than 24 characters: the /mcp endpoint stays off", flush=True)
        else:
            try:
                from . import mcp_server
                mcp_app, mcp_server_obj = mcp_server.http_app(s)
            except ImportError:
                print("SUMMARY_HUB_MCP_TOKEN is set but the mcp package is not installed: /mcp stays off", flush=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        auth.ensure_setup()
        if start_worker and os.environ.get("SUMMARY_HUB_START_PAUSED") != "1":
            control.start()
        if start_worker:
            control.start_indexer(float(os.environ.get("SUMMARY_HUB_INDEX_EVERY", "300")))
            control.start_scheduler()
        if mcp_server_obj is not None:
            async with mcp_server_obj.session_manager.run():
                yield
        else:
            yield
        control.stop(wait=5)
        if control.index_thread:
            control._indexer_stop.set()
        control._sched_stop.set()

    app = FastAPI(title="Summary-Hub", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.s, app.state.auth, app.state.control = s, auth, control

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        is_mcp = path == "/mcp" or path.startswith("/mcp/")
        # S-CSRF-4/1/6/2 on every write except /mcp, which takes only a bearer token (S-CSRF-3)
        if not is_mcp and not proxies.check_write(request.method, request.headers.get("host", ""), peer(request),
                                                  request.headers.raw, cors):
            return PlainTextResponse("cross-site request refused", status_code=403)
        if is_mcp:                                           # tools for Claude: bearer token, not the login
            if mcp_app is None:
                return PlainTextResponse("not found", status_code=404)
            who, now = client(request)[0], time.time()
            tries = [t for t in mcp_fails.get(who, []) if now - t < 300]
            if len(tries) >= 10:
                return PlainTextResponse("too many wrong tokens; wait 5 minutes", status_code=429)
            sent = request.headers.get("authorization", "")
            if not (sent.startswith("Bearer ") and hmac.compare_digest(sent[7:].encode(), s.mcp_token.encode())):
                mcp_fails[who] = tries + [now]
                return PlainTextResponse("unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"})
            return await call_next(request)
        request.state.session_method = auth.session_method(request.cookies.get(COOKIE)) or ""
        if path not in PUBLIC and not request.state.session_method:
            if request.method != "GET":
                return PlainTextResponse("log in first", status_code=401)
            auth.ensure_setup()
            return RedirectResponse("/setup" if not auth.has_password() else "/login", status_code=303)
        resp: Response = await call_next(request)
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:")
        return resp

    def peer(request: Request) -> str:
        return request.client.host if request.client else ""   # the socket peer: uvicorn runs with proxy_headers=False

    def client(request: Request) -> tuple[str, bool]:
        """(client address, is local) per TRUSTED_PROXIES (S-NET-3, S-NET-4). A tunnel on this host
        (cloudflared) adds forwarding headers, so its requests are never local."""
        return proxies.client(peer(request), request.headers.raw)

    def https(request: Request) -> bool:
        return proxies.is_https(peer(request), request.headers.raw, tls=request.url.scheme == "https")

    def set_session(resp: Response, token: str, request: Request) -> Response:
        resp.set_cookie(**session_cookie(COOKIE, token, https(request), min(SESSION_SECONDS, SESSION_MAX_AGE)))
        if auth.security.is_on() and auth.security.backup_left() == 0:
            resp.headers["location"] = "/settings/security?msg=" + quote("you have no backup codes left; make a new set below")
        return resp

    def end_cookie(resp: Response, request: Request) -> Response:
        secure = proxies.is_https(peer(request), request.headers.raw, tls=request.url.scheme == "https")
        resp.set_cookie(**session_cookie(COOKIE, "", secure, 0))
        return resp

    # -- public --
    @app.get("/healthz")
    def healthz():
        auth.ensure_setup()               # the Docker health check runs every 60 s: a reset gets a new code soon
        return JSONResponse({"ok": True, "version": __version__, "worker": control.running})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/setup")
    def setup_form(request: Request):
        auth.ensure_setup()
        if auth.has_password():
            return RedirectResponse("/login", status_code=303)
        return page("setup.html", request, nav=False, title="First login", user=auth.user, min_len=MIN_PASSWORD)

    @app.post("/setup")
    def setup(request: Request, code: str = Form(""), password: str = Form(""), password2: str = Form("")):
        who, local = client(request)
        err = auth.claim(code, password, password2, who, local)
        if err:
            status = 429 if err.startswith("too many") else 400
            return page("setup.html", request, status, nav=False, user=auth.user, min_len=MIN_PASSWORD, msg=err)
        return set_session(back("/", "password set"), auth.make_session(), request)

    @app.get("/login")
    def login_form(request: Request):
        auth.ensure_setup()
        if not auth.has_password():
            return RedirectResponse("/setup", status_code=303)
        return page("login.html", request, nav=False, title="Log in", user=auth.user, sso=s.sso.enabled)

    @app.post("/login")
    def login(request: Request, user: str = Form(""), password: str = Form("")):
        who = client(request)[0]
        token, msg = auth.login(user, password, who)
        if msg == STEP:                    # S-2FA-5: no session until the code is right
            auth.end_session(request.cookies.get(COOKIE))
            begun = auth.two.begin_step(who)
            if begun.result == BUSY:       # too many second steps are waiting: no session, no token
                return page("login.html", request, 503, nav=False, user=user, msg=begun.message, sso=s.sso.enabled)
            return step_page(request, begun.token)
        if not token:
            status = 429 if msg.startswith("too many") else 401
            return page("login.html", request, status, nav=False, user=user, msg=msg, sso=s.sso.enabled)
        auth.end_session(request.cookies.get(COOKIE))
        return set_session(back("/"), token, request)

    # -- second step (S-2FA-5) --
    def step_page(request: Request, token: str) -> Response:
        r = RedirectResponse("/login/code", status_code=303)
        r.set_cookie(**session_cookie(STEP_COOKIE, token, https(request), SECOND_STEP_TTL))
        return r

    def clear_step(request: Request, r: Response) -> Response:
        r.set_cookie(**session_cookie(STEP_COOKIE, "", https(request), 0))
        return r

    @app.get("/login/code")
    def code_form(request: Request):
        if not auth.two.steps.peek(request.cookies.get(STEP_COOKIE) or ""):
            return clear_step(request, RedirectResponse("/login", status_code=303))
        return page("code.html", request, nav=False, title="Second step")

    @app.post("/login/code")
    def code_submit(request: Request, code: str = Form(""), cancel: str = Form("")):
        token = request.cookies.get(STEP_COOKIE) or ""
        if cancel:
            auth.two.cancel_step(token)
            return clear_step(request, RedirectResponse("/login", status_code=303))
        out = auth.two.finish_step(client(request)[0], token, code)
        if out.result == DONE:
            auth.end_session(request.cookies.get(COOKIE))
            return clear_step(request, set_session(back("/"), auth.make_session(out.via), request))
        if out.result == ENDED:
            return clear_step(request, back("/login", out.message.lower().rstrip(".")))
        return page("code.html", request, 429 if out.result == S_BLOCKED else 401, nav=False, title="Second step",
                    msg=out.message)

    # -- single sign-on (S-OIDC-*); every address answers 404 while it is off --
    def sso_redirect(request: Request, start) -> Response:
        r = RedirectResponse(start.url, status_code=302)
        r.set_cookie(**session_cookie(OIDC_COOKIE, start.binding, https(request), OIDC_STATE_TTL))
        return r

    @app.get("/auth/oidc/start")
    def oidc_start(request: Request):
        if not s.sso.enabled:
            return PlainTextResponse("not found", status_code=404)
        out, start = auth.two.sso_start(client(request)[0])
        return back("/login", out.message) if start is None else sso_redirect(request, start)

    @app.get("/auth/oidc/link")
    def oidc_link(request: Request):
        if not s.sso.enabled:
            return PlainTextResponse("not found", status_code=404)
        if request.state.session_method != "password":
            return back("/settings/security", "log in with your password to link single sign-on")
        out, start = auth.two.link_start(client(request)[0], hash_token(request.cookies.get(COOKIE) or ""))
        return back("/settings/security", out.message) if start is None else sso_redirect(request, start)

    @app.get("/auth/oidc/callback")
    def oidc_callback(request: Request):
        if not s.sso.enabled:
            return PlainTextResponse("not found", status_code=404)
        method = request.state.session_method
        out = auth.two.sso_finish(client(request)[0], dict(request.query_params),
                                  request.cookies.get(OIDC_COOKIE) or "", auth.user if method else None,
                                  method == "password")
        if out.result == LINKED:
            r = back("/settings/security", "single sign-on is linked to this account")
        elif out.result == DONE:
            auth.end_session(request.cookies.get(COOKIE))
            r = set_session(back("/"), auth.make_session("sso"), request)
        elif out.result == S_STEP:
            auth.end_session(request.cookies.get(COOKIE))
            r = step_page(request, out.token)
        else:
            r = back("/settings/security" if method else "/login", out.message)
        r.set_cookie(**session_cookie(OIDC_COOKIE, "", https(request), 0))
        return r

    # -- the second step and the SSO link, on the Sign-in security page --
    def security_page(request: Request, status: int = 200, **ctx) -> HTMLResponse:
        r = page("security.html", request, status, title="Sign-in security", active="/settings",
                 on=auth.security.is_on(), backup_left=auth.security.backup_left(), sso=s.sso.enabled,
                 linked=bool(auth.security.oidc_key()), password_session=request.state.session_method == "password",
                 provider_2fa=s.sso.provider_2fa, **ctx)
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.get("/settings/security")
    def security_get(request: Request):
        return security_page(request)

    @app.post("/settings/security/on")
    def security_on(request: Request, password: str = Form("")):
        if err := auth.confirm_owner(client(request)[0], password, ""):
            return security_page(request, 400, msg=err)
        try:
            secret, uri = auth.security.begin()
        except SecondStepError as e:
            return security_page(request, 400, msg=str(e))
        auth_mod.log(f"second step: new authenticator secret made user={auth.user}")
        return security_page(request, enrol={"secret": secret, "uri": uri, "qr": qr_data_uri(uri)})

    @app.post("/settings/security/confirm")
    def security_confirm(request: Request, code: str = Form("")):
        try:
            codes = auth.security.confirm(code)
        except SecondStepError as e:
            return security_page(request, 400, msg=str(e))
        if codes is None:
            return security_page(request, 400, msg="that code is not right; check the time on your phone and start again")
        auth_mod.log(f"second step turned on user={auth.user} client={client(request)[0]}")
        return security_page(request, codes=codes)

    @app.post("/settings/security/cancel")
    def security_cancel():
        auth.security.cancel()
        return back("/settings/security")

    @app.post("/settings/security/off")
    def security_off(request: Request, password: str = Form(""), code: str = Form("")):
        if err := auth.confirm_owner(client(request)[0], password, code):
            return security_page(request, 400, msg=err)
        try:
            auth.security.turn_off()
        except SecondStepError as e:       # while single sign-on is linked: unlink first (S-2FA-3)
            return security_page(request, 400, msg=str(e))
        auth_mod.log(f"second step turned off user={auth.user} client={client(request)[0]}")
        return back("/settings/security", "the second step is off")

    @app.post("/settings/security/backup")
    def security_backup(request: Request, password: str = Form(""), code: str = Form("")):
        if err := auth.confirm_owner(client(request)[0], password, code):
            return security_page(request, 400, msg=err)
        try:
            codes = auth.security.new_backup_codes()
        except SecondStepError as e:
            return security_page(request, 400, msg=str(e))
        auth_mod.log(f"new backup codes made user={auth.user} client={client(request)[0]}")
        return security_page(request, codes=codes)

    @app.post("/settings/security/link")
    def security_link(request: Request, password: str = Form(""), code: str = Form("")):
        """Hand bind (S-OIDC-8): a password session, the password and a current authenticator code."""
        if not s.sso.enabled:
            return PlainTextResponse("not found", status_code=404)
        if request.state.session_method != "password":
            return security_page(request, 403, msg="log in with your password to link single sign-on")
        if not auth.security.is_on():
            return security_page(request, 400, msg="turn the second step on first")
        if err := auth.confirm_owner(client(request)[0], password, code, backup_ok=False):
            return security_page(request, 400, msg=err)
        auth.two.grant_link(hash_token(request.cookies.get(COOKIE) or ""))
        return security_page(request, link_ready=True)

    @app.post("/settings/security/unlink")
    def security_unlink(request: Request, password: str = Form(""), code: str = Form("")):
        if err := auth.confirm_owner(client(request)[0], password, code, backup_ok=False):
            return security_page(request, 400, msg=err)
        auth.security.unbind()
        auth_mod.log(f"single sign-on link removed by hand user={auth.user} client={client(request)[0]}")
        return back("/settings/security", "single sign-on is no longer linked")

    # -- signed in --
    @app.post("/logout")
    def logout(request: Request):
        auth.end_session(request.cookies.get(COOKIE))
        return end_cookie(back("/login"), request)

    @app.get("/")
    def queue(request: Request):
        cat = Catalog(s.catalog_path)
        try:
            rows = cat.rows()
            counts: dict[str, int] = {}
            for r in rows:
                counts[r["status"]] = counts.get(r["status"], 0) + 1
            recent = [{"id": r["id"], "status": r["status"], "note": _rel(s, r["note_path"]),
                       "label": (r["title_hint"] or Path(r["source"]).name if not sources.is_url(r["source"])
                                 else r["title_hint"] or r["source"])[:110],
                       "error": (r["error"] or "")[:220] if r["status"] in ("failed", "queued") else ""}
                      for r in reversed(rows[-40:])]
            groups = []
            for c in cat.courses():
                lessons = cat.course_lessons(c["name"])
                done = sum(1 for x in lessons if x["status"] == "done")
                groups.append({"name": c["name"], "kind": c["kind"] or "course", "status": c["status"],
                               "parts": f"{done}/{len(lessons)}", "cost": c["cost_usd"] or 0,
                               "summary": _rel(s, c["summary_path"])})
            due, later = cat.pending_count()
            order = ["queued", "running", "done", "skipped", "failed"]
            from .runner import inbox_held
            return page("queue.html", request, title="Queue", held=inbox_held(s, cat), rows=recent, groups=groups,
                        counts=[(k, counts.get(k, 0)) for k in order], spent=cat.spent_today(),
                        budget=s.daily_usd_max, running=control.running, due=due, later=later)
        finally:
            cat.close()

    @app.post("/worker/{action}")
    def worker(action: str):
        if action == "pause":
            control.stop()
            return back("/", "workers stop after the items they are doing")
        control.start()
        return back("/", "workers started")

    @app.post("/items/{item_id}/retry")
    def retry(item_id: int):
        cat = Catalog(s.catalog_path)
        try:
            if not cat.retry_item(item_id):
                return back("/", "only failed items can be retried")
        finally:
            cat.close()
        return back("/", f"item {item_id} queued again")

    @app.get("/add")
    def add_form(request: Request):
        return page("add.html", request, title="Add")

    @app.post("/add")
    def add(links: str = Form(""), force: str = Form("")):
        items: list[tuple[str, str]] = []
        for url, title in intake.read_link_list(links):
            if not sources.is_url(url):
                continue            # the web form takes links only, never server file paths
            if intake.is_playlist(url):
                try:
                    items += intake.expand_playlist(url)
                except Exception as e:  # noqa: BLE001
                    return back("/add", f"playlist failed: {e}"[:300])
            else:
                items.append((url, title))
        if not items:
            return back("/add", "no links found")
        cat = Catalog(s.catalog_path)
        try:
            res = intake.enqueue_many(cat, items, "web", force=bool(force))
        finally:
            cat.close()
        return back("/", f"added: {res}")

    @app.post("/upload")
    async def upload(files: list[UploadFile] = File(...), as_book: str = Form("")):
        saved, refused = [], []
        for f in files:
            name = Path(f.filename or "").name.strip()
            suffix = Path(name).suffix.lower()
            if not name or name.startswith((".", "_")) or suffix not in UPLOAD_EXT:
                refused.append(name or "?")
                continue
            folder = s.processing_dir / ("books" if as_book or suffix in books.BOOK_EXT else "")
            folder.mkdir(parents=True, exist_ok=True)
            dest = _free_name(folder / name)
            part = dest.with_name("_" + dest.name + ".part")   # '_' files are skipped by the inbox scan
            size = 0
            with part.open("wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        break
                    out.write(chunk)
            if size > MAX_UPLOAD:
                part.unlink(missing_ok=True)
                refused.append(f"{name} (too big)")
                continue
            part.replace(dest)
            saved.append(dest.name)
        msg = f"saved {len(saved)} file(s); they are picked up within a minute"
        if refused:
            msg += "; refused: " + ", ".join(refused)
        return back("/", msg)

    @app.get("/library")
    def library_view(request: Request, path: str = "", raw: str = ""):
        root = s.library_dir.resolve()
        target = _safe_path(root, path)
        if target is None or not target.exists():
            return page("library.html", request, 404, title="Library", crumbs=[("Library", "")],
                        entries=[], msg="not found")
        rel = target.relative_to(root).as_posix() if target != root else ""
        crumbs = [("Library", "")]
        acc = []
        for part in [p for p in rel.split("/") if p]:
            acc.append(part)
            crumbs.append((part, "/".join(acc)))
        if target.is_dir():
            entries = []
            for p in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), courses.natural_key(Path(p.name)))):
                if p.name.startswith("."):
                    continue
                info = "" if p.is_dir() else f"{p.stat().st_size / 1024:.1f} KB"
                entries.append({"name": p.name, "rel": p.relative_to(root).as_posix(), "dir": p.is_dir(),
                                "info": info})
            return page("library.html", request, title="Library", crumbs=crumbs, entries=entries,
                        **obsidian_ctx(rel))
        if target.suffix.lower() not in (".md", ".txt", ".json"):
            return page("library.html", request, 415, title="Library", crumbs=crumbs, entries=None,
                        text="(this file type is not shown here)")
        text = target.read_text(encoding="utf-8", errors="replace")[:400_000]
        shown = mdview.render(text, rel) if target.suffix.lower() == ".md" and not raw else ""
        return page("library.html", request, title=target.stem, crumbs=crumbs, entries=None, text=text, html=shown,
                    **obsidian_ctx(rel))

    def obsidian_ctx(rel: str) -> dict:
        if not s.obsidian_dir:
            return {"obsidian_on": False}
        from . import obsidian
        cat = Catalog(s.catalog_path)
        try:
            return {"obsidian_on": True, "in_vault": obsidian.is_included(cat, rel)}
        finally:
            cat.close()

    @app.post("/obsidian")
    def obsidian_choose(path: str = Form(...), action: str = Form(...)):
        from . import obsidian
        if not s.obsidian_dir:
            return back("/library", "Obsidian sync is off (SUMMARY_HUB_OBSIDIAN_DIR is not set)")
        cat = Catalog(s.catalog_path)
        try:
            if action == "remove":
                obsidian.exclude(cat, path)
                return back(f"/library?path={quote(path)}", "no longer copied to Obsidian (files already in the vault stay)")
            try:
                rel = obsidian.include(s, cat, path)
            except ValueError as e:
                return back("/library", str(e))
            rep = obsidian.sync(s, cat)
        finally:
            cat.close()
        done = len(rep["copied"]) + len(rep["updated"])
        skipped = len(rep["edited_in_vault"]) + len(rep["deleted_in_vault"]) + len(rep["not_ours"])
        return back(f"/library?path={quote(rel)}", f"copied {done} note(s) to Obsidian; skipped {skipped}")

    @app.get("/search")
    def search_view(request: Request, q: str = "", kind: str = ""):
        idx = control.index()
        idx.update(min_interval=60)
        hits = idx.search(q, ai=control.ai(), limit=25, kind=kind or None) if q.strip() else None
        return page("search.html", request, title="Search", active="/search", q=q, kind=kind, hits=hits,
                    stats=idx.counts(), answer=None)

    @app.post("/ask")
    def ask_view(request: Request, q: str = Form(...)):
        from .search import ask
        idx = control.index()
        ai = control.ai()
        if ai is None:
            return back(f"/search?q={quote(q)}", "Ask needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            if cat.spent_today() >= s.daily_usd_max:
                return back(f"/search?q={quote(q)}", "the daily budget is used up")
            try:
                answer = ask(idx, ai, q[:2000], catalog=cat)
            except Exception as e:  # noqa: BLE001
                return back(f"/search?q={quote(q)}", f"ask failed: {str(e)[:200]}")
        finally:
            cat.close()
        hits = idx.search(q, ai=ai, limit=25)
        return page("search.html", request, title="Ask", active="/search", q=q, kind="", hits=hits,
                    stats=idx.counts(), answer=answer)

    @app.get("/merge")
    def merge_view(request: Request):
        from . import merge
        cat = Catalog(s.catalog_path)
        try:
            props = merge.proposals(cat)
            for p in props:
                p["titles"] = merge.titles(s, p)
            props.sort(key=lambda p: (p["status"] != "pending", -p["id"]))
            return page("merge.html", request, title="Merge", active="/merge", props=props[:100],
                        stats={"pending": sum(1 for p in props if p["status"] == "pending")})
        finally:
            cat.close()

    @app.post("/merge/scan")
    def merge_scan():
        from . import merge
        idx = control.index()
        idx.update(control.ai(), min_interval=30, embed_limit=500)
        cat = Catalog(s.catalog_path)
        try:
            try:
                rep = merge.scan(idx, cat)
            except merge.MergeError as e:
                return back("/merge", str(e))
        finally:
            cat.close()
        return back("/merge", f"{rep['notes']} notes checked; {rep['added']} new proposal(s)")

    @app.post("/merge/{pid}/apply")
    def merge_apply(pid: int):
        from . import merge
        ai = control.ai()
        if ai is None:
            return back("/merge", "Merging needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            try:
                path = merge.apply(s, ai, cat, pid)
            except merge.MergeError as e:
                return back("/merge", str(e))
            except Exception as e:  # noqa: BLE001
                return back("/merge", f"merge failed: {str(e)[:200]}")
        finally:
            cat.close()
        return back(f"/library?path={quote(path.relative_to(s.library_dir).as_posix())}", "merged; the originals are unchanged")

    @app.post("/merge/{pid}/dismiss")
    def merge_dismiss(pid: int):
        from . import merge
        cat = Catalog(s.catalog_path)
        try:
            merge.dismiss(cat, pid)
        finally:
            cat.close()
        return back("/merge", "dismissed; it will not be proposed again")

    @app.get("/flashcards")
    def flashcards_view(request: Request):
        from . import flashcards
        cat = Catalog(s.catalog_path)
        try:
            return page("flashcards.html", request, title="Flashcards", active="/flashcards",
                        rows=flashcards.summary(s, cat))
        finally:
            cat.close()

    @app.post("/flashcards/make")
    def flashcards_make(target: str = Form(...)):
        from . import flashcards
        ai = control.ai()
        if ai is None:
            return back("/flashcards", "Making cards needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            try:
                rep = flashcards.make(s, ai, cat, target)
            except flashcards.CardError as e:
                return back("/flashcards", str(e))
            except Exception as e:  # noqa: BLE001
                return back("/flashcards", f"failed: {str(e)[:200]}")
        finally:
            cat.close()
        msg = f"{rep['cards']} cards for {rep['label']} (${rep['usd']:.4f})"
        if rep["stopped_by_budget"]:
            msg += "; stopped at the daily budget"
        return back("/flashcards", msg)

    @app.get("/flashcards/download")
    def flashcards_download(name: str, fmt: str = "tsv"):
        from . import flashcards, library
        if fmt not in ("tsv", "csv"):
            return PlainTextResponse("bad format", status_code=400)
        folder = s.library_dir / "flashcards" / library.safe_name(name, 80)
        path = folder / (library.safe_name(f"{name} (Anki)" if fmt == "tsv" else name, 120).replace(" .", ".") + f".{fmt}")
        if not path.is_file() or path.resolve().parent != folder.resolve():
            return PlainTextResponse("no cards yet", status_code=404)
        return Response(path.read_bytes(), media_type="text/tab-separated-values" if fmt == "tsv" else "text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{quote(path.name)}"'})

    @app.get("/watch")
    def watch_view(request: Request):
        from . import watch
        cat = Catalog(s.catalog_path)
        try:
            return page("watch.html", request, title="Watch", active="/watch", rows=watch.sources_list(cat),
                        every=f"{s.watch_every_hours:g}",
                        digest_hour=f"at {s.digest_hour}:00" if s.digest_hour >= 0 else "off")
        finally:
            cat.close()

    @app.post("/watch/add")
    def watch_add(url: str = Form(...), name: str = Form(""), backfill: str = Form("0")):
        from . import watch
        cat = Catalog(s.catalog_path)
        try:
            try:
                watch.add(cat, url.strip(), name[:80], int(backfill) if backfill.strip().isdigit() else 0)
            except ValueError as e:
                return back("/watch", str(e))
        finally:
            cat.close()
        return back("/watch", "added; it is checked soon, or press Check now")

    @app.post("/watch/{sid}/remove")
    def watch_remove(sid: int):
        from . import watch
        cat = Catalog(s.catalog_path)
        try:
            watch.remove(cat, sid)
        finally:
            cat.close()
        return back("/watch", "no longer watched (videos already made stay)")

    @app.post("/watch/check")
    def watch_check():
        from . import watch
        cat = Catalog(s.catalog_path)
        try:
            rep = watch.check(cat)
        finally:
            cat.close()
        msg = f"checked {rep['checked']} source(s); {rep['queued']} new video(s) queued"
        return back("/watch", msg + ("; errors: " + "; ".join(rep["errors"])[:200] if rep["errors"] else ""))

    @app.post("/watch/digest")
    def watch_digest():
        from . import digest
        cat = Catalog(s.catalog_path)
        try:
            path = digest.write(s, cat)
        finally:
            cat.close()
        return back(f"/library?path={quote(path.relative_to(s.library_dir).as_posix())}", "digest written")

    @app.get("/saved")
    def saved_view(request: Request):
        from . import saved
        cat = Catalog(s.catalog_path)
        try:
            rep = saved.report(s, cat)
        finally:
            cat.close()
        return page("saved.html", request, title="Saved", active="/saved",
                    cats=[(k, label, rep[k]) for k, label in saved.CATEGORIES], empty=not any(rep.values()))

    @app.post("/saved/write")
    def saved_write():
        from . import saved
        cat = Catalog(s.catalog_path)
        try:
            files = saved.write(s, cat)
        finally:
            cat.close()
        return back(f"/library?path={quote(files[0].relative_to(s.library_dir).as_posix())}", "report written")

    @app.post("/inbox/release")
    def inbox_release():
        cat = Catalog(s.catalog_path)
        try:
            cat.kv_set("inbox_hold", "released")
        finally:
            cat.close()
        return back("/", "inbox scan released")

    @app.get("/costs")
    def costs_view(request: Request, days: int = 30):
        from . import costs
        cat = Catalog(s.catalog_path)
        try:
            rep = costs.report(cat, days=days)
        finally:
            cat.close()
        return page("costs.html", request, title="Costs", active="/costs", r=rep, cap=s.daily_usd_max)

    @app.get("/ideas")
    def ideas_view(request: Request):
        from . import ideas
        cat = Catalog(s.catalog_path)
        try:
            waiting = len(ideas.candidates(s, cat))
        finally:
            cat.close()
        path = s.library_dir / ideas.IDEAS_REL
        text = path.read_text(encoding="utf-8", errors="replace")[:200_000] if path.is_file() else "(no ideas yet)"
        return page("ideas.html", request, title="Ideas", active="/ideas", waiting=waiting, rel=ideas.IDEAS_REL, text=text)

    @app.post("/ideas/scan")
    def ideas_scan():
        from . import ideas
        ai = control.ai()
        if ai is None:
            return back("/ideas", "Scanning needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            rep = ideas.scan(s, ai, cat, limit=10)
        except Exception as e:  # noqa: BLE001
            return back("/ideas", f"failed: {str(e)[:200]}")
        finally:
            cat.close()
        msg = f"read {rep['asked']} note(s); {rep['ideas']} new idea(s)"
        return back("/ideas", msg + ("; stopped at the daily budget" if rep["stopped_by_budget"] else ""))

    @app.get("/courses")
    def courses_list(request: Request):
        cat = Catalog(s.catalog_path)
        try:
            rows = [courses.progress(s, cat, c["name"]) for c in cat.courses()]
        finally:
            cat.close()
        return page("courses.html", request, title="Courses", rows=rows)

    @app.get("/courses/{name}")
    def course_view(request: Request, name: str):
        cat = Catalog(s.catalog_path)
        try:
            p = courses.progress(s, cat, name)
        finally:
            cat.close()
        if p is None:
            return back("/courses", "no such course or book")
        return page("course.html", request, title=name, p=p, active="/courses")

    @app.post("/courses/{name}/retry")
    def course_retry(name: str):
        cat = Catalog(s.catalog_path)
        try:
            n = courses.retry_failed(cat, name)
        finally:
            cat.close()
        return back(f"/courses/{quote(name)}", f"{n} failed lesson(s) queued; start the workers on the Queue page if they are paused" if n else "nothing failed")

    @app.post("/courses/{name}/retry/{item_id}")
    def course_retry_one(name: str, item_id: int):
        cat = Catalog(s.catalog_path)
        try:
            row = cat.get(item_id)
            ok = bool(row and row["course"] == name and cat.retry_item(item_id))
        finally:
            cat.close()
        return back(f"/courses/{quote(name)}", "queued again" if ok else "only a failed lesson of this course can be retried")

    @app.post("/courses/{name}/summary")
    def course_summary(name: str):
        ai = control.ai()
        if ai is None:
            return back(f"/courses/{quote(name)}", "This needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            if cat.spent_today() >= s.daily_usd_max:
                return back(f"/courses/{quote(name)}", "the daily budget is used up; try again tomorrow")
            try:
                path = courses.summarize_course(s, ai, cat, name)
            except Exception as e:  # noqa: BLE001
                return back(f"/courses/{quote(name)}", f"failed: {str(e)[:200]}")
        finally:
            cat.close()
        return back(f"/courses/{quote(name)}", f"summary written: {path.name}")

    @app.post("/courses/{name}/skill")
    def course_skill(name: str):
        ai = control.ai()
        if ai is None:
            return back(f"/courses/{quote(name)}", "This needs an API key")
        cat = Catalog(s.catalog_path)
        try:
            if cat.spent_today() >= s.daily_usd_max:
                return back(f"/courses/{quote(name)}", "the daily budget is used up; try again tomorrow")
            try:
                _, rep = skills.build_from_course(s, ai, cat, name)
            except Exception as e:  # noqa: BLE001
                return back(f"/courses/{quote(name)}", f"failed: {str(e)[:200]}")
        finally:
            cat.close()
        return back(f"/courses/{quote(name)}", f"skill draft {rep['name']}: {rep['steps_kept']} steps, "
                    f"{len(rep.get('reference_files') or [])} reference file(s)")

    @app.get("/sophub")
    def sophub_page(request: Request):
        from . import sophub
        cat = Catalog(s.catalog_path)
        try:
            rows = sophub.candidates(s, cat)
        finally:
            cat.close()
        return page("sophub.html", request, title="SOP-Hub", rows=rows, problem=sophub.configured(s), url=s.sophub_url)

    @app.post("/sophub/send")
    def sophub_send(note: str = Form(...)):
        from . import sophub
        cat = Catalog(s.catalog_path)
        try:
            try:
                res = sophub.send(s, cat, note)
            except sophub.SopHubError as e:
                return back("/sophub", f"not sent: {e}")
        finally:
            cat.close()
        return back("/sophub", f"sent as a draft guide with {res['steps']} step(s)")

    @app.get("/skills")
    def skills_list(request: Request):
        drafts = []
        for d in skills.list_drafts(s):
            d["problems"] = skills.check_draft(Path(d["path"]))
            drafts.append(d)
        return page("skills.html", request, title="Skills", drafts=drafts, skills_dir=s.skills_dir)

    @app.get("/skills/{name}")
    def skill_view(request: Request, name: str):
        folder = _draft(s, name)
        if folder is None:
            return back("/skills", "no such draft")
        rep = json.loads((folder / "_build.json").read_text(encoding="utf-8")) if (folder / "_build.json").exists() else {}
        return page("skill.html", request, title=name, name=name, text=(folder / "SKILL.md").read_text(encoding="utf-8"),
                    problems=skills.check_draft(folder), dropped=rep.get("steps_dropped", []),
                    unchecked=rep.get("unchecked", []), skills_dir=s.skills_dir, active="/skills")

    @app.post("/skills/{name}/approve")
    def skill_approve(name: str, replace: str = Form("")):
        if s.skills_dir is None:
            return back("/skills", "no skill library is set up here")
        if _draft(s, name) is None:
            return back("/skills", "no such draft")
        try:
            dst = skills.approve(s, name, s.skills_dir, replace=bool(replace))
        except (ValueError, FileExistsError) as e:
            return back("/skills", f"not approved: {e}")
        return back("/skills", f"approved: {dst}")

    @app.get("/cleanup")
    def cleanup_list(request: Request):
        cat = Catalog(s.catalog_path)
        try:
            rows = []
            for r in cat.rows("cleanup='pending' and media_path is not null"):
                p = Path(r["media_path"])
                folder = p.parent if p.parent.name.startswith("item-") else None
                files = [f for f in folder.rglob("*") if f.is_file()] if folder and folder.exists() else \
                    ([p] if p.exists() else [])
                rows.append({"id": r["id"], "path": str(p), "mb": sum(f.stat().st_size for f in files) / 1e6})
        finally:
            cat.close()
        return page("cleanup.html", request, title="Cleanup", rows=rows, total=sum(r["mb"] for r in rows))

    @app.post("/cleanup")
    def cleanup(ids: list[int] = Form(default=[])):
        cat = Catalog(s.catalog_path)
        deleted = 0
        try:
            for r in cat.rows("cleanup='pending' and media_path is not null"):
                if r["id"] not in set(ids):
                    continue
                p = Path(r["media_path"])
                folder = p.parent
                # only folders Summary-Hub made in its own work area are removed
                if folder.name.startswith("item-") and folder.parent.resolve() == s.work_dir.resolve():
                    shutil.rmtree(folder, ignore_errors=True)
                    cat.update(r["id"], cleanup="deleted")
                    deleted += 1
        finally:
            cat.close()
        return back("/cleanup", f"deleted {deleted} download(s)")

    @app.get("/settings")
    def settings_view(request: Request):
        info = [("version", __version__), ("library", s.library_dir), ("processing", s.processing_dir),
                ("data", s.data_dir), ("skill library", s.skills_dir or "(not set)"),
                ("daily budget", f"${s.daily_usd_max:.2f}"), ("workers", control.workers),
                ("auto skill drafts", "on" if s.auto_skill_drafts else "off")]
        info += [(f"endpoint {k}", f"{v} (key {'set' if s.keys.get(k) else 'MISSING'})") for k, v in s.endpoints.items()]
        tiers = [(t, " → ".join(f"{r.endpoint}:{r.model}" for r in refs)) for t, refs in s.tiers.items()]
        return page("settings.html", request, title="Settings", info=info, tiers=tiers, min_len=MIN_PASSWORD)

    @app.post("/password")
    def password(request: Request, old: str = Form(""), new: str = Form(""), new2: str = Form("")):
        if new != new2:
            return back("/settings", "the two new passwords are not the same")
        if err := auth.change_password(old, new, keep_token=request.cookies.get(COOKIE)):
            return back("/settings", err)
        return back("/settings", "password changed; every other session is signed out")   # S-SESS-4

    if mcp_app is not None:
        app.mount("/", mcp_app)            # last: every web route above wins, only /mcp falls through to the tools
    return app


def _rel(s: Settings, path: str | None) -> str:
    """Path of a note relative to the library (for links), or '' when outside it."""
    if not path:
        return ""
    try:
        return Path(path).resolve().relative_to(s.library_dir.resolve()).as_posix()
    except (ValueError, OSError):
        return ""


def _safe_path(root: Path, rel: str) -> Path | None:
    """Resolve rel inside root; None when it points outside (../, absolute paths, links)."""
    try:
        target = (root / rel.lstrip("/\\")).resolve()
    except (OSError, ValueError):
        return None
    if target != root and root not in target.parents:
        return None
    return target


def _draft(s: Settings, name: str) -> Path | None:
    root = skills.drafts_dir(s).resolve()
    folder = _safe_path(root, name)
    if folder is None or folder == root or folder.parent != root or not (folder / "SKILL.md").exists():
        return None
    return folder


def _free_name(path: Path) -> Path:
    n = 2
    out = path
    while out.exists():
        out = path.with_name(f"{path.stem} {n}{path.suffix}")
        n += 1
    return out


def serve(host: str = "0.0.0.0", port: int = 20170, workers: int | None = None) -> None:
    import uvicorn
    app = create_app(workers=workers)
    uvicorn.run(app, host=host, port=port, log_level="info", proxy_headers=False, server_header=False)
