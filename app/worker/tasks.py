"""Tâches Celery : chaque agent est une tâche, la base est le seul canal entre eux."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from celery import chain
from sqlalchemy import select

from app.agents import autopilot
from app.agents.scorer import ScorerAgent
from app.agents.sourcer import run_sourcing
from app.agents.writer import WriterAgent
from app.db import session_scope
from app.llm import LLMError
from app.models import Offer, OfferStatus
from app.notify import notify, offer_link
from app.worker.celery_app import celery

log = logging.getLogger(__name__)


def enqueue_pipeline(offer_id: int) -> None:
    chain(score_offer.s(offer_id), write_draft.s()).apply_async()


@celery.task
def source_all() -> int:
    from app.agents.alerts import run_alert_sourcing
    with session_scope() as db:
        ids = run_sourcing(db)
    with session_scope() as db:
        ids += run_alert_sourcing(db).created
    for oid in ids:
        enqueue_pipeline(oid)
    return len(ids)


@celery.task(autoretry_for=(LLMError,), retry_backoff=60, max_retries=3)
def score_offer(offer_id: int) -> Optional[int]:
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is None or offer.status != OfferStatus.SCRAPED:
            return offer_id if offer and offer.status == OfferStatus.SCORED else None
        out = ScorerAgent().score_offer(db, offer)
        return offer_id if out.accepted else None


@celery.task(autoretry_for=(LLMError,), retry_backoff=120, max_retries=3)
def write_draft(offer_id: Optional[int]) -> Optional[int]:
    if offer_id is None:
        return None
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is None or offer.status != OfferStatus.SCORED:
            return None
        app = WriterAgent().run(db, offer)
        res = autopilot.consider(db, offer)          # envoi auto programmé, ou signalé « à faire toi-même »
        if res in ("off", "profil_exemple", "score", "red_flags", "plafond"):  # 'ats' et 'manuel' notifient déjà
            warn = f"\n⚠️ {app.guard_warnings[0]}" if app.guard_warnings else ""
            notify(f"📝 Brouillon prêt ({offer.score.total}/100) : {offer.title} — {offer.company}{warn}\n"
                   f"Relire et approuver : {offer_link(offer.id)}")
        return offer_id


@celery.task
def source_alerts() -> int:
    from app.agents.alerts import run_alert_sourcing
    with session_scope() as db:
        rep = run_alert_sourcing(db)
    for oid in rep.created:
        enqueue_pipeline(oid)
    return len(rep.created)


@celery.task
def autopilot_tick() -> dict:
    with session_scope() as db:
        return autopilot.tick(db)


@celery.task
def process_pending() -> int:
    """Relance ce qui est resté bloqué (worker redémarré, quota LLM atteint…)."""
    stale = datetime.now(timezone.utc) - timedelta(minutes=30)   # évite de doubler une tâche en cours
    with session_scope() as db:
        q = lambda st: select(Offer.id).where(Offer.status == st, Offer.updated_at < stale)  # noqa: E731
        scraped = db.scalars(q(OfferStatus.SCRAPED)).all()
        scored = db.scalars(q(OfferStatus.SCORED)).all()
    for oid in scraped:
        enqueue_pipeline(oid)
    for oid in scored:
        write_draft.delay(oid)
    return len(scraped) + len(scored)


@celery.task
def send_approved(offer_id: int) -> str:
    """Lancée par le bouton « Approuver » : envoie la candidature tout de suite."""
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is None or offer.status != OfferStatus.APPROVED or not offer.application:
            return "ignoree"
        return autopilot.send_after_approval(db, offer)

