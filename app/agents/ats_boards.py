"""Pages carrières hébergées sur des ATS : API JSON / RSS publiques, prévues pour être lues par des
sites d'emploi. Aucune connexion, aucun contournement.

    greenhouse       boards-api.greenhouse.io/v1/boards/{slug}/jobs
    lever            api.lever.co/v0/postings/{slug}   (et api.eu.lever.co pour les comptes européens)
    ashby            api.ashbyhq.com/posting-api/job-board/{slug}
    workable         apply.workable.com/api/v1/widget/accounts/{slug}
    smartrecruiters  api.smartrecruiters.com/v1/companies/{slug}/postings
    recruitee        {slug}.recruitee.com/api/offers/
    teamtailor       {slug}.teamtailor.com/jobs.rss

Détection automatique : à partir d'un nom d'entreprise (« Kerlab ») ou de l'adresse de sa page
carrières, on retrouve l'ATS et l'identifiant. Résultat mis en cache dans data/ats_detectes.json.

Ligne de commande :  python -m app.agents.ats_boards "Kerlab" "https://www.exemple.fr/carrieres"
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

import httpx

from app.matching import company_key, company_tokens, norm, same_company

log = logging.getLogger(__name__)
UA = "JobHunter/1.0 (usage personnel ; recherche d'emploi)"
ATS_LIST = ["teamtailor", "recruitee", "workable", "lever", "greenhouse", "ashby", "smartrecruiters"]
TIMEOUT = 15


class BoardNotFound(Exception):
    """L'entreprise n'a pas de page carrières sur cet ATS (ou l'identifiant est faux)."""


@dataclass
class Board:
    ats: str
    slug: str
    company_name: Optional[str] = None          # nom affiché par l'ATS, quand il le donne
    jobs: list[dict] = field(default_factory=list)


def _html_to_text(raw: str) -> str:
    from app.agents.sourcer import html_to_text   # import tardif : évite l'import circulaire
    return html_to_text(raw)


def _get(url: str, **params) -> httpx.Response:
    r = httpx.get(url, params=params or None, headers={"User-Agent": UA}, timeout=TIMEOUT, follow_redirects=True)
    if r.status_code in (404, 410):
        raise BoardNotFound(url)
    r.raise_for_status()
    return r


def _join(*parts: Optional[str]) -> str:
    return ", ".join(p for p in parts if p)


def _remote(flag: Optional[str]) -> Optional[str]:
    f = (flag or "").lower()
    if f in ("remote", "true", "fully_remote", "full_remote"):
        return "full_remote"
    if f in ("hybrid", "hybride"):
        return "hybride"
    if f in ("onsite", "on-site", "on_site", "false", "none"):
        return None
    return None


# Chaque lecteur renvoie des offres normalisées : id, title, url, apply_url, location, remote_policy,
# contract_type, description, salary_min, salary_max. `want(titre)` évite de télécharger le détail
# des offres sans intérêt (SmartRecruiters exige un appel par offre).

def _greenhouse(slug: str, want: Callable[[str], bool]) -> Board:
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", content="true").json()
    jobs = [dict(id=j["id"], title=j["title"], url=j["absolute_url"], apply_url=j["absolute_url"],
                 location=(j.get("location") or {}).get("name"),
                 description=_html_to_text(j.get("content", "")) if want(j["title"]) else "")
            for j in data.get("jobs", [])]
    return Board("greenhouse", slug, None, jobs)


def _lever(slug: str, want: Callable[[str], bool]) -> Board:
    data = None
    for host in ("api.lever.co", "api.eu.lever.co"):
        try:
            data = _get(f"https://{host}/v0/postings/{slug}", mode="json").json()
            break
        except BoardNotFound:
            continue
    if data is None:
        raise BoardNotFound(f"lever:{slug}")
    jobs = []
    for j in data:
        lists = "\n".join(f"{l['text']}\n{_html_to_text(l['content'])}" for l in j.get("lists", []))
        cat = j.get("categories") or {}
        jobs.append(dict(
            id=j["id"], title=j["text"], url=j["hostedUrl"], apply_url=j.get("applyUrl") or j["hostedUrl"],
            location=cat.get("location"), contract_type=cat.get("commitment"), remote_policy=_remote(j.get("workplaceType")),
            description=f"{j.get('descriptionPlain', '')}\n\n{lists}\n\n{j.get('additionalPlain', '')}".strip(),
        ))
    return Board("lever", slug, None, jobs)


def _ashby(slug: str, want: Callable[[str], bool]) -> Board:
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", includeCompensation="true").json()
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        desc = j.get("descriptionPlain") or _html_to_text(j.get("descriptionHtml") or "")
        jobs.append(dict(
            id=j["id"], title=j["title"], url=j.get("jobUrl"), apply_url=j.get("applyUrl") or j.get("jobUrl"),
            location=j.get("location"), contract_type=j.get("employmentType"),
            # isRemote vaut aussi true pour les postes hybrides : workplaceType fait foi quand il est donné
            remote_policy=_remote(j.get("workplaceType")) if j.get("workplaceType")
            else ("full_remote" if j.get("isRemote") else None),
            description=f"{desc}\n\nRémunération : {comp}" if comp else desc,
        ))
    return Board("ashby", slug, None, jobs)


def _workable(slug: str, want: Callable[[str], bool]) -> Board:
    data = _get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", details="true").json()
    jobs = []
    for j in data.get("jobs", []):
        desc = "\n\n".join(_html_to_text(j.get(k) or "") for k in ("description", "requirements", "benefits") if j.get(k))
        jobs.append(dict(
            id=j.get("shortcode") or j.get("id"), title=j["title"], url=j.get("url") or j.get("shortlink"),
            apply_url=j.get("application_url") or j.get("url"), location=_join(j.get("city"), j.get("country")),
            contract_type=j.get("employment_type"),
            remote_policy="full_remote" if str(j.get("telecommuting")).lower() == "true" else None, description=desc,
        ))
    return Board("workable", slug, data.get("name"), jobs)


def _smartrecruiters(slug: str, want: Callable[[str], bool]) -> Board:
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    data = _get(base, limit=100).json()
    if not data.get("totalFound"):
        raise BoardNotFound(f"smartrecruiters:{slug}")   # l'API répond 200 + liste vide pour un nom inconnu
    name, jobs = None, []
    for j in data.get("content", []):
        name = name or (j.get("company") or {}).get("name")
        loc = j.get("location") or {}
        job = dict(id=j["id"], title=j["name"], url=None, apply_url=None,
                   location=_join(loc.get("city"), (loc.get("country") or "").upper() or None),
                   contract_type=(j.get("typeOfEmployment") or {}).get("label"),
                   remote_policy="full_remote" if loc.get("remote") else ("hybride" if loc.get("hybrid") else None),
                   description="")
        if want(j["name"]):
            try:
                d = _get(j.get("ref") or f"{base}/{j['id']}").json()
                sections = (d.get("jobAd") or {}).get("sections") or {}
                job["description"] = "\n\n".join(
                    f"{s.get('title', '')}\n{_html_to_text(s.get('text') or '')}".strip()
                    for s in sections.values() if isinstance(s, dict) and s.get("text"))
                job["url"], job["apply_url"] = d.get("postingUrl"), d.get("applyUrl") or d.get("postingUrl")
            except (httpx.HTTPError, BoardNotFound):
                pass
        job["url"] = job["url"] or f"https://jobs.smartrecruiters.com/{slug}/{j['id']}"
        job["apply_url"] = job["apply_url"] or job["url"]
        jobs.append(job)
    return Board("smartrecruiters", slug, name, jobs)


def _recruitee(slug: str, want: Callable[[str], bool]) -> Board:
    data = _get(f"https://{slug}.recruitee.com/api/offers/").json()
    name, jobs = None, []
    for j in data.get("offers", []):
        name = name or j.get("company_name")
        sal = j.get("salary") or {}
        mult = 12 if (sal.get("period") or "year") == "month" else 1
        jobs.append(dict(
            id=j["id"], title=j["title"], url=j.get("careers_url"), apply_url=j.get("careers_apply_url") or j.get("careers_url"),
            location=j.get("location") or _join(j.get("city"), j.get("country")),
            contract_type=j.get("employment_type_code"),
            remote_policy="full_remote" if j.get("remote") else ("hybride" if j.get("hybrid") else None),
            salary_min=int(sal["min"]) * mult if sal.get("min") else None,
            salary_max=int(sal["max"]) * mult if sal.get("max") else None,
            description="\n\n".join(_html_to_text(j.get(k) or "") for k in ("description", "requirements") if j.get(k)),
        ))
    return Board("recruitee", slug, name, jobs)


_TT = "{https://teamtailor.com/locations}"


def _teamtailor(slug: str, want: Callable[[str], bool]) -> Board:
    r = _get(f"https://{slug}.teamtailor.com/jobs.rss")
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError as e:
        raise BoardNotFound(f"teamtailor:{slug}") from e
    channel = root.find("channel")
    if channel is None:
        raise BoardNotFound(f"teamtailor:{slug}")
    jobs = []
    for it in channel.findall("item"):
        link = (it.findtext("link") or "").strip()
        locs = [_join(l.findtext(f"{_TT}city") or l.findtext(f"{_TT}name"), l.findtext(f"{_TT}country"))
                for l in it.iter(f"{_TT}location")]
        jobs.append(dict(
            id=(it.findtext("guid") or link).strip(), title=(it.findtext("title") or "").strip(), url=link, apply_url=link,
            location=" / ".join(l for l in locs if l) or None, remote_policy=_remote(it.findtext("remoteStatus")),
            description=_html_to_text(it.findtext("description") or ""),
        ))
    return Board("teamtailor", slug, (channel.findtext("title") or "").strip() or None, jobs)


READERS: dict[str, Callable[[str, Callable[[str], bool]], Board]] = {
    "greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "workable": _workable,
    "smartrecruiters": _smartrecruiters, "recruitee": _recruitee, "teamtailor": _teamtailor,
}


def fetch_board(ats: str, slug: str, want: Callable[[str], bool] = lambda t: True) -> Board:
    if ats not in READERS:
        raise ValueError(f"ATS inconnu : {ats} (connus : {', '.join(READERS)})")
    return READERS[ats](slug, want)


def to_offer_fields(board: Board, job: dict, company: Optional[str] = None) -> dict:
    """Offre de l'ATS -> champs de `Offer` (pour upsert_offer / la fusion)."""
    return dict(
        source=board.ats, external_id=f"{board.slug}:{job['id']}", url=job.get("url") or job.get("apply_url"),
        apply_url=job.get("apply_url") or job.get("url"), ats_type=board.ats, title=(job.get("title") or "")[:300],
        company=(company or board.company_name or board.slug.replace("-", " ").title())[:200],
        location=job.get("location"), remote_policy=job.get("remote_policy"), contract_type=job.get("contract_type"),
        salary_min=job.get("salary_min"), salary_max=job.get("salary_max"), description=job.get("description") or "",
    )


# ───────────────────────── Détection de l'ATS d'une entreprise ─────────────────────────

URL_RULES: list[tuple[str, re.Pattern]] = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)")),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)")),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/(?!api/|j/)([\w-]+)")),
    ("workable", re.compile(r"([\w-]+)\.workable\.com")),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)")),
    ("recruitee", re.compile(r"([\w-]+)\.recruitee\.com")),
    ("teamtailor", re.compile(r"([\w-]+)\.teamtailor\.com")),
]
_NOT_SLUGS = {"www", "app", "api", "jobs", "careers", "apply", "boards", "job-boards", "embed", "cdn", "assets", "static"}


def parse_ats_url(url: str) -> Optional[tuple[str, str]]:
    for ats, pat in URL_RULES:
        m = pat.search(url)
        if m and m.group(1).lower() not in _NOT_SLUGS:
            return ats, m.group(1).strip("/")
    return None


def slug_candidates(name: str) -> list[str]:
    key = company_tokens(name)
    full = norm(name).split()
    cands = ["".join(key), "-".join(key), "".join(full), "-".join(full)]
    return list(dict.fromkeys(c for c in cands if len(c) >= 2))[:3]


def _name_ok(requested: str, board: Board) -> bool:
    if board.company_name and norm(board.company_name).replace(" ", "") != board.slug.replace("-", ""):
        return same_company(requested, board.company_name)
    # L'ATS ne donne pas de nom : l'identifiant doit correspondre au nom entier (pas à un morceau)
    return board.slug.replace("-", "") == company_key(requested).replace(" ", "")


def _greenhouse_name(slug: str) -> Optional[str]:
    try:
        return _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}").json().get("name")
    except (httpx.HTTPError, BoardNotFound, ValueError):
        return None


def probe(ats: str, slug: str) -> Optional[Board]:
    try:
        b = fetch_board(ats, slug, want=lambda t: False)
    except BoardNotFound:
        return None
    except (httpx.HTTPError, ValueError) as e:
        log.debug("ATS %s:%s injoignable : %s", ats, slug, e)
        return None
    if ats == "greenhouse" and not b.company_name:
        b.company_name = _greenhouse_name(slug)
    return b


def detect_from_page(url: str) -> Optional[tuple[str, str]]:
    """Page carrières de l'entreprise : on cherche un lien ou un script d'ATS dans son code."""
    if found := parse_ats_url(url):
        return found
    try:
        r = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=TIMEOUT, follow_redirects=True)
    except httpx.HTTPError:
        return None
    if found := parse_ats_url(str(r.url)):
        return found
    for m in re.finditer(r'(?:href|src)=["\']([^"\']+)["\']', r.text or ""):
        if found := parse_ats_url(m.group(1)):
            return found
    return None


class Cache:
    POS_DAYS, NEG_DAYS = 30, 14

    def __init__(self, path: Optional[Path] = None):
        if path is None:
            from app.config import get_settings
            path = get_settings().data_dir / "ats_detectes.json"
        self.path = path
        try:
            self.data: dict = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, key: str) -> tuple[bool, Optional[dict]]:
        e = self.data.get(key)
        if not e:
            return False, None
        age = datetime.now(timezone.utc) - datetime.fromisoformat(e["verifie_le"])
        if age > timedelta(days=self.POS_DAYS if e.get("ats") else self.NEG_DAYS):
            return False, None
        return True, ({"ats": e["ats"], "slug": e["slug"]} if e.get("ats") else None)

    def put(self, key: str, value: Optional[dict], label: str) -> None:
        self.data[key] = {"nom": label, "ats": (value or {}).get("ats"), "slug": (value or {}).get("slug"),
                          "verifie_le": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            log.warning("Cache ATS non enregistré : %s", e)


def detect(name_or_url: str, cache: Optional[Cache] = None, pause: float = 0.2) -> Optional[dict]:
    """{'ats': 'teamtailor', 'slug': 'kerlab'} ou None. Accepte un nom d'entreprise ou une URL."""
    target = (name_or_url or "").strip()
    if not target:
        return None
    cache = cache if cache is not None else Cache()
    key = target.lower() if target.startswith("http") else company_key(target)
    hit, value = cache.get(key)
    if hit:
        return value

    result = None
    if target.startswith("http"):
        if found := detect_from_page(target):
            result = {"ats": found[0], "slug": found[1]}
    else:
        # Une entreprise garde souvent un vieux compte vide sur un ATS qu'elle n'utilise plus : on les
        # interroge tous et on retient celui qui publie le plus d'offres (un compte vide en dernier recours).
        fallback = None
        for slug in slug_candidates(target):
            boards = []
            for ats in ATS_LIST:
                b = probe(ats, slug)
                time.sleep(pause)
                if b and _name_ok(target, b):
                    boards.append(b)
            live = [b for b in boards if b.jobs]
            if live:
                best = max(live, key=lambda b: len(b.jobs))
                result = {"ats": best.ats, "slug": best.slug}
                break
            if boards and fallback is None:
                fallback = {"ats": boards[0].ats, "slug": boards[0].slug}
        result = result or fallback
    cache.put(key, result, target)
    log.info("ATS de « %s » : %s", target, f"{result['ats']}:{result['slug']}" if result else "introuvable")
    return result


def parse_board_spec(spec: str) -> Optional[tuple[str, str]]:
    """« teamtailor:kerlab » -> ('teamtailor', 'kerlab')."""
    if ":" in spec and not spec.startswith("http"):
        ats, slug = spec.split(":", 1)
        ats = ats.strip().lower()
        if ats in READERS and slug.strip():
            return ats, slug.strip()
    return None


def iter_targets(src: dict, cache: Optional[Cache] = None) -> Iterable[tuple[str, str, Optional[str]]]:
    """(ats, slug, nom d'entreprise) pour toutes les pages carrières de la config."""
    seen = set()
    for b in src.get("greenhouse_boards") or []:
        seen.add(("greenhouse", b))
        yield "greenhouse", b, None
    for c in src.get("lever_companies") or []:
        seen.add(("lever", c))
        yield "lever", c, None
    for spec in src.get("ats_boards") or []:
        if (p := parse_board_spec(str(spec))) and p not in seen:
            seen.add(p)
            yield p[0], p[1], None
        elif not p:
            log.warning("ats_boards : « %s » ignoré (format attendu « ats:identifiant »)", spec)
    cache = cache if cache is not None else Cache()
    for target in src.get("entreprises_cibles") or []:
        found = detect(str(target), cache)
        if not found:
            log.warning("Entreprise cible « %s » : aucune page carrières Greenhouse/Lever/Ashby/Workable/"
                        "SmartRecruiters/Recruitee/Teamtailor trouvée", target)
            continue
        p = (found["ats"], found["slug"])
        if p not in seen:
            seen.add(p)
            yield p[0], p[1], None if str(target).startswith("http") else str(target)
    # Entreprises dont une offre t'est déjà parvenue (alerte Indeed, LinkedIn…) et dont la page carrières a
    # été trouvée : on la suit aussi, pour voir leurs prochaines offres dès leur publication.
    if src.get("suivre_entreprises_detectees", True):
        for e in list(cache.data.values()):
            p = (e.get("ats"), e.get("slug"))
            if p[0] and p[1] and p not in seen:
                seen.add(p)
                yield p[0], p[1], None if str(e.get("nom", "")).startswith("http") else e.get("nom")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for arg in sys.argv[1:]:
        res = detect(arg)
        if not res:
            print(f"{arg} : aucun ATS trouvé")
            continue
        b = fetch_board(res["ats"], res["slug"], want=lambda t: False)
        print(f"{arg} : {res['ats']}:{res['slug']} ({len(b.jobs)} offres en ligne) — à mettre dans ats_boards si tu veux")
