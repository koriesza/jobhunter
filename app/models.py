"""Schéma de base de données (SQLAlchemy 2.0).

Cycle de vie d'une offre :

    SCRAPED ──(Agent 2)──> SCORED ──(Agent 3)──> DRAFT_READY ──(toi)──> APPROVED ──(Agent 4 + toi)──> APPLIED
        └──────────────> REJECTED <──────────────────┘ (score < seuil, filtre dur, ou refus manuel)

    Après l'envoi (saisi par toi dans le dashboard) :
    APPLIED ──> INTERVIEW ──> EMPLOYER_REJECTED      (et APPLIED ──> EMPLOYER_REJECTED sans entretien)
    Retour arrière possible en cas d'erreur de clic : INTERVIEW -> APPLIED, EMPLOYER_REJECTED -> APPLIED/INTERVIEW.

Chaque changement de statut est historisé dans `status_history`.
"""
from __future__ import annotations

import enum
import hashlib
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON, DateTime, Enum, ForeignKey, Integer, String, Text, TypeDecorator, UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


ECHEC_IA = "Réponse de l'IA invalide"
ECHEC_IA_PAUSE_H = 24


class UTCDateTime(TypeDecorator):
    """Date et heure toujours en UTC, avec fuseau, quelle que soit la base.
    SQLite ne garde pas le fuseau : on stocke l'heure UTC sans fuseau et on le remet à la lecture."""
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):                     # date écrite en texte (ancienne base, import)
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class OfferStatus(str, enum.Enum):
    SCRAPED = "SCRAPED"
    SCORED = "SCORED"
    REJECTED = "REJECTED"
    DRAFT_READY = "DRAFT_READY"
    APPROVED = "APPROVED"
    APPLIED = "APPLIED"
    INTERVIEW = "INTERVIEW"                    # l'employeur a proposé un entretien
    EMPLOYER_REJECTED = "EMPLOYER_REJECTED"    # réponse négative de l'employeur (avant ou après entretien)


# Transitions autorisées : empêche par exemple de passer de SCRAPED à APPLIED par erreur
ALLOWED_TRANSITIONS: dict[OfferStatus, set[OfferStatus]] = {
    OfferStatus.SCRAPED: {OfferStatus.SCORED, OfferStatus.REJECTED},
    OfferStatus.SCORED: {OfferStatus.DRAFT_READY, OfferStatus.REJECTED},
    OfferStatus.DRAFT_READY: {OfferStatus.APPROVED, OfferStatus.REJECTED, OfferStatus.SCORED},
    OfferStatus.APPROVED: {OfferStatus.APPLIED, OfferStatus.DRAFT_READY, OfferStatus.REJECTED},
    OfferStatus.REJECTED: {OfferStatus.SCORED},  # repêchage manuel
    OfferStatus.APPLIED: {OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED},
    OfferStatus.INTERVIEW: {OfferStatus.EMPLOYER_REJECTED, OfferStatus.APPLIED},
    OfferStatus.EMPLOYER_REJECTED: {OfferStatus.APPLIED, OfferStatus.INTERVIEW},  # correction d'une erreur
}


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_source_external"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))            # greenhouse, lever, france_travail, manual…
    external_id: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    apply_url: Mapped[Optional[str]] = mapped_column(Text)
    ats_type: Mapped[Optional[str]] = mapped_column(String(30))  # greenhouse, lever, workday, wttj, email, generic

    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200))
    location: Mapped[Optional[str]] = mapped_column(String(200))
    remote_policy: Mapped[Optional[str]] = mapped_column(String(50))
    contract_type: Mapped[Optional[str]] = mapped_column(String(50))
    salary_min: Mapped[Optional[int]] = mapped_column(Integer)
    salary_max: Mapped[Optional[int]] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255))
    # Destinataire nommé (candidatures spontanées) : nom, rôle, adresse publiée ou déduite, preuves (decideurs.py)
    contact_info: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    deadline: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())   # date limite de candidature

    # Déduplication inter-sources (même offre publiée sur 2 sites)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    # Autres sites où la même annonce a été vue : [{"source", "external_id", "url"}] (app/agents/dedup.py)
    other_sources: Mapped[Optional[list[Any]]] = mapped_column(JSON, default=list)
    # Dernière recherche de l'annonce complète chez l'employeur (app/agents/enrich.py)
    enrich_tried_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # Dernière lecture de la page Indeed via Firecrawl (app/agents/indeed.py)
    firecrawl_tried_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # Offre VIE après candidature (app/agents/vie.py) : {"candidats", "verifie_le", "absente_depuis", "etat", "signale"}
    suivi_vie: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)

    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, native_enum=False, length=20), default=OfferStatus.SCRAPED, index=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text)

    scraped_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )

    score: Mapped[Optional["Score"]] = relationship(
        back_populates="offer", uselist=False, cascade="all, delete-orphan"
    )
    application: Mapped[Optional["Application"]] = relationship(
        back_populates="offer", uselist=False, cascade="all, delete-orphan"
    )
    history: Mapped[list["StatusHistory"]] = relationship(
        back_populates="offer", cascade="all, delete-orphan", order_by="StatusHistory.at"
    )
    messages: Mapped[list["InboxMessage"]] = relationship(
        back_populates="offer", cascade="all, delete-orphan", order_by="InboxMessage.received_at"
    )

    def set_status(self, new: OfferStatus, note: str = "", force: bool = False) -> None:
        if not force and new not in ALLOWED_TRANSITIONS[self.status]:
            raise ValueError(f"Transition interdite : {self.status.value} -> {new.value}")
        self.history.append(StatusHistory(from_status=self.status, to_status=new, note=note[:500]))
        self.status = new

    def note_echec_ia(self, etape: str, detail: str = "") -> None:
        """L'IA a renvoyé une réponse invalide après tous ses essais : noté dans l'historique (statut inchangé)."""
        self.set_status(self.status, f"{ECHEC_IA} ({etape}) : nouvel essai dans {ECHEC_IA_PAUSE_H} h. {detail}".strip(),
                        force=True)

    def echec_ia_recent(self, now: Optional[datetime] = None) -> bool:
        """Dernière étape de l'historique = échec de l'IA de moins de ECHEC_IA_PAUSE_H heures : pas de relance
        automatique avant (la même réponse invalide reviendrait), et la recherche ne l'attend pas."""
        last = self.history[-1] if self.history else None
        if last is None or not (last.note or "").startswith(ECHEC_IA):
            return False
        at = last.at or utcnow()
        return at > (now or utcnow()) - timedelta(hours=ECHEC_IA_PAUSE_H)

    @staticmethod
    def compute_hash(company: str, title: str, location: str | None) -> str:
        def norm(s: str | None) -> str:
            s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
            s = re.sub(r"\(.*?\)|h/f|f/h|m/f|\bcdi\b", " ", s)
            return re.sub(r"[^a-z0-9]+", " ", s).strip()

        key = f"{norm(company)}|{norm(title)}|{norm(location)}"
        return hashlib.sha256(key.encode()).hexdigest()


class Score(Base):
    __tablename__ = "scores"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id", ondelete="CASCADE"), unique=True)
    total: Mapped[int] = mapped_column(Integer)                  # 0-100, calculé en Python
    breakdown: Mapped[dict[str, Any]] = mapped_column(JSON)      # sous-notes 0-10 + justification
    ats_keywords: Mapped[list[Any]] = mapped_column(JSON)        # [{"terme":…, "importance":…, "present_dans_profil":…}]
    red_flags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    hard_filter_reason: Mapped[Optional[str]] = mapped_column(Text)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    model: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    offer: Mapped[Offer] = relationship(back_populates="score")


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id", ondelete="CASCADE"), unique=True)

    cv_json: Mapped[dict[str, Any]] = mapped_column(JSON)        # CV adapté (structure validée)
    # Chemins RELATIFS à DATA_DIR : valables même si le dossier JobHunter est déplacé
    cv_pdf_path: Mapped[Optional[str]] = mapped_column(Text)
    letter_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    letter_pdf_path: Mapped[Optional[str]] = mapped_column(Text)
    short_message: Mapped[Optional[str]] = mapped_column(Text)   # message court (email / LinkedIn / champ "motivation")
    email_subject: Mapped[Optional[str]] = mapped_column(String(300))
    guard_warnings: Mapped[list[Any]] = mapped_column(JSON, default=list)
    ats_report: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)    # contrôle ATS du CV (app/ats.py)
    model: Mapped[Optional[str]] = mapped_column(String(100))

    approved_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # Agent 4 : formulaire rempli, en attente de TA décision (dashboard / terminal / clic dans le navigateur)
    filled_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    fill_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    submit_decision: Mapped[Optional[str]] = mapped_column(String(20))   # None | "confirm" | "cancel"
    submit_decision_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # Pilote automatique
    channel: Mapped[Optional[str]] = mapped_column(String(20))            # email | formulaire | None (manuel)
    auto_send_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    send_log: Mapped[Optional[str]] = mapped_column(Text)
    send_started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())  # envoi réservé, pas encore terminé
    applied_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # Suivi après envoi (saisi dans le dashboard) ; colonnes ajoutées automatiquement par init_db()
    response_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())   # 1re réponse de l'employeur
    interview_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())  # date de l'entretien (UTC)
    interview_note: Mapped[Optional[str]] = mapped_column(Text)
    submission_screenshot: Mapped[Optional[str]] = mapped_column(Text)
    langue: Mapped[Optional[str]] = mapped_column(String(5))          # fr | en : langue de la lettre et du message
    # Relance unique (app/agents/relances.py) : envoyée dans le fil de l'email de candidature
    followup_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    followup_note: Mapped[Optional[str]] = mapped_column(Text)        # pourquoi pas de relance (réponse reçue…)
    refus_motif: Mapped[Optional[str]] = mapped_column(String(30))    # clé de app.refus.MOTIFS
    refus_detail: Mapped[Optional[str]] = mapped_column(Text)         # phrase de l'email (ou note saisie)
    messages_vus_le: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())  # fil ouvert dans la Messagerie
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    offer: Mapped[Offer] = relationship(back_populates="application")


class ProcessedEmail(Base):
    """Emails d'alerte déjà lus : évite de relire 10 fois la même alerte."""
    __tablename__ = "processed_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(500), unique=True)
    sender: Mapped[str] = mapped_column(String(300), default="")
    offers_found: Mapped[int] = mapped_column(Integer, default=0)
    processed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SentEmail(Base):
    """Chaque email envoyé par JobHunter (candidature ou relance) : plafond quotidien, rebonds, fils de discussion."""
    __tablename__ = "sent_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("offers.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="candidature")   # candidature | relance | reponse
    to_addr: Mapped[str] = mapped_column(String(255), index=True)
    subject: Mapped[str] = mapped_column(String(300), default="")
    message_id: Mapped[str] = mapped_column(String(500), index=True)
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    bounced_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    bounce_reason: Mapped[Optional[str]] = mapped_column(Text)
    body: Mapped[Optional[str]] = mapped_column(Text)               # texte envoyé (Messagerie) ; vide avant la 2.6


class InboxMessage(Base):
    """Email reçu relié à une candidature (réponse d'un recruteur ou rebond), lu par app/agents/inbox.py."""
    __tablename__ = "inbox_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(500), unique=True)
    offer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("offers.id", ondelete="CASCADE"), index=True)
    sender: Mapped[str] = mapped_column(String(300), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    received_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    # accuse_reception | refus | entretien | test | offre | autre | rebond | ignore
    category: Mapped[str] = mapped_column(String(30), default="autre")
    summary: Mapped[Optional[str]] = mapped_column(Text)
    action: Mapped[Optional[str]] = mapped_column(Text)              # ce que tu dois faire, d'après le message
    matched_by: Mapped[Optional[str]] = mapped_column(String(30))    # fil | domaine | nom | rebond
    body: Mapped[Optional[str]] = mapped_column(Text)                # texte reçu (Messagerie) ; vide avant la 2.6
    processed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    offer: Mapped[Optional[Offer]] = relationship(back_populates="messages")


class StatusHistory(Base):
    __tablename__ = "status_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[OfferStatus] = mapped_column(Enum(OfferStatus, native_enum=False, length=20))
    to_status: Mapped[OfferStatus] = mapped_column(Enum(OfferStatus, native_enum=False, length=20))
    note: Mapped[str] = mapped_column(String(500), default="")
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, server_default=func.now())

    offer: Mapped[Offer] = relationship(back_populates="history")
