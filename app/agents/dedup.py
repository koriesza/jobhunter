"""Déduplication inter-sources : une même annonce arrive souvent par LinkedIn, Indeed, HelloWork et la
page carrière de l'entreprise. On n'en garde qu'une, la plus complète, pour ne pas la noter ni y
postuler deux fois. Les autres sources sont notées dans `offer.other_sources`.

Règle de fusion :
  - une offre déjà en brouillon, validée ou envoyée n'est jamais modifiée (seule la source est notée) ;
  - une offre rejetée à la main reste rejetée ;
  - sinon, si la nouvelle version est plus riche (annonce complète au lieu d'un extrait d'email,
    formulaire direct de l'employeur au lieu d'Indeed…), elle remplace l'ancienne ; une offre déjà
    notée avec l'extrait est alors renotée avec l'annonce complète.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.matching import is_unknown_company, same_company, same_offer
from app.models import Offer, OfferStatus, utcnow

log = logging.getLogger(__name__)

PARTIAL_MARK = "[ANNONCE COMPLÈTE INACCESSIBLE"
# Candidature directe chez l'employeur (formulaire d'ATS ou page carrière) plutôt que via une plateforme
DIRECT_ATS = {"greenhouse", "lever", "ashby", "workable", "teamtailor", "smartrecruiters", "recruitee",
              "welcomekit", "personio", "generic"}
PLATFORMS = {"linkedin", "indeed", "wttj", "france_travail", "hellowork", "apec", "workday"}
EDITABLE = {OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED}
LOOKBACK_DAYS = 90


def is_partial(description: Optional[str]) -> bool:
    d = description or ""
    return d.startswith(PARTIAL_MARK) or PARTIAL_MARK in d[:400] or len(d.strip()) < 300


def _get(o: Any, k: str):
    return o.get(k) if isinstance(o, dict) else getattr(o, k, None)


def richness(o: Any) -> float:
    """Plus c'est haut, plus la version de l'offre est exploitable (notation + candidature)."""
    desc = _get(o, "description") or ""
    r = min(len(desc), 6000) / 1000
    if is_partial(desc):
        r -= 10
    if (_get(o, "ats_type") or "") in DIRECT_ATS:
        r += 3
    if _get(o, "contact_email"):
        r += 2
    if _get(o, "salary_min") or _get(o, "salary_max"):
        r += 1
    if _get(o, "location"):
        r += 0.5
    return r


def auto_rejected(offer: Offer) -> bool:
    """Rejet décidé par le Scorer (score sous le seuil ou filtre dur), pas par toi."""
    if offer.status != OfferStatus.REJECTED or offer.score is None or offer.application is not None:
        return False
    last = next((h for h in reversed(offer.history) if h.to_status == OfferStatus.REJECTED), None)
    if last is None:
        return False
    note = last.note or ""
    return bool(re.match(r"score \d+ < seuil", note)) or (
        bool(offer.score.hard_filter_reason) and note == offer.score.hard_filter_reason[:500])


def find_duplicate(db: Session, fields: dict, content_hash: str, fuzzy: bool = True) -> Optional[Offer]:
    exact = db.scalar(select(Offer).where(Offer.content_hash == content_hash))
    if exact is not None or not fuzzy or is_unknown_company(fields.get("company")):
        return exact
    since = utcnow() - timedelta(days=LOOKBACK_DAYS)
    rows = db.execute(select(Offer.id, Offer.company, Offer.title, Offer.location)
                      .where(Offer.scraped_at >= since).order_by(Offer.id.desc()).limit(3000)).all()
    for oid, company, title, location in rows:
        if same_company(company, fields.get("company")) and same_offer(
                {"company": company, "title": title, "location": location}, fields):
            return db.get(Offer, oid)
    return None


def _alias(offer: Offer, fields: dict) -> None:
    entry = {"source": fields.get("source"), "external_id": str(fields.get("external_id")), "url": fields.get("url")}
    known = list(offer.other_sources or [])
    if entry["source"] == offer.source and entry["external_id"] == offer.external_id:
        return
    if not any(k.get("source") == entry["source"] and k.get("external_id") == entry["external_id"] for k in known):
        offer.other_sources = known + [entry]     # nouvelle liste : SQLAlchemy détecte le changement


def merge(offer: Offer, fields: dict) -> str:
    """Fusionne `fields` (autre version de la même annonce) dans `offer`.
    Retourne 'alias' (source notée seulement), 'complete' (infos ajoutées, pas de nouvelle note) ou
    'renoter' (annonce remplacée par une version plus riche : à repasser dans le pipeline)."""
    _alias(offer, fields)
    if offer.status not in EDITABLE or (offer.status == OfferStatus.REJECTED and not auto_rejected(offer)):
        return "alias"

    changed = False
    new_ats = fields.get("ats_type") or ""
    # 1. Candidature directe chez l'employeur plutôt que via Indeed / LinkedIn
    if new_ats in DIRECT_ATS and (offer.ats_type or "") not in DIRECT_ATS and fields.get("apply_url"):
        offer.apply_url, offer.ats_type = fields["apply_url"], new_ats
        changed = True
    # 2. Champs manquants
    for k in ("contact_email", "salary_min", "salary_max", "contract_type", "remote_policy", "location", "deadline"):
        if not getattr(offer, k) and fields.get(k):
            setattr(offer, k, fields[k])
            changed = True
    # 3. Annonce plus complète
    if richness(fields) > richness(offer) + 0.5 and len(fields.get("description") or "") > len(offer.description or ""):
        was_partial = is_partial(offer.description)
        offer.description = fields["description"]
        if fields.get("title") and (was_partial or len(fields["title"]) > len(offer.title or "")):
            offer.title = fields["title"][:300]
        if is_unknown_company(offer.company) and fields.get("company"):
            offer.company = fields["company"][:200]
        if offer.status in (OfferStatus.SCORED, OfferStatus.REJECTED):
            offer.score = None
            offer.set_status(OfferStatus.SCRAPED, f"annonce complète trouvée ({fields.get('source')}) : nouvelle analyse",
                             force=True)
            log.info("Offre %s complétée par %s : renotée", offer.id, fields.get("source"))
            return "renoter"
        log.info("Offre %s complétée par %s", offer.id, fields.get("source"))
        return "complete"
    return "complete" if changed else "alias"
