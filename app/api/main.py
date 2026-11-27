"""Dashboard de validation (FastAPI + Jinja2, sans JS obligatoire)."""
from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Form, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.config import get_settings
from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="JobHunter", lifespan=lifespan)


@app.exception_handler(ValueError)
async def _transition_refusee(request: Request, exc: ValueError):
    """Une action impossible dans l'état actuel (ex. « Transition interdite ») : message lisible au lieu d'une erreur 500."""
    from fastapi.responses import HTMLResponse
    import html
    return HTMLResponse(
        f"<p style='font-family:sans-serif'>Action impossible : {html.escape(str(exc))}</p>"
        "<p style='font-family:sans-serif'><a href='/'>Retour au tableau de bord</a></p>", status_code=409)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
ORDER = [OfferStatus.APPROVED, OfferStatus.DRAFT_READY, OfferStatus.SCORED, OfferStatus.SCRAPED,
         OfferStatus.APPLIED, OfferStatus.REJECTED]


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
    """Celery si Redis répond, sinon exécution directe (pratique pour tester sans Docker)."""
    try:
        from app.worker.tasks import enqueue_pipeline
        enqueue_pipeline(offer_id)
    except Exception as e:  # noqa: BLE001
        log.warning("Celery indisponible (%s) : exécution directe", e)
        from app.agents.scorer import ScorerAgent
        from app.agents.writer import WriterAgent
        s = SessionLocal()
        try:
            o = s.get(Offer, offer_id)
            if ScorerAgent().score_offer(s, o).accepted:
                WriterAgent().run(s, o)
            s.commit()
        finally:
            s.close()


# ───────────────────────── Pages ─────────────────────────

@app.get("/")
def dashboard(request: Request, status: Optional[str] = None, s: Session = Depends(db)):
    counts = dict(s.execute(select(Offer.status, func.count()).group_by(Offer.status)).all())
    q = select(Offer).order_by(Offer.updated_at.desc()).limit(200)
    if status:
        q = q.where(Offer.status == OfferStatus(status))
    else:
        q = q.where(Offer.status.in_([OfferStatus.APPROVED, OfferStatus.DRAFT_READY, OfferStatus.SCORED, OfferStatus.SCRAPED]))
    offers = s.scalars(q).all()
    offers.sort(key=lambda o: (ORDER.index(o.status), -(o.score.total if o.score else 0)))
    return templates.TemplateResponse(request, "dashboard.html", {
        "offers": offers, "counts": counts, "statuses": ORDER, "current": status,
    })


@app.get("/offers/{offer_id}")
def offer_detail(request: Request, offer_id: int, s: Session = Depends(db)):
    return templates.TemplateResponse(request, "offer.html", {"o": _get(s, offer_id), "S": OfferStatus})


@app.get("/files/{offer_id}/{kind}")
def offer_file(offer_id: int, kind: str, s: Session = Depends(db)):
    a = _get(s, offer_id).application
    rel = {"cv": a and a.cv_pdf_path, "lettre": a and a.letter_pdf_path, "capture": a and a.submission_screenshot}.get(kind)
    if not rel:
        raise HTTPException(404)
    path = (get_settings().data_dir / rel).resolve()
    if get_settings().data_dir.resolve() not in path.parents or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, filename=path.name)


# ───────────────────────── Actions (human-in-the-loop) ─────────────────────────

@app.post("/offers/{offer_id}/approve")
def approve(offer_id: int, message: str = Form(""), s: Session = Depends(db)):
    o = _get(s, offer_id)
    if o.status == OfferStatus.APPROVED:          # double-clic ou page renvoyée : déjà fait
        return _back(offer_id)
    if message.strip() and o.application:
        o.application.short_message = message.strip()          # tes retouches du message court
    o.application.approved_at = datetime.now(timezone.utc)
    o.application.send_log = None
    o.set_status(OfferStatus.APPROVED, "validé dans le dashboard")
    s.commit()                                   # le worker doit voir l'offre approuvée
    try:
        from app.worker.tasks import send_approved
        send_approved.delay(offer_id)            # envoi immédiat en arrière-plan
    except Exception:  # noqa: BLE001 — Redis indisponible : l'offre reste approuvée, envoi manuel possible
        log.exception("Impossible de lancer l'envoi de l'offre %s", offer_id)
    return _back(offer_id)


@app.post("/offers/{offer_id}/reject")
def reject(offer_id: int, reason: str = Form("refus manuel"), s: Session = Depends(db)):
    o = _get(s, offer_id)
    if o.status != OfferStatus.REJECTED:          # double-clic : déjà rejetée
        o.set_status(OfferStatus.REJECTED, reason)
    return _back()


@app.post("/offers/{offer_id}/regenerate")
def regenerate(offer_id: int, s: Session = Depends(db)):
    o = _get(s, offer_id)
    if o.status == OfferStatus.APPROVED:          # une offre approuvée repasse d'abord en brouillon
        o.set_status(OfferStatus.DRAFT_READY, "retour en brouillon pour régénération")
    o.set_status(OfferStatus.SCORED, "régénération demandée")   # DRAFT_READY ou REJECTED -> SCORED
    s.commit()
    try:
        from app.worker.tasks import write_draft
        write_draft.delay(offer_id)
    except Exception:  # noqa: BLE001
        from app.agents.writer import WriterAgent
        WriterAgent().run(s, o)
    return _back(offer_id)


@app.post("/offers/{offer_id}/confirm-submit")
def confirm_submit(offer_id: int, s: Session = Depends(db)):
    """Le clic « Envoyer » à distance : l'Agent 4, en attente, le lit et clique pour toi."""
    a = _get(s, offer_id).application
    if not (a and a.filled_at):
        raise HTTPException(409, "Aucun formulaire pré-rempli en attente pour cette offre")
    a.submit_decision, a.submit_decision_at = "confirm", datetime.now(timezone.utc)
    return _back(offer_id)


@app.post("/offers/{offer_id}/cancel-submit")
def cancel_submit(offer_id: int, s: Session = Depends(db)):
    a = _get(s, offer_id).application
    a.submit_decision, a.submit_decision_at = "cancel", datetime.now(timezone.utc)
    return _back(offer_id)


@app.post("/offers/{offer_id}/cancel-auto")
def cancel_auto(offer_id: int, s: Session = Depends(db)):
    """Annule l'envoi automatique programmé : l'offre reste approuvée, à envoyer à la main."""
    a = _get(s, offer_id).application
    a.auto_send_at = None
    a.send_log = "Envoi automatique annulé depuis le dashboard"
    return _back(offer_id)


@app.post("/offers/{offer_id}/mark-applied")
def mark_applied(offer_id: int, s: Session = Depends(db)):
    """Pour les candidatures envoyées hors Agent 4 (email, site qui demande un compte…)."""
    o = _get(s, offer_id)
    if o.status == OfferStatus.APPLIED:           # double-clic : déjà marquée envoyée
        return _back(offer_id)
    o.application.applied_at = datetime.now(timezone.utc)
    o.set_status(OfferStatus.APPLIED, "marquée envoyée manuellement")
    return _back(offer_id)


@app.post("/import")
def import_offer(
    url: str = Form(...), title: str = Form(...), company: str = Form(...),
    location: str = Form(""), description: str = Form(""), s: Session = Depends(db),
):
    """Import manuel : LinkedIn, WTTJ, Indeed… colle l'URL et le texte de l'annonce."""
    from app.agents.sourcer import fetch_page_text, upsert_offer

    if not description.strip():
        description = fetch_page_text(url)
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


@app.post("/sourcing/run")
def sourcing_now():
    from app.worker.tasks import source_all
    source_all.delay()
    return _back()
