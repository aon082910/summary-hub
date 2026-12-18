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
| `SUMMARY_HUB_SKILLS_DIR` | Skill library that `skill approve` copies into (Windows: `D:\AI Skills`) |
| `SUMMARY_HUB_AUTO_SKILLS` | `0` stops automatic skill drafts after a course summary |
| `SUMMARY_HUB_LOCAL_STT`, `SUMMARY_HUB_WHISPER_MODEL` | Offline speech-to-text switch and model size |
| `SUMMARY_HUB_DAILY_USD` | Daily spending cap |
| `SUMMARY_HUB_PORT`, `SUMMARY_HUB_WORKERS` | Web UI port (default 20170) and workers for `serve` (default 2) |
| `SUMMARY_HUB_START_PAUSED` | `1` starts `serve` with the workers paused |
| `SUMMARY_HUB_MAX_UPLOAD_MB` | Largest web upload (default 4096) |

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
summary-hub skill build --notes <note.md or folder> # draft a skill from any notes
summary-hub skill list                              # drafts waiting for review
summary-hub skill approve <name> --to "D:\AI Skills" # copy a reviewed draft into the skill library
summary-hub status                                  # recent items, courses, queue, spend today
summary-hub serve                                   # web UI on port 20170 plus the queue workers
summary-hub reset-password                          # forget the web password (new setup code on next start)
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

### Skills

`skill build` writes a draft to `Finished/skills/_drafts/<name>/`. A second model checks every step against the notes and drops steps the notes do not support (`_build.json` lists them). Nothing reaches the skill library until you read the draft and run `skill approve <name>`, which copies it with a `_source.json` and adds a line under `## summary-hub` in the library's `INDEX.md`. `--replace` overwrites only skills Summary-Hub made.

### Offline speech to text

`pip install -e ".[local]"` adds faster-whisper (the small model, about 500 MB, downloads once into `HF_HOME`). It runs only when every cloud speech model fails. Set `SUMMARY_HUB_LOCAL_STT=0` to turn it off, or `SUMMARY_HUB_WHISPER_MODEL` to pick another size.

### Facebook Saved list

1. On Facebook, go to Settings, then Download your information.
2. Choose JSON and select "Saved items and collections".
3. Download the zip and run `summary-hub import-facebook <zip> --dry-run`, then again with `--run`.

Public reels and page videos work without a login. Group posts and private videos need a Facebook `cookies.txt` (`SUMMARY_HUB_COOKIES`). Export it yourself with a cookies.txt browser extension and keep it outside the repo.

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
- One user, `aon0829`. There is no password at first. The first login asks for the setup code printed in the log at start, works only from a LAN or localhost address, and sets the password (at least 10 characters). Five wrong tries lock that address for 5 minutes.
- Forgot the password: run `summary-hub reset-password` (Docker: in the container console), then restart. A new setup code is printed.
- Notes are shown as escaped text, never as HTML. The web form takes links only, not server file paths. Uploads are limited to video, audio, book and link-list files.
- Skill approve from the web UI needs a skill library folder (`SUMMARY_HUB_SKILLS_DIR`). On Unraid that means mounting one at `/skills`. Without it, approve on Windows with `summary-hub skill approve <name> --to "D:\AI Skills"`.

## Unraid (Docker)

Image `allornothing/summary-hub` (linux/amd64 and linux/arm64). Template: `unraid/summary-hub.xml` (published to `aon082910/AoN-Unraid-Apps/Summary-Hub/`).
- Mounts: `/library` = `/mnt/user/AI/Summary-Hub/Finished`, `/processing` = `/mnt/user/AI/Summary-Hub/Processing`, `/config` = `/mnt/user/appdata/summary-hub`.
- Set the OmniRoute and AI-Hub keys in the template (masked). Endpoints default to the Pi's IP address, because `.local` names may not resolve inside containers.
- Runs as `PUID`/`PGID` 99:100 with `UMASK` 002, so notes stay editable over SMB. Only `/config` is chown'ed.
- Open `http://<server>:20170` and enter the setup code from the container log.
- Build arg `WITH_LOCAL_STT=1` adds faster-whisper (about +400 MB). It is not in the default image.

## Raspberry Pi (arm64)

Use `docker-compose.yml`. Put `OMNIROUTE_API_KEY` and `AIHUB_API_KEY` in a `.env` file next to it (never commit it), set the three host folders (the Pi can mount the Unraid share), then run `docker compose up -d` and read the setup code with `docker compose logs summary-hub`. Local whisper is not used on the Pi; the cloud speech tiers are.

## Development container

One container, image and volume for this project: `summary-hub-dev`, `summary-hub:dev`, `summary-hub-data` (rebuild the same tag and recreate the same container). Keys are passed by name only (`-e UC_OMNIROUTE_APIKEY -e UC_AI_HUB_PI_PASSWORD`) from `uc run`, never as values.
