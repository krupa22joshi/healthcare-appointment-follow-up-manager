"""Booking, cancellation, reschedule, and the clinical record for a visit."""
import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from app.clock import now
from app.database import get_session
from app.models import (
    Appointment,
    AppointmentStatus,
    DoctorProfile,
    Role,
    Slot,
    SymptomReport,
    User,
    VisitNote,
)
from app.schemas import (
    AppointmentOut,
    BookingRequest,
    BookingResponse,
    CancelRequest,
    HoldOut,
    HoldRequest,
    PostVisitSummaryOut,
    PreVisitSummaryOut,
    RescheduleRequest,
    VisitNoteIn,
    VisitNoteOut,
)
from app.security import get_current_user, require_role
from app.services import booking as booking_service
from app.services import visits as visit_service

router = APIRouter(prefix="/api/appointments", tags=["appointments"])


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def to_appointment_out(session: Session, appointment: Appointment) -> AppointmentOut:
    doctor = session.get(DoctorProfile, appointment.doctor_id)
    doctor_user = session.get(User, doctor.user_id)
    patient = session.get(User, appointment.patient_id)
    has_note = session.exec(
        select(VisitNote.id).where(VisitNote.appointment_id == appointment.id)
    ).first() is not None
    return AppointmentOut(
        id=appointment.id,
        doctor_id=appointment.doctor_id,
        doctor_name=doctor_user.full_name,
        doctor_specialisation=doctor.specialisation,
        patient_id=appointment.patient_id,
        patient_name=patient.full_name,
        start_at=appointment.start_at,
        end_at=appointment.end_at,
        status=appointment.status,
        reason_for_visit=appointment.reason_for_visit,
        cancellation_reason=appointment.cancellation_reason,
        has_visit_note=has_note,
    )


def load_appointment(session: Session, appointment_id: int, user: User) -> Appointment:
    """Fetch an appointment and enforce that this user is entitled to see it."""
    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Appointment not found.")

    if user.role == Role.ADMIN:
        return appointment
    if user.role == Role.PATIENT and appointment.patient_id == user.id:
        return appointment
    if user.role == Role.DOCTOR:
        doctor = session.get(DoctorProfile, appointment.doctor_id)
        if doctor is not None and doctor.user_id == user.id:
            return appointment

    # 404 rather than 403: do not confirm that an appointment exists to someone
    # who has no business knowing it does.
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Appointment not found.")


def doctor_profile_for(session: Session, user: User) -> DoctorProfile:
    profile = session.exec(
        select(DoctorProfile).where(DoctorProfile.user_id == user.id)
    ).first()
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No doctor profile linked to this account.")
    return profile


# --------------------------------------------------------------------------- #
# Slot holds
# --------------------------------------------------------------------------- #
@router.post("/hold", response_model=HoldOut)
def hold_slot(
    payload: HoldRequest,
    session: Session = Depends(get_session),
    patient: User = Depends(require_role(Role.PATIENT)),
):
    """Reserve a slot while the patient completes the symptom form."""
    try:
        slot = booking_service.hold_slot(session, payload.slot_id, patient.id)
    except booking_service.SlotUnavailable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))

    return HoldOut(
        slot_id=slot.id,
        held_until=slot.held_until,
        expires_in_seconds=max(int((slot.held_until - now()).total_seconds()), 0),
    )


@router.post("/release")
def release_slot(
    payload: HoldRequest,
    session: Session = Depends(get_session),
    patient: User = Depends(require_role(Role.PATIENT)),
):
    released = booking_service.release_hold(session, payload.slot_id, patient.id)
    return {"released": released}


# --------------------------------------------------------------------------- #
# Booking
# --------------------------------------------------------------------------- #
@router.post("", response_model=BookingResponse, status_code=status.HTTP_201_CREATED)
def book_appointment(
    payload: BookingRequest,
    session: Session = Depends(get_session),
    patient: User = Depends(require_role(Role.PATIENT)),
):
    """Confirm a booking together with the symptom form.

    409 means the slot was taken; the client should refresh availability.
    """
    try:
        appointment, report, result, calendar_synced = booking_service.confirm_booking(
            session,
            patient,
            payload.slot_id,
            payload.reason_for_visit,
            payload.symptom_form.model_dump(),
        )
    except booking_service.SlotUnavailable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except booking_service.BookingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))

    return BookingResponse(
        appointment=to_appointment_out(session, appointment),
        pre_visit_summary=PreVisitSummaryOut(
            urgency_level=report.urgency_level,
            chief_complaint=report.chief_complaint,
            suggested_questions=json.loads(report.suggested_questions),
            generated_by=report.generated_by.value,
            model_name=report.model_name,
        ),
        calendar_synced=calendar_synced,
        email_queued=True,
    )


# --------------------------------------------------------------------------- #
# Listing  (static paths first, so they are not captured by /{appointment_id})
# --------------------------------------------------------------------------- #
@router.get("/mine", response_model=list[AppointmentOut])
def my_appointments(
    include_past: bool = Query(True),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
):
    statement = select(Appointment)
    if user.role == Role.PATIENT:
        statement = statement.where(Appointment.patient_id == user.id)
    elif user.role == Role.DOCTOR:
        statement = statement.where(Appointment.doctor_id == doctor_profile_for(session, user).id)
    if not include_past:
        statement = statement.where(Appointment.start_at >= now())

    rows = session.exec(statement.order_by(Appointment.start_at.desc())).all()
    return [to_appointment_out(session, a) for a in rows]


@router.get("/doctor/schedule", response_model=list[AppointmentOut])
def doctor_schedule(
    on_date: Optional[date] = Query(None, description="Defaults to today"),
    session: Session = Depends(get_session),
    user: User = Depends(require_role(Role.DOCTOR)),
):
    profile = doctor_profile_for(session, user)
    day = on_date or now().date()
    day_start = datetime.combine(day, datetime.min.time())

    rows = session.exec(
        select(Appointment)
        .where(Appointment.doctor_id == profile.id)
        .where(Appointment.start_at >= day_start)
        .where(Appointment.start_at < day_start + timedelta(days=1))
        .where(Appointment.status != AppointmentStatus.CANCELLED)
        .order_by(Appointment.start_at)
    ).all()
    return [to_appointment_out(session, a) for a in rows]


@router.get("/{appointment_id}", response_model=AppointmentOut)
def get_appointment(
    appointment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
):
    return to_appointment_out(session, load_appointment(session, appointment_id, user))


# --------------------------------------------------------------------------- #
# Changing an appointment
# --------------------------------------------------------------------------- #
@router.post("/{appointment_id}/cancel", response_model=AppointmentOut)
def cancel(
    appointment_id: int,
    payload: CancelRequest,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
):
    appointment = load_appointment(session, appointment_id, user)
    try:
        booking_service.cancel_appointment(session, appointment, payload.reason or "Cancelled by user")
    except booking_service.BookingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return to_appointment_out(session, appointment)


@router.post("/{appointment_id}/reschedule", response_model=AppointmentOut)
def reschedule(
    appointment_id: int,
    payload: RescheduleRequest,
    session: Session = Depends(get_session),
    patient: User = Depends(require_role(Role.PATIENT)),
):
    appointment = load_appointment(session, appointment_id, patient)
    try:
        booking_service.reschedule_appointment(session, appointment, payload.new_slot_id, patient)
    except booking_service.SlotUnavailable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except booking_service.BookingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return to_appointment_out(session, appointment)


# --------------------------------------------------------------------------- #
# Clinical record
# --------------------------------------------------------------------------- #
@router.get("/{appointment_id}/pre-visit", response_model=PreVisitSummaryOut)
def pre_visit_summary(
    appointment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """The doctor's briefing. Stored at booking time, never regenerated on read."""
    appointment = load_appointment(session, appointment_id, user)
    report = session.exec(
        select(SymptomReport).where(SymptomReport.appointment_id == appointment.id)
    ).first()
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No symptom form was submitted.")
    return PreVisitSummaryOut(
        urgency_level=report.urgency_level,
        chief_complaint=report.chief_complaint,
        suggested_questions=json.loads(report.suggested_questions),
        generated_by=report.generated_by.value,
        model_name=report.model_name,
    )


@router.post("/{appointment_id}/visit-note", response_model=VisitNoteOut, status_code=status.HTTP_201_CREATED)
def submit_visit_note(
    appointment_id: int,
    payload: VisitNoteIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_role(Role.DOCTOR)),
):
    appointment = load_appointment(session, appointment_id, user)
    if appointment.status == AppointmentStatus.CANCELLED:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This appointment was cancelled.")

    try:
        note, result, reminders = visit_service.submit_visit_note(
            session, appointment, payload.model_dump()
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))

    return VisitNoteOut(
        appointment_id=appointment.id,
        clinical_notes=note.clinical_notes,
        diagnosis=note.diagnosis,
        follow_up_date=note.follow_up_date,
        summary=PostVisitSummaryOut(
            patient_summary=note.patient_summary,
            medication_schedule=json.loads(note.medication_schedule),
            follow_up_steps=json.loads(note.follow_up_steps),
            generated_by=note.generated_by.value,
            model_name=note.model_name,
        ),
        reminders_scheduled=reminders,
    )


@router.get("/{appointment_id}/visit-note", response_model=VisitNoteOut)
def get_visit_note(
    appointment_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
):
    appointment = load_appointment(session, appointment_id, user)
    note = session.exec(
        select(VisitNote).where(VisitNote.appointment_id == appointment.id)
    ).first()
    if note is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The doctor has not submitted notes yet.")
    return VisitNoteOut(
        appointment_id=appointment.id,
        clinical_notes=note.clinical_notes if user.role != Role.PATIENT else "",
        diagnosis=note.diagnosis,
        follow_up_date=note.follow_up_date,
        summary=PostVisitSummaryOut(
            patient_summary=note.patient_summary,
            medication_schedule=json.loads(note.medication_schedule),
            follow_up_steps=json.loads(note.follow_up_steps),
            generated_by=note.generated_by.value,
            model_name=note.model_name,
        ),
        reminders_scheduled=0,
    )
