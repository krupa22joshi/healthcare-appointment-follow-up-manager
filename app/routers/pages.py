"""Server-rendered pages.

The portals are plain HTML served by Jinja2 and driven by small amounts of
JavaScript that call the same JSON API documented at /docs. There is no
separate frontend build step, which keeps the whole system to a single
deployable service - a deliberate choice for a project of this size.
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, select

from app.config import settings
from app.database import get_session
from app.models import DoctorProfile, Role, User
from app.security import get_current_user_optional

router = APIRouter(tags=["pages"], include_in_schema=False)
templates = Jinja2Templates(directory="app/templates")

TEMPLATE_FOR_ROLE = {
    Role.PATIENT: "patient.html",
    Role.DOCTOR: "doctor.html",
    Role.ADMIN: "admin.html",
}


@router.get("/", response_class=HTMLResponse)
def index(request: Request, user: User | None = Depends(get_current_user_optional)):
    if user is not None:
        return RedirectResponse("/portal", status_code=302)
    return templates.TemplateResponse(
        request=request, name="login.html", context={"app_name": settings.APP_NAME}
    )


@router.get("/portal", response_class=HTMLResponse)
def portal(
    request: Request,
    user: User | None = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    if user is None:
        return RedirectResponse("/", status_code=302)

    context = {
        "app_name": settings.APP_NAME,
        "user": user,
        "calendar_configured": settings.calendar_enabled,
        "hold_minutes": settings.SLOT_HOLD_MINUTES,
    }
    if user.role == Role.DOCTOR:
        context["profile"] = session.exec(
            select(DoctorProfile).where(DoctorProfile.user_id == user.id)
        ).first()

    return templates.TemplateResponse(
        request=request, name=TEMPLATE_FOR_ROLE[user.role], context=context
    )
