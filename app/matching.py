"""Comparaison d'offres : « est-ce la même annonce publiée sur deux sites ? »

Utilisé par la déduplication inter-sources (app/agents/dedup.py) et par le complément des offres
partielles (app/agents/enrich.py). Règles volontairement prudentes : mieux vaut un doublon qui passe
que deux offres différentes fusionnées.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from app.geo import noms_geographiques


def norm(s: Optional[str]) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


# ───────────────────────── Entreprise ─────────────────────────

COMPANY_NOISE = {
    "sas", "sasu", "sa", "sarl", "eurl", "sca", "snc", "scop", "sci", "inc", "ltd", "llc", "gmbh", "bv", "ag",
    "co", "corp", "group", "groupe", "france", "the", "le", "la", "les", "l", "et", "and", "cie", "hq",
}
UNKNOWN_COMPANIES = {"", "entreprise non precisee", "confidentiel", "confidential", "entreprise confidentielle",
                     "enseigne non disponible"}


def company_tokens(name: Optional[str]) -> list[str]:
    toks = norm(name).split()
    kept = [t for t in toks if t not in COMPANY_NOISE]
    return kept or toks


def company_key(name: Optional[str]) -> str:
    return " ".join(company_tokens(name))


def is_unknown_company(name: Optional[str]) -> bool:
    return norm(name) in UNKNOWN_COMPANIES


def same_company(a: Optional[str], b: Optional[str]) -> bool:
    if is_unknown_company(a) or is_unknown_company(b):
        return False
    ka, kb = company_key(a), company_key(b)
    if ka == kb or ka.replace(" ", "") == kb.replace(" ", ""):
        return True
    ta, tb = set(ka.split()), set(kb.split())
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    # « Kerlab » et « Kerlab Technologies » : le nom court est entièrement contenu dans le long
    return bool(small) and small <= big and len("".join(small)) >= 4


# ───────────────────────── Intitulé ─────────────────────────

# Mots sans valeur pour distinguer deux postes. ATTENTION : « stage », « alternance », « senior »,
# « junior », « head », « lead » restent significatifs (un stage n'est pas le CDI du même intitulé).
TITLE_NOISE = {
    "h", "f", "m", "w", "x", "e", "hf", "fh", "mf", "fm", "hfx", "cdi", "cdd", "freelance", "interim", "temps", "plein",
    "partiel", "full", "time", "fulltime", "remote", "teletravail", "hybride", "hybrid", "distance", "en", "de",
    "du", "des", "d", "l", "la", "le", "les", "et", "a", "au", "aux", "pour", "the", "of", "and", "in", "at",
    "with", "sur", "un", "une", "poste", "job", "offre", "emploi", "nouveau", "urgent",
}
# Lieux souvent écrits dans l'intitulé (« Growth Manager - Rennes », « Business Developer Germany ») :
# retirés avant comparaison, mais deux intitulés qui citent deux lieux différents sont deux offres.
GEO_WORDS = {
    "france", "rennes", "paris", "nantes", "vannes", "lorient", "brest", "lyon", "lille", "bordeaux", "toulouse",
    "marseille", "nice", "montpellier", "strasbourg", "grenoble", "bretagne", "germany", "allemagne", "deutschland",
    "spain", "espagne", "italy", "italie", "uk", "london", "londres", "berlin", "munich", "madrid", "barcelona",
    "barcelone", "milan", "amsterdam", "netherlands", "belgium", "belgique", "bruxelles", "brussels", "europe",
    "emea", "dach", "benelux", "nordics", "us", "usa", "canada", "suisse", "switzerland", "portugal", "lisbon",
}


def _stem(t: str) -> str:
    if len(t) > 4 and t.endswith("ee"):      # chargée -> charge
        return t[:-1]
    if len(t) > 5 and t.endswith("euse"):    # vendeuse -> vendeur
        return t[:-4] + "eur"
    if len(t) > 5 and t.endswith("ale"):     # commerciale -> commercial, digitale -> digital
        return t[:-1]
    return t


def title_tokens(title: Optional[str], extra_noise: Iterable[str] = ()) -> set[str]:
    noise = TITLE_NOISE | set(extra_noise)
    return {_stem(t) for t in norm(title).split() if t not in noise and not t.isdigit()}


def title_similarity(a: Optional[str], b: Optional[str], extra_noise: Iterable[str] = ()) -> float:
    geo = GEO_WORDS | set(extra_noise)
    ta, tb = title_tokens(a), title_tokens(b)
    ga, gb = ta & geo, tb & geo
    if ga and gb and not ga & gb:
        return 0.0          # « … France » et « … Germany » : deux postes distincts
    ta, tb = ta - geo, tb - geo
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    jacc = inter / len(ta | tb)
    # « Responsable Marketing Digital » ⊂ « Responsable Marketing Digital & Communication » : même poste,
    # intitulé enrichi sur un des sites. Exige 3 mots communs : « Marketing Manager » n'est pas
    # « Product Marketing Manager ».
    contained = inter == min(len(ta), len(tb)) and inter >= 3
    return max(jacc, 0.8 if contained else 0.0)


def similar_titles(a: Optional[str], b: Optional[str], extra_noise: Iterable[str] = (), seuil: float = 0.75) -> bool:
    return title_similarity(a, b, extra_noise) >= seuil


# ───────────────────────── Lieu ─────────────────────────

# Mots des noms de départements et de régions (toute la France, pas seulement ceux de l'utilisateur), sauf ceux
# qui sont aussi des villes (« Paris », « Belfort », « Vienne »…).
REGION_WORDS = {
    "france", "ile", "pays", "region", "departement", "metropole", "fr", "europe", "european", "union", "eu",
    "emea", "sur", "les", "saint",
} | (noms_geographiques() - {"paris", "belfort", "vienne", "mayenne", "reunion", "denis"})
REMOTE_WORDS = {"remote", "teletravail", "distance", "telecommute", "anywhere"}


def location_tokens(loc: Optional[str]) -> set[str]:
    return {t for t in norm(loc).split() if len(t) >= 3 and not t.isdigit() and t not in REGION_WORDS}


def departments(loc: Optional[str]) -> set[str]:
    """« Rennes (35) », « 35510 Cesson » -> {"35"}."""
    s = loc or ""
    deps = set(re.findall(r"\((\d{2})\)", s))
    deps |= {m[:2] for m in re.findall(r"\b(\d{5})\b", s)}
    return deps


def is_remote(loc: Optional[str]) -> bool:
    return bool(set(norm(loc).split()) & REMOTE_WORDS)


def location_compatible(a: Optional[str], b: Optional[str]) -> bool:
    """Lieu inconnu ou « Télétravail » seul : compatible. « Remote - Germany » et « Barcelona » : non."""
    la, lb = location_tokens(a) - REMOTE_WORDS, location_tokens(b) - REMOTE_WORDS
    if not la or not lb:
        return True
    if la & lb:
        return True
    da, db = departments(a), departments(b)
    return bool(da and db and da & db)


# ───────────────────────── Offre ─────────────────────────

_VILLES: dict = {"stamp": None, "tokens": frozenset()}


def user_place_tokens() -> set[str]:
    """Mots des villes de l'utilisateur (localisation.villes), relus seulement quand criteres.yaml change."""
    try:
        import yaml

        from app.config import get_settings
        path = get_settings().config_dir / "criteres.yaml"
        stamp = (str(path), path.stat().st_mtime_ns)
        if stamp != _VILLES["stamp"]:
            c = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            villes = (c.get("localisation") or {}).get("villes") or []
            _VILLES.update(stamp=stamp, tokens=frozenset(t for v in villes for t in location_tokens(str(v))))
        return set(_VILLES["tokens"])
    except (OSError, ValueError, AttributeError, ImportError):
        return set()


def same_offer(a: dict, b: dict) -> bool:
    """a et b : dicts avec company, title, location. Les noms de ville sont retirés des intitulés
    (« Growth Manager - Rennes » = « Growth Manager »), y compris ceux des villes de l'utilisateur."""
    if not same_company(a.get("company"), b.get("company")):
        return False
    noise = location_tokens(a.get("location")) | location_tokens(b.get("location")) | user_place_tokens()
    return similar_titles(a.get("title"), b.get("title"), noise) and location_compatible(a.get("location"), b.get("location"))
