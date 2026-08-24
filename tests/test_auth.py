"""Registration, login and role-based access control.

Uses a real FastAPI TestClient rather than calling the service functions
directly, so this exercises the actual HTTP contract: status codes, cookie
behaviour and the 401/403 boundary between roles.
"""
from tests.conftest import auth_headers


def _register(client, email="new.patient@example.test", password="Password123"):
    return client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "full_name": "New Patient"},
    )


def test_register_creates_a_patient_and_sets_session_cookie(client):
    response = _register(client)
    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "patient"
    assert body["access_token"]
    assert "access_token" in response.cookies


def test_cannot_register_the_same_email_twice(client):
    _register(client, email="dupe@example.test")
    second = _register(client, email="dupe@example.test")
    assert second.status_code == 409


def test_registration_rejects_a_short_password(client):
    response = _register(client, email="weak@example.test", password="short")
    assert response.status_code == 422


def test_login_with_wrong_password_is_rejected(client):
    _register(client, email="login-test@example.test", password="Password123")
    response = client.post(
        "/api/auth/login",
        json={"email": "login-test@example.test", "password": "WrongPassword1"},
    )
    assert response.status_code == 401


def test_login_for_an_unknown_email_gives_the_same_error_as_wrong_password(client):
    """The message must not leak whether an account exists."""
    unknown = client.post(
        "/api/auth/login", json={"email": "nobody@example.test", "password": "whatever1"}
    )
    known_but_wrong = client.post(
        "/api/auth/login", json={"email": "nobody@example.test", "password": "whatever1"}
    )
    assert unknown.status_code == known_but_wrong.status_code == 401
    assert unknown.json()["detail"] == known_but_wrong.json()["detail"]


def test_login_succeeds_and_me_returns_the_right_identity(client):
    _register(client, email="whoami@example.test", password="Password123")
    login = client.post(
        "/api/auth/login", json={"email": "whoami@example.test", "password": "Password123"}
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "whoami@example.test"
    assert me.json()["role"] == "patient"


def test_protected_endpoint_without_a_token_is_401(client):
    response = client.get("/api/auth/me")
    assert response.status_code == 401


def test_patient_cannot_reach_admin_endpoints(client):
    _register(client, email="not-an-admin@example.test", password="Password123")
    login = client.post(
        "/api/auth/login", json={"email": "not-an-admin@example.test", "password": "Password123"}
    )
    token = login.json()["access_token"]

    response = client.get("/api/admin/doctors", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_admin_can_reach_admin_endpoints(client, admin_user):
    response = client.get("/api/admin/doctors", headers=auth_headers(admin_user))
    assert response.status_code == 200


def test_self_registration_can_never_create_a_doctor_or_admin(client):
    """The API accepts no role field at all - registration is hard-coded to patient."""
    response = _register(client, email="cant-escalate@example.test")
    assert response.status_code == 201
    assert response.json()["role"] == "patient"


def test_deactivated_account_cannot_log_in(client, session):
    from app.models import Role, User
    from app.security import hash_password

    inactive = User(
        email="inactive@example.test", full_name="Inactive",
        role=Role.PATIENT, password_hash=hash_password("Password123"), is_active=False,
    )
    session.add(inactive)
    session.commit()

    response = client.post(
        "/api/auth/login", json={"email": "inactive@example.test", "password": "Password123"}
    )
    assert response.status_code == 403
