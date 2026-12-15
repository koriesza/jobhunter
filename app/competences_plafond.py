"""Annonces plafonnées à 65 : vérification des compétences critiques manquantes et reprise des notes.

Le recalcul se fait en Python, sans appel à l'IA, et ne change jamais le statut d'une annonce : les annonces
repassées au-dessus du seuil sont proposées à part avant toute rédaction.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import reglages, suivi
from app.agents import dedup
from app.agents.scorer import explain
from app.ats import (
    EN_FR,
    STOP,
    _equivalents,
    _norm,
    _stem,
    is_language_term,
    parties,
    profile_corpus,
    profile_skills,
    proven_composite,
)
from app.config import get_settings, load_criteres
from app.matching import GEO_WORDS, REGION_WORDS, company_key, is_unknown_company
from app.models import Offer, OfferStatus, Score
from app.profile import get_profile

# Diplômes et années d'expérience (sur le texte normalisé)
_DIPLOME_EXP_RE = re.compile(
    r"(?:^masters?\b|\bbac\b|\bmba\b|\bbts\b|\bdiplome(?:e?s?)?\b|\becoles?\b"
    r"|\b\d+\+?\s*ans?\b|\b\d+\+?\s*year\b|\byears\b|\bdegrees?\b)"
)

# Outils contenant « manager » ou « master » qui restent des compétences à part entière
_OUTILS_GARDES_RE = re.compile(
    r"\b(?:tag manager|ads? manager|campaign manager|business manager|scrum master)\b"
)

# Intitulés de poste (mots entiers sur le texte normalisé)
_POSTE_MOTS = (
    "manager", "owner", "engineer", "ingenieur", "ingenieure", "responsable",
    "directeur", "directrice", "director", "consultant", "consultante",
    "developer", "developpeur", "developpeuse", "specialist", "specialiste",
    "officer", "founder", "hacker", "marketer", "associate", "analyst",
    "assistant", "assistante", "alternant", "alternante", "stagiaire",
)
_POSTES_RE = re.compile(
    r"(?:\b(?:" + "|".join(_POSTE_MOTS) + r")s?\b"
    r"|\bhead of\b|\w lead$"
    r"|\bcheff?e? de\b"
    r"|\bcharge(?:e|[./\s]+e)?\s+(?:de|d)\b)"
)

# Symboles monétaires (vérifiés sur le texte brut : _norm supprime € / £ et remplace $ par un espace)
_MONNAIES = "€$£"

_NIVEAU_VAGUE = (
    r"(?:junior|confirme(?:e|\s+e)?|senior|experimente(?:e|\s+e)?|debutant(?:e|\s+e)?|mid(?:\s+level)?)"
)

# Termes hors compétence sur le texte normalisé : rémunération, avantages, tailles d'équipe, formules vagues
_HORS_SUJET_RE = re.compile(
    r"(?:"
    r"\beuros?\b|\bdollars?\b|\b\d{2,}\s*k\b|\b\d+(?:\.\d+)?\s*[mk]\+?\s+(?:in\s+)?revenues?\b"
    r"|\bsalaires?\b|\bsalar(?:y|ies)\b|\bremunerations?\b|\bbonus(?:es)?\b|\bcommissions?\b"
    r"|\bequity\s+based\b|\bbspce\b|\bstock\s+options?\b|\bchiffre\s+d\s+affaires?\b"
    r"|\b(?:paid|parental|paternal|maternal|maternity|paternity|annual|sick)\s+(?:[a-z]+\s+){0,4}leave\b"
    r"|\bpaid\s+time\s+off\b|\b(?:team|company)\s+retreats?\b|\bseminaires?\s+d\s+entreprise\b"
    r"|\b(?:tickets?|titres?|cartes?)\s+restaurants?\b|\bcheques?\s+(?:dejeuner|vacances)\b"
    r"|^mutuelle\b|\bmutuelle\s+(?:sante|prevoyance|d\s+entreprise|collective|familiale|prise\s+en\s+charge)\b"
    r"|\bconges?\b"
    r"|\bequipes?\s+de\s+(?:plus\s+de\s+|environ\s+)?\+?\d+\b"
    r"|\bteams?\s+of\s+(?:over\s+|around\s+|up\s+to\s+)?\+?\d+\b"
    r"|\b\d+\+?\s+(?:person|people|member)s?\s+team\b"
    r"|\bexperiences?\s+(?:confirmee?s?|significatives?|solides?|reussies?|similaires?|eprouvees?|averees?"
    r"|pertinentes?|demontrees?)\b"
    r"|\b(?:proven|solid|significant)\s+experience\b"
    rf"|^{_NIVEAU_VAGUE}(?:(?:[\s/]+|\s+(?:ou|et|or|and|a|to)\s+){_NIVEAU_VAGUE})*$"
    r"|\btrack\s+records?\b"
    r"|\bpermis\s+(?:de\s+conduire|[abcde])\b"
    r"|\bterms\s+of\s+(?:service|use)\b"
    r")"
)

# Contrats et rythmes (uniquement quand cela constitue tout le terme, seul ou accompagné d'un lieu)
_CONTRAT_RYTHME_RE = re.compile(
    r"\b(?:cdi|cdd|alternance|stage|interim|freelance"
    r"|(?:100\s+|full\s+)?remote(?:\s+first)?|(?:100\s+)?teletravail"
    r"|hybride?|temps\s+(?:plein|partiel)|(?:full|part)\s*time"
    r"|a\s+distance|presentiel|sur\s+site|on\s*site)\b"
)

# Lieux : villes, pays, régions (app.matching) + points cardinaux et zones fréquentes
_LIEUX = GEO_WORDS | REGION_WORDS | {
    "apac", "latam", "mena", "america", "amerique", "england", "angleterre",
    "royaume", "uni", "united", "kingdom", "states", "etats", "unis",
    "irlande", "ireland", "luxembourg", "autriche", "austria", "pologne", "poland",
    "suede", "sweden", "danemark", "denmark", "norvege", "norway", "finlande", "finland",
    "dublin", "zurich", "geneve", "geneva", "idf", "paca", "aura",
}
_POINTS_CARDINAUX = {
    "north", "south", "east", "west", "northern", "southern", "eastern", "western",
    "nord", "sud", "est", "ouest", "central", "centrale",
}
_LIEU_IGNORE = STOP | {"arrondissement", "arrondissements"}
_NUM_ORD_RE = re.compile(r"^\d+(?:er|ere|e|eme|ieme)?$")


@lru_cache(maxsize=50000)
def cle(terme: str) -> str:
    """Clé qui regroupe les écritures d'une même compétence (« KPI » = « KPIs », « AI » = « IA »…)."""
    t = _norm(terme or "")
    if not t:
        return ""
    canon = min(_equivalents(t))
    mots = []
    for mot in canon.split():
        trad = EN_FR.get(mot) or EN_FR.get(_stem(mot)) or mot
        mots.append(_stem(trad))
    return " ".join(mots)


def est_poste(terme: str) -> bool:
    """« Brand Partnerships Manager » : un intitulé de poste, pas une compétence (« Google Tag Manager » en est une)."""
    return bool(_POSTES_RE.search(_OUTILS_GARDES_RE.sub(" ", _norm(terme or ""))))


def _mots_hors_bruit_lieu(texte: str) -> list[str]:
    return [
        m for m in re.split(r"[\s/]+", texte)
        if m and m not in _LIEU_IGNORE and not _NUM_ORD_RE.match(m)
    ]


def _est_lieu(terme_norm: str) -> bool:
    """Vrai si tout le terme est un lieu (ville, pays ou région)."""
    mots = _mots_hors_bruit_lieu(terme_norm)
    return bool(mots) and any(m in _LIEUX for m in mots) and all(m in _LIEUX or m in _POINTS_CARDINAUX for m in mots)


def _est_contrat_ou_lieu(terme_norm: str) -> bool:
    """Vrai si tout le terme est un lieu, un contrat/rythme, ou un rythme avec un lieu (« Remote (Europe) »)."""
    if _est_lieu(terme_norm):
        return True
    if not _CONTRAT_RYTHME_RE.search(terme_norm):
        return False
    reste = _CONTRAT_RYTHME_RE.sub(" ", terme_norm)
    mots_reste = _mots_hors_bruit_lieu(reste)
    return not mots_reste or _est_lieu(reste)


def nom_de_l_entreprise(terme: str, entreprise: Optional[str]) -> bool:
    """Vrai si le terme est le nom de l'entreprise connue de l'annonce (« Coactis Santé » sur son offre)."""
    if is_unknown_company(entreprise):
        return False
    kt = company_key(terme)
    return bool(kt) and kt == company_key(entreprise)


@lru_cache(maxsize=50000)
def hors_competence(terme: str) -> bool:
    """Vrai si le terme n'est pas une compétence vérifiable (langue, diplôme, poste, salaire, lieu, contrat…)."""
    brut = (terme or "").strip()
    if not brut or len(brut) > 60 or any(c in brut for c in _MONNAIES):
        return True
    if is_language_term(brut):
        return True
    n = _norm(brut)
    if not n:
        return True
    if _DIPLOME_EXP_RE.search(n) or _HORS_SUJET_RE.search(n) or _est_contrat_ou_lieu(n):
        return True
    return est_poste(brut)


@dataclass(frozen=True)
class Profil:
    corpus: str
    competences: set[str]
    cles: set[str]
    memo: dict[str, bool] = field(default_factory=dict, compare=False, repr=False)


@lru_cache(maxsize=4)
def _memo_du_profil(corpus: str, competences: frozenset[str], cles: frozenset[str]) -> dict[str, bool]:
    return {}


def profil_actuel(en_plus: Iterable[str] = ()) -> Profil:
    """Profil maître actuel, complété par des compétences validées pas encore écrites sur disque."""
    p = get_profile()
    ajouts = [str(t).strip() for t in en_plus if str(t).strip()]
    corpus = profile_corpus(p)
    if ajouts:
        corpus = _norm(f"{corpus} {' '.join(ajouts)}")
    competences = profile_skills(p) | {n for t in ajouts if (n := _norm(t))}
    cles = {c for x in (*p.all_skills(), *ajouts) if (c := cle(x))}
    memo = _memo_du_profil(corpus, frozenset(competences), frozenset(cles))
    return Profil(corpus=corpus, competences=competences, cles=cles, memo=memo)


def _prouve(terme: str, profil: Profil) -> bool:
    if hors_competence(terme):
        return False
    if cle(terme) in profil.cles:
        return True
    # Ni équivalent, ni parties, ni mots tous au profil : proven_composite serait faux (il relit tout le profil)
    mots = _norm(terme).split()
    if len(_equivalents(" ".join(mots))) < 2 and len(parties(terme)) < 2 and not all(
            any(e in profil.competences for e in _equivalents(m)) for m in mots):
        return False
    return proven_composite(terme, profil.corpus, profil.competences)


def prouve(terme: str, profil: Profil) -> bool:
    """Vrai si le terme est une compétence prouvée par le profil (clé directe ou compétence composée)."""
    res = profil.memo.get(terme)
    if res is None:
        res = _prouve(terme, profil)
        profil.memo[terme] = res
    return res


def _criteres() -> dict[str, Any]:
    return load_criteres() or {}


def _poids(criteres: Optional[dict[str, Any]] = None) -> dict[str, int]:
    c = _criteres() if criteres is None else criteres
    return ((c.get("scoring") or {}).get("poids")) or {}


def seuil_acceptation(criteres: Optional[dict[str, Any]] = None) -> int:
    """Seuil de note minimal pour rédiger une candidature (criteres.yaml → scoring.seuil_acceptation)."""
    c = _criteres() if criteres is None else criteres
    return int(((c.get("scoring") or {}).get("seuil_acceptation")) or 70)


# ───────────────────────── Annonces plafonnées ─────────────────────────

@dataclass(frozen=True)
class Plafonnee:
    offer_id: int
    titre: str
    entreprise: str
    statut: OfferStatus
    note: int
    sans_plafond: int
    manquants: list[str]
    critiques: int


def plafonnees(s: Session) -> list[Plafonnee]:
    """Annonces dont la note est effectivement bloquée par le plafond de 65 (et non 50, 40 ou filtre dur)."""
    poids = _poids()
    lignes = s.execute(
        select(
            Offer.id,
            Offer.title,
            Offer.company,
            Offer.status,
            Score.total,
            Score.breakdown,
            Score.ats_keywords,
        )
        .join(Score, Score.offer_id == Offer.id)
        .where((Score.hard_filter_reason.is_(None)) | (Score.hard_filter_reason == ""))
    ).all()

    out: list[Plafonnee] = []
    for row in lignes:
        ex = explain(row, poids)
        if ex is None:
            continue
        plafonds = ex["plafonds"]
        if not plafonds or min(p["max"] for p in plafonds) != 65:
            continue
        critiques = sum(1 for k in (row.ats_keywords or []) if k.get("importance") == "critique")
        out.append(Plafonnee(
            offer_id=row.id,
            titre=row.title,
            entreprise=row.company,
            statut=row.status,
            note=ex["en_base"],
            sans_plafond=ex["brut"],
            manquants=list(ex["critiques_manquants"]),
            critiques=critiques,
        ))
    out.sort(key=lambda p: (-p.sans_plafond, -p.offer_id))
    return out


# ───────────────────────── Compétences proposées ─────────────────────────

@dataclass(frozen=True)
class Proposition:
    cle: str
    terme: str
    annonces: int
    exemples: list[Plafonnee]
    utilite: float


def propositions(liste: Iterable[Plafonnee], profil: Profil, decidees: set[str]) -> list[Proposition]:
    """Compétences critiques manquantes à vérifier, classées par utilité pour lever les plafonds à 65."""
    ecritures: dict[str, dict[str, int]] = defaultdict(dict)
    annonces: dict[str, int] = defaultdict(int)
    exemples: dict[str, list[Plafonnee]] = defaultdict(list)
    utilite: dict[str, float] = defaultdict(float)

    for p in liste:
        non_prouves = sum(1 for t in p.manquants if not prouve(t, profil))
        if non_prouves <= p.critiques // 2:
            continue
        besoin = max(1, non_prouves - p.critiques // 2)
        poids_annonce = 1.0 / besoin
        vues_annonce: set[str] = set()
        for brut in p.manquants:
            terme = (brut or "").strip()
            if hors_competence(terme) or nom_de_l_entreprise(terme, p.entreprise) or prouve(terme, profil):
                continue
            k = cle(terme)
            if not k or k in decidees or k in vues_annonce:
                continue
            vues_annonce.add(k)
            ecritures[k][terme] = ecritures[k].get(terme, 0) + 1
            annonces[k] += 1
            utilite[k] += poids_annonce
            if len(exemples[k]) < 3:
                exemples[k].append(p)

    out = [
        Proposition(
            cle=k,
            terme=max(ecritures[k].items(), key=lambda kv: kv[1])[0],
            annonces=annonces[k],
            exemples=exemples[k],
            utilite=utilite[k],
        )
        for k in annonces
    ]
    out.sort(key=lambda prop: (-round(prop.utilite, 9), -prop.annonces, prop.cle))
    return out


# ───────────────────────── Choix enregistrés ─────────────────────────

def choix_path() -> Path:
    return get_settings().data_dir / "competences_verifiees.json"


def _vide() -> dict[str, Any]:
    return {"oui": {}, "non": {}, "dernier": None}


def lire_choix() -> dict[str, Any]:
    """Lit `data/competences_verifiees.json` (absent ou illisible → structure vide)."""
    try:
        brut = json.loads(choix_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _vide()
    if not isinstance(brut, dict):
        return _vide()
    oui = brut.get("oui")
    non = brut.get("non")
    dernier = brut.get("dernier")
    return {
        "oui": {str(k): str(v) for k, v in oui.items()} if isinstance(oui, dict) else {},
        "non": {str(k): str(v) for k, v in non.items()} if isinstance(non, dict) else {},
        "dernier": dernier if isinstance(dernier, dict) else None,
    }


def _ecrire_choix(data: dict[str, Any]) -> None:
    path = choix_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def enregistrer(decisions: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """Enregistre des choix `cle -> (terme, 'oui'|'non')`, en remplaçant tout choix précédent."""
    data = lire_choix()
    modifie = False
    for k, (terme, verdict) in decisions.items():
        if not k or verdict not in ("oui", "non"):
            continue
        data["oui"].pop(k, None)
        data["non"].pop(k, None)
        data[verdict][k] = terme
        modifie = True
    if modifie:
        _ecrire_choix(data)
    return data


def oublier(k: str) -> dict[str, Any]:
    """Efface le choix enregistré pour cette clé (redevient proposée)."""
    data = lire_choix()
    retire = (data["oui"].pop(k, None) is not None) | (data["non"].pop(k, None) is not None)
    if retire:
        _ecrire_choix(data)
    return data


# ───────────────────────── Reprise des notes ─────────────────────────

def recalculer(s: Session, profil: Profil, simuler: bool = False) -> list[dict[str, int]]:
    """Reprend les notes de toutes les annonces notées concernées par le profil, sans changer leur statut."""
    poids = _poids()
    scores = s.scalars(
        select(Score).join(Offer, Score.offer_id == Offer.id).order_by(Score.offer_id)
    ).all()

    modifies: list[dict[str, int]] = []
    for score in scores:
        if explain(score, poids) is None:
            continue
        kws = score.ats_keywords or []
        nouveaux_idx = [
            i for i, k in enumerate(kws)
            if not k.get("present_dans_profil") and prouve(k.get("terme") or "", profil)
        ]
        if not nouveaux_idx:
            continue

        idx_set = set(nouveaux_idx)
        new_kws = [
            {**k, "present_dans_profil": True, "preuve_profil": "competences"} if i in idx_set else dict(k)
            for i, k in enumerate(kws)
        ]

        critiques_ajoutes = [
            kws[i]["terme"] for i in nouveaux_idx if kws[i].get("importance") == "critique"
        ]
        new_bd = score.breakdown
        if critiques_ajoutes:
            nb_critiques = sum(1 for k in kws if k.get("importance") == "critique")
            old_cs = score.breakdown["competences_stack"]
            note_ia = int(old_cs["note_ia"]) if "note_ia" in old_cs else int(old_cs["note"])
            justif_ia = (
                old_cs["justification_ia"]
                if "justification_ia" in old_cs
                else (old_cs.get("justification") or "")
            )
            ajoutees = list(old_cs.get("ajoutees") or [])
            for t in critiques_ajoutes:
                if t not in ajoutees:
                    ajoutees.append(t)
            note_actuelle = int(old_cs["note"])
            calculee = min(10, int(note_ia + 10 * len(ajoutees) / nb_critiques + 0.5))
            note = max(note_actuelle, calculee)
            if note != note_ia:
                phrase = f"Note relevée de {note_ia} à {note} : compétences validées ({', '.join(ajoutees)})."
                justification = f"{justif_ia} {phrase}" if justif_ia else phrase
            else:
                justification = justif_ia
            new_cs = {
                **old_cs,
                "note": note,
                "justification": justification,
                "note_ia": note_ia,
                "justification_ia": justif_ia,
                "ajoutees": ajoutees,
            }
            new_bd = {**score.breakdown, "competences_stack": new_cs}

        simule = SimpleNamespace(total=score.total, breakdown=new_bd, ats_keywords=new_kws)
        ex_apres = explain(simule, poids)
        assert ex_apres is not None
        avant = score.total
        apres = max(avant, ex_apres["calcule"])      # poids changés depuis : valider ne fait jamais baisser

        if not simuler:
            score.ats_keywords = new_kws
            if critiques_ajoutes:
                score.breakdown = new_bd
            score.total = apres

        modifies.append({"id": score.offer_id, "avant": avant, "apres": apres})
    return modifies


def terminer(s: Session) -> dict[str, Any]:
    """Ajoute les compétences validées au profil, reprend les notes, valide en base puis vide « oui »."""
    choix = lire_choix()
    termes_oui = list(choix["oui"].values())
    ajoutees = reglages.add_competences(termes_oui) if termes_oui else []
    seuil = seuil_acceptation()
    revues = recalculer(s, profil_actuel())
    s.commit()

    dernier = {
        "le": datetime.now(timezone.utc).isoformat(),
        "ajoutees": ajoutees,
        "revues": len(revues),
        "montees": sum(1 for r in revues if r["apres"] > r["avant"]),
        "seuil": sum(1 for r in revues if r["avant"] < seuil <= r["apres"]),
    }
    choix["oui"] = {}
    choix["dernier"] = dernier
    _ecrire_choix(choix)
    return dernier


def a_rediger(s: Session) -> list[Offer]:
    """Annonces rejetées automatiquement repassées au-dessus du seuil grâce au recalcul (date limite valide)."""
    seuil = seuil_acceptation()
    offres = s.scalars(
        select(Offer)
        .join(Score, Score.offer_id == Offer.id)
        .options(selectinload(Offer.score), selectinload(Offer.application), selectinload(Offer.history))
        .where(
            Offer.status == OfferStatus.REJECTED,
            Score.total >= seuil,
            (Score.hard_filter_reason.is_(None)) | (Score.hard_filter_reason == ""),
        )
    ).all()
    out = [
        o for o in offres
        if o.application is None
        and o.score is not None
        and not o.score.hard_filter_reason
        and dedup.auto_rejected(o)
        and isinstance(o.score.breakdown, dict)
        and bool((o.score.breakdown.get("competences_stack") or {}).get("ajoutees"))
        and not suivi.deadline_passed(o)
    ]
    out.sort(key=lambda o: (-o.score.total, -o.id))
    return out


def rediger(s: Session, ids: Iterable[int]) -> list[int]:
    """Passe en SCORED les offres demandées qui font partie de `a_rediger` ; retourne leurs identifiants."""
    demandes = set(ids)
    if not demandes:
        return []
    faites: list[int] = []
    for o in a_rediger(s):
        if o.id in demandes:
            o.set_status(
                OfferStatus.SCORED,
                "compétences validées : candidature à rédiger",
                force=True,
            )
            faites.append(o.id)
    if faites:
        s.commit()
    return faites
