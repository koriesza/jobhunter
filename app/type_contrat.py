"""Type de contrat d'une offre : « Stage », « Alternance » — lu dans le champ structuré de l'ATS
ou détecté dans le texte de l'annonce quand la source ne le donne pas (extraits Jooble/Adzuna,
alertes email… : « Type de recrutement : Stage » dans une annonce de CDI bien relue).

`normaliser` ramène un champ structuré sur « Stage » / « Alternance » (« Intern » de Lever vaut
« Stage ») ; `detecter` cherche des indices FORTS dans un texte libre (un mot isolé ne suffit
jamais : une annonce de CDI parle souvent de « stage » ou d'« alternants à encadrer ») ;
`exclu` dit si un type détecté est refusé par criteres.yaml (contrat.refuses ou exclusions_titre).
"""
from __future__ import annotations

import re
import unicodedata

_STAGE = ("intern", "internship", "stage", "stagiaire", "praktikum", "praktikant", "trainee")
_ALTERNANCE = ("apprentice", "apprenticeship", "alternance", "apprentissage", "professionnalisation",
               "dual studies", "duales studium")

# Mots d'un type détecté qui rendent le rejet possible via exclusions_titre
MOTS = {"Stage": ("stage", "stagiaire", "internship", "intern"),
        "Alternance": ("alternance", "alternant", "apprenti", "apprentissage")}


def _norm(s: str | None) -> str:
    s = re.sub(r"[’‘ʼ`´]", "'", s or "")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def _mot(c: str, mot: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(mot)}(?![a-z0-9])", c))


def normaliser(contrat: str | None) -> str | None:
    """Champ structuré d'un ATS -> « Stage » | « Alternance » | None (inchangé sinon)."""
    c = _norm(contrat)
    if not c:
        return None
    if any(_mot(c, m) for m in _STAGE):
        return "Stage"
    if any(_mot(c, m) for m in _ALTERNANCE):
        return "Alternance"
    return None


# ───────────────────────── Détection dans le texte de l'annonce ─────────────────────────

_LABEL = (r"(?:type de (?:contrat|poste|recrutement|emploi)|nature du contrat|contract type|employment type|"
          r"job type|type d'emploi|contrat)")

_STAGE_INDICES = [
    rf"{_LABEL}\s*:\s*(?:stage|internship|intern|stagiaire|praktikum)",
    r"duree du stage", r"objet du stage", r"objectifs? du stage", r"sujet de stage", r"offre de stage",
    r"convention de stage", r"gratification de stage",
    r"rapport de stage", r"stage conventionne",
    r"this internship", r"internship (?:position|program|programme|offer|duration|period)",
    r"duration of the internship", r"\d+[- ]month internship",
    r"pflichtpraktikum", r"praktikumsdauer", r"im rahmen (?:eines|deines|ihres) praktikums",
]
_ALTERNANCE_INDICES = [
    rf"{_LABEL}\s*:\s*(?:alternance|apprentissage|apprenticeship|contrat de professionnalisation)",
    r"contrat d'apprentissage", r"contrat de professionnalisation",
    r"rythme (?:d'alternance|ecole ?/ ?entreprise)", r"(?:poste|contrat|formation|recrutement|mission|offre) en alternance",
    r"apprenticeship (?:position|program|programme)",
]

# « Pas d’alternance possible », « keine Praktikumsdauer »… : l'indice est ignoré
_NEGATION = ("pas d'", "pas de", "aucun", "aucune", "non ", "ni ", "sans ", "not ", "no ", "kein", "keine")


def _texte(texte: str | None) -> str:
    s = re.sub(r"[’‘ʼ`´]", "'", texte or "")
    s = s.replace("‎", "").replace(" ", " ")   # marque de gauche-à-droite et espace insécable
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def _negue(t: str, pos: int) -> bool:
    fenetre = t[max(0, pos - 25):pos]
    return any(n in fenetre for n in _NEGATION)


def detecter(texte: str | None) -> tuple[str, str] | None:
    """(« Stage » | « Alternance », extrait de 80 caractères max autour de l'indice) ou None.

    Indices forts seulement : un mot isolé (« stage », « 6 mois », « intern » seuls) ne suffit
    jamais. Si plusieurs types sont détectés, « Stage » l'emporte sur « Alternance »."""
    t = _texte(texte)
    if not t:
        return None
    for type_, indices in (("Stage", _STAGE_INDICES), ("Alternance", _ALTERNANCE_INDICES)):
        meilleur = None
        for indice in indices:
            for m in re.finditer(indice, t):
                if _negue(t, m.start()):
                    continue
                if meilleur is None or m.start() < meilleur[0]:
                    meilleur = (m.start(), m.end())
        if meilleur is not None:
            a = max(0, (meilleur[0] + meilleur[1]) // 2 - 40)
            return type_, t[a:min(len(t), a + 80)].strip()
    return None


def exclu(type_: str, criteres: dict) -> bool:
    """True si `type_` est refusé : présent dans contrat.refuses (comparaison normalisée :
    « Stage de fin d'études » contient « stage »), ou l'un de ses mots est dans exclusions_titre."""
    c = _norm(type_)
    if not c:
        return False
    refuges = [_norm(x) for x in (criteres.get("contrat") or {}).get("refuses", []) if _norm(x)]
    if any(_mot(c, r) or _mot(r, c) for r in refuges):
        return True
    exclusions = [_norm(w) for w in criteres.get("exclusions_titre", []) if _norm(w)]
    return any(_mot(e, mot) for mot in MOTS.get(type_, ()) for e in exclusions)
