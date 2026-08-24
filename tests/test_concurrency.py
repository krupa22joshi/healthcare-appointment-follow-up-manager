"""Proof that the booking engine cannot double-book a slot.

Each thread opens its own database session, exactly as a separate web request
would, and they all attack the same slot at the same instant.
"""
from concurrent.futures import ThreadPoolExecutor

from sqlmodel import Session, select

from app.database import engine
from app.models import Appointment, AppointmentStatus, Slot, SlotStatus
from app.services import booking


def first_free_slot(session: Session, doctor_id: int) -> Slot:
    return session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor_id)
        .where(Slot.status == SlotStatus.AVAILABLE)
        .order_by(Slot.start_at)
    ).first()


def test_only_one_patient_can_hold_a_slot(session, doctor, patients):
    """Twenty simultaneous holds on one slot: exactly one must win."""
    slot = first_free_slot(session, doctor.id)

    def attempt(patient_id: int) -> bool:
        with Session(engine) as own_session:
            try:
                booking.hold_slot(own_session, slot.id, patient_id)
                return True
            except booking.SlotUnavailable:
                return False

    with ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(attempt, [p.id for p in patients]))

    assert sum(outcomes) == 1, f"{sum(outcomes)} patients were given the same slot"

    session.expire_all()
    refreshed = session.get(Slot, slot.id)
    assert refreshed.status == SlotStatus.HELD


def test_only_one_booking_survives_a_race(session, doctor, patients):
    """Twenty simultaneous confirmations: one appointment, nineteen rejections."""
    slot = first_free_slot(session, doctor.id)

    def attempt(patient):
        with Session(engine) as own_session:
            fresh = own_session.get(type(patient), patient.id)
            try:
                booking.confirm_booking(
                    own_session, fresh, slot.id, "Race test",
                    {"symptoms": "Test symptoms for the concurrency check"},
                )
                return "booked"
            except booking.SlotUnavailable:
                return "rejected"
            except booking.BookingError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(attempt, patients))

    assert outcomes.count("booked") == 1, f"{outcomes.count('booked')} appointments were created"
    assert outcomes.count("rejected") == len(patients) - 1

    session.expire_all()
    appointments = session.exec(
        select(Appointment)
        .where(Appointment.slot_id == slot.id)
        .where(Appointment.status == AppointmentStatus.CONFIRMED)
    ).all()
    assert len(appointments) == 1
    assert session.get(Slot, slot.id).status == SlotStatus.BOOKED


def test_expired_hold_is_reclaimed(session, doctor, patients):
    """A hold that times out returns the slot to the pool."""
    from datetime import timedelta

    from app.clock import now

    slot = first_free_slot(session, doctor.id)
    booking.hold_slot(session, slot.id, patients[0].id)

    # Simulate the hold having been placed 20 minutes ago.
    held = session.get(Slot, slot.id)
    held.held_until = now() - timedelta(minutes=10)
    session.add(held)
    session.commit()

    # A different patient can now take it, without waiting for the sweeper.
    booking.hold_slot(session, slot.id, patients[1].id)
    session.expire_all()
    assert session.get(Slot, slot.id).held_by_patient_id == patients[1].id

    # And the sweeper releases anything still abandoned.
    stale = session.get(Slot, slot.id)
    stale.held_until = now() - timedelta(minutes=1)
    session.add(stale)
    session.commit()
    assert booking.expire_stale_holds(session) >= 1
    session.expire_all()
    assert session.get(Slot, slot.id).status == SlotStatus.AVAILABLE
