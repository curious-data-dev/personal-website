"""Pipeline failure alerts (best-effort plain-text emails).

Sent to ``settings.recipient_email``. Alert failures are logged and swallowed
so a broken SMTP path can never fail the pipeline run itself.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.notifier.emailer import send_email

logger = logging.getLogger(__name__)

_IST = timezone(timedelta(hours=5, minutes=30))


def _ist_now() -> str:
    return datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _format_detail(value, limit: int = 6000) -> str:
    try:
        text = json.dumps(value, indent=2, default=str)
    except Exception:
        text = str(value)
    if len(text) > limit:
        text = text[:limit] + "\n… (truncated)"
    return text


def send_alert(subject: str, body: str) -> bool:
    """Send a plain-text alert; never raises."""
    if not settings.failure_alerts_enabled:
        logger.info("Failure alerts disabled; skipping alert: %s", subject)
        return False
    try:
        return send_email(subject, body, recipient=settings.recipient_email)
    except Exception:
        logger.exception("Failed to send failure alert: %s", subject)
        return False


def send_run_alert(
    run_id: int,
    status: str,
    *,
    errors: list | None = None,
    counters: dict | None = None,
    stage: str | None = None,
) -> bool:
    """Email a run failure/partial summary."""
    subject = f"[RSS Digest] Run #{run_id} {status}"
    lines = [
        f"Daily pipeline run #{run_id} finished with status: {status}",
        f"Time: {_ist_now()}",
    ]
    if stage:
        lines.append(f"Stage: {stage}")
    lines.append("")
    lines.append("Errors:")
    lines.append(_format_detail(errors or []))
    lines.append("")
    lines.append("Counters:")
    lines.append(_format_detail(counters or {}))
    lines.append("")
    lines.append(
        "Check the worker log at data/logs/worker.log and the SQLite runs table "
        "for details."
    )
    return send_alert(subject, "\n".join(lines))
