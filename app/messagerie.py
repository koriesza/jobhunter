"""Messagerie : tous les échanges liés à tes candidatures, regroupés par fil (une offre = un fil).

S'appuie sur ce que JobHunter enregistre déjà : emails envoyés (candidatures, relances, réponses : SentEmail),
emails reçus et rattachés à une candidature par app/agents/inbox.py (réponses des recruteurs, rebonds :
InboxMessage), candidatures déposées par formulaire (Application.applied_at).

Répondre depuis JobHunter : jamais seul. Tu écris (ou l'IA propose un brouillon que tu modifies), tu vois l'email
exact, puis tu confirmes l'envoi. La réponse part dans le même fil chez le recruteur (In-Reply-To / References).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Application, InboxMessage, Offer, OfferStatus, SentEmail

log = logging.getLogger(__name__)
LABELS_RECU = {"accuse_reception": "Accusé de réception", "refus": "Refus", "entretien": "Entretien proposé",
               "test": "Test ou étude de cas", "offre": "Proposition d'embauche", "autre": "Réponse"}
LABELS_ENVOI = {"candidature": "Candidature", "relance": "Relance", "reponse": "Ta réponse"}
AVANT_26 = "Texte non conservé : email antérieur à JobHunter 2.6."


@dataclass
class Message:
    sens: str                          # envoye | recu | systeme
    quand: Optional[datetime]
    titre: str                         # « Candidature », « Entretien proposé », « Rebond »…
    de: str = ""
    a: str = ""
    objet: str = ""
    texte: Optional[str] = None        # texte complet, s'il a été conservé
    resume: Optional[str] = None       # résumé de l'IA (emails reçus)
    action: Optional[str] = None       # ce que tu dois faire, d'après le message
    note: Optional[str] = None         # précision affichée en petit (texte reconstitué, non conservé…)
    ton: str = "neutral"               # neutral | done | win | stop
    message_id: str = ""


@dataclass
class Fil:
    offer: Offer
    messages: list[Message]
    statut: str
    ton: str
    derniere: Optional[datetime]
    non_lu: bool
    apercu: str = ""
    peut_repondre: bool = False
    extra: dict = field(default_factory=dict)


_MIN_DT = datetime.min.replace(tzinfo=timezone.utc)


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def conversation(
    db: Session,
    offer: Offer,
    envois: Optional[list[SentEmail]] = None,
    recus: Optional[list[InboxMessage]] = None,
) -> list[Message]:
    """Tous les échanges d'une candidature, du plus ancien au plus récent."""
    from app.config import get_settings
    moi = get_settings().mail_address
    a = offer.application
    out: list[Message] = []
    if envois is None:
        envois = db.scalars(select(SentEmail).where(SentEmail.offer_id == offer.id).order_by(SentEmail.id)).all()
    for e in envois:
        texte, note = e.body, None
        if not texte and e.kind == "candidature" and a is not None and a.short_message:
            texte, note = a.short_message, "Message de ta candidature (texte reconstitué, sans signature)."
        elif not texte:
            note = AVANT_26
        out.append(Message("envoye", _aware(e.sent_at), LABELS_ENVOI.get(e.kind, "Email envoyé"), de=moi, a=e.to_addr,
                           objet=e.subject, texte=texte, note=note, message_id=e.message_id,
                           ton="stop" if e.bounced_at else "neutral"))
    if a is not None and a.applied_at and not any(e.kind == "candidature" for e in envois):
        par = {"formulaire": "via le formulaire de l'entreprise", "email": "par email"}.get(a.channel or "", "")
        out.append(Message("systeme", _aware(a.applied_at), f"Candidature envoyée {par}".strip(),
                           note="Pas d'email : les réponses arrivent ensuite par email et s'ajoutent ici."))
    if recus is None:
        recus = db.scalars(select(InboxMessage).where(InboxMessage.offer_id == offer.id).order_by(InboxMessage.id)).all()
    for m in recus:
        if m.category == "ignore":
            continue
        quand = _aware(m.received_at) or _aware(m.processed_at)
        if m.category == "rebond":
            out.append(Message("systeme", quand, "Rebond : ta candidature n'est pas arrivée", objet=m.subject,
                               texte=m.body, resume=f"Adresse en erreur : {m.summary}" if m.summary else None,
                               ton="stop", message_id=m.message_id))
            continue
        ton = {"refus": "stop", "entretien": "win", "offre": "win", "test": "win"}.get(m.category, "done")
        out.append(Message("recu", quand, LABELS_RECU.get(m.category, "Réponse"), de=m.sender, a=moi, objet=m.subject,
                           texte=m.body, resume=m.summary, action=m.action, ton=ton, message_id=m.message_id,
                           note=None if m.body else AVANT_26))
    out.sort(key=lambda x: x.quand or _MIN_DT)
    return out


def _statut(offer: Offer, msgs: list[Message]) -> tuple[str, str]:
    if offer.status == OfferStatus.EMPLOYER_REJECTED:
        return "Refus", "stop"
    if offer.status == OfferStatus.INTERVIEW:
        return "Entretien", "win"
    reel = [m for m in msgs if m.sens != "systeme" or m.ton == "stop"]
    if reel and reel[-1].sens == "systeme":
        return "Rebond", "stop"
    if any(m.sens == "recu" for m in msgs):
        return "Réponse reçue", "done"
    if any(m.titre == LABELS_ENVOI["relance"] for m in msgs):
        return "Relancée", "neutral"
    return "Envoyée", "neutral"


def destinataire(
    db: Session,
    offer: Offer,
    envois: Optional[list[SentEmail]] = None,
    recus: Optional[list[InboxMessage]] = None,
) -> Optional[dict]:
    """À qui répondre : l'auteur du dernier email reçu (hors rebond), sinon le destinataire de ta candidature.
    None si aucun échange par email (candidature par formulaire sans réponse)."""
    if recus is None:
        recus_tries = db.scalars(select(InboxMessage).where(
            InboxMessage.offer_id == offer.id, InboxMessage.category.notin_(("rebond", "ignore")))
            .order_by(InboxMessage.received_at.desc(), InboxMessage.id.desc())).all()
    else:
        recus_tries = sorted(
            (m for m in recus if m.category not in ("rebond", "ignore")),
            key=lambda m: (m.received_at is not None, _aware(m.received_at) or _MIN_DT, m.id or 0),
            reverse=True,
        )
    for m in recus_tries:
        nom, adresse = parseaddr(m.sender or "")
        if "@" in adresse:
            return {"a": adresse.lower(), "nom": nom, "objet": m.subject or "", "in_reply_to": m.message_id}
    if envois is None:
        envoi = db.scalars(select(SentEmail).where(SentEmail.offer_id == offer.id, SentEmail.bounced_at.is_(None))
                           .order_by(SentEmail.sent_at.desc(), SentEmail.id.desc())).first()
    else:
        envoi = max(
            (e for e in envois if e.bounced_at is None),
            key=lambda e: (e.sent_at is not None, _aware(e.sent_at) or _MIN_DT, e.id or 0),
            default=None,
        )
    if envoi is not None:
        return {"a": envoi.to_addr, "nom": "", "objet": envoi.subject or "", "in_reply_to": envoi.message_id}
    return None


def fil(
    db: Session,
    offer: Offer,
    envois: Optional[list[SentEmail]] = None,
    recus: Optional[list[InboxMessage]] = None,
) -> Fil:
    msgs = conversation(db, offer, envois=envois, recus=recus)
    statut, ton = _statut(offer, msgs)
    a = offer.application
    vus = _aware(a.messages_vus_le) if a is not None else None
    non_lu = any(m.sens == "recu" and m.quand and (vus is None or m.quand > vus) for m in msgs)
    dernier = msgs[-1] if msgs else None
    apercu = ""
    if dernier:
        apercu = (dernier.resume or dernier.texte or dernier.note or dernier.titre or "").strip().replace("\n", " ")[:140]
    return Fil(offer=offer, messages=msgs, statut=statut, ton=ton, derniere=dernier.quand if dernier else None,
               non_lu=non_lu, apercu=apercu, peut_repondre=destinataire(db, offer, envois=envois, recus=recus) is not None)


def fils(db: Session) -> list[Fil]:
    """Un fil par candidature qui a au moins un échange (email envoyé ou reçu, ou dépôt par formulaire)."""
    offers = db.scalars(
        select(Offer).where(or_(
            Offer.id.in_(select(SentEmail.offer_id).where(SentEmail.offer_id.is_not(None))),
            Offer.id.in_(select(InboxMessage.offer_id).where(
                InboxMessage.offer_id.is_not(None), InboxMessage.category != "ignore")),
            Offer.application.has(Application.applied_at.is_not(None)),
        )).options(selectinload(Offer.application)).order_by(Offer.id)
    ).all()
    if not offers:
        return []
    envois_par: dict[int, list[SentEmail]] = {}
    for e in db.scalars(select(SentEmail).where(SentEmail.offer_id.is_not(None)).order_by(SentEmail.id)).all():
        envois_par.setdefault(e.offer_id, []).append(e)
    recus_par: dict[int, list[InboxMessage]] = {}
    for m in db.scalars(select(InboxMessage).where(
        InboxMessage.offer_id.is_not(None), InboxMessage.category != "ignore",
    ).order_by(InboxMessage.id)).all():
        recus_par.setdefault(m.offer_id, []).append(m)
    out = [fil(db, o, envois=envois_par.get(o.id, []), recus=recus_par.get(o.id, [])) for o in offers]
    out.sort(key=lambda f: f.derniere or _MIN_DT, reverse=True)
    return out


def non_lus(db: Session) -> int:
    """Nombre de fils avec une réponse reçue que tu n'as pas encore ouverte (pastille de l'onglet)."""
    rows = db.execute(select(InboxMessage.offer_id, InboxMessage.received_at, InboxMessage.processed_at,
                             Application.messages_vus_le)
                      .join(Application, Application.offer_id == InboxMessage.offer_id)
                      .where(InboxMessage.category.notin_(("rebond", "ignore")))).all()
    fils_non_lus = set()
    for oid, recu, traite, vus in rows:
        quand, vus = _aware(recu) or _aware(traite), _aware(vus)
        if quand and (vus is None or quand > vus):
            fils_non_lus.add(oid)
    return len(fils_non_lus)


def marquer_vu(db: Session, offer: Offer) -> None:
    if offer.application is not None:
        offer.application.messages_vus_le = datetime.now(timezone.utc)
        db.flush()


# ───────────────────────── Répondre (toujours validé à la main) ─────────────────────────

class EnvoiImpossible(RuntimeError):
    pass


def _signature() -> str:
    from app.agents.autopilot import profile_is_example
    from app.profile import get_profile
    if profile_is_example():
        return ""
    ident = get_profile().identite
    return "\n".join(x for x in (f"{ident.prenom} {ident.nom}".strip(), getattr(ident, "telephone", "") or "") if x)


def preparer(db: Session, offer: Offer, corps: str) -> dict:
    """L'email exact qui partira : destinataire, objet, texte avec signature. Lève EnvoiImpossible sinon."""
    from app import mailbox
    from app.agents.decideurs import is_opposed
    from app import suivi
    corps = (corps or "").strip()
    if not corps:
        raise EnvoiImpossible("Écris ta réponse avant de l'envoyer.")
    if re.search(r"\[à compléter", corps, re.I):
        raise EnvoiImpossible("Il reste des passages « [à compléter …] » dans ta réponse : remplis-les ou retire-les.")
    if not mailbox.configured():
        raise EnvoiImpossible("Ta boîte mail n'est pas connectée (Réglages → Connexions).")
    d = destinataire(db, offer)
    if d is None:
        raise EnvoiImpossible("Aucun échange par email dans ce fil : pas d'adresse à qui répondre.")
    if is_opposed(d["a"]):
        raise EnvoiImpossible(f"{d['a']} a demandé à ne plus être contacté.")
    if suivi.address_bounced(db, d["a"]):
        raise EnvoiImpossible(f"L'adresse {d['a']} a déjà renvoyé un email en erreur (rebond).")
    objet = d["objet"] if re.match(r"^\s*re\s*:", d["objet"], re.I) else f"Re: {d['objet'] or offer.title}"
    sig = _signature()
    return {"a": d["a"], "nom": d["nom"], "objet": objet[:300], "in_reply_to": d["in_reply_to"],
            "texte": f"{corps}\n\n{sig}".rstrip() if sig else corps, "corps": corps,
            "deja_aujourdhui": suivi.emails_sent_today(db)}


def envoyer(db: Session, offer: Offer, corps: str) -> str:
    """Envoi confirmé par toi (bouton « Envoyer » de l'aperçu). Renvoie le Message-ID."""
    from app import mailer, suivi
    from app.profile import get_profile
    e = preparer(db, offer, corps)
    ident = get_profile().identite
    msg = mailer.build_message(e["a"], e["objet"], e["texte"], sender_name=f"{ident.prenom} {ident.nom}".strip())
    if e["in_reply_to"]:
        msg["In-Reply-To"] = e["in_reply_to"]
        msg["References"] = e["in_reply_to"]
    mid = mailer.send(msg)
    suivi.record_sent(db, offer.id, e["a"], e["objet"], mid, kind="reponse", body=e["texte"])
    marquer_vu(db, offer)
    return mid


# ───────────────────────── Brouillon proposé par l'IA ─────────────────────────

class BrouillonReponse(BaseModel):
    corps: str = Field(description="Texte de la réponse, sans objet ni signature")


def brouillon(db: Session, offer: Offer, consigne: str = "", llm=None) -> str:
    """Brouillon de réponse au dernier message du recruteur. Rien n'est inventé : ce que l'IA ne sait pas
    devient « [à compléter : …] », et l'envoi est refusé tant qu'il en reste."""
    from pathlib import Path

    from app import lang
    from app.config import get_settings
    from app.llm import LLMClient
    from app.profile import get_profile
    msgs = [m for m in conversation(db, offer) if m.sens != "systeme"]
    if not any(m.sens == "recu" for m in msgs):
        raise EnvoiImpossible("Aucun message du recruteur auquel répondre.")
    dernier_recu = [m for m in msgs if m.sens == "recu"][-1]
    langue = lang.detect(f"{dernier_recu.objet}\n{dernier_recu.texte or dernier_recu.resume or ''}")
    p = get_profile()
    faits = getattr(p, "reponses_types", None)
    faits = faits.model_dump() if hasattr(faits, "model_dump") else (faits or {})
    histo = "\n\n".join(
        f"--- {'MOI' if m.sens == 'envoye' else 'RECRUTEUR'} ({m.titre}, {m.quand:%d/%m/%Y} ) ---\n"
        f"Objet : {m.objet}\n{(m.texte or m.resume or '')[:3000]}" for m in msgs[-6:] if m.quand)
    user = (f"# POSTE\n{offer.title} — {offer.company}\n\n# FAITS CONNUS SUR LE CANDIDAT (n'en invente aucun autre)\n"
            f"Nom : {p.identite.prenom} {p.identite.nom}\n{faits}\n\n# CONVERSATION (la plus récente en dernier)\n{histo}\n\n"
            f"# LANGUE DE LA RÉPONSE\n{'anglais' if langue == 'en' else 'français'}\n\n"
            f"# CONSIGNE DU CANDIDAT\n{consigne.strip() or 'aucune : réponds simplement au dernier message.'}")
    system = (Path(__file__).resolve().parent / "prompts" / "reponse_system.md").read_text(encoding="utf-8")
    llm = llm or LLMClient(model=get_settings().llm_model_writer)
    res = llm.complete_json(system, user, BrouillonReponse, temperature=0.3)
    return res.corps.strip()
