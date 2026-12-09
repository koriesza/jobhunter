"""Pages et actions de l'onglet Réglages (/reglages)."""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

import httpx
from fastapi import APIRouter
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from starlette.requests import Request

from app import demarrage
from app import features as F
from app import reglages as R
from app import theme as T
from app.config import get_settings

log = logging.getLogger(__name__)
router = APIRouter()

SECTIONS = [
    ("fonctionnalites", "Fonctionnalités"), ("recherche", "Recherche"), ("notation", "Notation"), ("sources", "Sources"), ("envoi", "Envoi"),
    ("profil", "Profil"), ("connexions", "Connexions"), ("theme", "Thème"), ("avance", "Avancé"),
]
SAVED = {
    "fonctionnalites": "Fonctionnalités enregistrées. Elles s'appliquent au prochain passage de chaque agent, sans redémarrer.",
    "recherche": "Critères de recherche enregistrés. Ils servent dès la prochaine offre analysée.",
    "notation": "Notation enregistrée. Les prochaines offres seront notées avec ces poids et ce seuil.",
    "sources": "Sources enregistrées. Elles servent au prochain passage (alertes toutes les 2 h, pages carrières à 7 h 40).",
    "envoi": "Réglages d'envoi enregistrés. Le pilote automatique les applique à son prochain passage (toutes les 10 min).",
    "profil": "Profil enregistré. Les prochains CV et lettres l'utiliseront.",
    "connexions": "Connexions enregistrées dans .env et prises en compte tout de suite.",
    "theme": "Thème enregistré. Il s'applique à toutes les pages de JobHunter.",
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
    from app import mailbox
    gmail = mailbox.configured(s)
    llm_key = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "openai": s.openai_api_key,
               "anthropic": s.anthropic_api_key, "ollama": "local"}.get(s.llm_provider)
    from app import bureau
    notif = bool(s.discord_webhook_url or (s.telegram_bot_token and s.telegram_chat_id)
                 or (s.notify_by_email and gmail) or bureau.active())
    profil = R.profil_path().exists() and p.get("valide") is True
    needs = {   # (prérequis rempli, texte si OK, texte et onglet si manquant)
        "mail": (gmail, f"Boîte connectée : {mailbox.libelle(s)}", "Boîte mail pas encore connectée", "connexions"),
        "llm": (bool(llm_key), f"IA : {s.llm_provider}", f"Clé API {s.llm_provider} manquante", "connexions"),
        "profil": (profil, "Profil validé", "Profil pas encore validé : rien ne partira seul", "profil"),
        "notif": (notif, "Bulles Windows" if bureau.active() and notif and not (s.discord_webhook_url or s.telegram_bot_token
                  or (s.notify_by_email and gmail)) else "Canal configuré",
                  "Aucun canal (Discord, Telegram ou email)", "connexions"),
    }
    out = []
    for f in F.FEATURES:
        ok, yes, no, tab = needs.get(f.needs, (True, "", "", ""))
        out.append({"f": f, "on": F.enabled(f.key, c), "need_ok": ok, "need_text": yes if ok else no, "need_tab": tab})
    return out


def _boite_context() -> dict:
    """État de la boîte mail pour l'écran : fournisseur, connexion Microsoft."""
    from app import mailbox, oauth_ms
    s = get_settings()
    return {"fournisseur": mailbox.fournisseur(s) if s.mail_address or s.mail_provider else "",
            "adresse": s.mail_address, "ok": mailbox.configured(s), "libelle": mailbox.libelle(s),
            "ms_disponible": oauth_ms.disponible(), "ms_connecte": oauth_ms.connecte(),
            "ms_adresse": oauth_ms.jetons().get("address", "")}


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
    profil_example = not R.profil_path().exists()
    p_ex: dict = {}
    if profil_example and p:
        # Profil d'exemple : affiché en placeholder (texte grisé) dans un formulaire vide, jamais en value
        p_ex = p
        prefs = dict(p.get("preferences_redaction") or {})
        prefs.pop("lettre_reference", None)
        p = {"identite": {}, "titre": "", "resume": "", "experiences": [], "formations": [], "langues": [],
             "competences": {"hard": [], "outils": [], "soft": []}, "certifications": [], "centres_interet": [],
             "preferences_redaction": prefs, "reponses_types": {}}
    from app.config import criteres_exemple, valeur_ou_exemple
    ex = criteres_exemple()
    ex_src = ex.get("sourcing") or {}
    src = c.get("sourcing") or {}
    postes_aff, postes_ph = valeur_ou_exemple(c.get("postes_cibles") or [], ex.get("postes_cibles") or [],
                                              "postes_cibles")
    titres_aff, titres_ph = valeur_ou_exemple(c.get("titres_proches") or [], ex.get("titres_proches") or [],
                                              "titres_proches")
    villes_aff, villes_ph = valeur_ou_exemple((c.get("localisation") or {}).get("villes") or [],
                                              (ex.get("localisation") or {}).get("villes") or [])
    mots_aff, mots_ph = {}, {}
    for name in ("jooble", "adzuna", "himalayas", "jobicy", "vie"):
        mots_aff[name], mots_ph[name] = valeur_ou_exemple((src.get(name) or {}).get("mots_cles") or [],
                                                          (ex_src.get(name) or {}).get("mots_cles") or [])
    spont_villes_aff, spont_villes_ph = valeur_ou_exemple((c.get("spontanees") or {}).get("villes") or [],
                                                          (ex.get("spontanees") or {}).get("villes") or [])
    try:
        criteres_text = R.criteres_path().read_text(encoding="utf-8")
    except OSError:
        criteres_text = ""
    from app.notify import NOMS, canaux_branches, nom_du_bot
    s = get_settings()
    branches = set(canaux_branches(s))
    ctx = {
        "sections": SECTIONS, "c": c, "c_error": c_error, "p": p, "p_error": p_error, "p_ex": p_ex,
        "postes_aff": postes_aff, "postes_ph": postes_ph, "titres_aff": titres_aff, "titres_ph": titres_ph,
        "villes_aff": villes_aff, "villes_ph": villes_ph, "mots_aff": mots_aff, "mots_ph": mots_ph,
        "spont_villes_aff": spont_villes_aff, "spont_villes_ph": spont_villes_ph,
        "contrats": R.contrats_context(c), "poids_labels": R.POIDS,
        "features": _features_context(c, p),
        "env": R.env_context(), "backups": R.list_backups(),
        "criteres_text": criteres_text,
        "profil_text": json.dumps(p, ensure_ascii=False, indent=2) if p else "",
        "profil_is_example": profil_example,
        "flash": None, "active": "fonctionnalites",
        "has_firecrawl": bool(R.read_env().get("FIRECRAWL_API_KEY", "").strip()),
        "has_monid": bool(R.read_env().get("MONID_API_KEY", "").strip()),
        "boite": _boite_context(),
        "canaux": [{"id": c, "nom": NOMS[c], "branche": c in branches} for c in ("discord", "telegram", "email")],
        "telegram_token": bool(s.telegram_bot_token),
        "telegram_ok": bool(s.telegram_bot_token and s.telegram_chat_id),
        "telegram_bot": nom_du_bot(s.telegram_bot_token) if s.telegram_bot_token else None,
        "themes": T.THEMES,
        "theme_actuel": T.actuel(),
        "modes": T.MODES,
        "mode_actuel": T.mode_actuel(),
        "demarrage_actif": demarrage.est_actif(),
        "demarrage_disponible": demarrage.disponible(),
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
def reglages(request: Request, ok: Optional[str] = None, refiltrees: Optional[int] = None,
             mail: Optional[str] = None, mail_erreur: Optional[str] = None):
    if ok in PAGE_OF or refiltrees is not None:        # anciennes adresses : Profil et Recherche ont leur page
        page = "recherche" if refiltrees is not None else ok
        q = f"refiltrees={refiltrees}" if refiltrees is not None else f"ok={ok}"
        return RedirectResponse(f"/{page}?{q}", status_code=303)
    if mail_erreur or mail:                           # retour de la page de connexion Microsoft
        text = mail_erreur[:300] if mail_erreur else (
            "Connexion Microsoft réussie : clique « Tester la boîte mail » pour vérifier l'envoi et la lecture."
            if mail == "microsoft" else "Boîte Outlook déconnectée.")
        return _page(request, active="connexions", page="reglages",
                     flash={"tone": "stop" if mail_erreur else "done", "section": "connexions", "text": text})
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


@router.post("/reglages/exemple/garder")
async def garder_exemple(request: Request):
    """Choix « garder » : les valeurs du fichier d'exemple sont conservées telles quelles (elles vaudront
    alors comme des postes choisis : la recherche peut repartir avec)."""
    from app.config import enregistrer_choix_exemple
    enregistrer_choix_exemple("postes_cibles", "garde")
    enregistrer_choix_exemple("titres_proches", "garde")
    return RedirectResponse("/reglages?ok=recherche#recherche", status_code=303)


@router.post("/reglages/exemple/supprimer")
async def supprimer_exemple(request: Request):
    """Choix « supprimer » : postes_cibles et titres_proches vidés dans criteres.yaml (fichier propre) ;
    aucune recherche ne part tant que de nouveaux postes ne sont pas enregistrés."""
    from app.config import enregistrer_choix_exemple
    try:
        R.vider_valeurs_exemple()
    except (R.ReglageError, OSError) as e:
        return _error(request, "recherche", e)
    enregistrer_choix_exemple("postes_cibles", "supprime")
    enregistrer_choix_exemple("titres_proches", "supprime")
    return RedirectResponse("/reglages?ok=recherche#recherche", status_code=303)


@router.post("/reglages/criteres/{section}")
async def save_criteres(request: Request, section: str):
    form = await request.form()
    try:
        R.update_criteres(R.criteres_changes(section, form))
    except (R.ReglageError, OSError) as e:
        return _error(request, section, e)
    if section == "recherche":
        from app.config import enregistrer_choix_exemple
        # enregistrer la rubrique vaut choix explicite, même avec exactement les postes de l'exemple
        enregistrer_choix_exemple("postes_cibles", "garde")
        enregistrer_choix_exemple("titres_proches", "garde")
        from app.worker.tasks import zone_tick
        zone_tick.delay()          # villes ou rayons changés : les offres sont revues en arrière-plan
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


@router.post("/reglages/theme")
async def save_theme(request: Request):
    form = await request.form()
    try:
        if "theme" in form:
            T.choisir(str(form.get("theme", "")))
        if "mode" in form:
            T.choisir_mode(str(form.get("mode", "")))
    except ValueError as e:
        return _error(request, "theme", e)
    return _saved("theme")


@router.post("/reglages/demarrage")
async def save_demarrage(request: Request):
    """Case « Lancer JobHunter au démarrage de Windows » (onglet Avancé) : crée ou retire le
    raccourci Startup et écrit la préférence dans data/demarrage.json."""
    form = await request.form()
    v = form.get("demarrage_windows")
    on = v is not None and str(v).lower() not in ("false", "0")
    try:
        if on:
            demarrage.activer()
        else:
            demarrage.desactiver()
    except (RuntimeError, OSError) as e:
        return _error(request, "avance", e)
    return _saved("avance")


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


def _test_mail() -> str:
    """« Tester la connexion » : lecture, envoi d'un email à toi-même, puis relecture (app/mailbox.py)."""
    from app import mailbox
    s = get_settings()
    if not s.mail_address:
        raise RuntimeError("Adresse email vide : choisis ta boîte et enregistre")
    if not mailbox.configured(s):
        raise RuntimeError("Connecte-toi d'abord avec Microsoft" if mailbox.oauth(s) else "Mot de passe ou serveurs manquants")
    res = mailbox.tester()
    texte = " ".join(r["text"] for r in res)
    if not all(r["ok"] for r in res):
        raise RuntimeError(texte)
    return texte


_test_gmail = _test_mail      # ancien nom


def _test_notif() -> str:
    """Bouton historique « Envoyer une notification de test » : tous les canaux branchés, chacun à part."""
    from app import bureau
    from app.mailbox import MailError
    from app.notify import CanalError, NOMS, canaux_branches, envoyer, sans_secrets
    s = get_settings()
    text = "Test JobHunter : si tu lis ceci, les notifications fonctionnent."
    sent, erreurs = [], []
    if bureau.active():
        bureau.toast(text)
        sent.append("bulle Windows")
    for canal in canaux_branches(s):
        try:
            envoyer(canal, text, s)
            sent.append(NOMS[canal])
        except (httpx.HTTPError, CanalError, MailError) as e:
            erreurs.append(f"{NOMS[canal]} : {sans_secrets(str(e), s.discord_webhook_url, s.telegram_bot_token)}")
    if not sent and not erreurs:
        raise RuntimeError("Aucun canal configuré : remplis Discord, Telegram, ou ta boîte mail avec les notifications par email")
    if erreurs and not sent:
        raise RuntimeError(" ; ".join(erreurs))
    out = "Notification de test envoyée : " + ", ".join(sent) + "."
    if erreurs:
        out += " Échec sur " + " ; ".join(erreurs) + "."
    return out


def _test_canal(canal: str):
    """« Envoyer un test » sur un seul canal (boutons Discord / Telegram / email du panneau Notifications)."""
    def fn() -> str:
        from app.mailbox import MailError
        from app.notify import CanalError, NOMS, envoyer, sans_secrets
        s = get_settings()
        text = f"Test JobHunter : si tu lis ceci, les notifications {canal} fonctionnent."
        try:
            envoyer(canal, text, s)
        except (httpx.HTTPError, CanalError, MailError) as e:
            raise RuntimeError(sans_secrets(str(e), s.discord_webhook_url, s.telegram_bot_token)) from None
        return f"Notification de test envoyée sur {NOMS[canal]}."
    return fn


TESTS = {"llm": _test_llm, "mail": _test_mail, "gmail": _test_mail, "notif": _test_notif,
         "discord": _test_canal("discord"), "telegram": _test_canal("telegram"), "email": _test_canal("email")}


def masquer_secrets(msg: str) -> str:
    """Aucun secret du .env (clé API, webhook Discord, jeton Telegram…) ne fuite dans un message affiché."""
    st = get_settings()
    for key, _, kind, _ in R.ENV_FIELDS:
        secret = str(getattr(st, key.lower(), "") or "")
        if kind == "secret" and len(secret) >= 6:
            msg = msg.replace(secret, "•••")
    return msg


@router.post("/reglages/tester/{quoi}")
def tester(request: Request, quoi: str):
    fn = TESTS.get(quoi)
    if fn is None:
        return _page(request, 404, active="connexions")
    try:
        flash = {"tone": "done", "section": "connexions", "text": fn()}
    except Exception as e:  # noqa: BLE001 — le message d'erreur est le résultat du test
        flash = {"tone": "stop", "section": "connexions", "text": f"Échec du test : {masquer_secrets(str(e))[:400]}"}
    return _page(request, active="connexions", flash=flash)


@router.post("/reglages/notifications/telegram")
async def detecter_telegram(request: Request):
    """« Détecter » (Telegram) : le jeton est enregistré même si la détection échoue — il ne reste alors
    plus qu'à envoyer /start au bot dans Telegram, puis à recliquer sur Détecter."""
    from app.notify import CanalError, detecter_chat_id
    form = await request.form()
    jeton = str(form.get("telegram_bot_token", "")).strip() or get_settings().telegram_bot_token
    if not jeton:
        return _page(request, 400, active="connexions",
                     flash={"tone": "stop", "section": "connexions", "text": "Colle d'abord le jeton de ton bot"})
    try:
        R.update_env({"TELEGRAM_BOT_TOKEN": jeton})
    except (R.ReglageError, OSError) as e:
        return _error(request, "connexions", e)
    try:
        chat_id, nom = detecter_chat_id(jeton)
    except CanalError as e:
        return _page(request, 400, active="connexions",
                     flash={"tone": "stop", "section": "connexions", "text": str(e)})
    try:
        R.update_env({"TELEGRAM_CHAT_ID": chat_id})
    except (R.ReglageError, OSError) as e:
        return _error(request, "connexions", e)
    return _page(request, active="connexions",
                 flash={"tone": "done", "section": "connexions",
                        "text": f"Telegram branché : conversation avec {nom}. Clique « Envoyer un test » pour vérifier."})
