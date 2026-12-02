"""Notifications : historique (onglet « Notifications », app/notifications.py), puis bulle Windows (programme de
bureau ouvert), Discord / Telegram / email si configurés."""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from app import mailbox
from app.config import get_settings

log = logging.getLogger(__name__)


def notify(text: str, kind: Optional[str] = None, offer_id: Optional[int] = None) -> None:
    """`kind` : type affiché dans l'onglet Notifications (offre, a_valider, envoi, reponse, entretien, rebond,
    action, erreur, info) ; deviné d'après l'icône du message s'il manque. `offer_id` : offre concernée (sinon
    lue dans le lien du message)."""
    from app import features, notifications
    notifications.enregistrer(text, kind, offer_id)     # toujours gardée, même si les envois sont coupés
    if not features.enabled("notifications"):
        log.info("NOTIF (coupées dans Réglages) %s", text.replace("\n", " | ")[:200])
        return
    from app import bureau
    bureau.toast(text)   # bulle Windows en bas à droite (sans effet hors du programme de bureau)
    s = get_settings()
    try:
        if s.discord_webhook_url:
            httpx.post(s.discord_webhook_url, json={"content": text[:1900]}, timeout=10).raise_for_status()
        if s.telegram_bot_token and s.telegram_chat_id:
            httpx.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json={"chat_id": s.telegram_chat_id, "text": text[:4000], "disable_web_page_preview": True},
                timeout=10,
            ).raise_for_status()
    except httpx.HTTPError as e:  # une notif ratée ne doit jamais bloquer le pipeline
        log.warning("Notification non envoyée : %s", e)

    # Sans Discord ni Telegram : un email à ta propre adresse (arrive sur ton téléphone)
    if s.notify_by_email and not (s.discord_webhook_url or s.telegram_bot_token) and mailbox.configured(s):
        from app.mailer import MailError, build_message, send
        first = text.strip().splitlines()[0][:120] if text.strip() else "JobHunter"
        try:
            send(build_message(s.mail_address, f"[JobHunter] {first}", text, sender_name="JobHunter"))
        except MailError as e:
            log.warning("Notification email non envoyée : %s", e)
    log.info("NOTIF %s", text.replace("\n", " | ")[:200])


def offer_link(offer_id: int) -> str:
    return f"{get_settings().dashboard_url.rstrip('/')}/offers/{offer_id}"
