"""Lieux : une ville (ou le lieu écrit sur une offre) -> commune, département et coordonnées.

Fonctionne pour n'importe quelle ville de France, sans liste écrite à la main : la zone de recherche se déduit
des villes que l'utilisateur a choisies (Réglages → Ma recherche).

Source : API « Découpage administratif » de l'État (geo.api.gouv.fr), gratuite et sans clé. Chaque réponse
est gardée dans data/geo_cache.sqlite : une ville n'est demandée qu'une fois (un an ; « introuvable » : 30 jours).
Les départements et les régions sont intégrés ci-dessous : « Ille-et-Vilaine », « (35) » ou « Bretagne » se
lisent sans réseau.

Si l'API ne répond pas et que le lieu n'est pas encore en cache, resolve() lève GeoIndisponible : à l'appelant
de décider (le Scorer laisse alors l'IA trancher plutôt que de jeter une offre peut-être valable).
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)
API = "https://geo.api.gouv.fr/communes"
FIELDS = "nom,code,codesPostaux,codeDepartement,centre,population"
TTL_TROUVE = 365 * 86400
TTL_INTROUVABLE = 30 * 86400
DELAI_S = 12                  # l'API répond d'habitude en moins d'une seconde, parfois en 9 s
PAUSE_PANNE_S = 300           # après 2 échecs de suite : plus d'appel pendant 5 min (les offres n'attendent pas)
_PANNE = {"echecs": 0, "jusqua": 0.0}

REGIONS = {
    "11": "Île-de-France", "24": "Centre-Val de Loire", "27": "Bourgogne-Franche-Comté", "28": "Normandie",
    "32": "Hauts-de-France", "44": "Grand Est", "52": "Pays de la Loire", "53": "Bretagne",
    "75": "Nouvelle-Aquitaine", "76": "Occitanie", "84": "Auvergne-Rhône-Alpes",
    "93": "Provence-Alpes-Côte d'Azur", "94": "Corse", "01": "Guadeloupe", "02": "Martinique", "03": "Guyane",
    "04": "La Réunion", "06": "Mayotte",
}
# code -> (nom, code région). Source : geo.api.gouv.fr/departements
DEPARTEMENTS = {
    "01": ("Ain", "84"), "02": ("Aisne", "32"), "03": ("Allier", "84"), "04": ("Alpes-de-Haute-Provence", "93"),
    "05": ("Hautes-Alpes", "93"), "06": ("Alpes-Maritimes", "93"), "07": ("Ardèche", "84"), "08": ("Ardennes", "44"),
    "09": ("Ariège", "76"), "10": ("Aube", "44"), "11": ("Aude", "76"), "12": ("Aveyron", "76"),
    "13": ("Bouches-du-Rhône", "93"), "14": ("Calvados", "28"), "15": ("Cantal", "84"), "16": ("Charente", "75"),
    "17": ("Charente-Maritime", "75"), "18": ("Cher", "24"), "19": ("Corrèze", "75"), "21": ("Côte-d'Or", "27"),
    "22": ("Côtes-d'Armor", "53"), "23": ("Creuse", "75"), "24": ("Dordogne", "75"), "25": ("Doubs", "27"),
    "26": ("Drôme", "84"), "27": ("Eure", "28"), "28": ("Eure-et-Loir", "24"), "29": ("Finistère", "53"),
    "2A": ("Corse-du-Sud", "94"), "2B": ("Haute-Corse", "94"), "30": ("Gard", "76"), "31": ("Haute-Garonne", "76"),
    "32": ("Gers", "76"), "33": ("Gironde", "75"), "34": ("Hérault", "76"), "35": ("Ille-et-Vilaine", "53"),
    "36": ("Indre", "24"), "37": ("Indre-et-Loire", "24"), "38": ("Isère", "84"), "39": ("Jura", "27"),
    "40": ("Landes", "75"), "41": ("Loir-et-Cher", "24"), "42": ("Loire", "84"), "43": ("Haute-Loire", "84"),
    "44": ("Loire-Atlantique", "52"), "45": ("Loiret", "24"), "46": ("Lot", "76"), "47": ("Lot-et-Garonne", "75"),
    "48": ("Lozère", "76"), "49": ("Maine-et-Loire", "52"), "50": ("Manche", "28"), "51": ("Marne", "44"),
    "52": ("Haute-Marne", "44"), "53": ("Mayenne", "52"), "54": ("Meurthe-et-Moselle", "44"), "55": ("Meuse", "44"),
    "56": ("Morbihan", "53"), "57": ("Moselle", "44"), "58": ("Nièvre", "27"), "59": ("Nord", "32"),
    "60": ("Oise", "32"), "61": ("Orne", "28"), "62": ("Pas-de-Calais", "32"), "63": ("Puy-de-Dôme", "84"),
    "64": ("Pyrénées-Atlantiques", "75"), "65": ("Hautes-Pyrénées", "76"), "66": ("Pyrénées-Orientales", "76"),
    "67": ("Bas-Rhin", "44"), "68": ("Haut-Rhin", "44"), "69": ("Rhône", "84"), "70": ("Haute-Saône", "27"),
    "71": ("Saône-et-Loire", "27"), "72": ("Sarthe", "52"), "73": ("Savoie", "84"), "74": ("Haute-Savoie", "84"),
    "75": ("Paris", "11"), "76": ("Seine-Maritime", "28"), "77": ("Seine-et-Marne", "11"), "78": ("Yvelines", "11"),
    "79": ("Deux-Sèvres", "75"), "80": ("Somme", "32"), "81": ("Tarn", "76"), "82": ("Tarn-et-Garonne", "76"),
    "83": ("Var", "93"), "84": ("Vaucluse", "93"), "85": ("Vendée", "52"), "86": ("Vienne", "75"),
    "87": ("Haute-Vienne", "75"), "88": ("Vosges", "44"), "89": ("Yonne", "27"), "90": ("Territoire de Belfort", "27"),
    "91": ("Essonne", "11"), "92": ("Hauts-de-Seine", "11"), "93": ("Seine-Saint-Denis", "11"),
    "94": ("Val-de-Marne", "11"), "95": ("Val-d'Oise", "11"), "971": ("Guadeloupe", "01"), "972": ("Martinique", "02"),
    "973": ("Guyane", "03"), "974": ("La Réunion", "04"), "976": ("Mayotte", "06"),
}
# Noms anglais ou abrégés vus sur les offres
_ALIAS_REGIONS = {"idf": "11", "region parisienne": "11", "paris region": "11", "greater paris": "11",
                  "brittany": "53", "normandy": "28", "corsica": "94", "paca": "93", "aura": "84"}

# Mots à ignorer dans un lieu : télétravail, pays, précisions autour de la ville
_BRUIT = re.compile(
    r"\b(full remote|remote|teletravail|tele travail|a distance|hybride?|hybrid|on site|onsite|sur site|presentiel|"
    r"france|fr|europe|anywhere|partout|metropole|agglomeration|agglo|area|greater|region|alentours|environs|"
    r"peripherie|et environs|centre ville|centre|ville de|cedex)\b")
_ARRONDISSEMENT = re.compile(r"\s+\d{1,2}\s*(e|er|eme|ieme)?(\s+arrondissement)?$")
_SEPARATEURS = re.compile(r"[,;/|()\[\]\n·•]|\s[-–—]\s|\s(?:et|ou|or|and|&)\s", re.I)   # pas « Ille-et-Vilaine »


# Lieux écrits sur les offres en télétravail : toujours dans la zone. « Anywhere in France » = depuis la France.
MOTS_TELETRAVAIL = ("remote", "télétravail", "teletravail", "Anywhere in France", "partout en France",
                    "toute la France")


def est_teletravail(mot: str) -> bool:
    return norm(mot) in {norm(w) for w in MOTS_TELETRAVAIL}


class GeoIndisponible(Exception):
    """geo.api.gouv.fr ne répond pas et le lieu n'est pas en cache."""


@dataclass(frozen=True)
class Lieu:
    nom: str
    niveau: str                         # "commune", "departement" ou "region"
    departements: tuple[str, ...]       # un seul pour une commune ou un département
    lat: Optional[float] = None
    lon: Optional[float] = None
    code_insee: Optional[str] = None

    @property
    def departement(self) -> Optional[str]:
        return self.departements[0] if len(self.departements) == 1 else None

    @property
    def region(self) -> Optional[str]:
        regs = {DEPARTEMENTS[d][1] for d in self.departements if d in DEPARTEMENTS}
        return regs.pop() if len(regs) == 1 else None


def norm(s: Optional[str]) -> str:
    """« Saint-Grégoire » -> « saint gregoire », « St Malo » -> « saint malo »."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[-'’_.]", " ", s)
    s = re.sub(r"\bste\b", "sainte", re.sub(r"\bst\b", "saint", s))
    return re.sub(r"\s+", " ", s).strip()


_DEP_PAR_NOM = {norm(nom): code for code, (nom, _) in DEPARTEMENTS.items()}
_REG_PAR_NOM = {norm(nom): code for code, nom in REGIONS.items()} | _ALIAS_REGIONS


def departement_valide(code: str) -> Optional[str]:
    c = str(code or "").strip().upper()
    if c.isdigit() and len(c) == 1:
        c = c.zfill(2)
    return c if c in DEPARTEMENTS else None


def departements_de_region(code: str) -> tuple[str, ...]:
    return tuple(d for d, (_, r) in DEPARTEMENTS.items() if r == code)


def noms_geographiques() -> set[str]:
    """Mots des noms de départements et de régions (« ille », « vilaine », « bretagne »…), pour les comparaisons
    de lieux qui doivent les ignorer."""
    words = set()
    for n in list(_DEP_PAR_NOM) + list(_REG_PAR_NOM):
        words |= {w for w in n.split() if len(w) >= 3}
    return words


# ───────────────────────── Cache SQLite + appel à l'API ─────────────────────────

def _cache_path() -> Path:
    return get_settings().data_dir / "geo_cache.sqlite"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS geo (cle TEXT PRIMARY KEY, reponse TEXT NOT NULL, quand REAL NOT NULL)")
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


_client: Optional[httpx.Client] = None


def _http_get(params: dict) -> list[dict]:
    global _client
    if _client is None:                                 # une connexion gardée ouverte entre deux questions
        _client = httpx.Client(timeout=DELAI_S, headers={"User-Agent": "JobHunter (recherche d'emploi personnelle)"})
    r = _client.get(API, params=params)
    r.raise_for_status()
    return r.json()


# Remplaçable par les tests (aucun appel réseau pendant pytest)
fetch: Callable[[dict], list[dict]] = _http_get


def _query(kind: str, value: str) -> list[dict]:
    key = f"{kind}:{value}"
    now = time.time()
    try:
        with _connect() as conn:
            row = conn.execute("SELECT reponse, quand FROM geo WHERE cle = ?", (key,)).fetchone()
    except sqlite3.Error as e:
        log.warning("Cache des lieux illisible : %s", e)
        row = None
    if row:
        data = json.loads(row[0])
        if now - row[1] < (TTL_TROUVE if data else TTL_INTROUVABLE):
            return data
    if now < _PANNE["jusqua"]:
        if row:
            return json.loads(row[0])
        raise GeoIndisponible("geo.api.gouv.fr en pause après des échecs")
    params = {"fields": FIELDS, "limit": 15}
    params.update({"codePostal": value} if kind == "cp" else {"nom": value, "boost": "population"})
    try:
        data = fetch(params)
    except (httpx.HTTPError, ValueError, OSError) as e:
        _PANNE["echecs"] += 1
        if _PANNE["echecs"] >= 2:
            _PANNE["jusqua"] = now + PAUSE_PANNE_S
            log.warning("geo.api.gouv.fr ne répond plus : nouvel essai dans %d min", PAUSE_PANNE_S // 60)
        if row:                                         # périmé mais mieux que rien
            return json.loads(row[0])
        raise GeoIndisponible(f"geo.api.gouv.fr ne répond pas ({type(e).__name__})") from e
    _PANNE["echecs"] = 0
    data = [{k: c.get(k) for k in ("nom", "code", "codesPostaux", "codeDepartement", "centre", "population")}
            for c in data or []]
    try:
        with _connect() as conn:
            conn.execute("INSERT OR REPLACE INTO geo VALUES (?, ?, ?)", (key, json.dumps(data, ensure_ascii=False), now))
    except sqlite3.Error as e:
        log.warning("Cache des lieux non enregistré : %s", e)
    return data


def _commune(c: dict) -> Lieu:
    lon, lat = ((c.get("centre") or {}).get("coordinates") or [None, None])[:2]
    return Lieu(nom=c["nom"], niveau="commune", departements=(str(c["codeDepartement"]),),
                lat=lat, lon=lon, code_insee=c.get("code"))


def _choisir(candidats: list[dict], indices: set[str], prefer: set[str]) -> dict:
    """Homonymes (Saint-Denis 93, 974, 11…) : département écrit sur l'offre, puis départements de l'utilisateur,
    puis sa région, puis la plus peuplée."""
    regions = {DEPARTEMENTS[d][1] for d in prefer if d in DEPARTEMENTS}

    def rang(c):
        dep = str(c.get("codeDepartement"))
        reg = DEPARTEMENTS.get(dep, ("", ""))[1]
        return (dep in indices, dep in prefer, reg in regions, c.get("population") or 0)
    return max(candidats, key=rang)


def _par_nom(n: str, indices: set[str], prefer: set[str], ecrit: str = "") -> Optional[Lieu]:
    """n : nom normalisé (« cournon d auvergne ») ; ecrit : tel qu'écrit sur l'offre (« Cournon-d'Auvergne »).
    L'API retrouve mieux l'orthographe d'origine : on la tente d'abord, puis la forme normalisée."""
    for q in dict.fromkeys(x for x in (ecrit.strip(), n) if x):
        exacts = [c for c in _query("nom", q) if norm(c.get("nom")) == n]
        if exacts:
            return _commune(_choisir(exacts, indices, prefer))
    return None


# ───────────────────────── Lecture d'un lieu ─────────────────────────

def resolve(texte: Optional[str], prefer: Iterable[str] = ()) -> Optional[Lieu]:
    """« Cesson-Sévigné (35) », « 35510 Cesson », « Hybrid - Rennes, Bretagne », « Paris 8e », « Ille-et-Vilaine »,
    « 35 » -> Lieu. None si aucun lieu français n'y est reconnu (« Berlin », « Remote »).
    prefer : départements de l'utilisateur, pour départager les homonymes."""
    lieux = resolve_tous(texte, prefer)
    return lieux[0] if lieux else None


def resolve_tous(texte: Optional[str], prefer: Iterable[str] = ()) -> list[Lieu]:
    """Tous les lieux d'un texte (« Rennes or Paris » -> Rennes et Paris). Les communes d'abord ; à défaut, le
    département ou la région cités."""
    s = (texte or "").strip()
    if not s:
        return []
    prefer = {d for d in (departement_valide(p) for p in prefer) if d}
    indices = {d for d in (departement_valide(x) for x in re.findall(r"\((\d{2,3}|2[ABab])\)", s)) if d}

    # 1. Code postal : la commune exacte, sans ambiguïté
    for cp in re.findall(r"(?<!\d)(\d{5})(?!\d)", s):
        communes = _query("cp", cp)
        if communes:
            texte_norm = norm(s)
            nommees = [c for c in communes if norm(c.get("nom")) and norm(c["nom"]) in texte_norm]
            return [_commune(_choisir(nommees or communes, indices, prefer))]

    # 2. Morceaux du texte : commune d'abord, sinon département ou région
    segments = [x.strip() for x in _SEPARATEURS.split(s) if x and x.strip()]
    # Code pays en majuscules (« US - San Francisco », « NL - Amsterdam ») : à l'étranger. Sans cette règle,
    # « US » serait la commune d'Us (Val-d'Oise). « FR - Paris » reste en France.
    if any(re.fullmatch(r"[A-Z]{2}", x) and x != "FR" for x in segments):
        return []
    repli: Optional[Lieu] = None
    trouves: list[Lieu] = []
    for seg in segments:
        if re.fullmatch(r"[A-Z]{2}", seg) or len(seg.split()) > 6:
            continue
        n0 = norm(seg)
        if n0 in _REG_PAR_NOM or n0 in _DEP_PAR_NOM:    # « Centre-Val de Loire », « Île-de-France » entiers
            n = n0
        else:
            n = _BRUIT.sub(" ", n0)
            n = _ARRONDISSEMENT.sub("", re.sub(r"\s+", " ", n).strip())
        if len(n) < 2:
            continue
        dep = departement_valide(n) if re.fullmatch(r"\d{1,3}|2[ab]", n) else None
        if dep:
            repli = repli or Lieu(nom=DEPARTEMENTS[dep][0], niveau="departement", departements=(dep,))
            continue
        if n.isdigit():
            continue
        if n in _REG_PAR_NOM:                           # avant la commune : « Bretagne » est aussi un village
            code = _REG_PAR_NOM[n]
            repli = repli or Lieu(nom=REGIONS[code], niveau="region", departements=departements_de_region(code))
            continue
        if n in _DEP_PAR_NOM and n != "paris":
            code = _DEP_PAR_NOM[n]
            repli = Lieu(nom=DEPARTEMENTS[code][0], niveau="departement", departements=(code,))
            continue
        ecrit = seg.strip() if norm(seg) == n else ""      # orthographe d'origine, si rien n'a été retiré
        lieu = _par_nom(n, indices, prefer, ecrit)
        mots = seg.split()                              # séparés par des espaces : jamais dans « Cournon-d'Auvergne »
        if lieu is None and len(mots) > 1:
            # « Paris La Défense », « Rennes Atalante » : la ville est au début
            for k in range(len(mots) - 1, 0, -1):
                debut = norm(" ".join(mots[:k]))
                if len(debut) >= 4 and debut not in ("saint", "sainte", "le", "la", "les"):
                    lieu = _par_nom(debut, indices, prefer, " ".join(mots[:k]))
                    if lieu:
                        break
        if lieu and lieu not in trouves:
            trouves.append(lieu)
    if trouves:
        return trouves
    if repli is None and indices:
        d = sorted(indices)[0]
        repli = Lieu(nom=DEPARTEMENTS[d][0], niveau="departement", departements=(d,))
    return [repli] if repli else []


def departements_of(villes: Iterable[str], lever: bool = False) -> list[str]:
    """Départements des villes choisies (« Rennes » -> 35, « 56 » -> 56, « Ille-et-Vilaine » -> 35).
    Une ville introuvable est ignorée ; l'API en panne aussi, sauf lever=True (GeoIndisponible remonte)."""
    out: list[str] = []
    for v in villes or []:
        v = str(v).strip()
        if not v:
            continue
        try:
            lieux = resolve_tous(v)
        except GeoIndisponible as e:
            if lever:
                raise
            log.warning("Département de « %s » inconnu pour l'instant : %s", v, e)
            continue
        if not lieux:
            log.info("Ville introuvable en France : « %s »", v)
        for lieu in lieux:
            out.extend(lieu.departements)
    return list(dict.fromkeys(out))


def villes_introuvables(villes: Iterable[str]) -> list[str]:
    """Villes que l'API ne connaît pas (faute de frappe, ville étrangère). API en panne : [] (rien à signaler)."""
    out = []
    for v in villes or []:
        v = str(v).strip()
        if not v or est_teletravail(v):
            continue
        try:
            if not resolve_tous(v):
                out.append(v)
        except GeoIndisponible:
            return []
    return out


def message_introuvables(villes: Iterable[str]) -> Optional[str]:
    bad = villes_introuvables(villes)
    if not bad:
        return None
    noms = ", ".join(f"« {v} »" for v in bad)
    return (f"{noms} introuvable{'s' if len(bad) > 1 else ''} en France. Vérifie l'orthographe, ou écris le "
            "département (« Ille-et-Vilaine » ou « 35 »).")


def zone_lisible(villes: Iterable[str]) -> list[dict]:
    """Pour le wiki : « Rennes » -> « Ille-et-Vilaine (35) ». Ville non vérifiable sans réseau : signalée."""
    out = []
    for v in villes or []:
        v = str(v).strip()
        if not v:
            continue
        try:
            lieux = resolve_tous(v)
        except GeoIndisponible:
            out.append({"ville": v, "zone": "non vérifiée (geo.api.gouv.fr ne répond pas)", "ok": True})
            continue
        deps = list(dict.fromkeys(d for lieu in lieux for d in lieu.departements))
        if not deps:
            out.append({"ville": v, "zone": "introuvable en France", "ok": False})
        elif len(deps) > 3:
            out.append({"ville": v, "zone": f"région entière ({len(deps)} départements)", "ok": True})
        else:
            out.append({"ville": v, "zone": ", ".join(f"{DEPARTEMENTS[d][0]} ({d})" for d in deps if d in DEPARTEMENTS),
                        "ok": True})
    return out


# ───────────────────────── Rayon autour des villes (lot 2) ─────────────────────────

RAYON_DEFAUT_KM = 40


def distance_km(a: Lieu, b: Lieu) -> Optional[float]:
    """Distance à vol d'oiseau (formule de haversine). None si un des deux lieux n'a pas de coordonnées."""
    import math
    if None in (a.lat, a.lon, b.lat, b.lon):
        return None
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, h)))


def villes_et_rayons(loc: dict) -> list[tuple[str, int]]:
    """[(« Rennes », 40), (« Paris », 10)] : localisation.villes avec leur rayon (localisation.rayons_km), sinon
    le rayon par défaut (localisation.rayon_km). Sans réseau."""
    try:
        defaut = int(loc.get("rayon_km", RAYON_DEFAUT_KM))
    except (TypeError, ValueError):
        defaut = RAYON_DEFAUT_KM
    rayons = {norm(str(k)): v for k, v in (loc.get("rayons_km") or {}).items()}
    out = []
    for v in loc.get("villes") or []:
        v = str(v).strip()
        if not v:
            continue
        try:
            r = int(rayons.get(norm(v), defaut))
        except (TypeError, ValueError):
            r = defaut
        out.append((v, max(0, r)))
    return out


@dataclass
class Centre:
    ville: str
    lieu: Lieu
    rayon: int


@dataclass
class Zone:
    """Zone de l'utilisateur : un cercle autour de chaque ville, plus des aires entières (une « ville » qui est
    un département ou une région, un département ajouté en plus) et des communes ajoutées en plus."""
    centres: list[Centre]
    aires: set[str]                 # départements entiers
    communes: set[str]              # codes INSEE acceptés en plus

    @property
    def departements(self) -> set[str]:
        return self.aires | {d for c in self.centres for d in c.lieu.departements}

    def contient(self, lieu: Lieu) -> tuple[bool, str, Optional[float]]:
        """(dans la zone, explication, distance à la ville la plus proche)."""
        if lieu.code_insee and lieu.code_insee in self.communes:
            return True, f"{lieu.nom} : lieu accepté en plus", None
        if lieu.niveau != "commune" or lieu.lat is None:
            # « Ille-et-Vilaine », « Bretagne » : pas de point pour mesurer, l'IA tranche si l'aire touche ta zone
            if set(lieu.departements) & self.departements:
                return True, f"{lieu.nom} : lieu imprécis qui touche ta zone, l'IA tranche", None
            return False, f"{lieu.nom} : hors de tes départements", None
        if set(lieu.departements) & self.aires:
            return True, f"{lieu.nom} : département accepté en entier", None
        proche: Optional[tuple[float, Centre]] = None
        for c in self.centres:
            d = distance_km(lieu, c.lieu)
            if d is None:
                continue
            if d <= c.rayon:
                return True, f"{lieu.nom} : {round(d)} km de {c.ville} (rayon {c.rayon} km)", d
            if proche is None or d - c.rayon < proche[0] - proche[1].rayon:
                proche = (d, c)
        if proche:
            d, c = proche
            return False, f"{lieu.nom} : {round(d)} km de {c.ville}, rayon {c.rayon} km", d
        return False, f"{lieu.nom} : hors de ta zone", None


def zone_de(loc: dict) -> Zone:
    """Zone tirée de localisation (villes, rayons_km, rayon_km, zones_acceptees). Lève GeoIndisponible si une
    ville n'est pas encore en cache et que l'API ne répond pas."""
    centres, aires, communes = [], set(), set()
    for ville, rayon in villes_et_rayons(loc):
        for lieu in resolve_tous(ville):
            if lieu.niveau == "commune" and lieu.lat is not None:
                centres.append(Centre(ville=ville, lieu=lieu, rayon=rayon))
            else:
                aires |= set(lieu.departements)
    for extra in loc.get("zones_acceptees") or []:
        extra = str(extra).strip()
        if not extra or est_teletravail(extra):
            continue
        for lieu in resolve_tous(extra):
            if lieu.niveau == "commune" and lieu.code_insee:
                communes.add(lieu.code_insee)
            else:
                aires |= set(lieu.departements)
    return Zone(centres=centres, aires=aires, communes=communes)
