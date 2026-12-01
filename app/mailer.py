"""Envoi d'emails via ton Gmail (SMTP + mot de passe d'application).

Les messages envoyés apparaissent dans ton dossier « Envoyés » Gmail, comme si tu les avais écrits.
"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Optional

from app.config import get_settings


class MailError(RuntimeError):
    pass


def build_message(to: str, subject: str, body: str, attachments: list[Path] = (),
                  sender_name: str = "", reply_to: Optional[str] = None) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, s.gmail_address)) if sender_name else s.gmail_address
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=s.gmail_address.split("@")[-1] or "localhost")
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    for a in attachments:
        msg.add_attachment(Path(a).read_bytes(), maintype="application", subtype="pdf", filename=Path(a).name)
    return msg


def candidature_body(message: str, full_name: str, phone: str = "", linkedin: str = "", lang: Optional[str] = "fr",
                     complete: bool = False, ps: str = "") -> str:
    """Corps d'un email de candidature. `complete` : le message contient déjà salutation et formule de fin
    (mail de candidature spontanée) ; on n'ajoute que la signature. `ps` : post-scriptum après la signature
    (transparence quand l'adresse du destinataire a été déduite, voir decideurs.py)."""
    sign = "\n".join(x for x in (full_name, phone, linkedin) if x)
    tail = f"\n\n{ps.strip()}" if ps and ps.strip() else ""
    if complete:
        return f"{message.strip()}\n\n{sign}".rstrip() + tail
    hello, bye = ("Hello,", "Kind regards,") if lang == "en" else ("Bonjour,", "Cordialement,")
    return f"{hello}\n\n{message.strip()}\n\n{bye}\n{sign}".rstrip()


def send(msg: EmailMessage) -> str:
    s = get_settings()
    if not (s.gmail_address and s.gmail_app_password):
        raise MailError("Gmail non configuré (GMAIL_ADDRESS / GMAIL_APP_PASSWORD dans .env)")
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(s.gmail_address, s.gmail_app_password.replace(" ", ""))
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Envoi impossible : {e}") from e
    return msg["Message-ID"]
