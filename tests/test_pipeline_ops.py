"""Tests for Kindle-only pipeline operations: alerts, backups, logging, worker."""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import app.orchestration as orchestration
from app import backups
from app.config import settings
from app.logging_setup import configure_logging
from app.notifier import alerts
from app.notifier import emailer


# ---------------------------------------------------------------------------
# Failure alert emailer
# ---------------------------------------------------------------------------


class _FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls = []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.calls.append(("send", msg))


def test_send_email_uses_starttls_587(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr(settings, "gmail_user", "sender@gmail.com")
    monkeypatch.setattr(settings, "gmail_app_password", "app-pass")
    monkeypatch.setattr(settings, "recipient_email", "reader@example.com")
    monkeypatch.setattr(emailer.smtplib, "SMTP", _FakeSMTP)

    assert emailer.send_email("Test subject", "Test body") is True

    smtp = _FakeSMTP.instances[-1]
    assert smtp.host == "smtp.gmail.com"
    assert smtp.port == 587
    assert "starttls" in smtp.calls
    assert ("login", "sender@gmail.com", "app-pass") in smtp.calls
    sent = next(c[1] for c in smtp.calls if isinstance(c, tuple) and c[0] == "send")
    assert sent["To"] == "reader@example.com"
    assert sent["Subject"] == "Test subject"


def test_send_email_returns_false_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "recipient_email", "")
    monkeypatch.setattr(settings, "gmail_user", "")
    monkeypatch.setattr(settings, "gmail_app_password", "")
    assert emailer.send_email("S", "B") is False


def test_send_alert_respects_toggle_and_never_raises(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send_email", lambda *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr(settings, "failure_alerts_enabled", True)
    assert alerts.send_alert("S", "B") is True
    assert sent

    monkeypatch.setattr(settings, "failure_alerts_enabled", False)
    assert alerts.send_alert("S2", "B2") is False

    def boom(*a, **k):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(settings, "failure_alerts_enabled", True)
    monkeypatch.setattr(alerts, "send_email", boom)
    assert alerts.send_alert("S3", "B3") is False


def test_send_run_alert_subject_and_body(monkeypatch):
    captured = {}

    def fake_send_alert(subject, body):
        captured["subject"] = subject
        captured["body"] = body
        return True

    monkeypatch.setattr(alerts, "send_alert", fake_send_alert)
    assert alerts.send_run_alert(
        7,
        "partial",
        errors=[{"branch": "rss", "error": "feed failed"}],
        counters={"rss": {"articles_new": 2}},
        stage="complete",
    ) is True
    assert captured["subject"] == "[RSS Digest] Run #7 partial"
    assert "feed failed" in captured["body"]
    assert "articles_new" in captured["body"]


# ---------------------------------------------------------------------------
# Orchestration alerts
# ---------------------------------------------------------------------------


def _setup_run(isolated_db):
    conn = isolated_db.get_db()
    try:
        conn.execute(
            "INSERT INTO sources(name, feed_url, source_type, is_active) "
            "VALUES ('Feed', 'http://feed', 'rss', 1)"
        )
        conn.commit()
        run_id = isolated_db.create_run(conn, "scheduled")
        run = isolated_db.get_run(conn, run_id)
    finally:
        conn.close()
    return run_id, run


def _patch_execute(monkeypatch, *, scrape=None, summary=None, kindle=None):
    """Patch orchestration collaborators; capture alerts."""
    alerts_sent = []

    if scrape is None:
        scrape = lambda *a, **k: {"articles_new": 0, "errors": []}
    if summary is None:
        summary = lambda *a, **k: {
            "articles_processed": 0,
            "digest_failed": 0,
            "digests_regenerated": {"rss": [], "youtube": []},
        }
    if kindle is None:
        kindle = lambda *a, **k: {"enabled": True, "results": []}

    monkeypatch.setattr(orchestration, "run_scrape", scrape)
    monkeypatch.setattr(orchestration, "run_youtube_scrape", lambda *a, **k: {"videos_new": 0, "errors": []})
    monkeypatch.setattr(orchestration, "process_pending_transcripts", lambda *a, **k: {})
    monkeypatch.setattr(orchestration, "run_summarization", summary)

    from app.kindle import service as kindle_service
    monkeypatch.setattr(kindle_service, "send_digests_to_kindle", kindle)
    monkeypatch.setattr(
        orchestration.alerts,
        "send_run_alert",
        lambda run_id, status, **kw: alerts_sent.append((run_id, status, kw)) or True,
    )
    return alerts_sent


def test_execute_run_partial_scrape_error_sends_alert(isolated_db, monkeypatch):
    run_id, run = _setup_run(isolated_db)
    sent = _patch_execute(
        monkeypatch,
        scrape=lambda *a, **k: {
            "articles_new": 0,
            "errors": [{"feed": "Feed", "error": "timeout"}],
        },
    )

    orchestration.execute_run(run)

    assert len(sent) == 1
    _, status, kw = sent[0]
    assert status == "partial"
    assert any(e.get("branch") == "rss" for e in kw["errors"])
    conn = isolated_db.get_db()
    try:
        assert conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0] == "partial"
    finally:
        conn.close()


def test_execute_run_digest_failure_sends_alert(isolated_db, monkeypatch):
    run_id, run = _setup_run(isolated_db)
    sent = _patch_execute(
        monkeypatch,
        summary=lambda *a, **k: {
            "articles_processed": 1,
            "digest_failed": 1,
            "digests_regenerated": {"rss": [], "youtube": []},
        },
    )

    orchestration.execute_run(run)

    assert len(sent) == 1
    _, status, kw = sent[0]
    assert status == "partial"
    assert any(e.get("branch") == "digest" for e in kw["errors"])


def test_execute_run_missing_rss_digest_sends_alert(isolated_db, monkeypatch):
    run_id, run = _setup_run(isolated_db)
    sent = _patch_execute(
        monkeypatch,
        kindle=lambda *a, **k: {
            "enabled": True,
            "results": [
                {"type": "rss", "date": "2026-12-24", "status": "skipped", "reason": "no digest"},
                {"type": "youtube", "date": "2026-12-24", "status": "skipped", "reason": "no digest"},
            ],
        },
    )

    orchestration.execute_run(run)

    assert len(sent) == 1
    _, status, kw = sent[0]
    assert status == "partial"
    errors = kw["errors"]
    assert any("RSS digest" in e.get("error", "") for e in errors)
    # Missing YouTube digest alone is normal (some days have no videos).
    assert not any("YouTube" in e.get("error", "") for e in errors)


def test_execute_run_kindle_exception_sends_alert(isolated_db, monkeypatch):
    run_id, run = _setup_run(isolated_db)

    def boom(*a, **k):
        raise RuntimeError("smtp unavailable")

    sent = _patch_execute(monkeypatch, kindle=boom)

    orchestration.execute_run(run)

    assert len(sent) == 1
    _, status, kw = sent[0]
    assert status == "partial"
    assert any(e.get("branch") == "kindle" and "smtp unavailable" in e.get("error", "") for e in kw["errors"])


def test_execute_run_catastrophic_failure_marks_failed_and_alerts(isolated_db, monkeypatch):
    run_id, run = _setup_run(isolated_db)
    sent = _patch_execute(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("scrape exploded")

    monkeypatch.setattr(orchestration, "run_scrape", boom)

    orchestration.execute_run(run)

    assert len(sent) == 1
    _, status, kw = sent[0]
    assert status == "failed"
    assert any(e.get("branch") == "orchestration" for e in kw["errors"])
    conn = isolated_db.get_db()
    try:
        assert conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0] == "failed"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Daily DB backups
# ---------------------------------------------------------------------------


def _make_db(path: Path, value: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS t(v TEXT)")
        conn.execute("DELETE FROM t")
        conn.execute("INSERT INTO t(v) VALUES (?)", (value,))
        conn.commit()
    finally:
        conn.close()


def _read_value(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT v FROM t").fetchone()[0]
    finally:
        conn.close()


def test_create_daily_backup_overwrites_same_day_and_prunes(tmp_path):
    db = tmp_path / "aggregator.db"
    backup_dir = tmp_path / "backups"
    _make_db(db, "v1")

    day1 = datetime(2026, 12, 23, tzinfo=timezone.utc)
    day2 = datetime(2026, 12, 24, tzinfo=timezone.utc)
    day3 = datetime(2026, 12, 25, tzinfo=timezone.utc)

    p1 = backups.create_daily_backup(db_path=db, backup_dir=backup_dir, keep=2, now=day1)
    assert p1 and p1.name == "aggregator-2026-12-23.db"
    assert _read_value(p1) == "v1"

    # Same IST day is overwritten with the latest content.
    _make_db(db, "v2")
    p1b = backups.create_daily_backup(db_path=db, backup_dir=backup_dir, keep=2, now=day1)
    assert p1b == p1
    assert _read_value(p1b) == "v2"

    backups.create_daily_backup(db_path=db, backup_dir=backup_dir, keep=2, now=day2)
    backups.create_daily_backup(db_path=db, backup_dir=backup_dir, keep=2, now=day3)
    files = sorted(p.name for p in backup_dir.glob("aggregator-*.db"))
    assert files == ["aggregator-2026-12-24.db", "aggregator-2026-12-25.db"]


def test_create_daily_backup_missing_source_returns_none(tmp_path):
    assert backups.create_daily_backup(db_path=tmp_path / "missing.db", backup_dir=tmp_path / "b") is None


# ---------------------------------------------------------------------------
# Persistent rotating logging
# ---------------------------------------------------------------------------


def test_configure_logging_writes_persistent_file(tmp_path):
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    try:
        configure_logging(log_dir=tmp_path)
        log = logging.getLogger("test.pipeline.ops")
        log.info("hello persistent log")
        for handler in root.handlers:
            handler.flush()
        content = (tmp_path / "worker.log").read_text(encoding="utf-8")
        assert "hello persistent log" in content
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in old_handlers:
            root.addHandler(handler)


# ---------------------------------------------------------------------------
# Worker scheduler
# ---------------------------------------------------------------------------


def test_worker_builds_daily_scheduler_job(monkeypatch):
    from app import worker

    monkeypatch.setattr(settings, "scrape_cron_hour", 6)
    monkeypatch.setattr(settings, "scrape_cron_minute", 45)
    scheduler = worker.build_scheduler()
    job = scheduler.get_job("daily_scrape_and_summarize")
    assert job is not None
    assert job.func is worker.enqueue_daily_run
    trigger = str(job.trigger)
    assert "hour='6'" in trigger
    assert "minute='45'" in trigger
