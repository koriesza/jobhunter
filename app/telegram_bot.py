"""Boutons interactifs sous les notifications Telegram et écoute en arrière-plan.

Chaque notification Telegram liée à une offre reçoit un clavier (inline keyboard) adapté à la
situation : annuler un envoi automatique programmé, valider et envoyer un brouillon (avec étape de
confirmation), ignorer une offre, ouvrir l'annonce dans Google Chrome sur le PC (avec le CV montré
dans l'Explorateur), marquer une candidature comme envoyée, ou ouvrir l'annonce sur son téléphone.

L'écoute des clics passe par le long polling `getUpdates` de l'API Telegram : aucun serveur public
ni webhook n'est nécessaire. Par sécurité, seule la conversation enregistrée dans `TELEGRAM_CHAT_ID`
(à la fois le chat et l'expéditeur) est autorisée à déclencher des actions. Les boutons n'agissent
que tant que JobHunter tourne sur le PC.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from app import db, notify, urls
from app.config import get_settings
from app.models import Offer, OfferStatus

log = logging.getLogger(__name__)

_CALLBACK_RE = re.compile(r"\Ajh:(annuler|valider|ok|non|ignorer|chrome|postule|comp|sk|skok):([0-9]+)(?::([0-9]+))?\Z")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_STATUTS_TRAITES = {
    OfferStatus.APPLIED,
    OfferStatus.INTERVIEW,
    OfferStatus.EMPLOYER_REJECTED,
    OfferStatus.REJECTED,
}
_STATUTS_DEJA_ENVOYEE = {
    OfferStatus.APPLIED,
    OfferStatus.INTERVIEW,
    OfferStatus.EMPLOYER_REJECTED,
}


def _btn(text: str, action: str, offer_id: int) -> dict[str, str]:
    return {"text": text, "callback_data": f"jh:{action}:{offer_id}"}


def _url_http(url: Optional[str]) -> Optional[str]:
    """Renvoie l'adresse si c'est une URL http(s) valide, sinon None."""
    u = (url or "").strip()
    if not u or len(u) > 4000 or any(c in u for c in "\r\n\x00"):
        return None
    p = urls.parse(u)
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    return u


def _url_publique(url: Optional[str]) -> Optional[str]:
    """URL http(s) acceptable dans un bouton lien Telegram (jamais localhost ni 127.0.0.1)."""
    u = _url_http(url)
    if not u:
        return None
    host = (urls.parse(u).hostname or "").lower()
    if host in _LOCAL_HOSTS or host.endswith(".localhost"):
        return None
    return u


def boutons(text: str, offer_id: Optional[int]) -> Optional[list[list[dict]]]:
    """Construit le clavier Telegram selon l'icône du message et l'offre liée.

    Ne lève jamais : en cas d'erreur, journalise en debug et renvoie None.
    """
    try:
        if not offer_id:
            return None
        oid = int(offer_id)
        with db.session_scope() as s:
            o = s.get(Offer, oid)
            if o is None:
                return None
            url = o.url
            apply_url = o.apply_url
            source = o.source
            channel = o.application.channel if o.application else None
            contact_email = o.contact_email
            envoyee = bool(o.application and o.application.applied_at)
            try:
                from app.api import main as api_main
                manquantes = list(api_main._missing_skills(o) or [])
            except Exception:  # noqa: BLE001
                manquantes = []

        cible = apply_url or url
        par_email = channel == "email" or (channel is None and bool(contact_email))   # candidature pas encore enregistrée
        chrome_ok = bool(_url_http(cible)) and source != "spontanee" and not par_email
        debut = (text or "").lstrip()

        ligne1: list[dict[str, str]] = []
        if debut.startswith("🤖"):
            ligne1 = [_btn("Annuler l'envoi", "annuler", oid)]
        elif debut.startswith(("📝", "🔎", "🔁")):
            ligne1 = [_btn("Valider et envoyer", "valider", oid), _btn("Ignorer", "ignorer", oid)]
            if chrome_ok:
                ligne1.append(_btn("Postuler dans Chrome", "chrome", oid))
        elif debut.startswith(("🖐", "✋")):
            ligne1 = [_btn("J'ai postulé", "postule", oid)]
            if chrome_ok:
                ligne1.append(_btn("Postuler dans Chrome", "chrome", oid))
        elif debut.startswith("🎯"):
            ligne1 = [_btn("Ignorer", "ignorer", oid)]
            if chrome_ok:
                ligne1.append(_btn("Postuler dans Chrome", "chrome", oid))

        lignes: list[list[dict[str, str]]] = []
        if ligne1:
            lignes.append(ligne1)
        if debut.startswith(("📝", "🔎", "🔁", "🎯", "🖐", "✋")) and manquantes and not envoyee:
            lignes.append([_btn(f"🧩 Compétences manquantes ({len(manquantes)})", "comp", oid)])
        lien = _url_publique(cible)
        if lien:
            lignes.append([{"text": "Voir l'annonce", "url": lien}])
        return lignes or None
    except Exception as e:  # noqa: BLE001 — ne doit jamais empêcher l'envoi d'une notification
        log.debug("Boutons Telegram ignorés : %s", e)
        return None


def _trouver_chrome() -> Optional[str]:
    """Chemin de Google Chrome sur Windows s'il est installé aux emplacements habituels."""
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if not base:
            continue
        candidat = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if candidat.is_file():
            return str(candidat)
    return None


def _resoudre_pdf(dossier_pdf: Optional[str]) -> Optional[Path]:
    """Retrouve le fichier PDF (chemin absolu ou relatif à DATA_DIR) s'il existe."""
    if not dossier_pdf:
        return None
    p = Path(dossier_pdf)
    if p.is_absolute():
        return p if p.is_file() else None
    dans_data = (get_settings().data_dir / p).resolve()
    if dans_data.is_file():
        return dans_data
    return p.resolve() if p.is_file() else None


def ouvrir_dans_chrome(url: str, dossier_pdf: Optional[str]) -> None:
    """Ouvre l'annonce dans Google Chrome (ou le navigateur par défaut) et montre le CV dans l'Explorateur."""
    chrome = _trouver_chrome()
    if chrome:
        subprocess.Popen([chrome, url])
    else:
        webbrowser.open(url, new=2)
    pdf = _resoudre_pdf(dossier_pdf)
    if pdf is not None:
        subprocess.Popen(["explorer", "/select,", str(pdf)])


def _api(token: str, methode: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Appel POST JSON à l'API Telegram (timeout 10 s)."""
    r = httpx.post(f"{notify.TELEGRAM_API}/bot{token}/{methode}", json=payload, timeout=10)
    r.raise_for_status()
    return r.json()


def _appel(token: str, methode: str, payload: dict[str, Any]) -> None:
    """Appelle `_api` sans jamais propager le jeton ni interrompre le traitement."""
    try:
        _api(token, methode, payload)
    except Exception as e:  # noqa: BLE001
        log.warning("Appel Telegram %s en échec : %s", methode, notify.sans_secrets(str(e), token))


def _texte_resultat(original: str, resultat: str) -> str:
    suffixe = f"\n\n→ {resultat}"
    if not original:
        return f"→ {resultat}"
    return original[: 4096 - len(suffixe)] + suffixe


def traiter(update: dict) -> None:
    """Traite un `callback_query` reçu de Telegram et met à jour l'offre et le message."""
    cq = update.get("callback_query") if isinstance(update, dict) else None
    if not isinstance(cq, dict):
        return

    cq_id = cq.get("id")
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    from_id = (cq.get("from") or {}).get("id")
    message_id = msg.get("message_id")
    message_text = msg.get("text") or ""
    clavier_actuel = (msg.get("reply_markup") or {}).get("inline_keyboard") or []
    data = str(cq.get("data") or "")

    s = get_settings()
    token = s.telegram_bot_token
    expected = str(s.telegram_chat_id or "").strip()

    if not expected or chat_id is None or from_id is None or str(chat_id) != expected or str(from_id) != expected:
        if cq_id is not None:
            _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Non autorisé"})
        return

    match = _CALLBACK_RE.match(data)
    if not match:
        return
    action, offer_id, index = match.group(1), int(match.group(2)), match.group(3)
    if action == "sk" and index is None:
        return

    try:
        if action == "non":
            clavier = boutons(message_text, offer_id)
            if cq_id is not None:
                _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Annulé"})
            if message_id is not None:
                _appel(token, "editMessageReplyMarkup", {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "reply_markup": {"inline_keyboard": clavier or []},
                })
            return

        if action == "sk":
            nouveau_clavier: list[list[dict]] = []
            for ligne in clavier_actuel:
                nouvelle_ligne: list[dict] = []
                for btn in ligne:
                    b = dict(btn)
                    if b.get("callback_data") == data:
                        txt = str(b.get("text") or "")
                        if txt.startswith("☐ "):
                            b["text"] = "✅ " + txt[len("☐ "):]
                        elif txt.startswith("✅ "):
                            b["text"] = "☐ " + txt[len("✅ "):]
                    nouvelle_ligne.append(b)
                nouveau_clavier.append(nouvelle_ligne)
            if message_id is not None:
                _appel(token, "editMessageReplyMarkup", {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "reply_markup": {"inline_keyboard": nouveau_clavier},
                })
            if cq_id is not None:
                _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id})
            return

        if action == "comp":
            trouvee = True
            manquantes: list[dict] = []
            with db.session_scope() as sess:
                o = sess.get(Offer, offer_id)
                if o is None:
                    trouvee = False
                else:
                    from app.api import main as api_main
                    manquantes = list(api_main._missing_skills(o) or [])[:8]
            if not trouvee:
                resultat = "Offre introuvable"
            elif not manquantes:
                if cq_id is not None:
                    _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Plus rien à ajouter"})
                return
            else:
                boutons_comp: list[dict[str, str]] = []
                for i, k in enumerate(manquantes):
                    terme = str(k.get("terme") or "").strip()
                    label = f"☐ {terme} ⚠" if k.get("importance") == "critique" else f"☐ {terme}"
                    boutons_comp.append({"text": label, "callback_data": f"jh:sk:{offer_id}:{i}"})
                clavier_comp = [boutons_comp[i : i + 2] for i in range(0, len(boutons_comp), 2)]
                clavier_comp.append([
                    _btn("Ajouter et mettre à jour", "skok", offer_id),
                    _btn("Retour", "non", offer_id),
                ])
                if cq_id is not None:
                    _appel(token, "answerCallbackQuery", {
                        "callback_query_id": cq_id,
                        "text": "Coche seulement celles que tu as vraiment",
                    })
                if message_id is not None:
                    _appel(token, "editMessageReplyMarkup", {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "reply_markup": {"inline_keyboard": clavier_comp},
                    })
                return

        elif action == "skok":
            prefixe_cb = f"jh:sk:{offer_id}:"
            termes: list[str] = []
            for ligne in clavier_actuel:
                for btn in ligne:
                    txt = str(btn.get("text") or "")
                    cb = str(btn.get("callback_data") or "")
                    if txt.startswith("✅ ") and cb.startswith(prefixe_cb):
                        terme = txt[len("✅ "):]
                        if terme.endswith(" ⚠"):
                            terme = terme[:-len(" ⚠")]
                        if terme:
                            termes.append(terme)
            if not termes:
                if cq_id is not None:
                    _appel(token, "answerCallbackQuery", {
                        "callback_query_id": cq_id,
                        "text": "Coche au moins une compétence",
                    })
                return
            with db.session_scope() as sess:
                o = sess.get(Offer, offer_id)
                if o is None:
                    resultat = "Offre introuvable"
                else:
                    from app.agents import dedup
                    from app.api import main as api_main

                    statut_avant = o.status
                    a_candidature = o.application is not None
                    envoyee = bool(o.application and o.application.applied_at)
                    auto_rejetee = dedup.auto_rejected(o) if not a_candidature else False

                    api_main.add_skills(offer_id, termes, sess)

                    liste = ", ".join(termes)
                    if not a_candidature and (statut_avant == OfferStatus.SCORED or auto_rejetee):
                        resultat = f"Ajouté à ton profil : {liste}. Nouvelle analyse en cours"
                    elif statut_avant in (OfferStatus.DRAFT_READY, OfferStatus.APPROVED) and not envoyee:
                        resultat = f"Ajouté à ton profil : {liste}. CV et lettre en cours de réécriture"
                    else:
                        resultat = f"Ajouté à ton profil : {liste}"

        elif action == "valider":
            pret = False
            trouvee = True
            with db.session_scope() as sess:
                o = sess.get(Offer, offer_id)
                if o is None:
                    trouvee = False
                elif o.status == OfferStatus.DRAFT_READY and o.application:
                    pret = True
            if pret:
                clavier_confirm = [[
                    _btn("Oui, envoyer maintenant", "ok", offer_id),
                    _btn("Non", "non", offer_id),
                ]]
                if cq_id is not None:
                    _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Confirme l'envoi"})
                if message_id is not None:
                    _appel(token, "editMessageReplyMarkup", {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "reply_markup": {"inline_keyboard": clavier_confirm},
                    })
                return
            resultat = "Offre introuvable" if not trouvee else "Plus à valider"

        elif action == "chrome":
            trouvee = True
            cible: Optional[str] = None
            cv_path: Optional[str] = None
            with db.session_scope() as sess:
                o = sess.get(Offer, offer_id)
                if o is None:
                    trouvee = False
                else:
                    cible = _url_http(o.apply_url or o.url)
                    cv_path = o.application.cv_pdf_path if o.application else None
            if not trouvee:
                resultat = "Offre introuvable"
            elif not cible:
                resultat = "Pas de page de candidature"
            else:
                ouvrir_dans_chrome(cible, cv_path)
                resultat = "Ouvert dans Chrome sur ton PC"

        else:
            with db.session_scope() as sess:
                o = sess.get(Offer, offer_id)
                if o is None:
                    resultat = "Offre introuvable"
                elif action == "annuler":
                    if o.application and o.application.auto_send_at and o.status != OfferStatus.APPLIED:
                        o.application.auto_send_at = None
                        o.application.send_log = "Envoi automatique annulé depuis Telegram"
                        resultat = "Envoi annulé"
                    else:
                        resultat = "Plus rien de programmé"
                elif action == "ok":
                    if o.status == OfferStatus.DRAFT_READY and o.application:
                        from app.api import main as api_main
                        api_main.approuver(sess, o)
                        resultat = "Envoi lancé"
                    else:
                        resultat = "Plus à valider"
                elif action == "ignorer":
                    if o.status not in _STATUTS_TRAITES:
                        o.set_status(OfferStatus.REJECTED, "ignorée depuis Telegram", force=True)
                        resultat = "Ignorée"
                    else:
                        resultat = "Déjà traitée"
                elif action == "postule":
                    if o.application and o.status not in _STATUTS_DEJA_ENVOYEE:
                        o.application.applied_at = datetime.now(timezone.utc)
                        o.application.auto_send_at = None
                        o.set_status(OfferStatus.APPLIED, "marquée envoyée depuis Telegram", force=True)
                        resultat = "Marquée envoyée"
                    else:
                        resultat = "Déjà marquée envoyée"
                else:
                    return
    except Exception as e:  # noqa: BLE001 — ne jamais planter sur un clic
        detail = notify.sans_secrets(str(e), token)
        if token and token in str(e):
            log.error("Action Telegram %s (offre %s) en échec : %s", action, offer_id, detail)
        else:
            log.exception("Action Telegram %s (offre %s) en échec : %s", action, offer_id, detail)
        if cq_id is not None:
            _appel(token, "answerCallbackQuery", {
                "callback_query_id": cq_id,
                "text": "Erreur, réessaie depuis le tableau de bord",
            })
        return

    if cq_id is not None:
        _appel(token, "answerCallbackQuery", {"callback_query_id": cq_id, "text": resultat})
    if message_id is not None:
        _appel(token, "editMessageText", {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": _texte_resultat(message_text, resultat),
            "disable_web_page_preview": True,
        })


def _boucle(stop: threading.Event) -> None:
    """Boucle d'écoute long polling (`getUpdates`) jusqu'à l'arrêt demandé."""
    offset = 0
    dernier_token = ""
    derniere_erreur: Optional[str] = None
    allowed = json.dumps(["callback_query", "message"])

    while not stop.is_set():
        s = get_settings()
        token = s.telegram_bot_token
        chat_id = s.telegram_chat_id
        if not (token and chat_id):
            stop.wait(30)
            continue
        if token != dernier_token:
            dernier_token = token
            offset = 0
            derniere_erreur = None

        try:
            r = httpx.get(
                f"{notify.TELEGRAM_API}/bot{token}/getUpdates",
                params={"offset": offset, "timeout": 25, "allowed_updates": allowed},
                timeout=35,
            )
            r.raise_for_status()
            data = r.json()
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            cle = f"http:{code}"
            if cle != derniere_erreur:
                derniere_erreur = cle
                log.warning("Écoute Telegram en erreur (HTTP %s) : %s", code, notify.sans_secrets(str(e), token))
            stop.wait(60 if code == 409 else 30)
            continue
        except (httpx.HTTPError, ValueError) as e:
            cle = type(e).__name__
            if cle != derniere_erreur:
                derniere_erreur = cle
                log.warning("Écoute Telegram en erreur (%s) : %s", cle, notify.sans_secrets(str(e), token))
            stop.wait(30)
            continue
        except Exception as e:  # noqa: BLE001
            cle = type(e).__name__
            if cle != derniere_erreur:
                derniere_erreur = cle
                log.warning("Écoute Telegram en erreur (%s) : %s", cle, notify.sans_secrets(str(e), token))
            stop.wait(30)
            continue

        derniere_erreur = None
        if not isinstance(data, dict):
            continue
        for upd in data.get("result") or []:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int):
                offset = max(offset, uid + 1)
            if "callback_query" in upd:
                try:
                    traiter(upd)
                except Exception as e:  # noqa: BLE001
                    log.warning("Traitement Telegram en échec : %s", notify.sans_secrets(str(e), token))
            msg = upd.get("message")
            if isinstance(msg, dict):
                chat = msg.get("chat") or {}
                if chat.get("type") == "private" and chat.get("id") is not None:
                    nom = notify._nom_chat(chat) or notify._nom_chat(msg.get("from"))
                    notify._DERNIER_CHAT[token] = (str(chat["id"]), nom or "ton compte Telegram")


def demarrer(stop: threading.Event) -> Optional[threading.Thread]:
    """Lance le thread démon « telegram » qui écoute les appuis sur les boutons."""
    t = threading.Thread(target=_boucle, args=(stop,), name="telegram", daemon=True)
    t.start()
    return t
