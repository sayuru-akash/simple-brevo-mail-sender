"""Brevo (formerly Sendinblue) Transactional Email API client."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Optional

import requests

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
BREVO_ACCOUNT_URL = "https://api.brevo.com/v3/account"

# Lightweight, dependency-free email address validation.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email(email: str) -> bool:
    """Return True when ``email`` looks like a syntactically valid address."""
    return bool(email and _EMAIL_RE.match(email.strip()))


def parse_emails(raw: str) -> list[str]:
    """Parse a comma/semicolon separated string into a list of addresses."""
    if not raw:
        return []
    return [e.strip() for e in raw.replace(";", ",").split(",") if e.strip()]


@dataclass
class SendResult:
    """Outcome of a single send attempt."""

    success: bool
    message_id: Optional[str] = None
    error: Optional[str] = None
    status_code: Optional[int] = None


class BrevoError(Exception):
    """Raised when the Brevo API rejects a request."""


@dataclass
class AttachmentData:
    """Lightweight carrier for an attachment passed to :meth:`BrevoClient.send`."""

    filename: str
    content: bytes


class BrevoClient:
    """Thin wrapper around the Brevo transactional email REST API."""

    def __init__(
        self,
        api_key: str,
        sender_name: str,
        sender_email: str,
        reply_to: Optional[str] = None,
        timeout: int = 30,
    ) -> None:
        self.api_key = api_key
        self.sender_name = sender_name or sender_email
        self.sender_email = sender_email
        self.reply_to = reply_to
        self.timeout = timeout

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    def _validate_config(self) -> None:
        if not self.api_key:
            raise ValueError("Brevo API key is not configured.")
        if not is_valid_email(self.sender_email):
            raise ValueError(f"Invalid sender email address: {self.sender_email!r}")

    @staticmethod
    def _recipients(emails: list[str], label: str) -> list[str]:
        invalid = [e for e in emails if not is_valid_email(e)]
        if invalid:
            raise ValueError(f"Invalid {label}: {', '.join(invalid)}")
        return emails

    def _headers(self) -> dict[str, str]:
        return {
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": self.api_key,
        }

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def send(
        self,
        to_emails: list[str],
        subject: str,
        body: str,
        content_type: str = "text/plain",
        cc: Optional[list[str]] = None,
        bcc: Optional[list[str]] = None,
        reply_to: Optional[str] = None,
        attachments: Optional[list[AttachmentData]] = None,
    ) -> SendResult:
        """Send a transactional email through Brevo.

        Returns a :class:`SendResult` instead of raising, so the caller can
        persist status to the database uniformly.
        """
        try:
            self._validate_config()
            if not to_emails:
                raise ValueError("At least one recipient (To) is required.")
            self._recipients(to_emails, "recipient(s)")

            payload: dict = {
                "sender": {"name": self.sender_name, "email": self.sender_email},
                "to": [{"email": e} for e in to_emails],
                "subject": subject.strip() or "(no subject)",
            }
            if cc:
                payload["cc"] = [{"email": e} for e in self._recipients(cc, "cc recipient(s)") if is_valid_email(e)]
            if bcc:
                payload["bcc"] = [{"email": e} for e in self._recipients(bcc, "bcc recipient(s)") if is_valid_email(e)]

            effective_reply_to = reply_to or self.reply_to
            if effective_reply_to and is_valid_email(effective_reply_to):
                payload["replyTo"] = {"email": effective_reply_to}

            if content_type == "text/html":
                payload["htmlContent"] = body
            else:
                payload["textContent"] = body

            if attachments:
                payload["attachment"] = [
                    {
                        "name": a.filename,
                        "content": base64.b64encode(a.content).decode("ascii"),
                    }
                    for a in attachments
                    if a.content  # skip empty files
                ]

            resp = requests.post(
                BREVO_SEND_URL, json=payload, headers=self._headers(), timeout=self.timeout
            )
        except ValueError as exc:
            return SendResult(False, error=str(exc))
        except requests.RequestException as exc:
            return SendResult(False, error=f"Network error: {exc}")

        if resp.status_code in (200, 201):
            data = resp.json()
            return SendResult(True, message_id=data.get("messageId"), status_code=resp.status_code)

        return SendResult(
            False,
            error=self._format_api_error(resp),
            status_code=resp.status_code,
        )

    def verify_api_key(self) -> tuple[bool, str]:
        """Validate the API key against the Brevo account endpoint."""
        if not self.api_key:
            return False, "No API key configured."
        try:
            resp = requests.get(
                BREVO_ACCOUNT_URL,
                headers={"accept": "application/json", "api-key": self.api_key},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            return False, f"Network error: {exc}"

        if resp.status_code == 200:
            data = resp.json()
            email = data.get("email", "")
            company = data.get("companyName") or email or "Brevo account"
            return True, f"Connected to Brevo as {company} ({email})."
        if resp.status_code in (401, 403):
            return False, "Authentication failed. Check that your API key is valid."
        return False, f"Unexpected response (HTTP {resp.status_code}): {self._format_api_error(resp)}"

    @staticmethod
    def _format_api_error(resp: requests.Response) -> str:
        try:
            data = resp.json()
            msg = data.get("message") or data.get("error") or resp.text
            code = data.get("code")
            return f"[{code}] {msg}" if code else str(msg)
        except ValueError:
            return resp.text.strip() or resp.reason
