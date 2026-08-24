"""Admin portal API: doctor profiles, leave management, outbox monitoring."""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, func, select

from app.clock import now
from app.database import get_session
from app.models import (
    Appointment,
    AppointmentStatus,
    DoctorProfile,
    LeaveDay,
    Notification,
    NotificationStatus,
    Role,
    Slot,
    SlotStatus,
    User,
)
from app.schemas import (
    DoctorCreate,
    DoctorOut,
    DoctorUpdate,
    LeaveCreate,
    LeaveOut,
    LeaveResult,
)
from app.security import get_user_by_email, hash_password, require_role
from app.services import booking, slots as slot_service

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_role(Role.ADMIN))])


def to_doctor_out(session: Session, doctor: DoctorProfile) -> DoctorOut:
    user = session.get(User, doctor.user_id)
    return DoctorOut(
        id=doctor.id, user_id=doctor.user_id, full_name=user.full_name, email=user.email,
        specialisation=doctor.specialisation, qualification=doctor.qualification,
        bio=doctor.bio, consultation_fee=doctor.consultation_fee,
        working_days=doctor.weekday_list(), work_start=doctor.work_start,
        work_end=doctor.work_end, slot_duration_minutes=doctor.slot_duration_minutes,
        is_active=doctor.is_active,
    )


@router.post("/doctors", response_model=DoctorOut, status_code=status.HTTP_201_CREATED)
def create_doctor(payload: DoctorCreate, session: Session = Depends(get_session)):
    """Create the login and the profile, then generate the booking horizon."""
    if get_user_by_email(session, payload.email):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with that email already exists.")
    if payload.work_start >= payload.work_end:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Working hours end before they start.")

    user = User(
        email=payload.email.lower().strip(),
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        phone=payload.phone,
        role=Role.DOCTOR,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    doctor = DoctorProfile(
        user_id=user.id,
        specialisation=payload.specialisation.strip(),
        qualification=payload.qualification,
        bio=payload.bio,
        consultation_fee=payload.consultation_fee,
        working_days=",".join(str(d) for d in payload.working_days),
        work_start=payload.work_start,
        work_end=payload.work_end,
        slot_duration_minutes=payload.slot_duration_minutes,
    )
    session.add(doctor)
    session.commit()
    session.refresh(doctor)

    slot_service.generate_slots_for_doctor(session, doctor)
    return to_doctor_out(session, doctor)


@router.get("/doctors", response_model=list[DoctorOut])
def list_doctors(session: Session = Depends(get_session)):
    return [to_doctor_out(session, d) for d in session.exec(select(DoctorProfile))]


@router.patch("/doctors/{doctor_id}", response_model=DoctorOut)
def update_doctor(doctor_id: int, payload: DoctorUpdate, session: Session = Depends(get_session)):
    doctor = session.get(DoctorProfile, doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found.")

    data = payload.model_dump(exclude_unset=True)
    schedule_changed = any(
        key in data for key in ("working_days", "work_start", "work_end", "slot_duration_minutes", "is_active")
    )
    if "working_days" in data and data["working_days"] is not None:
        doctor.working_days = ",".join(str(d) for d in sorted(set(data.pop("working_days"))))
    for key, value in data.items():
        if value is not None:
            setattr(doctor, key, value)

    if doctor.work_start >= doctor.work_end:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Working hours end before they start.")

    session.add(doctor)
    session.commit()
    session.refresh(doctor)

    if schedule_changed:
        # Existing appointments are never destroyed; only free slots are rebuilt.
        slot_service.regenerate_for_doctor(session, doctor)
    return to_doctor_out(session, doctor)


# --------------------------------------------------------------------------- #
# Leave
# --------------------------------------------------------------------------- #
@router.get("/doctors/{doctor_id}/leave", response_model=list[LeaveOut])
def list_leave(doctor_id: int, session: Session = Depends(get_session)):
    rows = session.exec(
        select(LeaveDay).where(LeaveDay.doctor_id == doctor_id).order_by(LeaveDay.leave_date)
    )
    return [LeaveOut(id=r.id, doctor_id=r.doctor_id, leave_date=r.leave_date, reason=r.reason) for r in rows]


@router.post("/doctors/{doctor_id}/leave", response_model=LeaveResult, status_code=status.HTTP_201_CREATED)
def add_leave(doctor_id: int, payload: LeaveCreate, session: Session = Depends(get_session)):
    """Mark a leave day and handle the conflict with existing bookings."""
    doctor = session.get(DoctorProfile, doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found.")
    if payload.leave_date < now().date():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Leave cannot be recorded for a past date.")

    try:
        result = booking.apply_doctor_leave(session, doctor, payload.leave_date, payload.reason)
    except booking.BookingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))

    leave = result["leave"]
    return LeaveResult(
        leave=LeaveOut(id=leave.id, doctor_id=leave.doctor_id, leave_date=leave.leave_date, reason=leave.reason),
        cancelled_appointments=result["cancelled_appointments"],
        notified_patients=result["notified_patients"],
        blocked_slots=result["blocked_slots"],
    )


@router.delete("/doctors/{doctor_id}/leave/{leave_id}")
def remove_leave(doctor_id: int, leave_id: int, session: Session = Depends(get_session)):
    doctor = session.get(DoctorProfile, doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found.")
    try:
        reopened = booking.remove_doctor_leave(session, doctor, leave_id)
    except booking.BookingError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    slot_service.generate_slots_for_doctor(session, doctor)
    return {"detail": "Leave removed.", "slots_reopened": reopened}


# --------------------------------------------------------------------------- #
# Operational visibility
# --------------------------------------------------------------------------- #
@router.get("/notifications")
def outbox(limit: int = 50, session: Session = Depends(get_session)):
    """The outbox is the audit trail for every email the system tried to send."""
    rows = session.exec(select(Notification).order_by(Notification.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id, "to": r.recipient_email, "subject": r.subject, "category": r.category,
            "status": r.status.value, "attempts": r.attempts, "last_error": r.last_error,
            "next_attempt_at": r.next_attempt_at, "sent_at": r.sent_at,
        }
        for r in rows
    ]


@router.get("/stats")
def stats(session: Session = Depends(get_session)):
    current = now()

    def count(model, *conditions):
        statement = select(func.count()).select_from(model)
        for condition in conditions:
            statement = statement.where(condition)
        return session.exec(statement).one()

    return {
        "patients": count(User, User.role == Role.PATIENT),
        "doctors": count(DoctorProfile),
        "appointments_upcoming": count(
            Appointment,
            Appointment.status == AppointmentStatus.CONFIRMED,
            Appointment.start_at > current,
        ),
        "appointments_today": count(
            Appointment,
            Appointment.start_at >= current.replace(hour=0, minute=0, second=0, microsecond=0),
            Appointment.start_at < current.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1),
        ),
        "slots_available": count(Slot, Slot.status == SlotStatus.AVAILABLE, Slot.start_at > current),
        "slots_held": count(Slot, Slot.status == SlotStatus.HELD),
        "notifications_pending": count(
            Notification,
            Notification.status.in_([NotificationStatus.PENDING, NotificationStatus.FAILED]),
        ),
        "notifications_dead": count(Notification, Notification.status == NotificationStatus.DEAD),
    }
