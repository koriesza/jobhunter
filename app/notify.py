"""Notifications : historique (onglet « Notifications », app/notifications.py), bulle Windows (programme de
bureau ouvert), puis Discord, Telegram et email — chacun sur son propre canal. Tous les canaux branchés reçoivent
chaque notification : l'échec de l'un n'empêche pas les autres, et l'email n'est plus réservé au cas
« ni Discord ni Telegram »."""
from __future__ import annotations

import logging
import re
from typing import Optional

import httpx

from app import mailbox
from app.config import get_settings
from app.mailbox import MailError

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")

_BOTS: dict[str, str] = {}                        # jeton -> « @nom_du_bot »
_DERNIER_CHAT: dict[str, tuple[str, str]] = {}    # jeton -> (chat_id, prénom ou @username) vu par l'écoute
NOMS = {"discord": "Discord", "telegram": "Telegram", "email": "Email"}


class CanalError(Exception):
    """Échec d'un canal de notification : message lisible, sans jamais le jeton ni l'URL du webhook."""


def sans_secrets(msg: str, *secrets: str) -> str:
    """Remplace les secrets (jeton Telegram, URL du webhook Discord…) par « ••• » dans un message d'erreur."""
    for s in secrets:
        s = str(s or "")
        if len(s) >= 6:
            msg = msg.replace(s, "•••")
    return msg


def envoyer_discord(url: str, text: str) -> None:
    httpx.post(url, json={"content": text[:1900]}, timeout=10).raise_for_status()


def envoyer_telegram(token: str, chat_id: str, text: str,
                     boutons: Optional[list[list[dict]]] = None) -> None:
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    sans_clavier = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
    payload = {**sans_clavier, "reply_markup": {"inline_keyboard": boutons}} if boutons else sans_clavier
    r = httpx.post(url, json=payload, timeout=10)
    if boutons and getattr(r, "status_code", None) == 400:
        log.warning("Telegram a refusé les boutons (HTTP 400), renvoi sans clavier")
        httpx.post(url, json=sans_clavier, timeout=10).raise_for_status()
        return
    try:
        r.raise_for_status()
    except httpx.HTTPStatusError as e:
        if boutons and e.response is not None and e.response.status_code == 400:
            log.warning("Telegram a refusé les boutons (HTTP 400), renvoi sans clavier")
            httpx.post(url, json=sans_clavier, timeout=10).raise_for_status()
            return
        raise


def envoyer_email(text: str) -> None:
    """Email à ta propre adresse (arrive sur ton téléphone) ; MailError si l'envoi échoue."""
    from app.mailer import build_message, send
    s = get_settings()
    first = text.strip().splitlines()[0][:120] if text.strip() else "JobHunter"
    send(build_message(s.mail_address, f"[JobHunter] {first}", text, sender_name="JobHunter"))


def canaux_branches(s=None) -> list[str]:
    """Canaux configurés, dans l'ordre d'envoi : discord, telegram, email."""
    s = s or get_settings()
    out = []
    if s.discord_webhook_url:
        out.append("discord")
    if s.telegram_bot_token and s.telegram_chat_id:
        out.append("telegram")
    if s.notify_by_email and mailbox.configured(s):
        out.append("email")
    return out


def envoyer(canal: str, text: str, s=None, boutons: Optional[list[list[dict]]] = None) -> None:
    """Envoie `text` sur un seul canal. CanalError si le canal n'est pas branché."""
    s = s or get_settings()
    if canal == "discord":
        if not s.discord_webhook_url:
            raise CanalError("Discord n'est pas branché : colle l'URL du webhook (Réglages → Connexions)")
        envoyer_discord(s.discord_webhook_url, text)
    elif canal == "telegram":
        if not (s.telegram_bot_token and s.telegram_chat_id):
            raise CanalError("Telegram n'est pas branché : colle le jeton du bot, puis clique « Détecter »")
        envoyer_telegram(s.telegram_bot_token, s.telegram_chat_id, text, boutons=boutons)
    elif canal == "email":
        if not (s.notify_by_email and mailbox.configured(s)):
            raise CanalError("Pas de notification par email : active « Notifications aussi par email » "
                             "et connecte ta boîte mail")
        envoyer_email(text)
    else:
        raise CanalError(f"Canal inconnu : {canal}")


def _telegram_get(token: str, chemin: str, timeout: int = 10) -> httpx.Response:
    """GET sur l'API Telegram ; CanalError lisible (sans le jeton) en cas d'échec."""
    url = f"{TELEGRAM_API}/bot{token}/{chemin}"
    try:
        r = httpx.get(url, timeout=timeout)
        r.raise_for_status()
        return r
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in (401, 404):
            raise CanalError("Telegram refuse ce jeton : recopie-le depuis @BotFather") from None
        if code == 409:
            raise CanalError("Ce bot a déjà un webhook : utilise un bot créé pour JobHunter") from None
        raise CanalError(sans_secrets(str(e), token)) from None
    except httpx.HTTPError as e:
        raise CanalError(sans_secrets(str(e), token)) from None


def _nom_chat(chat: Optional[dict]) -> str:
    chat = chat or {}
    prenom = str(chat.get("first_name") or "").strip()
    if prenom:
        return prenom
    user = str(chat.get("username") or "").strip()
    return f"@{user}" if user else ""


def detecter_chat_id(token: str) -> tuple[str, str]:
    """Retrouve la conversation privée de l'utilisateur (getUpdates, parcouru du plus récent au plus ancien).
    Renvoie (chat_id, prénom ou @username du chat). CanalError si le jeton est refusé ou sans conversation privée."""
    if not TOKEN_RE.match(token or ""):
        raise CanalError("Jeton Telegram invalide : il ressemble à 123456789:AA…")
    try:
        data = _telegram_get(token, "getUpdates").json()
    except ValueError:
        raise CanalError("Réponse Telegram illisible") from None
    for upd in reversed(data.get("result") or []):
        msg = upd.get("message") or upd.get("my_chat_member")
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            continue
        nom = _nom_chat(chat) or _nom_chat(msg.get("from"))
        return str(chat.get("id")), nom or "ton compte Telegram"
    if token in _DERNIER_CHAT:
        return _DERNIER_CHAT[token]
    raise CanalError("Aucun message reçu : envoie /start à ton bot dans Telegram, puis clique de nouveau sur Détecter")


def nom_du_bot(token: str) -> Optional[str]:
    """« @username » du bot (getMe) ; None si le jeton est invalide ou si l'appel échoue (ne bloque jamais la page)."""
    if not TOKEN_RE.match(token or ""):
        return None
    if token in _BOTS:                  # une fois trouvé, plus d'appel réseau à chaque page des Réglages
        return _BOTS[token]
    try:
        r = httpx.get(f"{TELEGRAM_API}/bot{token}/getMe", timeout=3)
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not data.get("ok"):
        return None
    username = str((data.get("result") or {}).get("username") or "").strip()
    if username:
        _BOTS[token] = f"@{username}"
    return _BOTS.get(token)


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
    for canal in canaux_branches(s):   # chaque canal branché reçoit la notification, même si un autre échoue
        clavier = None
        if canal == "telegram":
            try:
                from app import telegram_bot
                clavier = telegram_bot.boutons(text, offer_id or notifications.offre_citee(text))
            except Exception as e:  # noqa: BLE001 — une erreur sur les boutons n'empêche jamais l'envoi
                log.debug("Boutons Telegram ignorés : %s", e)
                clavier = None
        try:
            envoyer(canal, text, s, boutons=clavier)
        except (httpx.HTTPError, CanalError, MailError) as e:  # une notif ratée ne doit jamais bloquer le pipeline
            log.warning("Notification %s non envoyée : %s", canal,
                        sans_secrets(str(e), s.discord_webhook_url, s.telegram_bot_token))
    log.info("NOTIF %s", text.replace("\n", " | ")[:200])


def offer_link(offer_id: int) -> str:
    return f"{get_settings().dashboard_url.rstrip('/')}/offers/{offer_id}"
