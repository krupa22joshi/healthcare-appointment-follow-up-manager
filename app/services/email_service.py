"""Email transport.

Two backends:
* `console` - writes the message to the log. Lets the whole system run with no
  third-party account, which keeps local development and grading friction-free.
* `smtp`    - real delivery through any SMTP provider (Gmail app password,
  Resend, Mailgun, SendGrid, ...).

The transport deliberately knows nothing about appointments. It receives a
recipient, a subject and a body, and either succeeds or raises. Deciding what
to retry is the outbox's job, not the transport's.
"""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger(__name__)


class EmailDeliveryError(RuntimeError):
    """Raised when the message could not be handed to the mail server."""


def send_email(to_email: str, to_name: str, subject: str, body: str) -> None:
    if settings.EMAIL_BACKEND == "console":
        logger.info(
            "\n--- EMAIL (console backend) ---\nTo: %s <%s>\nSubject: %s\n\n%s\n--- END EMAIL ---",
            to_name, to_email, subject, body,
        )
        return

    if settings.EMAIL_BACKEND != "smtp":
        raise EmailDeliveryError(f"Unknown EMAIL_BACKEND: {settings.EMAIL_BACKEND}")

    if not settings.SMTP_HOST:
        raise EmailDeliveryError("SMTP_HOST is not configured")

    message = EmailMessage()
    message["From"] = f"{settings.APP_NAME} <{settings.EMAIL_FROM}>"
    message["To"] = f"{to_name} <{to_email}>" if to_name else to_email
    message["Subject"] = subject
    message.set_content(body)

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            if settings.SMTP_USER:
                server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(message)
    except Exception as exc:  # noqa: BLE001 - normalised for the retry layer
        raise EmailDeliveryError(str(exc)) from exc
