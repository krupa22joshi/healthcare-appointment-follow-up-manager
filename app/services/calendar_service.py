"""Google Calendar integration (OAuth 2.0, per-user tokens).

Both participants get an event on their own calendar, so each user connects
their own Google account once. Tokens are stored per user and refreshed
automatically.

Calendar is treated as a *best-effort side channel*: if a user has not
connected Google, or the API errors, the appointment is still valid. Every
public function therefore returns a value instead of raising, and the caller
records whether the sync happened.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.clock import now as clinic_now
from app.config import settings
from app.models import GoogleCredential

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
CALENDAR_ID = "primary"
TIMEZONE = "Asia/Kolkata"


# --------------------------------------------------------------------------- #
# OAuth flow
# --------------------------------------------------------------------------- #
def _client_config() -> dict:
    return {
        "web": {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.GOOGLE_REDIRECT_URI],
        }
    }


def build_authorization_url(state: str) -> Optional[str]:
    """Return the Google consent URL, or None if Calendar is not configured."""
    if not settings.calendar_enabled:
        return None
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(_client_config(), scopes=SCOPES)
    flow.redirect_uri = settings.GOOGLE_REDIRECT_URI
    url, _ = flow.authorization_url(
        access_type="offline",       # we need a refresh token
        include_granted_scopes="true",
        prompt="consent",
        state=state,
    )
    return url


def exchange_code(code: str) -> Optional[dict]:
    if not settings.calendar_enabled:
        return None
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(_client_config(), scopes=SCOPES)
    flow.redirect_uri = settings.GOOGLE_REDIRECT_URI
    flow.fetch_token(code=code)
    creds = flow.credentials
    return {
        "token": creds.token,
        "refresh_token": creds.refresh_token or "",
        "token_uri": creds.token_uri,
        "scopes": json.dumps(list(creds.scopes or SCOPES)),
        "expiry": creds.expiry,
    }


def save_credentials(session: Session, user_id: int, payload: dict) -> None:
    record = session.exec(
        select(GoogleCredential).where(GoogleCredential.user_id == user_id)
    ).first()
    if record is None:
        record = GoogleCredential(user_id=user_id, token="")
    record.token = payload["token"]
    # Google only returns a refresh token on first consent; keep the old one.
    record.refresh_token = payload.get("refresh_token") or record.refresh_token
    record.token_uri = payload.get("token_uri", record.token_uri)
    record.scopes = payload.get("scopes", record.scopes)
    record.expiry = payload.get("expiry")
    record.connected_at = clinic_now()
    session.add(record)
    session.commit()


def is_connected(session: Session, user_id: int) -> bool:
    return session.exec(
        select(GoogleCredential).where(GoogleCredential.user_id == user_id)
    ).first() is not None


# --------------------------------------------------------------------------- #
# Calendar operations
# --------------------------------------------------------------------------- #
def _service_for(session: Session, user_id: int):
    if not settings.calendar_enabled:
        return None
    record = session.exec(
        select(GoogleCredential).where(GoogleCredential.user_id == user_id)
    ).first()
    if record is None:
        return None

    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        token=record.token,
        refresh_token=record.refresh_token or None,
        token_uri=record.token_uri,
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
        scopes=json.loads(record.scopes) if record.scopes else SCOPES,
    )
    if creds.expired and creds.refresh_token:
        from google.auth.transport.requests import Request

        creds.refresh(Request())
        record.token = creds.token
        record.expiry = creds.expiry
        session.add(record)
        session.commit()

    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _event_body(summary: str, description: str, start: datetime, end: datetime) -> dict:
    return {
        "summary": summary,
        "description": description,
        "start": {"dateTime": start.isoformat(), "timeZone": TIMEZONE},
        "end": {"dateTime": end.isoformat(), "timeZone": TIMEZONE},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": 60}, {"method": "email", "minutes": 24 * 60}],
        },
    }


def create_event(
    session: Session, user_id: int, summary: str, description: str, start: datetime, end: datetime
) -> Optional[str]:
    """Returns the created event id, or None if it could not be created."""
    try:
        service = _service_for(session, user_id)
        if service is None:
            return None
        event = (
            service.events()
            .insert(calendarId=CALENDAR_ID, body=_event_body(summary, description, start, end))
            .execute()
        )
        return event.get("id")
    except Exception as exc:  # noqa: BLE001 - calendar must never break booking
        logger.error("Calendar create failed for user %s: %s", user_id, exc)
        return None


def update_event(
    session: Session, user_id: int, event_id: str, summary: str, description: str,
    start: datetime, end: datetime,
) -> bool:
    try:
        service = _service_for(session, user_id)
        if service is None or not event_id:
            return False
        service.events().update(
            calendarId=CALENDAR_ID, eventId=event_id,
            body=_event_body(summary, description, start, end),
        ).execute()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("Calendar update failed for user %s: %s", user_id, exc)
        return False


def delete_event(session: Session, user_id: int, event_id: str) -> bool:
    try:
        service = _service_for(session, user_id)
        if service is None or not event_id:
            return False
        service.events().delete(calendarId=CALENDAR_ID, eventId=event_id).execute()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("Calendar delete failed for user %s: %s", user_id, exc)
        return False
