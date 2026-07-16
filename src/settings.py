"""Settings helpers: keys, snapshot loading and client construction."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .brevo_client import BrevoClient
from .database import Database

# Setting keys persisted in the ``settings`` table.
API_KEY = "brevo_api_key"
SENDER_NAME = "sender_name"
SENDER_EMAIL = "sender_email"
REPLY_TO = "reply_to"


@dataclass
class SettingsSnapshot:
    api_key: str = ""
    sender_name: str = ""
    sender_email: str = ""
    reply_to: str = ""


def load_settings(db: Database) -> SettingsSnapshot:
    """Load the current settings as a typed snapshot."""
    return SettingsSnapshot(
        api_key=db.get_setting(API_KEY, "") or "",
        sender_name=db.get_setting(SENDER_NAME, "") or "",
        sender_email=db.get_setting(SENDER_EMAIL, "") or "",
        reply_to=db.get_setting(REPLY_TO, "") or "",
    )


def build_client(db: Database) -> BrevoClient:
    """Construct a :class:`BrevoClient` from the stored settings."""
    s = load_settings(db)
    return BrevoClient(
        api_key=s.api_key,
        sender_name=s.sender_name,
        sender_email=s.sender_email,
        reply_to=s.reply_to or None,
    )


def is_configured(db: Database) -> bool:
    """True when both API key and a sender email are present."""
    s = load_settings(db)
    return bool(s.api_key and s.sender_email)


def configuration_status(db: Database) -> tuple[bool, list[str]]:
    """Return (is_ready, list_of_missing_fields) for user-facing hints."""
    s = load_settings(db)
    missing: list[str] = []
    if not s.api_key:
        missing.append("Brevo API key")
    if not s.sender_email:
        missing.append("Sender email")
    return (not missing, missing)
