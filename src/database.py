"""SQLite persistence layer for emails, templates, and settings."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "mail.db"


def _now() -> str:
    """UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
        conn = sqlite3.connect(self.db_path)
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
                    sent_at            TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_emails_created ON emails (created_at DESC);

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
    ) -> int:
        created = _now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO emails (
                    sender_name, sender_email, to_recipients, cc_recipients,
                    bcc_recipients, reply_to, subject, body, content_type,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            conn.execute("DELETE FROM emails WHERE id = ?", (email_id,))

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
