"""Simple Brevo Mail Sender - Streamlit front end.

Run with:
    streamlit run app.py
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import streamlit as st

from src import settings as cfg
from src.brevo_client import is_valid_email, parse_emails
from src.csv_processor import (
    MAX_BULK_RECIPIENTS,
    MAX_CSV_FILE_SIZE,
    CSVValidationResult,
    extract_variables,
    generate_sample_csv,
    parse_csv,
    resolve_template,
    validate_csv,
)
from src.database import (
    MAX_ATTACHMENT_SIZE,
    MAX_TOTAL_ATTACHMENT_SIZE,
    SEND_DELAY_SECONDS,
    Database,
)
from src.scheduler import EmailScheduler, process_due_emails
from src.settings import configuration_status, load_settings

# --------------------------------------------------------------------------- #
# Page configuration & styling
# --------------------------------------------------------------------------- #
st.set_page_config(
    page_title="Brevo Mail Sender",
    page_icon="✉️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
      .block-container {padding-top: 1.5rem; padding-bottom: 3rem; max-width: 1100px;}
      .app-header {display:flex; align-items:center; gap:.6rem; margin-bottom:.2rem;}
      .app-header h1 {font-size:1.6rem; margin:0;}
      .app-header .subtitle {color:#888; font-size:.85rem;}
      .stTextArea textarea {font-family: ui-monospace, SFMono-Regular, Menlo, monospace;}
      .recipients-help {font-size:.8rem; color:#888;}
      .pill {font-size:.7rem; padding:.15rem .5rem; border-radius:999px; font-weight:600;}
      .pill-success {background:#dcfce7; color:#166534;}
      .pill-failed  {background:#fee2e2; color:#991b1b;}
      .pill-pending {background:#fef9c3; color:#854d0e;}
      .pill-sending {background:#dbeafe; color:#1e40af;}
      .pill-recalled{background:#f3e8ff; color:#6b21a8;}
      .pill-draft   {background:#e2e8f0; color:#475569;}
      .pill-batch   {background:#e0f2fe; color:#0369a1; font-size:.75rem;}
    </style>
    """,
    unsafe_allow_html=True,
)


# --------------------------------------------------------------------------- #
# Cached singletons
# --------------------------------------------------------------------------- #
@st.cache_resource
def get_db() -> Database:
    return Database()


@st.cache_resource
def _ensure_scheduler() -> EmailScheduler:
    """Start the background email-dispatch thread (once per session)."""
    scheduler = EmailScheduler(Database())
    scheduler.start()
    return scheduler


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _app_header(current: str) -> None:
    st.markdown(
        f"""
        <div class="app-header">
          <div style="font-size:1.9rem;">✉️</div>
          <div>
            <h1>Brevo Mail Sender</h1>
            <div class="subtitle">{current}</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _status_pill(status: str) -> str:
    css = {
        "sent": "pill-success",
        "failed": "pill-failed",
        "pending": "pill-pending",
        "sending": "pill-sending",
        "recalled": "pill-recalled",
    }.get(status, "pill-draft")
    return f'<span class="pill {css}">{status.upper()}</span>'


def _time_remaining(send_after: str) -> str:
    """Human-readable countdown from the ``send_after`` ISO timestamp."""
    if not send_after:
        return "—"
    try:
        target = datetime.fromisoformat(send_after)
    except (ValueError, TypeError):
        return "—"
    diff = (target - datetime.now(timezone.utc)).total_seconds()
    if diff <= 0:
        return "sending…"
    return f"{int(diff // 60)}m {int(diff % 60)}s"


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


# --------------------------------------------------------------------------- #
# Sidebar navigation
# --------------------------------------------------------------------------- #
def _sidebar() -> str:
    db = get_db()
    ready, _ = configuration_status(db)

    with st.sidebar:
        st.markdown("### ✉️ Mail Client")
        page = st.radio(
            "Navigation",
            ["Compose", "Bulk Send", "Sent Mail", "Templates", "Settings"],
            label_visibility="collapsed",
        )

        st.divider()
        if ready:
            s = load_settings(db)
            st.success("Ready to send", icon="✅")
            st.caption(f"From: {s.sender_name} <{s.sender_email}>" if s.sender_name else f"From: {s.sender_email}")
        else:
            st.warning("Not configured", icon="⚙️")
            if st.button("Open Settings", use_container_width=True):
                st.session_state["nav"] = "Settings"

        # Show pending count if any
        pending = db.list_pending_emails()
        if pending:
            st.divider()
            st.warning(f"{len(pending)} email(s) pending", icon="⏳")
            st.caption(f"Sends in {_time_remaining(pending[0].send_after)}")

        st.divider()
        delay_min = SEND_DELAY_SECONDS // 60
        st.caption(f"Local SQLite • Brevo API • {delay_min}-min undo • GPL-3.0")

    return st.session_state.get("nav", page)


# --------------------------------------------------------------------------- #
# Compose page
# --------------------------------------------------------------------------- #
def page_compose(db: Database) -> None:
    _app_header("Compose & send a new email")

    # --- Undo banner after sending ---
    last_sent = st.session_state.get("_last_sent_id")
    if last_sent is not None:
        email = db.get_email(last_sent)
        if email and email.status == "pending":
            _show_undo_banner(db, email)
            return
        # Email is no longer pending (sent / recalled / deleted) — clear and continue
        st.session_state.pop("_last_sent_id", None)

    ready, missing = configuration_status(db)
    if not ready:
        st.warning("Configuration incomplete. Set " + ", ".join(missing) + " in **Settings** before sending.")
        if st.button("Go to Settings"):
            st.session_state["nav"] = "Settings"
            st.rerun()

    s = load_settings(db)
    delay_min = SEND_DELAY_SECONDS // 60

    # Pre-fill the form when a template was selected for loading.
    load_tpl_id = st.session_state.pop("_load_template", None)
    tpl_subj, tpl_body, tpl_ctype = "", "", 0
    if load_tpl_id is not None:
        tpl = db.get_template(load_tpl_id)
        if tpl:
            tpl_subj, tpl_body = tpl.subject, tpl.body
            tpl_ctype = 1 if tpl.content_type == "text/html" else 0
            st.toast(f"Loaded template '{tpl.name}'.", icon="📝")

    with st.container(border=True):
        col_to, col_cc, col_bcc = st.columns([2, 1, 1])
        with col_to:
            to_raw = st.text_input("To *", placeholder="alice@example.com, bob@example.com")
        with col_cc:
            cc_raw = st.text_input("CC", placeholder="optional")
        with col_bcc:
            bcc_raw = st.text_input("BCC", placeholder="optional")

        subject = st.text_input("Subject *", value=tpl_subj, placeholder="A short, clear subject")

        body_col, opt_col = st.columns([4, 1])
        with opt_col:
            content_type = st.radio(
                "Body format",
                ["Plain text", "HTML"],
                index=tpl_ctype,
                horizontal=False,
                help="HTML emails support rich formatting.",
            )
            reply_to = st.text_input("Reply-To", value=s.reply_to, placeholder="defaults to sender")
        ctype = "text/html" if content_type == "HTML" else "text/plain"

        # Body + live preview
        body_tab, preview_tab = st.tabs(["✍️ Write", "👁 Preview"])
        with body_tab:
            body = st.text_area(
                "Message body",
                value=tpl_body,
                height=260,
                placeholder="Write your message here...",
                label_visibility="collapsed",
            )
        with preview_tab:
            if not body.strip():
                st.info("Nothing to preview yet.")
            elif ctype == "text/html":
                st.components.v1.html(body, height=320, scrolling=True)
            else:
                st.markdown(body)

        # --- Attachments ---
        uploaded_files = st.file_uploader(
            "📎 Attachments",
            accept_multiple_files=True,
            help=(
                f"Max {_fmt_size(MAX_ATTACHMENT_SIZE)} per file, "
                f"{_fmt_size(MAX_TOTAL_ATTACHMENT_SIZE)} total."
            ),
        )

        st.markdown(
            f'<div class="recipients-help">'
            f"Separate multiple recipients with commas or semicolons. "
            f"Sending has a {delay_min}-minute undo window."
            f"</div>",
            unsafe_allow_html=True,
        )

        send_col, clear_col, save_col = st.columns([1, 1, 1])
        with send_col:
            send_clicked = st.button("📨 Send email", type="primary", use_container_width=True, disabled=not ready)
        with clear_col:
            if st.button("🧹 Clear", use_container_width=True):
                st.rerun()
        with save_col:
            if st.button("💾 Save as template", use_container_width=True) and body.strip():
                st.session_state["_pending_template"] = {
                    "subject": subject,
                    "body": body,
                    "content_type": ctype,
                }
                st.session_state["nav"] = "Templates"
                st.rerun()

    if send_clicked:
        email_id = _do_send(db, s, to_raw, cc_raw, bcc_raw, subject, body, ctype, reply_to, uploaded_files)
        if email_id is not None:
            st.session_state["_last_sent_id"] = email_id
            st.rerun()


def _show_undo_banner(db: Database, email) -> None:
    """Full-screen undo confirmation shown right after clicking Send."""
    delay_min = SEND_DELAY_SECONDS // 60

    with st.container(border=True):
        st.success(f"✉️ Email scheduled! It will auto-send after the {delay_min}-minute undo window.")

        # Live countdown
        @st.fragment(run_every=timedelta(seconds=1))
        def _countdown():
            st.markdown(f"**Sends in:** {_time_remaining(email.send_after)}")
        _countdown()

        st.caption(f"**To:** {email.to_recipients}  |  **Subject:** {email.subject or '(no subject)'}")
        if email.attachment_names:
            try:
                atts = json.loads(email.attachment_names)
                st.caption("**Attachments:** " + ", ".join(a["name"] for a in atts))
            except (json.JSONDecodeError, KeyError):
                pass

        col1, col2 = st.columns(2)
        if col1.button("↩️ Undo Send", type="primary", use_container_width=True):
            if db.recall_email(email.id):
                st.toast("Email recalled — it will not be sent.", icon="↩️")
            else:
                st.toast("Too late — the email is already being dispatched.", icon="⚠️")
            st.session_state.pop("_last_sent_id", None)
            st.rerun()
        if col2.button("✍️ Compose another", use_container_width=True):
            st.session_state.pop("_last_sent_id", None)
            st.rerun()


def _do_send(db, s, to_raw, cc_raw, bcc_raw, subject, body, ctype, reply_to, uploaded_files):
    """Validate inputs, save as ``pending`` with a delayed ``send_after``.

    Returns the new email_id on success, or ``None`` on validation failure.
    """
    # --- Validate recipients ---
    to_emails = parse_emails(to_raw)
    if not to_emails:
        st.error("Please add at least one recipient in the **To** field.")
        return None
    bad_to = [e for e in to_emails if not is_valid_email(e)]
    if bad_to:
        st.error(f"Invalid recipient address(es): {', '.join(bad_to)}")
        return None
    if not subject.strip():
        st.error("Subject cannot be empty.")
        return None

    cc_emails = parse_emails(cc_raw)
    bcc_emails = parse_emails(bcc_raw)
    for label, lst in (("CC", cc_emails), ("BCC", bcc_emails)):
        bad = [e for e in lst if not is_valid_email(e)]
        if bad:
            st.error(f"Invalid {label} address(es): {', '.join(bad)}")
            return None

    # --- Validate & collect attachments ---
    files: list[dict] = []
    total_size = 0
    if uploaded_files:
        for f in uploaded_files:
            data = f.getvalue()
            size = len(data)
            if size == 0:
                continue
            if size > MAX_ATTACHMENT_SIZE:
                st.error(f"File '{f.name}' is too large (max {_fmt_size(MAX_ATTACHMENT_SIZE)}).")
                return None
            total_size += size
            files.append({
                "name": f.name,
                "type": f.type or "application/octet-stream",
                "size": size,
                "data": data,
            })
        if total_size > MAX_TOTAL_ATTACHMENT_SIZE:
            st.error(f"Total attachment size exceeds {_fmt_size(MAX_TOTAL_ATTACHMENT_SIZE)}.")
            return None

    attachment_meta = json.dumps([{"name": fl["name"], "size": fl["size"]} for fl in files]) if files else ""

    # --- Save as pending with delayed send ---
    from src.database import _now_plus

    send_after = _now_plus(SEND_DELAY_SECONDS)
    email_id = db.log_email(
        sender_name=s.sender_name,
        sender_email=s.sender_email,
        to_recipients=to_raw.strip(),
        cc_recipients=cc_raw.strip(),
        bcc_recipients=bcc_raw.strip(),
        reply_to=reply_to.strip(),
        subject=subject.strip(),
        body=body,
        content_type=ctype,
        status="pending",
        send_after=send_after,
        attachment_names=attachment_meta,
    )

    for fl in files:
        db.add_attachment(email_id, fl["name"], fl["type"], fl["size"], fl["data"])

    delay_min = SEND_DELAY_SECONDS // 60
    st.toast(f"Scheduled! Auto-sends in {delay_min} minutes. Undo available.", icon="⏳")
    return email_id


# --------------------------------------------------------------------------- #
# Bulk Send page
# --------------------------------------------------------------------------- #
def page_bulk(db: Database) -> None:
    _app_header("Bulk send with CSV")

    ready, missing = configuration_status(db)
    if not ready:
        st.warning("Configuration incomplete. Set " + ", ".join(missing) + " in **Settings** before sending.")
        if st.button("Go to Settings"):
            st.session_state["nav"] = "Settings"
            st.rerun()
        return

    s = load_settings(db)
    delay_min = SEND_DELAY_SECONDS // 60

    # Step 1 — CSV Upload
    st.subheader("1. Upload recipient CSV")
    st.caption(
        f"The CSV must have an **email** column. Additional columns like "
        f"`first_name`, `company`, etc. can be used as `{{{{variable}}}}` "
        f"placeholders in your template. Max {MAX_BULK_RECIPIENTS:,} rows, "
        f"{_fmt_size(MAX_CSV_FILE_SIZE)} file size."
    )

    dl_col, _ = st.columns([1, 3])
    with dl_col:
        st.download_button(
            "⬇ Download sample CSV",
            data=generate_sample_csv(),
            file_name="sample_recipients.csv",
            mime="text/csv",
            key="dl_sample_csv",
        )

    uploaded_csv = st.file_uploader(
        "CSV file",
        type=["csv"],
        accept_multiple_files=False,
        key="bulk_csv",
    )

    validation: CSVValidationResult | None = None
    if uploaded_csv is not None:
        content = uploaded_csv.getvalue()
        if len(content) > MAX_CSV_FILE_SIZE:
            st.error(f"File too large ({_fmt_size(len(content))}). Maximum is {_fmt_size(MAX_CSV_FILE_SIZE)}.")
        else:
            headers, rows = parse_csv(content)
            validation = validate_csv(headers, rows)

            if validation.errors:
                for err in validation.errors:
                    st.error(err)
            else:
                st.success(f"✅ {validation.total_valid} valid recipient(s) loaded")
                if validation.warnings:
                    for warn in validation.warnings:
                        st.warning(warn)

                # Preview first 10 rows
                with st.expander(f"📋 Preview — {len(validation.headers)} columns, {validation.total_valid} rows"):
                    preview_data = {
                        "Row": list(range(1, min(11, validation.total_valid) + 1)),
                    }
                    for h in validation.headers:
                        preview_data[h] = [
                            validation.valid_rows[i - 1].get(h, "")
                            for i in range(1, min(11, validation.total_valid) + 1)
                        ]
                    st.dataframe(preview_data, use_container_width=True, hide_index=True)

                # Show available variables as badges
                st.caption("Available variables:")
                badges = " ".join(
                    f'<span class="pill pill-batch">{h}</span>'
                    for h in validation.headers
                )
                st.markdown(badges, unsafe_allow_html=True)

    # Step 2 — Compose (only if we have valid recipients)
    if validation is None or not validation.valid:
        return

    st.divider()
    st.subheader("2. Compose email")

    subject = st.text_input(
        "Subject *",
        placeholder="Hello {{first_name}}, welcome to {{company}}!",
        key="bulk_subject",
    )
    body_format = st.radio("Body format", ["Plain text", "HTML"], horizontal=True, key="bulk_ctype")
    ctype = "text/html" if body_format == "HTML" else "text/plain"
    body = st.text_area(
        "Message body",
        height=240,
        placeholder="Dear {{first_name}} {{last_name}},\n\nWelcome to {{company}}! ...",
        key="bulk_body",
    )

    col_cc, col_bcc = st.columns(2)
    with col_cc:
        cc_raw = st.text_input("CC (applied to all)", placeholder="optional", key="bulk_cc")
    with col_bcc:
        bcc_raw = st.text_input("BCC (applied to all)", placeholder="optional", key="bulk_bcc")
    reply_to = st.text_input("Reply-To", value=s.reply_to, placeholder="defaults to sender", key="bulk_replyto")

    # Attachments
    uploaded_files = st.file_uploader(
        "📎 Attachments (same files sent to all recipients)",
        accept_multiple_files=True,
        help=(
            f"Max {_fmt_size(MAX_ATTACHMENT_SIZE)} per file, "
            f"{_fmt_size(MAX_TOTAL_ATTACHMENT_SIZE)} total."
        ),
        key="bulk_attachments",
    )

    # --- Variable warnings ---
    if subject or body:
        used_vars = set(extract_variables(subject)) | set(extract_variables(body))
        csv_vars = {h for h in validation.headers if h.lower() != "email"}
        unknown = used_vars - csv_vars
        if unknown:
            badge_html = " ".join(
                f'<span class="pill pill-failed">{v}</span>' for v in sorted(unknown)
            )
            st.warning(
                f"Variables in template not found in CSV columns: {badge_html}. "
                f"These will appear as-is in the sent emails.",
            )
        unused = csv_vars - used_vars - {"email"}
        if unused:
            badge_html = " ".join(
                f'<span class="pill pill-batch">{v}</span>' for v in sorted(unused)
            )
            st.info(f"CSV columns not used in template: {badge_html}")

    # --- Live preview ---
    if validation.valid_rows and (subject or body):
        st.divider()
        st.subheader("3. Preview")
        row = validation.valid_rows[0]
        preview_subject = resolve_template(subject, row)
        preview_body = resolve_template(body, row)

        with st.container(border=True):
            st.caption(
                f"Showing first recipient: **{row.get(_find_email_col(validation.headers), '')}**"
            )
            preview_col1, preview_col2 = st.columns(2)
            with preview_col1:
                st.markdown(f"**From:** {s.sender_name} &lt;{s.sender_email}&gt;")
                st.markdown(f"**To:** {row.get(_find_email_col(validation.headers), '')}")
                st.markdown(f"**Subject:** {preview_subject or '(no subject)'}")
            with preview_col2:
                if cc_raw.strip():
                    st.markdown(f"**CC:** {cc_raw.strip()}")
                if bcc_raw.strip():
                    st.markdown(f"**BCC:** {bcc_raw.strip()}")
                if reply_to.strip():
                    st.markdown(f"**Reply-To:** {reply_to.strip()}")

            st.markdown("---")
            if ctype == "text/html":
                st.components.v1.html(preview_body, height=240, scrolling=True)
            else:
                st.markdown(preview_body)

    # Step 4 — Confirm & Send
    st.divider()
    st.subheader("4. Send")

    st.info(
        f"You are about to send **{validation.total_valid} email(s)**. "
        f"Each will have a **{delay_min}-minute** recall window."
    )

    if st.button("📨 Send Bulk", type="primary", use_container_width=True, disabled=not ready):
        if not subject.strip():
            st.error("Subject cannot be empty.")
        elif not body.strip():
            st.error("Body cannot be empty.")
        else:
            batch_id = _do_bulk_send(
                db, s, validation, subject, body, ctype,
                cc_raw, bcc_raw, reply_to, uploaded_files,
            )
            if batch_id is not None:
                st.session_state["_last_batch_id"] = batch_id
                st.session_state["nav"] = "Sent Mail"
                st.rerun()


def _find_email_col(headers: list[str]) -> str:
    for h in headers:
        if h.lower() == "email":
            return h
    return "email"


def _do_bulk_send(
    db: Database,
    s,
    validation: CSVValidationResult,
    subject: str,
    body: str,
    ctype: str,
    cc_raw: str,
    bcc_raw: str,
    reply_to: str,
    uploaded_files: list | None,
) -> str | None:
    """Validate and bulk-insert all recipients as pending emails.

    Returns the batch_id on success, None on validation failure.
    """
    cc_emails = parse_emails(cc_raw)
    bcc_emails = parse_emails(bcc_raw)
    for label, lst in (("CC", cc_emails), ("BCC", bcc_emails)):
        bad = [e for e in lst if not is_valid_email(e)]
        if bad:
            st.error(f"Invalid {label} address(es): {', '.join(bad)}")
            return None

    # Validate & collect attachments
    files: list[dict] = []
    total_size = 0
    if uploaded_files:
        for f in uploaded_files:
            data = f.getvalue()
            size = len(data)
            if size == 0:
                continue
            if size > MAX_ATTACHMENT_SIZE:
                st.error(f"File '{f.name}' is too large (max {_fmt_size(MAX_ATTACHMENT_SIZE)}).")
                return None
            total_size += size
            files.append({
                "name": f.name,
                "type": f.type or "application/octet-stream",
                "size": size,
                "data": data,
            })
        if total_size > MAX_TOTAL_ATTACHMENT_SIZE:
            st.error(f"Total attachment size exceeds {_fmt_size(MAX_TOTAL_ATTACHMENT_SIZE)}.")
            return None

    attachment_meta = json.dumps([{"name": fl["name"], "size": fl["size"]} for fl in files]) if files else "[]"

    batch_id = uuid.uuid4().hex[:12]

    email_col = _find_email_col(validation.headers)
    recipients: list[dict[str, str]] = []
    for row in validation.valid_rows:
        recipient_email = row.get(email_col, "").strip()
        resolved_subject = resolve_template(subject, row)
        resolved_body = resolve_template(body, row)

        recipients.append({
            "sender_name": s.sender_name,
            "sender_email": s.sender_email,
            "to_recipients": recipient_email,
            "cc_recipients": cc_raw.strip(),
            "bcc_recipients": bcc_raw.strip(),
            "reply_to": reply_to.strip(),
            "subject": resolved_subject,
            "body": resolved_body,
            "content_type": ctype,
        })

    email_ids = db.log_batch_emails(recipients, batch_id, attachment_meta)

    for eid in email_ids:
        for fl in files:
            db.add_attachment(eid, fl["name"], fl["type"], fl["size"], fl["data"])

    delay_min = SEND_DELAY_SECONDS // 60
    st.toast(
        f"{len(email_ids)} email(s) queued — sending in {delay_min} min. "
        f"Recall available for each individually.",
        icon="📨",
    )
    return batch_id


# --------------------------------------------------------------------------- #
# Sent Mail page
# --------------------------------------------------------------------------- #
def page_sent(db: Database) -> None:
    _app_header("Sent mail history")

    all_emails = db.list_emails()
    if not all_emails:
        st.info("No emails yet. Head to **Compose** or **Bulk Send** to send your first message.")
        return

    # --- Batches section ---
    batches = db.list_batches()
    if batches:
        _batch_section(db, batches)

    # --- Pending section (auto-refreshing) ---
    _pending_fragment()

    # --- Non-pending emails ---
    other_emails = [e for e in all_emails if e.status != "pending"]
    if not other_emails:
        return

    st.caption(f"{len(other_emails)} record(s) (most recent first).")
    for mail in other_emails:
        _render_email_card(db, mail)


def _batch_section(db: Database, batches: list[dict]) -> None:
    """Show batch summaries with recall-all and navigation."""
    st.subheader("📦 Batches")

    for b in batches:
        batch_id = b["batch_id"]
        total = b["total"]
        sent = b["sent"]
        failed = b["failed"]
        pending = b["pending"]
        recalled = b["recalled"]

        with st.container(border=True):
            cols = st.columns([3, 1, 1, 1])
            with cols[0]:
                parts = [f"Batch #{batch_id}"]

                # Live pending status for the most recent batch
                if st.session_state.get("_last_batch_id") == batch_id and pending > 0:
                    st.caption(f"⏳ {pending} pending (recall available)")

                st.markdown(f"**Batch #{batch_id}** — {total} email(s)")
            with cols[1]:
                st.metric("Sent", sent)
            with cols[2]:
                st.metric("Failed", failed, delta=None, delta_color="off")
            with cols[3]:
                st.metric("Pending", pending)

            if recalled:
                st.caption(f"Recalled: {recalled}")

            if pending > 0:
                bcol1, bcol2 = st.columns(2)
                if bcol1.button(f"↩️ Recall all pending", key=f"recall_batch_{batch_id}", use_container_width=True):
                    count = db.recall_batch(batch_id)
                    if count:
                        st.toast(f"{count} email(s) recalled — they will not be sent.", icon="↩️")
                    else:
                        st.toast("No pending emails left in this batch.", icon="ℹ️")
                    st.rerun()
                if bcol2.button(f"🔍 View batch", key=f"view_batch_{batch_id}", use_container_width=True):
                    st.session_state["_view_batch"] = batch_id
                    st.rerun()

        # Show individual batch emails if viewing
        if st.session_state.get("_view_batch") == batch_id:
            st.markdown("---")
            batch_emails = db.get_batch_emails(batch_id)
            for mail in batch_emails:
                _render_email_card(db, mail)
            if st.button("✕ Close batch view", key=f"close_batch_{batch_id}"):
                st.session_state.pop("_view_batch", None)
                st.rerun()

    # Clear _last_batch_id once the batch has no more pending
    last_bid = st.session_state.get("_last_batch_id")
    if last_bid:
        stats = db.get_batch_stats(last_bid)
        if stats.get("pending", 0) == 0:
            st.session_state.pop("_last_batch_id", None)

    st.divider()


@st.fragment(run_every=timedelta(seconds=5))
def _pending_fragment() -> None:
    """Auto-refreshing list of pending emails with recall buttons."""
    db = get_db()
    pending = db.list_pending_emails()
    if not pending:
        return

    st.markdown("#### ⏳ Pending — recall available")
    for email in pending:
        with st.container(border=True):
            col_info, col_time, col_btn = st.columns([4, 2, 1])
            with col_info:
                badge = f'<span class="pill pill-batch">#{email.batch_id}</span> ' if email.batch_id else ""
                st.markdown(f"{badge}**{email.subject or '(no subject)'}** → {email.to_recipients}", unsafe_allow_html=True)
                st.caption(f"Created {email.created_at}")
            with col_time:
                st.markdown(f"Sends in")
                st.markdown(f"**{_time_remaining(email.send_after)}**")
            with col_btn:
                if st.button("↩️ Recall", key=f"recall_{email.id}", use_container_width=True):
                    if db.recall_email(email.id):
                        st.toast("Email recalled — it will not be sent.", icon="↩️")
                    else:
                        st.toast("Too late — already dispatching.", icon="⚠️")
                    st.rerun()
    st.divider()


def _render_email_card(db: Database, mail) -> None:
    """Render a single email record in an expander."""
    title = mail.subject or "(no subject)"
    with st.expander(
        f"{_status_pill(mail.status)}  #{mail.id} — {title}  ·  {mail.to_recipients}",
        expanded=False,
    ):
        if mail.batch_id:
            st.caption(f"Batch: #{mail.batch_id}")
        meta1, meta2 = st.columns(2)
        meta1.markdown(f"**From:** {mail.sender_name} &lt;{mail.sender_email}&gt;")
        meta2.markdown(f"**Status:** {_status_pill(mail.status)}")
        mc1, mc2 = st.columns(2)
        mc1.markdown(f"**Created:** {mail.created_at}")
        mc2.markdown(f"**Sent:** {mail.sent_at or '—'}")
        if mail.cc_recipients:
            st.markdown(f"**CC:** {mail.cc_recipients}")
        if mail.bcc_recipients:
            st.markdown(f"**BCC:** {mail.bcc_recipients}")
        if mail.reply_to:
            st.markdown(f"**Reply-To:** {mail.reply_to}")
        if mail.provider_message_id:
            st.caption(f"Provider message ID: {mail.provider_message_id}")
        if mail.error_message:
            st.error(f"Error: {mail.error_message}")

        # --- Attachments ---
        attachments = db.get_attachments(mail.id)
        if attachments:
            st.markdown("**Attachments:**")
            for att in attachments:
                st.download_button(
                    f"📎 {att.filename} ({_fmt_size(att.size)})",
                    data=att.content,
                    file_name=att.filename,
                    mime=att.content_type,
                    key=f"dl_{att.id}",
                )

        st.divider()
        if mail.content_type == "text/html":
            st.components.v1.html(mail.body, height=320, scrolling=True)
        else:
            st.text(mail.body)

        rc, _ = st.columns([1, 4])
        if rc.button("🗑 Delete", key=f"del_{mail.id}"):
            db.delete_email(mail.id)
            st.toast("Record deleted.", icon="🗑️")
            st.rerun()


# --------------------------------------------------------------------------- #
# Templates page
# --------------------------------------------------------------------------- #
def page_templates(db: Database) -> None:
    _app_header("Reusable email templates")

    new_col, list_col = st.columns([1, 1], gap="large")

    with new_col:
        st.subheader("New template")
        pending = st.session_state.pop("_pending_template", None)
        name = st.text_input("Template name *", placeholder="e.g. Welcome email")
        subject = st.text_input(
            "Subject",
            value=pending["subject"] if pending else "",
        )
        body_format = st.radio("Body format", ["Plain text", "HTML"], horizontal=True)
        ctype = "text/html" if body_format == "HTML" else "text/plain"
        body = st.text_area(
            "Body",
            value=pending["body"] if pending else "",
            height=240,
        )
        if st.button("💾 Save template", type="primary", use_container_width=True):
            if not name.strip():
                st.error("Give the template a name.")
            elif not body.strip():
                st.error("Template body is empty.")
            else:
                db.upsert_template(name, subject, body, ctype)
                st.toast(f"Template '{name}' saved.", icon="💾")
                st.rerun()

    with list_col:
        st.subheader("Saved templates")
        templates = db.list_templates()
        if not templates:
            st.info("No templates yet. Create one on the left.")
        for tpl in templates:
            with st.expander(f"📝 {tpl.name}"):
                st.caption(f"Subject: {tpl.subject or '(none)'}  ·  {tpl.content_type}")
                st.text(tpl.body[:500] + ("..." if len(tpl.body) > 500 else ""))
                a, b = st.columns(2)
                if a.button("Load into Compose", key=f"use_{tpl.id}"):
                    st.session_state["_load_template"] = tpl.id
                    st.session_state["nav"] = "Compose"
                    st.rerun()
                if b.button("Delete", key=f"tdel_{tpl.id}"):
                    db.delete_template(tpl.id)
                    st.toast("Template deleted.", icon="🗑️")
                    st.rerun()


# --------------------------------------------------------------------------- #
# Settings page
# --------------------------------------------------------------------------- #
def page_settings(db: Database) -> None:
    _app_header("Brevo configuration")
    s = load_settings(db)

    with st.container(border=True):
        st.subheader("Sender identity")
        c1, c2 = st.columns(2)
        with c1:
            sender_name = st.text_input("Sender name", value=s.sender_name, placeholder="Jane Doe")
        with c2:
            sender_email = st.text_input("Sender email *", value=s.sender_email, placeholder="jane@example.com")
        reply_to = st.text_input("Reply-To email", value=s.reply_to, placeholder="defaults to sender email")

        st.subheader("Brevo API")
        st.caption("Generate an API key at **brevo.com → SMTP & API → API Keys** (transactional scope).")
        api_key = st.text_input("API key *", value=s.api_key, type="password", placeholder="xkeysib-...")

        save_col, test_col = st.columns(2)
        if save_col.button("💾 Save settings", type="primary", use_container_width=True):
            issues = []
            if not api_key.strip():
                issues.append("API key")
            if not sender_email.strip():
                issues.append("Sender email")
            elif not is_valid_email(sender_email):
                issues.append("Sender email format")
            if reply_to and not is_valid_email(reply_to):
                issues.append("Reply-To format")
            if issues:
                st.error("Check: " + ", ".join(issues))
            else:
                db.set_setting(cfg.API_KEY, api_key.strip())
                db.set_setting(cfg.SENDER_NAME, sender_name.strip())
                db.set_setting(cfg.SENDER_EMAIL, sender_email.strip())
                db.set_setting(cfg.REPLY_TO, reply_to.strip())
                st.toast("Settings saved.", icon="💾")
                st.success("Settings saved successfully.")
                st.rerun()

        if test_col.button("🔌 Test connection", use_container_width=True):
            if not api_key.strip():
                st.error("Enter an API key first.")
            else:
                from src.brevo_client import BrevoClient

                probe = BrevoClient(
                    api_key=api_key.strip(),
                    sender_name=sender_name,
                    sender_email=sender_email or "test@example.com",
                    reply_to=reply_to or None,
                )
                ok, message = probe.verify_api_key()
                if ok:
                    st.success(message)
                else:
                    st.error(message)

    with st.expander("ℹ️ How it works"):
        delay_min = SEND_DELAY_SECONDS // 60
        st.markdown(
            f"""
            - Settings and the API key are stored **locally** in a SQLite database.
            - When you click **Send**, the email is saved with a `{delay_min}-minute`
              delay. You can **recall** (undo) it any time before the timer expires.
            - A background thread automatically dispatches the email via Brevo's
              transactional API once the timer reaches zero.
            - **Attachments** are stored locally during the delay and sent with the email.
            - Every send, recall, and failure is logged locally in **Sent Mail**.
            - This app runs entirely on your machine; no third-party servers are involved.
            """
        )


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
def main() -> None:
    # Start the background scheduler (cached — only starts once).
    _ensure_scheduler()

    # Synchronously dispatch any emails whose undo window has expired,
    # so they go out promptly even between scheduler ticks.
    process_due_emails(get_db())

    page = _sidebar()
    db = get_db()

    if page == "Compose":
        page_compose(db)
    elif page == "Bulk Send":
        page_bulk(db)
    elif page == "Sent Mail":
        page_sent(db)
    elif page == "Templates":
        page_templates(db)
    elif page == "Settings":
        page_settings(db)


if __name__ == "__main__":
    main()
