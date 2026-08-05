"""SQLite persistence layer for emails, templates, attachments, and settings."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "mail.db"

# --- Configuration constants ---
SEND_DELAY_SECONDS = 300  # 5-minute undo / recall window
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024        # 10 MB per file
MAX_TOTAL_ATTACHMENT_SIZE = 20 * 1024 * 1024  # 20 MB total across all files
MAX_CSV_FILE_SIZE = 5 * 1024 * 1024           # 5 MB
MAX_BULK_RECIPIENTS = 5000                     # per batch


def _now() -> str:
    """UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _now_plus(seconds: int) -> str:
    """UTC timestamp ``seconds`` from now, ISO-8601."""
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Dataclasses for typed row access
# --------------------------------------------------------------------------- #
@dataclass
class EmailRecord:
    id: int
    sender_name: str
    sender_email: str
    to_recipients: str
    cc_recipients: str
    bcc_recipients: str
    reply_to: str
    subject: str
    body: str
    content_type: str
    status: str
    provider_message_id: str
    error_message: str
    created_at: str
    sent_at: str
    send_after: str
    attachment_names: str
    batch_id: str


@dataclass
class Attachment:
    id: int
    email_id: int
    filename: str
    content_type: str
    size: int
    content: bytes


@dataclass
class Template:
    id: int
    name: str
    subject: str
    body: str
    content_type: str
    created_at: str
    updated_at: str


class Database:
    """Thin, transactional wrapper around a local SQLite file."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS emails (
                    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender_name        TEXT,
                    sender_email       TEXT NOT NULL,
                    to_recipients      TEXT NOT NULL,
                    cc_recipients      TEXT,
                    bcc_recipients     TEXT,
                    reply_to           TEXT,
                    subject            TEXT,
                    body               TEXT,
                    content_type       TEXT NOT NULL DEFAULT 'text/plain',
                    status             TEXT NOT NULL DEFAULT 'draft',
                    provider_message_id TEXT,
                    error_message      TEXT,
                    created_at         TEXT NOT NULL,
                    sent_at            TEXT,
                    send_after         TEXT,
                    attachment_names   TEXT,
                    batch_id           TEXT
                );

                CREATE TABLE IF NOT EXISTS attachments (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    email_id     INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
                    filename     TEXT NOT NULL,
                    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                    size         INTEGER NOT NULL,
                    content      BLOB NOT NULL
                );

                CREATE TABLE IF NOT EXISTS templates (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    name         TEXT NOT NULL UNIQUE,
                    subject      TEXT,
                    body         TEXT,
                    content_type TEXT NOT NULL DEFAULT 'text/plain',
                    created_at   TEXT NOT NULL,
                    updated_at   TEXT NOT NULL
                );
                """
            )
            # --- Migrations for pre-existing databases ---
            cols = {row[1] for row in conn.execute("PRAGMA table_info(emails)").fetchall()}
            if "send_after" not in cols:
                conn.execute("ALTER TABLE emails ADD COLUMN send_after TEXT")
            if "attachment_names" not in cols:
                conn.execute("ALTER TABLE emails ADD COLUMN attachment_names TEXT")
            if "batch_id" not in cols:
                conn.execute("ALTER TABLE emails ADD COLUMN batch_id TEXT")

            # --- Indexes (run after migrations to ensure columns exist) ---
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_emails_created ON emails (created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_emails_status  ON emails (status);
                CREATE INDEX IF NOT EXISTS idx_emails_batch   ON emails (batch_id);
                CREATE INDEX IF NOT EXISTS idx_attachments_email ON attachments (email_id);
                """
            )

    # ------------------------------------------------------------------ #
    # Settings (key/value store)
    # ------------------------------------------------------------------ #
    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_all_settings(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ------------------------------------------------------------------ #
    # Emails
    # ------------------------------------------------------------------ #
    def log_email(
        self,
        sender_name: str,
        sender_email: str,
        to_recipients: str,
        cc_recipients: str = "",
        bcc_recipients: str = "",
        reply_to: str = "",
        subject: str = "",
        body: str = "",
        content_type: str = "text/plain",
        status: str = "draft",
        send_after: Optional[str] = None,
        attachment_names: str = "",
        batch_id: str = "",
    ) -> int:
        created = _now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO emails (
                    sender_name, sender_email, to_recipients, cc_recipients,
                    bcc_recipients, reply_to, subject, body, content_type,
                    status, created_at, send_after, attachment_names, batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sender_name,
                    sender_email,
                    to_recipients,
                    cc_recipients,
                    bcc_recipients,
                    reply_to,
                    subject,
                    body,
                    content_type,
                    status,
                    created,
                    send_after,
                    attachment_names,
                    batch_id,
                ),
            )
            return int(cur.lastrowid)

    def update_email_status(
        self,
        email_id: int,
        status: str,
        provider_message_id: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        sent_at = _now() if status == "sent" else None
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE emails
                   SET status = ?,
                       provider_message_id = COALESCE(?, provider_message_id),
                       error_message = ?,
                       sent_at = COALESCE(?, sent_at)
                 WHERE id = ?
                """,
                (status, provider_message_id, error_message, sent_at, email_id),
            )

    def list_emails(self, limit: int = 100) -> list[EmailRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM emails ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_email(r) for r in rows]

    def get_email(self, email_id: int) -> Optional[EmailRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
        return self._row_to_email(row) if row else None

    def delete_email(self, email_id: int) -> None:
        with self._connect() as conn:
            # Manual cascade (in case FK pragma wasn't active on old rows)
            conn.execute("DELETE FROM attachments WHERE email_id = ?", (email_id,))
            conn.execute("DELETE FROM emails WHERE id = ?", (email_id,))

    # -- Delayed-send helpers ----------------------------------------- #

    def get_due_emails(self) -> list[EmailRecord]:
        """Return all ``pending`` emails whose ``send_after`` has passed."""
        now = _now()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM emails WHERE status = 'pending' AND send_after <= ? ORDER BY send_after",
                (now,),
            ).fetchall()
        return [self._row_to_email(r) for r in rows]

    def claim_email(self, email_id: int) -> bool:
        """Atomically transition an email from ``pending`` to ``sending``.

        Returns True if this caller won the claim (safe to send),
        False if another thread already claimed or recalled it.
        """
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE emails SET status = 'sending' WHERE id = ? AND status = 'pending'",
                (email_id,),
            )
            return cur.rowcount > 0

    def recall_email(self, email_id: int) -> bool:
        """Recall (cancel) a ``pending`` email before it is dispatched.

        Returns True on success, False if the email is no longer recallable
        (already sending, sent, or recalled).
        """
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE emails SET status = 'recalled' WHERE id = ? AND status = 'pending'",
                (email_id,),
            )
            return cur.rowcount > 0

    def list_pending_emails(self) -> list[EmailRecord]:
        """Return all emails in ``pending`` status (within the undo window)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM emails WHERE status = 'pending' ORDER BY send_after"
            ).fetchall()
        return [self._row_to_email(r) for r in rows]

    # -- Batch operations ----------------------------------------------- #

    def log_batch_emails(
        self,
        recipients: list[dict[str, str]],
        batch_id: str,
        attachment_names: str = "[]",
    ) -> list[int]:
        """Insert multiple pending email records in a single transaction.

        Each dict in ``recipients`` must contain keys: ``to_recipients``,
        ``subject``, ``body``, ``content_type``, ``cc_recipients``,
        ``bcc_recipients``, ``reply_to``, ``sender_name``, ``sender_email``.
        Returns the list of generated email IDs.
        """
        if not recipients:
            return []

        send_after = _now_plus(SEND_DELAY_SECONDS)
        created = _now()

        rows_data = [
            (
                r["sender_name"], r["sender_email"], r["to_recipients"],
                r.get("cc_recipients", ""), r.get("bcc_recipients", ""),
                r.get("reply_to", ""), r.get("subject", ""), r.get("body", ""),
                r.get("content_type", "text/plain"), "pending",
                created, send_after, attachment_names, batch_id,
            )
            for r in recipients
        ]

        ids: list[int] = []
        with self._connect() as conn:
            for row in rows_data:
                cur = conn.execute(
                    """
                    INSERT INTO emails (
                        sender_name, sender_email, to_recipients, cc_recipients,
                        bcc_recipients, reply_to, subject, body, content_type,
                        status, created_at, send_after, attachment_names, batch_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    row,
                )
                ids.append(int(cur.lastrowid))
        return ids

    def get_batch_emails(self, batch_id: str) -> list[EmailRecord]:
        """Return all emails belonging to a batch, ordered by ID."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM emails WHERE batch_id = ? ORDER BY id", (batch_id,)
            ).fetchall()
        return [self._row_to_email(r) for r in rows]

    def get_batch_stats(self, batch_id: str) -> dict[str, int]:
        """Return status counts for a batch: {total, pending, sending, sent, failed, recalled}."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM emails WHERE batch_id = ? GROUP BY status",
                (batch_id,),
            ).fetchall()
        stats = {
            "total": 0, "pending": 0, "sending": 0,
            "sent": 0, "failed": 0, "recalled": 0,
        }
        for r in rows:
            status = r["status"]
            if status in stats:
                stats[status] = r["cnt"]
            stats["total"] += r["cnt"]
        return stats

    def recall_batch(self, batch_id: str) -> int:
        """Recall all ``pending`` emails in a batch. Returns count of recalled."""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE emails SET status = 'recalled' WHERE batch_id = ? AND status = 'pending'",
                (batch_id,),
            )
            return cur.rowcount

    def list_batches(self, limit: int = 50) -> list[dict]:
        """List recent batches with their stats, ordered by newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    batch_id,
                    MIN(created_at) as created_at,
                    COUNT(*) as total,
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) as pending,
                    SUM(CASE WHEN status = 'sending' THEN 1 ELSE 0 END) as sending,
                    SUM(CASE WHEN status = 'sent' THEN 1 ELSE 0 END) as sent,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) as failed,
                    SUM(CASE WHEN status = 'recalled' THEN 1 ELSE 0 END) as recalled
                FROM emails
                WHERE batch_id IS NOT NULL AND batch_id != ''
                GROUP BY batch_id
                ORDER BY MIN(created_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_email(row: sqlite3.Row) -> EmailRecord:
        return EmailRecord(
            id=row["id"],
            sender_name=row["sender_name"] or "",
            sender_email=row["sender_email"],
            to_recipients=row["to_recipients"],
            cc_recipients=row["cc_recipients"] or "",
            bcc_recipients=row["bcc_recipients"] or "",
            reply_to=row["reply_to"] or "",
            subject=row["subject"] or "",
            body=row["body"] or "",
            content_type=row["content_type"],
            status=row["status"],
            provider_message_id=row["provider_message_id"] or "",
            error_message=row["error_message"] or "",
            created_at=row["created_at"],
            sent_at=row["sent_at"] or "",
            send_after=row["send_after"] or "",
            attachment_names=row["attachment_names"] or "",
            batch_id=row["batch_id"] or "",
        )

    # ------------------------------------------------------------------ #
    # Attachments
    # ------------------------------------------------------------------ #
    def add_attachment(
        self, email_id: int, filename: str, content_type: str, size: int, content: bytes
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO attachments (email_id, filename, content_type, size, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (email_id, filename, content_type or "application/octet-stream", size, content),
            )
            return int(cur.lastrowid)

    def get_attachments(self, email_id: int, include_content: bool = True) -> list[Attachment]:
        cols = "*" if include_content else "id, email_id, filename, content_type, size, '' AS content"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM attachments WHERE email_id = ? ORDER BY id", (email_id,)
            ).fetchall()
        return [self._row_to_attachment(r) for r in rows]

    @staticmethod
    def _row_to_attachment(row: sqlite3.Row) -> Attachment:
        return Attachment(
            id=row["id"],
            email_id=row["email_id"],
            filename=row["filename"],
            content_type=row["content_type"],
            size=row["size"],
            content=row["content"] if isinstance(row["content"], bytes) else b"",
        )

    # ------------------------------------------------------------------ #
    # Templates
    # ------------------------------------------------------------------ #
    def list_templates(self) -> list[Template]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM templates ORDER BY name").fetchall()
        return [self._row_to_template(r) for r in rows]

    def get_template(self, template_id: int) -> Optional[Template]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
        return self._row_to_template(row) if row else None

    def upsert_template(
        self, name: str, subject: str, body: str, content_type: str = "text/plain"
    ) -> int:
        now = _now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO templates (name, subject, body, content_type, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    subject = excluded.subject,
                    body = excluded.body,
                    content_type = excluded.content_type,
                    updated_at = excluded.updated_at
                RETURNING id
                """,
                (name.strip(), subject, body, content_type, now, now),
            )
            row = cur.fetchone()
            return int(row["id"])

    def delete_template(self, template_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM templates WHERE id = ?", (template_id,))

    @staticmethod
    def _row_to_template(row: sqlite3.Row) -> Template:
        return Template(
            id=row["id"],
            name=row["name"],
            subject=row["subject"] or "",
            body=row["body"] or "",
            content_type=row["content_type"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
