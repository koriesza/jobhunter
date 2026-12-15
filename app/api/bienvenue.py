"""Assistant de démarrage (/bienvenue) : s'ouvre seul au premier lancement, puis reste dans le menu.

Cinq étapes, chacune enregistre aussitôt (on peut s'arrêter et revenir) :
fonctionnalités → ta boîte mail → ton IA → ce que tu cherches → tes sources → ton profil → c'est prêt.
L'étape profil demande tout ce qu'il faut pour un CV : qui tu es (nom, prénom, date de naissance, contact,
titre, langues, centres d'intérêt, permis), puis le parcours (import du CV ou description libre), avec la
liste de ce qui manque encore.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

import httpx
from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import RedirectResponse
from starlette.requests import Request

from app import features as F
from app import reglages as R
from app import urls
from app.config import enregistrer_choix_exemple, get_settings, load_criteres, valeur_ou_exemple

log = logging.getLogger(__name__)
router = APIRouter()

STEPS = [("accueil", "Bienvenue"), ("boite", "Ta boîte mail"), ("connexions", "Ton IA"), ("recherche", "Ce que tu cherches"),
         ("sources", "Tes sources d'offres"), ("profil", "Ton profil"), ("fin", "C'est prêt")]
STEP_IDS = [s for s, _ in STEPS]

# Réglages d'IA proposés par l'assistant (les autres fournisseurs se règlent dans Réglages → Connexions)
PROVIDERS = {
    "gemini": {"label": "Gemini (Google)", "key": "GEMINI_API_KEY", "url": "https://aistudio.google.com/apikey",
               "scorer": "gemini-3.5-flash-lite", "writer": "gemini-flash-latest", "fallback": "gemini-3.5-flash-lite",
               "how": "Connecte-toi avec ton compte Google, puis « Create API key »."},
    "mistral": {"label": "Mistral", "key": "MISTRAL_API_KEY", "url": "https://console.mistral.ai",
                "scorer": "mistral-small-latest", "writer": "mistral-large-latest", "fallback": "",
                "how": "Crée un compte (numéro de téléphone demandé), choisis le plan gratuit, puis API Keys → Create new key."},
    "openai": {"label": "ChatGPT (OpenAI)", "key": "OPENAI_API_KEY", "url": "https://platform.openai.com/api-keys",
               "scorer": "gpt-6-luna", "writer": "gpt-6.1-terra", "fallback": "gpt-5-mini",
               "how": "Payant à l'usage, séparé de l'abonnement ChatGPT : ajoute quelques dollars de crédit dans Billing, "
                      "puis « Create new secret key »."},
}
# Sites d'alertes proposés dans l'étape « Tes sources d'offres » (seuls ceux lus dans Réglages → Sources sont montrés).
# {q} = premier poste visé, {l} = première ville : la recherche s'ouvre déjà remplie, il ne reste qu'à activer l'alerte.
ALERT_SITES = [
    {"domain": "linkedin.com", "label": "LinkedIn", "url": "https://www.linkedin.com/jobs/search/?keywords={q}&location={l}",
     "how": "Connecte-toi, puis active l’alerte en haut des résultats. Elle part sur l’adresse email de ton compte LinkedIn."},
    {"domain": "indeed.com", "label": "Indeed", "url": "https://fr.indeed.com/jobs?q={q}&l={l}",
     "how": "Active l’alerte emploi proposée avec les résultats, avec ton adresse email."},
    {"domain": "welcometothejungle.com", "label": "Welcome to the Jungle", "url": "https://www.welcometothejungle.com/fr/jobs?query={q}",
     "how": "Crée un compte, puis enregistre la recherche en alerte. Start-ups et PME tech surtout."},
    {"domain": "hellowork.com", "label": "HelloWork", "url": "https://www.hellowork.com/fr-fr/emploi/recherche.html?k={q}&l={l}",
     "how": "Crée l’alerte depuis la page des résultats, avec ton adresse email. Beaucoup d’offres en région."},
    {"domain": "apec.fr", "label": "APEC", "url": "https://www.apec.fr/candidat/recherche-emploi.html/emploi?motsCles={q}",
     "how": "Pour les postes cadres. Crée un compte, puis enregistre la recherche en alerte."},
]
ALERT_CHECK_DAYS = 14
CV_MAX = 15 * 1024 * 1024

# ───────────────────────── Premier lancement ─────────────────────────

def _flag_path():
    return get_settings().data_dir / "bienvenue.json"


def is_done() -> bool:
    return _flag_path().exists()


def mark_done() -> None:
    p = _flag_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"termine_le": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")


def profile_is_example(p: Optional[dict] = None) -> bool:
    if p is None:
        try:
            p = R.load_profil_for_edit()
        except Exception:  # noqa: BLE001
            return True
    ident = (p or {}).get("identite") or {}
    return ident.get("nom", "") == "Exemple" or ident.get("email", "").endswith("exemple@mail.fr") or not R.profil_path().exists()


def should_show() -> bool:
    """Ouvert d'office tant que l'assistant n'a pas été terminé ou passé ET que le profil est celui d'exemple."""
    return not is_done() and profile_is_example()


# ───────────────────────── Avancement (« Profil complété à X % ») ─────────────────────────

def _steps_path():
    return get_settings().data_dir / "bienvenue_etapes.json"


def _marks() -> set[str]:
    try:
        return set(json.loads(_steps_path().read_text(encoding="utf-8")).get("etapes") or [])
    except (OSError, ValueError, AttributeError):
        return set()


def mark_step(*names: str) -> None:
    m = _marks() | set(names)
    _steps_path().parent.mkdir(parents=True, exist_ok=True)
    _steps_path().write_text(json.dumps({"etapes": sorted(m)}, ensure_ascii=False), encoding="utf-8")


def progress() -> dict:
    """Les étapes du démarrage (hors « C'est prêt »), chacune faite pour de vrai, pas seulement visitée."""
    from app import mailbox
    from app.config import load_criteres
    from app.llm import configured
    try:
        c = load_criteres() or {}
    except Exception:  # noqa: BLE001
        c = {}
    s = get_settings()
    marks = _marks()
    postes = valeur_ou_exemple(c.get("postes_cibles") or [], _example_criteres().get("postes_cibles") or [],
                               "postes_cibles")[0]
    done = {
        "boite": mailbox.configured(s) or "sans_mail" in marks,
        "connexions": configured(s) or "sans_ia" in marks,
        "recherche": bool(postes),
        "sources": mailbox.configured(s) or bool((c.get("sourcing") or {}).get("entreprises_cibles")),
        "profil": not profile_is_example(),
    }
    done["accueil"] = "accueil" in marks or any(done.values())       # passée dès qu'une étape suivante est faite
    ids = [i for i in STEP_IDS if i != "fin"]
    n = sum(1 for i in ids if done[i])
    labels = dict(STEPS)
    return {"pct": round(100 * n / len(ids)), "done": {i: done[i] for i in ids}, "faites": n, "total": len(ids),
            "restantes": [(i, labels[i]) for i in ids if not done[i]]}


# ───────────────────────── Pages ─────────────────────────

def _templates():
    from app.api.main import templates
    return templates


def _example_criteres() -> dict:
    import yaml
    from app.config import _lire_yaml
    p = get_settings().config_dir / "criteres.example.yaml"
    try:
        return _lire_yaml(p) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _context(step: str, **extra: Any) -> dict:
    from app.api.reglages_web import _features_context
    from app.profile import age, cv_manquants
    from app.config import load_criteres
    try:
        c = load_criteres() or {}
    except Exception:  # noqa: BLE001
        c = {}
    try:
        p = R.load_profil_for_edit()
    except Exception:  # noqa: BLE001
        p = {}
    s = get_settings()
    keys = {"gemini": s.gemini_api_key, "mistral": s.mistral_api_key, "openai": s.openai_api_key,
            "anthropic": s.anthropic_api_key, "ollama": "local"}
    loc = c.get("localisation") or {}
    ex = _example_criteres()
    postes, postes_ph = valeur_ou_exemple(c.get("postes_cibles") or [], ex.get("postes_cibles") or [], "postes_cibles")
    villes, villes_ph = valeur_ou_exemple(loc.get("villes") or [], (ex.get("localisation") or {}).get("villes") or [])
    from app import geo
    rayons = dict(geo.villes_et_rayons(loc))
    rayon_defaut = loc.get("rayon_km", geo.RAYON_DEFAUT_KM)
    example = profile_is_example(p)
    ctx = {
        "steps": STEPS, "step": step, "step_index": STEP_IDS.index(step),
        "features": _features_context(c, p), "providers": PROVIDERS,
        "provider": s.llm_provider if s.llm_provider in PROVIDERS else "gemini",
        "saved_keys": {k: bool(getattr(s, v["key"].lower(), "")) for k, v in PROVIDERS.items()},
        "llm_ok": bool(keys.get(s.llm_provider)), "llm_provider": s.llm_provider,
        "mail_address": s.mail_address, "mail_ok": _mail_ok(), "boite": _boite(), "mail_results": None,
        "c": c, "postes": postes, "postes_ph": postes_ph, "villes": villes, "villes_ph": villes_ph,
        "rayon_defaut": rayon_defaut,
        "villes_rayons": [(v, rayons.get(v, rayon_defaut)) for v in villes],
        "full_remote": loc.get("full_remote_accepte", True),
        "salaire_min": (c.get("salaire") or {}).get("brut_annuel_min", 0),
        "contrats": R.contrats_context(c),
        "p": p, "profil_example": example, "rt": (p.get("reponses_types") or {}) if not example else {},
        "nb_exp": len(p.get("experiences") or []) if not example else 0,
        "nb_real": sum(len(e.get("realisations") or []) for e in (p.get("experiences") or [])) if not example else 0,
        "flash": None, "imported": False,
        "manquants": cv_manquants(p) if not example else cv_manquants({}),
        "age": age((p.get("identite") or {}).get("date_naissance", "")) if not example else None,
        "ident": (p.get("identite") or {}) if not example else {},
        "langues_txt": "\n".join(f"{x.get('langue')} : {x.get('niveau')}".rstrip(" :") for x in (p.get("langues") or []))
                       if not example else "",
        "alert_sites": _alert_sites(c, postes, villes),
        "entreprises_cibles": (c.get("sourcing") or {}).get("entreprises_cibles") or [],
        "vie_actif": F.enabled("vie", c), "vie_pays": ((c.get("sourcing") or {}).get("vie") or {}).get("pays") or [],
        "notify_by_email": bool(s.notify_by_email), "discord_ok": bool(s.discord_webhook_url),
        "telegram_token": bool(s.telegram_bot_token),
        "telegram_ok": bool(s.telegram_bot_token and s.telegram_chat_id),
        "verif": _load_verif(), "verif_days": ALERT_CHECK_DAYS,
        "avancement": progress(),
    }
    ctx.update(extra)
    return ctx


def _alert_sites(c: dict, postes: list, villes: list) -> list[dict]:
    from urllib.parse import quote_plus
    lus = [str(d).lower() for d in ((c.get("alertes_email") or {}).get("expediteurs") or [])]
    q, l = quote_plus(str(postes[0]) if postes else ""), quote_plus(str(villes[0]) if villes else "")
    return [dict(site, url=site["url"].format(q=q, l=l)) for site in ALERT_SITES
            if not lus or any(site["domain"] in d or d in site["domain"] for d in lus)]


def _verif_path():
    return get_settings().data_dir / "alertes_verifiees.json"


def _load_verif() -> Optional[dict]:
    try:
        return json.loads(_verif_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def verify_alerts(imap_factory=None) -> dict:
    """Compte les alertes reçues par site (bouton « Vérifier mes alertes ») et garde le résultat pour l'écran final."""
    from app.agents.alerts import count_alert_emails
    from app.config import load_criteres
    c = load_criteres() or {}
    senders = [str(d) for d in ((c.get("alertes_email") or {}).get("expediteurs") or [])] or [x["domain"] for x in ALERT_SITES]
    counts = count_alert_emails(ALERT_CHECK_DAYS, senders, imap_factory)
    labels = {x["domain"]: x["label"] for x in ALERT_SITES}
    rows = [{"domain": d, "label": next((v for k, v in labels.items() if k in d or d in k), d),
             "inbox": n["inbox"], "spam": n["spam"]} for d, n in counts.items()]
    res = {"quand": datetime.now().isoformat(timespec="minutes"), "rows": rows,
           "sites_ok": sum(1 for r in rows if r["inbox"] + r["spam"]), "spam": sum(r["spam"] for r in rows)}
    _verif_path().parent.mkdir(parents=True, exist_ok=True)
    _verif_path().write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res


def _mail_ok() -> bool:
    from app import mailbox
    return mailbox.configured()


def _boite() -> dict:
    from app.api.reglages_web import _boite_context
    from app.config import MAIL_PRESETS
    b = _boite_context()
    s = get_settings()
    b.update(presets=MAIL_PRESETS, imap_host=s.imap_host, imap_port=s.imap_port, smtp_host=s.smtp_host,
             smtp_port=s.smtp_port, smtp_security=s.smtp_security,
             mot_de_passe=bool(s.mail_password), choix=b["fournisseur"] or _devine(s.mail_address))
    return b


def _devine(adresse: str) -> str:
    d = (adresse or "").rsplit("@", 1)[-1].lower()
    return "gmail" if d in ("gmail.com", "googlemail.com") else \
        "outlook" if d.split(".")[0] in ("outlook", "hotmail", "live", "msn") else ("autre" if d else "gmail")


def _page(request: Request, step: str, status_code: int = 200, **extra: Any):
    return _templates().TemplateResponse(request, "bienvenue.html", _context(step, **extra), status_code=status_code)


def _next(step: str) -> RedirectResponse:
    i = STEP_IDS.index(step)
    return RedirectResponse(f"/bienvenue?etape={STEP_IDS[min(i + 1, len(STEP_IDS) - 1)]}", status_code=303)


@router.get("/bienvenue")
def bienvenue(request: Request, etape: str = "accueil", mail: str = "", mail_erreur: str = ""):
    if etape == "boite" and (mail or mail_erreur):            # retour de la page de connexion Microsoft
        text = mail_erreur[:300] if mail_erreur else (
            "Connexion Microsoft réussie. Clique « Enregistrer et tester » pour vérifier l'envoi et la lecture."
            if mail == "microsoft" else "Boîte Outlook déconnectée.")
        return _page(request, "boite", flash={"tone": "stop" if mail_erreur else "done", "text": text})
    return _page(request, etape if etape in STEP_IDS else "accueil")


SERVEURS = ("IMAP_HOST", "IMAP_PORT", "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY")


@router.post("/bienvenue/boite")
async def save_boite(request: Request):
    """Choix de la boîte mail : Gmail, Outlook / Hotmail ou autre. « Enregistrer et tester » : lecture, envoi d'un
    email à toi-même, relecture. Outlook : connexion Microsoft (OAuth2), pas de mot de passe."""
    from starlette.concurrency import run_in_threadpool

    from app import mailbox
    from app.config import MAIL_PRESETS
    form = await request.form()
    action = str(form.get("action", "tester"))
    if action == "passer":
        mark_step("sans_mail")
        return _next("boite")
    prov = str(form.get("provider", "gmail"))
    if prov not in MAIL_PRESETS:
        prov = "gmail"
    adresse = str(form.get("mail_address", "")).strip()
    pwd = str(form.get("mail_password", ""))
    pwd = pwd.replace(" ", "").strip() if prov == "gmail" else pwd.strip()
    if adresse and ("@" not in adresse or " " in adresse):
        return _page(request, "boite", 400, flash={"tone": "stop", "text": "Adresse email invalide."})
    if not adresse and prov != "outlook":
        return _page(request, "boite", 400, flash={"tone": "stop", "text": "Indique ton adresse email."})
    changes = {"MAIL_PROVIDER": prov}
    if adresse:
        changes["MAIL_ADDRESS"] = adresse
    if pwd and prov != "outlook":
        changes["MAIL_PASSWORD"] = pwd
    present = R.read_env()
    if prov == "autre":
        try:
            changes.update({
                "IMAP_HOST": str(form.get("imap_host", "")).strip(), "SMTP_HOST": str(form.get("smtp_host", "")).strip(),
                "IMAP_PORT": str(R.to_int(form.get("imap_port") or 993, "Port IMAP", 1, 65535)),
                "SMTP_PORT": str(R.to_int(form.get("smtp_port") or 587, "Port SMTP", 1, 65535)),
                "SMTP_SECURITY": "ssl" if form.get("smtp_security") == "ssl" else "starttls"})
        except R.ReglageError as e:
            return _page(request, "boite", 400, flash={"tone": "stop", "text": str(e)})
        if not (changes["IMAP_HOST"] and changes["SMTP_HOST"]):
            return _page(request, "boite", 400, flash={"tone": "stop",
                         "text": "Indique les serveurs de lecture (IMAP) et d'envoi (SMTP) de ta boîte."})
    else:
        # Gmail, Outlook : serveurs du fournisseur ; d'anciens serveurs saisis à la main sont effacés
        changes.update({k: "" for k in SERVEURS if present.get(k)})
        if present.get("IMAP_PORT") or present.get("SMTP_PORT"):
            changes.update({"IMAP_PORT": "993", "SMTP_PORT": "0"})
    try:
        R.update_env(changes)
    except (R.ReglageError, OSError) as e:
        return _page(request, "boite", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    if prov == "outlook" and (action == "microsoft" or not mailbox.configured()):
        return RedirectResponse("/mail/microsoft/connexion?retour=/bienvenue?etape=boite", status_code=303)
    if not mailbox.configured():
        return _page(request, "boite", 400, flash={"tone": "stop", "text": "Enregistré. Il manque encore ton mot de passe."})
    res = await run_in_threadpool(mailbox.tester)
    for r in res:
        if pwd and len(pwd) >= 6:
            r["text"] = r["text"].replace(pwd, "•••")
    return _page(request, "boite", mail_results=res)


@router.post("/bienvenue/fonctionnalites")
async def save_features(request: Request):
    form = await request.form()
    try:
        R.update_criteres(F.form_changes(form))
    except (R.ReglageError, OSError) as e:
        return _page(request, "accueil", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    mark_step("accueil")
    return _next("accueil")


@router.post("/bienvenue/connexions")
async def save_connexions(request: Request):
    from app.api.reglages_web import _test_llm
    form = await request.form()
    sans_ia = form.get("sans_ia") == "1"     # « Continuer sans IA » (confirmé dans la fenêtre)
    prov = str(form.get("provider", "gemini"))
    if prov not in PROVIDERS:
        prov = "gemini"
    cfg = PROVIDERS[prov]
    changes = {} if sans_ia else {"LLM_PROVIDER": prov, "LLM_MODEL_SCORER": cfg["scorer"],
                                  "LLM_MODEL_WRITER": cfg["writer"], "LLM_FALLBACK_MODEL": cfg["fallback"]}
    key = "" if sans_ia else str(form.get("api_key", "")).strip()
    if key:
        changes[cfg["key"]] = key
    elif not sans_ia and not str(getattr(get_settings(), cfg["key"].lower(), "") or ""):
        return _page(request, "connexions", 400, provider=prov,
                     flash={"tone": "stop", "text": f"Colle ta clé {cfg['label']} : aucune n'est encore enregistrée pour ce fournisseur."})
    try:
        if changes:
            R.update_env(changes)
    except (R.ReglageError, OSError) as e:
        return _page(request, "connexions", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    if sans_ia:
        mark_step("sans_ia")
    if sans_ia:
        return _next("connexions")

    results = []
    try:
        results.append({"ok": True, "text": _test_llm()})
    except Exception as e:  # noqa: BLE001 — le message est le résultat du test
        msg = str(e).replace(key, "•••") if key and len(key) >= 6 else str(e)
        results.append({"ok": False, "text": f"IA : {msg[:300]}"})
    return _page(request, "connexions", results=results, tested=True)


@router.post("/bienvenue/recherche")
async def save_recherche(request: Request):
    form = await request.form()
    postes = R.lines(form.get("postes_cibles"))
    from app import geo
    villes, rayons = R.villes_rayons_form(form, int((load_criteres().get("localisation") or {}).get("rayon_km", geo.RAYON_DEFAUT_KM) or 0))
    if not postes:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": "Indique au moins un poste."})
    acceptes = [ct for ct in R._contrats(form) if form.get(f"contrat_{ct}") == "accepte"]
    refuses = [ct for ct in R._contrats(form) if form.get(f"contrat_{ct}") == "refuse"]
    if not acceptes:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": "Accepte au moins un type de contrat."})
    probleme = geo.message_introuvables(villes)
    if probleme:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": probleme})
    try:
        salaire = R.to_int(form.get("salaire_min") or 0, "Salaire minimum", 0, 500000)
        R.update_criteres({
            ("postes_cibles",): postes,
            ("localisation", "villes"): villes,
            ("localisation", "rayons_km"): rayons,
            # La zone se déduit des villes (app/geo.py) ; les lieux en plus s'ajoutent dans Ma recherche
            ("localisation", "zones_acceptees"): [],
            ("localisation", "full_remote_accepte"): R.checked(form, "full_remote"),
            ("salaire", "brut_annuel_min"): salaire,
            ("contrat", "acceptes"): acceptes,
            ("contrat", "refuses"): refuses,
        })
    except (R.ReglageError, OSError) as e:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    # valider l'étape vaut choix explicite, même si l'utilisateur a retapé exactement les postes de l'exemple
    enregistrer_choix_exemple("postes_cibles", "garde")
    enregistrer_choix_exemple("titres_proches", "garde")
    from app.worker.tasks import zone_tick
    zone_tick.delay()          # villes ou rayons changés : les offres sont revues en arrière-plan
    return _next("recherche")


def _enregistrer_sources(form) -> Optional[str]:
    """Partie « sources » du formulaire de l'assistant : notifications (email, Discord), entreprises visées, VIE.
    Renvoie le message d'erreur, ou None si tout est enregistré."""
    discord = str(form.get("discord_webhook_url", "")).strip()
    if discord and not discord.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        return "Adresse de webhook Discord invalide : elle commence par https://discord.com/api/webhooks/"
    env = {"NOTIFY_BY_EMAIL": "true" if R.checked(form, "notify_by_email") else "false"}
    if discord:
        env["DISCORD_WEBHOOK_URL"] = discord
    try:
        R.update_env(env)
        R.update_criteres({
            ("sourcing", "entreprises_cibles"): R.lines(form.get("entreprises_cibles")),
            ("sourcing", "vie", "actif"): R.checked(form, "vie_actif"),
            ("sourcing", "vie", "pays"): R.lines(form.get("vie_pays")),
        })
    except (R.ReglageError, OSError) as e:
        return f"Rien n'a été enregistré. {e}"
    return None


@router.post("/bienvenue/sources")
async def save_sources(request: Request):
    """Entreprises visées et notifications (la boîte mail se choisit à l'étape « Ta boîte mail »)."""
    form = await request.form()
    erreur = _enregistrer_sources(form)
    if erreur:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": erreur})
    # Un jeton Telegram est collé mais aucune conversation n'est encore détectée : on enregistre le jeton
    # et on tente la détection ; si elle échoue, on continue quand même (la détection reste possible dans Réglages).
    jeton = str(form.get("telegram_bot_token", "")).strip()
    if jeton and not get_settings().telegram_chat_id:
        from app.notify import CanalError, detecter_chat_id
        try:
            R.update_env({"TELEGRAM_BOT_TOKEN": jeton})
            chat_id, _nom = detecter_chat_id(jeton)
            R.update_env({"TELEGRAM_CHAT_ID": chat_id})
        except CanalError as e:
            log.info("Détection Telegram non faite maintenant : %s", e)
        except (R.ReglageError, OSError) as e:
            return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    return _next("sources")


@router.post("/bienvenue/telegram/detecter")
async def detecter_telegram(request: Request):
    """« Détecter » (étape sources) : enregistre d'abord le formulaire, puis retrouve la conversation Telegram.
    Ré-affiche l'étape sources (ne passe pas à l'étape suivante)."""
    from app.notify import CanalError, detecter_chat_id
    form = await request.form()
    erreur = _enregistrer_sources(form)
    if erreur:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": erreur})
    jeton = str(form.get("telegram_bot_token", "")).strip() or get_settings().telegram_bot_token
    if not jeton:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": "Colle d'abord le jeton de ton bot"})
    try:
        R.update_env({"TELEGRAM_BOT_TOKEN": jeton})
    except (R.ReglageError, OSError) as e:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    try:
        chat_id, nom = detecter_chat_id(jeton)
    except CanalError as e:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": str(e)})
    try:
        R.update_env({"TELEGRAM_CHAT_ID": chat_id})
    except (R.ReglageError, OSError) as e:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    return _page(request, "sources", flash={"tone": "done",
                 "text": f"Telegram branché : conversation avec {nom}. Clique « Envoyer un test » pour vérifier."})


@router.post("/bienvenue/tester/{canal}")
async def tester_canal(request: Request, canal: str):
    """« Envoyer un test » sur un canal (étape sources) : enregistre le formulaire, envoie, ré-affiche l'étape."""
    from app.api.reglages_web import masquer_secrets
    from app.mailbox import MailError
    from app.notify import CanalError, NOMS, envoyer
    if canal not in ("discord", "telegram", "email"):
        return _page(request, "sources", 404)
    form = await request.form()
    erreur = _enregistrer_sources(form)
    if erreur:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": erreur})
    text = f"Test JobHunter : si tu lis ceci, les notifications {canal} fonctionnent."
    try:
        envoyer(canal, text)
    except (httpx.HTTPError, CanalError, MailError) as e:
        return _page(request, "sources", 400,
                     flash={"tone": "stop", "text": f"Échec du test : {masquer_secrets(str(e))[:400]}"})
    return _page(request, "sources", flash={"tone": "done", "text": f"Notification de test envoyée sur {NOMS[canal]}."})


@router.post("/bienvenue/alertes/verifier")
async def verifier_alertes(request: Request):
    """« Vérifier mes alertes » : compte les alertes reçues dans ta boîte, site par site."""
    try:
        from starlette.concurrency import run_in_threadpool
        res = await run_in_threadpool(verify_alerts)
    except Exception as e:  # noqa: BLE001 — boîte absente, refusée ou injoignable : message lisible
        return _page(request, "sources", flash={"tone": "stop", "text": f"Vérification impossible : {str(e)[:300]}"})
    return _page(request, "sources", verif=res, verif_fresh=True)


@router.post("/bienvenue/cv")
async def import_cv(request: Request, fichier: Optional[UploadFile] = File(None), texte: str = Form("")):
    from starlette.concurrency import run_in_threadpool

    from app import cv_import
    from app.llm import LLMError
    try:
        text = texte.strip()
        if fichier is not None and fichier.filename:
            data = await fichier.read(CV_MAX + 1)
            if len(data) > CV_MAX:
                raise ValueError("CV trop lourd (15 Mo maximum).")
            text = await run_in_threadpool(cv_import.text_from_upload, fichier.filename, data)
        if not text:
            raise ValueError("Dépose ton CV en PDF ou colle son texte.")
        extrait = await run_in_threadpool(cv_import.extract, text)
        previous = R.load_profil_for_edit()
        R.save_profil(cv_import.to_profile(extrait, previous, keep_previous_extras=not profile_is_example(previous)))
    except LLMError as e:
        return _page(request, "profil", 502, flash={"tone": "stop", "text": f"L'IA n'a pas réussi à lire ton CV ({str(e)[:200]}). "
                                                     "Vérifie l'étape « Ton IA » ou remplis ton profil à la main."})
    except (ValueError, R.ReglageError, OSError) as e:
        return _page(request, "profil", 400, flash={"tone": "stop", "text": str(e)})
    return _page(request, "profil", imported=True)


def parse_langues(text: str) -> list[dict]:
    """« Anglais : B2 », « Espagnol - notions », « Allemand (A2) », « Français » -> [{"langue", "niveau"}]."""
    import re
    out = []
    for line in R.lines(text):
        m = re.match(r"^\s*([^:(\-–]+?)\s*(?:[:\-–]\s*(.+)|\((.+)\))?\s*$", line)
        if m:
            out.append({"langue": m.group(1).strip(), "niveau": (m.group(2) or m.group(3) or "").strip()})
    return out


@router.post("/bienvenue/identite")
async def save_identite(request: Request):
    """Qui tu es : tout ce qui figure en haut d'un CV. Crée le profil s'il n'existe pas encore."""
    from app.cv_import import DEFAULT_PREFS
    from app.profile import age
    form = await request.form()
    f = lambda k: str(form.get(k, "")).strip()  # noqa: E731
    try:
        if not f("prenom") or not f("nom"):
            raise R.ReglageError("Prénom et nom sont obligatoires.")
        if "@" not in f("email"):
            raise R.ReglageError("Indique une adresse email valide : c'est celle qui figurera sur tes CV.")
        if not f("titre"):
            raise R.ReglageError("Indique le titre de ton CV (le métier que tu vises).")
        naissance = f("date_naissance")
        if naissance and age(naissance) is None:
            raise R.ReglageError("Date de naissance illisible ou improbable.")
        p = R.load_profil_for_edit()
        if profile_is_example(p):     # premier remplissage : profil vierge, rien de l'exemple n'est gardé
            p = {"valide": False, "titre": "", "resume": "", "experiences": [], "formations": [],
                 "competences": {"hard": [], "outils": [], "soft": []}, "langues": [], "certifications": [],
                 "preferences_redaction": dict(DEFAULT_PREFS), "reponses_types": {}}
        ident = dict(p.get("identite") or {})
        for k in ("prenom", "nom", "email", "telephone", "ville", "linkedin", "portfolio"):
            ident[k] = f(k)
        ident["date_naissance"] = naissance
        ident["afficher_age"] = R.checked(form, "afficher_age")
        p["identite"] = ident
        p["titre"] = f("titre")
        p["langues"] = parse_langues(form.get("langues"))
        p["centres_interet"] = R.lines(form.get("centres_interet"))
        rt = dict(p.get("reponses_types") or {})
        rt["permis_b"] = {"oui": True, "non": False}.get(f("permis_b"))
        p["reponses_types"] = rt
        R.save_profil(p)
    except (R.ReglageError, OSError) as e:
        return _page(request, "profil", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    return _page(request, "profil", flash={"tone": "done", "text": "Tes informations sont enregistrées."})


@router.post("/bienvenue/reponses")
async def save_reponses(request: Request):
    """Réponses factuelles des formulaires (prétentions, disponibilité…) : jamais devinées par l'IA."""
    form = await request.form()
    p = R.load_profil_for_edit()
    if profile_is_example(p):
        return _page(request, "profil", 400, flash={"tone": "stop", "text": "Importe d'abord ton CV (ou remplis ton profil dans Réglages)."})
    rt = dict(p.get("reponses_types") or {})
    try:
        for k in ("pretentions_min", "pretentions_max"):
            v = str(form.get(k, "")).strip()
            rt[k] = R.to_int(v, "Prétentions", 0, 500000) if v else None
        for k in ("disponibilite", "preavis", "teletravail_souhaite", "mobilite"):
            v = str(form.get(k, "")).strip()
            rt[k] = v or None
        if "permis_b" in form:
            rt["permis_b"] = {"oui": True, "non": False}.get(str(form.get("permis_b", "")))
        rt["autorisation_travail_france"] = {"oui": True, "non": False}.get(str(form.get("autorisation", "")))
        p["reponses_types"] = rt
        R.save_profil(p)
    except (R.ReglageError, OSError) as e:
        return _page(request, "profil", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    return _next("profil")


@router.post("/bienvenue/terminer")
async def terminer(request: Request):
    form = await request.form()
    mark_done()
    if form.get("lancer"):
        try:
            from app.worker.tasks import source_all
            source_all.delay()
        except Exception as e:  # noqa: BLE001 — la recherche reste lançable depuis Réglages → Sources
            log.warning("Recherche non lancée : %s", e)
    vers = urls.page_interne(str(form.get("vers") or ""), "/")
    return RedirectResponse(vers, status_code=303)
