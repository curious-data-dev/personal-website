# AGENTS.md — Project Context for AI Agents

This file exists so that a fresh agent session can pick up where the last one
left off without re-discovering the codebase. It captures architecture, known
issues, the fixes already implemented (and where), gotchas, and the deploy
workflow. **Read this before doing anything.**

Last updated: 2026-12-25 (**Kindle-only pivot** — website removed, single
worker container with scheduler, failure-email alerts, daily on-box DB backup,
rotating logs; implemented, tested locally, and DEPLOYED to the VPS as `a0bcd7b`
— see §6.19).
Prior session 2026-10-03 (session 2: **LLM provider overhaul** — one
`gemini-3.1-flash-lite` model for everything, Groq removed, SQLite-backed
shared RPM/TPM/RPD limiter across app+worker, `_last_provider`/usage
instrumentation, run-race fix, validated **0% DeepSeek fallback** — see §6.13.
Session 1: **Kindle EPUB delivery** — after the daily
DAG, export yesterday's digest (RSS + YouTube) to HTML → EPUB and email it to
the Kindle address; older regenerated digests are re-sent with an "(Updated
<date>)" suffix; today's digest is never sent. New `app/kindle/` package,
migration `010_kindle_sends.sql`, `scripts/send_kindle_digests.py`, 10 new
tests. See §6.12/§7/§8/§11 for details and deploy status). Prior
session 2026-08-16: YouTube per-video article-level summaries regenerated in the
detailed extract format via scripts/regen_youtube_article_summaries.py; digests
left untouched; generate_date_digest.py gained --skip-rss; code commit 61cd436
pushed + pulled on VPS; DB-copy deploy 2026-08-16 — see §11. Session 2026-08-15:
digest story-extraction fix — one story = one block, not facet-splitting;
layman prose style — zero assumed context; Aug 11-14 RSS + YouTube digests
regenerated and DEPLOYED to VPS via DB-copy (commit 7280ac9).

---

## 1. What This Project Is

A single-user **personal news aggregator** ("RSS Digest"). It scrapes RSS feeds
+ YouTube channels daily, summarizes every article via LLM (Gemini primary,
DeepSeek fallback), then produces **daily digests** delivered as **EPUB
attachments to a Kindle** (no web UI since 2026-12-25). Purpose: read the whole
day's news on Kindle in ~5 minutes.

Stack: Python, SQLite (single file, zero config), APScheduler (daily job),
Docker Compose (VPS: `migrate` + `worker`), trafilatura + Playwright for
extraction. No Redis/Postgres/Celery — one worker process, one SQLite file.

## 2. Quick-Start Commands

```bash
# Local worker (scheduler + pipeline; no web server) — run from repo root
.venv/bin/python -m app.worker

# Tests (macOS uses .venv/bin/pytest; Windows uses .\.venv\Scripts\python.exe + --basetemp, see Gotcha #4)
.venv/bin/pytest -q -p no:cacheprovider

# Regenerate a specific date's digest (RSS + YouTube) with live LLM calls
.venv/bin/python scripts/generate_date_digest.py --date 2026-08-04

# Summarize all raw articles, auto-regen digests for affected dates
.venv/bin/python scripts/run_summarization_now.py
```

## 3. Folder Structure (what matters)

```
app/
  config.py            # Settings (env-driven). Many fixes live here.
  database.py          # SQLite schema, migrations, CRUD. Has condensed_summary column.
  worker.py            # Single process: APScheduler + durable run loop (no web).
  orchestration.py     # execute_run(): scrape → transcripts → digests → Kindle.
  rendering.py         # Markdown → HTML shared by Kindle EPUB (was web/routes.py).
  backups.py           # Daily on-box SQLite backup + retention (see §6.19).
  logging_setup.py     # Console + rotating data/logs/worker.log (see §6.19).
  migrate.py           # Versioned migrations command (Docker one-shot).
  scraper/service.py   # run_scrape() — feed fetch + text extraction.
  scraper/feed_reader.py, article_extractor.py
  summarizer/service.py    # run_summarization() pipeline + digest generation.
  summarizer/llm.py        # call_llm(), rate limiter, retry/fallback logic.
  summarizer/chunker.py    # Map-Reduce chunking.
  prompts/manager.py       # PromptManager loads .md prompt templates.
  notifier/                # Failure alerts (SMTP 587 STARTTLS) — see §6.19.
    emailer.py             # send_email() plain-text alerts to recipient_email.
    alerts.py              # send_run_alert() / send_alert().
  kindle/                  # Kindle EPUB delivery (see §6.12).
    service.py             # candidate selection, naming, hash-dedupe, orchestration.
    renderer.py            # digest markdown → self-contained HTML.
    html2epub.py           # vendored HTML→EPUB converter (from Conversion Folder).
    emailer.py             # Gmail SMTP EPUB attachment sender.
# web/ and main.py were deleted 2026-12-25 (Kindle-only pivot, §6.19).
prompts/                 # ACTUAL prompt templates used (see §5). Single source.
  README.md              # table: logical name → file → stage → placeholders
  article/               # per-article / per-video summarization (map-reduce)
  digest/                # condensation + two-phase digest generation
  _legacy/               # archived, unreferenced prompts (kept for reference)
scripts/                 # Dev/diagnostic helpers (committed).
  generate_date_digest.py  # regen digest for a date (RSS+YT) — live LLM.
                           # --skip-rss / --skip-youtube for one side only.
  regen_youtube_article_summaries.py  # regen per-video summary_text (footnotes/
                           # article page) with the detailed YouTube extract
                           # prompt — does NOT touch the digest. --since/--date.
  send_kindle_digests.py   # export digest(s) → EPUB and email to Kindle.
                           # No args = daily behavior; --date/--type/--dry-run/
                           # --force/--refreshed/--recipient (see §6.12).
  discover_date_articles.py
  run_summarization_now.py
  validate_digest_tokens.py
data/aggregator.db       # Local SQLite DB (gitignored).
migrations/              # Versioned SQL migrations (applied via migrate service).
tests/                   # pytest suite. 99 tests, all passing.
```

## 4. Architecture Notes

- **Daily pipeline** (single APScheduler job `daily_scrape_and_summarize`):
  1. scrape → store articles as `raw`
  2. summarize each raw article (status → `summarized`)
  3. detect "affected dates" (newly summarized + orphan + stale digests)
  4. regenerate digests for those dates
- **Article statuses**: `raw` → `summarizing` → `summarized` | `failed` |
  `raw (rate limited)`. Rate-limited articles are requeued as `raw`, NOT failed.
- **Digest generation** (`_generate_daily_digest` / `_generate_youtube_daily_digest`
  in `app/summarizer/service.py`):
  - Pulls articles for a date, builds condensed summaries, sends to LLM.
  - Converts `[N]` tags to clickable `[[N]](url)` source links.
  - Appends `## 📚 Sources` automatically (model must NOT write it).
- **`run_summarization`** is resumable: commits per-article, so an interrupted
  run (timeout/kill) leaves progress intact. Rerunning picks up the rest.

## 5. Prompt Templates (IMPORTANT)

Prompts live in **`prompts/`** (repo root) and are loaded by
`app/prompts/manager.py`. A logical name *is* the path minus `.md`:
`"digest/merge"` → `prompts/digest/merge.md`. There is no fallback chain any
more: a missing template raises `PromptNotFoundError` (fails the run loudly).
Templates are cached per process, so **editing a prompt requires restarting
`app` + `worker`**; then regenerate the digest. `prompts/README.md` is the
authoritative table (stage, placeholders, model, max tokens).
`PROMPTS_DIR` overrides the folder.

**Layout since 2026-10-24** (old flat filenames → new):

| Old | New |
|---|---|
| `single_summary.md` | `article/rss_summary.md` |
| `chunk_summary.md` | `_legacy/rss_chunk.md` (archived 2026-10-24) |
| `reduce_synthesis.md` | `_legacy/rss_reduce.md` (archived 2026-10-24) |
| `youtube_summary.md` | `article/youtube_summary.md` |
| `youtube_reduce_synthesis.md` | `_legacy/youtube_reduce.md` (archived 2026-10-24) |
| `condense_summary.md` | `_legacy/condense.md` (archived 2026-10-24) |
| `digest_story_extract.md` | `digest/rss_story_extract.md` |
| `youtube_digest_story_extract.md` | `digest/youtube_story_extract.md` |
| `digest_merge.md` | `digest/merge.md` |
| `daily_digest.md`, `youtube_digest.md`, `podcast_summary.md` | `_legacy/` (unused) |

The format descriptions below are still accurate; filenames refer to the old
names.

- `daily_digest.md` — RSS digest. **UNUSED since the extract→merge refactor**
  (kept as reference). Former format (Aug 8):
  - `## Today's Highlights` (2-3 plain sentences, no tags)
  - `##` sections with emoji + plain-English titles
  - **one story per bullet**: bold headline + WHAT happened (names/numbers/
    dates) + WHY it matters + WHAT'S NEXT (if source gives one) — 3-5 sentences
  - `## 💡 Key Takeaway` (3-4 bullets)
  - Plain-English glosses for jargon on first use ("SEBI (India's market
    regulator)", "margin calls (demands from lenders for more collateral)")
  - Do NOT write the Sources section (appended by code)
- `digest_story_extract.md` — per-article extraction prompt (new Aug 8
  architecture). One small LLM call per article extracts ONLY that article's
  stories as **`**Short headline**` + flowing prose paragraph** blocks (natural
  prose covering what happened / why / relevance / what's next, no labels, no
  bullets), each ending with `[REF n]`. Guarantees full coverage (flash-lite was
  dropping ~8/40 stories when asked to enumerate everything in one pass).
- `youtube_digest_story_extract.md` — YouTube-specific variant of the above
  (Aug 2026). Same block structure (`**headline**` + flowing prose + `[REF n]`,
  one-story-per-block, layman glosses) but demands a DETAILED write-up per
  video — 8-14 sentences (may split into 2-3 short paragraphs under the SAME
  headline), covering thesis + what happened + reasoning/evidence + why it
  matters + implications, with every number/name/date the creator cites. The
  daily YouTube digest has only a handful of videos, so each block can be much
  deeper than an RSS article's. Used only by `_generate_youtube_daily_digest`.
- `digest_merge.md` — merge prompt. Takes the pre-extracted story blocks and
  ONLY groups them into `##` sections + writes Highlights/Key Takeaway. Keeps
  blocks verbatim (model must NOT reword/drop them). Consecutive blocks are
  separated by a blank line (paragraphs, NOT list items).
- `youtube_digest.md` — YouTube digest. Same two-phase extract→merge flow
  (uses youtube_digest_story_extract + digest_merge), topics attributed to
  creators (claim + reasoning + implication).
- `condense_summary.md` — ~500-word condensation per article (raised from
  150-200 words so the digest model sees richer source material), preserving all
  names/numbers/dates. Feeds the digest prompt.

## 6. Known Problems & Fixes Already Implemented (this session)

These are DONE — a fresh agent must know they exist and where, to avoid
"re-fixing" them or breaking them.

### 6.1 Condensation was producing truncated, useless digests ✅ FIXED
- **Problem**: The condensation step used the thinking model `gemma-4-31b-it`,
  which burns its entire output-token budget on internal reasoning. For
  short-output tasks it returned empty responses ~2/3 of the time, or the server
  returned `504 DEADLINE_EXCEEDED`. The code then fell back to a naive
  600-char prefix truncation of the full summary → digests lost detail.
- **Fix**:
  - `app/config.py`: added `gemini_condense_model = "gemini-3.1-flash-lite"`
    (fast, non-thinking model) used ONLY for condensation.
  - `app/summarizer/llm.py`: added `504`, `502`, `deadline`, `timed out`,
    `connection reset`, `service unavailable` to the retryable-error list.
  - `app/summarizer/service.py` `_get_condensed_summary()`: passes
    `model=settings.gemini_condense_model`; still falls back to truncation only
    if ALL providers fail.
- **Diagnostic detail**: `gemma-4-31b-it` + 8192 max tokens → 504 (server
  deadline). 2048 tokens → empty response (all budget consumed by `thought`
  parts). The `_extract_gemini_text()` helper skips `thought=True` parts.

### 6.2 Per-minute token budget overrun (free-tier 429s) ✅ FIXED
- **Problem**: parallel chunk-map + large reduce requests blew the per-minute
  input-token quota.
- **Fix** (`app/summarizer/llm.py`): added `TokenRateLimiter` (rolling window,
  shared across providers) gating every call; reduce phase groups sub-summaries
  so no single request exceeds the budget (`app/summarizer/service.py`).

### 6.3 The Hindu Evening Wrap articles missing / attributed wrong ✅ FIXED
- **Problem**: The Hindu Evening Wrap feed (via kill-the-newsletter.com email
  gateway) exposes items **1-2 days late**. The old 48h lookback window let
  them fall out before being fetched.
- **Fix**: `app/config.py` → `lookback_hours = 96`. Feed still only retains ~9
  recent entries, so items older than that are **unrecoverable** (e.g. the July
  31 Evening Wrap is permanently lost; it was never fetched).

### 6.4 Stale digests not regenerated when articles link late ✅ FIXED
- `app/config.py` → `stale_digest_window_days = 7` (was hard-coded 3 days).
- `app/summarizer/service.py` runs stale-digest detection each
  `run_summarization()`: finds summarized-but-unlinked articles within window
  and regenerates those dates' digests.

### 6.5 Digest format: dense prose → scannable bullets → flowing story paragraphs ✅ FIXED
- The Aug 4 digest was a wall of merged paragraphs (hard to scan), then an
  over-correction stripped all detail. Current format (see §5): each story is a
  **`**short headline**` + flowing 3-5 sentence paragraph** (what/why/matters/
  next woven into natural prose, concrete names/numbers/dates, plain-language
  glosses). Applied to both RSS and YouTube prompts.

### 6.6 Digest capacity: 8192-token output cap → ~50-article headroom ✅ FIXED
- **Problem**: the digest is ONE LLM call with a hardcoded `max_tokens=8192`
  (service.py). At ~342 tokens of output per story, that capped out around
  20 articles; 50+ silently truncated (the Aug 7 6-article digest was already
  riding at ~8,180 tokens).
- **Fix**:
  - `app/config.py`: added `gemini_digest_model = "gemini-3.1-flash-lite"`
    (fast, non-thinking; 1M input / 64K output context) and
    `llm_digest_max_output_tokens = 32768`; raised
    `llm_input_tokens_per_min` to 200000 (flash-lite free tier = 250K TPM).
  - `app/summarizer/service.py`: both `_generate_daily_digest` and
    `_generate_youtube_daily_digest` now pass
    `model=model or settings.gemini_digest_model` and
    `max_tokens=settings.llm_digest_max_output_tokens`.
- **Headroom (measured)**: input = 912 template + ~370/article; output =
  ~342/article + ~300 overhead. 50 articles → input 19.6K / output 17.4K —
  comfortable. 80 articles OK. ~150 is where the 32K output cap binds.
- **Coverage guarantee**: `daily_digest.md` has a STEP 0 Story Inventory +
  STEP 3 Coverage Check (flash-lite dropped stories without it). The digest
  model still occasionally folds a minor item into a related bullet.

### 6.7 Digest architecture: single-pass → per-article extract + merge ✅ FIXED
- **Problem**: a single LLM pass over all articles could not reliably enumerate
  every story. On the 5-article Aug 4 digest (~40 stories), flash-lite dropped
  ~8 stories and did not notice (its self-check declared "none missing").
- **Fix** (`app/summarizer/service.py` + two new prompts):
  - **Phase 1** `digest_story_extract.md`: one small call per article extracts
    that article's stories as **`**headline**` + flowing paragraph** blocks,
    tagged `[REF i]`. Each call only enumerates one summary (2-15 stories) →
    reliable. On extraction failure, falls back to a single `- **title**` bullet
    with the condensed summary so the article is never silently dropped.
  - **Phase 2** `digest_merge.md`: one call groups the pre-extracted blocks
    into sections + writes Highlights/Key Takeaway. Blocks must be kept
    verbatim (prompt forbids rewording/dropping).
  - Both RSS and YouTube digests use this flow. Old `daily_digest.md` /
    `youtube_digest.md` single-pass prompts are now unused (kept as reference).
  - Result: 50/50 stories covered on Aug 4 (was ~14-18 with drops).
- **Cost**: digest generation is now N extract calls + 1 merge call. At 50
  articles that's 51 small calls (vs 1 big one) — within the 200K/min budget
  (each extract is small) but slower wall-clock.

### 6.8 Renderer: **bold** story headings misrendered as bullets ✅ FIXED
- **Problem**: a bold-only paragraph like `**Headline**` was misclassified as a
  **bullet list** by `_is_bullet_list` (`app/web/routes.py`), which treated any
  line starting with `*` as a bullet. `_clean_bullet` then stripped the leading
  `*` markers, leaving a dangling trailing `**` in the rendered output (e.g.
  "Abhijeet Dipke leads NEET-UG reform protests**").
- **Fix**: `_is_bullet_list` now only treats a line as a bullet when it starts
  with `- `, `* ` (marker + space), or `•`. A bare `**bold**` line renders as
  bold text instead.
- The stored digest text was always correct — this was purely a rendering bug.

### 6.9 Renderer: no visual gap between bold heading and body ✅ FIXED
- **Problem**: digests that stored the story heading and body WITHOUT a blank
  line between them (`**Headline**\ntext` — e.g. Aug 4) rendered as a single
  `<p>` joined with `<br>`, so the heading ran straight into the paragraph with
  no spacing. Digests that happened to have a blank line (Aug 5/7) showed the
  gap.
- **Fix** (`app/web/routes.py` `render_markdown`): a bold-only first line in a
  paragraph block is now rendered as its own `<p>` (the heading), with the
  remaining lines as a following `<p>` — giving consistent visual separation
  whether or not the source wrote a blank line.

### 6.10 Digest read/unread tracking ✅ DONE
- **`read_flag` column** on `daily_digests` and `youtube_digests`
  (`app/database.py`): 0 = unread, 1 = read, tracked **separately per type** for
  the same date.
- Migration `009_digest_read_flags.sql` adds the column and **backfills all
  existing digests as read** (shipped with all rows = 1). The column is
  **NOT in `SCHEMA`** — SQLite has no `ADD COLUMN IF NOT EXISTS`, so if SCHEMA
  created the column AND the migration ALTERed it, fresh DBs would fail with
  "duplicate column name" (same pattern as migrations 001/002/008). Fresh DBs
  get the column via migration 009 like existing ones.
- Both `insert_daily_digest` and `insert_youtube_digest` now set `read_flag = 0`
  in their `ON CONFLICT(date) DO UPDATE SET` clause — so **first generation AND
  every regeneration** yield an unread digest.
- Routes (`app/web/routes.py`): `GET /tracker` (renders `tracker.html`) and
  `POST /api/read` (JSON `{type: "rss"|"youtube", date, read}`) — **no auth**
  (matching the public digest pages). `set_digest_read_flag` returns False → 404
  when no digest exists for that date; bad type/date → 400.
- **Auto-read rule** (JS on `index.html` + `youtube.html`): a `scroll` +
  `pageshow` listener (`maybeAutoRead`) fires a single `POST /api/read {read: true}`
  when the digest footer `#digest-end` is at/near the viewport edge **and**
  `window.scrollY > 0` (user actually scrolled), then detaches. Short digests
  that fit on screen without scrolling are **NOT** auto-marked. Failures are
  silent; the manual toggle is the fallback.
- **Auto-read gotchas already fixed**: (1) the listener is attached whenever the
  marker + footer exist, **NOT gated on the digest being unread at page load** —
  otherwise toggling a read digest to unread then scrolling would never fire
  (only a reload made it work). The live `data-read` guard inside the handler
  skips already-read digests. (2) A bare IntersectionObserver fires only on
  intersection *state changes*, so when the footer was already visible at load
  (tall viewport) it never fired after scrolling — hence the scroll-listener
  approach. (3) `setReadUI` toggles BOTH light and `dark:` variant classes —
  omitting the dark ones kept the button green/amber-fixed in dark mode.
- Tracker (`get_tracker_rows`) shows the **last 30 days**, newest first, one row
  per date with per-type RSS/YouTube flags (None when no digest of that type)
  and links to `/digest/{date}` and `/youtube?date={date}`.
- Manual controls: read/unread toggle buttons on both digest pages + interactive
  checkboxes in the tracker table (both write the same flag via `/api/read`).
- Sidebar link to `/tracker` added in `base.html` (desktop + mobile drawer).

### 6.11 Digest story extraction: one story split into multiple headings ✅ FIXED
- **Problem**: `digest_story_extract.md` defined a story as "any self-contained
  event or development with its own who/what/when", so a SINGLE-article story
  with several facets got split into multiple `**headline**` blocks. E.g. the
  Aug 12 Finshots article about London tokenizing gold → 3 blocks (FCA
  framework / HSBC Evolve / PGI framework); the Tata leadership article → 3;
  the asset-allocation study → 2; the cement-sector review → 3; the windfall-tax
  explainer on Aug 10 → 6. Same pattern on Aug 10/11/12/13/14.
- **Fix** (`Main Architechture/prompts/digest_story_extract.md`): added STEP 0 —
  classify the article as **ONE STORY** (single narrative; multiple players/
  initiatives/responses are facets of the same subject) vs **ROUNDUP** (genuinely
  independent items, e.g. "Evening Wrap"/"Daily Brief"). ONE STORY → exactly ONE
  block with one headline and a longer flowing paragraph (4-8 sentences is
  normal; splitting to keep paragraphs short is explicitly forbidden). ROUNDUP →
  one block per independent item as before. Rule of thumb: "WHEN IN DOUBT, MERGE".
- **Result (Aug 12, regenerated)**: gold → 1 block (~1,260 chars, 6 sentences),
  Tata → 1 block, asset allocation → 1 block, cement → 1 block, FCRA Editor's
  Pick → 1 block; Hindu Evening Wrap + Rundown AI still split correctly
  (multi-story newsletters). Verified rendering: 0 dangling `**`, balanced `<p>`.
- **YouTube digests share the fix automatically**: `_generate_youtube_daily_digest`
  (`app/summarizer/service.py` ~line 525) previously called the SAME
  `digest_story_extract` prompt, so YouTube digests generated after the edit
  were fixed too (the old `youtube_digest.md` single-pass prompt is unused,
  same as `daily_digest.md`). **Since 2026-08-15 (session: YouTube detailed
  summaries) YouTube uses its OWN `youtube_digest_story_extract.md`** — a
  variant of `digest_story_extract.md` with the same block structure
  (one-story-per-block, `**headline**` + flowing prose + `[REF n]`, layman
  glosses) but demanding a DETAILED write-up per video: 8-14 sentences
  (optionally 2-3 short paragraphs under the SAME headline), covering thesis +
  what happened + reasoning/evidence + why it matters + implications, keeping
  every number/name/date the creator cites. The RSS digest must stay compact
  (40+ articles/day); a YouTube digest has only a handful of videos, so each
  block is much deeper. Wiring: `_get_digest_extract_prompt(is_youtube=True)`
  (`app/summarizer/service.py`) picks the YouTube prompt and falls back to the
  shared RSS one if the file is missing. **Old digests keep their stored text —
  regenerate to see the effect.** Stored YouTube digests kept the old split
  until regenerated (2026-08-14): Aug 14 SK Hynix video was split into 7 blocks
  → now 1; Aug 13 US-debt video 5 → 1; Aug 11 Iran video 4 → 1; Aug 8 wealth
  video 5 → 1. Jul 31 YouTube digest still shows the old split (not
  regenerated).
- **Layman prose style (2026-08-14)**: `digest_story_extract.md` gained an
  "EXPLAIN LIKE THE READER KNOWS NOTHING" rule — every person, organization,
  acronym, law, exam, and technical term must be introduced on first use with a
  short plain explanation (e.g. "the Supreme Court, India's highest court",
  "NEET, the national medical entrance exam", "the trade deficit (the gap
  between what a country earns from exports and spends on imports)"), dense
  legal/financial phrasing is replaced with everyday words, and consequences
  are stated in human terms. Background clarifications may come from general
  knowledge only — never invented specifics. `digest_merge.md` golden rules
  updated to match (Highlights/Key Takeaway in the same plain style).
- **Gotcha**: `scripts/generate_date_digest.py` used `print` in its
  `on_progress` lambda → crashed with `UnicodeEncodeError` (cp1252) on titles
  containing emoji (e.g. "🔎 Anthropic..."). Fixed with a `safe_print` helper
  (`encode('ascii','backslashreplace')` fallback). Running with
  `$env:PYTHONUTF8='1'` also works.
- **Deploy status (2026-08-15)**: commit `7280ac9` (one-story-per-block + layman
  prose prompts, safe_print script fix, .gitignore sidecar files) pushed to
  GitHub and pulled on the VPS. **DB-copy deploy done 2026-08-15**: VPS
  containers stopped → VPS DB backed up (`data/aggregator.db.bak-20260815-pre-db-copy`,
  identical 12,845,056 bytes to local) → local `data/aggregator.db` scp'd over
  → containers restarted (`up -d`; migrate one-shot no-op). Local and VPS DBs
  were confirmed identical in counts (640 articles / 75 daily / 30 YouTube)
  before the swap, so nothing was lost; VPS had no Aug 15 digest yet. Live site
  verified for Aug 11-14 RSS + YouTube (new format, layman prose, 0 dangling
  `**`). Aug 10 digest still old format (not regenerated — user asked for days
  after Aug 10).
- **Dev-server gotcha (2026-08-14)**: in this harness, starting a new background
  job appears to terminate the previous background job — the uvicorn dev server
  (started as a background job) died each time a digest-regeneration job was
  started afterwards. Restart the server after any background regeneration.

### 6.12 Kindle EPUB delivery ✅ DONE (2026-10-03)
- **What it does**: after the daily DAG (`daily_scrape_and_summarize` in
  `app/main.py`), export digests to HTML → EPUB and email them to the Kindle
  "Send to Kindle" address, so the day's reading can be done on an e-reader.
- **Sending rules** (`app/kindle/service.py`):
  - Always consider **yesterday's** digest for BOTH types (RSS + YouTube) — the
    newest *reliable* edition.
  - Also resend any OLDER digest that was regenerated in that run (late-arriving
    articles refresh past digests); these get the `(Updated <today>)` suffix.
  - **Never send today's** (or a future) digest — it will still be refreshed.
  - A `sha256` content hash per `(digest_type, date)` in the `kindle_sends`
    table prevents duplicate emails when a "refresh" did not change the text.
    The record is written only after a successful send, so failures retry next run.
- **Naming convention** (`build_digest_name`): `"<Type> Digest - <pretty date>"`,
  where Type is `RSS` or `YouTube`; refreshed older digests append
  `" (Updated <pretty today>)"`. Examples:
  `RSS Digest - 02 October 2026.epub`,
  `YouTube Digest - 02 October 2026.epub`,
  `RSS Digest - 30 September 2026 (Updated 03 October 2026).epub`.
  The same string is the filename, the EPUB `<dc:title>`, and the email subject.
- **Artifacts**: written to `settings.kindle_export_dir` (default
  `./data/kindle_exports`, gitignored) as `<name>.html` + `<name>.epub`.
- **HTML→EPUB**: `app/kindle/html2epub.py` is the standalone converter from
  `Conversion Folder/html2epub.py`, trimmed to an in-memory HTML string path
  (digest HTML is self-contained, no images/URLs). One chapter per `<h2>`. The
  digest HTML is built by `app/kindle/renderer.py` using the SAME
  `render_markdown` as the web pages, wrapped in `<article>` + `<footer>` so the
  converter extracts exactly the reading card (no sidebar/TOC chrome).
- **Email**: `app/kindle/emailer.py` sends one EPUB per email via Gmail SMTP
  **`smtp.gmail.com:587` + STARTTLS** (port 465/implicit-SSL is BLOCKED from
  the VPS — IPv4:465 times out and IPv6 has no route; 587 works), as
  `application/epub+zip`, from `gmail_user`. **The sending Gmail address must be
  on Amazon's Approved Personal Document E-mail List** for the Kindle account or
  Amazon drops it silently.
- **Hook**: `app/main.py` Phase 5 runs `send_digests_to_kindle(
  regenerated=summary_stats["digests_regenerated"])` in its OWN try/except so a
  Kindle failure never fails the daily DAG. `run_summarization()` now returns
  `stats["digests_regenerated"] = {"rss": [...], "youtube": [...]}`.
- **Manual/testing**: `scripts/send_kindle_digests.py`.
  - No args = daily behavior (yesterday + refreshed older; never today).
  - `--date YYYY-MM-DD [--type rss|youtube|both]` targets one date.
  - `--dry-run` builds HTML/EPUB without sending/recording; `--force` bypasses
    the hash dedupe; `--refreshed` adds the Updated suffix; `--recipient`
    overrides the address.
- **Migration**: `migrations/010_kindle_sends.sql` creates `kindle_sends`
  (NOT in `SCHEMA` — same pattern as other table-only migrations).
- **Deps added**: `ebooklib`, `beautifulsoup4`, `lxml` in `requirements.txt`.
- **Local validation (2026-10-03)**: dry-run + real sends of
  `RSS Digest - 02 October 2026` and `YouTube Digest - 28 September 2026`
  succeeded to `psh1021_m3QS7u@kindle.com`; repeat send skipped as `unchanged`;
  refreshed naming verified; full suite 109 passed.

### 6.13 LLM provider overhaul: one Gemini model + shared rate limiting ✅ DONE (2026-10-03)
- **Problem**: article summaries used the thinking model `gemma-4-31b-it`, whose
  free-tier **TPM is only 16K** and which frequently returned `500 INTERNAL` /
  empty responses / 30-100s latencies. The digest/condense model
  `gemini-3.1-flash-lite` kept hitting its **15 RPM** cap. The old limiter
  tracked only input tokens against a single 200K budget and enforced **no RPM**,
  so both models were throttled constantly. The fallback chain was
  `gemini → deepseek → groq` — i.e. **paid DeepSeek before free Groq** — so every
  throttle cost money. (`_last_provider = ...` was also a local assignment, so
  `articles.llm_provider` was always blank and the problem was invisible.)
- **Fix**:
  - `gemini_model = "gemini-3.1-flash-lite"` is now used for **everything**
    (summary, condense, digest). No more thinking model / gemma.
  - **Groq removed entirely**: `_ALL_PROVIDERS = ["gemini", "deepseek"]`,
    `_call_groq` deleted, `groq` dropped from `requirements.txt`. From primary
    `gemini` the chain is gemini → deepseek (paid last resort).
  - New **`ProviderRateLimiter`** in `app/summarizer/llm.py`: SQLite-backed
    sliding window over the `llm_rate_events` table, enforcing **RPM + TPM +
    RPD**, shared across the app and worker processes. Reservation = input tokens
    + `max_tokens` (output counted). Limits: `gemini_rpm_limit=14`,
    `gemini_tpm_limit=230000`, `gemini_rpd_limit=480`. Daily quota exhaustion
    raises `RateLimitExhausted` (no wait) → fall back.
  - A 429 that slips past the limiter makes `_call_with_retry` wait
    `RATE_LIMIT_BACKOFF` (60s) and retry Gemini before ever falling back.
  - `global _last_provider` fixed; every call outcome is now recorded in
    **`llm_usage_events`** (provider/model/event/tokens/waited/detail) so the
    fallback rate is queryable via `get_llm_usage_breakdown()`. Migration
    `011_llm_rate_and_usage.sql` creates `llm_rate_events` + `llm_usage_events`.
  - **Run-race fix**: `claim_run()` in `app/database.py` + `/api/runs` now claims
    the run before executing, so the app thread and worker can't both run it.
- **Validation** (`scripts/validate_llm_limits.py`; real API against a DB copy):
  - RSS 2026-10-01, Gemini-only: 15 calls, 79s, **0 fallbacks — PASS**.
  - RSS 2026-10-01, DeepSeek enabled: 15 gemini / 0 deepseek (**0.0% fallback**).
  - YouTube 2026-09-28, Gemini-only: 2 calls, 10s, 0 fallbacks — PASS.
  - Full suite **114 passed**.
- **Runtime note**: paced at ≤14 RPM, a busy day takes a few extra minutes —
  fine for the overnight run. DeepSeek is now a genuine last resort.

### 6.14 Single-writer pipeline: app enqueues, worker executes ✅ DONE (2026-10-19)
- **Problem**: the app's 08:00 scheduler ran the full pipeline inline while the
  worker independently drained transcripts and called `run_summarization()`.
  Both could select the same `status='raw'` articles, so summaries (and Gemini
  calls) were duplicated, digests were regenerated concurrently, SQLite hit
  `database is locked`, and the Kindle phase could send a digest snapshot taken
  mid-update (e.g. the Oct 18 RSS EPUB had 1 article vs the final 4).
- **Fix (Option A)**:
  - `app/main.py`: the scheduler now only calls `enqueue_scheduled_run()`; the
    app no longer runs scrape/summarize.
  - `app/orchestration.py`: owns the whole pipeline; `execute_run()` now also
    sends the Kindle digests after summarization (isolated in its own
    try/except, so a delivery failure never fails the run).
  - `app/web/routes.py` `POST /api/runs`: only enqueues (`status=queued`); the
    worker claims and executes it. No app-thread execution.
  - `app/worker.py`: logs the claimed run and remains the only executor.
- **Operational note**: the worker must be running for scheduled runs to
  execute. Docker Compose already runs it; for local dev run
  `python -m app.worker` alongside uvicorn.
- **Still manual/racy**: `/admin/scrape`, `/admin/summarize` and
  `/admin/youtube/scrape` still run inline in the app. They are user-triggered
  overrides and should be migrated to enqueue runs if the app is to be strictly
  read-only.
- **2026-10-19 model upgrade**: `gemini-3.1-flash-lite` began returning
  `503 UNAVAILABLE` ("high demand"), stalling a run while it retried and fell
  back to paid DeepSeek (no 429s were involved). Switched summary/condense/
  digest to `gemini-3.5-flash-lite` (verified HTTP 200) and lowered the RPM cap
  from 14 → 13 as a safety margin.

### 6.15 Kindle batch aborted by "database is locked" ✅ FIXED (2026-10-24)
- **Symptom**: the daily Kindle email went missing/late from 2026-10-21
  (e.g. the 22 October digest was never delivered). Runs still completed and
  the worker log showed `Kindle EPUB sent ...` immediately followed by
  `Kindle delivery failed; continuing run` /
  `sqlite3.OperationalError: database is locked` in `upsert_kindle_send()`.
- **Root cause**: `execute_run()` wrote the run's affected dates on `conn2`
  but did **not commit** before the Kindle phase. That open write transaction
  held SQLite's write lock while `send_digests_to_kindle()` (its own
  connection) tried to record the send. The SMTP send takes ~5s, matching
  `get_db()`'s `busy_timeout=5000`, so the insert timed out. The exception
  aborted the whole Kindle loop, so candidates after the first one — often
  yesterday's digest, because an older refreshed digest sorted first — were
  never attempted. The email had already been sent, but no `kindle_sends` row
  was written, so the next run re-sent it (as "Updated").
- **Fix**:
  - `app/orchestration.py`: `conn2.commit()` after the affected-dates loop,
    before the Kindle try/except.
  - `app/kindle/service.py`: each candidate is wrapped in try/except so one
    failure cannot skip the rest; yesterday is processed first; a small
    retry (`_record_kindle_send`) handles a transient lock.
  - Tests: `test_execute_run_releases_db_lock_before_kindle` (fails without
    the commit) and
    `test_kindle_batch_sends_yesterday_first_and_continues_after_failure`.
- **Backfill**: sent the missing **22 October** RSS + YouTube digests and the
  **20 October YouTube** digest manually with
  `scripts/send_kindle_digests.py --date <date> --type ...`; all are now
  recorded in `kindle_sends`.
- **Deployed** 2026-10-24 (`bf8d5b7`) via git bundle; app + worker restarted.
  Verified `kindle_sends` now has `rss` and `youtube` rows for 2026-10-22.

### 6.16 Prompt folder restructured ✅ DONE (2026-10-24, not yet deployed)
- **Problem**: prompts were in `Main Architechture/prompts/` (space in path,
  misspelled folder) with a flat namespace, and `app/prompts/manager.py` held a
  `FALLBACK_PROMPTS` dict of five **drifted inline copies** that silently
  replaced a missing template. Three files were dead (`daily_digest.md`,
  `youtube_digest.md`, `podcast_summary.md`), and the loader had an unused
  4-layer creator/detail resolution chain.
- **New layout** (repo root `prompts/`, see `prompts/README.md` for the full
  table): `article/` (rss_summary, rss_chunk, rss_reduce, youtube_summary,
  youtube_reduce), `digest/` (condense, rss_story_extract,
  youtube_story_extract, merge), `_legacy/` (the three dead prompts).
  Logical name = path minus `.md`. **(Superseded in part by §6.17: rss_chunk,
  rss_reduce, youtube_reduce and condense are now in `_legacy/`.)**
- **Loader** (`app/prompts/manager.py`): `FALLBACK_PROMPTS` deleted, missing
  template now raises `PromptNotFoundError`; unused creator/detail chain
  removed; name→path is a direct lookup (path escapes rejected); `PROMPTS_DIR`
  env override; caching retained, so **restart app+worker after editing**.
  Prompt names are constants (`RSS_SUMMARY`, `DIGEST_MERGE`, …) used by
  `app/summarizer/service.py`. `_get_digest_extract_prompt` no longer silently
  falls back from the YouTube prompt to the RSS one.
- **Wiring**: `docker-compose.yml` mounts `./prompts:/app/prompts` (both app and
  worker) instead of `./Main Architechture`; the image gets it via `COPY . .`.
- **Tests**: new `tests/test_prompts.py` (26 cases) asserts every active prompt
  exists, contains its declared placeholders, renders without stray braces,
  `_legacy` is not active, missing prompts raise, and `PROMPTS_DIR` override
  works. Suite: **155 passed**.
- **Output-neutrality proof**: all 9 active templates hashed byte-identical
  before/after the move (raw file sha256 unchanged for all 12 files; rendered
  templates identical). A live A/B on a copy of the VPS DB (2026-08-22 RSS,
  2026-08-23 YouTube — 22 Aug had zero videos) with old code from a `HEAD`
  worktree vs new code produced the same structure (RSS 19 story blocks, refs
  1-5; YouTube 2 blocks, refs 1-2). Wording differs run-to-run because
  `temperature=0.5`; a second run of the **same** new code differed as much as
  old-vs-new (RSS similarity 0.245 same-code vs 0.228 old-vs-new).
- **Known pre-existing prompt quirk (not caused by this change)**: the model
  sometimes leaves the literal `## Sections` heading from `digest/merge.md` in
  the output, and story-block counts vary 19-23 between runs at temp 0.5.
- **Not yet committed/deployed** at time of writing.

### 6.17 Single-pass article summaries + no condensation ✅ DONE (2026-10-24, not deployed)
- **What changed** (implements option V2 from the 22 Oct experiment):
  - `_summarize_article` (`app/summarizer/service.py`) is **one call per
    article** — no chunk map/reduce, no parallel chunk workers. Input is
    truncated to `max_article_chars = 50000` (was 15000), output capped at
    `article_max_output_tokens = 6144` so `(12.2K input + 6.1K output) × 13 RPM
    ≈ 238K < 250K TPM`.
  - **Condensation removed**: the digest now reads `articles.summary_text`
    directly (`_get_condensed_summary` deleted). The `condensed_summary` column
    stays in the schema but is no longer written.
  - Prompts archived to `prompts/_legacy/`: `rss_chunk.md`, `rss_reduce.md`,
    `youtube_reduce.md`, `condense.md`. Active prompts are now just
    `article/rss_summary`, `article/youtube_summary`,
    `digest/rss_story_extract`, `digest/youtube_story_extract`, `digest/merge`.
  - **Limiter fails closed** (`app/summarizer/llm.py`): `acquire()` retries a
    locked/unavailable DB with backoff (5 attempts) and then raises
    `RateLimitExhausted`; it no longer logs "proceeding unthrottled" and
    disables pacing. New test
    `test_limiter_fails_closed_when_db_unavailable`.
- **Why** (22 Oct 2026 A/B on a VPS DB snapshot, 6 RSS + 1 YouTube, same model):
  - V2 (single-pass, no condense): **30 digest stories vs 23**, numeric recall
    of the day's facts **0.41 vs 0.34**, in **202s vs 613s**, **16 vs 39 calls**,
    peak 86K tokens/min vs the 250K limit.
  - Article summaries get shorter (avg 2,984 vs 7,666 chars) — a deliberate
    trade-off; revisit with a detail target in `article/rss_summary.md` if
    `/article/{id}` depth matters.
  - Dropping condense alone (V3) did **not** help, so the gain is the pair.
  - Full write-up: `docs/superpowers/plans/2026-10-24-pipeline-simplification.md`.
- **Why the limiter fix was a prerequisite**: during digest generation the main
  connection held a write transaction (condensed caching) across LLM calls, the
  limiter's connection timed out, and pacing silently switched off. V2 removes
  the write, and the limiter now fails closed regardless.
- **Tests**: 148 pass (chunk/reduce tests replaced with single-pass + full-
  summary digest tests).
- **Pre/post acceptance (2026-10-22, same VPS snapshot):**
  - RSS stored (pre) → regenerated (post): **18 → 33 story blocks**, 22,748 →
    31,707 chars, numeric recall of the day's facts **0.290 → 0.367**, month
    recall 0.667 → 0.750, proper-noun recall 0.357 → 0.413; refs 1-6 both.
  - YouTube: 5,317 → 4,757 chars, 1 block both, numeric recall 0.071 → 0.086.
  - Post run: **208 s, 16 LLM calls, peak 56K tokens/min** (limit 250K).
  - Article summaries are shorter (1.4K-4.5K chars vs 5-13K before).
  - Known side effects to tune later: the SBI data-leak story appears twice
    (one per source article) and the AI-security newsletter's product blurbs
    (Vanta/Town/Nate Grahek etc.) now surface as separate blocks; the merge
    model still occasionally leaves the literal `## Sections` heading.
- **Prompt fixes applied after the experiment** (same commit): merge now
  de-dupes same-event blocks (the SBI story merges into one block with both
  sets of facts) and the extract prompt skips promotional filler (Vanta/Town/
  Nate Grahek/SOC 2/donor tracker gone). 33 → 28-31 blocks on 22 Oct. A code
  guard `_strip_placeholder_sections()` also removes any stray `## Sections`
  heading (and promotes nested `###` to `##`); the prompt no longer contains
  that literal heading. Tests: **152 pass**.
- **Deployed 2026-10-24** (`219995e`): `git pull` + `docker compose up -d`
  recreated app + worker with `./prompts:/app/prompts`; health OK; container
  reports `max_article_chars=50000`, `article_max_output_tokens=6144` and the
  5 active prompts.
- **Production validation (run #23, manually enqueued through
  `enqueue_scheduled_run()`, same path as the cron):** completed in ~2 min;
  5 articles summarized single-pass; RSS digest 2026-10-24 = 22 blocks, **no
  literal `## Sections`**; YouTube digest generated; **Kindle EPUB
  `RSS Digest - 23 October 2026` sent to `psh1021_m3QS7u@kindle.com`** and
  recorded in `kindle_sends`. EPUB validated with `zipfile`: integrity OK,
  `mimetype=application/epub+zip`, `<dc:title>` correct, 9 chapters, 25.4K
  chars of HTML. The 23 Oct digest itself predates the fix, so that EPUB still
  contains the old `Sections` heading; the new 24 Oct digest is clean.
- **Scheduler**: app logs `Next scheduled run: 2026-10-25 08:00:00+05:30`
  (Asia/Kolkata). Tomorrow's run will send 2026-10-24 RSS **and** YouTube
  EPUBs (both digests exist).


### 6.19 Kindle-only pivot: no website, single worker, alerts/backups/logs ✅ DEPLOYED (2026-12-25, commit `a0bcd7b`)
- **Decision**: user only reads the Kindle EPUB; website retired. Option A:
  delete FastAPI web app/templates/static/auth and port 8000; keep SQLite DB
  and digest history; single worker container runs scheduler + pipeline.
- **What changed** (commit `a0bcd7b`, on top of `3da855b`, pushed to GitHub
  and pulled on VPS):
  - Deleted `app/main.py` and `app/web/` (routes, templates, static); removed
    `tests/test_read_tracker_routes.py`; web-only deps removed from
    `requirements.txt` (fastapi, uvicorn, jinja2, python-multipart).
  - Added `app/rendering.py` (moved markdown/TOC/citation helpers out of
    `app/web/routes.py`); `app/kindle/renderer.py` imports it; `test_markdown.py`
    import updated.
  - `app/worker.py`: APScheduler cron (Asia/Kolkata, `SCRAPE_CRON_HOUR:MINUTE`)
    now lives in the worker and calls `enqueue_daily_run()` → existing durable
    run queue; `build_scheduler()` exported for tests. Worker runs daily DB
    backup on startup and after every executed run.
  - `app/orchestration.py`: propagates digest failures (`summary.digest_failed`)
    and Kindle delivery issues (exception / failed result / missing or empty
    RSS digest) into `run.errors` so status becomes `partial`; sends one
    failure alert via `alerts.send_run_alert()` for `partial` runs and for
    catastrophic `failed` runs (outer except). YouTube missing a day is NOT an
    alert (zero-video days are normal).
  - `app/notifier/emailer.py`: rewritten to generic plain-text `send_email()` on
    Gmail SMTP **587/STARTTLS** (old port 465 is blocked on VPS); old unused
    `send_daily_email` removed. `app/notifier/alerts.py`: `send_alert()` /
    `send_run_alert()` → `settings.recipient_email` (normal email), never raises.
  - `app/backups.py`: `create_daily_backup()` — SQLite online backup API,
    overwrites `<data_dir>/backups/aggregator-YYYY-MM-DD.db` (IST day), prunes
    to `DB_BACKUP_KEEP` (default 7). On-box only by decision.
  - `app/logging_setup.py`: console + `RotatingFileHandler` at
    `<data_dir>/logs/worker.log` (`LOG_MAX_BYTES` 10MB, `LOG_BACKUP_COUNT` 7)
    on the mounted volume so logs survive container recreation.
  - `app/config.py`: removed `web_username`/`web_password`; added
    `failure_alerts_enabled` (true), `log_dir`, `log_max_bytes`,
    `log_backup_count`, `db_backup_dir`, `db_backup_keep` (7). Leftover
    `WEB_USERNAME`/`WEB_PASSWORD` in `.env` are ignored (`extra="ignore"`).
  - `docker-compose.yml`: removed `app` service and port 8000; only
    `migrate` + `worker`. `Dockerfile` CMD is now `python -m app.worker`
    (no `EXPOSE 8000`).
  - `README.md` and `.env.example` updated for Kindle-only architecture/settings.
- **Explicitly NOT implemented (user said not needed)**: status CLI, source
  management CLI, manual trigger/retry CLI, missed-run catch-up after VPS
  downtime. Sources remain in SQLite (`sources` table) — edit directly or run an
  ad-hoc script if the list ever changes. Existing scripts remain as manual
  levers (`generate_date_digest.py`, `send_kindle_digests.py`,
  `run_summarization_now.py`).
- **Local validation (2026-12-25)**: `161 passed` via
  `.venv/bin/pytest -q -p no:cacheprovider` (11 new tests in
  `tests/test_pipeline_ops.py`: SMTP 587 STARTTLS, alert toggle/format,
  execute_run alerts for partial/digest failure/missing RSS/Kindle exception/
  catastrophic failure, backup overwrite+prune, missing-source backup, rotating
  file log, worker scheduler job 06:45). Local worker smoke test (temp DATA_DIR)
  started cleanly and wrote backup + `worker.log`; local Kindle EPUB dry-run on
  2026-10-04 produced valid EPUB.
- **VPS deploy (2026-12-25)**: pre-deploy DB backup
  `data/aggregator.db.bak-20261225T081711Z-pre-kindle-only` (45.9 MB); VPS pulled
  `a0bcd7b`; `docker compose up -d --build --remove-orphans` stopped/removed
  `rss-aggregator`, recreated `migrate` (exited 0) + `worker`. Verified: only
  `personal-website-worker-1` running, port 8000 has no listener, worker log
  says `Daily run at 06:45 IST. Next run: 2026-12-26 06:45:00+05:30`, daily
  backup `data/backups/aggregator-2026-12-25.db` created, fresh worker memory
  **66.72 MiB** (was app 95.1 + worker 161.8 = ~257 MiB), VPS RSS EPUB dry-run
  for 2026-12-25 built a valid 9-entry EPUB. Rollback: on VPS checkout
  `3da855b` and `docker compose up -d --build` (DB schema unchanged).

### 6.18 Digest prose retune: plain language + newsletter briefs ✅ DONE (2026-12-12, not deployed)
- **Problem**: `digest/rss_story_extract.md` still carried the original
  "EXPLAIN LIKE THE READER KNOWS NOTHING" rule ("introduce every …
  acronym"), so the live **2026-12-10** digest defined even
  "First Information Report (FIR, the formal record police prepare…)" and
  expanded SEBI/RBI. Newsletter feeds also padded the digest with one-line stubs
  from their trailing "in brief" / "quick hits" sections (Bloomberg India
  Edition, Rundown AI), and promotional items leaked into Key Takeaway ("Free
  two-day insurance masterclass").
- **Glossing** (`digest/rss_story_extract.md`, `digest/youtube_story_extract.md`,
  `digest/merge.md`): replaced by a tiered **PLAIN LANGUAGE, NOT PATRONIZING**
  rule — use everyday news words as-is (FIR, GDP, police, courts), gloss only
  jargon that blocks comprehension, or give an institution's *role* in 3-6
  words; at most one gloss per block. Guard line **"A GLOSS IS AN EXPLANATION,
  NOT A FACT"** keeps section numbers / figures / dates / names exactly as
  given — without it the first attempt silently dropped 7 of 14 tracked details.
- **Newsletter tail briefs**: new **STEP 0.6** in both extract prompts — a block
  must be "earned" (≥ two distinct sentences of source substance); one-liners
  collapse into a single `**Other headlines**` block rendered as **bullets**
  (never semicolons); coverage is mandatory for non-promotional items; no
  umbrella blocks. `digest/merge.md` gained STRUCTURE step 3 — `## 📰 In Brief`
  (bullets preserved, excluded from Key Takeaway) plus an explicit exception so
  STEP 0 DEDUPE never merges that block.
- **Code**: the duplicated 18-line post-processing (ref-link rewrite / bullet
  collapse / Sources append) is now `_finalize_digest_text()` in
  `app/summarizer/service.py`, shared by the RSS and YouTube generators.
- **Validation** (2026-12-10, offline against a production DB copy): glosses 0,
  literal `## Sections` 0, `## 📰 In Brief` = 11 bullets with 0 semicolons, FIR
  unglossed, facts retained, no promo. **152 tests pass.**
- **Known variance**: sampling at `temperature=0.5` means block counts vary run
  to run, and a stray gloss was observed in ~1 of 10 runs. The rules bias the
  model; they do not guarantee identical output.

## 7. Environment / Config (app/config.py)

Key settings (env-overridable via `.env`):
- `gemini_model = gemini-3.5-flash-lite` (used for EVERYTHING — summary,
  digest; upgraded from 3.1 on 2026-10-19 after 503 UNAVAILABLE)
- `gemini_condense_model = gemini-3.5-flash-lite` (**unused since §6.17** —
  condensation removed; kept so diagnostics still import)
- `gemini_digest_model = gemini-3.5-flash-lite`
- `gemini_rpm_limit = 13`, `gemini_tpm_limit = 230000`, `gemini_rpd_limit = 480`
  (shared SQLite limiter; 0 disables a dimension). DeepSeek limits default to 0.
- `llm_max_output_tokens = 8192` (default; article summaries now pass
  `article_max_output_tokens = 6144`)
- `llm_digest_max_output_tokens = 32768` (merge call — unchanged)
- `llm_input_tokens_per_min = 200000` (**unused since §6.17** — it only capped
  reduce grouping), `rate_limit_window_seconds = 60`
- `lookback_hours = 96`, `stale_digest_window_days = 7`
- `condense_target_chars = 3000` (**unused since §6.17**),
  `max_article_chars = 50000` (raised from 15000; largest observed article is
  48,846 chars), `article_max_output_tokens = 6144`,
  `chunk_size = 4000` (only the standalone chunker/diagnostics use it)
- `scrape_cron_hour = 8` (code default; **VPS `.env` now sets
  `SCRAPE_CRON_HOUR=06`, `MINUTE=45` → daily 06:45 IST since 2026-10-27**).
  Rationale: the Kindle email (yesterday's digest) is ready before 7 a.m.;
  runs take 3.6-9.8 min. Analysis showed the 07:00-08:00 window contains only
  same-day publishers (Finshots 07:00, Daily Brief 07:14-07:46) and **zero**
  D-1 articles, so yesterday's digest content is unchanged. VPS `.env` backup:
  `.env.bak-cron-<stamp>`.
- Kindle: `kindle_email` (`@kindle.com` address), `kindle_enabled = True`,
  `kindle_export_dir = "./data/kindle_exports"` (see §6.12). Sent from
  `gmail_user` using `gmail_app_password`.
- Kindle-only ops (§6.19, local): `failure_alerts_enabled = True` (alerts to
  `recipient_email`), `db_backup_keep = 7`, `db_backup_dir = ""` (default
  `<data_dir>/backups`), `log_dir = ""` (default `<data_dir>/logs`),
  `log_max_bytes = 10000000`, `log_backup_count = 7`. Web auth config fields
  removed.

Providers fallback chain: `_ALL_PROVIDERS = ["gemini", "deepseek"]`; primary =
`llm_provider` (placed first by `call_llm`, then the rest). `model=` override is
applied to Gemini only (DeepSeek ignores it). Every call outcome is recorded in
`llm_usage_events` (see §6.13).

## 8. Deployment (VPS)

- **VPS**: `root@188.245.161.234`, project at `/opt/personal-website`, Docker
  Compose. Since 2026-12-25 (§6.19, `a0bcd7b`): only `migrate` (one-shot) +
  `personal-website-worker-1` (worker) remain; `rss-aggregator` web container
  is removed and port 8000 is no longer published. Debugging:
  `docker compose logs worker`, `data/logs/worker.log`,
  `sqlite3 data/aggregator.db`, and `data/backups/aggregator-YYYY-MM-DD.db`.
  The pre-pivot commit `3da855b` remains the rollback target.
- **DB is separate per machine. NEVER copy the local DB over the VPS DB in
  normal operation** (README warning). Exceptions are deliberate, with backup.
  This was done on **2026-08-09** to ship the regenerated Aug 4-8 digests
  without re-running LLM calls on the VPS: stopped containers → backed up VPS DB
  → `scp` local `data/aggregator.db` over the VPS one → started containers.
- **Deploy code flow**:
  1. Commit + push locally: `git push origin main`
  2. SSH to VPS: `cd /opt/personal-website && git pull origin main`
  3. `docker compose up -d --build` (rebuilds; runs migrate first) — OR if only
     `Main Architechture/` or `app/` bind-mounted files changed: `docker compose
     restart app worker` is enough.
  4. Verify: `curl -s http://127.0.0.1:8000/health` (→ `{"status":"ok"}`)
- **Regenerate a date's digest on the VPS** (new format):
  `docker compose exec -T app python scripts/generate_date_digest.py --date 2026-08-04`
- **DB backups on VPS**:
  - `data/aggregator.db.bak-20260808-213533` (before the last migration)
  - `data/aggregator.db.bak-20260809-pre-db-copy` (before the DB-copy deploy)
  - `data/aggregator.db.bak-20260809-pre-read-flag-migrate` (before migration 009)
- **Read-flag deploy (2026-08-09)**: normal deploy (NOT a DB-copy) — `git pull` +
  `docker compose up -d --build` ran `migrate`, applying 009 to the VPS DB and
  backfilling all 70 daily + 27 YouTube digests to read. DBs are separate per
  machine; local test toggles are NOT shipped.
- **Kindle deploy (2026-10-03)**: code-only deploy. `requirements.txt` gained
  `ebooklib`/`beautifulsoup4`/`lxml`, so `docker compose up -d --build` is
  required (not just a restart) to install them; `migrate` creates the
  `kindle_sends` table. **The VPS `.env` must contain `KINDLE_EMAIL=<@kindle.com>`
  (`KINDLE_ENABLED=true`, `KINDLE_EXPORT_DIR=./data/kindle_exports` optional)** —
  `.env` is gitignored, so add it by hand over SSH. Test without waiting for the
  DAG:
  `docker compose exec -T app python scripts/send_kindle_digests.py --date <yesterday> --force`
  (or `--dry-run` first). Note the daily job runs at `SCRAPE_CRON_HOUR:MINUTE`
  (VPS = 08:00 IST), so the Kindle email arrives around then.
  - **If `git push` is unavailable** (no GitHub creds on this Mac): deploy via a
    thin bundle — `git bundle create /tmp/k.bundle <vps_head>..main`,
    `scp` it, then on the VPS `git fetch /tmp/k.bundle main && git merge --ff-only
    FETCH_HEAD`. This leaves the VPS commit hash identical to local; GitHub stays
    behind until the user pushes. App-only `.py` changes take effect with
    `docker compose restart worker` (the `./app` dir is bind-mounted);
    dependency/compose changes (like §6.19) need `docker compose up -d --build
    --remove-orphans` — `--remove-orphans` is REQUIRED after deleting the `app`
    service so the old `rss-aggregator` container (and its scheduler + port
    8000) is stopped; otherwise two schedulers could enqueue runs. Historical
    deploy verified via `curl /health`; after §6.19 there is no health endpoint,
    use `docker compose ps` + `data/logs/worker.log`.
  - **Outbound SMTP**: port 465 is blocked from the VPS (IPv4 times out, IPv6
    unreachable); 587/STARTTLS works.
- **Windows → VPS automation**: SSH password auth needs `SSH_ASKPASS` + a temp
  askpass script; see Gotcha #6. There is no SSH key set up.

## 9. Gotchas (Windows / this repo)

1. **PowerShell has no `<` redirection.** Pipe scripts into ssh instead:
   `$script | ssh root@... "python3"`.
2. **PowerShell + nested quotes** breaks inline `python -c` with quotes — write a
   temp `.py` file and pipe it.
3. **DB file locking**: a running uvicorn `--reload` holds `data/aggregator.db`;
   stop it before heavy DB ops if you hit "database is locked".
4. **pytest temp-dir PermissionError on Windows**: always run with
   `--basetemp "C:\Users\pc\AppData\Local\Temp\opencode\pytest-basetmp"` (a stale
   `pytest-of-pc` dir gets access-denied otherwise).
5. **Thinking models** — `gemma-4-31b-it` burns its output budget on reasoning
   (empty responses) and has only a 16K TPM free-tier limit; it is **no longer
   used** anywhere (see §6.13). If you ever re-enable a thinking model, do not
   give it short-output tasks with small token budgets.
6. **SSH password automation on Windows**: create a temp `vps-pass.txt` +
   `vps-askpass.cmd` that `type`s it, set `SSH_ASKPASS` / `SSH_ASKPASS_REQUIRE=
   force` / `DISPLAY=localhost:0`, then run `ssh`/`scp`. **DELETE the temp files
   immediately after** (credential hygiene — see §10).
7. **Digest regeneration for dates outside the stale window** won't happen
   automatically; use `scripts/generate_date_digest.py --date <date>`.
8. **`docker compose start` re-runs the one-shot `migrate` service** (it's part
   of the compose file with `restart: no`; `start` starts every defined
   container). That's fine — migrate is a no-op when no migrations are pending —
   but don't be surprised by the `migrate` container appearing in `docker ps`
   after a `docker compose start app worker`.
9. **Local env changed to macOS (2026-10-03)**: this machine had no Python
   ≥3.10, so a Homebrew `python@3.12` + repo `.venv` was created. Use
   `.venv/bin/python` / `.venv/bin/pytest` here; the Windows `.\\.venv\\Scripts\\...`
   paths in §2 do not apply, and the Windows `--basetemp` workaround (#4) is not
   needed on macOS.

## 10. Security / Credential Hygiene (IMPORTANT)

- **Never** log, commit, or store the VPS SSH root password or API keys.
- Temp askpass/password files must be deleted after use (they already are).
- The user reuses one string for both VPS **root SSH** and the web **admin
  panel** (`WEB_PASSWORD` in `.env`) — flagged as a risk; recommend separating
  them. Web admin is exposed on port 8000.
- `.env` is gitignored and must stay that way. Watch that `WEB_PASSWORD` isn't
  pushed if `.env` is ever force-added.

## 11. Current Data State (as of 2026-08-15)

- **Kindle DB-lock fix (2026-10-24)**: commit `bf8d5b7` deployed to the VPS
  (git bundle; app + worker restarted; 129 tests pass). Root cause was an
  uncommitted write transaction held across the Kindle phase; the missing
  **22 October 2026** RSS + YouTube EPUBs and **20 October 2026** YouTube EPUB
  were backfilled and are now recorded in `kindle_sends`.
- **Kindle delivery (2026-10-03)**: implemented, tested (109 tests), and
  **DEPLOYED to the VPS**. Local: migration `010_kindle_sends` applied and real
  test emails sent to `psh1021_m3QS7u@kindle.com` (`RSS Digest - 02 October
  2026`, `YouTube Digest - 28 September 2026`); local test `kindle_sends` rows
  and `data/kindle_exports/` were cleared afterwards. VPS: `.env` gained
  `KINDLE_EMAIL` (backup `.env.bak-kindle-<stamp>`), migration ran (VPS backup
  `data/backups/aggregator-20261003T171303Z.db`), and both a real RSS
  (`2026-10-02`) and YouTube (`2026-09-28`) send succeeded — the first attempt
  failed on port 465, fixed with 587/STARTTLS (commit `adafaa9`).
  **Code was deployed via a git bundle over SSH, NOT GitHub** (no GitHub
  credentials on the Mac at the time): local `main` = VPS `main` = `adafaa9`,
  GitHub `origin/main` still at `f0ecf4d`. **The user must `git push origin main`
  to sync GitHub.** See §6.12 and §8.
- **LLM overhaul (2026-10-03)**: single `gemini-3.1-flash-lite` model for
  everything, Groq removed, SQLite-backed shared RPM/TPM/RPD limiter (migration
  `011_llm_rate_and_usage` → `llm_rate_events` + `llm_usage_events`),
  `_last_provider`/provider-attribution and usage instrumentation, and the
  `/api/runs` double-execution fix. Validated on a DB copy: RSS `2026-10-01`
  (15 calls, 0 fallbacks) and YouTube `2026-09-28` (2 calls, 0 fallbacks) both
  completed **Gemini-only**, and RSS with DeepSeek enabled showed **0.0%
  fallback**. Full suite 114 passed. `scripts/validate_llm_limits.py` reruns the
  check. See §6.13.
- Local DB: 640 articles, 75 daily digests, 30 YouTube digests. **Identical DB
  now also on the VPS** (DB-copy deploy on 2026-08-15 — see §6.11 deploy
  status). VPS backup of the pre-copy DB:
  `data/aggregator.db.bak-20260815-pre-db-copy`.
- **Aug 4-8 digests regenerated** (2026-08-09) in the flowing-story format:
  Aug 4 (5 articles, 24.4K chars), Aug 5 (7 articles, 27.8K), Aug 6 (6 articles,
  24.7K), Aug 7 (6 articles, 27.3K), Aug 8 (3 articles, 10.8K).
- **Aug 11-14 digests (RSS + YouTube) regenerated (2026-08-15)** with the
  §6.11 prompts (one story = one block + layman prose, zero assumed context):
  verified locally AND on the live VPS site — 0 dangling `**`, balanced tags,
  single-story articles in ONE block each, every term glossed on first use
  ("the Supreme Court of India, the country's highest judicial body", "NEET
  UG—the national entrance exam for medical colleges in India", "the Lok Sabha,
  the lower house of India's Parliament", "a global tender—a formal invitation
  for companies to bid on a contract"). YouTube digests: SK Hynix 1 block,
  US-debt 1 block, Iran 1 block.
- **Aug 11/13/14/15 YouTube digests regenerated AGAIN (2026-08-16)** with the
  detailed `youtube_digest_story_extract.md` prompt (same extract→merge flow).
- **Deploy status (2026-08-16)**: code commit `61cd436` (detailed YouTube
  extract prompt + regen script + `--skip-rss` flag) pushed to GitHub and
  pulled on the VPS; `docker compose up -d --build` (migrate no-op). **DB-copy
  deploy done 2026-08-16**: containers stopped → VPS DB backed up
  (`data/aggregator.db.bak-20260816-pre-db-copy`, 12,996,608 bytes) → local
  snapshot (created via `VACUUM INTO` while the local server ran) scp'd over as
  `data/aggregator.db` → containers restarted. Before the swap both DBs were
  verified identical in counts (646 articles / 407 rss / 239 youtube / 640
  summarized; 77 daily / 31 YouTube digests; same digest dates Aug 15+16 daily,
  Aug 15 YouTube) so nothing was lost — the local copy adds the detailed
  per-video summaries + new-format digests. Live site verified: `/health` ok,
  `/youtube?date=2026-08-14` and `/article/639` render the new detailed
  summaries. NOTE: local and VPS both had Aug 15/16 digests (VPS pipeline ran
  08:00 IST Aug 16; local pipeline was triggered from the GUI after the dev
  server started); the swap replaced the VPS's old-format versions with the
  local detailed ones.
- **Per-video article-level summaries (2026-08-16)**: the 6 YouTube videos
  after Aug 10 (ids 616, 631, 640, 638, 639, 646 — Aug 11/13/14/15) had their
  stored `summary_text` REGENERATED as detailed story write-ups (bold headline
  + flowing prose, `[REF n]` tags stripped) via
  `scripts/regen_youtube_article_summaries.py --since 2026-08-11`. This is the
  text shown in the collapsible "Videos in this digest" footnotes and on the
  video's `/article/{id}` page — it REPLACED the old youtube_summary.md
  structured format (Main Argument / Supporting Points / Conclusions / Key
  Takeaways). The daily digest texts were NOT touched (verified: byte-lengths
  unchanged). Condensed summaries were nulled for those videos, so the next
  digest regeneration will re-condense from the new summaries.
- **Aug 10 digest is still the old format** (facet-splitting + dense prose) —
  NOT regenerated (user asked for days after Aug 10). Regenerate with
  `scripts/generate_date_digest.py --date 2026-08-10` if desired.
- **Aug 8 YouTube digest** regenerated (2026-08-14) with the one-block fix;
  **Jul 31 YouTube digest** still old format.
- July 31 has 1 RSS + 1 YouTube digest. Some older June/July articles are
  `summarized` but not linked to digests (pre-existing data inconsistency
  outside the stale window — left alone).
