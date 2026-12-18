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
