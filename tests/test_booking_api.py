"""End-to-end HTTP flow: admin creates a doctor, a patient books through the
real API (hold -> book), the doctor submits a visit note, and admin puts the
doctor on leave. This exercises the router/schema layer that the service-level
tests in test_concurrency.py and test_leave.py do not touch.
"""
import itertools

from tests.conftest import auth_headers

_doctor_email_seq = itertools.count(1)


def _create_doctor(client, admin_user, email=None):
    response = client.post(
        "/api/admin/doctors",
        headers=auth_headers(admin_user),
        json={
            "email": email or f"dr.api.test.{next(_doctor_email_seq)}@clinic.test",
            "password": "Password123",
            "full_name": "API Test Doctor",
            "specialisation": "General Medicine",
            "working_days": [0, 1, 2, 3, 4, 5, 6],
            "work_start": "09:00:00",
            "work_end": "17:00:00",
            "slot_duration_minutes": 30,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _register_and_login_patient(client, email="api.patient@example.test"):
    client.post(
        "/api/auth/register",
        json={"email": email, "password": "Password123", "full_name": "API Patient"},
    )
    login = client.post("/api/auth/login", json={"email": email, "password": "Password123"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_full_booking_flow_through_the_http_api(client, admin_user):
    doctor = _create_doctor(client, admin_user)
    patient_headers = _register_and_login_patient(client)

    slots = client.get(f"/api/doctors/{doctor['id']}/slots").json()
    assert len(slots) > 0
    slot_id = slots[0]["id"]

    hold = client.post("/api/appointments/hold", headers=patient_headers, json={"slot_id": slot_id})
    assert hold.status_code == 200
    assert hold.json()["slot_id"] == slot_id

    booked = client.post(
        "/api/appointments",
        headers=patient_headers,
        json={
            "slot_id": slot_id,
            "reason_for_visit": "Annual checkup",
            "symptom_form": {"symptoms": "Mild fatigue for a week, otherwise well"},
        },
    )
    assert booked.status_code == 201, booked.text
    body = booked.json()
    assert body["appointment"]["status"] == "confirmed"
    assert body["pre_visit_summary"]["urgency_level"] in {"Low", "Medium", "High"}
    assert body["email_queued"] is True


def test_cannot_book_the_same_slot_twice_through_the_api(client, admin_user):
    doctor = _create_doctor(client, admin_user)
    first_patient = _register_and_login_patient(client, email="first@example.test")
    second_patient = _register_and_login_patient(client, email="second@example.test")

    slot_id = client.get(f"/api/doctors/{doctor['id']}/slots").json()[0]["id"]

    first = client.post(
        "/api/appointments",
        headers=first_patient,
        json={"slot_id": slot_id, "symptom_form": {"symptoms": "Sore throat"}},
    )
    assert first.status_code == 201

    second = client.post(
        "/api/appointments",
        headers=second_patient,
        json={"slot_id": slot_id, "symptom_form": {"symptoms": "Sore throat"}},
    )
    assert second.status_code == 409


def test_doctor_submits_visit_note_and_gets_a_patient_friendly_summary(client, admin_user):
    doctor_email = "dr.visit.note@clinic.test"
    doctor = _create_doctor(client, admin_user, email=doctor_email)
    patient_headers = _register_and_login_patient(client, email="visit@example.test")
    doctor_login = client.post(
        "/api/auth/login", json={"email": doctor_email, "password": "Password123"}
    )
    doctor_headers = {"Authorization": f"Bearer {doctor_login.json()['access_token']}"}

    slot_id = client.get(f"/api/doctors/{doctor['id']}/slots").json()[0]["id"]
    booked = client.post(
        "/api/appointments",
        headers=patient_headers,
        json={"slot_id": slot_id, "symptom_form": {"symptoms": "Persistent cough for two weeks"}},
    ).json()
    appointment_id = booked["appointment"]["id"]

    note = client.post(
        f"/api/appointments/{appointment_id}/visit-note",
        headers=doctor_headers,
        json={
            "clinical_notes": "Mild bronchitis, chest clear, no fever.",
            "diagnosis": "Acute bronchitis",
            "prescriptions": [
                {"medicine_name": "Amoxicillin", "dosage": "500mg", "times_per_day": 2, "duration_days": 5},
            ],
        },
    )
    assert note.status_code == 201, note.text
    body = note.json()
    assert body["summary"]["patient_summary"]
    assert len(body["summary"]["medication_schedule"]) == 1
    assert body["reminders_scheduled"] > 0


def test_patient_cannot_submit_a_visit_note(client, admin_user):
    doctor = _create_doctor(client, admin_user)
    patient_headers = _register_and_login_patient(client, email="cant-write-notes@example.test")

    slot_id = client.get(f"/api/doctors/{doctor['id']}/slots").json()[0]["id"]
    booked = client.post(
        "/api/appointments",
        headers=patient_headers,
        json={"slot_id": slot_id, "symptom_form": {"symptoms": "Headache"}},
    ).json()

    response = client.post(
        f"/api/appointments/{booked['appointment']['id']}/visit-note",
        headers=patient_headers,
        json={"clinical_notes": "Trying to self-diagnose"},
    )
    assert response.status_code == 403


def test_admin_leave_endpoint_cancels_bookings_and_reports_notified_patients(client, admin_user):
    doctor = _create_doctor(client, admin_user)
    patient_headers = _register_and_login_patient(client, email="leave-api@example.test")

    slot = client.get(f"/api/doctors/{doctor['id']}/slots").json()[0]
    booked = client.post(
        "/api/appointments",
        headers=patient_headers,
        json={"slot_id": slot["id"], "symptom_form": {"symptoms": "Skin rash"}},
    ).json()

    leave_date = slot["start_at"][:10]
    leave = client.post(
        f"/api/admin/doctors/{doctor['id']}/leave",
        headers=auth_headers(admin_user),
        json={"leave_date": leave_date, "reason": "Doctor on leave"},
    )
    assert leave.status_code == 201, leave.text
    result = leave.json()
    assert result["cancelled_appointments"] == 1
    assert "leave-api@example.test" in result["notified_patients"]

    cancelled = client.get(
        f"/api/appointments/{booked['appointment']['id']}", headers=patient_headers
    ).json()
    assert cancelled["status"] == "cancelled"
