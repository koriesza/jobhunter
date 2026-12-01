"""Annuaire officiel des entreprises : des structures RÉELLES à qui écrire en candidature spontanée.

Source : API « Recherche d'entreprises » de l'État (recherche-entreprises.api.gouv.fr), gratuite, sans clé,
alimentée par l'INSEE (Sirene) et le Registre national des entreprises. On y filtre par secteur (code NAF),
département et taille, au lieu de demander à l'IA d'imaginer des noms d'entreprises.

On garde pour chaque structure : son nom, sa ville (l'établissement du département visé), sa taille et ses
dirigeants personnes physiques (président, gérant, directeur général). Les commissaires aux comptes sont ignorés.

Une structure qui s'est opposée à l'utilisation commerciale de ses données (champ
`opposition_diffusion_commerciale` de Sirene) peut recevoir une candidature à son adresse publique, mais
ses dirigeants ne sont jamais utilisés pour chercher une adresse nominative (app/agents/decideurs.py).

Les pages déjà parcourues sont mémorisées (data/registre_curseur.json) : chaque matin, de nouvelles structures.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)
API = "https://recherche-entreprises.api.gouv.fr/search"

# Secteurs par défaut (codes NAF) : agences de pub et médias, conseil en communication, conseil aux entreprises,
# informatique et édition de logiciels, portails internet. Modifiables dans criteres.yaml (spontanees.codes_naf).
DEFAULT_NAF = ["73.11Z", "73.12Z", "70.21Z", "70.22Z", "62.01Z", "62.02A", "58.29C", "63.12Z"]
# Tranches d'effectif INSEE : 11 = 10-19, 12 = 20-49, 21 = 50-99, 22 = 100-199, 31 = 200-249, 32 = 250-499
TRANCHES = {"00": "0", "01": "1-2", "02": "3-5", "03": "6-9", "11": "10-19", "12": "20-49", "21": "50-99",
            "22": "100-199", "31": "200-249", "32": "250-499", "41": "500-999", "42": "1000-1999"}
DEFAULT_TRANCHES = ["11", "12", "21", "22"]
DEPARTEMENTS = {"rennes": "35", "cesson-sevigne": "35", "saint-malo": "35", "vannes": "56", "lorient": "56",
                "paris": "75", "nantes": "44", "brest": "29", "quimper": "29", "saint-brieuc": "22", "lyon": "69",
                "bordeaux": "33", "lille": "59", "toulouse": "31", "marseille": "13", "angers": "49", "le mans": "72",
                "caen": "14", "laval": "53", "nanterre": "92", "boulogne-billancourt": "92", "montpellier": "34",
                "strasbourg": "67", "nice": "06", "grenoble": "38", "tours": "37", "rouen": "76"}
DECIDEURS = re.compile(r"pr[ée]sident|g[ée]rant|directeur g[ée]n[ée]ral|directrice g[ée]n[ée]rale|associ[ée] g[ée]rant", re.I)


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def _title(s: str) -> str:
    """« JEAN-MARC » -> « Jean-Marc », « DE LA TOUR » -> « De La Tour »."""
    return re.sub(r"[A-Za-zÀ-ÿ]+", lambda m: m.group(0).capitalize(), (s or "").strip().lower())


@dataclass
class Dirigeant:
    prenom: str          # premier prénom, « Jean-Marc »
    nom: str             # sans le nom de naissance entre parenthèses
    qualite: str

    @property
    def complet(self) -> str:
        return f"{self.prenom} {self.nom}".strip()


@dataclass
class Entreprise:
    nom: str
    siren: str
    ville: Optional[str]
    departement: Optional[str]
    naf: str
    effectif: str
    opposition: bool                    # opposition à l'usage commercial de ses données (Sirene)
    dirigeants: list[Dirigeant] = field(default_factory=list)
    noms_alternatifs: list[str] = field(default_factory=list)   # enseigne, sigle : aide à trouver le site

    @property
    def fiche(self) -> str:
        return f"https://annuaire-entreprises.data.gouv.fr/entreprise/{self.siren}"


def departements_of(villes: list[str], explicit: Optional[list[str]] = None) -> list[str]:
    if explicit:
        return [str(d).zfill(2) for d in explicit]
    out = []
    for v in villes or []:
        key = _ascii(str(v)).lower().strip()
        if re.fullmatch(r"\d{2,3}", key):
            out.append(key)
        elif key in DEPARTEMENTS:
            out.append(DEPARTEMENTS[key])
    return list(dict.fromkeys(out))


def _dirigeants(raw: list[dict]) -> list[Dirigeant]:
    out = []
    for d in raw or []:
        if d.get("type_dirigeant") != "personne physique" or not d.get("nom") or not d.get("prenoms"):
            continue
        if not DECIDEURS.search(d.get("qualite") or ""):
            continue                                    # commissaires aux comptes, administrateurs…
        prenom = _title(re.split(r"\s+", d["prenoms"].strip())[0])
        nom = _title(re.sub(r"\(.*?\)", "", d["nom"]).strip())
        out.append(Dirigeant(prenom=prenom, nom=nom, qualite=d.get("qualite") or ""))
    return out


def parse(result: dict, departements: list[str]) -> Optional[Entreprise]:
    siege = result.get("siege") or {}
    etabs = [e for e in (result.get("matching_etablissements") or []) if e.get("etat_administratif") == "A"]
    local = next((e for e in etabs if str(e.get("code_postal") or "")[:2] in departements
                  or str(e.get("commune") or "")[:2] in departements), None)
    if departements and local is None and str(siege.get("departement") or "") not in departements:
        return None                                     # plus aucun établissement ouvert dans la zone
    where = local or siege
    alt = [x for x in [result.get("sigle"), siege.get("nom_commercial"), *(siege.get("liste_enseignes") or [])] if x]
    nom = result.get("nom_raison_sociale") or result.get("nom_complet") or ""
    nom = re.sub(r"\s*\(.*?\)\s*$", "", nom).strip()
    if not nom:
        return None
    return Entreprise(
        nom=_title(nom) if nom.isupper() else nom, siren=str(result.get("siren")), ville=_title(where.get("libelle_commune") or ""),
        departement=str(where.get("departement") or (where.get("code_postal") or "")[:2]) or None,
        naf=result.get("activite_principale") or "", effectif=TRANCHES.get(str(result.get("tranche_effectif_salarie")), "?"),
        opposition=bool(result.get("opposition_diffusion_commerciale")),
        dirigeants=_dirigeants(result.get("dirigeants") or []),
        noms_alternatifs=[_title(a) if str(a).isupper() else str(a) for a in dict.fromkeys(alt) if str(a).strip()],
    )


def _http_get(params: dict) -> dict:
    r = httpx.get(API, params=params, timeout=20, headers={"User-Agent": "JobHunter/1.0 (recherche d'emploi personnelle)"})
    r.raise_for_status()
    return r.json()


def _cursor_path():
    return get_settings().data_dir / "registre_curseur.json"


def _load_cursor() -> dict[str, int]:
    try:
        return json.loads(_cursor_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cursor(cur: dict[str, int]) -> None:
    try:
        _cursor_path().parent.mkdir(parents=True, exist_ok=True)
        _cursor_path().write_text(json.dumps(cur, indent=1), encoding="utf-8")
    except OSError as e:
        log.warning("Curseur de l'annuaire non enregistré : %s", e)


def search(cfg: dict, villes: list[str], want: int, get: Callable[[dict], dict] = _http_get,
           remember: bool = True) -> list[Entreprise]:
    """Structures du secteur et de la zone, page suivante de l'annuaire à chaque appel (on repart du début
    une fois la liste épuisée)."""
    deps = departements_of(villes, cfg.get("departements"))
    naf = [str(x) for x in cfg.get("codes_naf") or DEFAULT_NAF]
    tranches = [str(x).zfill(2) for x in cfg.get("tranches_effectif") or DEFAULT_TRANCHES]
    params: dict[str, Any] = {"activite_principale": ",".join(naf), "tranche_effectif_salarie": ",".join(tranches),
                              "etat_administratif": "A", "per_page": 25}
    if deps:
        params["departement"] = ",".join(deps)
    key = json.dumps(params, sort_keys=True)
    cursor = _load_cursor() if remember else {}
    page = int(cursor.get(key, 1))
    out: list[Entreprise] = []
    for _ in range(4):                                   # 4 pages max par passage (100 structures)
        data = get({**params, "page": page})
        results = data.get("results") or []
        total_pages = int(data.get("total_pages") or 1)
        for r in results:
            e = parse(r, deps)
            if e is not None:
                out.append(e)
        page = page + 1 if page < total_pages else 1
        if len(out) >= want or not results:
            break
    if remember:
        cursor[key] = page
        _save_cursor(cursor)
    log.info("Annuaire des entreprises : %d structures (secteurs %s, départements %s)", len(out), naf, deps or "tous")
    return out


def domain_guesses(e: Entreprise) -> list[str]:
    """Sites probables à partir du nom : kerlab.fr, kerlab.com… Chacun est ouvert et vérifié ensuite."""
    names = [*e.noms_alternatifs, e.nom]
    stop = r"\b(sas|sasu|sarl|eurl|sa|sci|scop|groupe|group|france|agence|societe|the|les|le|la)\b"
    out = []
    for n in names:
        base = re.sub(stop, " ", _ascii(n).lower())
        words = re.findall(r"[a-z0-9]+", base)
        if not words:
            continue
        for slug in dict.fromkeys(["".join(words), "-".join(words)]):
            if 3 <= len(slug) <= 30:
                out += [f"https://www.{slug}.fr", f"https://www.{slug}.com"]
    return list(dict.fromkeys(out))[:4]
