"""Application settings, loaded from environment variables (.env file)."""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Core ---
    APP_NAME: str = "CareBridge Clinic"
    APP_BASE_URL: str = "http://localhost:8000"
    SECRET_KEY: str = "change-me-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 12

    # --- Database ---
    # SQLite by default so the project runs with zero setup.
    # In production set DATABASE_URL to a PostgreSQL URL.
    DATABASE_URL: str = "sqlite:///./clinic.db"

    # --- Booking rules ---
    SLOT_HOLD_MINUTES: int = 10          # how long a slot stays reserved while
                                         # the patient fills the symptom form
    BOOKING_HORIZON_DAYS: int = 14       # how far ahead slots are generated
    REMINDER_LEAD_HOURS: int = 24        # appointment reminder lead time

    # --- LLM ---
    LLM_PROVIDER: str = "gemini"         # "gemini" | "none"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gemini-2.0-flash"
    LLM_TIMEOUT_SECONDS: float = 20.0
    LLM_MAX_ATTEMPTS: int = 2

    # --- Email ---
    EMAIL_BACKEND: str = "console"       # "console" | "smtp"
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    EMAIL_FROM: str = "no-reply@carebridge.local"
    NOTIFICATION_MAX_ATTEMPTS: int = 5

    # --- Google Calendar ---
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/integrations/google/callback"

    # --- Background jobs ---
    ENABLE_SCHEDULER: bool = True

    @property
    def calendar_enabled(self) -> bool:
        return bool(self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_SECRET)

    @property
    def llm_enabled(self) -> bool:
        return self.LLM_PROVIDER != "none" and bool(self.LLM_API_KEY)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
