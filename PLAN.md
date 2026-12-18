# Summary-Hub plan (draft 1, 2026-12-17)

Status: plan approved 2026-12-17, all ideas approved. P1 built and tested (see section 14).

## 1. What it does

Summary-Hub turns videos, courses and books into Markdown notes and Claude skills, and files them in a folder library.

- Inputs: Facebook videos and reels, YouTube and other yt-dlp sites, downloaded video files, downloaded courses (folders of lessons), books (EPUB, PDF, DOCX).
- It watches the video (pictures and on-screen text) and listens to the audio (speech). It does not rely on the title or description only.
- Outputs:
  - one Markdown note per video, lesson or chapter;
  - a summary note per course or book;
  - a Claude skill (`SKILL.md`) when the content teaches a method or workflow;
  - topic index notes that link related notes.
- AI comes only from OmniRoute and AI-Hub (Joseph's gateways). No other AI account is needed.

## 2. Decisions so far (Joseph, 2026-12-17)

| Question | Answer |
|---|---|
| Section and folder | AoN-Unraid-Apps, `D:\AI Projects\AoN-Unraid-Apps\Summary-Hub` |
| Facebook source | All of these: saved on Facebook, already downloaded files, and pasted link lists |
| Budget | Up to about $10 a month. Free tiers first, DeepSeek pay-as-you-go for writing, with a spend cap |
| Where it runs | Unraid container, which runs batches all day. The library goes on a NAS share. Windows and Pi builds are also made |
| NAS folders | `/mnt/user/AI/Summary-Hub/Processing` (inbox and work area) and `/mnt/user/AI/Summary-Hub/Finished` (the library). From Windows: `\\aon-server.local\AI\Summary-Hub\...` |
| OmniRoute combos | Yes. `summary-video`, `summary-text` and `summary-skill` were created on 2026-12-17 |
| Downloaded media | Delete only after Joseph approves (`summary-hub cleanup`, later a button in the UI) |
| Ideas (section 11) | All approved |

## 3. Model tests (2026-12-17, through OmniRoute on the Pi)

Test clip: a 3-second video with the spoken words "the secret word is pineapple" and the text "SLIDE 7 BLUE TRIANGLE" on screen.

| Model | Job | Result |
|---|---|---|
| `gemini/gemini-3.1-flash-lite` | Watch video (video sent inline) | OK in 2.5 s. Read the on-screen text and heard the spoken word |
| `gemini/gemini-3.8-flash` | Watch video | Correct, but took 98–110 s. Too slow for the default |
| `gemini/gemini-3.8-flash` | Listen to audio (`input_audio`) | Correct, but took 164 s |
| `cohere/cohere-transcribe-03-2026` | Speech to text (`/v1/audio/transcriptions`) | OK in 1.0 s, exact text. The `language` field is required |
| `mistral/voxtral-mini-transcribe-3`, `voxtral-small` | Speech to text | 429 rate limit (free tier) |
| `nvidia/openai/whisper-large-v3` | Speech to text | 404 model_not_found |
| `openrouter/openai/whisper-*` | Speech to text | 402: needs a $0.50 balance |
| `gemini/gemini-3.5-transcribe-live` path | Speech to text | 500: OmniRoute needs ffmpeg in its container |
| `deepseek/deepseek-flash` | Write a SKILL.md | OK in 2.6 s, clean frontmatter |
| `deepseek/deepseek-v4-pro` | Write a SKILL.md | OK in 4.9 s |
| `gemini/gemini-4-argon` | Write | 404: no longer offered. Google names `gemini-4-carbon` as the replacement |
| AI-Hub (`aon-pi.local:20140`) | All | Text and embeddings only. No audio or video models. Free text models: `auto:fast`, `auto:smart`, OVH DeepSeek V4.1 Flash, gpt-oss-120b, `bge-m3` embeddings |

Two more checks:
- **Cache:** two different clips with the same prompt gave different answers. OmniRoute's response cache did not mix them up. Each request will still carry a file hash so the prompts are always different.
- **Size limit:** a 19.6 MB, 4-minute clip was rejected before it was sent. OmniRoute counts base64 characters as tokens: 5.9 M estimated tokens against a 1 M limit. Inline video therefore works only for short clips of about 2–3 MB. Longer videos use the long-video path (section 4.2).
- Gemini answers to short questions need `max_tokens` of 300 or more. With 50 the answer came back empty or cut off, because thinking tokens use up the budget.

## 4. How it works

### 4.1 Short videos (reels, shorts, under about 3 minutes)

1. Get the file: yt-dlp downloads it, or the app uses the downloaded file.
2. Make it small: ffmpeg re-encodes it to 360p at a low bitrate, so it fits the inline limit.
3. Watch: `gemini-3.1-flash-lite` gets the video and a fixed prompt. It returns JSON with the transcript, on-screen text, visual steps, key points and topic tags.
4. Write: DeepSeek turns that JSON into the Markdown note.
5. File: the app places the note in its folder and updates the topic index.

### 4.2 Long videos, course lessons

1. Captions first: if yt-dlp finds subtitles (`--write-subs --write-auto-subs`), the app uses them and skips speech to text.
2. Audio: ffmpeg cuts the audio into 10-minute mono 16 kHz chunks. Cohere transcribes each chunk. Mistral Voxtral is the backup. A local faster-whisper is the last, free backup (CPU on Unraid, slow but has no limits).
3. Pictures: ffmpeg scene detection picks keyframes, at most 1 every 20 s and 60 per lesson. Flash-lite reads them in batches (slides, code, diagrams, on-screen text).
4. Merge: the transcript and the frame notes are lined up by time.
5. Write: DeepSeek Flash writes the lesson note. DeepSeek V4 Pro writes the course summary and the skill.

### 4.3 Books

1. Convert: EPUB, PDF and DOCX are turned into text, split by chapter. (Built in P4 without MarkItDown: MarkItDown returns one flat text with no chapter boundaries. EPUB and DOCX are read with the standard library, PDF with pypdf, which is pure Python and installs the same way on Windows, Unraid and the Pi.)
2. Summarize: DeepSeek Flash writes one note per chapter.
3. Synthesize: DeepSeek V4 Pro writes the book summary and, when the book teaches a method, a skill.

### 4.4 Skill builder

- The app writes a skill only when the content teaches a repeatable method. Stories, news and jokes get a note only.
- Skill format matches `D:\AI Skills`: a `SKILL.md` with `name` and `description` frontmatter, numbered steps, gotchas, and a `references/` folder linking back to the source notes.
- A checker validates the frontmatter and length, and that every step comes from the source. Unsupported steps are flagged "not in source".
- Skills land in `library/skills/_review/` first. Joseph approves a skill in the web UI. Only then is it copied to `D:\AI Skills\<slug>\` and added to `INDEX.md`, through Skill Harvester rules.

## 5. Model set

Stored in `src/summary_hub/defaults/models.yaml` (a `models.yaml` in `$SUMMARY_HUB_CONFIG` overrides it). Every tier has a fallback list, and Summary-Hub moves down the list on 429, 5xx or timeout.

| Tier | 1st (best pick) | Fallbacks | Why |
|---|---|---|---|
| `video` (watch short clips) | `gemini/gemini-3.1-flash-lite` | `gemini/gemini-3.8-flash` (slow), then the long-video path | Only tested model that is fast and reads both picture and sound |
| `stt` (speech to text) | `cohere/cohere-transcribe-03-2026` | `mistral/voxtral-mini-transcribe-3`, local faster-whisper | Fast and exact in the test |
| `vision` (keyframes) | `gemini/gemini-3.1-flash-lite` | `nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b` (not tested yet) | Same model, frames as images |
| `writer` (notes) | `deepseek/deepseek-flash` | AI-Hub `auto:smart`, `gemini/gemini-3.1-flash-lite` | Cheap, fast, clean Markdown |
| `skill` (skills, course and book summaries) | `deepseek/deepseek-v4-pro` | `deepseek/deepseek-flash` | Best writing model in the allowed set |
| `tagger` (topics, folder choice) | AI-Hub `auto:fast` | `deepseek/deepseek-flash` | Free, and the jobs are small |
| `embed` (search, duplicate check) | AI-Hub `ovh/bge-m3` | `cohere/embed-v4.0` | Free |

Best overall: **Gemini 3.1 Flash-Lite watches and DeepSeek V4 Pro writes the skills.**

Not used, on purpose:
- `opencode-go/*`, GLM and Kimi coding plans: their terms allow use only inside coding tools (see the OmniRoute model picks note).
- `dva/*` and `cxa/*` (Claude and GPT tiers): not checked for app use. Never route the Claude subscription through this app.
- OpenRouter audio models: they need a paid balance.

Cost estimate (not measured): DeepSeek Flash about $0.001–0.003 per short-video note. One 40-lesson course comes to about $0.30–0.80 with V4 Pro for the summary and skill. Gemini and Cohere stay on free tiers. Set a monthly spend cap in the DeepSeek console. Summary-Hub also keeps its own daily token budget and stops a batch when the budget is used up.

Privacy: Gemini free-tier prompts may be used for training, and DeepSeek is China-based. Do not send private or customer videos. A per-source "private" flag sends that source to AI-Hub models only.

OmniRoute combos (optional, created only with Joseph's OK): `summary-video`, `summary-text` and `summary-skill`, matching the tiers above. Then the fallback order can be changed in the dashboard without a redeploy.

## 6. Getting the videos

| Source | How |
|---|---|
| One link | Paste it in the web UI or run `summary-hub add <url>` |
| Link list | Paste many links, or upload a `.txt` or `.csv` file |
| Facebook Saved | yt-dlp has no extractor for Saved lists. Use Facebook "Download your information" (JSON) with "Saved items and collections": Summary-Hub reads that file and queues every video link. A Claude in Chrome helper that scrolls the Saved page and exports the links is a later option |
| Facebook videos and reels | yt-dlp `facebook` and `facebook:reel` extractors. Private or friends-only videos need Facebook cookies |
| YouTube | Single videos, playlists and channels (with a "newer than" date) |
| Downloaded files | A watched NAS folder, `/inbox`: drop files or whole folders in and they are queued |
| Courses | Drop the course folder into `/inbox/courses/<Course Name>/`. The folder order (modules, lessons) is kept |
| Books | `/inbox/books/` |

Cookies are a login secret. On Windows use yt-dlp `--cookies-from-browser`. On Unraid Joseph exports a `cookies.txt` and puts it in the appdata folder himself. It is never stored in the repo, in chat or in config.

Already-done items are skipped by URL and file hash, so re-adding a list is safe.

## 7. Library folders (NAS share)

```
library/
  videos/
    <Topic>/<Subtopic>/
      2026-12-17 How to fold a fitted sheet (facebook).md
  courses/
    <Course Name>/
      _course-summary.md
      01 <Module>/01 <Lesson>.md
  books/
    <Author>/<Title>/
      _book-summary.md
      chapters/01 <Chapter>.md
  skills/
    _review/<slug>/SKILL.md      waiting for approval
    <slug>/SKILL.md              approved
  topics/<Topic>.md              index pages, made by the app
  _media/                        keyframes used in notes (optional, can be turned off)
  _catalog.sqlite                every item, status, hashes, models used, cost
```

- Topic folders come from a fixed starter list (for example Cooking, Home Repair, 3D Printing, Business, Marketing, AI and Coding, Health and Fitness, Money, Minecraft, Funny, Other). New topics are suggested in the UI, not created on their own.
- Each note has YAML frontmatter: title, source URL, platform, creator, date, duration, topics, tags, the models used, and a confidence score. The library opens as an Obsidian vault as-is.

Note template:

```markdown
---
title: ...
source: https://...
platform: facebook
creator: ...
duration: 00:01:12
topics: [Home Repair]
tags: [drywall, patch]
summary_model: deepseek/deepseek-flash
watched_with: gemini/gemini-3.1-flash-lite
---
# Title
**TL;DR:** one or two lines.
## Key points
## Steps (if it shows how to do something)
## What is shown on screen
## Quotes worth keeping (short)
## Transcript (collapsed)
```

## 8. Program

- Language: **Python 3.13**. It fits this job best: yt-dlp is a Python library, and PySceneDetect, faster-whisper, MarkItDown and EbookLib are Python too. The pipeline mostly calls ffmpeg and HTTP APIs, so Python's speed is not a limit.
- Parts:
  - `summary_hub/` package with these modules: `sources` (yt-dlp, inbox, Facebook export, link lists), `media` (ffmpeg, scenes), `ai` (OmniRoute and AI-Hub client with tiers), `pipeline` (short, long, book), `writer` (notes, skills, indexes), `library` (folders, catalog);
  - a SQLite job queue with retries;
  - a FastAPI web UI (queue, library browser, skill review, settings);
  - a CLI (`summary-hub add | run | status | reprocess`).
- Web UI port: 20170 (check that it is free on Unraid first).
- Login: user `aon0829` with no password set. On the first login Joseph chooses the password. Only LAN addresses can claim the first login, and a one-time setup code printed in the container log is also required. API keys (OmniRoute, AI-Hub) come from env vars or Docker secrets. They are never stored in the repo.
- Later: an MCP server (`summary-hub-mcp`) so Claude can search the library and pull a note or skill into a session.

## 9. Platforms

| Platform | How it is installed | How it is run |
|---|---|---|
| Unraid (main) | Docker image `allornothing/summary-hub` (amd64 and arm64) and an Unraid template in `aon082910/AoN-Unraid-Apps`. Mounts: `/library` (NAS share), `/inbox`, `/config` (appdata) | It runs as a container all the time. Batches run on a schedule (for example at night) |
| Windows | `uv tool install` from the repo, or a zipped build with ffmpeg and yt-dlp under `D:\AI Tools\Summary-Hub\`. Cookies come from the browser | `summary-hub serve` or the CLI. The library path can be `\\aon-server.local\<share>\library` |
| Raspberry Pi 5 | The same Docker image (arm64) with compose | Like Unraid. No local whisper (too slow). It uses the cloud STT tiers |

Development: one container `summary-hub-dev`, image `summary-hub:dev`, volume `summary-hub-data`, compose project `summary-hub`. Rebuild in place and never add new tags or volumes per change. Remove them when the work is done.

## 10. Phases

1. **P1: one video end to end (CLI).** Covers a URL or a file, the short path, the writer and the folder library. Tests use the probe clips, and a real FB reel and a YouTube video.
2. **P2: batches and sources.** Link lists, the inbox watcher, the Facebook export parser, YouTube playlists, duplicate skipping, retries, the daily budget.
3. **P3: long videos and courses.** Captions first, chunked STT, keyframes, course summary, skill builder with checker.
4. **P4: books.**
5. **P5: web UI, login, Docker image, Unraid template, Windows and Pi builds.**
6. **P6: extras** (section 11), chosen by Joseph.

## 11. Ideas

1. **Skill factory from courses.** Each course becomes one skill, with one reference file per module, so Claude can use what the course teaches.
2. **Facebook Saved clean-up.** Process the whole Saved list, then show "kept as note", "duplicate" and "nothing useful", so the Saved list can be emptied.
3. **Ask the library.** Search and chat over every note (embeddings from AI-Hub). Example: "what did that reel say about drywall patches?"
4. **MCP server for Claude.** `search_notes`, `get_note`, `get_skill`. Every Claude session can then use the library without copying files.
5. **Merge similar videos.** Ten reels on the same trick become one "best version" note that links all ten.
6. **Recipes and how-tos as checklists.** Cooking reels become recipe cards with ingredients and steps. Repair videos become checklists with a tools list.
7. **Channel watch.** Follow chosen YouTube channels or playlists. New uploads are summarized every night, with a morning digest note.
8. **Business ideas file.** Notes tagged business, marketing or Etsy feed one running "ideas" note for AllorNothingHQ.
9. **Course progress view.** See which lessons are done. Rerun one lesson with a better model.
10. **Flashcards and quizzes.** Make Anki-style cards from course and book notes.
11. **Obsidian sync.** Copy approved notes into a vault folder.
12. **Quality check pass.** A second model checks each skill against its source notes and flags made-up steps before Joseph reviews it.
13. **Clip finder.** Keep timestamps in notes, so a link opens the video at the right moment.
14. **SOP-Hub and Build-Hub links.** Send a how-to note to SOP-Hub as a draft SOP.

## 12. Open questions

- Cohere's free trial key has a monthly call limit (not checked). Long courses may need the local whisper backup or a paid Cohere tier.
- Facebook private and friends-only videos and group posts: not tested. yt-dlp could not parse two public group posts without a login ("Cannot parse data"), so group and Saved items will likely need a `cookies.txt`.

## 13. Copyright

Notes and skills from purchased courses and books are for Joseph's own use. Do not publish or sell them. Quotes in notes stay short.

## 14. Progress log

### P1 (2026-12-17): done
- Python package `summary_hub`: `config`, `ai` (tier fallback, SSE streaming, JSON repair), `media` (ffmpeg shrink and audio chunks), `sources` (yt-dlp with captions, local files), `pipeline`, `library` (note rendering, topic folders, SQLite catalog), `cli` (`add`, `status`, `cleanup`, `check`).
- Tiers use the OmniRoute combos first. AI-Hub `auto:smart` is the text fallback.
- 17 unit tests pass (`pytest`). They cover fallback order, bad JSON, the SSE stream, Cohere's field order, the note layout, the catalog, ffmpeg shrinking and a full mocked run.
- Live run: 3 YouTube videos went to the NAS `Finished` folder in 510 s.
  - 55 s video: watched by Gemini Flash-Lite.
  - 3:10 video: watched by Gemini Flash-Lite.
  - 5:29 video: captions, no speech to text needed.
  - DeepSeek Flash wrote all three notes, which are good quality.
- Lessons:
  - Gemini through OmniRoute sends long answers slowly (about 12 tokens/s), so non-streamed calls timed out at 120 s. Fixed by streaming.
  - Interrupted runs left rows "queued". The next run now marks them failed.
  - Subtopic names differed ("Drywall" against "Drywall Patching"). The writer now gets the existing folders and reuses them.
- Facebook: a public reel from a page (Tasty) worked with no cookies. It took 29 s and gave a good recipe note. Two group-post links failed in yt-dlp without a login.
- Also in P1: `cleanup` removes the whole `item-N` work folder after approval. The resolved model behind a combo is checked against the blocklist at runtime. Notes keep the URL as it was given.
- Not done in P1: local whisper, keyframes (P3), daily budget stop (P2). The `summary-skill` combo has not run yet.
- The runtime blocklist only sees the bare model name that OmniRoute returns (for example `deepseek-flash`), not the provider. Combo changes still need care.

### P2 to-do (from P1 lessons)
- When captions exist, send them to Gemini and ask only for visuals and on-screen text. Writing out the full transcript is most of the ~170 s per video, because Gemini through OmniRoute is slow (about 12 tokens/s).
- Facebook group posts and the Saved list: cookies.txt support on Unraid. Test with Joseph's own export.
- Run items in parallel (2–3 workers), since most of the time is spent waiting on the model.

### P2 (2026-12-17): done
- Queue in the catalog (`queued`, `running`, `done`, `skipped`, `failed`) with atomic claim, 2–3 worker threads, and retries (3 tries, waiting 10 and then 20 minutes). Killed runs go back to the queue.
- Daily budget: each item's cost comes from token usage and the `prices` table in `models.yaml`. The run pauses when today's spend (UTC) reaches `daily_usd_max` ($0.50). The DeepSeek V4 Pro price is not checked yet (assumed 4x Flash).
- Sources:
  - link lists (text or CSV);
  - YouTube playlists and channels (`--limit`, `--since`);
  - Facebook "Download your information" export (zip, folder, JSON or HTML; saved items only; mojibake fixed; tracking parameters removed);
  - the Processing inbox (media files and link lists; `--inbox-once` or `--watch`, which waits until the file size stops changing).
- Speed fix: when captions exist, Gemini gets them and returns only visuals and on-screen text.
- Fixes found in testing:
  - Two workers wrote the same note name at once. Notes are now created with exclusive create.
  - yt-dlp wrote errors to stderr, which the `uc run` wrapper treated as fatal. All output now goes to stdout.
  - A YouTube subtitle 429 failed the whole download. The download now retries without captions.
  - YouTube 403 is now retried.
- 35 unit tests pass.
- Live run with 3 workers:
  - inputs: 3 This Old House shorts from the channel, 1 Facebook reel from a link list in Processing, 1 local clip, and 1 copy of an already-done file;
  - result: 4 done, 1 skipped as a duplicate, 1 failed (YouTube 403, before the retry rule);
  - time: 47 s in total (P1 took 510 s for 3 videos);
  - cost: about $0.0013 per note, so a 1,000-reel Saved list is about $1.30.

### P2 open items
- Test `import-facebook` with Joseph's real export.
- Facebook cookies for group posts: not tested.
- The runtime blocklist only sees bare model names.
- P3 was next (done below).

### P3 (2026-12-17): done
- Long videos (over 5 minutes, or when the watch fails):
  - captions, or Cohere speech to text in 10-minute chunks;
  - still frames where the picture changes (ffmpeg scene detection, at least 1 per 2 minutes, 60 at most), read 8 at a time by the vision tier;
  - transcripts over about 30,000 characters are summarized in sections, and the note gets a Chapters list.
- Courses:
  - `course add <folder>` or a folder dropped in `Processing/courses/`;
  - lessons in natural order; media, `.md`, `.txt` and `.html` lessons; `.srt`/`.vtt` next to a video are its captions;
  - notes mirror the course folders under `Finished/courses/<Course>/`;
  - `_Course Summary.md` is written once every lesson is finished.
- Skills:
  - `skill build --course` or `--notes`;
  - a second model checks every step, warning and "when not to use" line against the notes and drops lines the notes do not support;
  - the draft goes to `Finished/skills/_drafts/<name>/`;
  - `skill approve` copies it into the skill library with `_source.json` and an `INDEX.md` line under `## summary-hub`;
  - a course whose summary says it teaches a method gets a draft automatically.
- Offline speech to text: faster-whisper small int8 (extra `[local]`), used only when every cloud model fails. The audio is read straight from the WAV, because the installed PyAV version rejects faster-whisper's open() arguments. A 30 s clip took about 4 s on this PC. ctranslate2 has arm64 wheels, so the Pi can use it too.
- 46 unit tests pass.
- Live test: a 3-lesson course built from earlier downloads (`Processing/courses/Test Course - Drywall Repair Basics`), 3 workers:
  - 3 lessons in 2.5 minutes; the 5:29 lesson went through Cohere plus still frames in 31 s;
  - course summary and skill draft written; course cost $0.0121 and skill draft $0.0036–0.037.
- Fix found in testing: the first draft had "when not to use" cases (asbestos, lead paint) that were not in the sources. The check then covered steps only. It now covers every line.

### P3 open items
- Joseph reviews the test skill drafts. Nothing is approved yet; approval is his step.
- Skill library INDEX.md is regenerated by Skill Harvester. Check that it keeps the `## summary-hub` section, or add Summary-Hub skills to the Harvester's index source.
- Next: P4 (books: EPUB/PDF chapters, book summary, skills from books).

### P4 (2026-12-18): done
- New `books.py`:
  - EPUB is read with the standard library: OPF spine plus nav or NCX table of contents. A file that holds several chapters is cut at the TOC anchors. DRM is refused; font obfuscation alone is allowed.
  - PDF uses pypdf: chapters come from the outline, else from "Chapter N" pages, else 20-page blocks. Password-protected and scanned PDFs are refused.
  - DOCX is read with the standard library and split at Heading 1 (or Heading 2).
  - MD is split at `#` headings and TXT at "Chapter N" lines.
- Front and back matter is skipped (cover, copyright, contents, index, notes, Gutenberg license and similar). Pieces under 1,500 characters are merged into the next chapter. Chapters over 120k characters are split. "CHAPTER IV" gets its heading added as a name.
- Books share the `courses` table (`kind='book'`, `lib_rel`, `author`, `title`, `file_hash`; migrated on open). Each chapter is written to `Processing/_work/book-<hash>/` and queued like a lesson. Those files are removed once every chapter is done.
- Chapter notes:
  - Written with the new CHAPTER prompt.
  - Long chapters are summarized part by part with `analyze_text`, so nothing is cut off. Course text lessons now use this too, instead of `[:60000]`.
  - Notes never hold the book text, and the front matter has book, author, chapter and pages.
- Each book gets `_Book Summary.md` (COURSE prompt with kind/unit). An auto skill draft is made as for courses. A book that was already added is skipped by its file hash, even if renamed.
- Other changes:
  - Inbox: EPUB/PDF/DOCX anywhere in Processing, plus MD/TXT in `books/`, are added as books.
  - CLI: `book add|chapters|list|summarize`, and `skill build --book`.
  - `course_lessons` now uses natural order (fixes a P3 bug where lesson 10 sorted before lesson 2).
- Skill check fix:
  - Lines are now checked in batches of 12 with max_tokens 4000, and each batch gets one retry.
  - Lines still unchecked go in `_build.json` "unchecked", and `skill approve` refuses the draft.
  - This came up in the live run: both models returned bad JSON for one long check, and the old code silently kept all steps.
- Notes no longer show placeholder answers such as `False` or "none" in lists. Book notes use the heading "Worth keeping" instead of "What is shown on screen".
- Tests: 61 passing (15 new in `tests/test_p4.py`).
- Live test: "Carpentry for Boys" (J. S. Zerbe, public-domain Gutenberg EPUB, 185 KB) from `Processing/books`, 3 workers.
  - 25 chapters done, 0 failed, about 10.5 minutes including the summary and the auto skill draft.
  - Chapter notes are good.
  - Ads at the start and end of the Gutenberg file ("How-to-do-it Books", "Campfire and Trail Series") became notes too. There is no general way to tell ads from chapters.

### P4 open items
- OCR for scanned PDFs (render pages and send them to the vision tier) is not built.
- PDF test with a real bookmarked PDF, and DOCX with a real Word book: only unit-tested so far.
- The first chapter notes of the live book were written before the "False" fix. Re-run with `book add --force` if wanted.
- Next: P5 (web UI, Docker image `allornothing/summary-hub`, Unraid template, Pi and Windows builds).
- Skill check on `carpentry-for-boys-method`: the rebuild still had 12 unchecked lines (bad JSON, then empty answers from the fallbacks), so approve blocks it. The rebuild also reported $0.0000; cost tracking for the skill tier is not checked.

### P5 (2026-12-18): done locally, not published
- `web.py` (FastAPI + Jinja2, autoescape on), run with `summary-hub serve` (port 20170). The same process runs the queue workers (`runner.run(watch=True, stop=...)`).
  - Pages: Queue (pause/resume, retry), Add (links only, playlists, upload), Library (notes shown as escaped text, path traversal refused), Skills (review, approve only when the check passed and a skill library is set), Cleanup (tick and delete, only `_work/item-*`), Settings (change password).
  - Security: CSRF Origin check, SameSite=Strict HttpOnly cookie, CSP and frame headers, `X-Forwarded-For` never trusted.
- `auth.py`:
  - User `aon0829`. The first login needs a LAN/loopback client, the setup code printed in the log, and a new password of 10+ characters.
  - scrypt hash and session secret in `<data>/auth.json`. A password change or reset ends old sessions.
  - Five wrong tries lock that address for 5 minutes. `summary-hub reset-password` starts the first login again.
- Docker:
  - `Dockerfile`: python:3.13-slim, ffmpeg, tini, gosu. Runs as PUID/PGID (99:100) with UMASK; only `/config` is chown'ed. `WITH_LOCAL_STT` build arg; healthcheck on `/healthz`.
  - `docker-compose.yml` for the Pi.
  - `unraid/summary-hub.xml`: keys masked, endpoints default to the Pi IP, optional `/skills` mount.
- Tests: 73 passing (12 new web and auth tests), also inside the container with ffmpeg.
- Checked in the dev container (`summary-hub-dev`, `summary-hub:dev`, volume `summary-hub-data`):
  - Setup code in the log; wrong code refused; first login, queue page and add page all worked.
  - A YouTube video was done inside the container (no JS runtime needed; the subtitle 429 is handled), and an inbox file was done.
  - `.local` names resolve under Docker Desktop.
  - The throwaway test password was reset afterwards.
- arm64 image builds with buildx (QEMU).

### P5 open items
- Published 2026-12-18 with Joseph's OK:
  - GitHub repo `aon082910/summary-hub` (public, MIT, tag `v0.1.0`);
  - Docker Hub `allornothing/summary-hub:latest` and `:0.1.0` (amd64 and arm64);
  - template, icon and README row in `aon082910/AoN-Unraid-Apps/Summary-Hub/`.
- No CI yet. Image pushes are done by hand with `docker buildx build --platform linux/amd64,linux/arm64 --push`.
- Not tested on real Unraid: PUID 99 file ownership on the share, and `.local` resolution (the template uses the IP).
- Dev container, image and volume stay until the project ends (P6).

### P6 (started 2026-12-18): Joseph chose all four groups, in this order
1. Use the library: MCP server, Ask the library, Obsidian sync. **Done 2026-12-18.**
2. Better notes: recipe cards and repair checklists, merge similar reels, clip timestamps, flashcards.
3. Automation: channel watch with a morning digest, Facebook Saved clean-up report, business-ideas note.
4. Courses and links: course progress page with rerun, skill factory with module reference files, send a how-to to SOP-Hub.

### P6 group 1 (2026-12-18): done, not committed
- `search.py`: the index is `<data>/search.db`.
  - Notes are cut at `##` headings into parts of about 1400 characters. Each part goes into FTS5 (porter stemming) and gets a float32 vector from the `embed` tier.
  - Search merges keyword and meaning ranks (reciprocal rank fusion) and shows the best part per note. Question words are dropped from the keyword query.
  - The index keeps the model that made it (`meta.embed_model`); vectors are never mixed; `index --rebuild-vectors` starts over.
  - `ask()` sends the best 8 parts (at most 2 per note) to the writer tier and asks for [n] citations. The cost goes to the new `spend` table, which counts toward the daily cap. With no match there is no AI call.
- `ai.embed()`. The `embed` tier is now Mistral embed (OmniRoute) first, then bge-m3 (AI-Hub). bge-m3 answered once in the probe but gave 429 twice after that, and the Cohere embed model rejects OpenAI-style input.
- `mcp_server.py` (`summary-hub mcp`, stdio, mcp 2.3 `MCPServer`, optional extra `[mcp]`), read-only tools:
  - `search_notes` and `get_note` (the transcript is left out by default);
  - `browse`;
  - `list_skills` and `get_skill` (drafts and review copies in the library, approved copies in the skill library).
  - It works with no API key (keyword search only). That matters because `uc run` buffers output and cannot wrap a stdio server.
- `obsidian.py` plus the `obsidian_include` and `obsidian_sync` tables:
  - You choose notes or folders; they are copied to `SUMMARY_HUB_OBSIDIAN_DIR/<same path>`.
  - Nothing is ever deleted. Vault edits are kept, and vault deletions are respected (`recopy` undoes that). A same-name file that Summary-Hub did not write is left alone.
- Web: Search page with an Ask button, a "Copy to Obsidian" button on notes and folders (only when the vault folder is set), and an indexer thread in `serve` (every `SUMMARY_HUB_INDEX_EVERY`, default 300 s). `back()` now handles URLs that already have a query.
- CLI: `index`, `search`, `ask`, `mcp`, `obsidian add|remove|list|sync|recopy`. numpy added to the dependencies.
- Tests: 82 pass (9 new).
- Live run on the NAS library:
  - 41 notes and 238 parts embedded;
  - keyword and meaning search both found the right notes;
  - `ask` gave a correct answer with 8 cited sources for $0.0009;
  - the MCP stdio client test passed all 5 tools;
  - the dev container indexes in the background with numpy.

### P6 group 1 open items
- Joseph's choices: the vault folder for Obsidian sync, and whether to register `summary-hub mcp` in Claude's `.mcp.json`.
- The MCP server has no meaning search on Windows unless a key is in its environment. Possible later step: an HTTP `/mcp` endpoint on the server, with a token.

### P6 group 2: "Better notes" (plan, 2026-12-18)
Order of work: 1 recipe/repair cards, 2 clip timestamps, 3 merge similar videos, 4 flashcards, then tests, a live check on the NAS library and docs.

1. **Recipe cards and repair checklists.** The writer prompt gets `note_type` (`recipe`, `howto` or `other`), `ingredients` (with amounts), `tools_materials` and `checklist`. `render_note` adds `## Ingredients` and `## Method` (recipe) or `## Tools and materials` and `## Checklist` with `- [ ]` items (how-to); the old sections stay. Frontmatter gets `note_type` (and `note_version: 2`). Existing sections are never dropped.
2. **Clip timestamps.** `sources` keeps timed captions (`cues`); the writer sees `[MM:SS]` markers and may start a step, key point or chapter with `[MM:SS]` (never invented). `render_note` turns them into links: YouTube `&t=Ns`, Vimeo `#t=Ns`, Facebook watch/video `?t=Ns`; other sites and local files show the time as plain code. Long videos with captions get real section start times.
3. **Merge similar videos** (`merge.py`, table `merge_proposals`). Note vectors = mean of the note's part vectors from the search index; groups = cosine at or above a threshold (default 0.86), checked against the group centre. `merge scan` stores proposals; nothing is written until the user confirms (`merge apply <id>`, `merge review`, or the web page). The merge call writes one "best version" note in `merged/<Topic>/` with a Sources list (wikilinks and URLs) and `merged_from` in the frontmatter. Originals are never touched or deleted. Cost goes to `Catalog.add_spend("merge")`, and the call is refused when the daily cap is reached.
4. **Flashcards** (`flashcards.py`, table `flashcards`). From course and book notes (a course or book name, or a library folder or note): the writer makes 3-8 Q/A cards per note, cached by note hash (`--force` redoes). Exports: Anki TSV and CSV, and an Obsidian Markdown file (`Q::A` lines for the Spaced Repetition plugin, tagged `#flashcards`), in `<library>/flashcards/<name>/`. Cost goes to `add_spend("flashcards")`, with a stop at the daily cap.
5. **Upgrade old notes** (`summary-hub upgrade [paths]`). Default is a dry run; `--apply` rewrites. One writer call per note adds the new sections (and re-times steps when timed captions can be fetched with `--times`). Notes already at `note_version: 2` are skipped unless `--force`. Notes the user edited (file newer than `processed` by more than 2 minutes) are never changed. A copy of the old note goes to `<data>/note-backups/`.
Web: pages `/merge` and `/flashcards`. Tests in `tests/test_p6_notes.py`.

### P6 group 2 (2026-12-18): done, not committed
Built as planned above. New modules: `merge.py`, `flashcards.py`, `upgrade.py`; changes in `library.py` (`render_note`, `time_url`, `split_sections`, tables `merge_proposals` and `flashcards`), `sources.py` (`parse_cues`, `timed_text`, `fetch_cues`), `prompts.py`, `pipeline.py`, `search.py` (`note_vectors`, kind `merged`), `cli.py` (`merge`, `flashcards`, `upgrade`) and `web.py` (Merge and Flashcards pages).
- Tests: 105 pass (23 new in `tests/test_p6_notes.py`).
- Live check on a scratch copy of the NAS library (41 notes, 8 videos; the NAS itself was not changed), real models:
  - `upgrade --apply --times`: 8 notes, $0.017 in total. Cooking notes got Ingredients and Method, repair notes got Tools and a checklist, the drywall note got 6 steps with working YouTube time links. One note failed once (both fallback models answered empty) and went through on the second run.
  - `merge scan`: at 0.80 a load-bearing-wall note was pulled into the two drywall notes (so the OK step matters); at 0.82 the two drywall notes were found (0.93). `merge apply` wrote one good merged note (about $0.003).
  - `flashcards make` on one note: 6 good cards, $0.0012; Anki TSV, CSV and Markdown written.
- Findings:
  - Ingredients only have amounts when the source note or captions had them (old notes often did not).
  - The first live run put a [MM:SS] marker only every 20 s, so a 33 s reel could only get 00:00 or 00:20. Markers now come every 5 to 20 s depending on the video length (`sources.marker_gap`). Facebook has captions only on some videos.
  - Group size is capped at 8 notes; the group is built around one seed note, so a loose chain of "similar" notes does not merge.
- Not done: SOP-Hub link for how-to notes (group 4); a web button for `upgrade` (CLI only on purpose, because it rewrites notes); `merge` only looks at `videos/` notes.

### P6 group 3: "Automation" (plan, 2026-12-19)
Order: shared helper, 1 channel watch + morning digest, 2 Facebook Saved clean-up report, 3 business-ideas note, scheduler in `serve`, CLI, web pages, tests, live check, docs. New modules: `generated.py`, `watch.py`, `digest.py`, `saved.py`, `ideas.py`; new tables `kv`, `generated_files`, `watch_sources`, `watch_seen`, `ideas_seen`.
1. **Channel watch.** `watch add <channel or playlist URL> [--name] [--backfill N]`, `watch list|remove|check`. A check lists each source's newest 15 videos, queues the ones not seen before (origin `watch:<id>`) and records every listed video as seen. The first check of a new source only queues the newest `--backfill` videos (default 0), so adding a channel never floods the queue. Downloads and notes go through the normal queue, so the daily budget still applies.
2. **Morning digest.** `digest [--hours 24]` writes `digests/<date> Morning digest.md` with no AI call: new notes since the last 24 h grouped by watched channel (others under "Other"), each with its TL;DR and a link; failed items; queue and spend today. A digest the user edited is never overwritten (a `(new)` file is written instead).
3. **Facebook Saved clean-up report.** `saved report [--csv]` and a Saved page: every item that came from `import-facebook`, sorted into kept as note, duplicate (already in the library), nothing useful (thin note: at most 1 key point, no steps, short summary; a guess, listed with the reason), could not open (private, removed, needs login; with the reason), still waiting. Each row keeps the Facebook link and a `- [ ]` box, so the Saved list can be emptied by hand. Written to `reports/Facebook Saved clean-up.md` and `.csv`. No AI call.
4. **Business ideas note.** `ideas scan [--limit N]`: notes whose topic is Business, Marketing or Money, or whose tags name Etsy, Shopify, selling and similar, are read once each (kept by note hash). One writer call per new note returns 0-3 concrete ideas for AllorNothingHQ (a small online seller and app builder). They are only appended to `ideas/AllorNothingHQ Ideas.md` as `- [ ] idea ([[note]], date)`; existing text is never rewritten, so the checkboxes and edits stay. Existing ideas are given to the model to avoid repeats. Cost counts toward the budget (`add_spend("ideas")`).
5. **Scheduler** (only in `serve`, off with `SUMMARY_HUB_AUTOMATION=0`): a thread checks every 10 minutes; watch check every `SUMMARY_HUB_WATCH_EVERY` hours (default 6); once a day after `SUMMARY_HUB_DIGEST_HOUR` (default 7, container time zone) it scans for ideas and writes the digest. Last-run times are kept in table `kv`, so a restart does not repeat a run.
Web pages: Watch (add, remove, check now, digest now), Saved, Ideas (scan now). Unraid template gets the three new variables.

### P6 group 3 (2026-12-19): built, not committed
New: `generated.py` (never overwrite an edited generated file), `watch.py`, `digest.py`, `saved.py`, `ideas.py`, `automation.py`. Changed: `library.py` (tables), `config.py` (3 settings), `cli.py` (`watch`, `digest`, `saved`, `ideas`; `import-facebook` records its links), `web.py` (scheduler thread; Watch, Saved, Ideas pages), `search.py` (BOM-safe frontmatter), `ai.py` (bad-JSON warning shows length and ending), Unraid template (3 variables, 0.3.0 changes, not yet pushed).
- Tests: 122 pass (17 new in `tests/test_p6_auto.py`).
- Live check on a scratch copy of the NAS library (the NAS itself unchanged):
  - Facebook Saved report: a made-up export of 3 links (1 already-done reel, 1 dead reel, 1 group post that is not a video). Sorted correctly into kept and could not open (needs a login).
  - Channel watch: `@ThisOldHouse` with `--backfill 1` queued the newest video, a 22 minute full episode. The first run failed (bad JSON from the writer, then an empty answer from the fallback); the same video went through on a second run (155 s). Cause not shown; the new log line will show whether the answer is cut off.
  - Digest: written, with the watched-channel grouping NOT seen live (the only watched video failed first time); the grouping is unit-tested.
  - Ideas: the NAS library has no business notes, so I relabelled the 3 recipe notes in the scratch copy as Business. The 3 ideas that came out (digital recipe cards for Gumroad or Etsy) were reasonable, $0.0023.
- Review fix: a failed or empty first channel check no longer ends the "first look" rule, so a later check cannot queue the whole channel.
- Digest hour uses the container time zone; checked that the image honours `TZ`.
- A quiet day writes no digest at all from the scheduler (`digest` on the command line always writes one).
- Open: `skill_candidate`/SOP-Hub link and course progress page are group 4. Facebook group posts still need cookies. The ideas prompt is generic; it should be tuned once real business notes exist.

### P6 group 4: Courses and links (plan, 2026-12-19)
1. **Course progress page** (`/courses`, `/courses/<name>`, CLI `course show|retry`). Per course or book: lessons done/total, failed, queued/running, cost, summary link, skill draft link. Detail page groups lessons by module (first folder of the lesson path) with status, error, cost, note link. Buttons: retry one failed lesson, retry all failed, rebuild the summary page (never overwrites a summary Joseph edited, uses `write_generated`), build a skill draft. Failed lessons only are rerun; a finished note is never silently rewritten.
2. **Skill factory with module reference files.** `skill build --course` also writes `references/NN-<module>.md` into the draft: that module's lesson notes (tl;dr, key points, steps; no transcript, no AI call). SKILL.md stays short, gets a "Reference files" section, and each step's `[ref: lesson]` gets a link to the file that holds the lesson. `approve` copies `references/` too; `check_draft` fails when a linked file is missing. Skill steps are still checked against the notes by the second model.
3. **SOP-Hub link.** `sophub send <note>` and a SOP-Hub page: a how-to or recipe note becomes a draft guide in SOP-Hub (title, description, one step per note step; tools and materials as the first step). Uses SOP-Hub's own API with a token Joseph pastes into `SUMMARY_HUB_SOPHUB_TOKEN` (masked in the template; never asked for in chat, never stored by Summary-Hub), `SUMMARY_HUB_SOPHUB_URL`, optional `SUMMARY_HUB_SOPHUB_WORKSPACE`. Each note is sent once (`sophub_sent` table); sending again needs `--again`. Nothing is sent without a click or command. Not in the scheduler.

### P6 group 4 (2026-12-19): built, not committed
New: `sophub.py`; `courses.progress/module_of/retry_failed`; `skills.course_references/link_steps`; `Catalog.retry_item`, `sophub_sent` table; settings `sophub_url/token/workspace`; pages Courses, Course, SOP-Hub; CLI `course show|retry`, `sophub list|send`. Unraid template: 3 SOP-Hub variables (token masked) and 0.4.0 text (version number still 0.3.0 in code).
- Review points handled: a retried lesson sets its course back to `lessons` so the summary is rewritten; the course summary goes through `write_generated` and an old unrecorded summary is replaced only if its `processed` time is newer than the file (same rule as `upgrade`); the automatic skill draft is skipped when a draft already exists; `[ref: ...]` in steps, gotchas and warnings is linked (also `[ref: A; B]`), misses are counted in `_build.json`; `approve` copies `references/` and lists the files; `check_draft` refuses a missing linked file; flat courses and modules over 12 lessons are cut into parts of 8.
- SOP-Hub: JSON posts to `/workspaces`, `/guides`, `/steps` (read from SOP-Hub's routes: `{workspaces}`, `{guide}`, `{step}`; multer skips JSON bodies). 401 says to paste a new token (they last 30 days). Not in the scheduler.
- Tests: 133 pass (11 new in `tests/test_p6_courses.py`, fake SOP-Hub with `httpx.MockTransport`).
- Course summary and skill builds now count toward the daily budget (`add_spend`; they did not before) and the web buttons refuse when the budget is used up. Retry buttons do not start paused workers.
- Live check on a scratch copy (real catalog copy, real models, nothing written to the NAS): the course "Drywall Repair Basics" built a draft with 2 reference files, 32 step links, 0 misses, 0 unchecked, $0.055. The book "Carpentry for Boys" built a draft with 4 reference files (25 chapters in parts of 8), 25 links, 1 miss.
- Found by the new log line: the older failures ("bad JSON", "empty answer", 12 unchecked lines) were answers cut off at `max_tokens` (skill 6000, check 4000), a problem since 0.2.0 or earlier that hit long courses and books. Now 12000 and 8000; the course draft that failed three times then worked. Course progress page seen only in tests, not in a browser.
- SOP-Hub: NOT live-checked (needs a token from Joseph's SOP-Hub; a throwaway account on a local `sop-hub-dev` would need his OK).
- Follow-up idea: long-lived API keys in SOP-Hub itself, so no 30-day token is needed.

### Web check (2026-12-19)
Opened Courses, a course, SOP-Hub, Saved, Watch, Ideas, Merge, Flashcards and a note in a browser on a scratch copy of the library: all render and fit. One real gap found: the Library page showed notes as plain text, so the clip time links were not clickable. Added `mdview.py` (markdown-it-py, raw HTML off, relative note links resolved, front matter and transcript folded, "Show the raw text" toggle) and a status column width on the course page. Not browser-checked: pages with data (failed lessons, merge proposals, watched channels, sent SOP-Hub notes) beyond the unit tests. Facebook and Vimeo `t=` links still not confirmed to seek.

### MCP over HTTP (2026-12-19): built, not committed
`mcp_server.http_app` + a `/mcp` mount at the end of `create_app` (stateless, JSON answers, same five read-only tools). Off unless `SUMMARY_HUB_MCP_TOKEN` is 24+ characters (a short token prints a warning and stays off; no `mcp` package prints a warning and stays off). The guard middleware lets `/mcp` skip the login and the cross-site check but demands `Authorization: Bearer <token>` (constant-time compare, 10 wrong tries per client lock it for 5 minutes, client = socket address, never X-Forwarded-For). The SDK's DNS-rebinding host list is switched off because it would refuse `aon-server.local`; the token is the protection. The Docker image now installs `.[mcp]`. Tests: 4 in `tests/test_p6_mcp_http.py` (off without token, short token, wrong/right token and tool calls incl. no transcript and path escape, throttle, token does not open web pages); 138 total pass.
- Not done: OAuth; per-client tokens; HTTPS (use a proxy); write tools (the endpoint is read-only on purpose).

### import-catalog (2026-12-19): built, not committed
`importcat.py` + `summary-hub import-catalog <file> [--library-from X] [--processing-from Y] [--apply] [--replace]`. Why: the first Unraid install had an empty catalog and re-ingested the Carpentry book left in Processing (5 duplicate notes, removed by hand). Works on a copy, finds the old Finished/Processing roots from the stored paths (UNC, drive or POSIX), rewrites the six path columns to this machine's folders, plan-only by default, backs up an existing catalog, drops the search index. Checked against the real Windows catalog: 85 paths, same as the hand fix. 5 tests; 143 total pass. Not done: a guard that warns when a fresh catalog meets a non-empty Processing folder.

### ask_notes MCP tool (2026-12-19): built, not committed
`ask_notes(question)` in `mcp_server.build`: same `search.ask` as the web page and CLI. Returns the answer plus numbered sources. Refuses without a key, with an empty question, or when `daily_usd_max` is used up (no AI call); a model failure comes back as text. Spend is recorded as "ask". One test; 144 total expected.

### Costs page (2026-12-19): built, not committed
`costs.py`, `summary-hub costs [--days N] [--top N]` and the web page Costs (7/30/90 days). Sums the items table (each finished item's cost, by UTC day, split videos vs course and book lessons) and the spend table (ask, merge, digest, skill, ideas ...). Shows today against the daily cap, average per item and the most expensive items. Read-only. 2 tests; 146 total expected.

### Fresh-catalog hold (2026-12-19): built, not committed
`runner.inbox_held`: decided once and kept in kv `inbox_hold` (held / released). Held when the catalog has no items and no inbox history but the library already has notes (the first Unraid install re-ingested the Carpentry book this way). While held, `serve`/`run --watch` skip the Processing scan; `run --inbox-once` still scans (explicit). Queue page shows a notice with a "Release the hold" button; `summary-hub inbox [status|release]`. Existing installs (items present) are released on first check. 4 tests; 150 total pass.

### Catalog backups (2026-12-19): built, not committed
`backup.py`: SQLite online backup (safe while workers write) to `<data>/backups/catalog-YYYYMMDD-HHMMSS.sqlite`, once per UTC day from the scheduler tick (kv `backup_last`), newest `SUMMARY_HUB_BACKUP_KEEP` kept (7, 0 = off). `summary-hub backup list|make|restore <file> [--apply]`; restore validates the file, saves the current catalog first, refuses paths outside the backup folder. Not done: copies to another disk or share, a web button. Existing tick tests set `backup_keep=0`. 8 tests; 154 total pass. Template variable added (advanced).

### Weekly review (2026-12-19): built, not committed
`weekly.py`: one note per ISO week in `digests/`, written by the scheduler on Sunday after the digest hour (kv `weekly_last`; off when `SUMMARY_HUB_DIGEST_HOUR=-1`) or by `summary-hub weekly`. No AI call; reuses `costs.report`. Sections: notes by topic, waiting for you (skill drafts, unticked ideas, unfinished courses, failed items, Saved links), spending, setup. Goes through `write_generated`, so an edited review is never overwritten. 3 tests; 157 total pass. Existing tick tests ignore the weekly message so they do not depend on the weekday.
