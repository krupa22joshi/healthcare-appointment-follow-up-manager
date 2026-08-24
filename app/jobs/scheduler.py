"""Background jobs.

APScheduler is used rather than Celery because this application needs periodic
sweeps, not a distributed task queue: there is no fan-out, no long-running work
and no need to survive a queue broker. Every job is written to be *idempotent*
and to take its work from the database, so running it twice, or restarting the
process halfway through, is harmless.

If the clinic grew to several web workers, the jobs would move to a single
worker process (or gain a database advisory lock) - the job bodies would not
have to change, which is the point of keeping their state in the database.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlmodel import select

from app.clock import now
from app.config import settings
from app.database import session_scope
from app.models import (
    Appointment,
    AppointmentStatus,
    DoctorProfile,
    MedicationReminder,
    NotificationStatus,
    Prescription,
    User,
)
from app.services import booking, notifications, slots
from app.services.email_service import send_email

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 1. Drain the email outbox, with exponential backoff
# --------------------------------------------------------------------------- #
def process_outbox() -> None:
    with session_scope() as session:
        pending = notifications.due_notifications(session, limit=25)
        for message in pending:
            message.attempts += 1
            try:
                send_email(
                    message.recipient_email, message.recipient_name,
                    message.subject, message.body,
                )
            except Exception as exc:  # noqa: BLE001
                message.last_error = str(exc)[:1000]
                if message.attempts >= settings.NOTIFICATION_MAX_ATTEMPTS:
                    message.status = NotificationStatus.DEAD
                    logger.error(
                        "Notification %s permanently failed after %s attempts: %s",
                        message.id, message.attempts, exc,
                    )
                else:
                    message.status = NotificationStatus.FAILED
                    message.next_attempt_at = now() + notifications.backoff_delay(message.attempts)
                    logger.warning(
                        "Notification %s attempt %s failed, retrying at %s",
                        message.id, message.attempts, message.next_attempt_at,
                    )
            else:
                message.status = NotificationStatus.SENT
                message.sent_at = now()
                message.last_error = ""
            session.add(message)
        if pending:
            session.commit()


# --------------------------------------------------------------------------- #
# 2. Release abandoned slot holds
# --------------------------------------------------------------------------- #
def release_expired_holds() -> None:
    with session_scope() as session:
        booking.expire_stale_holds(session)


# --------------------------------------------------------------------------- #
# 3. Appointment reminders
# --------------------------------------------------------------------------- #
def send_appointment_reminders() -> None:
    current = now()
    window_end = current + timedelta(hours=settings.REMINDER_LEAD_HOURS)

    with session_scope() as session:
        upcoming = session.exec(
            select(Appointment)
            .where(Appointment.status == AppointmentStatus.CONFIRMED)
            .where(Appointment.reminder_sent == False)  # noqa: E712
            .where(Appointment.start_at > current)
            .where(Appointment.start_at <= window_end)
        ).all()

        for appointment in upcoming:
            patient = session.get(User, appointment.patient_id)
            doctor = session.get(DoctorProfile, appointment.doctor_id)
            doctor_user = session.get(User, doctor.user_id)

            subject, body = notifications.appointment_reminder(
                patient.full_name, doctor_user.full_name, appointment.start_at, is_patient=True
            )
            notifications.queue_email(
                session, recipient_email=patient.email, recipient_name=patient.full_name,
                subject=subject, body=body, category="reminder", appointment_id=appointment.id,
            )

            subject, body = notifications.appointment_reminder(
                doctor_user.full_name, patient.full_name, appointment.start_at, is_patient=False
            )
            notifications.queue_email(
                session, recipient_email=doctor_user.email, recipient_name=doctor_user.full_name,
                subject=subject, body=body, category="reminder", appointment_id=appointment.id,
            )

            # The flag is what makes this job idempotent.
            appointment.reminder_sent = True
            session.add(appointment)

        if upcoming:
            session.commit()
            logger.info("Queued reminders for %s appointments", len(upcoming))


# --------------------------------------------------------------------------- #
# 4. Medication reminders
# --------------------------------------------------------------------------- #
def send_medication_reminders() -> None:
    current = now()
    with session_scope() as session:
        due = session.exec(
            select(MedicationReminder)
            .where(MedicationReminder.queued == False)  # noqa: E712
            .where(MedicationReminder.due_at <= current)
            .where(MedicationReminder.due_at > current - timedelta(hours=6))
            .limit(200)
        ).all()

        for reminder in due:
            prescription = session.get(Prescription, reminder.prescription_id)
            patient = session.get(User, reminder.patient_id)
            if prescription is None or patient is None:
                reminder.queued = True
                session.add(reminder)
                continue

            subject, body = notifications.medication_reminder(
                patient.full_name, prescription.medicine_name,
                prescription.dosage, prescription.instructions,
            )
            notifications.queue_email(
                session, recipient_email=patient.email, recipient_name=patient.full_name,
                subject=subject, body=body, category="medication_reminder",
                appointment_id=prescription.appointment_id,
            )
            reminder.queued = True
            session.add(reminder)

        if due:
            session.commit()
            logger.info("Queued %s medication reminders", len(due))


# --------------------------------------------------------------------------- #
# 5. Keep the booking horizon rolling
# --------------------------------------------------------------------------- #
def top_up_slots() -> None:
    with session_scope() as session:
        created = slots.refresh_all_doctors(session)
        if created:
            logger.info("Nightly slot top-up created %s slots", created)


# --------------------------------------------------------------------------- #
# Wiring
# --------------------------------------------------------------------------- #
def start_scheduler() -> BackgroundScheduler | None:
    if not settings.ENABLE_SCHEDULER:
        logger.info("Scheduler disabled by configuration")
        return None

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(process_outbox, "interval", seconds=30, id="outbox", max_instances=1)
    scheduler.add_job(release_expired_holds, "interval", minutes=1, id="holds", max_instances=1)
    scheduler.add_job(send_appointment_reminders, "interval", minutes=15, id="reminders", max_instances=1)
    scheduler.add_job(send_medication_reminders, "interval", minutes=10, id="medication", max_instances=1)
    scheduler.add_job(top_up_slots, "cron", hour=1, minute=0, id="slots", max_instances=1)
    scheduler.start()
    logger.info("Background scheduler started with %s jobs", len(scheduler.get_jobs()))
    return scheduler
