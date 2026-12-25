# RSS Digest — Kindle News Aggregator

A personal news aggregation and summarization engine that scrapes RSS feeds and
YouTube channels daily, summarizes every item via LLM, builds daily digests, and
emails them to a Kindle as EPUB files.

## Problem It Solves

Information overload. Hundreds of news articles and videos are published daily,
most of them long but low-substance. RSS Digest scrapes your chosen sources,
extracts and summarizes them via LLM, and produces daily digests you can read on
a Kindle in minutes.

## Architecture

```
VPS → Docker Compose → migrate (one-shot) + worker (single process)
worker:
├── APScheduler  — enqueues the daily run (06:45 IST on VPS)
├── Pipeline     — scrape → transcripts → summarise → digests
├── Kindle       — yesterday's digests → HTML → EPUB → Gmail SMTP
├── Alerts       — failure emails to RECIPIENT_EMAIL
├── Backups      — daily on-box SQLite backup (keep 7)
├── Logs         — rotating file at data/logs/worker.log
└── SQLite       — single-file database (shared data volume)
```

There is no web server; the Kindle EPUB is the only delivery channel.

## Quick Start

### 1. Clone & configure

```bash
git clone <repo-url>
cd personal-website
cp .env.example .env
# Edit .env with your API keys, Gmail/Kindle addresses, etc.
```

### 2. Run with Docker

```bash
docker compose up -d --build
docker compose logs -f worker
```

The worker runs the daily pipeline on its scheduler. The scheduler time is
controlled by `SCRAPE_CRON_HOUR` / `SCRAPE_CRON_MINUTE` (IST).

### 3. Manual scripts

```bash
# Regenerate a date's digest (live LLM calls)
docker compose run --rm worker python scripts/generate_date_digest.py --date 2026-12-24

# Send an existing digest to Kindle (dry-run first)
docker compose run --rm worker python scripts/send_kindle_digests.py --date 2026-12-24 --dry-run

# Summarize raw articles and regenerate affected digests
docker compose run --rm worker python scripts/run_summarization_now.py
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `GEMINI_API_KEY` | — | Gemini API key (primary LLM) |
| `DEEPSEEK_API_KEY` | — | DeepSeek API key (paid last-resort fallback) |
| `LLM_PROVIDER` | `gemini` | Primary provider: `gemini` or `deepseek` |
| `SCRAPE_CRON_HOUR` | `8` | Hour for daily run (0-23, IST; VPS uses `6`) |
| `SCRAPE_CRON_MINUTE` | `0` | Minute for daily run (VPS uses `45`) |
| `GMAIL_USER` | — | Gmail sender address |
| `GMAIL_APP_PASSWORD` | — | Gmail app password (SMTP 587 STARTTLS) |
| `RECIPIENT_EMAIL` | — | Normal email address for failure alerts |
| `KINDLE_EMAIL` | — | Kindle "Send to Kindle" address |
| `KINDLE_ENABLED` | `true` | Enable Kindle delivery |
| `FAILURE_ALERTS_ENABLED` | `true` | Email alerts on failed/partial runs |
| `DB_BACKUP_KEEP` | `7` | Number of daily DB backups to keep |

## Directory Structure

```
├── app/
│   ├── worker.py            # Single process: scheduler + durable run loop
│   ├── orchestration.py     # execute_run: scrape → transcripts → digests → Kindle
│   ├── config.py            # Pydantic settings
│   ├── database.py          # SQLite init + CRUD
│   ├── rendering.py         # Markdown → HTML (used by Kindle EPUB)
│   ├── backups.py           # Daily SQLite backup + retention
│   ├── logging_setup.py     # Console + rotating file logging
│   ├── migrate.py           # Versioned SQLite migrations
│   ├── scraper/             # Feed/YouTube scraping + extraction
│   ├── summarizer/          # LLM summarisation + digest generation
│   ├── transcripts/         # YouTube transcript providers
│   ├── kindle/              # HTML → EPUB → email delivery
│   └── notifier/            # Failure alert email (Gmail SMTP)
├── prompts/                 # Prompt templates (see prompts/README.md)
├── scripts/                 # Manual/dev helpers
├── data/                    # SQLite DB, backups, logs, exports (gitignored)
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## Deployment

```bash
ssh root@your-vps-ip
cd /opt/personal-website
docker compose up -d --build
```

### Database migrations

The local and VPS databases are independent. Never copy the local SQLite
database over the VPS database. `docker compose up` runs the one-shot `migrate`
service first; it takes a timestamped backup when migrations are pending,
applies them transactionally, and starts the worker only after success.

```bash
docker compose stop worker
docker compose build
docker compose run --rm migrate
docker compose up -d
```

On-box daily backups are written to `data/backups/aggregator-YYYY-MM-DD.db`.

### YouTube transcript providers

YouTube discovery can succeed without a transcript provider, but videos cannot
be summarized until captions are retrieved. Configure at least one provider key
from `.env.example`. For local testing only, direct caption access can be enabled:

```dotenv
YOUTUBE_TRANSCRIPT_PROVIDERS=direct
```

Direct access is not recommended on a VPS because YouTube commonly blocks
datacenter addresses.

## How It Works

1. **Scheduler**: APScheduler enqueues the scheduled run in SQLite.
2. **Scrape**: RSS feeds and YouTube channels are fetched and stored.
3. **Summarize**: each article/video is summarized via LLM.
4. **Digest**: daily RSS and YouTube digests are generated for affected dates.
5. **Kindle**: yesterday's digests (plus updated older ones) are rendered to
   HTML → EPUB and emailed to the Kindle address.
6. **Backup**: a daily SQLite backup is written to `data/backups/`.

## License

MIT — built for one person, for life.
