"""Registration, login and identity."""
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session

from app.config import settings
from app.database import get_session
from app.models import Role, User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import (
    COOKIE_NAME,
    create_access_token,
    get_current_user,
    get_user_by_email,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,                # not readable by JavaScript
        samesite="lax",               # blocks cross-site form posts
        secure=settings.APP_BASE_URL.startswith("https"),
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path="/",
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, response: Response, session: Session = Depends(get_session)):
    """Self-registration always creates a patient.

    Doctor accounts are created by an admin, and admin accounts are seeded, so
    role cannot be escalated by anything the client sends.
    """
    if get_user_by_email(session, payload.email):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with that email already exists.")

    user = User(
        email=payload.email.lower().strip(),
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        phone=payload.phone,
        role=Role.PATIENT,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    token = create_access_token(user)
    _set_session_cookie(response, token)
    return TokenResponse(
        access_token=token, role=user.role, user_id=user.id, full_name=user.full_name
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, response: Response, session: Session = Depends(get_session)):
    user = get_user_by_email(session, payload.email)
    # Same message for "no such user" and "wrong password" so the endpoint
    # cannot be used to discover which emails are registered.
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password.")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account has been deactivated.")

    token = create_access_token(user)
    _set_session_cookie(response, token)
    return TokenResponse(
        access_token=token, role=user.role, user_id=user.id, full_name=user.full_name
    )


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"detail": "Signed out."}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return UserOut(
        id=user.id, email=user.email, full_name=user.full_name,
        phone=user.phone, role=user.role,
    )
