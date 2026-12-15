"""Compléter les offres partielles (surtout Indeed) avec l'annonce publiée chez l'employeur.

Les emails d'alerte Indeed ne donnent que l'intitulé, l'entreprise et la ville : le Scorer note alors
un extrait, et la candidature passerait par Indeed. Ici, pour chaque offre partielle :
  1. on retrouve la page carrières de l'entreprise (Teamtailor, Recruitee, Workable, Lever,
     Greenhouse, Ashby, SmartRecruiters — détection automatique, mise en cache) ;
  2. on y cherche la même offre (intitulé proche, lieu compatible) ;
  3. si on la trouve : annonce complète, salaire, lieu, et lien de candidature directe chez
     l'employeur (le pilote automatique peut alors remplir le formulaire) ; une offre déjà notée
     avec l'extrait est renotée.
  4. sinon, en option (Réglages → Sources), l'annonce complète est cherchée via Monid (app/agents/monid.py :
     Keenable puis TinyFish), puis à défaut la page Indeed/Jooble est lue avec Firecrawl (app/agents/indeed.py).
Une offre LinkedIn (alerte ou ajoutée à la main) est d'abord relue sur sa page publique (app/agents/linkedin.py) :
Firecrawl refuse LinkedIn, et le navigateur reçoit parfois la page de connexion au lieu de l'annonce.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import ats_boards, dedup, indeed, linkedin, monid
from app.config import load_criteres
from app.matching import (is_unknown_company, location_compatible, location_tokens, title_similarity,
                          user_place_tokens)
from app.models import Offer, OfferStatus, utcnow

log = logging.getLogger(__name__)
RETRY_DAYS = 3          # l'employeur publie parfois l'offre sur son site quelques jours après Indeed
MAX_AGE_DAYS = 30
MIN_SIMILARITY = 0.75

_NUM = r"\d+(?:[\s\u00a0]\d{3})*(?:[.,]\d+)?"
_UNIT = r"(?:k(?:\s*€|\b)|€)"
_SALARY_RE = re.compile(rf"(?<!\w)(?:{_NUM}(?:\s*{_UNIT})?\s*(?:[-–—]|à)\s*)?{_NUM}\s*{_UNIT}", re.IGNORECASE)


def title_variants(title: Optional[str]) -> list[str]:
    if not title:
        return []
    cleaned = re.sub(r"\s+", " ", _SALARY_RE.sub(" ", title)).strip(" \t\r\n|")
    if not cleaned:
        return []
    variants = [cleaned]
    if "|" in cleaned:
        first = cleaned.split("|", 1)[0].strip()
        if first and first not in variants:
            variants.append(first)
    return variants


def _title_sim(offer_title, job_title, noise=frozenset()) -> float:
    variants = title_variants(offer_title)
    if not variants:
        return 0.0
    return max(title_similarity(v, job_title, noise) for v in variants)


def best_match(offer: Offer, board: ats_boards.Board) -> Optional[dict]:
    noise = location_tokens(offer.location) | user_place_tokens()
    scored = []
    for job in board.jobs:
        sim = _title_sim(offer.title, job.get("title"), noise | location_tokens(job.get("location")))
        if sim >= MIN_SIMILARITY and location_compatible(offer.location, job.get("location")):
            scored.append((sim, job))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] == scored[1][0] and not offer.location:
        return None   # deux postes identiques dans deux villes, lieu inconnu : on ne devine pas
    return scored[0][1]


CLOSED_NOTE = "offre plus en ligne (clôturée)"


def enrich_offer(db: Session, offer: Offer, cache: Optional[ats_boards.Cache] = None,
                 reader=None, employer: bool = True, public=None, web=None) -> str:
    """'introuvable', 'alias', 'complete', 'renoter' (voir dedup.merge) ou 'cloturee'.
    `web` (monid.MonidReader) : annonce complète via Monid (Keenable puis TinyFish), avant Firecrawl.
    `reader` (indeed.FirecrawlReader) : lecture de la page Indeed si l'employeur et Monid ne donnent rien.
    `public` (linkedin.PublicReader) : page publique d'une offre LinkedIn, lue avant de chercher l'employeur."""
    res = "introuvable"
    if employer and public is not None and public.applies(offer):
        offer.enrich_tried_at = utcnow()
        res = public.complete(offer)
        if res == "cloturee":
            offer.score = None
            offer.set_status(OfferStatus.REJECTED, CLOSED_NOTE, force=True)
            return res
    if res == "introuvable" and employer:
        res = _from_employer(db, offer, cache)
    if res == "introuvable" and web is not None and web.applies(offer):
        res = web.complete(offer)
    if res == "introuvable" and reader is not None and reader.applies(offer):
        offer.firecrawl_tried_at = utcnow()
        res = reader.complete(offer)
    return res


def _employer_job(offer: Offer, cache: Optional[ats_boards.Cache] = None) -> Optional[tuple[ats_boards.Board, dict]]:
    """La même offre sur la page carrières de l'employeur : (page, offre) ou None."""
    if is_unknown_company(offer.company):
        return None
    found = ats_boards.detect(offer.company, cache)
    if not found:
        return None
    title = offer.title
    try:
        board = ats_boards.fetch_board(found["ats"], found["slug"],
                                       want=lambda t: _title_sim(title, t) >= MIN_SIMILARITY - 0.25)
    except (ats_boards.BoardNotFound, httpx.HTTPError, ValueError) as e:
        log.info("Page carrières %s:%s illisible : %s", found["ats"], found["slug"], e)
        return None
    job = best_match(offer, board)
    return (board, job) if job else None


def direct_apply(offer: Offer, cache: Optional[ats_boards.Cache] = None) -> Optional[dict]:
    """Lien de candidature directe chez l'employeur : {'apply_url', 'ats_type'} ou None.

    Pour une offre venue d'un agrégateur (Jooble, Himalayas, LinkedIn…) dont l'annonce est déjà complète
    (donc jamais passée par le complément ci-dessus) : seul le lien de candidature change, pour que le
    pilote automatique puisse remplir le formulaire de l'employeur au lieu de te renvoyer vers l'agrégateur."""
    hit = _employer_job(offer, cache)
    if not hit:
        return None
    board, job = hit
    url = job.get("apply_url") or job.get("url")
    return {"apply_url": url, "ats_type": board.ats} if url else None


AGGREGATOR_HOSTS = ("jooble.", "himalayas.app")
EMPLOYER_FOUND_NOTE = "formulaire de l'employeur trouvé"


def on_aggregator(offer: Offer) -> bool:
    link = (offer.apply_url or offer.url or "").lower()
    return any(h in link for h in AGGREGATOR_HOSTS)


def link_employer_drafts(db: Session, limit: int = 20, now=None) -> dict:
    """Cherche le formulaire direct de l'employeur pour les brouillons issus d'un agrégateur (Jooble…)."""
    now = _aware(now) if now is not None else utcnow()
    cutoff = now - timedelta(days=RETRY_DAYS)

    def due(at) -> bool:
        return at is None or _aware(at) < cutoff

    rows = db.scalars(
        select(Offer)
        .join(Offer.application)
        .where(Offer.status.in_([OfferStatus.DRAFT_READY, OfferStatus.APPROVED]))
        .order_by(Offer.id.desc())
    ).all()
    todo = [
        o for o in rows
        if on_aggregator(o) and (o.company or "").strip() and due(o.enrich_tried_at)
    ][:limit]

    cache = ats_boards.Cache() if todo else None
    trouvees = 0
    examinees = 0
    for offer in todo:
        db.refresh(offer)
        if offer.status not in (OfferStatus.DRAFT_READY, OfferStatus.APPROVED):
            continue
        examinees += 1
        try:
            found = direct_apply(offer, cache)
        except Exception as e:  # noqa: BLE001
            log.info("Formulaire employeur introuvable pour l'offre %s (%s) : %s", offer.id, offer.company, e)
            found = None
        offer.enrich_tried_at = now
        if isinstance(found, dict) and found.get("apply_url"):
            offer.apply_url = found["apply_url"]
            offer.ats_type = found["ats_type"]
            offer.set_status(
                offer.status,
                f"{EMPLOYER_FOUND_NOTE} ({found['ats_type']}) : {found['apply_url']}",
                force=True,
            )
            log.info("Offre %s (%s) : %s (%s) : %s",
                     offer.id, offer.company, EMPLOYER_FOUND_NOTE, found["ats_type"], found["apply_url"])
            trouvees += 1
        db.commit()

    return {"examinees": examinees, "trouvees": trouvees}


def _from_employer(db: Session, offer: Offer, cache: Optional[ats_boards.Cache] = None) -> str:
    offer.enrich_tried_at = utcnow()
    hit = _employer_job(offer, cache)
    if not hit:
        return "introuvable"
    board, job = hit
    if not job.get("description"):
        return "introuvable"
    fields = ats_boards.to_offer_fields(board, job, company=offer.company)
    # L'offre de l'ATS existe déjà en base (page carrières suivie) : c'est un doublon, la fusion s'en charge
    twin = db.scalar(select(Offer).where(Offer.source == fields["source"], Offer.external_id == fields["external_id"]))
    if twin is not None and twin.id != offer.id:
        dedup.merge(twin, {"source": offer.source, "external_id": offer.external_id, "url": offer.url})
        return "alias"
    return dedup.merge(offer, fields)


def enrich_partial_offers(db: Session, limit: int = 50) -> list[int]:
    """Complète les offres partielles récentes. Retourne les offres à (re)passer dans le pipeline."""
    cfg = (load_criteres().get("sourcing") or {}).get("completer_offres_partielles", True)
    if cfg is False:
        return []
    now = utcnow()
    # Extrait d'alerte marqué, mais aussi texte vide ou trop court (offre ajoutée à la main dont la page n'a pas
    # été lue, page de connexion LinkedIn enregistrée à la place de l'annonce)
    candidates = [o for o in db.scalars(select(Offer).where(
        Offer.status.in_([OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED]),
        Offer.scraped_at >= now - timedelta(days=MAX_AGE_DAYS),
        Offer.application == None,  # noqa: E711
    ).order_by(Offer.id.desc())).all() if dedup.is_partial(o.description)]
    reader = None
    if indeed.enabled():
        reader = indeed.FirecrawlReader()
    web = monid.MonidReader() if monid.enabled() else None
    public = linkedin.PublicReader()

    def due(at) -> bool:
        return at is None or _aware(at) < now - timedelta(days=RETRY_DAYS)

    def firecrawl_due(o: Offer) -> bool:
        return reader is not None and o.source in indeed.SOURCES and due(o.firecrawl_tried_at)

    todo = [o for o in candidates
            if (due(o.enrich_tried_at) or firecrawl_due(o))
            and (o.status != OfferStatus.REJECTED or dedup.auto_rejected(o))][:limit]
    cache = ats_boards.Cache()
    out, stats = [], {"complete": 0, "renoter": 0, "introuvable": 0, "alias": 0, "cloturee": 0}
    for o in todo:
        # La liste date du début du passage (plusieurs minutes) : entre-temps, un autre thread a pu noter ou
        # rejeter l'offre. Sans relecture, la fusion travaille sur un statut périmé : annonce complétée mais
        # ancienne note gardée, ou offre remise « à noter » avec sa note encore en base.
        db.refresh(o)
        if o.status not in (OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED) \
                or (o.status == OfferStatus.REJECTED and not dedup.auto_rejected(o)):
            continue
        try:
            res = enrich_offer(db, o, cache, reader=reader if firecrawl_due(o) else None,
                               employer=due(o.enrich_tried_at), public=public,
                               web=web if due(o.enrich_tried_at) else None)
        except Exception as e:  # noqa: BLE001  une entreprise en panne ne bloque pas les autres
            log.warning("Complément de l'offre %s impossible : %s", o.id, e)
            res = None
        # Offre par offre : sans ça, la base resterait verrouillée pendant tous les appels réseau / IA
        # des offres suivantes, et les clics sur le tableau de bord échoueraient (« database is locked »).
        db.commit()
        if res is None:
            continue
        stats[res] = stats.get(res, 0) + 1
        if res == "renoter" or (res == "complete" and o.status == OfferStatus.SCRAPED):
            out.append(o.id)
    db.commit()
    if todo:
        log.info("Offres partielles : %d examinées, %d complétées, %d renotées, %d clôturées, %d sans annonce "
                 "complète (Monid : %d appels, Firecrawl : %d crédits, LinkedIn : %d pages)", len(todo),
                 stats["complete"], stats["renoter"], stats["cloturee"], stats["introuvable"],
                 web.used if web else 0, reader.used if reader else 0, public.used)
    return out


def _aware(d):
    from datetime import timezone
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d
