"""Google Calendar OAuth 2.0 connect flow."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from app.config import settings
from app.database import get_session
from app.models import User
from app.security import decode_token, get_current_user
from app.security import create_access_token
from app.services import calendar_service

router = APIRouter(prefix="/integrations/google", tags=["integrations"])


@router.get("/status")
def status_(session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    return {
        "configured": settings.calendar_enabled,
        "connected": calendar_service.is_connected(session, user.id),
    }


@router.get("/connect")
def connect(user: User = Depends(get_current_user)):
    """Send the user to Google's consent screen.

    The `state` parameter carries a signed token identifying the user, so the
    callback can be trusted to belong to the account that started the flow.
    """
    if not settings.calendar_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google Calendar is not configured on this deployment.",
        )
    url = calendar_service.build_authorization_url(state=create_access_token(user))
    return RedirectResponse(url)


@router.get("/callback")
def callback(
    code: str = Query(...),
    state: str = Query(...),
    session: Session = Depends(get_session),
):
    payload = decode_token(state)
    if payload is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The Google sign-in link has expired.")

    try:
        credentials = calendar_service.exchange_code(code)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Could not complete Google sign-in: {exc}")

    if credentials is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google Calendar is not configured.")

    calendar_service.save_credentials(session, int(payload["sub"]), credentials)
    return RedirectResponse("/portal?calendar=connected", status_code=302)


@router.post("/disconnect")
def disconnect(session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    from sqlmodel import select

    from app.models import GoogleCredential

    record = session.exec(
        select(GoogleCredential).where(GoogleCredential.user_id == user.id)
    ).first()
    if record is not None:
        session.delete(record)
        session.commit()
    return {"detail": "Google Calendar disconnected."}
