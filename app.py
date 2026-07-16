"""Simple Brevo Mail Sender - Streamlit front end.

Run with:
    streamlit run app.py
"""
from __future__ import annotations

import streamlit as st

from src import settings as cfg
from src.brevo_client import is_valid_email, parse_emails
from src.database import Database
from src.settings import build_client, configuration_status, load_settings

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
      .pill-queued  {background:#fef9c3; color:#854d0e;}
      .pill-draft   {background:#e2e8f0; color:#475569;}
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def get_db() -> Database:
    return Database()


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
        "queued": "pill-queued",
    }.get(status, "pill-draft")
    return f'<span class="pill {css}">{status.upper()}</span>'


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
            ["Compose", "Sent Mail", "Templates", "Settings"],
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

        st.divider()
        st.caption("Local SQLite • Brevo API • GPL-3.0")

    # Allow Settings button to force navigation.
    return st.session_state.get("nav", page)


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
def page_compose(db: Database) -> None:
    _app_header("Compose & send a new email")
    ready, missing = configuration_status(db)
    if not ready:
        st.warning("Configuration incomplete. Set " + ", ".join(missing) + " in **Settings** before sending.")
        if st.button("Go to Settings"):
            st.session_state["nav"] = "Settings"
            st.rerun()

    s = load_settings(db)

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
                height=300,
                placeholder="Write your message here...",
                label_visibility="collapsed",
            )
        with preview_tab:
            if not body.strip():
                st.info("Nothing to preview yet.")
            elif ctype == "text/html":
                st.components.v1.html(body, height=360, scrolling=True)
            else:
                st.markdown(body)

        st.markdown('<div class="recipients-help">Tip: separate multiple recipients with commas or semicolons.</div>',
                    unsafe_allow_html=True)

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
        _do_send(db, s, to_raw, cc_raw, bcc_raw, subject, body, ctype, reply_to)


def _do_send(db, s, to_raw, cc_raw, bcc_raw, subject, body, ctype, reply_to) -> None:
    # Validate inputs up front.
    to_emails = parse_emails(to_raw)
    if not to_emails:
        st.error("Please add at least one recipient in the **To** field.")
        return
    bad_to = [e for e in to_emails if not is_valid_email(e)]
    if bad_to:
        st.error(f"Invalid recipient address(es): {', '.join(bad_to)}")
        return
    if not subject.strip():
        st.error("Subject cannot be empty.")
        return

    cc_emails = parse_emails(cc_raw)
    bcc_emails = parse_emails(bcc_raw)
    for label, lst in (("CC", cc_emails), ("BCC", bcc_emails)):
        bad = [e for e in lst if not is_valid_email(e)]
        if bad:
            st.error(f"Invalid {label} address(es): {', '.join(bad)}")
            return

    # Persist a record first (so nothing is lost), then dispatch.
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
        status="queued",
    )

    client = build_client(db)
    result = client.send(
        to_emails=to_emails,
        subject=subject,
        body=body,
        content_type=ctype,
        cc=cc_emails or None,
        bcc=bcc_emails or None,
        reply_to=reply_to.strip() or None,
    )

    if result.success:
        db.update_email_status(
            email_id, "sent", provider_message_id=result.message_id
        )
        st.toast("Email sent successfully!", icon="✅")
        st.success(f"Sent! Message ID: `{result.message_id or 'n/a'}`")
        st.balloons()
    else:
        db.update_email_status(email_id, "failed", error_message=result.error)
        st.error(f"Send failed: {result.error}")
        st.info("The attempt has been logged in **Sent Mail** so you can review and retry.")


def page_sent(db: Database) -> None:
    _app_header("Sent mail history")
    emails = db.list_emails()
    if not emails:
        st.info("No emails yet. Head to **Compose** to send your first message.")
        return

    st.caption(f"{len(emails)} record(s) stored locally (most recent first).")

    for mail in emails:
        title = mail.subject or "(no subject)"
        with st.expander(f"{_status_pill_inline(mail.status)}  #{mail.id} — {title}  ·  {mail.to_recipients}", expanded=False):
            meta1, meta2 = st.columns(2)
            meta1.markdown(f"**From:** {mail.sender_name} &lt;{mail.sender_email}&gt;")
            meta2.markdown(f"**Status:** {_status_pill_inline(mail.status)}")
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


def _status_pill_inline(status: str) -> str:
    return _status_pill(status)


def page_templates(db: Database) -> None:
    _app_header("Reusable email templates")

    new_col, list_col = st.columns([1, 1], gap="large")

    with new_col:
        st.subheader("New template")
        pending = st.session_state.pop("_pending_template", None)
        default_name = ""
        name = st.text_input("Template name *", value=default_name, placeholder="e.g. Welcome email")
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
        st.markdown(
            """
            - Settings and the API key are stored **locally** in a SQLite database.
            - Emails are sent through Brevo's transactional REST API.
            - Every send (success or failure) is logged locally in **Sent Mail**.
            - This app runs entirely on your machine; no third-party servers are involved.
            """
        )


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
def main() -> None:
    page = _sidebar()
    db = get_db()

    if page == "Compose":
        page_compose(db)
    elif page == "Sent Mail":
        page_sent(db)
    elif page == "Templates":
        page_templates(db)
    elif page == "Settings":
        page_settings(db)


if __name__ == "__main__":
    main()
