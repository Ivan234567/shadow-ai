# Copyright (c) Shadow AI project.
#
# Отправка писем: SMTP, если настроен (SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS/SMTP_FROM),
# иначе — dev-режим: письмо кладётся в web/data/outbox/*.txt, ссылка возвращается в API.

import os
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
OUTBOX = WEB_DIR / "data" / "outbox"


def smtp_configured() -> bool:
    return bool(os.environ.get("SMTP_HOST"))


def send_email(to: str, subject: str, body: str) -> dict:
    if not smtp_configured():
        OUTBOX.mkdir(parents=True, exist_ok=True)
        safe = to.replace("@", "_at_").replace("/", "_")
        path = OUTBOX / f"{int(time.time())}_{safe}.txt"
        path.write_text(f"To: {to}\nSubject: {subject}\n\n{body}\n", encoding="utf-8")
        return {"sent": False, "mode": "outbox", "path": str(path)}

    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASS", "")
    sender = os.environ.get("SMTP_FROM") or user or "no-reply@shadow.local"

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            if os.environ.get("SMTP_TLS", "1") == "1":
                smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
        return {"sent": True, "mode": "smtp"}
    except Exception as e:  # noqa: BLE001
        return {"sent": False, "mode": "error", "error": str(e)}
