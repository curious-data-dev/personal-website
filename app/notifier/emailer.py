"""Plain-text email delivery via Gmail SMTP (STARTTLS on port 587).

Used for pipeline failure alerts sent to ``settings.recipient_email``.
Port 465/implicit-SSL is blocked from the VPS (see app/kindle/emailer.py).
"""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587


def send_email(subject: str, body: str, *, recipient: str | None = None) -> bool:
    """Send one plain-text email. Returns True when sent successfully."""
    recipient = recipient or settings.recipient_email

    if not all([settings.gmail_user, settings.gmail_app_password, recipient]):
        logger.warning(
            "Alert email not configured (gmail_user / gmail_app_password / "
            "recipient_email missing) — skipping send"
        )
        return False

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.gmail_user
        msg["To"] = recipient
        msg.set_content(body or "")

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=60) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            server.login(settings.gmail_user, settings.gmail_app_password)
            server.send_message(msg)

        logger.info("Alert email sent to %s: %s", recipient, subject)
        return True

    except Exception as e:
        logger.error("Failed to send alert email '%s': %s", subject, e)
        return False
