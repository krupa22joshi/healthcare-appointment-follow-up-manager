"""The email outbox: queuing, due-selection, and retry/backoff on failure.

`process_outbox` is exercised directly (not through the scheduler) so the
test controls time and the simulated mail transport precisely.
"""
from datetime import timedelta

import pytest
from sqlmodel import delete, select

from app.clock import now
from app.models import Notification, NotificationStatus
from app.services import email_service, notifications
from app.jobs import scheduler


@pytest.fixture(autouse=True)
def clean_outbox(session):
    """Other test files book appointments and queue their own notifications
    into this same shared test database. Since `process_outbox` and
    `due_notifications` both work off a small `limit`, leftover rows from
    earlier tests would starve out the ones this file is asserting on - so
    each test here starts from an empty outbox.
    """
    session.exec(delete(Notification))
    session.commit()


def test_queue_email_creates_a_pending_row_due_immediately(session):
    notification = notifications.queue_email(
        session, recipient_email="a@example.test", recipient_name="A",
        subject="Subject", body="Body", category="general",
    )
    session.commit()

    assert notification.status == NotificationStatus.PENDING
    assert notification.next_attempt_at <= now()


def test_due_notifications_excludes_ones_scheduled_in_the_future(session):
    notifications.queue_email(
        session, recipient_email="due@example.test", recipient_name="Due",
        subject="s", body="b", category="general",
    )
    future = notifications.queue_email(
        session, recipient_email="future@example.test", recipient_name="Future",
        subject="s", body="b", category="general",
    )
    future.next_attempt_at = now() + timedelta(hours=1)
    session.add(future)
    session.commit()

    due = notifications.due_notifications(session)
    emails = {n.recipient_email for n in due}
    assert "due@example.test" in emails
    assert "future@example.test" not in emails


def test_backoff_delay_grows_exponentially_and_is_capped():
    assert notifications.backoff_delay(1) == timedelta(minutes=1)
    assert notifications.backoff_delay(2) == timedelta(minutes=2)
    assert notifications.backoff_delay(3) == timedelta(minutes=4)
    assert notifications.backoff_delay(10) == timedelta(minutes=30)  # capped


def test_process_outbox_marks_a_successful_send_as_sent(session, monkeypatch):
    monkeypatch.setattr(scheduler, "send_email", lambda *a, **k: None)
    notifications.queue_email(
        session, recipient_email="ok@example.test", recipient_name="Ok",
        subject="s", body="b", category="general",
    )
    session.commit()

    scheduler.process_outbox()

    sent = session.exec(
        select(Notification).where(Notification.recipient_email == "ok@example.test")
    ).first()
    session.refresh(sent)
    assert sent.status == NotificationStatus.SENT
    assert sent.sent_at is not None


def test_process_outbox_retries_a_failed_send_with_backoff(session, monkeypatch):
    def always_fails(*a, **k):
        raise email_service.EmailDeliveryError("SMTP server unreachable")

    monkeypatch.setattr(scheduler, "send_email", always_fails)
    notification = notifications.queue_email(
        session, recipient_email="fails@example.test", recipient_name="Fails",
        subject="s", body="b", category="general",
    )
    session.commit()
    notification_id = notification.id

    before = now()
    scheduler.process_outbox()

    session.expire_all()
    retried = session.get(Notification, notification_id)
    assert retried.status == NotificationStatus.FAILED
    assert retried.attempts == 1
    assert retried.next_attempt_at > before  # backed off into the future
    assert "unreachable" in retried.last_error


def test_notification_is_marked_dead_after_exhausting_all_attempts(session, monkeypatch):
    def always_fails(*a, **k):
        raise email_service.EmailDeliveryError("permanent failure")

    monkeypatch.setattr(scheduler, "send_email", always_fails)
    notification = notifications.queue_email(
        session, recipient_email="dead@example.test", recipient_name="Dead",
        subject="s", body="b", category="general",
    )
    notification.attempts = 4  # one short of NOTIFICATION_MAX_ATTEMPTS (5)
    session.add(notification)
    session.commit()
    notification_id = notification.id

    scheduler.process_outbox()

    session.expire_all()
    dead = session.get(Notification, notification_id)
    assert dead.attempts == 5
    assert dead.status == NotificationStatus.DEAD


def test_console_backend_never_raises(capfd):
    """The default backend used for local dev/testing must always succeed."""
    email_service.send_email("someone@example.test", "Someone", "Subject", "Body")
