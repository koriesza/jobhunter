"""Pages et actions de l'onglet Réglages (/reglages)."""
from __future__ import annotations

import imaplib
import json
import logging
from typing import Any, Optional

import httpx
from fastapi import APIRouter
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from starlette.requests import Request

from app import features as F
from app import reglages as R
from app.config import get_settings

log = logging.getLogger(__name__)
router = APIRouter()

SECTIONS = [
    ("fonctionnalites", "Fonctionnalités"), ("recherche", "Recherche"), ("notation", "Notation"), ("sources", "Sources"), ("envoi", "Envoi"),
    ("profil", "Profil"), ("connexions", "Connexions"), ("avance", "Avancé"),
]
SAVED = {
    "fonctionnalites": "Fonctionnalités enregistrées. Elles s'appliquent au prochain passage de chaque agent, sans redémarrer.",
    "recherche": "Critères de recherche enregistrés. Ils servent dès la prochaine offre analysée.",
    "notation": "Notation enregistrée. Les prochaines offres seront notées avec ces poids et ce seuil.",
    "sources": "Sources enregistrées. Elles servent au prochain passage (alertes toutes les 2 h, pages carrières à 7 h 40).",
    "envoi": "Réglages d'envoi enregistrés. Le pilote automatique les applique à son prochain passage (toutes les 10 min).",
    "profil": "Profil enregistré. Les prochains CV et lettres l'utiliseront.",
    "connexions": "Connexions enregistrées dans .env et prises en compte tout de suite.",
    "criteres_brut": "criteres.yaml enregistré.",
    "profil_brut": "profil_maitre.json enregistré.",
    "restaure": "Sauvegarde restaurée.",
    "compte_rendu_email": "Compte rendu envoyé dans ta boîte mail.",
    "compte_rendu_notification": "Compte rendu envoyé (Discord, Telegram ou journal si aucun canal n'est configuré).",
}


# Profil et Recherche ont leur propre page (menu en haut à droite) ; le reste reste dans Réglages
PAGES = {
    "reglages": ("Réglages", [i for i, _ in SECTIONS if i not in ("profil", "recherche")]),
    "profil": ("Mon profil", ["profil"]),
    "recherche": ("Ma recherche", ["recherche"]),
}
PAGE_OF = {"profil": "profil", "recherche": "recherche"}
PHOTO_MAX = 8 * 1024 * 1024


def tab_url(section: str) -> str:
    """Adresse d'un onglet, où qu'il soit : /profil, /recherche ou /reglages#onglet."""
    return f"/{section}" if section in PAGE_OF else f"/reglages#{section}"


def photo_path():
    return get_settings().data_dir / "photo_profil.png"


def _templates():
    from app.api.main import templates
    return templates


def _features_context(c: dict, p: dict) -> list[dict]:
    """Chaque fonctionnalité, son état et ce qui lui manque pour marcher."""
    s = get_settings()
    gmail = bool(s.gmail_address and s.gmail_app_password)
    llm_key = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "openai": s.openai_api_key,
               "anthropic": s.anthropic_api_key, "ollama": "local"}.get(s.llm_provider)
    from app import bureau
    notif = bool(s.discord_webhook_url or (s.telegram_bot_token and s.telegram_chat_id)
                 or (s.notify_by_email and gmail) or bureau.active())
    profil = R.profil_path().exists() and p.get("valide") is True
    needs = {   # (prérequis rempli, texte si OK, texte et onglet si manquant)
        "gmail": (gmail, f"Gmail connecté ({s.gmail_address})", "Gmail pas encore connecté", "connexions"),
        "llm": (bool(llm_key), f"IA : {s.llm_provider}", f"Clé API {s.llm_provider} manquante", "connexions"),
        "profil": (profil, "Profil validé", "Profil pas encore validé : rien ne partira seul", "profil"),
        "notif": (notif, "Bulles Windows" if bureau.active() and notif and not (s.discord_webhook_url or s.telegram_bot_token
                  or (s.notify_by_email and gmail)) else "Canal configuré",
                  "Aucun canal (Discord, Telegram ou Gmail)", "connexions"),
    }
    out = []
    for f in F.FEATURES:
        ok, yes, no, tab = needs.get(f.needs, (True, "", "", ""))
        out.append({"f": f, "on": F.enabled(f.key, c), "need_ok": ok, "need_text": yes if ok else no, "need_tab": tab})
    return out


def _context(**extra: Any) -> dict:
    c, c_error = {}, None
    try:
        from app.config import load_criteres
        c = load_criteres() or {}
    except Exception as e:  # noqa: BLE001 — fichier cassé : on l'affiche, la page reste utilisable
        c_error = str(e)
    p, p_error = {}, None
    try:
        p = R.load_profil_for_edit()
    except Exception as e:  # noqa: BLE001
        p_error = str(e)
    try:
        criteres_text = R.criteres_path().read_text(encoding="utf-8")
    except OSError:
        criteres_text = ""
    ctx = {
        "sections": SECTIONS, "c": c, "c_error": c_error, "p": p, "p_error": p_error,
        "contrats": R.contrats_context(c), "poids_labels": R.POIDS,
        "features": _features_context(c, p),
        "env": R.env_context(), "backups": R.list_backups(),
        "criteres_text": criteres_text,
        "profil_text": json.dumps(p, ensure_ascii=False, indent=2) if p else "",
        "profil_is_example": not R.profil_path().exists(),
        "flash": None, "active": "fonctionnalites",
        "has_firecrawl": bool(R.read_env().get("FIRECRAWL_API_KEY", "").strip()),
    }
    ctx.update(extra)
    page = ctx.pop("page", None) or PAGE_OF.get(ctx["active"], "reglages")
    title, ids = PAGES[page]
    if ctx["active"] not in ids:
        ctx["active"] = ids[0]
    ctx.update(page=page, page_title=title, shown=ids, sections=[(i, lab) for i, lab in SECTIONS if i in ids],
               tab_href=lambda i: f"#{i}" if i in ids else tab_url(i))
    return ctx


def _page(request: Request, status_code: int = 200, **extra: Any):
    return _templates().TemplateResponse(request, "reglages.html", _context(**extra), status_code=status_code)


def _error(request: Request, section: str, e: Exception, **extra: Any):
    return _page(request, 400, active=section, flash={"tone": "stop", "section": section,
                                                       "text": f"Rien n'a été enregistré. {e}"}, **extra)


def _saved(section: str, anchor: Optional[str] = None) -> RedirectResponse:
    if section in PAGE_OF:
        return RedirectResponse(f"/{section}?ok={section}", status_code=303)
    return RedirectResponse(f"/reglages?ok={section}#{anchor or section}", status_code=303)


@router.get("/profil")
def page_profil(request: Request, ok: Optional[str] = None):
    return _show(request, ok if ok in ("profil", "photo", "photo_retiree") else None, None, "profil")


@router.get("/recherche")
def page_recherche(request: Request, ok: Optional[str] = None, refiltrees: Optional[int] = None):
    return _show(request, ok if ok == "recherche" else None, refiltrees, "recherche")


@router.get("/reglages")
def reglages(request: Request, ok: Optional[str] = None, refiltrees: Optional[int] = None):
    if ok in PAGE_OF or refiltrees is not None:        # anciennes adresses : Profil et Recherche ont leur page
        page = "recherche" if refiltrees is not None else ok
        q = f"refiltrees={refiltrees}" if refiltrees is not None else f"ok={ok}"
        return RedirectResponse(f"/{page}?{q}", status_code=303)
    return _show(request, ok, refiltrees, "reglages")


def _show(request: Request, ok: Optional[str], refiltrees: Optional[int], page: str):
    flash = None
    if ok == "photo":
        flash = {"tone": "done", "section": "profil", "text": "Photo enregistrée."}
    if ok == "photo_retiree":
        flash = {"tone": "done", "section": "profil", "text": "Photo retirée."}
    if ok in SAVED:
        flash = {"tone": "done", "section": ok, "text": SAVED[ok]}
    if ok == "maj":
        from app import maj
        m = maj.info()
        if m["erreur"]:
            flash = {"tone": "stop", "section": "maj", "text": f"Vérification impossible : {m['erreur']}. Réessaie plus tard."}
        elif m["disponible"]:
            flash = {"tone": "done", "section": "maj", "text": f"JobHunter {m['derniere']} est disponible (tu as la {m['actuelle']})."}
        else:
            flash = {"tone": "done", "section": "maj", "text": f"JobHunter est à jour ({m['actuelle']})."}
    if refiltrees is not None:
        flash = {"tone": "done", "section": "recherche",
                 "text": f"Filtres réappliqués : {refiltrees} offre{'s' if refiltrees > 1 else ''} écartée"
                         f"{'s' if refiltrees > 1 else ''} repart{'ent' if refiltrees > 1 else ''} dans le pipeline."}
    section = {"criteres_brut": "avance", "profil_brut": "avance", "restaure": "avance", "maj": "avance",
               "compte_rendu_email": "envoi", "compte_rendu_notification": "envoi"}.get(
        ok or "", ok or ("recherche" if refiltrees is not None else "fonctionnalites"))
    if flash and (ok or "").startswith("compte_rendu"):
        flash["section"] = "envoi"
    if ok in ("photo", "photo_retiree"):
        section = "profil"
    return _page(request, flash=flash, active=section, page=page)


@router.post("/reglages/criteres/{section}")
async def save_criteres(request: Request, section: str):
    form = await request.form()
    try:
        R.update_criteres(R.criteres_changes(section, form))
    except (R.ReglageError, OSError) as e:
        return _error(request, section, e)
    return _saved(section)


@router.post("/profil/photo")
async def save_photo(request: Request):
    """Photo de profil : recadrée en carré 512 px, enregistrée dans data/ (jamais envoyée nulle part)."""
    import io
    from PIL import Image, ImageOps, UnidentifiedImageError
    form = await request.form()
    up = form.get("photo")
    data = await up.read(PHOTO_MAX + 1) if hasattr(up, "read") else b""
    if not data:
        return _error(request, "profil", ValueError("Choisis d'abord une image."))
    if len(data) > PHOTO_MAX:
        return _error(request, "profil", ValueError("Image trop lourde (8 Mo maximum)."))
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return _error(request, "profil", ValueError("Ce fichier n'est pas une image lisible (JPG, PNG, WebP…)."))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im = ImageOps.fit(im, (512, 512), Image.Resampling.LANCZOS)
    p = photo_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    im.save(p, "PNG", optimize=True)
    return RedirectResponse("/profil?ok=photo", status_code=303)


@router.post("/profil/photo/supprimer")
def delete_photo():
    photo_path().unlink(missing_ok=True)
    return RedirectResponse("/profil?ok=photo_retiree", status_code=303)


@router.get("/profil/photo")
def get_photo():
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    p = photo_path()
    if not p.exists():
        raise HTTPException(404, "Pas de photo")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-cache"})


@router.post("/reglages/profil")
async def save_profil(request: Request):
    form = await request.form()
    try:
        R.save_profil(R.profil_from_form(form))
    except (R.ReglageError, OSError) as e:
        return _error(request, "profil", e)
    return _saved("profil")


@router.post("/reglages/connexions")
async def save_connexions(request: Request):
    form = await request.form()
    try:
        R.save_env_form(form)
    except (R.ReglageError, OSError) as e:
        return _error(request, "connexions", e)
    return _saved("connexions")


@router.post("/reglages/avance/criteres")
async def save_criteres_raw(request: Request):
    text = str((await request.form()).get("contenu", ""))
    try:
        R.save_criteres_raw(text)
    except (R.ReglageError, OSError) as e:
        return _error(request, "avance", e, criteres_text=text)
    return _saved("criteres_brut", "avance")


@router.post("/reglages/avance/profil")
async def save_profil_raw(request: Request):
    text = str((await request.form()).get("contenu", ""))
    try:
        R.save_profil(R._json_load(text))
    except (R.ReglageError, OSError) as e:
        return _error(request, "avance", e, profil_text=text)
    return _saved("profil_brut", "avance")


@router.post("/reglages/restaurer")
async def restaurer(request: Request):
    fichier = str((await request.form()).get("fichier", ""))
    try:
        R.restore_backup(fichier)
    except (R.ReglageError, OSError) as e:
        return _error(request, "avance", e)
    return _saved("restaure", "avance")


# ───────────────────────── Boutons « Tester » ─────────────────────────

class _Ping(BaseModel):
    ok: bool


def _test_llm() -> str:
    from app.llm import LLMClient
    s = get_settings()
    key = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "anthropic": s.anthropic_api_key,
           "openai": s.openai_api_key}
    if s.llm_provider in key and not key[s.llm_provider]:
        raise RuntimeError(f"Clé API {s.llm_provider.capitalize()} vide : colle-la ci-dessus puis enregistre")
    client = LLMClient(model=s.llm_model_scorer)
    client.complete_json("Tu es un test de connexion.", 'Réponds exactement {"ok": true}.', _Ping)
    return f"L'IA répond ({client.label})."


def _test_gmail() -> str:
    s = get_settings()
    if not (s.gmail_address and s.gmail_app_password):
        raise RuntimeError("Adresse Gmail ou mot de passe d'application vide")
    try:
        box = imaplib.IMAP4_SSL(s.imap_host, timeout=20)
        box.login(s.gmail_address, s.gmail_app_password)
        box.logout()
    except imaplib.IMAP4.error as e:
        raise RuntimeError(f"Gmail refuse la connexion ({e}). Vérifie le mot de passe d'application "
                           "et que la validation en 2 étapes est active.") from None
    return f"Gmail accepte la connexion ({s.gmail_address})."


def _test_notif() -> str:
    s = get_settings()
    text = "Test JobHunter : si tu lis ceci, les notifications fonctionnent."
    sent = []
    from app import bureau
    if bureau.active():
        bureau.toast(text)
        sent.append("bulle Windows")
    if s.discord_webhook_url:
        httpx.post(s.discord_webhook_url, json={"content": text}, timeout=10).raise_for_status()
        sent.append("Discord")
    if s.telegram_bot_token and s.telegram_chat_id:
        httpx.post(f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                   json={"chat_id": s.telegram_chat_id, "text": text}, timeout=10).raise_for_status()
        sent.append("Telegram")
    if not [x for x in sent if x != "bulle Windows"] and s.notify_by_email and s.gmail_address and s.gmail_app_password:
        from app.mailer import build_message, send
        send(build_message(s.gmail_address, "[JobHunter] Test des notifications", text, sender_name="JobHunter"))
        sent.append(f"email ({s.gmail_address})")
    if not sent:
        raise RuntimeError("Aucun canal configuré : remplis Discord, Telegram, ou Gmail avec les notifications par email")
    return "Notification de test envoyée : " + ", ".join(sent) + "."


TESTS = {"llm": _test_llm, "gmail": _test_gmail, "notif": _test_notif}


@router.post("/reglages/tester/{quoi}")
def tester(request: Request, quoi: str):
    fn = TESTS.get(quoi)
    if fn is None:
        return _page(request, 404, active="connexions")
    try:
        flash = {"tone": "done", "section": "connexions", "text": fn()}
    except Exception as e:  # noqa: BLE001 — le message d'erreur est le résultat du test
        msg = str(e)
        st = get_settings()
        for key, _, kind, _ in R.ENV_FIELDS:
            secret = str(getattr(st, key.lower(), "") or "")
            if kind == "secret" and len(secret) >= 6:
                msg = msg.replace(secret, "•••")
        flash = {"tone": "stop", "section": "connexions", "text": f"Échec du test : {msg[:400]}"}
    return _page(request, active="connexions", flash=flash)
