"""Historique des refus d'employeurs et classement de leurs raisons.

Règle d'or : on ne devine jamais une raison. Si l'email n'en donne pas (ou si la citation
renvoyée par l'IA ne figure pas dans le texte), le motif reste « non_precise » (Motif non donné).
Ce module n'importe jamais `app.agents.inbox` (qui l'importe).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Optional
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Application, Offer, OfferStatus

MOTIFS: dict[str, str] = {            # clé -> libellé, dans l'ordre d'affichage à égalité
    "experience": "Expérience insuffisante",
    "autre_candidat": "Autre candidat retenu",
    "competences": "Profil ou compétences",
    "langue": "Langue",
    "lieu": "Lieu ou mobilité",
    "salaire": "Salaire",
    "poste_ferme": "Poste pourvu ou annulé",
    "autre": "Autre raison",
    "non_precise": "Motif non donné",
}

_ORDRE_MOTIFS: dict[str, int] = {cle: idx for idx, cle in enumerate(MOTIFS)}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MIN_DT = datetime.min.replace(tzinfo=timezone.utc)
DEBUT_UTILE = 1500     # caractères lus pour trouver la raison
_NOTE_DEFAUT = "refus de l'employeur"

# Règles essayées dans cet ordre sur chaque phrase normalisée (règle 1 sur toutes les phrases, puis règle 2…)
_REGLES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "experience",
        re.compile(
            r"\b(?:"
            r"more experienced|more senior"
            r"|plus experimentee?s?|plus seniors?"
            r"|plus d[' ]?experience|manque d[' ]?experience"
            r"|experience insuffisant\w*"
            r"|not (?:have )?enough experience|lack of experience"
            r")\b"
            r"|^(?=.*\b(?:pas|insuffisant\w*)\b).*\bexperience (?:que nous recherchons|requise)\b"
        ),
    ),
    (
        "langue",
        re.compile(
            r"\b(?:"
            r"niveau (?:d[' ]?|de |en )?(?:anglais|allemand|espagnol|italien|neerlandais|langues?)"
            r"|fluent|native speakers?|langue maternelle"
            r")\b"
        ),
    ),
    (
        "lieu",
        re.compile(
            r"\b(?:"
            r"localisation|eloignement|distance geographique|mobilite geographique"
            r"|(?:be|candidates?|someone|profiles?) based in|relocat\w*|trop loin|proximite geographique"
            r")\b"
        ),
    ),
    (
        "salaire",
        re.compile(
            r"\b(?:"
            r"pretentions? salariales?|salary expectations?"
            r"|(?:depass\w*|hors|au-dela|superieur\w*|exceed\w*|above|beyond)\b.{0,40}\b(?:budgets?|remunerations?)"
            r")\b"
        ),
    ),
    (
        "poste_ferme",
        re.compile(
            r"\b(?:"
            r"poste (?:a ete |est |deja |desormais |maintenant |actuellement )*"
            r"(?:pourvue?s?|annulee?s?|suspendue?s?|gelee?s?|fermee?s?)"
            r"|recrutement (?:a ete |est |deja |desormais )*(?:annule|suspendu|gele)"
            r"|position has been (?:filled|closed|cancelled|canceled|put on hold)"
            r"|role has been (?:filled|closed|cancelled|canceled|put on hold)"
            r"|no longer (?:open|available)"
            r"|offre (?:n[' ]?est )?plus (?:en ligne|disponible)"
            r"|absente du site"
            r")\b"
        ),
    ),
    (
        "autre_candidat",
        re.compile(
            r"\b(?:"
            r"autres? candidat(?:e?s?|ures?(?=.*\b(?:mieux|correspond\w*|proches?|retenue?s?)\b))"
            r"|other candidates?|another candidate|candidates? whose"
            r"|better (?:match|suited|fit)"
            r"|candidate?s? (?:dont|correspondante?s?)"
            r")\b"
        ),
    ),
    (
        "competences",
        re.compile(
            r"\b(?:"
            r"ne correspond(?:ent|ait|aient)?|correspond(?:ent)? pas"
            r"|not a (?:good |strong )?(?:match|fit)"
            r")\b"
            # « vos compétences sont remarquables » n'est pas une raison : il faut une négation ou une comparaison
            r"|^(?=.*\b(?:pas|manque\w*|insuffisant\w*|mieux|davantage|not|lack\w*|better)\b)"
            r".*\b(?:competences|qualifications|skills|adequation)\b"
        ),
    ),
)


def _norm(texte: Optional[str]) -> str:
    """Normalise un texte : NFKD, ASCII, minuscules et espaces regroupés."""
    s = (texte or "").translate({0x2018: "'", 0x2019: "'"})
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def _nettoyer_detail(texte: Optional[str], limite: int = 300) -> str:
    """Nettoie les espaces d'une citation ou note et la borne à `limite` caractères."""
    return re.sub(r"\s+", " ", texte or "").strip()[:limite].rstrip()


def _decouper_phrases(texte: str) -> list[str]:
    """Retire les restes de CSS puis découpe un texte en phrases lisibles.

    Les sauts de ligne isolés au milieu d'une phrase sont ramenés à un espace ;
    on coupe uniquement sur les lignes vides et sur `.`, `!`, `?` suivis d'un espace.
    """
    propre = texte.replace("\r\n", "\n").replace("\r", "\n")
    for _ in range(2):
        propre = re.sub(r"\{[^{}]*\}", " ", propre)
    phrases: list[str] = []
    for bloc in re.split(r"\n\s*\n", propre):
        ligne = re.sub(r"\s+", " ", bloc).strip()
        if not ligne:
            continue
        for phrase in re.split(r"(?<=[.!?])\s+", ligne):
            p = phrase.strip()
            if p:
                phrases.append(p)
    return phrases


def motif_par_mots_cles(texte: Optional[str]) -> tuple[str, Optional[str]]:
    """Détecte un motif de refus explicite par mots-clés et renvoie `(motif, phrase[:300])`.

    Renvoie `("non_precise", None)` si le texte est vide ou ne contient aucune raison explicite.
    """
    if not texte or not texte.strip():
        return "non_precise", None
    couples, lus = [], 0
    for p in _decouper_phrases(texte):
        couples.append((p, _norm(p)))
        lus += len(p)
        if lus > DEBUT_UTILE:          # la suite : signature, offres suggérées, mentions légales
            break
    if not couples:
        return "non_precise", None
    for motif, regex in _REGLES:
        for phrase, norme in couples:
            if regex.search(norme):
                return motif, _nettoyer_detail(phrase)
    return "non_precise", None


def citation_presente(citation: Optional[str], texte: Optional[str]) -> bool:
    """True si la citation normalisée fait au moins 8 caractères et figure dans le texte."""
    c = _norm(citation)
    return len(c) >= 8 and c in _norm(texte)


def retenir(
    motif_ia: Optional[str], citation_ia: Optional[str], texte: str
) -> tuple[str, Optional[str]]:
    """Retient la raison donnée par l'IA seulement si sa citation est vraiment dans l'email.

    Sinon, se replie sur `motif_par_mots_cles(texte)`.
    """
    if motif_ia in MOTIFS and motif_ia != "non_precise" and citation_presente(citation_ia, texte):
        return motif_ia, _nettoyer_detail(citation_ia)
    return motif_par_mots_cles(texte)


def _utc(d: Optional[datetime]) -> Optional[datetime]:
    """Ramène un datetime en UTC (un datetime sans fuseau est supposé UTC)."""
    if d is None:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _motif_depuis_note(note: Optional[str]) -> tuple[str, Optional[str]]:
    """Déduit `(motif, detail)` à partir d'une note d'historique, hors note par défaut."""
    propre = (note or "").strip()
    if not propre:
        return "non_precise", None
    norme = _norm(propre)
    if norme == _NOTE_DEFAUT:
        return "non_precise", None
    if norme.startswith("refus recu par email"):
        return motif_par_mots_cles(propre)
    motif, _ = motif_par_mots_cles(propre)
    return ("autre" if motif == "non_precise" else motif), _nettoyer_detail(propre)


@dataclass(frozen=True)
class Refus:
    """Un refus d'employeur prêt pour l'affichage sur le tableau de bord."""

    offer_id: int
    poste: str
    entreprise: str
    le: Optional[datetime]
    jours: Optional[int]
    motif: str
    libelle: str
    detail: Optional[str]
    apres_entretien: bool


def historique(s: Session) -> list[Refus]:
    """Liste tous les refus d'employeurs (avec candidature), du plus récent au plus ancien.

    Lecture seule : ne modifie jamais la base. Les entrées sans date sont placées en fin.
    """
    offres = s.scalars(
        select(Offer)
        .join(Application)
        .where(Offer.status == OfferStatus.EMPLOYER_REJECTED)
        .options(
            selectinload(Offer.application),
            selectinload(Offer.messages),
            selectinload(Offer.history),
        )
    ).all()

    resultat: list[Refus] = []
    for o in offres:
        a = o.application
        if a is None:
            continue

        refus_msgs = [m for m in (o.messages or []) if m.category == "refus"]
        msg = (
            max(
                refus_msgs,
                key=lambda m: (
                    _utc(m.received_at) or _MIN_DT,
                    _utc(m.processed_at) or _MIN_DT,
                    m.id or 0,
                ),
            )
            if refus_msgs
            else None
        )

        hist_all = list(o.history or [])
        refus_hists = [
            (i, h)
            for i, h in enumerate(hist_all)
            if h.to_status == OfferStatus.EMPLOYER_REJECTED
            and h.from_status != OfferStatus.EMPLOYER_REJECTED
        ]
        hist = (
            max(
                refus_hists,
                key=lambda item: (_utc(item[1].at) or _MIN_DT, item[1].id or item[0]),
            )[1]
            if refus_hists
            else None
        )

        le = (
            (_utc(msg.received_at) if msg and msg.received_at else None)
            or (_utc(hist.at) if hist and hist.at else None)
            or _utc(a.response_at)
        )

        envoyee = _utc(a.applied_at)
        jours = max(0, (le - envoyee).days) if (le is not None and envoyee is not None) else None

        if a.refus_motif in MOTIFS:
            motif = a.refus_motif
            detail = a.refus_detail or None
        elif msg is not None and (msg.body or "").strip():
            motif, detail = motif_par_mots_cles(msg.body)
        else:
            motif, detail = _motif_depuis_note(hist.note if hist else None)

        passages_applied = [
            (_utc(h.at) or _MIN_DT, h.id if h.id is not None else i)
            for i, h in enumerate(hist_all)
            if h.to_status == OfferStatus.APPLIED and h.from_status != OfferStatus.APPLIED
        ]
        dernier_applied = max(passages_applied) if passages_applied else None
        apres_entretien = bool(a.interview_at) or any(
            h.to_status == OfferStatus.INTERVIEW
            and (
                dernier_applied is None
                or (_utc(h.at) or _MIN_DT, h.id if h.id is not None else i) > dernier_applied
            )
            for i, h in enumerate(hist_all)
        )

        resultat.append(
            Refus(
                offer_id=o.id,
                poste=o.title,
                entreprise=o.company,
                le=le,
                jours=jours,
                motif=motif,
                libelle=MOTIFS[motif],
                detail=detail,
                apres_entretien=apres_entretien,
            )
        )

    resultat.sort(
        key=lambda r: (
            r.le is None,
            -((r.le - _EPOCH).total_seconds()) if r.le is not None else 0.0,
            -r.offer_id,
        )
    )
    return resultat


def par_motif(refus: list[Refus]) -> list[tuple[str, str, int]]:
    """Compte les refus par raison : plus fréquent d'abord, ordre de MOTIFS à égalité.

    Seuls les motifs présents (nombre > 0) sont retournés, et `non_precise` est toujours dernier.
    """
    comptes: dict[str, int] = {}
    for r in refus:
        cle = r.motif if r.motif in MOTIFS else "non_precise"
        comptes[cle] = comptes.get(cle, 0) + 1
    cles = sorted(
        comptes,
        key=lambda c: (c == "non_precise", -comptes[c], _ORDRE_MOTIFS[c]),
    )
    return [(c, MOTIFS[c], comptes[c]) for c in cles]
