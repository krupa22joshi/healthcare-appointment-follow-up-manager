import itertools
import os
import sys
from pathlib import Path

# Tests get their own throwaway database, and the scheduler is switched off so
# background jobs cannot interfere with assertions.
TEST_DB = Path(__file__).parent / "test_clinic.db"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"
os.environ["ENABLE_SCHEDULER"] = "false"
os.environ["EMAIL_BACKEND"] = "console"
os.environ["LLM_PROVIDER"] = "none"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.database import engine, init_db  # noqa: E402
from app.models import DoctorProfile, Role, User  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.slots import generate_slots_for_doctor  # noqa: E402


# A monotonic counter for building unique test emails. `id(session)` looked
# unique but is a CPython memory address: once a short-lived Session object is
# garbage collected, a later one can be allocated at the same address, so two
# unrelated tests would generate the same "unique" email and collide on the
# users.email unique constraint.
_unique = itertools.count(1)


@pytest.fixture(scope="session", autouse=True)
def database():
    if TEST_DB.exists():
        TEST_DB.unlink()
    init_db()
    yield
    engine.dispose()
    if TEST_DB.exists():
        TEST_DB.unlink()


@pytest.fixture
def session():
    with Session(engine) as s:
        yield s


@pytest.fixture
def doctor(session):
    from datetime import time

    user = User(
        email=f"doc{next(_unique)}@clinic.test", full_name="Test Doctor",
        role=Role.DOCTOR, password_hash=hash_password("Password123"),
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    profile = DoctorProfile(
        user_id=user.id, specialisation="Testing", working_days="0,1,2,3,4,5,6",
        work_start=time(9, 0), work_end=time(17, 0), slot_duration_minutes=30,
    )
    session.add(profile)
    session.commit()
    session.refresh(profile)
    generate_slots_for_doctor(session, profile)
    return profile


@pytest.fixture
def patients(session):
    people = []
    batch = next(_unique)
    for index in range(20):
        user = User(
            email=f"p{index}-{batch}@example.test", full_name=f"Patient {index}",
            role=Role.PATIENT, password_hash=hash_password("Password123"),
        )
        session.add(user)
        people.append(user)
    session.commit()
    for user in people:
        session.refresh(user)
    return people


@pytest.fixture
def admin_user(session):
    user = User(
        email=f"admin{next(_unique)}@clinic.test", full_name="Test Admin",
        role=Role.ADMIN, password_hash=hash_password("Password123"),
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture
def client():
    """A FastAPI TestClient backed by the same throwaway database as `session`.

    The app's own lifespan (init_db, scheduler) is skipped by instantiating
    TestClient without triggering startup twice - init_db is idempotent and
    the scheduler is disabled by ENABLE_SCHEDULER=false, so importing the app
    directly is simplest.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def auth_headers(user) -> dict:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user)}"}
