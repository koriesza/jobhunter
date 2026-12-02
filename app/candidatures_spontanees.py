"""Onglet « Candidatures spontanées » : les structures trouvées (ta liste, annuaire officiel, IA), le contact retenu
avec sa provenance, l'état de la candidature et les actions (envoyer, ignorer, ne plus jamais contacter).

La recherche, la qualification et le choix du contact restent dans app/agents/spontaneous.py et
app/agents/decideurs.py (garanties CNIL inchangées) : ce module ne fait que les présenter et y brancher tes choix.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import spontaneous as SP
from app.models import InboxMessage, Offer, OfferStatus

IGNOREE = "ignorée depuis l'onglet Candidatures spontanées"
JAMAIS = "ne plus jamais contacter (opposition enregistrée)"
# statut -> (libellé, ton)
STATUTS = {
    "a_envoyer": ("À envoyer", "gate"), "a_rediger": ("CV et email en préparation", "neutral"),
    "adresse": ("Adresse à compléter", "gate"), "en_cours": ("Envoi en cours", "flight"),
    "envoyee": ("Envoyée", "done"), "relancee": ("Relancée", "done"), "reponse": ("Réponse", "win"),
    "rebond": ("Rebond", "stop"), "opposition": ("Opposition", "stop"), "ignoree": ("Ignorée", "neutral"),
    "ecartee": ("Écartée", "neutral"),
}
VISIBLES_PAR_DEFAUT = {k for k in STATUTS if k not in ("ignoree", "ecartee")}


@dataclass
class Cible:
    offer: Offer
    statut: str
    origine: str                    # « Ta liste », « Annuaire des entreprises », « Proposée par l'IA »
    adresse: Optional[str]
    destinataire: str               # « Claire Durand (Présidente) » ou « adresse générique »
    provenance: str                 # où l'adresse a été trouvée, et comment
    raison: str
    note: Optional[int]
    fiche_annuaire: Optional[str] = None

    @property
    def libelle(self) -> str:
        return STATUTS[self.statut][0]

    @property
    def ton(self) -> str:
        return STATUTS[self.statut][1]


def _ligne(description: str, debut: str) -> str:
    m = re.search(rf"^{re.escape(debut)}\s*:\s*(.+)$", description or "", re.M)
    return m.group(1).strip() if m else ""


def _origine(o: Offer, explicites: list[str]) -> tuple[str, Optional[str]]:
    from app.suivi import company_key
    fiche = re.search(r"https://annuaire-entreprises\.data\.gouv\.fr/entreprise/\d+", o.description or "")
    keys = {company_key(x) for x in explicites} | {SP.root_domain(x) for x in explicites if "." in x}
    if company_key(o.company) in keys or SP.root_domain(o.url or "") in keys:
        return "Ta liste", fiche.group(0) if fiche else None
    if fiche:
        return "Annuaire des entreprises", fiche.group(0)
    return "Proposée par l'IA (site vérifié)", None


def _contact(o: Offer) -> tuple[str, str]:
    """(destinataire, provenance) d'après ce que spontaneous.py et decideurs.py ont enregistré."""
    info = o.contact_info or {}
    if info.get("email") and o.contact_email == info.get("email"):
        qui = f"{info.get('nom', '').strip()} ({info.get('role', '').strip()})".replace(" ()", "")
        if info.get("nature") == "deduite":
            prov = (f"Nommé sur {info.get('preuve_url')} ; adresse déduite du format {info.get('format')}, "
                    f"prouvé par l'adresse publiée {info.get('preuve_format')}")
        else:
            prov = f"Nommé sur {info.get('preuve_url')}, adresse publiée par la structure"
        return qui or "Dirigeant nommé sur le site", prov
    pub = _ligne(o.description, "Adresse publique")
    if "saisie par toi" in pub:
        return "Adresse que tu as saisie", "Saisie à la main"
    m = re.search(r"\(publiée sur (.+?)\)\s*$", pub)
    if o.contact_email and m:
        return "Adresse générique", f"Publiée sur {m.group(1)}"
    return ("Adresse générique", "") if o.contact_email else ("Aucune adresse trouvée", "")


def _statut(db: Session, o: Offer) -> str:
    from app.agents.decideurs import is_opposed
    a = o.application
    last = next((h for h in reversed(o.history) if h.to_status == OfferStatus.REJECTED), None)
    if o.status == OfferStatus.REJECTED and last and JAMAIS in (last.note or ""):
        return "opposition"
    if o.contact_email and is_opposed(o.contact_email):
        return "opposition"
    recus = db.scalars(select(InboxMessage.category).where(InboxMessage.offer_id == o.id)).all()
    if o.status in (OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED) or any(c not in ("ignore", "rebond") for c in recus):
        return "reponse"
    if "rebond" in recus and o.status != OfferStatus.APPLIED:
        return "rebond"
    if o.status == OfferStatus.APPLIED:
        return "relancee" if a is not None and a.followup_at else "envoyee"
    if o.status == OfferStatus.APPROVED:
        return "en_cours"
    if o.status == OfferStatus.DRAFT_READY:
        return "a_envoyer"
    if o.status in (OfferStatus.SCORED, OfferStatus.SCRAPED):
        return "a_rediger"
    if SP.waiting_for_address(o):
        return "adresse"
    if last and IGNOREE in (last.note or ""):
        return "ignoree"
    return "ecartee"


def cibles(db: Session) -> list[Cible]:
    explicites = [str(x) for x in SP.config().get("entreprises") or []]
    out = []
    for o in db.scalars(select(Offer).where(Offer.source == SP.SOURCE).order_by(Offer.scraped_at.desc())).all():
        origine, fiche = _origine(o, explicites)
        qui, prov = _contact(o)
        note = None
        if o.score and isinstance(o.score.breakdown, dict):
            n = (o.score.breakdown.get("spontanee") or {}).get("note")
            note = int(n) // 2 if isinstance(n, (int, float)) else None
        out.append(Cible(offer=o, statut=_statut(db, o), origine=origine, adresse=o.contact_email, destinataire=qui,
                         provenance=prov, raison=_ligne(o.description, "Raison du contact"), note=note, fiche_annuaire=fiche))
    return out


def compter(liste: list[Cible]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in liste:
        out[c.statut] = out.get(c.statut, 0) + 1
    return out


# ───────────────────────── Actions ─────────────────────────

def ignorer(db: Session, o: Offer) -> None:
    """La structure sort de la liste ; elle ne sera pas recontactée (spontaneous._known la connaît déjà)."""
    if o.status in (OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
        raise ValueError("Candidature déjà envoyée : rien à ignorer.")
    o.set_status(OfferStatus.REJECTED, IGNOREE, force=True)
    db.flush()


def ne_plus_contacter(db: Session, o: Offer) -> list[str]:
    """Opposition définitive (data/oppositions.json, comme un « stop » reçu) pour l'adresse retenue, l'adresse
    générique et la personne nommée ; plus aucun envoi ni relance. Renvoie les adresses bloquées."""
    from app.agents import decideurs
    info = o.contact_info or {}
    domaine = SP.root_domain(o.url or "")
    adresses = [x for x in dict.fromkeys([o.contact_email, info.get("email"), info.get("generique")]) if x]
    nom = (info.get("nom") or "").strip()
    prenom, _, nom_famille = nom.partition(" ")
    for adr in adresses:
        decideurs.record_opposition(adr, domaine if nom_famille else "", prenom if nom_famille else "", nom_famille)
    if not adresses and nom_famille:
        decideurs.record_opposition("", domaine, prenom, nom_famille)
    a = o.application
    if a is not None:
        a.auto_send_at = None                             # envoi automatique programmé : annulé
        a.followup_note = a.followup_note or "Plus de relance : opposition enregistrée"   # relances.py l'exclut
    if o.status not in (OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
        o.set_status(OfferStatus.REJECTED, JAMAIS, force=True)
    db.flush()
    return adresses
