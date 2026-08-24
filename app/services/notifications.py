"""Transactional outbox for outbound email.

Why an outbox instead of sending inline
---------------------------------------
Sending email inside the booking request would mean the request either blocks
on a slow mail server, or the booking succeeds while the email is silently
lost. Instead the booking transaction writes a `notification` row. The row and
the appointment commit together - so they cannot disagree - and a background
worker drains the table with exponential backoff. If the mail provider is down
for ten minutes, nothing is lost; the rows simply stay `pending`.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select

from app.clock import now
from app.config import settings
from app.models import Notification, NotificationStatus

FMT = "%A %d %B %Y at %H:%M"


def queue_email(
    session: Session,
    *,
    recipient_email: str,
    recipient_name: str,
    subject: str,
    body: str,
    category: str = "general",
    appointment_id: Optional[int] = None,
) -> Notification:
    """Add a message to the outbox. The caller controls the commit."""
    notification = Notification(
        recipient_email=recipient_email,
        recipient_name=recipient_name,
        subject=subject,
        body=body.strip(),
        category=category,
        appointment_id=appointment_id,
        status=NotificationStatus.PENDING,
        next_attempt_at=now(),
    )
    session.add(notification)
    return notification


def backoff_delay(attempts: int) -> timedelta:
    """Exponential backoff: 1, 2, 4, 8, 16 minutes, capped."""
    return timedelta(minutes=min(2 ** max(attempts - 1, 0), 30))


def due_notifications(session: Session, limit: int = 25) -> list[Notification]:
    current = now()
    statement = (
        select(Notification)
        .where(Notification.status.in_([NotificationStatus.PENDING, NotificationStatus.FAILED]))
        .where(Notification.next_attempt_at <= current)
        .order_by(Notification.next_attempt_at)
        .limit(limit)
    )
    return list(session.exec(statement))


# --------------------------------------------------------------------------- #
# Message bodies
# --------------------------------------------------------------------------- #
def booking_confirmation_patient(patient_name, doctor_name, specialisation, start_at, fee) -> tuple[str, str]:
    subject = f"Appointment confirmed - Dr {doctor_name} on {start_at.strftime('%d %b %Y, %H:%M')}"
    body = f"""Hello {patient_name},

Your appointment is confirmed.

  Doctor        : Dr {doctor_name} ({specialisation})
  Date and time : {start_at.strftime(FMT)}
  Consultation  : {fee}

Your symptom form has been shared with the doctor so they can prepare before you arrive.
Please arrive 10 minutes early. If you need to cancel, do it from your patient portal.

{settings.APP_NAME}"""
    return subject, body


def booking_confirmation_doctor(doctor_name, patient_name, start_at, urgency, chief_complaint) -> tuple[str, str]:
    subject = f"New appointment - {patient_name} on {start_at.strftime('%d %b %Y, %H:%M')} [{urgency} urgency]"
    body = f"""Hello Dr {doctor_name},

A new appointment has been booked.

  Patient       : {patient_name}
  Date and time : {start_at.strftime(FMT)}
  Urgency       : {urgency}
  Chief complaint: {chief_complaint}

The full pre-visit briefing is on your doctor portal.

{settings.APP_NAME}"""
    return subject, body


def appointment_reminder(name, other_party, start_at, is_patient: bool) -> tuple[str, str]:
    who = f"Dr {other_party}" if is_patient else other_party
    subject = f"Reminder: appointment {start_at.strftime('%d %b %Y at %H:%M')}"
    body = f"""Hello {name},

This is a reminder of your appointment with {who}.

  Date and time : {start_at.strftime(FMT)}

{settings.APP_NAME}"""
    return subject, body


def cancellation(name, other_party, start_at, reason, is_patient: bool) -> tuple[str, str]:
    who = f"Dr {other_party}" if is_patient else other_party
    subject = f"Appointment cancelled - {start_at.strftime('%d %b %Y, %H:%M')}"
    body = f"""Hello {name},

Your appointment with {who} on {start_at.strftime(FMT)} has been cancelled.

  Reason: {reason or 'not specified'}

{'You can book another slot from your patient portal.' if is_patient else 'The slot has been released.'}

{settings.APP_NAME}"""
    return subject, body


def leave_cancellation(patient_name, doctor_name, start_at, reason) -> tuple[str, str]:
    subject = f"Important: your appointment on {start_at.strftime('%d %b %Y')} has been cancelled"
    body = f"""Hello {patient_name},

We are sorry - Dr {doctor_name} is unavailable on {start_at.strftime('%A %d %B %Y')}, so your
appointment at {start_at.strftime('%H:%M')} has had to be cancelled.

  Reason: {reason or 'doctor unavailable'}

Please log in to the patient portal to choose a new slot. If your problem is urgent,
call the clinic and we will fit you in with another doctor.

{settings.APP_NAME}"""
    return subject, body


def reschedule(name, other_party, old_start, new_start, is_patient: bool) -> tuple[str, str]:
    who = f"Dr {other_party}" if is_patient else other_party
    subject = f"Appointment moved to {new_start.strftime('%d %b %Y, %H:%M')}"
    body = f"""Hello {name},

Your appointment with {who} has been moved.

  Was : {old_start.strftime(FMT)}
  Now : {new_start.strftime(FMT)}

Your calendar entry has been updated.

{settings.APP_NAME}"""
    return subject, body


def medication_reminder(patient_name, medicine, dosage, instructions) -> tuple[str, str]:
    subject = f"Time for your {medicine}"
    body = f"""Hello {patient_name},

It is time to take your medication.

  Medicine : {medicine} {dosage}
  Note     : {instructions or 'as directed by your doctor'}

{settings.APP_NAME}"""
    return subject, body


def post_visit_summary_email(patient_name, doctor_name, summary, schedule, steps) -> tuple[str, str]:
    subject = f"Your visit summary from Dr {doctor_name}"
    meds = "\n".join(f"  - {line}" for line in schedule) or "  - No medication was prescribed."
    todo = "\n".join(f"  - {line}" for line in steps)
    body = f"""Hello {patient_name},

Here is a summary of your visit with Dr {doctor_name}.

{summary}

Your medication schedule:
{meds}

Next steps:
{todo}

{settings.APP_NAME}"""
    return subject, body
