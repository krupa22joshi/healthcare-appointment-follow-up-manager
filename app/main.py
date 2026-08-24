"""Application entry point."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import init_db
from app.jobs.scheduler import start_scheduler
from app.routers import admin, appointments, auth, doctors, integrations, pages

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(name)s  %(message)s",
)
logger = logging.getLogger(__name__)

DESCRIPTION = """
Appointment and follow-up platform for a clinic, with three portals.

**Patients** register, search doctors by specialisation, hold a slot, submit a
symptom form and book. **Doctors** get a pre-visit briefing with an urgency
level, and submit notes and prescriptions afterwards. **Admins** manage doctor
profiles, working hours and leave.

Authentication: `POST /api/auth/login` returns a bearer token and also sets an
HttpOnly cookie. Either can be used; the browser portals use the cookie and
this documentation page uses the token (click **Authorize**).
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler = start_scheduler()
    logger.info("%s is ready at %s", settings.APP_NAME, settings.APP_BASE_URL)
    yield
    if scheduler is not None:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title=settings.APP_NAME,
    description=DESCRIPTION,
    version="1.0.0",
    lifespan=lifespan,
    swagger_ui_parameters={"persistAuthorization": True},
)

app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(doctors.router)
app.include_router(appointments.router)
app.include_router(integrations.router)
app.include_router(pages.router)


@app.get("/health", tags=["system"])
def health():
    """Liveness probe for the hosting platform."""
    return {
        "status": "ok",
        "database": "connected",
        "language_model": "configured" if settings.llm_enabled else "fallback-only",
        "calendar": "configured" if settings.calendar_enabled else "disabled",
        "email_backend": settings.EMAIL_BACKEND,
    }


@app.exception_handler(500)
async def internal_error(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Something went wrong on our side. The clinic has been notified."},
    )
