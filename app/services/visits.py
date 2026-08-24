"""Post-visit workflow: clinical notes, patient-friendly summary, prescriptions
and the medication reminder schedule.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.clock import now
from app.models import (
    Appointment,
    AppointmentStatus,
    DoctorProfile,
    GeneratedBy,
    MedicationReminder,
    Prescription,
    User,
    VisitNote,
)
from app.services import llm, notifications

logger = logging.getLogger(__name__)

# Dose times by frequency. Anything higher is spread evenly across a 12h window.
DOSE_TIMES = {
    1: [9],
    2: [9, 21],
    3: [8, 14, 20],
    4: [8, 12, 16, 20],
}


def dose_hours(times_per_day: int) -> list[int]:
    if times_per_day in DOSE_TIMES:
        return DOSE_TIMES[times_per_day]
    step = max(12 // times_per_day, 1)
    return [8 + step * i for i in range(times_per_day)]


def schedule_medication_reminders(session: Session, prescription: Prescription) -> int:
    """Materialise one row per dose.

    Rows are created up front rather than computed by the reminder job, and the
    unique constraint on (prescription_id, due_at) makes the job idempotent: if
    it runs twice, or the server restarts mid-batch, no patient is reminded of
    the same dose twice.
    """
    created = 0
    current = now()
    for day_offset in range(prescription.duration_days):
        day = prescription.start_date + timedelta(days=day_offset)
        for hour in dose_hours(prescription.times_per_day):
            due_at = datetime.combine(day, datetime.min.time()) + timedelta(hours=hour)
            if due_at <= current:
                continue
            reminder = MedicationReminder(
                prescription_id=prescription.id,
                patient_id=prescription.patient_id,
                due_at=due_at,
            )
            session.add(reminder)
            try:
                session.commit()
                created += 1
            except IntegrityError:
                session.rollback()  # dose already scheduled
    return created


def submit_visit_note(
    session: Session, appointment: Appointment, payload: dict
) -> tuple[VisitNote, llm.LLMResult, int]:
    """Save the doctor's notes, generate the patient summary, queue everything."""
    existing = session.exec(
        select(VisitNote).where(VisitNote.appointment_id == appointment.id)
    ).first()
    if existing is not None:
        raise ValueError("Notes have already been submitted for this appointment.")

    patient = session.get(User, appointment.patient_id)
    doctor = session.get(DoctorProfile, appointment.doctor_id)
    doctor_user = session.get(User, doctor.user_id)

    # ---- Step 1: persist the clinical record first ----------------------- #
    note = VisitNote(
        appointment_id=appointment.id,
        clinical_notes=payload["clinical_notes"],
        diagnosis=payload.get("diagnosis", ""),
        follow_up_date=payload.get("follow_up_date"),
    )
    session.add(note)

    prescriptions: list[Prescription] = []
    for item in payload.get("prescriptions", []):
        prescription = Prescription(
            appointment_id=appointment.id,
            patient_id=appointment.patient_id,
            medicine_name=item["medicine_name"],
            dosage=item.get("dosage", ""),
            times_per_day=item.get("times_per_day", 1),
            duration_days=item.get("duration_days", 5),
            instructions=item.get("instructions", ""),
            start_date=now().date(),
        )
        session.add(prescription)
        prescriptions.append(prescription)

    appointment.status = AppointmentStatus.COMPLETED
    appointment.updated_at = now()
    session.add(appointment)
    session.commit()
    session.refresh(note)
    for prescription in prescriptions:
        session.refresh(prescription)

    # ---- Step 2: generate the patient-friendly summary ------------------- #
    result = llm.generate_post_visit_summary(
        {
            "clinical_notes": note.clinical_notes,
            "diagnosis": note.diagnosis,
            "follow_up_date": note.follow_up_date.isoformat() if note.follow_up_date else None,
            "prescriptions": [
                {
                    "medicine_name": p.medicine_name,
                    "dosage": p.dosage,
                    "times_per_day": p.times_per_day,
                    "duration_days": p.duration_days,
                    "instructions": p.instructions,
                }
                for p in prescriptions
            ],
        }
    )
    note.patient_summary = result.data["patient_summary"]
    note.medication_schedule = json.dumps(result.data["medication_schedule"])
    note.follow_up_steps = json.dumps(result.data["follow_up_steps"])
    note.generated_by = GeneratedBy.MODEL if result.generated_by == "model" else GeneratedBy.FALLBACK
    note.model_name = result.model_name
    note.generation_error = result.error
    session.add(note)
    session.commit()

    # ---- Step 3: reminders and the summary email ------------------------- #
    reminders = 0
    for prescription in prescriptions:
        reminders += schedule_medication_reminders(session, prescription)

    subject, body = notifications.post_visit_summary_email(
        patient.full_name,
        doctor_user.full_name,
        note.patient_summary,
        result.data["medication_schedule"],
        result.data["follow_up_steps"],
    )
    notifications.queue_email(
        session, recipient_email=patient.email, recipient_name=patient.full_name,
        subject=subject, body=body, category="post_visit_summary", appointment_id=appointment.id,
    )
    session.commit()

    return note, result, reminders
