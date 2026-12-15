"""Dashboard de validation (FastAPI + Jinja2, sans JS obligatoire)."""
from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, selectinload
from starlette.requests import Request

from app import avancement
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.models import Application, Offer, OfferStatus, Score, StatusHistory

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app import config
    from app.migration import migrer_criteres, migrer_env
    from app.worker import runtime
    init_db()
    try:
        migrer_env(config.ENV_PATH)    # GMAIL_* -> MAIL_* (2.6) : sans effet une fois fait
    except Exception as e:  # noqa: BLE001 — jamais bloquant : les anciens noms restent lus (app/config.py)
        log.warning("Migration du .env non faite : %s", e)
    migrer_criteres()          # zones déduites des villes (2.6) : sans effet une fois fait
    runtime.start(workers=max(1, min(16, get_settings().taches_paralleles)))  # tâches de fond et planning, dans ce même programme
    from app.worker.tasks import zone_tick
    zone_tick.delay()          # offres revues si la zone a changé depuis le dernier lancement
    yield
    runtime.stop()


app = FastAPI(title="JobHunter", lifespan=lifespan)

_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _same_http_host(url: str, host: str) -> bool:
    try:
        p = urlsplit(url.strip())
        target = urlsplit(f"http://{host}")
        p_port = 80 if p.port is None else p.port
        t_port = 80 if target.port is None else target.port
    except ValueError:
        return False
    if (
        p.scheme != "http"
        or not p.hostname
        or not target.hostname
        or target.path
        or target.query
        or target.fragment
        or p.username is not None
        or p.password is not None
    ):
        return False
    canon = lambda h: "127.0.0.1" if h == "localhost" else h  # noqa: E731
    return canon(p.hostname) == canon(target.hostname) and p_port == t_port


def origin_allowed(headers, host: str) -> bool:
    """Autorise une requête mutante seulement si elle vient de l'application (ou d'un client hors navigateur)."""
    h = {k.lower(): v for k, v in headers.items()}
    if (sfs := h.get("sec-fetch-site")) is not None:
        return sfs.strip().lower() in ("same-origin", "none")
    if (origin := h.get("origin")) is not None:
        return _same_http_host(origin, host)
    if (referer := h.get("referer")) is not None:
        return _same_http_host(referer, host)
    return True


@app.middleware("http")
async def _csrf_guard(request: Request, call_next):
    if request.method.upper() in _MUTATING_METHODS and not origin_allowed(request.headers, request.url.netloc):
        return PlainTextResponse("Demande refusée", status_code=403)
    return await call_next(request)


@app.exception_handler(ValueError)
async def _transition_refusee(request: Request, exc: ValueError):
    """Une action impossible dans l'état actuel (ex. « Transition interdite ») : message lisible au lieu d'une erreur 500."""
    from fastapi.responses import HTMLResponse
    import html
    return HTMLResponse(
        f"<p style='font-family:sans-serif'>Action impossible : {html.escape(str(exc))}</p>"
        "<p style='font-family:sans-serif'><a href='/'>Retour au tableau de bord</a></p>", status_code=409)


@app.exception_handler(OperationalError)
async def _base_occupee(request: Request, exc: OperationalError):
    """SQLite verrouillée par une tâche de fond au-delà du délai d'attente : on le dit, au lieu d'une erreur 500.
    Rien n'a été enregistré pour cette action : il suffit de la refaire."""
    from fastapi.responses import HTMLResponse
    import html
    if "locked" not in str(exc).lower():
        log.error("Erreur base de données : %s", exc)
        msg = "Erreur de la base de données (détails dans data/jobhunter.log)."
    else:
        log.warning("Base occupée pendant %s %s : action non enregistrée", request.method, request.url.path)
        msg = ("La base est occupée par une tâche de fond (recherche d'offres…). "
               "Ton action n'a pas été enregistrée : refais-la dans quelques secondes.")
    back = request.headers.get("referer") or "/"
    return HTMLResponse(
        f"<p style='font-family:sans-serif'>{html.escape(msg)}</p>"
        f"<p style='font-family:sans-serif'><a href='{html.escape(back)}'>Revenir à la page</a></p>", status_code=503)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def send_stalled(a) -> bool:
    """Offre approuvée depuis plus de 5 min sans résultat d'envoi : l'envoi n'est jamais parti."""
    if a is None or a.send_log or a.send_started_at or a.approved_at is None:
        return False
    at = a.approved_at if a.approved_at.tzinfo else a.approved_at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - at).total_seconds() > 300


templates.env.globals["send_stalled"] = send_stalled


# ───────────────────────── Agent 4 lancé depuis la fiche (au lieu de agent4_offres_approuvees.bat) ─────────────────────────

_FILL_PROCS: dict = {}     # offre (ou CAPTCHA_KEY) -> processus Agent 4 en cours (Chromium visible)
CAPTCHA_KEY = "captcha"


def filling(offer_id) -> bool:
    """Un Chromium de remplissage est ouvert pour cette offre (ou pour la session CAPTCHA)."""
    p = _FILL_PROCS.get(offer_id)
    return p is not None and p.poll() is None


def filling_other(offer_id) -> bool:
    """Un remplissage est déjà ouvert pour une AUTRE offre : le profil Chromium ne s'ouvre qu'une fois à la fois."""
    return any(filling(o) for o in list(_FILL_PROCS) if o != offer_id)


def _launch_agent4(key, args: list[str]) -> None:
    """Lance l'Agent 4 en sous-processus sans console, journalisé dans data/agent4.log."""
    import os
    import subprocess
    import sys
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")          # pythonw n'a pas de sortie : le journal resterait vide
    root = Path(__file__).resolve().parents[2]
    journal = open(get_settings().data_dir / "agent4.log", "ab")    # noqa: SIM115 (gardé ouvert par le processus)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        _FILL_PROCS[key] = subprocess.Popen(
            [str(exe), "-m", "app.agents.executor", *args], cwd=str(root), env=env,
            stdout=journal, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        journal.close()                                 # le processus a sa propre copie


def launch_fill(offer_id: int) -> bool:
    """Lance l'Agent 4 pour UNE offre, comme le .bat mais sans console : Chromium s'ouvre, remplit le formulaire
    et attend que tu cliques « Envoyer » (ou « Confirmer l'envoi » sur la fiche). False s'il tourne déjà."""
    if filling(offer_id) or filling_other(offer_id):
        return False
    _launch_agent4(offer_id, ["--offer-id", str(offer_id)])
    return True


def launch_captcha_batch() -> bool:
    """Lance la session CAPTCHA en rafale (toutes les candidatures bloquées par un CAPTCHA).
    False si un Chromium de remplissage est déjà ouvert."""
    if filling(CAPTCHA_KEY) or any(filling(k) for k in list(_FILL_PROCS)):
        return False
    _launch_agent4(CAPTCHA_KEY, ["--captcha-batch"])
    return True


def stop_captcha_batch() -> bool:
    """Arrête la session CAPTCHA en cours si elle tourne."""
    if filling(CAPTCHA_KEY):
        _FILL_PROCS[CAPTCHA_KEY].terminate()
        return True
    return False


templates.env.globals["filling"] = filling
templates.env.globals["filling_other"] = filling_other


def _is_partial(description: Optional[str]) -> bool:
    from app.agents.dedup import is_partial
    return is_partial(description)


templates.env.globals["is_partial"] = _is_partial


def _deadline_label(o: Offer) -> Optional[str]:
    """« limite le 15/12 » pour une offre encore à traiter, « date limite dépassée » si elle est passée."""
    from app import suivi
    if not o.deadline or o.status not in (OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.DRAFT_READY,
                                          OfferStatus.APPROVED, OfferStatus.REJECTED):
        return None
    if suivi.deadline_passed(o):
        return "date limite dépassée"
    from zoneinfo import ZoneInfo
    d = suivi._aware(o.deadline).astimezone(ZoneInfo("Europe/Paris"))
    return f"limite le {d:%d/%m}"


templates.env.globals["deadline_label"] = _deadline_label


def _iso_dt(value) -> Optional[datetime]:
    """Date ISO gardée en texte dans une colonne JSON (suivi_vie…) -> datetime pour ui.when."""
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


templates.env.globals["iso_dt"] = _iso_dt


def _linkedin_links(o: Offer) -> list:
    from app.agents.contacts import linkedin_links
    return linkedin_links(o)


templates.env.globals["linkedin_links"] = _linkedin_links


def _monid_ready() -> bool:
    return bool((get_settings().monid_api_key or "").strip())


templates.env.globals["monid_ready"] = _monid_ready


def _transparency_ps(o: Offer) -> str:
    from app.agents.contacts import transparency_ps
    return transparency_ps(o, o.application.langue if o.application else "fr")


templates.env.globals["transparency_ps"] = _transparency_ps


def _email_search_stale(p) -> bool:
    from app.agents.contacts import email_search_stale
    return email_search_stale(p)


templates.env.globals["email_search_stale"] = _email_search_stale


def _last_reply(o: Offer):
    """Dernière réponse de l'employeur reconnue dans ta boîte mail (hors rebonds et messages ignorés)."""
    msgs = [m for m in (o.messages or []) if m.category not in ("ignore", "rebond")]
    return msgs[-1] if msgs else None


templates.env.globals["last_reply"] = _last_reply


def _waiting_for_address(o: Offer) -> bool:
    from app.agents.spontaneous import waiting_for_address
    return waiting_for_address(o)


templates.env.globals["waiting_for_address"] = _waiting_for_address


def _score_explain(o):
    from app.agents.scorer import explain
    try:
        return explain(o.score)
    except Exception:  # noqa: BLE001 — l'explication est un bonus d'affichage
        return None


templates.env.globals["score_explain"] = _score_explain
REPLY_LABELS = {"accuse_reception": "accusé de réception", "refus": "refus", "entretien": "entretien proposé",
                "test": "test ou étude de cas", "offre": "proposition d'embauche", "autre": "réponse à lire",
                "rebond": "adresse invalide (rebond)", "ignore": "sans rapport"}
templates.env.globals["REPLY_LABELS"] = REPLY_LABELS
from app import features as _features  # noqa: E402
templates.env.globals["feature"] = _features.enabled


def _notif_non_lues() -> int:
    from app import notifications
    return notifications.non_lues()


templates.env.globals["notif_non_lues"] = _notif_non_lues     # pastille de l'onglet Notifications


def _messagerie_non_lus() -> int:
    from app import messagerie
    try:
        with SessionLocal() as s:
            return messagerie.non_lus(s)
    except Exception:  # noqa: BLE001 — base pas encore créée (premier lancement) : pas de pastille
        return 0


templates.env.globals["messagerie_non_lus"] = _messagerie_non_lus   # fils avec une réponse pas encore ouverte


def _maj_info():
    from app import maj
    try:
        return maj.info()
    except Exception:   # le bandeau de mise à jour ne doit jamais casser une page
        return None


templates.env.globals["maj_info"] = _maj_info


def _llm_configured() -> bool:
    from app.llm import configured
    return configured()


templates.env.globals["llm_configured"] = _llm_configured


def _demarrage():
    from app.api.bienvenue import progress
    try:
        return progress()
    except Exception:   # le bandeau d'avancement ne doit jamais casser une page
        return None


templates.env.globals["demarrage"] = _demarrage


def _moi() -> dict:
    """Pour le menu du profil en haut à droite : prénom, initiales, photo."""
    from app.api.bienvenue import profile_is_example
    from app.api.reglages_web import photo_path
    ident = {}
    try:
        from app import reglages as R
        p = R.load_profil_for_edit()
        if not profile_is_example(p):
            ident = p.get("identite") or {}
    except Exception:   # profil illisible : le menu reste utilisable
        pass
    prenom, nom = str(ident.get("prenom") or "").strip(), str(ident.get("nom") or "").strip()
    ph = photo_path()
    return {"prenom": prenom, "nom": f"{prenom} {nom}".strip(), "initiales": (prenom[:1] + nom[:1]).upper(),
            "photo": int(ph.stat().st_mtime) if ph.exists() else None}


templates.env.globals["moi"] = _moi

from app import theme as _theme
templates.env.globals["theme"] = _theme.actuel      # thème d'affichage (Réglages → Thème)
templates.env.globals["mode"] = _theme.mode_actuel   # mode clair / sombre (Réglages → Thème)
A_COMPLETER = "A_COMPLETER"          # pseudo-statut du filtre : rejetée sur un extrait, en attente du texte complet
A_COMPLETER_JOURS = 30
_DASHBOARD_LOAD = (selectinload(Offer.score), selectinload(Offer.application), selectinload(Offer.messages))


def _a_completer(s: Session) -> list[Offer]:
    """Offres d'alerte partielles mises de côté « à compléter » par le Scorer (récentes uniquement)."""
    from app.agents.scorer import A_COMPLETER_TAG, is_a_completer
    since = datetime.now(timezone.utc) - timedelta(days=A_COMPLETER_JOURS)
    has_tag = Offer.history.any(and_(
        StatusHistory.to_status == OfferStatus.REJECTED,
        StatusHistory.note.contains(A_COMPLETER_TAG, autoescape=True),
    ))
    rejected = s.scalars(
        select(Offer).join(Score).where(
            Offer.status == OfferStatus.REJECTED, Offer.scraped_at >= since, has_tag,
        ).options(*_DASHBOARD_LOAD, selectinload(Offer.history)).order_by(Offer.id)
    ).all()
    return [o for o in rejected if is_a_completer(o)]

from app.api.reglages_web import router as reglages_router  # noqa: E402  (onglet Réglages)
app.include_router(reglages_router)
from app.api.bienvenue import router as bienvenue_router, should_show as _bienvenue_a_montrer  # noqa: E402
app.include_router(bienvenue_router)
from app.api.mail_web import router as mail_router  # noqa: E402  (connexion Microsoft pour Outlook)
app.include_router(mail_router)
from app.api.notifications_web import router as notifications_router  # noqa: E402  (onglet Notifications)
app.include_router(notifications_router)
from app.api.messagerie_web import router as messagerie_router  # noqa: E402  (onglet Messagerie)
app.include_router(messagerie_router)
from app.api.spontanees_web import router as spontanees_router  # noqa: E402  (onglet Candidatures spontanées)
app.include_router(spontanees_router)
from app.api.statistiques_web import router as statistiques_router  # noqa: E402  (onglet Statistiques)
app.include_router(statistiques_router)
from app.api.competences_web import router as competences_router  # noqa: E402  (onglet Compétences)
app.include_router(competences_router)
ORDER = [OfferStatus.APPROVED, OfferStatus.DRAFT_READY, OfferStatus.SCORED, OfferStatus.SCRAPED,
         OfferStatus.APPLIED, OfferStatus.REJECTED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED]
# « À traiter » : tout ce qui demande encore une action (de toi ou d'un agent)
ACTIVE = [OfferStatus.APPROVED, OfferStatus.DRAFT_READY, OfferStatus.SCORED, OfferStatus.SCRAPED, OfferStatus.INTERVIEW]
SENT = [OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED]
RELANCE_JOURS = 7    # défaut ; réglable dans criteres.yaml → relances.delai_jours


def relance_jours() -> int:
    """Une candidature sans réponse depuis ce délai est « à relancer » (relance automatique ou à faire toi-même)."""
    try:
        from app.config import load_criteres
        return int(((load_criteres() or {}).get("relances") or {}).get("delai_jours", RELANCE_JOURS))
    except Exception:  # noqa: BLE001 — fichier illisible : valeur par défaut
        return RELANCE_JOURS


def _priority(o: Offer) -> int:
    """Ordre de la liste : d'abord ce qui t'attend, puis ce qui avance tout seul."""
    from app import suivi
    a = o.application
    if o.status == OfferStatus.APPROVED and a and a.filled_at and not a.submit_decision:
        return 0                                   # un navigateur attend ton clic
    if o.status in (OfferStatus.DRAFT_READY, OfferStatus.SCORED, OfferStatus.APPROVED) and suivi.deadline_soon(o):
        return 0                                   # date limite dans moins de 3 jours
    return {OfferStatus.DRAFT_READY: 1, OfferStatus.INTERVIEW: 2, OfferStatus.APPROVED: 3,
            OfferStatus.SCORED: 4, OfferStatus.SCRAPED: 5}.get(o.status, 6)


def _parse_local(value: str, tz_offset: str) -> Optional[datetime]:
    """Champ datetime-local (heure de ton navigateur) -> datetime UTC.
    tz_offset = Date.getTimezoneOffset() envoyé par le navigateur (minutes, -60 en hiver à Paris)."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        local = datetime.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"Date d'entretien illisible : {value}") from e
    if local.tzinfo:
        return local.astimezone(timezone.utc)
    try:
        return (local + timedelta(minutes=int(tz_offset))).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        try:
            from zoneinfo import ZoneInfo
            return local.replace(tzinfo=ZoneInfo("Europe/Paris")).astimezone(timezone.utc)
        except Exception:  # noqa: BLE001 — pas de base de fuseaux : on suppose l'heure de Paris en hiver
            return (local - timedelta(hours=1)).replace(tzinfo=timezone.utc)


def _kpis(s: Session) -> dict:
    """Chiffres du cockpit, calculés en SQL (base SQLite)."""
    now = datetime.now(timezone.utc)
    day_ago = now - timedelta(days=1)
    n = lambda q: s.scalar(q) or 0  # noqa: E731
    sent = n(select(func.count()).select_from(Offer).where(Offer.status.in_(SENT)))
    answered = n(select(func.count()).select_from(Offer).where(
        Offer.status.in_([OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED])))
    interviews = n(select(func.count()).select_from(Application).join(Offer).where(
        Application.interview_at.is_not(None), Offer.status.in_(SENT)))
    upcoming = s.scalars(
        select(Offer).join(Application).where(Offer.status == OfferStatus.INTERVIEW,
                                              Application.interview_at >= now - timedelta(hours=2))
        .order_by(Application.interview_at).limit(3)).all()
    upcoming_n = n(select(func.count()).select_from(Offer).join(Application).where(
        Offer.status == OfferStatus.INTERVIEW, Application.interview_at >= now - timedelta(hours=2)))
    return {
        "sent": sent,
        "answered": answered,
        "interviews": interviews,
        "response_rate": round(100 * answered / sent) if sent else None,
        "upcoming": upcoming,
        "upcoming_n": upcoming_n,
        "qualified_24h": n(select(func.count()).select_from(Score).join(Offer).where(
            Score.created_at >= day_ago, Score.total > 0, Offer.status != OfferStatus.REJECTED)),
        "new_24h": n(select(func.count()).select_from(Offer).where(Offer.scraped_at >= day_ago)),
        "to_follow_up": n(select(func.count()).select_from(Offer).join(Application).where(
            Offer.status == OfferStatus.APPLIED, Application.followup_at.is_(None),
            Application.applied_at < now - timedelta(days=relance_jours()))),
        "relance_jours": relance_jours(),
    }


def db() -> Session:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _get(s: Session, offer_id: int) -> Offer:
    o = s.get(Offer, offer_id)
    if o is None:
        raise HTTPException(404, "Offre introuvable")
    return o


def _back(offer_id: Optional[int] = None) -> RedirectResponse:
    return RedirectResponse(f"/offers/{offer_id}" if offer_id else "/", status_code=303)


def dispatch_pipeline(offer_id: int) -> None:
    """Notation puis rédaction en arrière-plan (app/worker/runtime.py)."""
    from app.worker.tasks import enqueue_pipeline
    enqueue_pipeline(offer_id)


# ───────────────────────── Pages ─────────────────────────

@app.get("/")
def dashboard(request: Request, status: Optional[str] = None, relance: bool = False, s: Session = Depends(db)):
    if _bienvenue_a_montrer():          # premier lancement : l'assistant de démarrage d'abord
        return RedirectResponse("/bienvenue", status_code=303)
    counts = dict(s.execute(select(Offer.status, func.count()).group_by(Offer.status)).all())
    a_completer = _a_completer(s)
    q = select(Offer).options(*_DASHBOARD_LOAD).order_by(Offer.updated_at.desc()).limit(200)
    if status == A_COMPLETER:
        q = q.where(Offer.id.in_([o.id for o in a_completer] or [-1]))
    elif status:
        q = q.where(Offer.status == OfferStatus(status))
    else:
        q = q.where(Offer.status.in_(ACTIVE))
    rj = relance_jours()
    if relance:   # candidatures envoyées sans réponse ni relance depuis rj jours
        q = q.join(Application).where(
            Offer.status == OfferStatus.APPLIED, Application.followup_at.is_(None),
            Application.applied_at < datetime.now(timezone.utc) - timedelta(days=rj))
    offers = s.scalars(q).all()
    if not status and not relance:   # « À traiter » : elles attendent une action de toi (coller l'annonce)
        offers += [o for o in a_completer if o not in offers]
    offers.sort(key=lambda o: (_priority(o), ORDER.index(o.status), -(o.score.total if o.score else 0)))
    relance_ids = set(s.scalars(select(Offer.id).join(Application).where(
        Offer.status == OfferStatus.APPLIED, Application.followup_at.is_(None),
        Application.applied_at < datetime.now(timezone.utc) - timedelta(days=rj))).all())
    try:
        from app.config import criteres_exemple, exemple_en_attente, load_criteres
        c = load_criteres() or {}
        en_attente = exemple_en_attente(c)
        postes_ex = list(criteres_exemple().get("postes_cibles") or [])
    except Exception:   # le bandeau ne doit jamais casser le dashboard
        en_attente, postes_ex = False, []
    try:
        from app.agents import executor
        captcha_n = len(executor.captcha_queue(s))
    except Exception:   # noqa: BLE001 — le bandeau ne doit jamais casser le dashboard
        captcha_n = 0
    try:
        from app import refus as refus_mod
        liste_refus = refus_mod.historique(s)
        motifs_refus = refus_mod.par_motif(liste_refus)
    except Exception:   # noqa: BLE001 — le bloc des refus ne doit jamais casser le dashboard
        liste_refus, motifs_refus = [], []
    return templates.TemplateResponse(request, "dashboard.html", {
        "offers": offers, "counts": counts, "statuses": ORDER, "current": status,
        "relance": relance, "relance_ids": relance_ids, "kpi": _kpis(s),
        "a_completer_ids": {o.id for o in a_completer}, "a_completer_n": len(a_completer),
        "exemple_en_attente": en_attente, "postes_exemple": postes_ex,
        "captcha_n": captcha_n, "captcha_en_cours": filling(CAPTCHA_KEY),
        "refus": liste_refus, "refus_motifs": motifs_refus,
    })


STATIC = Path(__file__).resolve().parent / "static"


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Icône de la fenêtre JobHunter et de la barre des tâches."""
    return FileResponse(STATIC / "jobhunter.ico", media_type="image/x-icon")


@app.post("/ouvrir", status_code=204)
async def ouvrir_lien(request: Request):
    """Ouvre un lien externe (annonce, site d'entreprise) dans le navigateur habituel de l'ordinateur,
    là où tu es connecté à LinkedIn & co, plutôt que dans la fenêtre JobHunter.
    Accepté seulement depuis le dashboard lui-même, et seulement pour une adresse http(s)."""
    import webbrowser
    from fastapi.responses import Response
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    host = request.url.netloc
    if not (origin.startswith(f"http://{host}") or origin.startswith("http://localhost:") or origin.startswith("http://127.0.0.1:")):
        raise HTTPException(403, "Demande refusée")
    data = await request.json()
    url = str(data.get("url") or "")
    if not url.startswith(("https://", "http://")) or len(url) > 4000 or any(c in url for c in "\r\n\x00"):
        raise HTTPException(400, "Adresse invalide")
    if not webbrowser.open(url, new=2):
        raise HTTPException(500, "Navigateur introuvable")
    return Response(status_code=204)


@app.get("/sante")
def sante():
    """Utilisé au lancement pour savoir si JobHunter tourne déjà (et s'il a sa fenêtre de bureau)."""
    from app import bureau
    from app.worker import runtime
    from app import __version__
    return {"ok": True, "app": "jobhunter", "version": __version__, "taches": runtime.mode(), "bureau": bureau.active()}


def _same_origin(request: Request) -> None:
    if not origin_allowed(request.headers, request.url.netloc):
        raise HTTPException(403, "Demande refusée")


@app.post("/maj/verifier")
def maj_verifier(request: Request):
    """Bouton « Vérifier les mises à jour » (Réglages → Avancé)."""
    from app import maj
    _same_origin(request)
    maj.check(force=True)
    return RedirectResponse("/reglages?ok=maj#avance", status_code=303)


@app.post("/maj/installer")
def maj_installer(request: Request):
    """Bouton « Mettre à jour » : télécharge le Setup, le lance, et JobHunter se rouvre tout seul."""
    from app import maj
    _same_origin(request)
    version = maj.install()
    return templates.TemplateResponse(request, "maj.html", {"version": version, "hide_maj": True})


@app.post("/bureau/afficher", status_code=204)
def bureau_afficher(request: Request):
    """Relancer JobHunter alors qu'il tourne déjà (icône du bureau) : on montre la fenêtre existante."""
    from fastapi.responses import Response
    from app import bureau
    _same_origin(request)
    if not bureau.show():
        raise HTTPException(409, "Pas de fenêtre de bureau")
    return Response(status_code=204)


@app.get("/wiki")
def wiki(request: Request, refiltrees: Optional[int] = None):
    """Aide : configuration, sources, envoi… avec les valeurs actuelles de tes fichiers (aucun secret affiché)."""
    from app.api.wiki import wiki_context
    return templates.TemplateResponse(request, "wiki.html", wiki_context() | {"refiltrees": refiltrees})


@app.get("/offers/{offer_id}")
def offer_detail(request: Request, offer_id: int, s: Session = Depends(db)):
    from app import suivi
    o = _get(s, offer_id)
    deja = suivi.any_application_same_company(s, o) if o.status not in (
        OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED) else []
    return templates.TemplateResponse(request, "offer.html", {"o": o, "S": OfferStatus, "deja": deja})


@app.get("/files/{offer_id}/{kind}")
def offer_file(offer_id: int, kind: str, inline: bool = False, s: Session = Depends(db)):
    """?inline=1 : affiché dans le navigateur (aperçu du panneau) au lieu d'être téléchargé."""
    a = _get(s, offer_id).application
    rel = {"cv": a and a.cv_pdf_path, "lettre": a and a.letter_pdf_path, "capture": a and a.submission_screenshot}.get(kind)
    if not rel:
        raise HTTPException(404)
    path = (get_settings().data_dir / rel).resolve()
    if get_settings().data_dir.resolve() not in path.parents or not path.exists():
        raise HTTPException(404)
    # no-cache : un CV régénéré garde le même nom de fichier ; sans ça la fenêtre réaffiche l'ancienne copie
    return FileResponse(path, filename=path.name, content_disposition_type="inline" if inline else "attachment",
                        headers={"Cache-Control": "no-cache"})


# ───────────────────────── Actions (human-in-the-loop) ─────────────────────────

@app.post("/offers/{offer_id}/approve")
def approve(offer_id: int, message: str = Form(""), s: Session = Depends(db)):
    approuver(s, _get(s, offer_id), message)
    return _back(offer_id)


def approuver(s: Session, o: Offer, message: str = "") -> None:
    """Validation humaine d'une candidature prête, puis envoi en arrière-plan (fiche de l'offre, onglet
    Candidatures spontanées)."""
    offer_id = o.id
    if o.status == OfferStatus.APPROVED or o.application is None:   # double-clic ou offre sans candidature
        return
    if message.strip():
        o.application.short_message = message.strip()          # tes retouches du message court
    o.application.approved_at = datetime.now(timezone.utc)
    o.application.send_log = None
    o.set_status(OfferStatus.APPROVED, "validé dans le dashboard")
    s.commit()                                   # le worker doit voir l'offre approuvée
    from app import envoi
    envoi.debut(offer_id, "Envoi demandé, démarrage…")
    try:
        from app.worker.tasks import send_approved
        send_approved.delay(offer_id)            # envoi immédiat en arrière-plan
    except Exception:  # noqa: BLE001 — l'offre reste approuvée, envoi manuel possible
        log.exception("Impossible de lancer l'envoi de l'offre %s", offer_id)


@app.post("/offers/{offer_id}/reject")
def reject(offer_id: int, reason: str = Form("refus manuel"), s: Session = Depends(db)):
    o = _get(s, offer_id)
    if o.status != OfferStatus.REJECTED:          # double-clic : déjà rejetée
        o.set_status(OfferStatus.REJECTED, reason)
    return _back()


@app.post("/offers/{offer_id}/plus-dispo")
def plus_dispo(offer_id: int, s: Session = Depends(db)):
    """Le site indique que l'offre n'est plus en ligne : elle sort de la liste mais reste en base
    (pour ne pas être re-scrapée). Sans effet si la candidature est déjà partie."""
    from app.agents.enrich import CLOSED_NOTE
    o = _get(s, offer_id)
    if o.status not in (OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
        if o.status != OfferStatus.REJECTED:      # double-clic : déjà signalée
            o.set_status(OfferStatus.REJECTED, CLOSED_NOTE + " — signalée par toi", force=True)
    return _back()


@app.post("/offers/{offer_id}/supprimer")
def supprimer(offer_id: int, s: Session = Depends(db)):
    """Suppression définitive : les cascades du modèle suppriment score, candidature et historique."""
    o = _get(s, offer_id)
    s.delete(o)
    return _back()


@app.post("/offers/{offer_id}/origine")
def trouver_origine(offer_id: int, s: Session = Depends(db)):
    """Bouton manuel de la fiche : retrouve l'offre d'origine d'une offre d'agrégateur (Jooble…)."""
    from app.agents import origine
    o = _get(s, offer_id)
    t = origine.trouver(o)
    if t and not t["expiree"]:
        origine.appliquer(o, t)
        if o.application and (o.application.send_log or "").startswith("À envoyer toi-même : Jooble"):
            o.application.send_log = None      # l'envoi automatique redevient possible sur le site d'origine
        s.commit()
        return RedirectResponse(f"/offers/{offer_id}?origine=trouvee", status_code=303)
    if t:
        return RedirectResponse(f"/offers/{offer_id}?origine=expiree", status_code=303)
    return RedirectResponse(f"/offers/{offer_id}?origine=introuvable", status_code=303)


@app.post("/offers/{offer_id}/regenerate")
def regenerate(offer_id: int, s: Session = Depends(db)):
    o = _get(s, offer_id)
    if o.status == OfferStatus.APPROVED:          # une offre approuvée repasse d'abord en brouillon
        o.set_status(OfferStatus.DRAFT_READY, "retour en brouillon pour régénération")
    if o.status != OfferStatus.SCORED:            # SCORED : 1re rédaction demandée à la main
        o.set_status(OfferStatus.SCORED, "régénération demandée")   # DRAFT_READY ou REJECTED -> SCORED
    s.commit()
    try:
        from app.worker.tasks import write_draft
        write_draft.delay(offer_id, force=True)
    except Exception:  # noqa: BLE001
        from app.agents.writer import WriterAgent
        WriterAgent().run(s, o)
    return _back(offer_id)


@app.post("/offers/{offer_id}/confirm-submit")
def confirm_submit(offer_id: int, s: Session = Depends(db)):
    """Le clic « Envoyer » à distance : l'Agent 4, en attente, le lit et clique pour toi."""
    a = _get(s, offer_id).application
    if a is None:
        return _back(offer_id)
    if not a.filled_at:
        raise HTTPException(409, "Aucun formulaire pré-rempli en attente pour cette offre")
    a.submit_decision, a.submit_decision_at = "confirm", datetime.now(timezone.utc)
    return _back(offer_id)


@app.post("/offers/{offer_id}/cancel-submit")
def cancel_submit(offer_id: int, s: Session = Depends(db)):
    a = _get(s, offer_id).application
    if a is None:
        return _back(offer_id)
    a.submit_decision, a.submit_decision_at = "cancel", datetime.now(timezone.utc)
    return _back(offer_id)


@app.post("/offers/{offer_id}/cancel-auto")
def cancel_auto(offer_id: int, s: Session = Depends(db)):
    """Annule l'envoi automatique programmé : l'offre reste approuvée, à envoyer à la main."""
    a = _get(s, offer_id).application
    if a is None:
        return _back(offer_id)
    a.auto_send_at = None
    a.send_log = "Envoi automatique annulé depuis le dashboard"
    return _back(offer_id)


@app.post("/offers/{offer_id}/send")
def send_now(offer_id: int, s: Session = Depends(db)):
    """Bouton « Envoyer maintenant » : relance l'envoi d'une offre validée (envoi bloqué ou raté)."""
    o = _get(s, offer_id)
    if o.status != OfferStatus.APPROVED or not o.application or o.application.send_started_at:
        return _back(offer_id)
    o.application.approved_at = datetime.now(timezone.utc)
    o.application.send_log = None
    s.commit()
    from app import envoi
    envoi.debut(offer_id, "Envoi demandé, démarrage…")
    try:
        from app.worker.tasks import send_approved
        send_approved.delay(offer_id)
    except Exception:  # noqa: BLE001
        log.exception("Impossible de lancer l'envoi de l'offre %s", offer_id)
    return _back(offer_id)


@app.get("/offers/{offer_id}/envoi")
def envoi_progress(offer_id: int, s: Session = Depends(db)):
    """Avancement de l'envoi, lu toutes les 2 s par la fiche (« Envoi en cours… » qui bouge tout seul).
    `fini` vient de la base (statut ou compte rendu d'envoi), les étapes de la mémoire du programme."""
    from app import envoi
    o = _get(s, offer_id)
    a = o.application
    fini = o.status != OfferStatus.APPROVED or bool(a and a.send_log)
    e = envoi.etat(offer_id) or {}
    return {
        "fini": fini, "statut": o.status.value, "envoyee": o.status == OfferStatus.APPLIED,
        "compte_rendu": (a.send_log if a else None) or "",
        "etapes": e.get("etapes") or [], "en_cours": bool(e.get("en_cours")), "secondes": e.get("secondes"),
        "bloque": bool(a) and not fini and not e.get("en_cours") and send_stalled(a),
        "titre": f"{o.title} — {o.company}",
    }


@app.post("/offers/{offer_id}/fill")
def fill_form(offer_id: int, s: Session = Depends(db)):
    """Bouton « Remplir le formulaire » : envoi automatique impossible (CAPTCHA, champ inconnu…), l'Agent 4
    pré-remplit le formulaire dans un Chromium visible et c'est toi qui cliques « Envoyer »."""
    o = _get(s, offer_id)
    if o.status != OfferStatus.APPROVED or not o.application:
        return _back(offer_id)
    try:
        launch_fill(offer_id)
    except Exception:  # noqa: BLE001
        log.exception("Impossible de lancer le remplissage de l'offre %s", offer_id)
    return _back(offer_id)


@app.post("/captcha/rafale")
def captcha_rafale():
    """Lance la session CAPTCHA en rafale depuis le tableau de bord."""
    try:
        launch_captcha_batch()
    except Exception:  # noqa: BLE001
        log.exception("Impossible de lancer la session CAPTCHA en rafale")
    return RedirectResponse("/", status_code=303)


@app.post("/captcha/rafale/arreter")
def captcha_rafale_arreter():
    """Arrête la session CAPTCHA en cours."""
    try:
        stop_captcha_batch()
    except Exception:  # noqa: BLE001
        log.exception("Impossible d'arrêter la session CAPTCHA")
    return RedirectResponse("/", status_code=303)


@app.post("/offers/{offer_id}/mark-applied")
def mark_applied(offer_id: int, s: Session = Depends(db)):
    """Pour les candidatures envoyées hors Agent 4 (email, site qui demande un compte…)."""
    o = _get(s, offer_id)
    if o.status == OfferStatus.APPLIED or o.application is None:   # double-clic ou offre sans candidature
        return _back(offer_id)
    o.application.applied_at = datetime.now(timezone.utc)
    o.set_status(OfferStatus.APPLIED, "marquée envoyée manuellement")
    return _back(offer_id)


# ───────────────────────── Suivi après envoi (réponse de l'employeur) ─────────────────────────

def _sent_application(o: Offer):
    if o.application is None:
        raise ValueError("Cette offre n'a pas de candidature envoyée")
    return o.application


@app.post("/offers/{offer_id}/interview")
def interview(offer_id: int, interview_at: str = Form(""), tz: str = Form(""), note: str = Form(""),
              s: Session = Depends(db)):
    """Entretien obtenu (depuis « Envoyée »), ou nouvelle date / note pour un entretien déjà prévu."""
    o = _get(s, offer_id)
    a = _sent_application(o)
    when = _parse_local(interview_at, tz)
    if o.status != OfferStatus.INTERVIEW:
        o.set_status(OfferStatus.INTERVIEW, "entretien obtenu")
    a.interview_at = when or a.interview_at
    a.interview_note = note.strip() or a.interview_note
    a.response_at = a.response_at or datetime.now(timezone.utc)
    return _back(offer_id)


@app.post("/offers/{offer_id}/employer-reject")
def employer_reject(offer_id: int, note: str = Form(""), s: Session = Depends(db)):
    from app import refus
    o = _get(s, offer_id)
    a = _sent_application(o)
    if o.status == OfferStatus.EMPLOYER_REJECTED:      # double-clic
        return _back(offer_id)
    propre = note.strip()
    o.set_status(OfferStatus.EMPLOYER_REJECTED, propre or "refus de l'employeur")
    a.response_at = a.response_at or datetime.now(timezone.utc)
    if propre:
        motif, _ = refus.motif_par_mots_cles(propre)
        a.refus_motif = "autre" if motif == "non_precise" else motif
        a.refus_detail = propre
    return _back(offer_id)


@app.post("/offers/{offer_id}/reopen")
def reopen(offer_id: int, s: Session = Depends(db)):
    """Annule la dernière saisie de suivi (erreur de clic)."""
    o = _get(s, offer_id)
    a = _sent_application(o)
    if o.status == OfferStatus.EMPLOYER_REJECTED and a.interview_at:
        o.set_status(OfferStatus.INTERVIEW, "refus annulé")
        a.refus_motif = a.refus_detail = None
    elif o.status in (OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
        o.set_status(OfferStatus.APPLIED, "réponse annulée")
        a.interview_at = a.interview_note = a.response_at = None
        a.refus_motif = a.refus_detail = None
    return _back(offer_id)


@app.post("/offers/{offer_id}/adresse")
def spontaneous_address(offer_id: int, email: str = Form(...), s: Session = Depends(db)):
    """Candidature spontanée « à compléter » : tu as trouvé l'adresse publique de la structure."""
    from app.agents.spontaneous import set_address, waiting_for_address
    o = _get(s, offer_id)
    if not waiting_for_address(o):
        raise ValueError("Cette fiche n'attend pas d'adresse.")
    set_address(s, o, email)
    s.commit()
    try:
        from app.worker.tasks import write_draft
        write_draft.delay(offer_id, force=True)
    except Exception:  # noqa: BLE001 — rédaction directe en secours
        from app.agents.writer import WriterAgent
        WriterAgent().run(s, o)
    return _back(offer_id)


def _missing_skills(o: Offer, tout: bool = False) -> list[dict]:
    """Mots-clés de l'offre absents de ton profil, qu'un clic peut y ajouter (les langues : avec leur niveau).
    Un terme déjà prouvé par le profil (compétences composées : « B2B SaaS » avec « B2B » et « SaaS » dans le
    profil) n'est plus affiché comme manquant. Seulement les exigences critiques, sans les intitulés de poste, les
    diplômes, le nom de l'entreprise ni les compétences écartées dans l'onglet Compétences (`tout` : sans ce tri)."""
    from app import competences_plafond as CP
    from app.ats import is_language_term, proven_composite, profile_corpus, profile_skills
    if not o.score or not o.score.ats_keywords:
        return []
    try:
        from app.profile import get_profile
        p = get_profile()
        corpus, competences = profile_corpus(p), profile_skills(p)
    except Exception:  # noqa: BLE001 — profil illisible : comportement actuel
        corpus, competences = None, None
    seen, out = set(), []
    ecartees = {} if tout else CP.lire_choix()["non"]
    entreprise = getattr(o, "company", None)
    for k in o.score.ats_keywords:
        t = (k.get("terme") or "").strip()
        if not tout and (
            k.get("importance") != "critique"
            or CP.hors_competence(t)
            or CP.nom_de_l_entreprise(t, entreprise)
            or CP.cle(t) in ecartees
        ):
            continue
        if t and not k.get("present_dans_profil") and not is_language_term(t) and t.lower() not in seen \
                and not (corpus is not None and proven_composite(t, corpus, competences)):
            seen.add(t.lower())
            out.append(k)
    return sorted(out, key=lambda k: k.get("importance") != "critique")


templates.env.globals["missing_skills"] = _missing_skills


@app.post("/offers/{offer_id}/competences")
def add_skills(offer_id: int, termes: list[str] = Form(default=[]), s: Session = Depends(db)):
    """Compétences cochées : ajoutées au profil, puis l'offre est renotée (ou son CV réécrit)."""
    from app import reglages as R
    from app.agents import dedup
    o = _get(s, offer_id)
    allowed = {k["terme"] for k in _missing_skills(o, tout=True)}     # bouton Telegram d'avant le tri : encore valable
    chosen = [t for t in termes if t in allowed]
    if not chosen:
        return _back(offer_id)
    R.add_competences(chosen)
    # Ce que le profil prouve maintenant : mis à jour tout de suite sur la fiche
    o.score.ats_keywords = [dict(k, present_dans_profil=True, preuve_profil="competences") if k.get("terme") in chosen
                            else k for k in o.score.ats_keywords]
    applied = o.application is not None and o.application.applied_at
    if not o.application and (o.status == OfferStatus.SCORED or dedup.auto_rejected(o)):
        o.score = None
        o.set_status(OfferStatus.SCRAPED, f"compétences ajoutées au profil ({', '.join(chosen)}) : nouvelle analyse",
                     force=True)
        s.commit()
        dispatch_pipeline(offer_id)
        return _back(offer_id)
    s.commit()
    if o.status in (OfferStatus.DRAFT_READY, OfferStatus.APPROVED) and not applied:
        return regenerate(offer_id, s)            # CV et lettre réécrits avec les nouvelles compétences
    return _back(offer_id)


@app.post("/offers/{offer_id}/contacts")
def search_contacts(offer_id: int, s: Session = Depends(db)):
    """Bouton « Chercher les contacts » : email de l'entreprise et LinkedIn (app/agents/contacts.py)."""
    _get(s, offer_id)
    try:
        from app.worker.tasks import contacts_for_offer
        contacts_for_offer.delay(offer_id)
    except Exception:  # noqa: BLE001
        log.exception("Recherche des contacts de l'offre %s impossible", offer_id)
    return _back(offer_id)


@app.post("/offers/{offer_id}/email-contact")
def search_contact_email(offer_id: int, url: str = Form(...), s: Session = Depends(db)):
    """Bouton « Chercher son email » d'un profil LinkedIn : recherche Monid en arrière-plan."""
    from app.agents.contacts import mark_email_search, set_email_state
    o = _get(s, offer_id)
    if not (get_settings().monid_api_key or "").strip():
        raise ValueError("Clé Monid absente : renseigne-la dans Réglages → Connexions.")
    if o.status not in (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED) or (
            o.application is not None and o.application.applied_at):
        raise ValueError("Candidature déjà envoyée : la recherche d'email n'est plus disponible.")
    mark_email_search(o, url)
    s.commit()
    try:
        from app.worker.tasks import work_email_for_contact
        work_email_for_contact.delay(offer_id, url)
    except Exception:  # noqa: BLE001
        log.exception("Recherche de l'email pour l'offre %s impossible", offer_id)
        set_email_state(o, url, "erreur")
        s.commit()
    return _back(offer_id)


@app.post("/offers/{offer_id}/utiliser-adresse")
def use_found_address(offer_id: int, email: str = Form(...), s: Session = Depends(db)):
    """« Utiliser cette adresse » : une adresse trouvée par JobHunter devient le canal de candidature."""
    from app.agents import decideurs
    o = _get(s, offer_id)
    found = [e.get("email") for e in (((o.contact_info or {}).get("pistes") or {}).get("emails") or [])]
    if email not in found:
        raise ValueError("Cette adresse n'a pas été trouvée pour cette offre.")
    if o.status not in (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED) or (
            o.application is not None and o.application.applied_at):
        raise ValueError("Candidature déjà envoyée : l'adresse ne peut plus changer.")
    if decideurs.is_opposed(email):
        raise ValueError("Cette personne a demandé à ne plus être contactée.")
    o.contact_email = email
    o.contact_info = dict(o.contact_info or {}) | {"adresse_choisie": email}
    s.commit()
    return _back(offer_id)


@app.post("/offers/{offer_id}/complete")
def complete_offer(offer_id: int, description: str = Form(...), s: Session = Depends(db)):
    """Offre d'alerte partielle (Indeed…) : tu colles le texte complet de l'annonce, elle est renotée dessus."""
    o = _get(s, offer_id)
    text = description.strip()
    if len(text) < 300:
        raise ValueError("Texte trop court : colle l'annonce complète (missions, profil…), pas seulement l'intitulé.")
    if o.application is not None or o.status not in (OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED):
        raise ValueError("Cette offre a déjà une candidature en cours : son annonce ne peut plus être remplacée.")
    o.description = text
    o.enrich_tried_at = datetime.now(timezone.utc)
    if o.status != OfferStatus.SCRAPED:
        o.score = None
        o.set_status(OfferStatus.SCRAPED, "annonce complète collée à la main : nouvelle analyse", force=True)
    s.commit()
    dispatch_pipeline(offer_id)
    return _back(offer_id)


@app.post("/import")
def import_offer(
    url: str = Form(...), title: str = Form(...), company: str = Form(...),
    location: str = Form(""), description: str = Form(""), s: Session = Depends(db),
):
    """Import manuel : LinkedIn, WTTJ, Indeed… colle l'URL et le texte de l'annonce."""
    from app import urls
    from app.agents import linkedin
    from app.agents.sourcer import fetch_page_text, upsert_offer

    url = url.strip()
    if not urls.web(url):
        raise HTTPException(400, "Adresse invalide : colle l'adresse complète de l'annonce (https://…).")
    if not description.strip() and linkedin.job_id(url):
        # LinkedIn : page publique de l'offre (la page complète demande souvent une connexion)
        info = linkedin.PublicReader().read(url) or {}
        description = info.get("description") or ""
        location = location or info.get("location") or ""
    if not description.strip():
        try:
            description = fetch_page_text(url)
        except Exception:  # noqa: BLE001  page illisible : l'offre est gardée, le complément réessaiera
            description = ""
        if linkedin.is_login_wall("", description):
            description = ""          # page « S'inscrire sur LinkedIn » : ce n'est pas l'annonce
    offer = upsert_offer(
        s, source="manual", external_id=hashlib.sha1(url.encode()).hexdigest()[:16], url=url, apply_url=url,
        ats_type=None, title=title.strip(), company=company.strip(), location=location.strip() or None,
        description=description.strip(),
    )
    if offer is None:
        raise HTTPException(409, "Offre déjà présente (même URL, ou même entreprise + titre + lieu)")
    s.commit()
    dispatch_pipeline(offer.id)
    return _back(offer.id)


@app.post("/maintenance/refiltrer")
def refilter(retour: str = Form(""), s: Session = Depends(db)):
    """Après une modification des critères : renote les offres récentes qu'un filtre dur avait écartées."""
    from app.agents.scorer import refilter_rejected
    ids = refilter_rejected(s)
    s.commit()
    for oid in ids:
        dispatch_pipeline(oid)
    if retour == "reglages":
        return RedirectResponse(f"/recherche?refiltrees={len(ids)}", status_code=303)
    return RedirectResponse(f"/wiki?refiltrees={len(ids)}#fichiers", status_code=303)


@app.get("/compte-rendu")
def recap_preview(s: Session = Depends(db)):
    """Aperçu du compte rendu du matin, tel qu'il partirait maintenant."""
    from fastapi.responses import PlainTextResponse
    from app.agents.recap import build
    subject, text = build(s)
    return PlainTextResponse(f"{subject}\n{'=' * len(subject)}\n\n{text}")


@app.post("/compte-rendu/envoyer")
def recap_send_now(s: Session = Depends(db)):
    from app.agents.recap import send
    how = send(s)
    return RedirectResponse(f"/reglages?ok=compte_rendu_{how}#envoi", status_code=303)


@app.post("/sourcing/run")
def sourcing_now(request: Request):
    from app import progress
    from app.worker.tasks import source_all
    if not progress.busy():
        source_all.delay()
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True})
    return _back()


@app.get("/sourcing/progress")
def sourcing_progress(s: Session = Depends(db)):
    """Avancement de la recherche en cours (bouton du dashboard, interrogé toutes les 2 s pendant une recherche)."""
    from app import progress
    ids = progress.ids()
    left = None
    if ids:
        rows = s.execute(select(Offer.id, Offer.status).where(Offer.id.in_(ids))).all()
        waiting = [i for i, st in rows if st == OfferStatus.SCRAPED]
        # Offre que l'IA n'a pas pu noter (réponse invalide) : reprise dans 24 h, la recherche ne l'attend pas
        failed = {o.id for o in s.scalars(select(Offer).where(Offer.id.in_(waiting))).all()
                  if o.echec_ia_recent()} if waiting else set()
        left = len(waiting) - len(failed)
        if left == 0 and progress.running():
            kept = sum(1 for i, st in rows if st != OfferStatus.REJECTED and i not in failed)
            progress.set_summary(f"{kept} qualifiée{'s' if kept > 1 else ''}",
                                 f"{len(ids)} nouvelle{'s' if len(ids) > 1 else ''} offre{'s' if len(ids) > 1 else ''} trouvée"
                                 f"{'s' if len(ids) > 1 else ''}, {kept} qualifiée{'s' if kept > 1 else ''} par l'IA"
                                 + (f", {len(failed)} que l'IA n'a pas pu noter (nouvel essai dans 24 h)" if failed else ""))
            progress.finish()
    return JSONResponse(progress.snapshot(left))


@app.get("/pipeline/files")
def pipeline_files(s: Session = Depends(db)):
    """Taille des files « Scrapée » et « Scorée » + offres en cours de traitement (dashboard, interrogé toutes les 3 s)."""
    rows = s.execute(select(Offer.status, func.count()).group_by(Offer.status)).all()
    counts = {st.value: n for st, n in rows}
    return JSONResponse({
        "SCRAPED": counts.get(OfferStatus.SCRAPED.value, 0),
        "SCORED": counts.get(OfferStatus.SCORED.value, 0),
        "DRAFT_READY": counts.get(OfferStatus.DRAFT_READY.value, 0),
        "en_cours": {str(oid): e for oid, e in avancement.en_cours().items()},
    })
