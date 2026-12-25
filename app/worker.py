"""Single-process Kindle pipeline worker.

Runs the scheduler (enqueues the daily run) and the durable run loop in one
container. No web server: the worker is the single writer for scrape →
transcripts → summaries/digests → Kindle delivery → daily DB backup.
"""

import logging
import socket
import time

from apscheduler.schedulers.background import BackgroundScheduler

from app.backups import create_daily_backup
from app.config import settings
from app.database import claim_next_run, get_db, init_db
from app.logging_setup import configure_logging
from app.notifier import alerts
from app.orchestration import enqueue_scheduled_run, execute_run
from app.transcripts import process_pending_transcripts, _providers
from app.summarizer.service import run_summarization

logger = logging.getLogger(__name__)


def enqueue_daily_run() -> None:
    """Scheduler callback: create the daily run for the worker loop to claim."""
    logger.info("=" * 60)
    logger.info("DAILY JOB — enqueueing scheduled run")
    logger.info("=" * 60)
    try:
        run_id = enqueue_scheduled_run()
        logger.info("Enqueued scheduled run #%s; worker will execute it.", run_id)
    except Exception:
        logger.exception("Failed to enqueue scheduled run")
        alerts.send_alert(
            "[RSS Digest] Failed to enqueue daily run",
            "The scheduler could not enqueue today's run. Check data/logs/worker.log.",
        )
    logger.info("=" * 60)


def build_scheduler() -> BackgroundScheduler:
    """Build the daily cron scheduler (Asia/Kolkata)."""
    scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(
        enqueue_daily_run,
        "cron",
        hour=settings.scrape_cron_hour,
        minute=settings.scrape_cron_minute,
        id="daily_scrape_and_summarize",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    return scheduler


def backup_daily_db() -> None:
    """Best-effort daily DB backup; failures are logged and alerted."""
    try:
        create_daily_backup()
    except Exception as exc:
        logger.exception("Daily database backup failed")
        alerts.send_alert(
            "[RSS Digest] Database backup failed",
            f"Daily SQLite backup failed: {type(exc).__name__}: {exc}\n"
            "Check data/logs/worker.log.",
        )


def main() -> None:
    configure_logging()
    init_db()
    worker_id = socket.gethostname()
    logger.info("Worker %s started", worker_id)

    configured_providers = [provider.name for provider in _providers()]
    if configured_providers:
        logger.info("Transcript providers enabled: %s", ", ".join(configured_providers))
    else:
        logger.error(
            "No transcript provider is configured. YouTube jobs will retry but cannot complete. "
            "Set a provider API key or use YOUTUBE_TRANSCRIPT_PROVIDERS=direct for local testing."
        )

    backup_daily_db()

    scheduler = build_scheduler()
    scheduler.start()
    job = scheduler.get_job("daily_scrape_and_summarize")
    logger.info(
        "Scheduler started. Daily run at %02d:%02d IST. Next run: %s",
        settings.scrape_cron_hour,
        settings.scrape_cron_minute,
        job.next_run_time if job else "unknown",
    )

    try:
        while True:
            conn = get_db()
            try:
                run = claim_next_run(conn, worker_id, settings.worker_lease_minutes)
            finally:
                conn.close()
            if run:
                logger.info("Claimed run #%s (%s)", run["id"], run["trigger_type"])
                try:
                    execute_run(run)
                except Exception:
                    logger.exception("Unhandled error while executing run #%s", run["id"])
                finally:
                    backup_daily_db()
            else:
                transcript_stats = process_pending_transcripts()
                if transcript_stats["completed"]:
                    run_summarization()
                time.sleep(settings.worker_poll_seconds)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Worker shutting down")
    finally:
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    main()
