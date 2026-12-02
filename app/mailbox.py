"""Ta boîte mail, quel que soit le fournisseur : Gmail, Outlook / Hotmail ou autre (IMAP/SMTP).

Un seul endroit pour se connecter : lecture des alertes et des réponses (IMAP), envoi des candidatures (SMTP).
  * Gmail : mot de passe d'application (validation en 2 étapes obligatoire chez Google) ;
  * Outlook.com / Hotmail : connexion Microsoft (OAuth2, app/oauth_ms.py), le mot de passe n'est plus accepté ;
  * autre : serveurs et mot de passe saisis à la main.
Réglages (.env) : MAIL_PROVIDER, MAIL_ADDRESS, MAIL_PASSWORD, IMAP_HOST, IMAP_PORT, SMTP_HOST, SMTP_PORT,
SMTP_SECURITY. Serveurs vides : ceux du fournisseur (app/config.py, MAIL_PRESETS).
"""
from __future__ import annotations

import base64
import imaplib
import logging
import re
import secrets
import smtplib
import time
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Callable, Optional

from app import oauth_ms
from app.config import MAIL_PRESETS, get_settings

log = logging.getLogger(__name__)
FOURNISSEURS = {"gmail": "Gmail", "outlook": "Outlook / Hotmail", "autre": "Autre (IMAP/SMTP)"}


class MailError(RuntimeError):
    pass


def fournisseur(s=None) -> str:
    s = s or get_settings()
    return s.mail_provider if s.mail_provider in MAIL_PRESETS else "autre"


def oauth(s=None) -> bool:
    return MAIL_PRESETS[fournisseur(s)]["auth"] == "oauth_microsoft"


def configured(s=None) -> bool:
    """Adresse + moyen de se connecter (mot de passe, ou connexion Microsoft faite)."""
    s = s or get_settings()
    if not s.mail_address:
        return False
    if oauth(s):
        return oauth_ms.connecte()
    return bool(s.mail_password and s.imap_host and s.smtp_host)


def libelle(s=None) -> str:
    s = s or get_settings()
    return f"{FOURNISSEURS[fournisseur(s)]} ({s.mail_address})" if s.mail_address else "aucune"


def _password(s) -> str:
    # Gmail affiche le mot de passe d'application en 4 groupes : les espaces ne comptent pas
    return s.mail_password.replace(" ", "") if fournisseur(s) == "gmail" else s.mail_password


def _explique(e: Exception, s, sens: str) -> MailError:
    msg = str(e)
    p = fournisseur(s)
    if p == "gmail" and re.search(r"auth|credential|password|535|534", msg, re.I):
        return MailError(f"Gmail refuse la connexion ({msg[:150]}). Vérifie le mot de passe d'application (16 lettres) "
                         "et que la validation en 2 étapes est active.")
    if p == "outlook" and re.search(r"auth|disabled|imap|5\.7\.", msg, re.I):
        extra = " Vérifie aussi que l'IMAP est activé dans Outlook (Paramètres → Courrier → Transfert et IMAP)." \
            if sens == "lecture" else ""
        return MailError(f"Outlook refuse la connexion ({msg[:150]}).{extra}")
    return MailError(f"{'Lecture' if sens == 'lecture' else 'Envoi'} impossible ({msg[:200]})")


def imap_connect(timeout: int = 30, factory: Optional[Callable[..., imaplib.IMAP4]] = None) -> imaplib.IMAP4:
    """Connexion IMAP ouverte et authentifiée. À fermer par l'appelant (logout)."""
    s = get_settings()
    if not configured(s):
        raise MailError("Boîte mail non connectée (Réglages → Connexions)")
    try:
        imap = (factory or imaplib.IMAP4_SSL)(s.imap_host, s.imap_port or 993, timeout=timeout)
    except (OSError, imaplib.IMAP4.error) as e:
        raise _explique(e, s, "lecture") from e
    try:
        if oauth(s):
            token = oauth_ms.access_token()
            imap.authenticate("XOAUTH2", lambda _: oauth_ms.xoauth2(s.mail_address, token).encode())
        else:
            imap.login(s.mail_address, _password(s))
    except (imaplib.IMAP4.error, OSError, oauth_ms.OAuthError) as e:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
        raise _explique(e, s, "lecture") from e
    return imap


def smtp_send(msg: EmailMessage, factory: Optional[Callable[..., smtplib.SMTP]] = None) -> str:
    s = get_settings()
    if not configured(s):
        raise MailError("Boîte mail non connectée (Réglages → Connexions)")
    try:
        if s.smtp_security == "ssl":
            smtp = (factory or smtplib.SMTP_SSL)(s.smtp_host, s.smtp_port, timeout=30)
        else:
            smtp = (factory or smtplib.SMTP)(s.smtp_host, s.smtp_port, timeout=30)
        with smtp:
            smtp.ehlo()
            if s.smtp_security != "ssl":
                smtp.starttls()
                smtp.ehlo()
            if oauth(s):
                chaine = oauth_ms.xoauth2(s.mail_address, oauth_ms.access_token())
                code, rep = smtp.docmd("AUTH", "XOAUTH2 " + base64.b64encode(chaine.encode()).decode())
                if code != 235:
                    raise smtplib.SMTPAuthenticationError(code, rep)
            else:
                smtp.login(s.mail_address, _password(s))
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError, oauth_ms.OAuthError) as e:
        raise _explique(e, s, "envoi") from e
    return msg["Message-ID"]


def junk_folders(imap) -> list[str]:
    """Nom IMAP du dossier Spam (attribut \\Junk), quels que soient le fournisseur et la langue."""
    try:
        typ, rows = imap.list()
    except Exception:  # noqa: BLE001
        rows = []
    found = []
    for raw in rows or []:
        line = raw.decode(errors="ignore") if isinstance(raw, bytes) else str(raw)
        if "\\Junk" in line:
            m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            if m:
                found.append(m.group(1))
    if found:
        return found
    return {"gmail": ["[Gmail]/Spam"], "outlook": ["Junk"]}.get(fournisseur(), [])


def tester(attente_s: float = 30, pause_s: float = 3,
           imap_factory=None, smtp_factory=None, sleep: Callable[[float], None] = time.sleep) -> list[dict]:
    """« Tester la connexion » : lecture (IMAP), envoi d'un email à toi-même (SMTP), puis on le cherche dans ta
    boîte. Renvoie des lignes {ok, text} à afficher."""
    s = get_settings()
    out = []
    try:
        imap = imap_connect(timeout=20, factory=imap_factory)
        imap.logout()
        out.append({"ok": True, "text": f"Lecture : {libelle(s)} accepte la connexion."})
    except MailError as e:
        return [{"ok": False, "text": f"Lecture : {e}"}]
    jeton = secrets.token_hex(4)
    msg = EmailMessage()
    msg["From"] = s.mail_address
    msg["To"] = s.mail_address
    msg["Subject"] = f"[JobHunter] Test de connexion {jeton}"
    msg["Message-ID"] = make_msgid(domain=s.mail_address.split("@")[-1] or "localhost")
    msg.set_content("Ce message vérifie que JobHunter peut envoyer et lire tes emails. Tu peux le supprimer.")
    try:
        smtp_send(msg, factory=smtp_factory)
    except MailError as e:
        return out + [{"ok": False, "text": f"Envoi : {e}"}]
    debut = time.monotonic()
    while True:
        try:
            imap = imap_connect(timeout=20, factory=imap_factory)
            try:
                for box in ["INBOX", *junk_folders(imap)]:
                    if imap.select(f'"{box}"', readonly=True)[0] != "OK":
                        continue
                    typ, data = imap.search(None, "SUBJECT", f'"{jeton}"')
                    if typ == "OK" and data and data[0].split():
                        ou = "" if box == "INBOX" else " (rangé dans le Spam : marque-le « Non spam »)"
                        return out + [{"ok": True, "text": f"Envoi et réception : l'email de test est arrivé{ou}."}]
            finally:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
        except MailError as e:
            return out + [{"ok": False, "text": f"Relecture : {e}"}]
        if time.monotonic() - debut >= attente_s:
            return out + [{"ok": False, "text": "Envoi : l'email de test est parti mais n'est pas encore arrivé. "
                                                "Regarde ta boîte dans une minute ; s'il n'arrive pas, vérifie le "
                                                "serveur d'envoi (SMTP)."}]
        sleep(pause_s)
