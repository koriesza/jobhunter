"""Tâches de fond : chaque agent est une tâche, la base est le seul canal entre eux.

Elles tournent dans le programme JobHunter lui-même (app/worker/runtime.py) : `f.delay(...)` les lance en
arrière-plan, le planning les appelle aux heures prévues.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select

from app import avancement
from app import features
from app.agents import autopilot
from app.agents.scorer import ScorerAgent
from app.agents.sourcer import run_sourcing
from app.agents.writer import WriterAgent
from app.config import get_settings
from app.db import session_scope
from app.llm import LLMError, LLMInvalidOutput, configured as llm_configured
from app.models import Offer, OfferStatus
from app.notify import notify, offer_link
from app.worker.runtime import task

log = logging.getLogger(__name__)


@task(retry_on=(LLMError,), backoff=60, max_retries=3)
def pipeline(offer_id: int, force_write: bool = False) -> Optional[int]:
    """Notation puis rédaction d'une offre. Réessayé en entier si l'IA est indisponible (chaque étape est
    idempotente : une offre déjà notée n'est pas renotée)."""
    if not llm_configured():
        log.info("Pas d'IA branchée : l'offre %s reste à noter (Réglages → Connexions)", offer_id)
        return None
    return write_draft(score_offer(offer_id), force=force_write)


def enqueue_pipeline(offer_id: int, force_write: bool = False) -> None:
    pipeline.delay(offer_id, force_write)


def _complete_partial_offers() -> list[int]:
    """Annonce complète chez l'employeur pour les offres d'alerte partielles (Indeed…), AVANT la notation."""
    from app.agents.enrich import enrich_partial_offers
    try:
        with session_scope() as db:
            return enrich_partial_offers(db)
    except Exception as e:  # noqa: BLE001  le complément est un bonus : il ne bloque jamais le pipeline
        log.warning("Complément des offres partielles en échec : %s", e)
        return []


@task
def source_all() -> int:
    """Collecte complète. Chaque source est indépendante : une source en erreur n'empêche pas les autres
    de rapporter leurs offres, ni leur notation."""
    from app import progress
    from app.agents.alerts import run_alert_sourcing
    from app.config import load_criteres, postes_cibles_non_choisis
    if not progress.start():
        log.info("Recherche déjà en cours : pas de seconde recherche en parallèle")
        return 0
    try:
        if postes_cibles_non_choisis(load_criteres() or {}):
            log.info("Collecte ignorée : postes_cibles encore ceux de l'exemple (rien de validé).")
            progress.set_summary("Aucun poste choisi", "Valide tes postes dans l'assistant de démarrage pour lancer la recherche.")
            progress.finish()
            return 0
        ids: list[int] = []
        if features.enabled("pages_carrieres"):
            try:
                with session_scope() as db:
                    ids = run_sourcing(db)
            except Exception:  # noqa: BLE001
                log.exception("Pages carrières : collecte en échec")
        progress.step("Alertes email")
        try:
            with session_scope() as db:
                ids += run_alert_sourcing(db).created
        except Exception:  # noqa: BLE001
            log.exception("Alertes email : collecte en échec")
        progress.phase("complement")
        ids = list(dict.fromkeys(ids + _complete_partial_offers()))
    except Exception as e:  # noqa: BLE001
        progress.finish(str(e))
        raise
    progress.notation(ids if llm_configured() else [])
    if not ids:
        progress.set_summary("Rien de neuf", "Aucune nouvelle offre")
    elif not llm_configured():
        progress.set_summary(f"{len(ids)} à noter", f"{len(ids)} nouvelles offres, en attente d'une IA pour la notation")
    for oid in ids:
        enqueue_pipeline(oid)
    return len(ids)


def _echec_ia(offer_id: int, etape: str, e: LLMInvalidOutput) -> None:
    """Réponse invalide à chaque essai : pas de relance de la tâche (la même réponse reviendrait), l'échec est
    noté sur l'offre ; la relance des offres bloquées la reprend 24 h plus tard."""
    log.warning("Offre %s : %s abandonnée, %s", offer_id, etape, e)
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is not None:
            offer.note_echec_ia(etape, str(e)[:300])


@task(retry_on=(LLMError,), backoff=60, max_retries=3)
def score_offer(offer_id: int) -> Optional[int]:
    try:
        with session_scope() as db:
            offer = db.get(Offer, offer_id)
            if offer is None or offer.status != OfferStatus.SCRAPED:
                return offer_id if offer and offer.status == OfferStatus.SCORED else None
            avancement.etape(offer_id, "Notation", 30)
            out = ScorerAgent().score_offer(db, offer)
            return offer_id if out.accepted else None
    except LLMInvalidOutput as e:          # avant la relance : seules les erreurs passagères sont réessayées
        _echec_ia(offer_id, "notation", e)
        return None
    finally:
        avancement.fin(offer_id)


@task(retry_on=(LLMError,), backoff=120, max_retries=3)
def write_draft(offer_id: Optional[int], force: bool = False) -> Optional[int]:
    """`force` : rédaction demandée à la main (bouton), même si la rédaction automatique est coupée."""
    if offer_id is None:
        return None
    try:
        return _write_draft(offer_id, force)
    except LLMInvalidOutput as e:          # rien d'enregistré à moitié : la session de rédaction est annulée
        _echec_ia(offer_id, "rédaction", e)
        return None
    finally:
        avancement.fin(offer_id)


def _write_draft(offer_id: int, force: bool) -> Optional[int]:
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is None or offer.status != OfferStatus.SCORED:
            return None
        if not force and not features.enabled("redaction"):
            notify(f"🎯 Offre qualifiée ({offer.score.total}/100) : {offer.title} — {offer.company}\n"
                   f"La voir et rédiger le CV si elle te plaît : {offer_link(offer.id)}")
            return None
        if not llm_configured():
            log.info("Pas d'IA branchée : pas de CV ni de lettre pour l'offre %s", offer_id)
            return None
        app = WriterAgent().run(db, offer)
        db.commit()
        res = autopilot.consider(db, offer)          # envoi auto programmé, ou signalé « à faire toi-même »
        if res in ("off", "profil_exemple", "score", "red_flags", "plafond", "date_limite",
                   "spontanee_manuelle"):  # les autres notifient déjà
            warn = f"\n⚠️ {app.guard_warnings[0]}" if app.guard_warnings else ""
            notify(f"📝 Brouillon prêt ({offer.score.total}/100) : {offer.title} — {offer.company}{warn}\n"
                   f"Relire et approuver : {offer_link(offer.id)}")
        return offer_id


@task
def source_alerts() -> int:
    from app.agents.alerts import run_alert_sourcing
    from app.config import load_criteres, postes_cibles_non_choisis
    if postes_cibles_non_choisis(load_criteres() or {}):
        log.info("Alertes email ignorées : postes_cibles encore ceux de l'exemple (rien de validé).")
        return 0
    with session_scope() as db:
        rep = run_alert_sourcing(db)
    ids = list(dict.fromkeys(rep.created + _complete_partial_offers()))
    for oid in ids:
        enqueue_pipeline(oid)
    return len(ids)


@task
def autopilot_tick() -> dict:
    with session_scope() as db:
        autopilot.reprendre_interrompus(db, avant=datetime.now(timezone.utc) - timedelta(hours=1))
        return autopilot.tick(db)


@task
def reprise_envois(avant: datetime) -> int:
    """Au démarrage : libère les envois restés ouverts après un arrêt brutal et prévient l'utilisateur."""
    with session_scope() as db:
        return autopilot.reprendre_interrompus(db, avant=avant)


@task
def employer_links_tick() -> dict:
    """Brouillons venus d'un agrégateur (Jooble…) : lien vers le formulaire de l'employeur, avant l'envoi."""
    from app.agents.enrich import link_employer_drafts
    with session_scope() as db:
        return link_employer_drafts(db)


@task
def zone_tick() -> int:
    """Villes ou rayons modifiés (ou mise à jour vers la 2.6) : les offres sont revues avec la nouvelle zone."""
    from app.agents.scorer import reappliquer_zone_si_changee
    with session_scope() as db:
        ids = reappliquer_zone_si_changee(db)
    for oid in ids:
        enqueue_pipeline(oid)
    return len(ids)


@task
def process_pending() -> int:
    """Relance ce qui est resté bloqué (worker redémarré, quota LLM atteint…)."""
    if not llm_configured():
        return 0                       # sans IA, les offres attendent simplement d'être notées
    stale = datetime.now(timezone.utc) - timedelta(minutes=30)   # évite de doubler une tâche en cours
    with session_scope() as db:
        # Sauf celles dont l'IA vient de rendre une réponse invalide : reprises après une pause de 24 h
        q = lambda st: [o.id for o in db.scalars(select(Offer).where(  # noqa: E731
            Offer.status == st, Offer.updated_at < stale)).all() if not o.echec_ia_recent()]
        scraped = q(OfferStatus.SCRAPED)
        scored = q(OfferStatus.SCORED)
    for oid in scraped:
        enqueue_pipeline(oid)
    if not features.enabled("redaction"):
        scored = []                    # elles attendent un clic sur « Rédiger le CV et la lettre »
    for oid in scored:
        write_draft.delay(oid)
    return len(scraped) + len(scored)


@task
def send_approved(offer_id: int) -> str:
    """Lancée par le bouton « Approuver » : envoie la candidature tout de suite."""
    from app import envoi
    res: Optional[str] = None
    try:
        with session_scope() as db:
            offer = db.get(Offer, offer_id)
            if offer is None or offer.status != OfferStatus.APPROVED or not offer.application:
                return "ignoree"
            envoi.etape(offer_id, "Préparation : choix entre email et formulaire du site")
            res = autopilot.send_after_approval(db, offer)
            return res
    finally:
        if res != "deja_en_cours":
            envoi.fin(offer_id)       # après l'enregistrement en base : la fiche lit alors le résultat



@task
def inbox_tick() -> dict:
    """Réponses des recruteurs et rebonds lus dans Gmail."""
    from app.agents.inbox import run_inbox
    with session_scope() as db:
        r = run_inbox(db)
        return {"lus": r.lus, "reponses": r.reponses, "rebonds": r.rebonds}


@task
def vie_tick() -> dict:
    """Candidatures VIE : offre pourvue, retirée ou expirée (fiche publique de Business France)."""
    if not features.enabled("vie"):
        return {}
    from app.agents.vie import suivre_candidatures
    with session_scope() as db:
        return suivre_candidatures(db)


@task
def relances_tick() -> dict:
    from app.agents import relances
    with session_scope() as db:
        return relances.tick(db)


@task
def recap_tick() -> Optional[str]:
    from app.agents import recap
    with session_scope() as db:
        return recap.tick(db)


@task
def maj_tick() -> dict:
    """Nouvelle version de JobHunter sur GitHub ? (au plus une vérification toutes les 20 h)"""
    from app import maj
    maj.check()
    return maj.info()


@task
def contacts_tick() -> int:
    """Pistes de contact (email de l'entreprise, LinkedIn) pour les offres qualifiées (app/agents/contacts.py)."""
    from app.agents.contacts import run_contacts
    with session_scope() as db:
        return run_contacts(db)


@task
def contacts_for_offer(offer_id: int) -> int:
    """Bouton « Chercher les contacts » d'une fiche."""
    from app.agents.contacts import search_offer
    with session_scope() as db:
        o = db.get(Offer, offer_id)
        if o is None:
            return 0
        llm = None
        if llm_configured():
            from app.llm import LLMClient
            llm = LLMClient(model=get_settings().llm_model_scorer)
        search_offer(db, o, llm)
        db.commit()
        return 1


@task
def work_email_for_contact(offer_id: int, url: str) -> str:
    """Bouton « Chercher son email » d'un profil LinkedIn sur une fiche."""
    from app.agents.contacts import find_work_email
    with session_scope() as db:
        o = db.get(Offer, offer_id)
        if o is None:
            return "introuvable"
        etat = find_work_email(db, o, url)
        db.commit()
        return etat


@task
def spontaneous_tick() -> int:
    """Candidatures spontanées : nouvelles cibles qualifiées, puis rédaction comme pour une offre."""
    from app.agents import decideurs
    try:   # conservation minimale : adresses déduites jamais utilisées effacées (même sans IA branchée)
        with session_scope() as db:
            decideurs.purge_unused(db)
    except Exception:  # noqa: BLE001
        log.exception("Effacement des adresses déduites en échec")
    if not llm_configured():
        return 0
    from app.agents.spontaneous import run_spontaneous
    with session_scope() as db:
        ids = run_spontaneous(db)
    for oid in ids:
        write_draft.delay(oid)
    return len(ids)
