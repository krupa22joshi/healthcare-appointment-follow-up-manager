"""Single source of truth for "what time is it".

The clinic runs in one timezone. Rather than scatter timezone conversions
through the code, every stored datetime is a naive datetime in **clinic local
time**, and every comparison uses `now()` from this module. That keeps slot
generation, hold expiry and reminders consistent with one another, and makes
the rule easy to state in review: *no naive UTC anywhere, no mixed clocks.*

To move the clinic to another timezone, change CLINIC_TIMEZONE and nothing else.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

CLINIC_TIMEZONE = "Asia/Kolkata"
_TZ = ZoneInfo(CLINIC_TIMEZONE)


def now() -> datetime:
    """Current clinic-local time as a naive datetime."""
    return datetime.now(_TZ).replace(tzinfo=None)


def today():
    return now().date()
