"""Slot generation.

Slots are *materialised rows*, not computed on the fly from working hours.

Why: if availability were computed at read time, two patients could both be
told "10:00 is free" and the only defence against them both booking would be
application logic. By giving every bookable time its own row with a unique
constraint on (doctor_id, start_at), the database itself becomes the arbiter -
see services/booking.py.

Slots are generated for a rolling horizon (BOOKING_HORIZON_DAYS) whenever a
doctor is created or edited, and nightly by a background job.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from sqlmodel import Session, select

from app.clock import now
from app.config import settings
from app.models import DoctorProfile, LeaveDay, Slot, SlotStatus

logger = logging.getLogger(__name__)


def generate_slots_for_doctor(
    session: Session,
    doctor: DoctorProfile,
    horizon_days: int | None = None,
) -> int:
    """Create any missing future slots for this doctor. Idempotent."""
    horizon_days = horizon_days or settings.BOOKING_HORIZON_DAYS
    current = now()
    first_day: date = current.date()
    last_day: date = first_day + timedelta(days=horizon_days)

    if not doctor.is_active:
        return 0

    leave_dates = {
        row.leave_date
        for row in session.exec(
            select(LeaveDay)
            .where(LeaveDay.doctor_id == doctor.id)
            .where(LeaveDay.leave_date >= first_day)
        )
    }

    existing_starts = {
        row.start_at
        for row in session.exec(
            select(Slot)
            .where(Slot.doctor_id == doctor.id)
            .where(Slot.start_at >= current)
        )
    }

    working_days = set(doctor.weekday_list())
    duration = timedelta(minutes=doctor.slot_duration_minutes)
    created: list[Slot] = []

    day = first_day
    while day <= last_day:
        if day.weekday() in working_days and day not in leave_dates:
            cursor = datetime.combine(day, doctor.work_start)
            day_end = datetime.combine(day, doctor.work_end)
            while cursor + duration <= day_end:
                if cursor > current and cursor not in existing_starts:
                    created.append(
                        Slot(
                            doctor_id=doctor.id,
                            start_at=cursor,
                            end_at=cursor + duration,
                            status=SlotStatus.AVAILABLE,
                        )
                    )
                cursor += duration
        day += timedelta(days=1)

    for slot in created:
        session.add(slot)
    session.commit()

    if created:
        logger.info("Generated %s slots for doctor %s", len(created), doctor.id)
    return len(created)


def drop_unbooked_future_slots(session: Session, doctor_id: int) -> int:
    """Remove future slots nobody has taken.

    Used when a doctor's working hours change: booked and held slots are left
    alone (an existing patient's appointment is never silently destroyed), only
    untouched availability is cleared so it can be regenerated from the new hours.
    """
    slots = session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor_id)
        .where(Slot.start_at > now())
        .where(Slot.status.in_([SlotStatus.AVAILABLE, SlotStatus.BLOCKED]))
    ).all()
    for slot in slots:
        session.delete(slot)
    session.commit()
    return len(slots)


def regenerate_for_doctor(session: Session, doctor: DoctorProfile) -> int:
    """Called after a doctor profile is edited."""
    drop_unbooked_future_slots(session, doctor.id)
    return generate_slots_for_doctor(session, doctor)


def refresh_all_doctors(session: Session) -> int:
    """Nightly top-up so the booking horizon keeps rolling forward."""
    total = 0
    for doctor in session.exec(select(DoctorProfile).where(DoctorProfile.is_active == True)):  # noqa: E712
        total += generate_slots_for_doctor(session, doctor)
    return total
