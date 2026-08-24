"""Doctor discovery and availability (used by the patient portal)."""
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from app.clock import now
from app.database import get_session
from app.models import DoctorProfile, Slot, SlotStatus, User
from app.schemas import DoctorOut, SlotOut
from app.security import get_current_user

router = APIRouter(prefix="/api/doctors", tags=["doctors"])


@router.get("/specialisations", response_model=list[str])
def specialisations(session: Session = Depends(get_session), _: User = Depends(get_current_user)):
    rows = session.exec(
        select(DoctorProfile.specialisation).where(DoctorProfile.is_active == True).distinct()  # noqa: E712
    ).all()
    return sorted(rows)


@router.get("", response_model=list[DoctorOut])
def search_doctors(
    specialisation: Optional[str] = Query(None, description="Filter by specialisation"),
    name: Optional[str] = Query(None, description="Partial doctor name"),
    session: Session = Depends(get_session),
    _: User = Depends(get_current_user),
):
    statement = select(DoctorProfile, User).join(User, User.id == DoctorProfile.user_id).where(
        DoctorProfile.is_active == True  # noqa: E712
    )
    if specialisation:
        statement = statement.where(DoctorProfile.specialisation == specialisation)
    if name:
        statement = statement.where(User.full_name.ilike(f"%{name}%"))

    return [
        DoctorOut(
            id=doctor.id, user_id=doctor.user_id, full_name=user.full_name, email=user.email,
            specialisation=doctor.specialisation, qualification=doctor.qualification,
            bio=doctor.bio, consultation_fee=doctor.consultation_fee,
            working_days=doctor.weekday_list(), work_start=doctor.work_start,
            work_end=doctor.work_end, slot_duration_minutes=doctor.slot_duration_minutes,
            is_active=doctor.is_active,
        )
        for doctor, user in session.exec(statement)
    ]


@router.get("/{doctor_id}/slots", response_model=list[SlotOut])
def available_slots(
    doctor_id: int,
    from_date: Optional[date] = Query(None),
    to_date: Optional[date] = Query(None),
    session: Session = Depends(get_session),
    _: User = Depends(get_current_user),
):
    """Only genuinely bookable slots are returned.

    A slot held by another patient is excluded until the hold expires, so two
    people are far less likely to be shown the same time in the first place.
    Correctness still comes from the database constraints, not from this filter -
    this is a user-experience optimisation, not the safety mechanism.
    """
    doctor = session.get(DoctorProfile, doctor_id)
    if doctor is None or not doctor.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found.")

    current = now()
    start = datetime.combine(from_date, datetime.min.time()) if from_date else current
    end = (
        datetime.combine(to_date, datetime.min.time()) + timedelta(days=1)
        if to_date
        else current + timedelta(days=14)
    )

    rows = session.exec(
        select(Slot)
        .where(Slot.doctor_id == doctor_id)
        .where(Slot.start_at >= max(start, current))
        .where(Slot.start_at < end)
        .where(Slot.status.in_([SlotStatus.AVAILABLE, SlotStatus.HELD]))
        .order_by(Slot.start_at)
    ).all()

    return [
        SlotOut(id=s.id, doctor_id=s.doctor_id, start_at=s.start_at, end_at=s.end_at, status=s.status)
        for s in rows
        if s.status == SlotStatus.AVAILABLE or (s.held_until is not None and s.held_until <= current)
    ]
