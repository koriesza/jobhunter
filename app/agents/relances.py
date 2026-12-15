"""Relance unique, à J+7 par défaut, des candidatures envoyées par email.

Règles (celles d'un recruteur qui sait comment on relance) :
  * une seule relance par candidature, jamais deux ; ensuite, plus aucun contact ;
  * avant de relancer, on vérifie qu'aucune réponse n'est arrivée : dans les réponses déjà reconnues
    (app/agents/inbox.py) ET par une recherche directe dans ta boîte sur le domaine de l'entreprise.
    Toute réponse annule la relance (un simple accusé de réception automatique, non) ;
  * la relance part en réponse dans le même fil, à la même adresse, dans la langue du premier email,
    sans pièce jointe, aux mêmes heures que le pilote automatique et dans le même plafond quotidien.

Seules les candidatures envoyées par JobHunter lui-même (email depuis ta boîte mail) peuvent être relancées :
un formulaire en ligne n'a pas de fil où répondre. Celles-là apparaissent « à relancer » au dashboard.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings, load_criteres
from app.models import Application, InboxMessage, Offer, OfferStatus, SentEmail
from app.suivi import _aware

log = logging.getLogger(__name__)
PARIS = ZoneInfo("Europe/Paris")
DEFAULTS: dict[str, Any] = {"delai_jours": 7}
NOT_A_REPLY = ("accuse_reception", "ignore", "rebond")


def config() -> dict[str, Any]:
    return DEFAULTS | ((load_criteres() or {}).get("relances") or {})


def _original(db: Session, offer: Offer) -> Optional[SentEmail]:
    return db.scalars(select(SentEmail).where(
        SentEmail.offer_id == offer.id, SentEmail.kind == "candidature", SentEmail.bounced_at.is_(None)
    ).order_by(SentEmail.sent_at.desc())).first()


def due(db: Session, c: Optional[dict] = None, now: Optional[datetime] = None) -> list[Offer]:
    """Candidatures envoyées par email, sans réponse ni relance depuis `delai_jours` jours."""
    c, now = c or config(), now or datetime.now(timezone.utc)
    limit = now - timedelta(days=int(c["delai_jours"]))
    rows = db.scalars(select(Offer).join(Application).where(
        Offer.status == OfferStatus.APPLIED, Application.followup_at.is_(None), Application.followup_note.is_(None),
        Application.applied_at <= limit)).all()
    return [o for o in rows if _original(db, o) is not None]


def known_reply(db: Session, offer: Offer) -> Optional[InboxMessage]:
    return db.scalars(select(InboxMessage).where(
        InboxMessage.offer_id == offer.id, InboxMessage.category.not_in(NOT_A_REPLY))).first()


def has_mail_from(domain: str, since: datetime) -> bool:
    """Recherche directe dans ta boîte (lecture seule) : un email du domaine depuis la candidature ?"""
    from app import mailbox
    if not domain or not mailbox.configured():
        return False
    imap = mailbox.imap_connect()
    try:
        imap.select('"INBOX"', readonly=True)
        typ, data = imap.search(None, "SINCE", since.strftime("%d-%b-%Y"), "FROM", f'"@{domain}"')
        return typ == "OK" and bool(data and data[0].split())
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


def followup_text(offer: Offer, sent_at: datetime, lang: Optional[str], full_name: str) -> str:
    d = _aware(sent_at).astimezone(PARIS)
    spontaneous = offer.source == "spontanee"
    if lang == "en":
        what = "my unsolicited application" if spontaneous else f"my application for the {offer.title} position"
        return (f"Hello,\n\nI am following up on {what}, sent on {d:%d/%m/%Y}. I remain very interested in joining "
                f"{offer.company} and would be glad to share any further information.\n\n"
                f"Thank you for your time.\n\nKind regards,\n{full_name}")
    what = "ma candidature spontanée" if spontaneous else f"ma candidature au poste de {offer.title}"
    return (f"Bonjour,\n\nJe reviens vers vous au sujet de {what}, envoyée le {d:%d/%m/%Y}. "
            f"Rejoindre {offer.company} m'intéresse toujours autant, et je reste à votre disposition pour tout "
            f"complément d'information.\n\nJe vous remercie pour votre attention.\n\nBien cordialement,\n{full_name}")


def send_followup(db: Session, offer: Offer, original: SentEmail, now: Optional[datetime] = None) -> str:
    from app import mailer, suivi
    from app.profile import get_profile

    ident = get_profile().identite
    full_name = f"{ident.prenom} {ident.nom}"
    a = offer.application
    subject = original.subject if original.subject.lower().startswith(("re:", "re :")) else f"Re: {original.subject}"
    body = followup_text(offer, original.sent_at, a.langue, full_name)
    msg = mailer.build_message(original.to_addr, subject, body, sender_name=full_name)
    msg["In-Reply-To"] = original.message_id
    msg["References"] = original.message_id
    a.followup_at = now or datetime.now(timezone.utc)
    db.commit()
    try:
        mid = mailer.send(msg)
    except Exception:
        a.followup_at = None
        db.commit()
        raise
    suivi.record_sent(db, offer.id, original.to_addr, subject, mid, kind="relance", when=now, body=body)
    db.commit()
    return mid


def tick(db: Session, now: Optional[datetime] = None, notify=None,
         has_mail_from: Callable[[str, datetime], bool] = has_mail_from) -> dict:
    """Une passe : au plus une relance (étalement), dans la plage horaire et le plafond du pilote."""
    from app import features, suivi
    from app.agents import autopilot
    from app.agents.inbox import GENERIC_DOMAINS
    from app.notify import notify as default_notify, offer_link

    notify = notify or default_notify
    now = now or datetime.now(timezone.utc)
    stats = {"relancees": 0, "annulees": 0}
    if not features.enabled("relances") or autopilot.profile_is_example():
        return stats
    env = autopilot.config()
    if not autopilot.in_send_window(env, now):
        return stats
    for offer in sorted(due(db, now=now), key=lambda o: _aware(o.application.applied_at)):
        a, original = offer.application, _original(db, offer)
        if (reply := known_reply(db, offer)) is not None:
            a.followup_note = f"Pas de relance : réponse reçue ({reply.category})"
            db.commit()
            stats["annulees"] += 1
            continue
        domain = original.to_addr.rsplit("@", 1)[-1]
        if not any(g in domain for g in GENERIC_DOMAINS):
            try:
                if has_mail_from(domain, _aware(original.sent_at)):
                    a.followup_note = f"Pas de relance : un email de @{domain} est arrivé depuis ta candidature"
                    db.commit()
                    notify(f"👀 Email reçu de @{domain} depuis ta candidature {offer.title} — {offer.company} : "
                           f"pas de relance. Vérifie ta boîte mail.\n{offer_link(offer.id)}")
                    stats["annulees"] += 1
                    continue
            except Exception as e:  # noqa: BLE001 — boîte injoignable : on ne relance pas à l'aveugle
                log.warning("Vérification de la boîte impossible avant relance (%s) : relance reportée", e)
                return stats
        if suivi.address_bounced(db, original.to_addr):
            a.followup_note = "Pas de relance : l'adresse a renvoyé un email en erreur"
            db.commit()
            continue
        from app.agents.decideurs import is_opposed
        if is_opposed(original.to_addr):
            a.followup_note = "Pas de relance : le destinataire a demandé à ne plus être contacté"
            db.commit()
            continue
        if suivi.email_budget_left(db, env, now) <= 0 or not suivi.spacing_ok(db, env, now):
            break
        try:
            send_followup(db, offer, original, now)
        except Exception as e:  # noqa: BLE001
            log.exception("Relance impossible (offre %s)", offer.id)
            notify(f"⛔ Relance non envoyée : {offer.title} — {offer.company}\n{e}\n{offer_link(offer.id)}")
            break
        stats["relancees"] += 1
        notify(f"↩️ Relance envoyée (unique) : {offer.title} — {offer.company} → {original.to_addr}\n{offer_link(offer.id)}")
        break                                     # une relance par passage : pas de rafale
    db.commit()
    return stats
