"""Populate the database with demo data.

Run once after setup:   python seed.py
Safe to re-run: existing accounts are skipped.
"""
import sys
from datetime import time

from sqlmodel import Session, select

from app.database import engine, init_db
from app.models import DoctorProfile, Role, User
from app.security import hash_password
from app.services.slots import generate_slots_for_doctor

PASSWORD = "Password123"

DOCTORS = [
    {
        "email": "dr.rao@clinic.test", "full_name": "Meera Rao", "specialisation": "Cardiology",
        "qualification": "MBBS, MD, DM (Cardiology)", "fee": 900,
        "days": "0,1,2,3,4", "start": time(9, 0), "end": time(15, 0), "slot": 30,
        "bio": "Twenty years treating heart failure and arrhythmia.",
    },
    {
        "email": "dr.khan@clinic.test", "full_name": "Imran Khan", "specialisation": "Dermatology",
        "qualification": "MBBS, MD (Dermatology)", "fee": 600,
        "days": "0,2,4", "start": time(10, 0), "end": time(16, 0), "slot": 20,
        "bio": "Focus on chronic skin conditions and paediatric dermatology.",
    },
    {
        "email": "dr.iyer@clinic.test", "full_name": "Lakshmi Iyer", "specialisation": "General Medicine",
        "qualification": "MBBS, MD (General Medicine)", "fee": 400,
        "days": "0,1,2,3,4,5", "start": time(8, 30), "end": time(13, 30), "slot": 15,
        "bio": "First point of contact for everyday illness and health checks.",
    },
    {
        "email": "dr.mehta@clinic.test", "full_name": "Arjun Mehta", "specialisation": "Orthopaedics",
        "qualification": "MBBS, MS (Orthopaedics)", "fee": 750,
        "days": "1,3,5", "start": time(11, 0), "end": time(17, 0), "slot": 30,
        "bio": "Sports injuries, joint replacement and fracture care.",
    },
]

PATIENTS = [
    ("asha@example.test", "Asha Nair", "9876543210"),
    ("rohit@example.test", "Rohit Verma", "9876501234"),
    ("fatima@example.test", "Fatima Sheikh", "9812345670"),
]


def get_or_create_user(session: Session, email: str, name: str, role: Role, phone: str = None) -> tuple[User, bool]:
    existing = session.exec(select(User).where(User.email == email)).first()
    if existing:
        return existing, False
    user = User(
        email=email, full_name=name, role=role, phone=phone,
        password_hash=hash_password(PASSWORD),
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user, True


def main() -> None:
    init_db()
    created_slots = 0

    with Session(engine) as session:
        admin, new = get_or_create_user(session, "admin@clinic.test", "Priya Menon", Role.ADMIN)
        print(f"{'created' if new else 'exists '}  admin    {admin.email}")

        for spec in DOCTORS:
            user, new = get_or_create_user(session, spec["email"], spec["full_name"], Role.DOCTOR)
            profile = session.exec(
                select(DoctorProfile).where(DoctorProfile.user_id == user.id)
            ).first()
            if profile is None:
                profile = DoctorProfile(
                    user_id=user.id,
                    specialisation=spec["specialisation"],
                    qualification=spec["qualification"],
                    bio=spec["bio"],
                    consultation_fee=spec["fee"],
                    working_days=spec["days"],
                    work_start=spec["start"],
                    work_end=spec["end"],
                    slot_duration_minutes=spec["slot"],
                )
                session.add(profile)
                session.commit()
                session.refresh(profile)
            created_slots += generate_slots_for_doctor(session, profile)
            print(f"{'created' if new else 'exists '}  doctor   {user.email:26} {spec['specialisation']}")

        for email, name, phone in PATIENTS:
            user, new = get_or_create_user(session, email, name, Role.PATIENT, phone)
            print(f"{'created' if new else 'exists '}  patient  {user.email}")

    print(f"\n{created_slots} bookable slots generated.")
    print(f"Every demo account uses the password: {PASSWORD}")


if __name__ == "__main__":
    sys.exit(main())
