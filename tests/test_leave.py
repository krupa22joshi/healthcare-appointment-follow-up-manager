"""Doctor leave: existing bookings are cancelled and patients are notified."""
from sqlmodel import Session, select

from app.models import (
    Appointment,
    AppointmentStatus,
    Notification,
    Slot,
    SlotStatus,
)
from app.services import booking


def _book_first_available(session: Session, doctor, patient):
    slot = session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor.id)
        .where(Slot.status == SlotStatus.AVAILABLE)
        .order_by(Slot.start_at)
    ).first()
    appointment, *_ = booking.confirm_booking(
        session, patient, slot.id, "Checkup",
        {"symptoms": "Routine checkup, nothing acute"},
    )
    return appointment


def test_leave_cancels_the_appointment_on_that_date(session, doctor, patients):
    appointment = _book_first_available(session, doctor, patients[0])
    leave_date = appointment.start_at.date()

    booking.apply_doctor_leave(session, doctor, leave_date, "Doctor unwell")

    session.expire_all()
    refreshed = session.get(Appointment, appointment.id)
    assert refreshed.status == AppointmentStatus.CANCELLED


def test_leave_notifies_the_affected_patient_by_email(session, doctor, patients):
    appointment = _book_first_available(session, doctor, patients[0])
    leave_date = appointment.start_at.date()
    patient = patients[0]

    result = booking.apply_doctor_leave(session, doctor, leave_date, "Doctor unwell")

    assert patient.email in result["notified_patients"]
    queued = session.exec(
        select(Notification)
        .where(Notification.recipient_email == patient.email)
        .where(Notification.category == "cancellation")
    ).all()
    assert len(queued) == 1
    assert "unavailable" in queued[0].body.lower() or "cancelled" in queued[0].subject.lower()


def test_leave_releases_the_slot_then_blocks_it_so_nothing_new_can_be_booked(session, doctor, patients):
    appointment = _book_first_available(session, doctor, patients[0])
    leave_date = appointment.start_at.date()
    booked_slot_id = appointment.slot_id

    booking.apply_doctor_leave(session, doctor, leave_date, "Doctor unwell")

    session.expire_all()
    slot = session.get(Slot, booked_slot_id)
    assert slot.status == SlotStatus.BLOCKED

    other_patient = patients[1]
    try:
        booking.hold_slot(session, booked_slot_id, other_patient.id)
        held = True
    except booking.SlotUnavailable:
        held = False
    assert held is False


def test_leave_does_not_touch_appointments_on_other_dates(session, doctor, patients):
    slots_sorted = session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor.id)
        .where(Slot.status == SlotStatus.AVAILABLE)
        .order_by(Slot.start_at)
    ).all()
    same_day = slots_sorted[0].start_at.date()
    other_day_slot = next(s for s in slots_sorted if s.start_at.date() != same_day)

    kept_appointment, *_ = booking.confirm_booking(
        session, patients[0], other_day_slot.id, "Checkup",
        {"symptoms": "Routine checkup"},
    )

    booking.apply_doctor_leave(session, doctor, same_day, "Doctor unwell")

    session.expire_all()
    refreshed = session.get(Appointment, kept_appointment.id)
    assert refreshed.status == AppointmentStatus.CONFIRMED


def test_cannot_mark_the_same_doctor_on_leave_twice_for_the_same_date(session, doctor):
    leave_date = session.exec(
        select(Slot).where(Slot.doctor_id == doctor.id).order_by(Slot.start_at)
    ).first().start_at.date()

    booking.apply_doctor_leave(session, doctor, leave_date, "First reason")
    try:
        booking.apply_doctor_leave(session, doctor, leave_date, "Second reason")
        raised = False
    except booking.BookingError:
        raised = True
    assert raised is True


def test_removing_leave_reopens_the_blocked_slots(session, doctor):
    leave_date = session.exec(
        select(Slot).where(Slot.doctor_id == doctor.id).order_by(Slot.start_at)
    ).first().start_at.date()

    result = booking.apply_doctor_leave(session, doctor, leave_date, "Doctor unwell")
    reopened = booking.remove_doctor_leave(session, doctor, result["leave"].id)

    assert reopened == result["blocked_slots"]
    session.expire_all()
    day_slots = session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor.id)
        .where(Slot.start_at >= booking.datetime.combine(leave_date, booking.datetime.min.time()))
        .where(Slot.start_at < booking.datetime.combine(leave_date, booking.datetime.min.time()) + booking.timedelta(days=1))
    ).all()
    assert all(s.status != SlotStatus.BLOCKED for s in day_slots)
