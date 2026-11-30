"""Compte rendu du matin : ce qui s'est passé depuis la veille et ce qui t'attend.

Envoyé chaque jour à l'heure choisie (7 h 50 par défaut), à ta propre adresse Gmail (sinon par Discord ou
Telegram). Il part MÊME quand rien ne s'est passé : s'il n'arrive pas, c'est que JobHunter ne tourne plus
(PC éteint, JobHunter arrêté…).

Ordre : réponses des recruteurs, chiffres, envois, ce qui t'attend, offres juste sous le seuil, problèmes,
échéances.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings, load_criteres
from app.models import Application, InboxMessage, Offer, OfferStatus, Score, SentEmail
from app.suivi import _aware

log = logging.getLogger(__name__)
PARIS = ZoneInfo("Europe/Paris")
DEFAULT_HOUR = "7:50"


def _label(o: Offer) -> str:
    return f"{o.title} — {o.company}" + (f" ({o.location})" if o.location else "")


def _local(d: Optional[datetime], fmt: str = "%d/%m %H:%M") -> str:
    return _aware(d).astimezone(PARIS).strftime(fmt) if d else "?"


def build(db: Session, now: Optional[datetime] = None) -> tuple[str, str]:
    """(objet, texte) du compte rendu des dernières 24 h."""
    from app.agents.inbox import LABELS
    from app.agents.relances import config as relance_cfg, due as relances_dues
    from app.agents.scorer import is_a_completer
    from app.notify import offer_link
    from app import features

    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=1)
    c = load_criteres() or {}
    seuil = int((c.get("scoring") or {}).get("seuil_acceptation", 70))
    n = lambda q: db.scalar(q) or 0  # noqa: E731
    yesterday = (now.astimezone(PARIS) - timedelta(days=1)).strftime("%d/%m")
    lines: list[str] = []

    # 1. Réponses des recruteurs
    replies = db.scalars(select(InboxMessage).where(
        InboxMessage.processed_at >= since, InboxMessage.category.not_in(("ignore", "rebond")),
        InboxMessage.offer_id.is_not(None)).order_by(InboxMessage.received_at)).all()
    if replies:
        lines.append("RÉPONSES DE RECRUTEURS")
        for m in replies:
            o = m.offer
            todo = f" → à faire : {m.action}" if m.action else ""
            lines.append(f"- {o.company} – {o.title} – {LABELS.get(m.category, m.category)} : {m.summary or m.subject}{todo}")
        lines.append("")

    # 2. En bref
    found = n(select(func.count()).select_from(Offer).where(Offer.scraped_at >= since))
    qualified = n(select(func.count()).select_from(Score).join(Offer).where(
        Score.created_at >= since, Score.total >= seuil, Score.hard_filter_reason.is_(None),
        Offer.status != OfferStatus.REJECTED))
    sent = db.scalars(select(Offer).join(Application).where(Application.applied_at >= since)).all()
    followups = db.scalars(select(Offer).join(Application).where(Application.followup_at >= since)).all()
    lines.append(f"EN BREF : {found} offre{'s' if found > 1 else ''} trouvée{'s' if found > 1 else ''}, "
                 f"{qualified} retenue{'s' if qualified > 1 else ''}, {len(sent)} candidature{'s' if len(sent) > 1 else ''} "
                 f"envoyée{'s' if len(sent) > 1 else ''}, {len(followups)} relance{'s' if len(followups) > 1 else ''}.")
    lines.append("")

    # 3. Envois
    if sent:
        lines.append("CANDIDATURES ENVOYÉES")
        for o in sent:
            a = o.application
            how = f"email à {o.contact_email}" if a.channel == "email" and o.contact_email else (a.channel or "à la main")
            lines.append(f"- {_label(o)} – {how}")
        lines.append("")
    if followups:
        lines.append("RELANCES ENVOYÉES")
        lines += [f"- {_label(o)}" for o in followups]
        lines.append("")

    # 4. Ce qui t'attend
    todo: list[str] = []
    for o in db.scalars(select(Offer).where(Offer.status == OfferStatus.DRAFT_READY)).all():
        a = o.application
        why = f" ({a.send_log})" if a and a.send_log else ""
        todo.append(f"- À relire et approuver : {_label(o)}{why} {offer_link(o.id)}")
    for o in db.scalars(select(Offer).join(Application).where(
            Offer.status == OfferStatus.APPROVED, Application.send_log.is_not(None))).all():
        todo.append(f"- À envoyer toi-même : {_label(o)} – {o.application.send_log} {offer_link(o.id)}")
    since30 = now - timedelta(days=30)
    for o in db.scalars(select(Offer).join(Score).where(
            Offer.status == OfferStatus.REJECTED, Offer.scraped_at >= since30)).all():
        if is_a_completer(o):
            todo.append(f"- Annonce à coller (alerte incomplète) : {_label(o)} {offer_link(o.id)}")
        elif o.source == "spontanee" and o.application is None and "pas d'adresse" in (o.history[-1].note if o.history else ""):
            if _aware(o.scraped_at) >= since:
                todo.append(f"- Candidature spontanée sans adresse publique : {o.company} ({o.url}) {offer_link(o.id)}")
    manual_followups = [o for o in db.scalars(select(Offer).join(Application).where(
        Offer.status == OfferStatus.APPLIED, Application.followup_at.is_(None),
        Application.applied_at <= now - timedelta(days=int(relance_cfg()["delai_jours"])))).all()]
    auto = {o.id for o in relances_dues(db, now=now)} if features.enabled("relances") else set()
    for o in manual_followups:
        if o.id not in auto and not o.application.followup_note:
            todo.append(f"- À relancer toi-même (pas de fil email) : {_label(o)}, envoyée le {_local(o.application.applied_at, '%d/%m')}")
    if todo:
        lines.append("À FAIRE PAR TOI")
        lines += todo[:25]
        if len(todo) > 25:
            lines.append(f"- … et {len(todo) - 25} autres sur le dashboard")
        lines.append("")

    # 5. Offres proches du seuil
    near = db.scalars(select(Offer).join(Score).where(
        Score.created_at >= since, Score.total >= seuil - 10, Score.total < seuil, Score.hard_filter_reason.is_(None),
        Offer.status == OfferStatus.REJECTED)).all()
    if near:
        lines.append(f"ÉCARTÉES MAIS PROCHES (entre {seuil - 10} et {seuil - 1}/100)")
        for o in near[:10]:
            lines.append(f"- {_label(o)} – {o.score.total}/100 : {(o.score.summary or '')[:160]} {offer_link(o.id)}")
        lines.append("")

    # 6. Problèmes
    problems: list[str] = []
    stuck = n(select(func.count()).select_from(Offer).where(
        Offer.status == OfferStatus.SCRAPED, Offer.scraped_at < now - timedelta(hours=3)))
    if stuck:
        problems.append(f"- {stuck} offre{'s' if stuck > 1 else ''} en attente d'analyse depuis plus de 3 h "
                        "(quota IA atteint ou worker arrêté ?)")
    errors = db.scalars(select(Offer).join(Application).where(
        Application.send_log.like("Erreur%"), Offer.updated_at >= since)).all()
    problems += [f"- Envoi en erreur : {_label(o)} – {o.application.send_log[:160]}" for o in errors]
    bounces = db.scalars(select(SentEmail).where(SentEmail.bounced_at >= since)).all()
    problems += [f"- Adresse invalide (rebond) : {b.to_addr}" for b in bounces]
    agent_errors = n(select(func.count()).select_from(Offer).where(Offer.last_error.is_not(None), Offer.updated_at >= since))
    if agent_errors:
        problems.append(f"- {agent_errors} offre{'s' if agent_errors > 1 else ''} avec une erreur d'agent (voir le dashboard)")
    if problems:
        lines.append("PROBLÈMES")
        lines += problems
        lines.append("")

    # 7. Échéances
    soon: list[str] = []
    week = now + timedelta(days=7)
    for o in db.scalars(select(Offer).join(Application).where(
            Offer.status == OfferStatus.INTERVIEW, Application.interview_at >= now, Application.interview_at <= week)).all():
        soon.append(f"- Entretien {_local(o.application.interview_at)} : {_label(o)}")
    for o in db.scalars(select(Offer).where(
            Offer.deadline >= now, Offer.deadline <= week,
            Offer.status.in_([OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED]))).all():
        soon.append(f"- Date limite {_local(o.deadline, '%d/%m')} : {_label(o)}")
    if features.enabled("relances"):
        tomorrow = now + timedelta(days=1)
        for o in relances_dues(db, now=tomorrow):
            if o.id not in auto:
                soon.append(f"- Relance prévue demain : {_label(o)}")
    if soon:
        lines.append("PROCHAINES ÉCHÉANCES")
        lines += soon
        lines.append("")

    if not (replies or sent or followups or todo or near or problems or soon) and not found:
        lines.insert(0, "Rien de neuf depuis hier. JobHunter tourne bien.\n")
    lines.append(f"Dashboard : {get_settings().dashboard_url}")
    subject = f"JobHunter – compte rendu du {yesterday}"
    if replies:
        subject += f" – {len(replies)} réponse{'s' if len(replies) > 1 else ''}"
    return subject, "\n".join(lines).strip() + "\n"


def _state_path():
    return get_settings().data_dir / "recap_etat.json"


def _last_sent_day() -> Optional[str]:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8")).get("dernier")
    except (OSError, ValueError):
        return None


def _mark_sent(day: str) -> None:
    try:
        _state_path().write_text(json.dumps({"dernier": day}), encoding="utf-8")
    except OSError as e:
        log.warning("État du compte rendu non enregistré : %s", e)


def send(db: Session, now: Optional[datetime] = None, notify=None) -> str:
    """Envoie le compte rendu : email à toi-même si Gmail est configuré, sinon Discord / Telegram."""
    from app import mailer
    subject, text = build(db, now)
    s = get_settings()
    if s.gmail_address and s.gmail_app_password and notify is None:
        mailer.send(mailer.build_message(s.gmail_address, subject, text, sender_name="JobHunter"))
        return "email"
    from app.notify import notify as default_notify
    (notify or default_notify)(f"{subject}\n\n{text}")
    return "notification"


def tick(db: Session, now: Optional[datetime] = None, notify=None) -> Optional[str]:
    """Appelé toutes les 10 min : envoie le compte rendu une fois par jour, dès l'heure choisie passée."""
    from app import features
    if not features.enabled("recap"):
        return None
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(PARIS)
    raw = str(((load_criteres() or {}).get("compte_rendu") or {}).get("heure", DEFAULT_HOUR))
    try:
        h, m = (int(x) for x in raw.replace("h", ":").split(":")[:2])
    except ValueError:
        h, m = 7, 50
    day = local.strftime("%Y-%m-%d")
    if (local.hour, local.minute) < (h, m) or _last_sent_day() == day:
        return None
    try:
        how = send(db, now, notify)
    except Exception as e:  # noqa: BLE001 — on réessaiera au prochain passage
        log.warning("Compte rendu non envoyé : %s", e)
        return None
    _mark_sent(day)
    return how
