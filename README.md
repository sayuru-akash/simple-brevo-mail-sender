<div align="center">

# ✉️ Simple Brevo Mail Sender

A clean, local-first email client that sends mail through the
[Brevo](https://www.brevo.com/) transactional API and keeps a full
history in a local SQLite database.

Built with **Python** + **Streamlit**. Runs entirely on your machine.

![Python](https://img.shields.io/badge/Python-3.10+-blue?logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.36+-FF4B4B?logo=streamlit&logoColor=white)
![License](https://img.shields.io/badge/License-GPL--3.0-green)
![Status](https://img.shields.io/badge/Status-Ready-brightgreen)

</div>

---

## ✨ Features

- **Compose & send** — To / CC / BCC / Reply-To, subject, and a message body in
  **plain text** or **HTML**, with a live in-app preview before sending.
- **File attachments** — upload one or more files (up to 10 MB each, 20 MB total).
  Attachments are stored locally and sent with the email via the Brevo API.
  Download them anytime from the **Sent Mail** history.
- **Undo Send (5-minute recall)** — when you click Send, the email enters a
  **pending** state with a 5-minute countdown. You can **recall** (cancel) it
  from Compose or Sent Mail before the timer expires. Once the window closes, a
  background thread dispatches the email automatically.
- **Local history** — every send (success, failure, and recall) is logged to a
  local SQLite database, viewable and deletable from the **Sent Mail** page.
- **Reusable templates** — save any message as a template and load it back into
  the composer in one click.
- **Built-in settings** — configure your Brevo API key and sender identity inside
  the app, with a **Test connection** button that validates your key live.
- **Input validation** — recipient addresses are parsed and checked before
  dispatch; clear errors are shown for anything invalid.
- **Runs locally** — no external server, no telemetry. Your data and API key stay
  on your machine.

---

## 🖥️ The app at a glance

| Compose | Sent Mail | Templates | Settings |
|---------|-----------|-----------|----------|
| Write, preview, attach, send | History with status + recall | Save & reuse messages | API key + sender config |

The sidebar always shows your current configuration status so you know at a
glance whether you're ready to send.

---

## 🚀 Quick start

### 1. Prerequisites

- **Python 3.10+**
- A free **[Brevo](https://www.brevo.com/)** account
- A **Brevo API key** with the *transactional* scope — create one at
  `Brevo Dashboard → Transactional → Settings → SMTP & API → API Keys`

### 2. Set up the project

```bash
# clone
git clone https://github.com/<your-user>/simple-brevo-mail-sender.git
cd simple-brevo-mail-sender

# create a virtual environment
python3 -m venv .venv

# activate it
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows

# install dependencies
pip install -r requirements.txt
```

### 3. Run it

```bash
streamlit run app.py
```

Your browser opens at **http://localhost:8501**.

> **First time?** Go to the **Settings** page, paste your Brevo API key and
> sender details, click **Test connection**, then **Save settings**. You're ready
> to send from **Compose**.

---

## ⚙️ How it works

```
 ┌────────────┐     REST API      ┌───────────┐
 │  Streamlit │ ───────────────▶  │   Brevo   │  →  recipient inbox
 │  UI (app)  │ ◀───────────────  │  v3 API   │
 └─────┬──────┘                   └───────────┘
       │
       │ read / write
       ▼
 ┌────────────┐
 │  SQLite    │  emails · attachments · templates · settings (incl. API key)
 │  (local)   │
 └────────────┘
```

1. You compose a message, optionally attach files, and click **Send**.
2. The app saves the email as `pending` with a `send_after` timestamp
   (now + 5 minutes). Attachments are stored as BLOBs in SQLite.
3. A background scheduler thread watches for `pending` emails whose timer
   has expired, then dispatches them via `POST /v3/smtp/email`.
4. You can **recall** any pending email before the timer fires — it is
   cancelled locally and never sent.
5. On success the record is marked `sent` (with the provider message ID);
   on failure it is marked `failed` with the error — **nothing is ever lost
   silently**.

---

## 📁 Project structure

```
simple-brevo-mail-sender/
├── app.py                 # Streamlit UI (Compose, Sent Mail, Templates, Settings)
├── requirements.txt       # Python dependencies
├── LICENSE                # GNU General Public License v3.0
├── .gitignore
└── src/
    ├── __init__.py
    ├── brevo_client.py    # Brevo transactional email REST client + attachments
    ├── database.py        # SQLite layer: emails, attachments, templates, settings
    ├── scheduler.py       # Background delayed-send dispatcher (undo window)
    └── settings.py        # Typed settings snapshot & client builder
```

The SQLite database is created automatically at `data/mail.db` on first run
(this folder is git-ignored).

---

## 🔒 Privacy & security

- Your **API key** and **all data** are stored **only** in the local SQLite file.
- The app talks **directly** to Brevo — there is no intermediary server.
- Keys/secrets and the database are excluded from git via `.gitignore`.

---

## 🧱 Tech stack

| Layer        | Choice                                   |
|--------------|------------------------------------------|
| UI           | [Streamlit](https://streamlit.io/)       |
| HTTP client  | [requests](https://pypi.org/project/requests/) |
| Storage      | SQLite (stdlib `sqlite3`, WAL mode)      |
| Email API    | [Brevo v3 REST API](https://developers.brevo.com/) |
| License      | GNU General Public License v3.0          |

---

## 📄 License

Copyright (C) 2025

This program is free software: you can redistribute it and/or modify it under
the terms of the **GNU General Public License v3.0** as published by the Free
Software Foundation. See the [LICENSE](LICENSE) file for details.
