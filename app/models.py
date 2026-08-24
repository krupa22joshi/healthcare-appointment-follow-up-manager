"""Database tables.

Design notes
------------
* Slots are *materialised rows*, not computed on the fly. That is what makes
  double-booking prevention a single atomic UPDATE (see services/booking.py).
* Every externally-visible side effect (email) goes through the `notification`
  outbox table so it can be retried independently of the request that caused it.
* JSON-ish values are stored as TEXT so the schema works on both SQLite and
  PostgreSQL without dialect-specific column types.
"""
from datetime import date, datetime, time

from app.clock import now as clinic_now
from enum import Enum
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Alias kept short for use as a SQLModel default_factory."""
    return clinic_now()


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #
class Role(str, Enum):
    PATIENT = "patient"
    DOCTOR = "doctor"
    ADMIN = "admin"


class SlotStatus(str, Enum):
    AVAILABLE = "available"
    HELD = "held"        # temporarily reserved while the patient completes booking
    BOOKED = "booked"
    BLOCKED = "blocked"  # doctor is on leave


class AppointmentStatus(str, Enum):
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class NotificationStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"     # will be retried
    DEAD = "dead"         # retry budget exhausted, needs human attention


class Urgency(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"


class GeneratedBy(str, Enum):
    MODEL = "model"       # produced by the language model
    FALLBACK = "fallback" # produced by the deterministic fallback path


# --------------------------------------------------------------------------- #
# Identity
# --------------------------------------------------------------------------- #
class User(SQLModel, table=True):
    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True, max_length=255)
    password_hash: str
    full_name: str = Field(max_length=120)
    phone: Optional[str] = Field(default=None, max_length=20)
    role: Role = Field(default=Role.PATIENT, index=True)
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class DoctorProfile(SQLModel, table=True):
    """Created and maintained by an admin."""
    __tablename__ = "doctor_profiles"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", unique=True, index=True)
    specialisation: str = Field(index=True, max_length=100)
    qualification: str = Field(default="", max_length=200)
    bio: str = Field(default="", sa_column=Column(Text))
    consultation_fee: int = Field(default=0)

    # Working hours. `working_days` is a comma separated list of weekday numbers
    # where Monday = 0 ... Sunday = 6, matching Python's date.weekday().
    working_days: str = Field(default="0,1,2,3,4")
    work_start: time = Field(default=time(9, 0))
    work_end: time = Field(default=time(17, 0))
    slot_duration_minutes: int = Field(default=30)
    is_active: bool = Field(default=True)

    def weekday_list(self) -> list[int]:
        return [int(d) for d in self.working_days.split(",") if d.strip() != ""]


class LeaveDay(SQLModel, table=True):
    """A full day on which a doctor is unavailable."""
    __tablename__ = "leave_days"
    __table_args__ = (UniqueConstraint("doctor_id", "leave_date", name="uq_leave_doctor_date"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    doctor_id: int = Field(foreign_key="doctor_profiles.id", index=True)
    leave_date: date = Field(index=True)
    reason: str = Field(default="", max_length=255)
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# Scheduling
# --------------------------------------------------------------------------- #
class Slot(SQLModel, table=True):
    """One bookable time slot for one doctor.

    The unique constraint on (doctor_id, start_at) is the database-level
    guarantee that a doctor can never have two appointments at the same instant,
    regardless of what the application code does.
    """
    __tablename__ = "slots"
    __table_args__ = (UniqueConstraint("doctor_id", "start_at", name="uq_slot_doctor_start"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    doctor_id: int = Field(foreign_key="doctor_profiles.id", index=True)
    start_at: datetime = Field(index=True)
    end_at: datetime
    status: SlotStatus = Field(default=SlotStatus.AVAILABLE, index=True)

    # Soft reservation while the patient fills in the symptom form.
    held_by_patient_id: Optional[int] = Field(default=None, foreign_key="users.id")
    held_until: Optional[datetime] = Field(default=None, index=True)


class Appointment(SQLModel, table=True):
    __tablename__ = "appointments"

    id: Optional[int] = Field(default=None, primary_key=True)
    slot_id: int = Field(foreign_key="slots.id", unique=True, index=True)
    doctor_id: int = Field(foreign_key="doctor_profiles.id", index=True)
    patient_id: int = Field(foreign_key="users.id", index=True)
    start_at: datetime = Field(index=True)
    end_at: datetime
    status: AppointmentStatus = Field(default=AppointmentStatus.CONFIRMED, index=True)
    reason_for_visit: str = Field(default="", max_length=255)
    cancellation_reason: str = Field(default="", max_length=255)
    reminder_sent: bool = Field(default=False)

    # Google Calendar event ids, one per participant's calendar.
    patient_event_id: Optional[str] = Field(default=None, max_length=200)
    doctor_event_id: Optional[str] = Field(default=None, max_length=200)

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# Clinical content
# --------------------------------------------------------------------------- #
class SymptomReport(SQLModel, table=True):
    """Patient-supplied symptoms plus the generated pre-visit summary."""
    __tablename__ = "symptom_reports"

    id: Optional[int] = Field(default=None, primary_key=True)
    appointment_id: int = Field(foreign_key="appointments.id", unique=True, index=True)

    # Raw patient input
    symptoms: str = Field(sa_column=Column(Text))
    duration: str = Field(default="", max_length=100)
    severity: str = Field(default="", max_length=50)
    existing_conditions: str = Field(default="", sa_column=Column(Text))
    current_medications: str = Field(default="", sa_column=Column(Text))
    allergies: str = Field(default="", max_length=255)

    # Generated output (stored, never regenerated on read)
    urgency_level: Urgency = Field(default=Urgency.LOW)
    chief_complaint: str = Field(default="", sa_column=Column(Text))
    suggested_questions: str = Field(default="[]", sa_column=Column(Text))  # JSON array
    generated_by: GeneratedBy = Field(default=GeneratedBy.FALLBACK)
    model_name: str = Field(default="", max_length=100)
    generation_error: str = Field(default="", sa_column=Column(Text))
    created_at: datetime = Field(default_factory=utcnow)


class VisitNote(SQLModel, table=True):
    """Doctor's clinical notes plus the generated patient-friendly summary."""
    __tablename__ = "visit_notes"

    id: Optional[int] = Field(default=None, primary_key=True)
    appointment_id: int = Field(foreign_key="appointments.id", unique=True, index=True)

    clinical_notes: str = Field(sa_column=Column(Text))
    diagnosis: str = Field(default="", max_length=255)
    follow_up_date: Optional[date] = Field(default=None)

    patient_summary: str = Field(default="", sa_column=Column(Text))
    medication_schedule: str = Field(default="[]", sa_column=Column(Text))  # JSON array
    follow_up_steps: str = Field(default="[]", sa_column=Column(Text))      # JSON array
    generated_by: GeneratedBy = Field(default=GeneratedBy.FALLBACK)
    model_name: str = Field(default="", max_length=100)
    generation_error: str = Field(default="", sa_column=Column(Text))
    created_at: datetime = Field(default_factory=utcnow)


class Prescription(SQLModel, table=True):
    __tablename__ = "prescriptions"

    id: Optional[int] = Field(default=None, primary_key=True)
    appointment_id: int = Field(foreign_key="appointments.id", index=True)
    patient_id: int = Field(foreign_key="users.id", index=True)
    medicine_name: str = Field(max_length=150)
    dosage: str = Field(default="", max_length=100)          # e.g. "500 mg"
    times_per_day: int = Field(default=1)                    # drives reminder times
    duration_days: int = Field(default=5)
    instructions: str = Field(default="", max_length=255)    # e.g. "after food"
    start_date: date
    created_at: datetime = Field(default_factory=utcnow)


class MedicationReminder(SQLModel, table=True):
    """One scheduled dose. Materialised so reminders are idempotent."""
    __tablename__ = "medication_reminders"
    __table_args__ = (UniqueConstraint("prescription_id", "due_at", name="uq_reminder_dose"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    prescription_id: int = Field(foreign_key="prescriptions.id", index=True)
    patient_id: int = Field(foreign_key="users.id", index=True)
    due_at: datetime = Field(index=True)
    queued: bool = Field(default=False, index=True)


# --------------------------------------------------------------------------- #
# Outbound communication
# --------------------------------------------------------------------------- #
class Notification(SQLModel, table=True):
    """Transactional outbox for email.

    Writing a row here is part of the same transaction as the business change,
    so a booking can never be confirmed without its email being queued, and an
    email can never be sent for a booking that rolled back.
    """
    __tablename__ = "notifications"

    id: Optional[int] = Field(default=None, primary_key=True)
    recipient_email: str = Field(index=True, max_length=255)
    recipient_name: str = Field(default="", max_length=120)
    subject: str = Field(max_length=255)
    body: str = Field(sa_column=Column(Text))
    category: str = Field(default="general", index=True, max_length=50)

    status: NotificationStatus = Field(default=NotificationStatus.PENDING, index=True)
    attempts: int = Field(default=0)
    last_error: str = Field(default="", sa_column=Column(Text))
    next_attempt_at: datetime = Field(default_factory=utcnow, index=True)
    sent_at: Optional[datetime] = Field(default=None)
    appointment_id: Optional[int] = Field(default=None, foreign_key="appointments.id")
    created_at: datetime = Field(default_factory=utcnow)


class GoogleCredential(SQLModel, table=True):
    """Per-user Google OAuth 2.0 tokens for Calendar access."""
    __tablename__ = "google_credentials"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", unique=True, index=True)
    token: str = Field(sa_column=Column(Text))
    refresh_token: str = Field(default="", sa_column=Column(Text))
    token_uri: str = Field(default="https://oauth2.googleapis.com/token", max_length=255)
    scopes: str = Field(default="", sa_column=Column(Text))
    expiry: Optional[datetime] = Field(default=None)
    connected_at: datetime = Field(default_factory=utcnow)
