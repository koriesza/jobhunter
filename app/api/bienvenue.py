"""Assistant de démarrage (/bienvenue) : s'ouvre seul au premier lancement, puis reste dans le menu.

Cinq étapes, chacune enregistre aussitôt (on peut s'arrêter et revenir) :
fonctionnalités → IA et Gmail → ce que tu cherches → ton profil → c'est prêt.
L'étape profil demande tout ce qu'il faut pour un CV : qui tu es (nom, prénom, date de naissance, contact,
titre, langues, centres d'intérêt, permis), puis le parcours (import du CV ou description libre), avec la
liste de ce qui manque encore.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import RedirectResponse
from starlette.requests import Request

from app import features as F
from app import reglages as R
from app.config import get_settings

log = logging.getLogger(__name__)
router = APIRouter()

STEPS = [("accueil", "Bienvenue"), ("connexions", "Ton IA"), ("recherche", "Ce que tu cherches"),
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
     "how": "Active l’alerte emploi proposée avec les résultats, avec ton adresse Gmail."},
    {"domain": "welcometothejungle.com", "label": "Welcome to the Jungle", "url": "https://www.welcometothejungle.com/fr/jobs?query={q}",
     "how": "Crée un compte, puis enregistre la recherche en alerte. Start-ups et PME tech surtout."},
    {"domain": "hellowork.com", "label": "HelloWork", "url": "https://www.hellowork.com/fr-fr/emploi/recherche.html?k={q}&l={l}",
     "how": "Crée l’alerte depuis la page des résultats, avec ton adresse Gmail. Beaucoup d’offres en région."},
    {"domain": "apec.fr", "label": "APEC", "url": "https://www.apec.fr/candidat/recherche-emploi.html/emploi?motsCles={q}",
     "how": "Pour les postes cadres. Crée un compte, puis enregistre la recherche en alerte."},
]
ALERT_CHECK_DAYS = 14

REMOTE_WORDS = ["remote", "télétravail", "teletravail", "Anywhere in France", "partout en France", "toute la France"]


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
    """Les 5 étapes du démarrage (hors « C'est prêt »), chacune faite pour de vrai, pas seulement visitée."""
    from app.config import load_criteres
    from app.llm import configured
    try:
        c = load_criteres() or {}
    except Exception:  # noqa: BLE001
        c = {}
    s = get_settings()
    marks = _marks()
    postes = _own(c.get("postes_cibles") or [], _example_criteres().get("postes_cibles") or [])
    done = {
        "connexions": configured(s) or "sans_ia" in marks,
        "recherche": bool(postes),
        "sources": bool(s.gmail_address and s.gmail_app_password)
                   or bool((c.get("sourcing") or {}).get("entreprises_cibles")),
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
    p = get_settings().config_dir / "criteres.example.yaml"
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _own(values: list, example_values: list) -> list:
    """Valeurs encore identiques au fichier d'exemple = pas encore choisies : champ vide, exemple en grisé."""
    return [] if values and example_values and list(values) == list(example_values) else list(values)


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
    postes = _own(c.get("postes_cibles") or [], ex.get("postes_cibles") or [])
    villes = _own(loc.get("villes") or [], (ex.get("localisation") or {}).get("villes") or [])
    example = profile_is_example(p)
    ctx = {
        "steps": STEPS, "step": step, "step_index": STEP_IDS.index(step),
        "features": _features_context(c, p), "providers": PROVIDERS,
        "provider": s.llm_provider if s.llm_provider in PROVIDERS else "gemini",
        "saved_keys": {k: bool(getattr(s, v["key"].lower(), "")) for k, v in PROVIDERS.items()},
        "llm_ok": bool(keys.get(s.llm_provider)), "llm_provider": s.llm_provider,
        "gmail_address": s.gmail_address, "gmail_ok": bool(s.gmail_address and s.gmail_app_password),
        "c": c, "postes": postes, "villes": villes,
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
        "notify_by_email": bool(s.notify_by_email), "discord_ok": bool(s.discord_webhook_url),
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


def _page(request: Request, step: str, status_code: int = 200, **extra: Any):
    return _templates().TemplateResponse(request, "bienvenue.html", _context(step, **extra), status_code=status_code)


def _next(step: str) -> RedirectResponse:
    i = STEP_IDS.index(step)
    return RedirectResponse(f"/bienvenue?etape={STEP_IDS[min(i + 1, len(STEP_IDS) - 1)]}", status_code=303)


@router.get("/bienvenue")
def bienvenue(request: Request, etape: str = "accueil"):
    return _page(request, etape if etape in STEP_IDS else "accueil")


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
    from app.api.reglages_web import _test_gmail, _test_llm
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
    gmail = str(form.get("gmail_address", "")).strip()
    pwd = str(form.get("gmail_app_password", "")).replace(" ", "").strip()
    if gmail:
        if "@" not in gmail:
            return _page(request, "connexions", 400, flash={"tone": "stop", "text": "Adresse Gmail invalide."})
        changes["GMAIL_ADDRESS"] = gmail
    if pwd:
        changes["GMAIL_APP_PASSWORD"] = pwd
    try:
        if changes:
            R.update_env(changes)
    except (R.ReglageError, OSError) as e:
        return _page(request, "connexions", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    if sans_ia:
        mark_step("sans_ia")
    if sans_ia and not (gmail or pwd):
        return _next("connexions")

    results = []
    if sans_ia:
        results.append({"ok": True, "text": "Sans IA pour l'instant : tu pourras en brancher une dans Réglages → Connexions."})
    for label, fn, wanted in (("IA", _test_llm, not sans_ia), ("Gmail", _test_gmail, bool(gmail or pwd))):
        if not wanted:
            continue
        try:
            results.append({"ok": True, "text": fn()})
        except Exception as e:  # noqa: BLE001 — le message est le résultat du test
            msg = str(e)
            for secret in (key, pwd):
                if secret and len(secret) >= 6:
                    msg = msg.replace(secret, "•••")
            results.append({"ok": False, "text": f"{label} : {msg[:300]}"})
    return _page(request, "connexions", results=results, tested=True)


@router.post("/bienvenue/recherche")
async def save_recherche(request: Request):
    form = await request.form()
    postes = R.lines(form.get("postes_cibles"))
    villes = R.lines(form.get("villes"))
    if not postes:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": "Indique au moins un poste."})
    acceptes = [ct for ct in R._contrats(form) if form.get(f"contrat_{ct}") == "accepte"]
    refuses = [ct for ct in R._contrats(form) if form.get(f"contrat_{ct}") == "refuse"]
    if not acceptes:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": "Accepte au moins un type de contrat."})
    try:
        salaire = R.to_int(form.get("salaire_min") or 0, "Salaire minimum", 0, 500000)
        R.update_criteres({
            ("postes_cibles",): postes,
            ("localisation", "villes"): villes,
            # Filtre sans IA : tes villes + les mots du télétravail (le reste s'affine dans Ma recherche)
            ("localisation", "zones_acceptees"): villes + REMOTE_WORDS,
            ("localisation", "full_remote_accepte"): R.checked(form, "full_remote"),
            ("salaire", "brut_annuel_min"): salaire,
            ("contrat", "acceptes"): acceptes,
            ("contrat", "refuses"): refuses,
        })
    except (R.ReglageError, OSError) as e:
        return _page(request, "recherche", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    return _next("recherche")


@router.post("/bienvenue/sources")
async def save_sources(request: Request):
    """Gmail, entreprises visées et notifications. Le mot de passe Gmail est testé dès qu'il change."""
    from app.api.reglages_web import _test_gmail
    form = await request.form()
    gmail = str(form.get("gmail_address", "")).strip()
    pwd = str(form.get("gmail_app_password", "")).replace(" ", "").strip()
    discord = str(form.get("discord_webhook_url", "")).strip()
    if gmail and ("@" not in gmail or " " in gmail):
        return _page(request, "sources", 400, flash={"tone": "stop", "text": "Adresse Gmail invalide."})
    if discord and not discord.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        return _page(request, "sources", 400, flash={"tone": "stop",
                     "text": "Adresse de webhook Discord invalide : elle commence par https://discord.com/api/webhooks/"})
    env = {"NOTIFY_BY_EMAIL": "true" if R.checked(form, "notify_by_email") else "false"}
    if gmail:
        env["GMAIL_ADDRESS"] = gmail
    if pwd:
        env["GMAIL_APP_PASSWORD"] = pwd
    if discord:
        env["DISCORD_WEBHOOK_URL"] = discord
    try:
        R.update_env(env)
        R.update_criteres({("sourcing", "entreprises_cibles"): R.lines(form.get("entreprises_cibles"))})
    except (R.ReglageError, OSError) as e:
        return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    s = get_settings()
    if (gmail or pwd) and s.gmail_address and s.gmail_app_password:
        try:
            _test_gmail()
        except Exception as e:  # noqa: BLE001 — le message est le résultat du test
            msg = str(e).replace(pwd, "•••") if pwd and len(pwd) >= 6 else str(e)
            return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Enregistré, mais {msg[:300]}"})
    elif (gmail or pwd):
        return _page(request, "sources", 400, flash={"tone": "stop",
                     "text": "Enregistré. Il manque encore " + ("le mot de passe d'application." if gmail else "l'adresse Gmail.")})
    return _next("sources")


@router.post("/bienvenue/alertes/verifier")
async def verifier_alertes(request: Request):
    """« Vérifier mes alertes » : enregistre d'abord l'adresse et le mot de passe Gmail tapés, puis compte les alertes."""
    form = await request.form()
    env = {}
    gmail = str(form.get("gmail_address", "")).strip()
    pwd = str(form.get("gmail_app_password", "")).replace(" ", "").strip()
    if gmail and "@" in gmail and " " not in gmail:
        env["GMAIL_ADDRESS"] = gmail
    if pwd:
        env["GMAIL_APP_PASSWORD"] = pwd
    if env:
        try:
            R.update_env(env)
        except (R.ReglageError, OSError) as e:
            return _page(request, "sources", 400, flash={"tone": "stop", "text": f"Rien n'a été enregistré. {e}"})
    try:
        from starlette.concurrency import run_in_threadpool
        res = await run_in_threadpool(verify_alerts)
    except Exception as e:  # noqa: BLE001 — Gmail absent, refusé ou injoignable : message lisible
        msg = str(e).replace(pwd, "•••") if pwd and len(pwd) >= 6 else str(e)
        return _page(request, "sources", flash={"tone": "stop", "text": f"Vérification impossible : {msg[:300]}"})
    return _page(request, "sources", verif=res, verif_fresh=True)


@router.post("/bienvenue/cv")
async def import_cv(request: Request, fichier: Optional[UploadFile] = File(None), texte: str = Form("")):
    from app import cv_import
    from app.llm import LLMError
    try:
        text = texte.strip()
        if fichier is not None and fichier.filename:
            text = cv_import.text_from_upload(fichier.filename, await fichier.read())
        if not text:
            raise ValueError("Dépose ton CV en PDF ou colle son texte.")
        extrait = cv_import.extract(text)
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
    vers = str(form.get("vers") or "/")
    if not vers.startswith("/") or vers.startswith("//"):      # jamais de redirection vers un autre site
        vers = "/"
    return RedirectResponse(vers, status_code=303)
