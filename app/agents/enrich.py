"""Compléter les offres partielles (surtout Indeed) avec l'annonce publiée chez l'employeur.

Les emails d'alerte Indeed ne donnent que l'intitulé, l'entreprise et la ville : le Scorer note alors
un extrait, et la candidature passerait par Indeed. Ici, pour chaque offre partielle :
  1. on retrouve la page carrières de l'entreprise (Teamtailor, Recruitee, Workable, Lever,
     Greenhouse, Ashby, SmartRecruiters — détection automatique, mise en cache) ;
  2. on y cherche la même offre (intitulé proche, lieu compatible) ;
  3. si on la trouve : annonce complète, salaire, lieu, et lien de candidature directe chez
     l'employeur (le pilote automatique peut alors remplir le formulaire) ; une offre déjà notée
     avec l'extrait est renotée.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import ats_boards, dedup
from app.config import load_criteres
from app.matching import is_unknown_company, location_compatible, location_tokens, title_similarity
from app.models import Offer, OfferStatus, utcnow

log = logging.getLogger(__name__)
RETRY_DAYS = 3          # l'employeur publie parfois l'offre sur son site quelques jours après Indeed
MAX_AGE_DAYS = 30
MIN_SIMILARITY = 0.75


def best_match(offer: Offer, board: ats_boards.Board) -> Optional[dict]:
    noise = location_tokens(offer.location) | {"rennes", "paris", "vannes", "nantes"}
    scored = []
    for job in board.jobs:
        sim = title_similarity(offer.title, job.get("title"), noise | location_tokens(job.get("location")))
        if sim >= MIN_SIMILARITY and location_compatible(offer.location, job.get("location")):
            scored.append((sim, job))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] == scored[1][0] and not offer.location:
        return None   # deux postes identiques dans deux villes, lieu inconnu : on ne devine pas
    return scored[0][1]


def enrich_offer(db: Session, offer: Offer, cache: Optional[ats_boards.Cache] = None) -> str:
    """'introuvable', 'alias', 'complete' ou 'renoter' (voir dedup.merge)."""
    offer.enrich_tried_at = utcnow()
    if is_unknown_company(offer.company):
        return "introuvable"
    found = ats_boards.detect(offer.company, cache)
    if not found:
        return "introuvable"
    title = offer.title
    try:
        board = ats_boards.fetch_board(found["ats"], found["slug"],
                                       want=lambda t: title_similarity(title, t) >= MIN_SIMILARITY - 0.25)
    except (ats_boards.BoardNotFound, httpx.HTTPError, ValueError) as e:
        log.info("Page carrières %s:%s illisible : %s", found["ats"], found["slug"], e)
        return "introuvable"
    job = best_match(offer, board)
    if not job or not job.get("description"):
        return "introuvable"
    fields = ats_boards.to_offer_fields(board, job, company=offer.company)
    # L'offre de l'ATS existe déjà en base (page carrières suivie) : c'est un doublon, la fusion s'en charge
    twin = db.scalar(select(Offer).where(Offer.source == fields["source"], Offer.external_id == fields["external_id"]))
    if twin is not None and twin.id != offer.id:
        dedup.merge(twin, {"source": offer.source, "external_id": offer.external_id, "url": offer.url})
        return "alias"
    return dedup.merge(offer, fields)


def enrich_partial_offers(db: Session, limit: int = 30) -> list[int]:
    """Complète les offres partielles récentes. Retourne les offres à (re)passer dans le pipeline."""
    cfg = (load_criteres().get("sourcing") or {}).get("completer_offres_partielles", True)
    if cfg is False:
        return []
    now = utcnow()
    candidates = db.scalars(select(Offer).where(
        Offer.status.in_([OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED]),
        Offer.scraped_at >= now - timedelta(days=MAX_AGE_DAYS),
        Offer.description.like(f"{dedup.PARTIAL_MARK}%"),
    ).order_by(Offer.id.desc())).all()
    todo = [o for o in candidates
            if (o.enrich_tried_at is None or _aware(o.enrich_tried_at) < now - timedelta(days=RETRY_DAYS))
            and (o.status != OfferStatus.REJECTED or dedup.auto_rejected(o))][:limit]
    cache = ats_boards.Cache()
    out, stats = [], {"complete": 0, "renoter": 0, "introuvable": 0, "alias": 0}
    for o in todo:
        try:
            res = enrich_offer(db, o, cache)
        except Exception as e:  # noqa: BLE001  une entreprise en panne ne bloque pas les autres
            log.warning("Complément de l'offre %s impossible : %s", o.id, e)
            continue
        stats[res] = stats.get(res, 0) + 1
        if res == "renoter" or (res == "complete" and o.status == OfferStatus.SCRAPED):
            out.append(o.id)
    db.commit()
    if todo:
        log.info("Offres partielles : %d examinées, %d complétées, %d renotées, %d sans annonce employeur",
                 len(todo), stats["complete"], stats["renoter"], stats["introuvable"])
    return out


def _aware(d):
    from datetime import timezone
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d
