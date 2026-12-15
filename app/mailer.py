"""Envoi d'emails depuis ta boîte (Gmail, Outlook ou autre : connexion dans app/mailbox.py).

Les messages envoyés apparaissent dans ton dossier « Envoyés », comme si tu les avais écrits.
"""
from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Optional

from app import mailbox
from app.config import get_settings
from app.mailbox import MailError  # noqa: F401  (importé ailleurs depuis app.mailer)


def build_message(to: str, subject: str, body: str, attachments: list[Path] = (),
                  sender_name: str = "", reply_to: Optional[str] = None) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, s.mail_address)) if sender_name else s.mail_address
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=s.mail_address.split("@")[-1] or "localhost")
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    for a in attachments:
        msg.add_attachment(Path(a).read_bytes(), maintype="application", subtype="pdf", filename=Path(a).name)
    return msg


def candidature_body(message: str, full_name: str, phone: str = "", linkedin: str = "", lang: Optional[str] = "fr",
                     complete: bool = False, ps: str = "") -> str:
    """Corps d'un email de candidature. `complete` : le message contient déjà salutation et formule de fin
    (mail de candidature spontanée) ; on n'ajoute que la signature. `ps` : post-scriptum ajouté après la signature
    dans tous les cas (transparence quand l'adresse a été déduite ou trouvée via Monid, voir decideurs.py et contacts.py)."""
    sign = "\n".join(x for x in (full_name, phone, linkedin) if x)
    tail = f"\n\n{ps.strip()}" if ps and ps.strip() else ""
    if complete:
        return f"{message.strip()}\n\n{sign}".rstrip() + tail
    hello, bye = ("Hello,", "Kind regards,") if lang == "en" else ("Bonjour,", "Cordialement,")
    return f"{hello}\n\n{message.strip()}\n\n{bye}\n{sign}".rstrip() + tail


def send(msg: EmailMessage) -> str:
    return mailbox.smtp_send(msg)
