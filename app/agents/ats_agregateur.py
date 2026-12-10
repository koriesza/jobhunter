"""Source d'offres : agrégateur ATS libre (job-board-aggregator sur GitHub).

Les données proviennent du dépôt public Riley-Dorrington/job-board-aggregator (code MIT,
données sous licence CC BY-NC, usage personnel autorisé). Elles sont mises à jour une fois
par jour sous forme de fichiers JSON compressés (gzip) couvrant Greenhouse, Lever, Ashby,
Workday, BambooHR, iCIMS, Paylocity et Join.

L'agrégateur ne stocke pas les descriptions des annonces : après filtrage local (France ou
télétravail ouvert depuis l'Europe, intitulés cibles, annonces récentes), chaque offre
retenue est complétée directement chez l'employeur via `ats_boards` (Greenhouse, Lever,
Ashby) ou l'API publique Workday (`/wday/cxs/...`). Pour les autres ATS ou en cas d'échec
Workday, une offre partielle marquée est produite pour que `enrich.py` cherche ensuite
l'annonce complète.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional
from urllib.parse import urlsplit

import httpx

from app import geo, matching
from app.agents import ats_boards, dedup, sourcer
from app.config import get_settings

log = logging.getLogger(__name__)

BASE = "https://riley-dorrington.github.io/job-board-data/data/chunks"
MANIFEST = f"{BASE}/jobs_manifest.json"
UA = sourcer.UA
ETAT = "agregateur_ats.json"
DIRECT = {"greenhouse", "lever", "ashby"}
MARK = "[ANNONCE COMPLÈTE INACCESSIBLE — l'agrégateur ATS ne donne que l'intitulé]"

# Pays de l'UE (hors France) et grandes villes frontalières comprises dans le rectangle
# géographique de la France métropolitaine (42,3–51,1 N ; -4,8–8,2 E)
_UE_HORS_FRANCE = "|".join(p for p in sourcer._PAYS_UE.split("|") if p not in ("france", "paris"))
_VILLES_VOISINES = (
    "belgique|allemagne|espagne|italie|pays-bas|autriche|irlande|pologne|royaume-uni|angleterre|"
    "brussels|bruxelles|antwerp|anvers|ghent|gand|bruges|brugge|liege|liège|charleroi|leuven|louvain|namur|"
    "geneva|genève|geneve|zurich|zürich|basel|bâle|bale|bern|berne|lausanne|lugano|"
    "frankfurt|stuttgart|cologne|köln|koln|düsseldorf|dusseldorf|mannheim|karlsruhe|freiburg|bonn|aachen|"
    "saarbrücken|saarbrucken|munich|münchen|berlin|hamburg|heidelberg|mainz|"
    "milan|milano|turin|torino|genoa|genova|bologna|florence|firenze|venice|venezia|rome|roma|"
    "barcelona|barcelone|bilbao|zaragoza|pamplona|madrid|valencia|andorra|andorre|"
    "amsterdam|rotterdam|utrecht|eindhoven|maastricht|den haag|the hague|"
    "brighton|southampton|cardiff|plymouth|exeter|bournemouth|portsmouth|dover|londres|"
    "vienna|wien|prague|praha|dublin|lisbon|lisboa|warsaw|stockholm|copenhagen|oslo|helsinki"
)
_AUTRE_PAYS = re.compile(rf"\b(?:{_UE_HORS_FRANCE}|{_VILLES_VOISINES})\b", re.I)

# Zone large (ou France) requise dans le lieu pour le télétravail hors de France
_ZONE_LARGE = re.compile(
    r"\b(europe|european|eu|eea|emea|cet|cest|worldwide|anywhere|global|international|france)\b",
    re.I,
)

# URL publique Workday -> composantes (tenant, wdN, site, reste)
_WORKDAY_RE = re.compile(
    r"^https?://([a-zA-Z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+)$"
)


def _get_bytes(url: str) -> bytes:
    r = httpx.get(url, timeout=60, headers={"User-Agent": UA}, follow_redirects=True)
    r.raise_for_status()
    return r.content


def _get_json(url: str) -> dict:
    r = httpx.get(url, timeout=60, headers={"User-Agent": UA}, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def iter_jobs(manifest: dict, get_bytes: Callable[[str], bytes] = _get_bytes) -> Iterator[dict]:
    """Parcourt les fichiers gzip du manifeste un par un, sans jamais en garder plus d'un en mémoire."""
    for nom in manifest.get("chunks") or []:
        url = f"{BASE}/{nom}"
        try:
            raw = get_bytes(url)
            items = json.loads(gzip.decompress(raw))
            del raw
        except (httpx.HTTPError, OSError, ValueError, EOFError) as e:
            log.warning("Agrégateur ATS : fichier %s en échec (%s), on passe au suivant", nom, e)
            continue
        if not isinstance(items, list):
            log.warning("Agrégateur ATS : fichier %s inattendu (liste JSON attendue), ignoré", nom)
            continue
        for job in items:
            if isinstance(job, dict):
                yield job
        del items


def en_france(job: dict) -> bool:
    """Vrai si l'offre est située en France (par le lieu ou par les coordonnées métropolitaines)."""
    loc = (job.get("location") or "").strip()
    if "france" in loc.lower() or sourcer._FRANCE.search(loc):
        return True
    coords = job.get("coords")
    if isinstance(coords, (list, tuple)) and len(coords) == 2:
        if isinstance(coords[0], bool) or isinstance(coords[1], bool):
            return False
        try:
            lat, lon = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            return False
        if 42.3 <= lat <= 51.1 and -4.8 <= lon <= 8.2:
            if sourcer._HORS_UE.search(loc) or _AUTRE_PAYS.search(loc):
                return False
            # Géocodage de l'agrégateur peu fiable (« Medan » placé à Médan, Yvelines) : les coordonnées ne comptent
            # que pour un lieu non précisé ou qui nomme une région ou un département français
            n = geo.norm(loc)
            return n in ("", "not specified", "unspecified", "n/a") or any(
                re.search(rf"\b{re.escape(nom)}\b", n) for nom in (*geo._DEP_PAR_NOM, *geo._REG_PAR_NOM))
    return False


def teletravail_europe(job: dict) -> bool:
    """Vrai si l'offre est en télétravail avec une zone large (Europe, EMEA, monde…) ou la France."""
    loc = (job.get("location") or "").strip()
    if not (job.get("remote") or sourcer._REMOTE_LIEU.search(loc)):
        return False
    return bool(_ZONE_LARGE.search(loc))


def _parse_iso(val) -> Optional[datetime]:
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def retenir(job: dict, c: dict, cfg: dict, depuis: datetime) -> bool:
    """Pré-filtre rapide sans appel réseau : intitulé, fraîcheur, entreprise, France ou télétravail Europe."""
    if not sourcer._keep(job.get("title") or "", c):
        return False
    if job.get("is_recruiter"):
        return False
    vu = _parse_iso(job.get("first_seen"))
    ref = depuis if depuis.tzinfo is not None else depuis.replace(tzinfo=timezone.utc)
    if vu is None or vu < ref:
        return False
    exclues = {
        matching.norm(e)
        for e in (cfg.get("entreprises_exclues", ["Jobgether"]) or [])
        if matching.norm(e)
    }
    comp = matching.norm(job.get("company") or "")
    if comp and comp in exclues:
        return False
    return en_france(job) or (bool(cfg.get("teletravail_europe", True)) and teletravail_europe(job))


def _url_sans_query(url: str) -> str:
    return (url or "").strip().split("#", 1)[0].split("?", 1)[0]


def _last_segment(url: str) -> str:
    path = urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] if "/" in path else path


def external_id(job: dict) -> str:
    """Identifiant stable compatible avec `ats_boards` pour Greenhouse/Lever/Ashby, sinon URL sans query/fragment."""
    url = (job.get("url") or "").strip()
    parsed = ats_boards.parse_ats_url(url)
    if parsed and parsed[0] in DIRECT:
        _, slug = parsed
        job_id = _last_segment(url)
        if job_id and job_id != slug:
            return f"{slug}:{job_id}"
    return _url_sans_query(url)


def _workday_api(url: str) -> Optional[str]:
    """Convertit une URL publique d'offre Workday en URL de l'API JSON `/wday/cxs/...`, ou None."""
    m = _WORKDAY_RE.match(_url_sans_query(url))
    if not m:
        return None
    tenant, wd, site, reste = m.groups()
    return f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{reste.rstrip('/')}"


def _offre_partielle(job: dict, ats_source: str) -> dict:
    """Offre partielle marquée (`PARTIAL_MARK`) quand la description complète n'est pas récupérable ici."""
    title = (job.get("title") or "").strip()
    company = (job.get("company") or "Entreprise non précisée").strip() or "Entreprise non précisée"
    location = (job.get("location") or "").strip()
    url = (job.get("url") or "").strip()
    src = (ats_source or "ats_agregateur").strip().lower()
    return dict(
        source=src,
        external_id=external_id(job),
        url=url,
        apply_url=url,
        ats_type=src,
        title=title,
        company=company,
        location=location or None,
        remote_policy=None,
        description=f"{MARK}\nIntitulé : {title}\nEntreprise : {company}\nLieu : {location}",
    )


def completer(
    job: dict,
    c: dict,
    boards: dict,
    get_json: Callable[[str], dict] = _get_json,
    fetch_board: Callable = ats_boards.fetch_board,
) -> Optional[dict]:
    """Complète une offre de l'agrégateur avec son annonce complète ou renvoie une offre partielle, ou None."""
    url = (job.get("url") or "").strip()
    ats_name = (job.get("ats") or "").strip().lower()
    parsed = ats_boards.parse_ats_url(url)
    partielle = False
    fields: Optional[dict] = None

    if (parsed and parsed[0] in DIRECT) or ats_name in DIRECT:
        if not parsed or parsed[0] not in DIRECT:
            return None
        ats, slug = parsed
        key = (ats, slug)
        if key not in boards:
            try:
                boards[key] = fetch_board(ats, slug, want=lambda t: sourcer._keep(t, c))
            except (ats_boards.BoardNotFound, httpx.HTTPError, ValueError) as e:
                log.debug("Agrégateur ATS : board %s:%s indisponible (%s)", ats, slug, e)
                boards[key] = None
        board = boards[key]
        if board is None:
            return None
        target_id = _last_segment(url)
        url_clean = _url_sans_query(url)
        found = None
        for j in board.jobs:
            jid = str(j.get("id") or "")
            jurl = (j.get("url") or "").strip()
            japply = (j.get("apply_url") or "").strip()
            if (target_id and jid == target_id) or (url and (jurl in (url, url_clean) or japply in (url, url_clean))):
                found = j
                break
        if found is None:
            return None
        if board.company_name:
            company = board.company_name
        else:
            agg_company = (job.get("company") or "").strip()
            if (
                not agg_company
                or agg_company.lower().replace(" ", "").replace("-", "")
                == board.slug.lower().replace(" ", "").replace("-", "")
            ):
                company = None
            else:
                company = agg_company
        fields = ats_boards.to_offer_fields(board, found, company=company)
    elif ats_name == "workday" or _workday_api(url) is not None:
        api_url = _workday_api(url)
        if api_url is not None:
            try:
                data = get_json(api_url)
                info = data["jobPostingInfo"]
                desc = sourcer.html_to_text(info["jobDescription"])
                if not desc:
                    raise ValueError("description Workday vide")
                out_url = info.get("externalUrl") or url
                ho = data.get("hiringOrganization")
                org = ho.get("name") if isinstance(ho, dict) else None
                fields = dict(
                    source="workday",
                    external_id=external_id(job),
                    url=out_url,
                    apply_url=out_url,
                    ats_type="workday",
                    title=info.get("title") or job.get("title") or "",
                    company=job.get("company") or org or "Entreprise non précisée",
                    location=info.get("location") or job.get("location"),
                    remote_policy=None,
                    contract_type=info.get("timeType"),
                    description=desc,
                )
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
                log.debug("Agrégateur ATS : Workday en échec pour %s (%s), offre partielle", url, e)
        if fields is None:
            fields = _offre_partielle(job, ats_name or "workday")
            partielle = True
    else:
        fields = _offre_partielle(job, ats_name or "ats_agregateur")
        partielle = True

    fields["external_id"] = external_id(job)
    fields["title"] = (fields.get("title") or "")[:300]
    fields["company"] = (fields.get("company") or "Entreprise non précisée")[:200]
    est_en_france = en_france(job)
    if teletravail_europe(job) and not est_en_france:
        fields["remote_policy"] = "full_remote"
    else:
        fields["remote_policy"] = fields.get("remote_policy") or None

    if not est_en_france and partielle:
        # Télétravail à l'étranger sans annonce : impossible de vérifier une obligation de résidence
        return None
    if not est_en_france:
        motif = sourcer.restriction_hors_france(
            fields["title"], fields.get("location") or "", fields.get("description") or ""
        )
        if motif:
            log.debug("Agrégateur ATS : télétravail hors France écarté (%s) — %s", motif, fields["title"])
            return None

    return fields


def _lire_etat(path: Path, now: datetime) -> dict:
    """Lit le fichier d'état (last_updated + vus) et purge les entrées de plus de 45 jours."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    seuil = now - timedelta(days=45)
    vus_brut = raw.get("vus") if isinstance(raw.get("vus"), dict) else {}
    vus = {}
    for k, ts in vus_brut.items():
        dt = _parse_iso(ts)
        if dt is not None and dt >= seuil:
            vus[str(k)] = ts
    return {"last_updated": raw.get("last_updated"), "vus": vus}


def _ecrire_etat(path: Path, etat: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        log.warning("Agrégateur ATS : état non enregistré (%s)", e)


def _fait_appel_reseau(job: dict, boards: dict) -> bool:
    url = (job.get("url") or "").strip()
    parsed = ats_boards.parse_ats_url(url)
    if parsed and parsed[0] in DIRECT:
        return parsed not in boards
    return _workday_api(url) is not None


def from_ats_agregateur(
    c: dict,
    get_json: Callable[[str], dict] = _get_json,
    get_bytes: Callable[[str], bytes] = _get_bytes,
    fetch_board: Callable = ats_boards.fetch_board,
    now: Optional[datetime] = None,
) -> Iterator[dict]:
    """Lit le manifeste et les fichiers gzip de job-board-aggregator, puis complète les offres retenues."""
    cfg = sourcer._cfg(c, "agregateur_ats")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    etat_path = get_settings().data_dir / ETAT
    etat = _lire_etat(etat_path, now)
    vus: dict[str, str] = etat["vus"]

    manifest = get_json(MANIFEST)
    last_updated = manifest.get("last_updated")
    if last_updated and last_updated == etat.get("last_updated"):
        log.info("Agrégateur ATS : pas de nouvelles données depuis le dernier passage")
        return

    depuis = now - timedelta(days=int(cfg.get("jours", 3)))
    max_offres = int(cfg.get("max_offres", 40))

    lues = 0
    retenues: list[tuple[datetime, str, dict]] = []
    vus_passe: set[str] = set()
    for job in iter_jobs(manifest, get_bytes=get_bytes):
        lues += 1
        if not retenir(job, c, cfg, depuis):
            continue
        eid = external_id(job)
        if not eid or eid in vus or eid in vus_passe:
            continue
        vus_passe.add(eid)
        vu_dt = _parse_iso(job.get("first_seen")) or depuis
        retenues.append((vu_dt, eid, job))

    # Les plus récentes d'abord
    retenues.sort(key=lambda item: item[0], reverse=True)
    a_traiter = retenues[:max(0, max_offres)]

    boards: dict = {}
    traitees = completes = partielles = ignorees = appels_reseau = 0
    try:
        for _, eid, job in a_traiter:
            fait_appel = _fait_appel_reseau(job, boards)
            if fait_appel and appels_reseau > 0:
                sourcer.polite_pause(0.3, 0.8)
            fields = completer(job, c, boards, get_json=get_json, fetch_board=fetch_board)
            if fait_appel:
                appels_reseau += 1
            vus[eid] = now.isoformat()
            traitees += 1
            if fields is None:
                ignorees += 1
            else:
                if (fields.get("description") or "").startswith(dedup.PARTIAL_MARK):
                    partielles += 1
                else:
                    completes += 1
                yield fields
    finally:
        if traitees == len(retenues) and last_updated is not None:
            etat["last_updated"] = last_updated
        etat["vus"] = vus
        _ecrire_etat(etat_path, etat)
        log.info(
            "Agrégateur ATS : %d offres lues, %d retenues (France ou télétravail Europe), "
            "%d complètes, %d partielles, %d ignorées",
            lues, len(retenues), completes, partielles, ignorees,
        )
