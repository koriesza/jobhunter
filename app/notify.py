"""Notifications : bulle Windows (programme de bureau ouvert), puis Discord / Telegram / email si configurés."""
from __future__ import annotations

import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


def notify(text: str) -> None:
    from app import features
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
    if s.notify_by_email and not (s.discord_webhook_url or s.telegram_bot_token) and s.gmail_address and s.gmail_app_password:
        from app.mailer import MailError, build_message, send
        first = text.strip().splitlines()[0][:120] if text.strip() else "JobHunter"
        try:
            send(build_message(s.gmail_address, f"[JobHunter] {first}", text, sender_name="JobHunter"))
        except MailError as e:
            log.warning("Notification email non envoyée : %s", e)
    log.info("NOTIF %s", text.replace("\n", " | ")[:200])


def offer_link(offer_id: int) -> str:
    return f"{get_settings().dashboard_url.rstrip('/')}/offers/{offer_id}"
