"""Règles d'envoi communes : une candidature par entreprise, plafond d'emails, montée en charge, rebonds.

Utilisé par le pilote automatique, les relances et les candidatures spontanées : tous les emails qui partent
de ta boîte mail comptent dans le même plafond quotidien et passent par les mêmes garde-fous.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Application, Offer, OfferStatus, SentEmail

PARIS = ZoneInfo("Europe/Paris")
LEGAL_WORDS = {"sas", "sasu", "sa", "sarl", "eurl", "sci", "inc", "ltd", "llc", "gmbh", "bv", "srl", "group", "groupe",
               "france", "fr", "hq", "the", "co", "company", "technologies", "technology", "tech", "labs", "io"}
SENT_STATUSES = (OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


# ───────────────────────── Une seule candidature par entreprise ─────────────────────────

def company_key(name: Optional[str]) -> str:
    """« Alan SAS », « alan », « Alan France » -> « alan »."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t and t not in LEGAL_WORDS]
    return " ".join(toks) or s.strip()


def recent_applications_same_company(db: Session, offer: Offer, days: int) -> list[Offer]:
    """Autres candidatures chez la même entreprise envoyées (ou en partance) depuis `days` jours."""
    key = company_key(offer.company)
    if not key or key in ("entreprise non precisee",):
        return []
    since = utcnow() - timedelta(days=days)
    rows = db.scalars(select(Offer).join(Application).where(
        Offer.id != offer.id,
        Offer.status.in_([*SENT_STATUSES, OfferStatus.APPROVED]),
    )).all()
    out = []
    for o in rows:
        if company_key(o.company) != key:
            continue
        a = o.application
        when = _aware(a.applied_at) or _aware(a.approved_at)
        if o.status == OfferStatus.APPROVED or (when and when >= since):
            out.append(o)
    return out


def any_application_same_company(db: Session, offer: Offer) -> list[Offer]:
    """Toutes les candidatures déjà envoyées chez cette entreprise (affichées sur la fiche de l'offre)."""
    key = company_key(offer.company)
    if not key:
        return []
    rows = db.scalars(select(Offer).join(Application).where(
        Offer.id != offer.id, Offer.status.in_(SENT_STATUSES))).all()
    return [o for o in rows if company_key(o.company) == key]


# ───────────────────────── Emails envoyés : plafond, montée en charge, rebonds ─────────────────────────

RAMP_DEFAULTS = {"actif": True, "depart": 5, "hausse_par_semaine": 5}


def record_sent(db: Session, offer_id: Optional[int], to: str, subject: str, message_id: str,
                kind: str = "candidature", when: Optional[datetime] = None, body: Optional[str] = None) -> SentEmail:
    e = SentEmail(offer_id=offer_id, kind=kind, to_addr=(to or "").strip().lower()[:255], subject=(subject or "")[:300],
                  message_id=message_id[:500], sent_at=when or utcnow(), body=(body or None) and body[:20000])
    db.add(e)
    db.flush()
    return e


def local_midnight(now: Optional[datetime] = None) -> datetime:
    return (now or utcnow()).astimezone(PARIS).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def emails_sent_today(db: Session, now: Optional[datetime] = None) -> int:
    return db.scalar(select(func.count(SentEmail.id)).where(SentEmail.sent_at >= local_midnight(now))) or 0


def email_approvals_pending_today(db: Session, now: Optional[datetime] = None) -> int:
    """Candidatures par email approuvées aujourd'hui par le pilote et pas encore parties."""
    return db.scalar(select(func.count(Application.id)).join(Offer).where(
        Application.channel == "email", Offer.status == OfferStatus.APPROVED,
        Application.auto_send_at.is_not(None), Application.approved_at >= local_midnight(now))) or 0


def bounce_rate(db: Session, days: int = 7, now: Optional[datetime] = None) -> tuple[int, int]:
    since = (now or utcnow()) - timedelta(days=days)
    sent = db.scalar(select(func.count(SentEmail.id)).where(SentEmail.sent_at >= since)) or 0
    bounced = db.scalar(select(func.count(SentEmail.id)).where(
        SentEmail.sent_at >= since, SentEmail.bounced_at.is_not(None))) or 0
    return sent, bounced


def email_cap(db: Session, c: dict[str, Any], now: Optional[datetime] = None) -> tuple[int, str]:
    """Plafond d'emails pour aujourd'hui (candidatures + relances), et l'explication affichable.

    * montée en charge : une adresse qui envoie soudain beaucoup d'emails semblables finit en spam.
      Le plafond démarre bas et monte chaque semaine jusqu'à `max_par_jour` ;
    * rebonds : au-delà de 10 % d'adresses invalides sur 7 jours, le plafond est divisé par deux."""
    now = now or utcnow()
    cap = int(c.get("max_par_jour", 5))
    why = f"plafond {cap}/jour"
    ramp = RAMP_DEFAULTS | (c.get("montee_en_charge") or {})
    if ramp.get("actif"):
        first = _aware(db.scalar(select(func.min(SentEmail.sent_at))))
        weeks = max(0, (now - first).days // 7) if first else 0
        ramped = int(ramp["depart"]) + int(ramp["hausse_par_semaine"]) * weeks
        if ramped < cap:
            cap, why = ramped, f"montée en charge : {ramped}/jour (semaine {weeks + 1})"
    sent, bounced = bounce_rate(db, 7, now)
    if sent >= 5 and bounced / sent >= 0.10:
        cap = max(1, cap // 2)
        why += f", divisé par deux ({bounced} rebonds sur {sent} emails en 7 jours)"
    return cap, why


def email_budget_left(db: Session, c: dict[str, Any], now: Optional[datetime] = None) -> int:
    cap, _ = email_cap(db, c, now)
    return max(0, cap - emails_sent_today(db, now) - email_approvals_pending_today(db, now))


def last_email_at(db: Session) -> Optional[datetime]:
    return _aware(db.scalar(select(func.max(SentEmail.sent_at))))


def spacing_ok(db: Session, c: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Étalement : pas deux emails à moins de `espacement_minutes` d'intervalle (pas de rafale)."""
    gap = int(c.get("espacement_minutes", 15) or 0)
    last = last_email_at(db)
    return gap <= 0 or last is None or (now or utcnow()) - last >= timedelta(minutes=gap)


def address_bounced(db: Session, address: Optional[str]) -> bool:
    if not address:
        return False
    return bool(db.scalar(select(SentEmail.id).where(
        SentEmail.to_addr == address.strip().lower(), SentEmail.bounced_at.is_not(None)).limit(1)))


# ───────────────────────── Dates limites ─────────────────────────

def parse_deadline(value: Any) -> Optional[datetime]:
    """'2026-12-15', '2026-12-15T23:59:00+01:00', '15/12/2026' -> fin de journée (heure de Paris), en UTC."""
    if not value:
        return None
    if isinstance(value, datetime):
        return _aware(value)
    s = str(value).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s) or None
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if not m:
            return None
        d, mo, y = map(int, m.groups())
    try:
        return datetime(y, mo, d, 23, 59, tzinfo=PARIS).astimezone(timezone.utc)
    except ValueError:
        return None


def deadline_passed(offer: Offer, now: Optional[datetime] = None) -> bool:
    d = _aware(offer.deadline)
    return d is not None and d < (now or utcnow())


def deadline_soon(offer: Offer, days: int = 3, now: Optional[datetime] = None) -> bool:
    d = _aware(offer.deadline)
    now = now or utcnow()
    return d is not None and now <= d <= now + timedelta(days=days)
