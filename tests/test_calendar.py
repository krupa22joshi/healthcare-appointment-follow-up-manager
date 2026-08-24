"""Google Calendar integration.

The test environment has no GOOGLE_CLIENT_ID/SECRET configured (calendar is
optional), so most of these tests confirm the "not configured" contract: every
public function must degrade gracefully rather than raise, since booking must
never depend on a user having connected Google Calendar. The OAuth exchange
and the Google API client itself are mocked where the flow needs to be
exercised without a real Google account.
"""
from datetime import timedelta

from app.clock import now
from app.config import settings
from app.services import calendar_service


def test_authorization_url_is_none_when_calendar_is_not_configured():
    assert settings.calendar_enabled is False
    assert calendar_service.build_authorization_url(state="abc") is None


def test_create_event_returns_none_without_breaking_when_not_configured(session, doctor, patients):
    result = calendar_service.create_event(
        session, patients[0].id, "Test appointment", "desc", now(), now() + timedelta(minutes=30)
    )
    assert result is None


def test_update_event_returns_false_when_not_configured(session, patients):
    result = calendar_service.update_event(
        session, patients[0].id, "fake-event-id", "Updated", "desc", now(), now() + timedelta(minutes=30)
    )
    assert result is False


def test_delete_event_returns_false_when_not_configured(session, patients):
    result = calendar_service.delete_event(session, patients[0].id, "fake-event-id")
    assert result is False


def test_delete_event_is_a_no_op_for_an_empty_event_id(session, patients, monkeypatch):
    """A patient who never connected Google has no event id - must not error."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "fake-client-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "fake-client-secret")
    assert calendar_service.delete_event(session, patients[0].id, "") is False


def test_is_connected_is_false_before_any_credentials_are_saved(session, patients):
    assert calendar_service.is_connected(session, patients[0].id) is False


def test_save_and_detect_credentials(session, patients):
    calendar_service.save_credentials(
        session, patients[0].id,
        {"token": "tok", "refresh_token": "refresh", "token_uri": "https://oauth2.googleapis.com/token"},
    )
    assert calendar_service.is_connected(session, patients[0].id) is True


def test_create_event_survives_a_google_api_error(session, patients, monkeypatch):
    """If a connected user's Google API call fails (expired grant, rate limit,
    outage), the appointment must still go through - calendar sync is best-effort."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "fake-client-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "fake-client-secret")

    def broken_service(*args, **kwargs):
        raise RuntimeError("Google API is down")

    monkeypatch.setattr(calendar_service, "_service_for", broken_service)

    result = calendar_service.create_event(
        session, patients[0].id, "Test", "desc", now(), now() + timedelta(minutes=30)
    )
    assert result is None
