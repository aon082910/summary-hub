# Summary-Hub

Turns videos (Facebook, YouTube and any yt-dlp site, or local files) into Markdown study notes, filed by topic. Phase 2 added a queue with parallel workers, retries, a daily budget, playlists and channels, Facebook export import and the Processing inbox. Phase 3 adds long videos (still frames and section summaries), courses, the skill builder and an offline speech-to-text fallback. Phase 4 adds books (EPUB, PDF, DOCX, Markdown, text). Phase 5 adds the web UI with a protected first login, the Docker image (amd64 and arm64), the Unraid template and Pi/Windows run instructions.

AI comes only from OmniRoute and AI-Hub. The model tiers are in `src/summary_hub/defaults/models.yaml`. To override them, put a `models.yaml` in the folder named by `SUMMARY_HUB_CONFIG`.

## How one video is processed

1. Download it with yt-dlp, including captions if there are any. A local file is used as-is.
2. Short videos (5 minutes or less) are shrunk to fit under 2.5 MB. The `summary-video` combo (Gemini Flash-Lite) then watches the picture and the sound.
3. Longer videos, or a failed watch: the app uses the captions. If there are none, Cohere transcribes 10-minute audio chunks (local faster-whisper if every cloud model fails). Still frames are taken where the picture changes and read by the vision tier (slides, code, on-screen text). Transcripts over about 30,000 characters are summarized section by section, and the note gets a Chapters list.
4. The `summary-text` combo (DeepSeek Flash) writes a JSON note. Summary-Hub renders it to Markdown with YAML frontmatter.
5. The note is saved to `<library>/videos/<Topic>/<Subtopic>/<date> <title> (<platform>).md`.
6. The catalog records the URL and file hash, so the same item is never processed twice.

Downloaded media stays in `<processing>/_work/item-N/` until you approve deleting it (`summary-hub cleanup`).

## Settings (environment variables)

| Variable | Meaning |
|---|---|
| `SUMMARY_HUB_LIBRARY` | Finished notes, for example `/mnt/user/AI/Summary-Hub/Finished` |
| `SUMMARY_HUB_PROCESSING` | Inbox and work area, for example `/mnt/user/AI/Summary-Hub/Processing` |
| `SUMMARY_HUB_DATA` | Catalog database. Use a local disk, not an SMB share |
| `OMNIROUTE_URL`, `AIHUB_URL` | Endpoint overrides (the defaults point to the Pi) |
| `OMNIROUTE_API_KEY`, `AIHUB_API_KEY` | API keys. Never put them in files in this repo |
| `SUMMARY_HUB_COOKIES` | Path to a `cookies.txt` for private Facebook videos (Unraid) |
| `SUMMARY_HUB_COOKIES_BROWSER` | Browser to read cookies from, for example `chrome` (Windows) |
| `SUMMARY_HUB_SOPHUB_URL`, `SUMMARY_HUB_SOPHUB_TOKEN`, `SUMMARY_HUB_SOPHUB_WORKSPACE` | SOP-Hub address, a SOP-Hub login token, and the workspace name (only needed when SOP-Hub has more than one). See "SOP-Hub link" |
| `SUMMARY_HUB_BACKUP_KEEP` | Daily catalog copies to keep (default 7, 0 = off) |
| `SUMMARY_HUB_MCP_TOKEN` | Secret (24+ characters) that turns on the `/mcp` endpoint. Empty = off |
| `SUMMARY_HUB_SKILLS_DIR` | Skill library that `skill approve` copies into (Windows: `D:\AI Skills`) |
| `SUMMARY_HUB_AUTO_SKILLS` | `0` stops automatic skill drafts after a course summary |
| `SUMMARY_HUB_LOCAL_STT`, `SUMMARY_HUB_WHISPER_MODEL` | Offline speech-to-text switch and model size |
| `SUMMARY_HUB_DAILY_USD` | Daily spending cap |
| `SUMMARY_HUB_PORT`, `SUMMARY_HUB_WORKERS` | Web UI port (default 20170) and workers for `serve` (default 2) |
| `SUMMARY_HUB_START_PAUSED` | `1` starts `serve` with the workers paused |
| `SUMMARY_HUB_MAX_UPLOAD_MB` | Largest web upload (default 4096) |
| `SUMMARY_HUB_INDEX_EVERY` | Seconds between search index updates in `serve` (default 300) |
| `SUMMARY_HUB_AUTOMATION` | `0` stops the scheduler in `serve` (channel checks, ideas, digest). Default on |
| `AUTH_USERNAME` | Web sign-in user name (default `aon0829`) |
| `TRUSTED_PROXIES` | Comma list of reverse-proxy IPs or CIDRs whose forwarding headers are read (default empty = trust nobody). See "Web UI" |
| `CORS_ORIGINS` | Comma list of other full origins (for example `https://phone.example`) allowed to send signed-in writes. Default empty |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_REDIRECT_URL` | Single sign-on (OpenID Connect, for example Authelia). Off until all three are set. The redirect address is `https://<your address>/auth/oidc/callback`. See "Web UI" |
| `OIDC_CLIENT_SECRET` | Single sign-on client secret, for a confidential client. Secret |
| `OIDC_PROVIDER_2FA` | `true` lets the provider's second factor stand in for Summary-Hub's own code after a single sign-on. Default `false` |
| `OIDC_SCOPES` | Scopes to ask for (space or comma list; must include `openid`). Default `openid profile email` |
| `SUMMARY_HUB_WATCH_EVERY` | Hours between channel checks (default 6) |
| `SUMMARY_HUB_DIGEST_HOUR` | Hour of day (container time zone) when the morning digest and the ideas scan run; -1 = off. Default 7 |
| `SUMMARY_HUB_OBSIDIAN_DIR` | Vault folder that `obsidian sync` copies chosen notes into |

## Commands

```
summary-hub check                                   # settings, endpoints, tiers
summary-hub add <url-or-file> [...]                 # queue, then process the queue
summary-hub add --list links.txt                    # text or CSV file with URLs or paths
summary-hub add https://www.youtube.com/@Channel/videos --limit 20 --since 2026-01-01
summary-hub add ... --queue-only                    # only queue; process later
summary-hub import-facebook facebook-export.zip --dry-run   # count saved video links
summary-hub import-facebook facebook-export.zip --run       # queue them and process
summary-hub run --workers 2                         # process everything due
summary-hub run --inbox-once                        # pick up files in Processing first
summary-hub run --watch                             # keep running, scan Processing every 60 s
summary-hub course add "D:\Courses\My Course"      # one note per lesson + a course summary page
summary-hub course list                             # courses and lesson counts
summary-hub course summarize "My Course"            # write the summary page again
summary-hub book chapters "D:\Books\Shop.epub"       # preview how a book splits into chapters (no AI)
summary-hub book add "D:\Books\Shop.epub"            # one note per chapter + a book summary page
summary-hub book add x.pdf --title "T" --author "A"  # set title/author when the file has none
summary-hub book list                               # books and chapter counts
summary-hub book summarize "Ann Smith - Shop Basics" # write the book summary page again
summary-hub skill build --course "My Course"        # draft a Claude skill from a course (--book for a book)
summary-hub course show|retry "My Course"           # progress per module; retry puts failed lessons back in the queue (--queue-only to skip the run)
summary-hub sophub list|send <note path>            # send a how-to or recipe note to SOP-Hub as a draft guide
summary-hub skill build --notes <note.md or folder> # draft a skill from any notes
summary-hub skill list                              # drafts waiting for review
summary-hub skill approve <name> --to "D:\AI Skills" # copy a reviewed draft into the skill library
summary-hub status                                  # recent items, courses, queue, spend today
summary-hub serve                                   # web UI on port 20170 plus the queue workers
summary-hub reset-password                          # forget the web password; the server log shows a new setup code
summary-hub index                                   # update the search index (keyword + meaning)
summary-hub search <words> [--kind video|course|book|skill]
summary-hub ask <question>                          # answer only from your notes, with numbered sources
summary-hub mcp                                     # MCP server on stdio for Claude (needs the [mcp] extra)
summary-hub weekly                                # write this week's review note (serve writes it on Sundays)
summary-hub backup [list|make|restore <file> --apply]   # daily catalog copies (kept in the data folder, 7 by default)
summary-hub inbox [status|release]                # the automatic Processing scan can be held on a fresh catalog
summary-hub costs [--days 30]                     # AI spending per day and kind of work, most expensive items (also the Costs page)
summary-hub import-catalog <old catalog.sqlite>      # move a catalog from another machine (plan only; --apply to do it)
summary-hub obsidian add|remove|list|sync|recopy    # copy chosen notes into the vault folder
summary-hub merge scan|list|apply <id>|review|dismiss <id>   # merge near-duplicate notes (you confirm each one)
summary-hub flashcards make|export|list <course, book, folder or note>   # Anki and Obsidian flashcards
summary-hub upgrade [paths] [--apply] [--force] [--times]   # add recipe cards, checklists and clip times to older notes
summary-hub watch add|list|remove|check             # follow YouTube channels; new uploads are queued
summary-hub digest                                  # write the morning digest note now
summary-hub saved                                   # Facebook Saved clean-up report (after import-facebook)
summary-hub ideas scan|show                         # business ideas from business and marketing notes
summary-hub cleanup                                 # list downloaded media waiting for deletion
summary-hub cleanup --approve 3 4 | all             # delete after you approve
```

### Queue rules

- The same URL or the same file is never processed twice (tracking parameters such as `mibextid` and `si` are ignored).
- Network, rate-limit and model errors are retried up to 3 times, waiting 10 and then 20 minutes. Login errors are not retried; the error says to set `SUMMARY_HUB_COOKIES`.
- A run stops for the day when the money spent today (UTC) reaches the budget (`budget.daily_usd_max` in `models.yaml`, or `SUMMARY_HUB_DAILY_USD`). Costs come from the `prices` table. Free models count as $0.
- A run that is killed puts its unfinished items back in the queue next time.

### Processing folder (inbox)

Drop into `Processing/`:
- video or audio files, which are processed and left in place (local files are never deleted);
- `.txt` or `.csv` link lists, which queue every URL in them.

Each folder in `courses/` is one course (see Courses). EPUB, PDF and DOCX files anywhere in `Processing/`, and `.md`/`.txt` files inside `books/`, are books (see Books). Folders starting with `_` or `.` are ignored. With `--watch`, a file is taken once its size stopped changing between two scans.

### Courses

Drop a course folder into `Processing/courses/<Course name>/`, or run `course add <folder>`.
- Every video, audio, `.md`, `.txt` or `.html` file is one lesson, in natural order (2 before 10). Subfolders are modules.
- A `.srt` or `.vtt` file next to a video with the same name is used as its captions. A `.txt` with the same name is treated as its transcript, not a lesson.
- Notes go to `Finished/courses/<Course>/<Module>/<Lesson>.md`, and `_Course Summary.md` links them all.
- Folders that start with `_` or `.` are skipped.
- When the summary says the course teaches a repeatable method, a draft skill is made at once (`SUMMARY_HUB_AUTO_SKILLS=0` turns this off).

### Books

Drop a book into `Processing/books/`, or run `book add <file>`. Formats: EPUB, PDF, DOCX, Markdown and plain text.
- Chapters come from the book's own table of contents: the EPUB nav/NCX (also when several chapters share one file), the PDF outline (bookmarks), or Word "Heading 1" styles. A PDF without bookmarks is cut at pages that start with "Chapter N", else every 20 pages. Markdown splits at `#` headings, text at "Chapter N" lines.
- Cover, copyright, contents, index, notes, acknowledgements and similar pages are skipped. Pieces under 1,500 characters are merged into the next chapter; chapters over 120,000 characters are cut into parts.
- Run `book chapters <file>` first to see the split without spending anything.
- Each chapter is queued like a course lesson. Long chapters are summarized part by part first, so nothing is cut off. Notes hold the summary only, never the book text.
- Notes go to `Finished/books/<Author>/<Title>/chapters/NN Chapter.md`, and `_Book Summary.md` links them all. A book that teaches a method gets a draft skill, as courses do.
- The same file is never done twice, even renamed (`--force` redoes it). The book file is never moved or deleted. The temporary chapter files in `Processing/_work/book-*` are removed once every chapter is done.
- Not readable, and reported without retrying: DRM-protected EPUBs, password-protected PDFs, and scanned PDFs without a text layer (no OCR yet).
- Notes from bought books are for your own use only.

### Reading notes in the web UI

The Library page shows a note as formatted Markdown: headings, lists, tables, and the `[MM:SS]` time links that open the video at that moment. The front matter and the transcript are folded away. Raw HTML inside a note is never shown as HTML, and `[[wikilinks]]` show as bold text. "Show the raw text" gives the file as it is on disk.

### Course progress

The Courses page lists every course and book with done, failed and waiting counts. Open one to see each lesson by module, the error of a failed lesson, and the buttons: try the failed ones again, write the summary page again, build a skill draft. Only failed lessons are run again; a finished note is never redone. When a failed lesson is retried, its course goes back to "lessons" at once, so the summary page is written again after the lesson is done. A retry does not start paused workers. A summary page you edited is kept and the new one is saved as `_Course Summary (new).md` beside it. The automatic skill draft is skipped when a draft for that course already exists, so a draft you are reviewing is never replaced.

### SOP-Hub link

The SOP-Hub page (and `summary-hub sophub send <note>`) turns a how-to or recipe note into a **draft** guide in your own SOP-Hub: the title, the TL;DR and source link as description, then tools or ingredients as the first step, one step per note step (the time stays in the text), and the checklist last. Nothing is sent unless you press the button or run the command, and each note is sent once (`--again` makes a second guide). SOP-Hub has no screenshot for these steps; add them there.

Setup: set `SUMMARY_HUB_SOPHUB_URL` (for example `http://aon-server.local:8080`). SOP-Hub has no API keys yet, so Summary-Hub uses a login token: log in to SOP-Hub in a browser, open the developer tools, and copy the value of `sophub_token` from Local Storage into `SUMMARY_HUB_SOPHUB_TOKEN` (masked in the Unraid template). Tokens last 30 days; when SOP-Hub answers 401 the page says to paste a new one. Summary-Hub never asks for or stores your SOP-Hub password.

### Skills

`skill build` writes a draft to `Finished/skills/_drafts/<name>/`. A second model checks every step against the notes and drops steps the notes do not support (`_build.json` lists them). Nothing reaches the skill library until you read the draft and run `skill approve <name>`, which copies it with a `_source.json` and adds a line under `## summary-hub` in the library's `INDEX.md`. `--replace` overwrites only skills Summary-Hub made.

A skill built from a course or book also gets **reference files**: `references/01-<module>.md` and so on, one per module (a course without module folders, or a module of more than 12 lessons, is cut into parts of 8 lessons). They hold the lesson notes themselves (no transcript, no extra AI call), so SKILL.md can stay short. Each `[ref: lesson]` in a step, gotcha or warning becomes a link to the file that holds that lesson; a ref that matches no lesson stays plain text and is counted in `_build.json`. `approve` copies the `references/` folder and lists every file in `_source.json`, and refuses a draft whose linked file is missing.

### Offline speech to text

`pip install -e ".[local]"` adds faster-whisper (the small model, about 500 MB, downloads once into `HF_HOME`). It runs only when every cloud speech model fails. Set `SUMMARY_HUB_LOCAL_STT=0` to turn it off, or `SUMMARY_HUB_WHISPER_MODEL` to pick another size.

### Facebook Saved list

1. On Facebook, go to Settings, then Download your information.
2. Choose JSON and select "Saved items and collections".
3. Download the zip and run `summary-hub import-facebook <zip> --dry-run`, then again with `--run`.

Public reels and page videos work without a login. Group posts and private videos need a Facebook `cookies.txt` (`SUMMARY_HUB_COOKIES`). Export it yourself with a cookies.txt browser extension and keep it outside the repo.

## Search, Ask and the MCP server

- **Index:** every note is cut into parts at its `##` headings. Each part goes into a keyword index (SQLite FTS5) and gets a meaning vector from the `embed` tier (Mistral embed, free). The index is a cache in `<data>/search.db`; deleting it is safe. `serve` updates it every 5 minutes; the CLI updates it before each search.
- **Search** (web page Search, or `summary-hub search`) ranks parts by keywords and by meaning together and shows the best part of each note.
- **Ask** (button on the Search page, or `summary-hub ask`) sends the best 8 parts to the writer model. The answer uses only those notes and cites them as [1], [2] ... Each question costs about $0.001 and counts toward the daily budget.
- An index keeps the embedding model that made it, so vectors from different models are never mixed. After changing the `embed` tier, run `summary-hub index --rebuild-vectors`.
- **MCP server:** `summary-hub mcp` gives any Claude session these read-only tools: `search_notes`, `get_note` (transcript left out unless asked), `browse`, `list_skills`, `get_skill` and `ask_notes` (an answer written from the best notes, with numbered sources; about $0.001 a question, counts toward the daily budget, stops when it is used up, and needs an API key on the machine where the server runs, so it works best over HTTP from the Unraid container). The other tools need no API key: without one, search is keyword only. Install with `pip install -e ".[mcp]"`. Example `.mcp.json` entry on Windows:

```json
{
  "mcpServers": {
    "summary-hub": {
      "command": "D:\\AI Projects\\AoN-Unraid-Apps\\Summary-Hub\\.venv\\Scripts\\summary-hub.exe",
      "args": ["mcp"],
      "env": {
        "SUMMARY_HUB_LIBRARY": "\\\\aon-server.local\\AI\\Summary-Hub\\Finished",
        "SUMMARY_HUB_DATA": "D:\\AI Projects\\AoN-Unraid-Apps\\Summary-Hub\\data"
      }
    }
  }
}
```

- **MCP over HTTP:** the web server can serve the same five tools at `/mcp`, so Claude on any machine (the Unraid container has the API keys, so meaning search and ask_notes work) can use the library without a copy of it. It is off until you set `SUMMARY_HUB_MCP_TOKEN` to a secret of at least 24 characters (make one with `python -c "import secrets;print(secrets.token_urlsafe(32))"`; it is masked in the Unraid template). Every request needs `Authorization: Bearer <token>`; ten wrong tries lock a client out for 5 minutes. The token opens only `/mcp`, never the web pages. Use it on your LAN or behind an HTTPS proxy; the token travels in plain text over plain HTTP. Example `.mcp.json` entry:

```json
{
  "mcpServers": {
    "summary-hub": {
      "type": "http",
      "url": "http://aon-server.local:20170/mcp",
      "headers": { "Authorization": "Bearer <your token>" }
    }
  }
}
```

## Moving to another machine

A new install starts with an empty catalog, so it treats every file left in the Processing folder as new and writes the notes again. To avoid that, bring the old catalog along: stop `serve`, copy `catalog.sqlite` from the old data folder to the new machine, then run `summary-hub import-catalog <that file>`. It lists what it would rewrite (full paths of notes and work files, found from the old Finished and Processing folders) and changes nothing until you add `--apply`. A catalog that already has items needs `--replace` and is kept as a backup. The search index is rebuilt at the next start. In the Docker container: `docker exec summary-hub summary-hub import-catalog /config/old.sqlite --apply` (put the file in the appdata folder first).

**Safety net:** if a catalog is empty but the library already has notes, `serve` holds back the automatic Processing scan, shows a notice on the Queue page and writes a line to the log. Import the old catalog, or lift the hold with the button or `summary-hub inbox release` (`summary-hub inbox` shows the state). Installs that already have history are never held.

**Weekly review:** on Sundays after the digest hour, `serve` writes `digests/<year>-W<week> Weekly review.md`: notes by topic, spending, and what waits for you (skill drafts not approved, business ideas not ticked off, unfinished courses, failed items, recorded Saved links). It makes no AI call. `summary-hub weekly` writes it now; it follows the digest hour setting (-1 turns both off).

**Catalog backups:** while `serve` runs, the catalog (the queue, course and book progress, spending, watched channels) is copied once a day to `<data folder>/backups/` (in Docker: the appdata folder). The newest `SUMMARY_HUB_BACKUP_KEEP` copies are kept (default 7, 0 = off). The notes themselves are plain files in the library; back that share up as you do other shares. A copy in the same folder does not protect against a lost disk. `summary-hub backup restore <file>` shows what it would do; stop `serve`, add `--apply`, and the replaced catalog is saved as a backup first.

## Obsidian

Set `SUMMARY_HUB_OBSIDIAN_DIR` to a folder in the vault. Choose notes or folders with `summary-hub obsidian add <path>` or the "Copy to Obsidian" button on a note or folder in the web UI (shown only when the folder is set, so in practice when `serve` runs on Windows). `obsidian sync` then copies them to the same path under the vault folder.
- It never deletes anything in the vault.
- A note you edited in the vault is never overwritten. A note you deleted in the vault is not copied again (`obsidian recopy <path>` brings it back).
- A vault file with the same name that Summary-Hub did not write is left alone.

## Better notes

- **Recipe cards and repair checklists.** The writer decides from the video. A cooking video gets `## Ingredients` (with amounts) and `## Method`; a repair or how-to video gets `## Tools and materials` and a `## Checklist` of `- [ ]` items next to the usual `## Steps`. The frontmatter has `note_type: recipe` or `howto`. All the old sections stay.
- **Clip timestamps.** When a video has captions, steps and key points start with a time, and the time is a link: YouTube (`&t=65s`) opens the video at that moment; Vimeo and Facebook watch/video pages get a `t=` link too, which works where the site supports it (not checked in a browser). Other sites and local files show the time as `01:05`. Chapters of long videos link the same way. The writer is told never to invent a time, and a step with no known time has none.
- **Merge similar videos.** `summary-hub merge scan` (or the Merge page) groups notes whose meaning is close (default `--threshold 0.86`; lower finds more, with more wrong matches). Nothing is written until you confirm: `merge apply <id>`, `merge review` (asks for each group) or the "Merge these" button. The best-version note goes to `merged/<Topic>/`, with a Sources list (`[[note]]` links and the video URLs) and a "How the notes differ" list. The originals are never changed or deleted. "Not the same" (`merge dismiss`) means the group is not proposed again.
- **Flashcards.** `summary-hub flashcards make "<course or book name>"` (or a library folder or note, or the Flashcards page) asks the writer model for up to 6 cards per note and writes, in `flashcards/<name>/`: an Anki file (`.tsv`; in Anki use File > Import), a `.csv`, and a Markdown file with `question::answer` lines for the Obsidian Spaced Repetition plugin. Cards are kept per note; a note that did not change is not asked again (`--force` redoes it). A Markdown file you edited is never overwritten; a new `(new)` file is written next to it.
- **Upgrade older notes.** `summary-hub upgrade` only lists what it would do and the rough cost. `--apply` rewrites the notes (one writer call each); `--times` also fetches the captions again so steps get clip times (YouTube and similar; a 429 from the site just means no times). A copy of every old note goes to `<data>/note-backups/`. Notes you edited by hand (the file is newer than its `processed` time) are never changed, and notes already upgraded are skipped unless `--force`.
- Every AI call here counts toward the daily budget (`Catalog.add_spend`) and stops when it is used up.

## Automation

While `summary-hub serve` runs (the Unraid container does), a scheduler thread wakes every 10 minutes. Turn it off with `SUMMARY_HUB_AUTOMATION=0`. Last-run times are kept in the catalog, so a restart does not repeat a job.

- **Channel watch.** `summary-hub watch add https://www.youtube.com/@name --name "Name"` (or the Watch page) follows a channel or playlist. Every `SUMMARY_HUB_WATCH_EVERY` hours (default 6) its newest 15 videos are listed and the ones not seen before go to the normal queue, so the daily budget still applies. The first check queues nothing unless you pass `--backfill N` (the newest N videos); older videos are just remembered. A channel that cannot be read shows its error on the Watch page and does not stop the others.
- **Morning digest.** Once a day after `SUMMARY_HUB_DIGEST_HOUR` (default 7) `digests/<date> Morning digest.md` is written with no AI call: the notes finished in the last 24 hours, grouped by watched channel, each with its summary and link, plus failed items and the queue state. `summary-hub digest` writes it now. A digest you edited is never overwritten; a `(new)` file is written beside it.
- **Facebook Saved clean-up report.** `import-facebook` remembers every link. `summary-hub saved` (or the Saved page) sorts them into: kept as a note, already in the library, nothing useful (a guess: a note with no real summary, or one key point and no steps; check before deleting), could not open (private, removed, needs a login, with the reason) and still waiting. It writes `reports/Facebook Saved clean-up.md` (a `- [ ]` box and the Facebook link per item, so you can empty your Saved list by hand) and a `.csv`. No AI call, nothing is removed from Facebook.
- **Business ideas.** Notes whose topic is Business, Marketing or Money, or whose tags name Etsy, Shopify, selling and similar (and the summary pages of courses and books), are read once each. The writer model suggests up to 3 concrete ideas per note for AllorNothingHQ, which are only appended to `ideas/AllorNothingHQ Ideas.md` as `- [ ]` lines with a link to the note. Existing text is never rewritten, so your ticks and edits stay, and listed ideas are not repeated. Up to 10 notes a day are read by the scheduler (about $0.001 each, counted in the daily budget); `summary-hub ideas scan --limit N` or the Ideas page does it now.

## Windows (development)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

With the keys from the `uc` store:

```powershell
& "D:\AI Tools\Unraid Creds\uc.cmd" run omniroute "D:\AI Tools\Unraid Creds\uc.cmd" run ai-hub-pi .venv\Scripts\summary-hub.exe add <url>
```

Web UI on Windows: run `summary-hub serve` the same way (through `uc run` for the keys) and open http://localhost:20170. The setup code for the first login is printed in that terminal.

## Web UI

`summary-hub serve` (and the Docker image) runs the web UI and the queue workers in one process.
- Pages: Queue (counts, spend, pause/resume, retry failed items, courses and books), Add (links, playlists, file upload into Processing), Library (browse and read notes), Skills (review drafts, see dropped and unchecked lines, approve), Cleanup (tick downloads to delete), Settings (paths, endpoints, tiers, change password).
- Sign-in follows the AoN Sign-In Spec 2.1.0 (vendored module in `src/summary_hub/aon_signin/`, from `aon-signin` tag `v2.1.0`; the second step and single sign-on use its `one_account.py`, `seal.py` and `sso.py`).
- One user, `aon0829` (change it with `AUTH_USERNAME`). No password ships with the app.
- **First login:**
  1. Start the server. Its log shows a line `FIRST LOGIN: ... setup code XXXX-XXXX-XXXX-XXXX ...` (Unraid: Docker, then the container's Logs; Windows: the terminal; Pi: `docker compose logs summary-hub`). The code is never shown on a web page.
  2. Open the web UI **from your local network or the same machine** (not through the Cloudflare tunnel). It goes to the First login page.
  3. Enter the code (case, spaces and dashes do not matter), then the new password twice: at least 12 characters, at most 256 bytes.
  4. Five wrong codes make a new code, printed in the log again. A too-short or mismatched password keeps the code.
- Sign-in tries are limited to 10 failures per 15 minutes per client address and user name. Sessions last 14 days; the server stores only a SHA-256 of each session token, and the cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` over HTTPS. Changing the password signs out every other session.
- **Second step (optional):** Settings, Sign-in security. Turn on a code from an authenticator app (Aegis, 2FAS, Google Authenticator, 1Password, ...): scan the QR code or type the key, then enter the first code. You get 10 backup codes, shown once; each works once in place of a code. With the second step on, a right password opens a code page (5 minutes) and no session is made until the code is right; wrong codes count in the same limit as wrong passwords. Turning it off or making new backup codes needs the password and a code. The authenticator key is stored encrypted (AES-256-GCM) in `auth.json`; the key for that is `signin.key` next to it, made at first start (owner-only). Back up both together: without `signin.key` the authenticator key cannot be read, so log in with a backup code and set the second step up again, or run `reset-password`.
- **Single sign-on (optional, off by default):** set `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `OIDC_REDIRECT_URL` (and `OIDC_CLIENT_SECRET` for a confidential client) to offer "Log in with single sign-on" through a provider such as Authelia. Summary-Hub has one user, so single sign-on never makes users and never matches names: link it by hand on the Sign-in security page, from a password log-in, with the password and a current authenticator code (the second step must be on). The provider log-in still asks for Summary-Hub's own code unless `OIDC_PROVIDER_2FA` is `true` (only when the provider always asks for its own second factor). Without the three settings every `/auth/oidc/...` address answers 404.
- **Forgot the password:** run `summary-hub reset-password` (Docker: `docker exec summary-hub summary-hub reset-password`, or the container console). It clears the password, the second step, the backup codes and the single sign-on link, and ends every session. No restart: the server log shows a new setup code within a minute (the health check), or as soon as you open the web UI. Then do the first login again.
- **Tunnels and proxies:** a Cloudflare tunnel or reverse proxy on the same host makes internet traffic arrive from `127.0.0.1` or `172.17.x`. Requests that carry forwarding headers (`X-Forwarded-For`, `Cf-Connecting-IP`, ...) from an address that is not in `TRUSTED_PROXIES` are never treated as local, so the first login is refused through the tunnel. Set `TRUSTED_PROXIES` to the proxy's address when Summary-Hub is behind a tunnel or reverse proxy (AoN Sign-In S-RATE-4): 50 failed sign-ins in 15 minutes from one client address block that address for every user name, and with `TRUSTED_PROXIES` empty every visitor has the proxy's address, so 50 wrong tries by anyone lock everyone out for up to 15 minutes. List only a proxy that sends `X-Forwarded-For`. The tunnel must keep the public `Host` header (do not set cloudflared's "HTTP Host Header"), or every form returns 403.
- Forms from other sites are refused (`Sec-Fetch-Site` and `Origin` checks). Scripts that post to the web UI with a session cookie must send `Content-Type: application/json` or `X-AoN-Request: 1`. The `/mcp` endpoint takes only its bearer token and is not affected.
- **Upgrading from 0.5.x:** the old password still works. Log in once (old session cookies end); the password is then stored again as argon2id. Before upgrading, copy `auth.json` from the data folder (Unraid: `/mnt/user/appdata/summary-hub/auth.json`). After the first sign-in, 0.5.x can no longer read the password: it asks for a new setup code instead. To go back to 0.5.x, put the copy back.
- Notes are shown as escaped text, never as HTML. The web form takes links only, not server file paths. Uploads are limited to video, audio, book and link-list files.
- Skill approve from the web UI needs a skill library folder (`SUMMARY_HUB_SKILLS_DIR`). On Unraid that means mounting one at `/skills`. Without it, approve on Windows with `summary-hub skill approve <name> --to "D:\AI Skills"`.

## Unraid (Docker)

Image `allornothing/summary-hub` (linux/amd64 and linux/arm64). Template: `unraid/summary-hub.xml` (published to `aon082910/AoN-Unraid-Apps/Summary-Hub/`).
- Mounts: `/library` = `/mnt/user/AI/Summary-Hub/Finished`, `/processing` = `/mnt/user/AI/Summary-Hub/Processing`, `/config` = `/mnt/user/appdata/summary-hub`.
- Set the OmniRoute and AI-Hub keys in the template (masked). Endpoints default to the Pi's IP address, because `.local` names may not resolve inside containers.
- Runs as `PUID`/`PGID` 99:100 with `UMASK` 002, so notes stay editable over SMB. Only `/config` is chown'ed.
- Open `http://<server>:20170` from your LAN and enter the setup code from the container log (Docker, then Logs).
- Build arg `WITH_LOCAL_STT=1` adds faster-whisper (about +400 MB). It is not in the default image.

## Raspberry Pi (arm64)

Use `docker-compose.yml`. Put `OMNIROUTE_API_KEY` and `AIHUB_API_KEY` in a `.env` file next to it (never commit it), set the three host folders (the Pi can mount the Unraid share), then run `docker compose up -d` and read the setup code with `docker compose logs summary-hub`. Local whisper is not used on the Pi; the cloud speech tiers are.

## Development container

One container, image and volume for this project: `summary-hub-dev`, `summary-hub:dev`, `summary-hub-data` (rebuild the same tag and recreate the same container). Keys are passed by name only (`-e UC_OMNIROUTE_APIKEY -e UC_AI_HUB_PI_PASSWORD`) from `uc run`, never as values.
