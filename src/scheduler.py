"""Background scheduler for dispatching delayed-send emails.

When the user clicks Send, the email is saved with status ``pending`` and a
``send_after`` timestamp (now + 5 minutes).  A daemon thread started by
:class:`EmailScheduler` wakes up every few seconds, finds ``pending`` emails
whose time has arrived, and dispatches them via the Brevo API.

The standalone :func:`process_due_emails` performs the same check
synchronously, and is called on every Streamlit rerun so that due emails
are dispatched promptly even between thread ticks.
"""
from __future__ import annotations

import threading
from typing import Optional

from .brevo_client import AttachmentData, BrevoClient
from .database import Database, EmailRecord
from .settings import load_settings


def _send_one(db: Database, email: EmailRecord) -> None:
    """Dispatch a single email record through Brevo."""
    settings = load_settings(db)
    client = BrevoClient(
        api_key=settings.api_key,
        sender_name=email.sender_name or settings.sender_name,
        sender_email=email.sender_email,
        reply_to=email.reply_to or None,
    )

    from .brevo_client import parse_emails

    to_emails = parse_emails(email.to_recipients)
    cc = parse_emails(email.cc_recipients) or None
    bcc = parse_emails(email.bcc_recipients) or None

    # Convert stored attachments to the client format.
    db_attachments = db.get_attachments(email.id)
    attachments = [
        AttachmentData(filename=a.filename, content=a.content)
        for a in db_attachments
        if a.content
    ] or None

    result = client.send(
        to_emails=to_emails,
        subject=email.subject,
        body=email.body,
        content_type=email.content_type,
        cc=cc,
        bcc=bcc,
        reply_to=email.reply_to or None,
        attachments=attachments,
    )

    if result.success:
        db.update_email_status(email.id, "sent", provider_message_id=result.message_id)
    else:
        db.update_email_status(email.id, "failed", error_message=result.error)


def process_due_emails(db: Database) -> int:
    """Claim and send every due ``pending`` email.  Returns the count sent.

    Thread-safe: each email is atomically claimed via
    :meth:`Database.claim_email` before dispatch, so two callers (the
    background thread and a synchronous poll) will never double-send.
    """
    sent = 0
    for email in db.get_due_emails():
        if db.claim_email(email.id):
            try:
                _send_one(db, email)
                sent += 1
            except Exception as exc:  # never crash the caller
                db.update_email_status(email.id, "failed", error_message=f"Scheduler error: {exc}")
    return sent


class EmailScheduler:
    """Daemon-thread wrapper that periodically dispatches due emails."""

    def __init__(self, db: Database, check_interval: int = 10) -> None:
        self.db = db
        self.check_interval = check_interval
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="brevo-email-scheduler"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                process_due_emails(self.db)
            except Exception:
                pass  # keep the thread alive
            self._stop.wait(self.check_interval)
