"""La Bonne Boîte v2 (France Travail) : les entreprises qui devraient recruter dans les 6 mois.

Source : API « La Bonne Boîte v2 » de France Travail (api.francetravail.io/partenaire/labonneboite/v2/recherche),
gratuite, qui classe les établissements par potentiel d'embauche pour un métier (code ROME) et/ou un secteur
(code NAF) autour d'un lieu. Elle passe avant l'annuaire officiel dans les candidatures spontanées.

Authentification : mêmes identifiants OAuth2 que l'API Offres d'emploi (`FRANCE_TRAVAIL_CLIENT_ID` et
`FRANCE_TRAVAIL_CLIENT_SECRET` dans `.env`), avec le scope `api_labonneboitev2 search office`. L'utilisateur doit
seulement abonner son application à « La Bonne Boîte v2 » dans sa console francetravail.io.

Limite : 2 appels par seconde (pause après chaque requête). Le champ `email` éventuellement renvoyé par l'API
n'est jamais utilisé : la règle « adresse publiée sur son propre site » s'applique sans exception.

Chaque structure retenue est ensuite enrichie par l'annuaire officiel des entreprises (registre.py) via son SIREN
pour récupérer ses dirigeants, son statut d'opposition Sirene, ses enseignes et son effectif INSEE. Sans réponse
de l'annuaire, la structure reste marquée `opposition=True` sans dirigeant (aucune adresse nominative déduite).

Les pages déjà parcourues sont mémorisées (data/lbb_curseur.json) : chaque matin, de nouvelles structures.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Optional

import httpx

from app import geo
from app.agents import registre
from app.agents.sourcer import FranceTravail
from app.config import get_settings

log = logging.getLogger(__name__)
TOKEN_URL = FranceTravail.TOKEN_URL
SEARCH_URL = "https://api.francetravail.io/partenaire/labonneboite/v2/recherche"
SCOPE = "api_labonneboitev2 search office"
DISTANCE_MAX_KM = 199
PAGE_SIZE = 50
_INTERIM_NAF = "7820Z"

_cached_token: Optional[str] = None
_token_exp: float = 0.0


def configured() -> bool:
    """Identifiants France Travail présents dans .env."""
    s = get_settings()
    return bool(s.france_travail_client_id and s.france_travail_client_secret)


def _token(post: Callable = httpx.post) -> str:
    """Jeton OAuth2 client_credentials France Travail pour le scope La Bonne Boîte v2."""
    s = get_settings()
    r = post(TOKEN_URL, params={"realm": "/partenaire"}, timeout=30, data={
        "grant_type": "client_credentials",
        "client_id": s.france_travail_client_id,
        "client_secret": s.france_travail_client_secret,
        "scope": SCOPE,
    })
    r.raise_for_status()
    return r.json()["access_token"]


def _http_get(params: dict) -> dict:
    """Requête GET sur l'API La Bonne Boîte v2 (jeton mis en cache pour la passe, 2 appels/s max)."""
    global _cached_token, _token_exp
    if not _cached_token or time.monotonic() >= _token_exp:
        _cached_token = _token()
        _token_exp = time.monotonic() + 900.0
    r = httpx.get(SEARCH_URL, params=params, timeout=20,
                  headers={"Authorization": f"Bearer {_cached_token}", "Accept": "application/json"})
    time.sleep(0.6)
    if r.status_code == 204:
        return {}
    if r.status_code == 401:
        _cached_token = None
        _token_exp = 0.0
    r.raise_for_status()
    return r.json()


def _naf(code: str) -> str:
    """« 73.11Z » -> « 7311Z » (format attendu par La Bonne Boîte : sans point, en majuscules)."""
    return str(code or "").replace(".", "").strip().upper()


def _tranche_bornes(tranches: list[str]) -> tuple[int, int]:
    """(effectif min, effectif max) à partir des codes de tranches INSEE (`registre.TRANCHES`)."""
    codes = [str(t).zfill(2) for t in (tranches or registre.DEFAULT_TRANCHES)]
    bas, haut = [], []
    for code in codes:
        label = registre.TRANCHES.get(code)
        if not label:
            continue
        if "-" in label:
            lo, hi = label.split("-", 1)
            bas.append(int(lo))
            haut.append(int(hi))
        else:
            v = int(label)
            bas.append(v)
            haut.append(v)
    if not bas:
        return _tranche_bornes(registre.DEFAULT_TRANCHES)
    return min(bas), max(haut)


def _int_or_none(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse(item: dict, bornes: tuple[int, int]) -> Optional[registre.Entreprise]:
    """Convertit un résultat La Bonne Boîte en `registre.Entreprise` prudente (opposition=True, sans dirigeants)."""
    siret = str(item.get("siret") or "").strip()
    nom = str(item.get("company_name") or "").strip()
    if len(siret) != 14 or not siret.isdigit() or not nom:
        return None
    naf = _naf(item.get("naf") or "")
    if naf == _INTERIM_NAF:
        return None
    hmin = _int_or_none(item.get("headcount_min"))
    hmax = _int_or_none(item.get("headcount_max"))
    if bornes is not None:
        basse, haute = bornes
        if hmax is not None and hmax < basse:
            return None
        if hmin is not None and hmin > haute:
            return None
    dep_raw = str(item.get("department_number") or "").strip()
    if dep_raw:
        dep = dep_raw.zfill(2) if dep_raw.isdigit() else dep_raw
    else:
        pc = str(item.get("postcode") or "").strip()
        dep = pc[:2] if len(pc) >= 2 else None
    effectif = f"{hmin}-{hmax}" if hmin is not None and hmax is not None else "?"
    return registre.Entreprise(
        nom=registre._title(nom) if nom.isupper() else nom,
        siren=siret[:9],
        ville=registre._title(item.get("city") or ""),
        departement=dep,
        naf=naf,
        effectif=effectif,
        opposition=True,
        dirigeants=[],
        noms_alternatifs=[],
    )


def enrichir(e: registre.Entreprise, get: Callable[[dict], dict] = registre._http_get) -> registre.Entreprise:
    """Enrichit une entreprise La Bonne Boîte via l'annuaire officiel (dirigeants, opposition Sirene, enseignes,
    effectif INSEE). En cas d'échec ou d'absence : renvoie `e` tel quel (opposition=True, sans dirigeants)."""
    try:
        data = get({"q": e.siren, "per_page": 1})
        results = (data or {}).get("results") or []
        match = next((r for r in results if str(r.get("siren") or "") == e.siren), None)
        if match is None:
            return e
        enr = registre.parse(match, [e.departement] if e.departement else [])
        if enr is None:
            return e
        if not enr.ville and e.ville:
            enr.ville = e.ville
        if not enr.departement and e.departement:
            enr.departement = e.departement
        return enr
    except Exception as exc:  # noqa: BLE001 — prudence : on garde opposition=True et dirigeants=[]
        log.debug("La Bonne Boîte : enrichissement annuaire impossible pour %s (%s)", e.siren, exc)
        return e


def _cursor_path():
    return get_settings().data_dir / "lbb_curseur.json"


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
        log.warning("Curseur La Bonne Boîte non enregistré : %s", e)


def _pages(params: dict[str, Any], want: int, get: Callable[[dict], dict], cursor: dict[str, int],
           bornes: tuple[int, int], out: list[registre.Entreprise], max_pages: int = 3) -> None:
    """Page suivante de La Bonne Boîte à chaque passage (retour à 1 une fois les résultats épuisés)."""
    key = json.dumps(params, sort_keys=True)
    page = int(cursor.get(key, 1))
    for _ in range(max_pages):
        if len(out) >= want:
            break
        data = get({**params, "page": page}) or {}
        items = data.get("items") or []
        hits = int(data.get("hits") or 0)
        for item in items:
            e = parse(item, bornes)
            if e is not None and all(x.siren != e.siren for x in out):
                out.append(e)
                if len(out) >= want:
                    break
        exhausted = not items or page * PAGE_SIZE >= hits
        page = 1 if exhausted else page + 1
        if len(out) >= want or exhausted:
            break
    cursor[key] = page


def search(cfg: dict, villes: list[str], want: int, get: Callable[[dict], dict] = _http_get,
           remember: bool = True, loc: Optional[dict] = None,
           registry_get: Callable[[dict], dict] = registre._http_get) -> list[registre.Entreprise]:
    """Structures à fort potentiel d'embauche (La Bonne Boîte v2) autour des villes de l'utilisateur ou par
    départements, filtrées par codes ROME (prioritaires) ou à défaut par codes NAF, puis enrichies via l'annuaire."""
    if get is _http_get and not configured():
        log.info("La Bonne Boîte : identifiants France Travail absents")
        return []
    if want <= 0:
        return []
    if loc is None:
        from app.config import load_criteres
        loc = (load_criteres() or {}).get("localisation") or {}
    rome = [str(x).strip().upper() for x in (cfg.get("codes_rome") or []) if str(x).strip()]
    naf = [_naf(x) for x in (cfg.get("codes_naf") or registre.DEFAULT_NAF) if _naf(x)]
    bornes = _tranche_bornes(cfg.get("tranches_effectif") or registre.DEFAULT_TRANCHES)
    base: dict[str, Any] = {"page_size": PAGE_SIZE}
    if rome:
        base["rome"] = rome
    else:
        base["naf"] = naf

    cursor = _load_cursor() if remember else {}
    raw: list[registre.Entreprise] = []
    explicit = cfg.get("departements")
    zone = None if explicit else geo.zone_de({"villes": villes, "rayons_km": loc.get("rayons_km") or {},
                                              "rayon_km": loc.get("rayon_km", geo.RAYON_DEFAUT_KM)})
    # 1. Autour de chaque ville
    for c in (zone.centres if zone else []):
        distance = max(1, min(c.rayon, DISTANCE_MAX_KM))
        params = {**base, "latitude": round(c.lieu.lat, 4), "longitude": round(c.lieu.lon, 4), "distance": distance}
        _pages(params, want, get, cursor, bornes, raw)
        if len(raw) >= want:
            break
    # 2. Départements entiers : choisis à la main, ou « villes » qui sont un département ou une région
    deps = [str(d).zfill(2) for d in explicit] if explicit else sorted(zone.aires) if zone else []
    if deps and len(raw) < want:
        params = {**base, "department_number": deps}
        _pages(params, want, get, cursor, bornes, raw)
    if remember:
        _save_cursor(cursor)

    out = [enrichir(e, registry_get) for e in raw[:want]]
    critere = f"ROME {rome}" if rome else f"NAF {naf}"
    if zone and zone.centres:
        lieu_log = ", ".join(f"{c.ville} {max(1, min(c.rayon, DISTANCE_MAX_KM))} km" for c in zone.centres)
        if deps:
            lieu_log = f"{lieu_log}, départements {deps}"
    elif deps:
        lieu_log = f"départements {deps}"
    else:
        lieu_log = "toute la France"
    log.info("La Bonne Boîte : %d structures (%s, %s)", len(out), critere, lieu_log)
    return out
