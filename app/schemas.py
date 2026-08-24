"""Request and response models for the JSON API.

Keeping these separate from the database tables means the API contract can
evolve independently of storage, and password hashes can never leak into a
response by accident.
"""
import re
from datetime import date, datetime, time
from typing import Annotated, Optional

from pydantic import AfterValidator, BaseModel, Field, field_validator

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def _normalise_email(value: str) -> str:
    """Validate and canonicalise an address.

    Pydantic's EmailStr is deliberately not used: it rejects the reserved
    `.test` and `.example` domains, which are exactly the domains demo and test
    data should use. This keeps addresses well-formed and lower-cased without
    ruling out the documented placeholder domains.
    """
    value = value.strip().lower()
    if not _EMAIL_PATTERN.match(value):
        raise ValueError("Not a valid email address")
    return value


EmailStr = Annotated[str, AfterValidator(_normalise_email)]

from app.models import AppointmentStatus, Role, SlotStatus, Urgency


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    full_name: str = Field(min_length=2, max_length=120)
    phone: Optional[str] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: Role
    user_id: int
    full_name: str


class UserOut(BaseModel):
    id: int
    email: str
    full_name: str
    phone: Optional[str] = None
    role: Role


# --------------------------------------------------------------------------- #
# Admin / doctors
# --------------------------------------------------------------------------- #
class DoctorCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    full_name: str
    phone: Optional[str] = None
    specialisation: str
    qualification: str = ""
    bio: str = ""
    consultation_fee: int = 0
    working_days: list[int] = Field(default=[0, 1, 2, 3, 4])
    work_start: time = time(9, 0)
    work_end: time = time(17, 0)
    slot_duration_minutes: int = Field(default=30, ge=5, le=180)

    @field_validator("working_days")
    @classmethod
    def _valid_days(cls, v: list[int]) -> list[int]:
        if not v:
            raise ValueError("At least one working day is required")
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("Working days must be between 0 (Monday) and 6 (Sunday)")
        return sorted(set(v))


class DoctorUpdate(BaseModel):
    specialisation: Optional[str] = None
    qualification: Optional[str] = None
    bio: Optional[str] = None
    consultation_fee: Optional[int] = None
    working_days: Optional[list[int]] = None
    work_start: Optional[time] = None
    work_end: Optional[time] = None
    slot_duration_minutes: Optional[int] = None
    is_active: Optional[bool] = None


class DoctorOut(BaseModel):
    id: int
    user_id: int
    full_name: str
    email: str
    specialisation: str
    qualification: str
    bio: str
    consultation_fee: int
    working_days: list[int]
    work_start: time
    work_end: time
    slot_duration_minutes: int
    is_active: bool


class LeaveCreate(BaseModel):
    leave_date: date
    reason: str = ""


class LeaveOut(BaseModel):
    id: int
    doctor_id: int
    leave_date: date
    reason: str


class LeaveResult(BaseModel):
    leave: LeaveOut
    cancelled_appointments: int
    notified_patients: list[str]
    blocked_slots: int


# --------------------------------------------------------------------------- #
# Slots and booking
# --------------------------------------------------------------------------- #
class SlotOut(BaseModel):
    id: int
    doctor_id: int
    start_at: datetime
    end_at: datetime
    status: SlotStatus


class HoldRequest(BaseModel):
    slot_id: int


class HoldOut(BaseModel):
    slot_id: int
    held_until: datetime
    expires_in_seconds: int


class SymptomFormIn(BaseModel):
    symptoms: str = Field(min_length=3)
    duration: str = ""
    severity: str = ""
    existing_conditions: str = ""
    current_medications: str = ""
    allergies: str = ""


class BookingRequest(BaseModel):
    slot_id: int
    reason_for_visit: str = ""
    symptom_form: SymptomFormIn


class PreVisitSummaryOut(BaseModel):
    urgency_level: Urgency
    chief_complaint: str
    suggested_questions: list[str]
    generated_by: str
    model_name: str = ""


class AppointmentOut(BaseModel):
    id: int
    doctor_id: int
    doctor_name: str
    doctor_specialisation: str
    patient_id: int
    patient_name: str
    start_at: datetime
    end_at: datetime
    status: AppointmentStatus
    reason_for_visit: str
    cancellation_reason: str = ""
    has_visit_note: bool = False


class BookingResponse(BaseModel):
    appointment: AppointmentOut
    pre_visit_summary: PreVisitSummaryOut
    calendar_synced: bool
    email_queued: bool


class CancelRequest(BaseModel):
    reason: str = ""


class RescheduleRequest(BaseModel):
    new_slot_id: int


# --------------------------------------------------------------------------- #
# Post-visit
# --------------------------------------------------------------------------- #
class PrescriptionIn(BaseModel):
    medicine_name: str
    dosage: str = ""
    times_per_day: int = Field(default=1, ge=1, le=6)
    duration_days: int = Field(default=5, ge=1, le=180)
    instructions: str = ""


class VisitNoteIn(BaseModel):
    clinical_notes: str = Field(min_length=3)
    diagnosis: str = ""
    follow_up_date: Optional[date] = None
    prescriptions: list[PrescriptionIn] = []


class PostVisitSummaryOut(BaseModel):
    patient_summary: str
    medication_schedule: list[str]
    follow_up_steps: list[str]
    generated_by: str
    model_name: str = ""


class VisitNoteOut(BaseModel):
    appointment_id: int
    clinical_notes: str
    diagnosis: str
    follow_up_date: Optional[date]
    summary: PostVisitSummaryOut
    reminders_scheduled: int
