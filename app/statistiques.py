"""Statistiques de recherche d'emploi : candidatures, réponses, délais, par période et par site.

Lecture seule : aucune colonne ajoutée, aucun statut modifié. Toutes les dates sont ramenées à l'heure de Paris.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import statistics
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, InboxMessage, Offer, OfferStatus, StatusHistory
from app.suivi import PARIS, SENT_STATUSES

PAR = {"jour": "Par jour", "semaine": "Par semaine", "mois": "Par mois"}
FENETRE = {"jour": (14, 30), "semaine": (8, 26), "mois": (6, 24)}   # (minimum, maximum) de périodes affichées

MESURES = [
    ("envoyees", "Candidatures envoyées"),
    ("accuses", "Accusés de réception"),
    ("entretiens", "Entretiens obtenus"),
    ("refus", "Refus reçus"),
    ("relances", "Relances envoyées"),
    ("trouvees", "Offres trouvées"),
]

_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS = (
    "", "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)
_MOIS_COURTS = (
    "", "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc.",
)

_SOURCES = {
    "manual": "Ajoutée à la main",
    "spontanee": "Candidature spontanée",
    "vie": "VIE (Business France)",
    "labonneboite": "La Bonne Boîte",
    "wttj": "Welcome to the Jungle",
    "france_travail": "France Travail",
    "apec": "APEC",
    "linkedin": "LinkedIn",
    "indeed": "Indeed",
    "hellowork": "HelloWork",
    "smartrecruiters": "SmartRecruiters",
}


def _utc(d: datetime) -> datetime:
    """Ramène un datetime en UTC (un datetime sans fuseau est considéré UTC)."""
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def jour_paris(d: Optional[datetime]) -> Optional[date]:
    """Convertit un datetime (UTC si sans fuseau) en date à l'heure de Paris."""
    return None if d is None else _utc(d).astimezone(PARIS).date()


@dataclass(frozen=True)
class Candidature:
    offer_id: int
    source: str
    statut: OfferStatus
    envoyee: date
    accuse: Optional[date] = None         # 1er accusé de réception reçu
    entretien: Optional[date] = None      # entretien (ou test, ou proposition) obtenu
    refus: Optional[date] = None          # refus de l'employeur
    relance: Optional[date] = None
    delai_reponse: Optional[int] = None   # jours entre l'envoi et la 1re réponse (refus ou entretien)


@dataclass(frozen=True)
class Donnees:
    candidatures: list[Candidature]
    offres_trouvees: list[date]           # une date par offre (Offer.scraped_at)


def collecter(s: Session) -> Donnees:
    """Charge uniquement les colonnes utiles pour les statistiques (sans les descriptions d'offres)."""
    offres_trouvees = [
        j for d in s.scalars(select(Offer.scraped_at)).all()
        if (j := jour_paris(d)) is not None
    ]
    lignes = s.execute(
        select(
            Offer.id,
            Offer.source,
            Offer.status,
            Application.applied_at,
            Application.response_at,
            Application.followup_at,
        )
        .join(Application, Application.offer_id == Offer.id)
        .where(Offer.status.in_(SENT_STATUSES), Application.applied_at.is_not(None))
    ).all()
    if not lignes:
        return Donnees(candidatures=[], offres_trouvees=offres_trouvees)

    ids = [r[0] for r in lignes]
    messages: dict[int, list[tuple[str, datetime]]] = defaultdict(list)
    for oid, cat, rec, proc in s.execute(
        select(
            InboxMessage.offer_id,
            InboxMessage.category,
            InboxMessage.received_at,
            InboxMessage.processed_at,
        ).where(
            InboxMessage.offer_id.in_(ids),
            InboxMessage.category.in_(("accuse_reception", "refus")),
        )
    ).all():
        dt = rec or proc
        if oid is not None and dt is not None:
            messages[oid].append((cat, _utc(dt)))

    historique: dict[int, list[tuple[OfferStatus, OfferStatus, datetime, int]]] = defaultdict(list)
    for hid, oid, frm, to, at in s.execute(
        select(
            StatusHistory.id,
            StatusHistory.offer_id,
            StatusHistory.from_status,
            StatusHistory.to_status,
            StatusHistory.at,
        )
        .where(StatusHistory.offer_id.in_(ids))
        .order_by(StatusHistory.at, StatusHistory.id)
    ).all():
        if at is not None:
            historique[oid].append((frm, to, _utc(at), hid))

    candidatures: list[Candidature] = []
    for oid, source, statut, applied_at, response_at, followup_at in lignes:
        envoyee = jour_paris(applied_at)
        assert envoyee is not None
        msgs = messages.get(oid, ())
        hist = historique.get(oid, ())

        accuses = [dt for cat, dt in msgs if cat == "accuse_reception"]
        accuse = jour_paris(min(accuses)) if accuses else None

        refus: Optional[date] = None
        if statut == OfferStatus.EMPLOYER_REJECTED:
            refus_msgs = [dt for cat, dt in msgs if cat == "refus"]
            if refus_msgs:
                refus = jour_paris(max(refus_msgs))
            else:
                refus_hist = [
                    at for frm, to, at, _ in hist
                    if to == OfferStatus.EMPLOYER_REJECTED and frm != OfferStatus.EMPLOYER_REJECTED
                ]
                if refus_hist:
                    refus = jour_paris(max(refus_hist))
                else:
                    refus = jour_paris(response_at or applied_at)

        entretien: Optional[date] = None
        if statut in (OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
            passages_applied = [
                (at, hid) for frm, to, at, hid in hist
                if to == OfferStatus.APPLIED and frm != OfferStatus.APPLIED
            ]
            dernier_applied = max(passages_applied) if passages_applied else None
            entretiens_hist = [
                (at, hid) for _, to, at, hid in hist
                if to == OfferStatus.INTERVIEW
                and (dernier_applied is None or (at, hid) > dernier_applied)
            ]
            if entretiens_hist:
                entretien = jour_paris(min(entretiens_hist)[0])
            elif statut == OfferStatus.INTERVIEW:
                entretien = jour_paris(response_at or applied_at)

        reponses = [d for d in (entretien, refus) if d is not None]
        delai_reponse = max(0, (min(reponses) - envoyee).days) if reponses else None

        candidatures.append(Candidature(
            offer_id=oid,
            source=source,
            statut=statut,
            envoyee=envoyee,
            accuse=accuse,
            entretien=entretien,
            refus=refus,
            relance=jour_paris(followup_at),
            delai_reponse=delai_reponse,
        ))
    return Donnees(candidatures=candidatures, offres_trouvees=offres_trouvees)


# ───────────────────────── Périodes ─────────────────────────

def _verifier_par(par: str) -> None:
    if par not in PAR:
        raise ValueError(f"Période inconnue : {par}")


def debut_periode(d: date, par: str) -> date:
    """Premier jour de la période contenant `d` (le jour même, le lundi ou le 1er du mois)."""
    _verifier_par(par)
    if par == "jour":
        return d
    if par == "semaine":
        return d - timedelta(days=d.weekday())
    return d.replace(day=1)


def periode_precedente(debut: date, par: str) -> date:
    """Début de la période immédiatement antérieure à `debut`."""
    _verifier_par(par)
    if par == "jour":
        return debut - timedelta(days=1)
    if par == "semaine":
        return debut - timedelta(days=7)
    if debut.month == 1:
        return date(debut.year - 1, 12, 1)
    return date(debut.year, debut.month - 1, 1)


def _fin_periode(debut: date, par: str) -> date:
    """Dernier jour inclus de la période commençant à `debut`."""
    if par == "jour":
        return debut
    if par == "semaine":
        return debut + timedelta(days=6)
    if debut.month == 12:
        return date(debut.year, 12, 31)
    return date(debut.year, debut.month + 1, 1) - timedelta(days=1)


def _jour_num(n: int) -> str:
    return "1er" if n == 1 else str(n)


def libelle_court(debut: date, par: str) -> str:
    """Libellé court pour l'axe horizontal des graphiques."""
    _verifier_par(par)
    if par in ("jour", "semaine"):
        return f"{debut.day:02d}/{debut.month:02d}"
    return f"{_MOIS_COURTS[debut.month]} {debut.year % 100:02d}"


def libelle_long(debut: date, par: str) -> str:
    """Libellé complet en français (noms écrits en dur, sans dépendre de la locale du système)."""
    _verifier_par(par)
    if par == "jour":
        return f"{_JOURS[debut.weekday()]} {_jour_num(debut.day)} {_MOIS[debut.month]} {debut.year}"
    if par == "semaine":
        fin = debut + timedelta(days=6)
        if debut.month == fin.month:
            return f"semaine du {_jour_num(debut.day)} au {_jour_num(fin.day)} {_MOIS[fin.month]} {fin.year}"
        return (
            f"semaine du {_jour_num(debut.day)} {_MOIS[debut.month]} "
            f"au {_jour_num(fin.day)} {_MOIS[fin.month]} {fin.year}"
        )
    return f"{_MOIS[debut.month]} {debut.year}"


# ───────────────────────── Compteurs et bilans ─────────────────────────

def _dans(x: Optional[date], debut: Optional[date], fin: Optional[date]) -> bool:
    return x is not None and (debut is None or x >= debut) and (fin is None or x <= fin)


def compter(d: Donnees, debut: Optional[date], fin: Optional[date]) -> dict[str, int]:
    """Nombre d'événements par mesure avec `debut <= date <= fin` (bornes incluses ; None = pas de borne)."""
    return {
        "envoyees": sum(1 for c in d.candidatures if _dans(c.envoyee, debut, fin)),
        "accuses": sum(1 for c in d.candidatures if _dans(c.accuse, debut, fin)),
        "entretiens": sum(1 for c in d.candidatures if _dans(c.entretien, debut, fin)),
        "refus": sum(1 for c in d.candidatures if _dans(c.refus, debut, fin)),
        "relances": sum(1 for c in d.candidatures if _dans(c.relance, debut, fin)),
        "trouvees": sum(1 for x in d.offres_trouvees if _dans(x, debut, fin)),
    }


def resume(d: Donnees, aujourdhui: date) -> list[dict]:
    """Tableau « En bref » : aujourd'hui / cette semaine / ce mois / depuis le début et périodes d'avant."""
    hier = aujourdhui - timedelta(days=1)
    deb_sem = debut_periode(aujourdhui, "semaine")
    deb_sem_av = periode_precedente(deb_sem, "semaine")
    deb_mois = debut_periode(aujourdhui, "mois")
    deb_mois_av = periode_precedente(deb_mois, "mois")

    c_jour = compter(d, aujourdhui, aujourdhui)
    c_jour_av = compter(d, hier, hier)
    c_sem = compter(d, deb_sem, aujourdhui)
    c_sem_av = compter(d, deb_sem_av, deb_sem - timedelta(days=1))
    c_mois = compter(d, deb_mois, aujourdhui)
    c_mois_av = compter(d, deb_mois_av, deb_mois - timedelta(days=1))
    c_total = compter(d, None, None)

    return [
        {
            "cle": cle,
            "libelle": libelle,
            "jour": c_jour[cle],
            "jour_avant": c_jour_av[cle],
            "semaine": c_sem[cle],
            "semaine_avant": c_sem_av[cle],
            "mois": c_mois[cle],
            "mois_avant": c_mois_av[cle],
            "total": c_total[cle],
        }
        for cle, libelle in MESURES
    ]


def evolution(d: Donnees, par: str, aujourdhui: date) -> list[dict]:
    """Série de périodes consécutives, de la plus ancienne à celle d'aujourd'hui (comprise)."""
    _verifier_par(par)
    p_min, p_max = FENETRE[par]
    cur = debut_periode(aujourdhui, par)
    premiere = debut_periode(min(c.envoyee for c in d.candidatures), par) if d.candidatures else None

    debuts = [cur]
    p = cur
    while len(debuts) < p_max:
        if len(debuts) >= p_min and (premiere is None or p <= premiere):
            break
        p = periode_precedente(p, par)
        debuts.append(p)
    debuts.reverse()

    return [
        {
            "debut": deb,
            "court": libelle_court(deb, par),
            "long": libelle_long(deb, par),
            "en_cours": deb == cur,
            **compter(d, deb, _fin_periode(deb, par)),
        }
        for deb in debuts
    ]


def bilan(d: Donnees) -> dict:
    """État actuel de l'ensemble des candidatures envoyées."""
    attente = sum(1 for c in d.candidatures if c.statut == OfferStatus.APPLIED)
    entretiens = sum(1 for c in d.candidatures if c.statut == OfferStatus.INTERVIEW)
    refus = sum(1 for c in d.candidatures if c.statut == OfferStatus.EMPLOYER_REJECTED)
    total = attente + entretiens + refus
    reponses = entretiens + refus
    avec_entretien = sum(1 for c in d.candidatures if c.entretien is not None)
    delais = [c.delai_reponse for c in d.candidatures if c.delai_reponse is not None]
    return {
        "total": total,
        "attente": attente,
        "entretiens": entretiens,
        "refus": refus,
        "reponses": reponses,
        "taux_reponse": round(100 * reponses / total) if total else None,
        "taux_entretien": round(100 * avec_entretien / total) if total else None,
        "delai_median": round(statistics.median(delais)) if delais else None,
    }


def libelle_source(source: str) -> str:
    """Nom lisible d'une source d'offres (gère les alertes email « alerte_xxx »)."""
    if source.startswith("alerte_"):
        return f"{libelle_source(source[len('alerte_'):])} (alerte email)"
    if source in _SOURCES:
        return _SOURCES[source]
    return source.replace("_", " ").capitalize()


def par_source(d: Donnees) -> list[dict]:
    """Répartition des candidatures par site, triée par nombre d'envois décroissant puis libellé."""
    groupes: dict[str, list[Candidature]] = defaultdict(list)
    for c in d.candidatures:
        groupes[c.source].append(c)

    lignes = []
    for source, items in groupes.items():
        attente = sum(1 for c in items if c.statut == OfferStatus.APPLIED)
        entretiens = sum(1 for c in items if c.statut == OfferStatus.INTERVIEW)
        refus = sum(1 for c in items if c.statut == OfferStatus.EMPLOYER_REJECTED)
        envoyees = attente + entretiens + refus
        reponses = entretiens + refus
        lignes.append({
            "source": source,
            "libelle": libelle_source(source),
            "envoyees": envoyees,
            "attente": attente,
            "entretiens": entretiens,
            "refus": refus,
            "taux_reponse": round(100 * reponses / envoyees) if envoyees else None,
        })
    lignes.sort(key=lambda r: (-r["envoyees"], r["libelle"].lower()))
    return lignes
