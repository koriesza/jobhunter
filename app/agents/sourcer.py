"""Agent 1 — Sourcer : collecte + déduplication.

Sources intégrées (toutes officielles ou publiques, sans contournement anti-bot) :
  - API France Travail « Offres d'emploi v2 » (retirée du libre-service : désactivée par défaut)
  - Pages carrières hébergées sur Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee et
    Teamtailor (API JSON / RSS publiques prévues pour ça, voir app/agents/ats_boards.py), avec
    détection automatique de l'ATS à partir du nom de l'entreprise (`entreprises_cibles`)
  - Agrégateurs à API publique : Jooble (clé gratuite sur demande, 100 requêtes par jour, offres françaises,
    extraits complétés chez l'employeur), Adzuna (clé payante, offres françaises, extraits complétés chez
    l'employeur), Himalayas et Jobicy (télétravail, sans clé), Arbeitnow (sans clé : France + télétravail
    accessible depuis la France, annonces en anglais ou en français)
  - Agrégateur ATS libre (job-board-aggregator sur GitHub, sans clé, mise à jour quotidienne : France + télétravail
    en Europe, annonces complétées chez l'employeur via Greenhouse/Lever/Ashby/Workday, voir app/agents/ats_agregateur.py)
  - Import manuel depuis le dashboard (URL + texte collé) pour LinkedIn, WTTJ, Indeed…
  - `fetch_page_text` : rendu Playwright d'une page carrière précise, à rythme humain

Chaque offre passe par `upsert_offer` : rejet si (source, external_id) existe déjà ; si la même annonce
existe via une autre source (même entreprise, intitulé proche, lieu compatible), on garde une seule
offre, la plus complète (app/agents/dedup.py).
"""
from __future__ import annotations

import html
import logging
import math
import random
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Iterable, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings, load_criteres
from app.models import Offer

log = logging.getLogger(__name__)
UA = "JobHunter/1.0 (usage personnel ; recherche d'emploi)"


# ───────────────────────── Utilitaires ─────────────────────────

class _Text(HTMLParser):
    BLOCK = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "tr", "ul", "ol"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(raw: str) -> str:
    p = _Text()
    p.feed(html.unescape(raw or ""))
    text = "".join(p.parts)
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def title_matches(title: str, c: dict) -> bool:
    """Pré-filtre large sur le titre : évite de stocker 300 offres de dev pour une board Greenhouse."""
    words = set()
    for t in c.get("postes_cibles", []) + c.get("titres_proches", []):
        words |= {w for w in re.findall(r"[a-zà-ÿ]{4,}", t.lower())}
    # Mots de fonction trop génériques : seuls, ils laisseraient passer n'importe quel poste
    words -= {"manager", "responsable", "charge", "chargé", "head", "engineer", "ingenieur", "ingénieur",
              "specialist", "consultant", "senior", "junior", "lead", "chef", "business", "developer",
              "developpeur", "développeur", "officer", "assistant", "assistante"}
    return any(w in title.lower() for w in words)


def upsert_offer(db: Session, **fields) -> Optional[Offer]:
    """Nouvelle offre -> l'offre créée. Doublon -> None, sauf si la nouvelle version a remplacé une
    offre déjà notée avec moins d'infos : l'offre existante est alors renvoyée, pour être renotée."""
    from app.agents import dedup

    if db.scalar(select(Offer.id).where(Offer.source == fields["source"], Offer.external_id == fields["external_id"])):
        return None
    given = fields.pop("content_hash", None)   # fourni = entreprise inconnue : comparaison exacte seulement
    h = given or Offer.compute_hash(fields["company"], fields["title"], fields.get("location"))
    existing = dedup.find_duplicate(db, fields, h, fuzzy=given is None)
    if existing is not None:
        res = dedup.merge(existing, fields)
        db.flush()
        log.info("Doublon inter-sources (%s) : %s — %s déjà en base (offre %s)%s", fields["source"], fields["company"],
                 fields["title"], existing.id, {"renoter": ", remplacée par la version complète",
                                                "complete": ", infos ajoutées"}.get(res, ""))
        return existing if res == "renoter" else None
    offer = Offer(content_hash=h, other_sources=[], **fields)
    db.add(offer)
    db.flush()
    return offer


def polite_pause(a: float = 1.5, b: float = 4.0) -> None:
    time.sleep(random.uniform(a, b))


# ───────────────────────── Sources ─────────────────────────

def from_board(ats: str, slug: str, c: dict, company: Optional[str] = None) -> Iterable[dict]:
    """Offres d'une page carrières d'ATS dont l'intitulé correspond aux postes visés."""
    from app.agents import ats_boards

    try:
        board = ats_boards.fetch_board(ats, slug, want=lambda t: title_matches(t, c))
    except ats_boards.BoardNotFound:
        log.warning("Page carrières %s:%s introuvable (identifiant à vérifier dans criteres.yaml)", ats, slug)
        return
    for job in board.jobs:
        title = job.get("title") or ""
        if title_matches(title, c) and not title_excluded(title, c):
            yield ats_boards.to_offer_fields(board, job, company=company)


def title_excluded(title: str, c: dict) -> bool:
    """Stage, alternance… (exclusions_titre) : inutile de stocker l'offre, le Scorer la rejetterait."""
    from app.matching import norm
    t = norm(title)
    return any(re.search(rf"\b{re.escape(norm(w))}\b", t) for w in c.get("exclusions_titre", []) if norm(w))


def from_greenhouse(board: str, c: dict) -> Iterable[dict]:
    return from_board("greenhouse", board, c)


def from_lever(company: str, c: dict) -> Iterable[dict]:
    return from_board("lever", company, c)


class FranceTravail:
    """API Offres d'emploi v2. Vérifie les URL et scopes dans ta console francetravail.io si l'API évolue."""
    TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token"
    SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"

    def __init__(self):
        s = get_settings()
        self.client_id, self.secret = s.france_travail_client_id, s.france_travail_client_secret
        self._token: Optional[str] = None

    def token(self) -> str:
        if not self._token:
            r = httpx.post(self.TOKEN_URL, params={"realm": "/partenaire"}, timeout=30, data={
                "grant_type": "client_credentials", "client_id": self.client_id,
                "client_secret": self.secret, "scope": "api_offresdemploiv2 o2dsoffre",
            })
            r.raise_for_status()
            self._token = r.json()["access_token"]
        return self._token

    def search(self, c: dict) -> Iterable[dict]:
        if not (self.client_id and self.secret):
            log.info("France Travail non configuré, source ignorée")
            return
        cfg = c["sourcing"]["france_travail"]
        n = c["sourcing"].get("max_offres_par_source", 50)
        from app import geo
        deps = cfg.get("departements") or geo.departements_of((c.get("localisation") or {}).get("villes") or [])
        for kw in _keywords(c, cfg):
            for dep in deps:
                r = httpx.get(self.SEARCH_URL, timeout=30, headers={"Authorization": f"Bearer {self.token()}"},
                              params={"motsCles": kw, "departement": dep, "range": f"0-{n - 1}", "publieeDepuis": 7})
                if r.status_code == 204:
                    continue
                r.raise_for_status()
                for j in r.json().get("resultats", []):
                    yield dict(
                        source="france_travail", external_id=j["id"],
                        url=(j.get("origineOffre") or {}).get("urlOrigine")
                            or f"https://candidat.francetravail.fr/offres/recherche/detail/{j['id']}",
                        apply_url=(j.get("contact") or {}).get("urlPostulation"),
                        ats_type="email" if (j.get("contact") or {}).get("courriel") else None,
                        contact_email=(j.get("contact") or {}).get("courriel"),
                        title=j["intitule"], company=(j.get("entreprise") or {}).get("nom") or "Entreprise non précisée",
                        location=(j.get("lieuTravail") or {}).get("libelle"), contract_type=j.get("typeContrat"),
                        description=f"{j.get('description', '')}\n\nSalaire : {(j.get('salaire') or {}).get('libelle', 'non précisé')}",
                    )
                polite_pause(0.3, 0.8)


# ───────────────────────── Agrégateurs (API publiques) ─────────────────────────

def _cfg(c: dict, name: str) -> dict:
    return (c.get("sourcing") or {}).get(name) or {}


def _keywords(c: dict, cfg: dict) -> list[str]:
    return [str(k) for k in (cfg.get("mots_cles") or c.get("postes_cibles") or []) if str(k).strip()]


def _keep(title: str, c: dict) -> bool:
    return bool(title) and title_matches(title, c) and not title_excluded(title, c)


def _eur(v) -> Optional[int]:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if n > 1000 else None


def _get_json(url: str, params: dict) -> dict:
    r = httpx.get(url, params=params, timeout=30, headers={"User-Agent": UA, "Accept": "application/json"})
    r.raise_for_status()
    return r.json()


ADZUNA_MARK = "[ANNONCE COMPLÈTE INACCESSIBLE — Adzuna ne donne qu'un extrait de l'annonce]"


def from_adzuna(c: dict) -> Iterable[dict]:
    """Adzuna (offres françaises agrégées). Clé payante : essai limité à 25 appels par mois, puis à partir de 8 £/mois (developer.adzuna.com). L'API ne renvoie qu'un extrait :
    l'offre est marquée partielle, JobHunter cherche ensuite l'annonce complète chez l'employeur (enrich.py)."""
    s, cfg = get_settings(), _cfg(c, "adzuna")
    if not (s.adzuna_app_id and s.adzuna_app_key):
        log.info("Adzuna : pas de clé (ADZUNA_APP_ID / ADZUNA_APP_KEY), source ignorée")
        return
    villes = cfg.get("lieux") or (c.get("localisation") or {}).get("villes") or [""]
    n = min(int(c["sourcing"].get("max_offres_par_source", 50)), 50)
    for kw in _keywords(c, cfg):
        for ville in villes:
            params = {"app_id": s.adzuna_app_id, "app_key": s.adzuna_app_key, "what": kw, "results_per_page": n,
                      "max_days_old": int(cfg.get("jours", 7)), "sort_by": "date"}
            if ville:
                params |= {"where": ville, "distance": int(cfg.get("distance_km", 30))}
            for j in _get_json("https://api.adzuna.com/v1/api/jobs/fr/search/1", params).get("results", []):
                title = html_to_text(j.get("title") or "")
                if not _keep(title, c):
                    continue
                contract = {"permanent": "CDI", "contract": "CDD"}.get(j.get("contract_type") or "")
                yield dict(
                    source="adzuna", external_id=str(j["id"]), url=j.get("redirect_url") or "",
                    apply_url=None, ats_type=None, title=title[:300],
                    company=((j.get("company") or {}).get("display_name") or "Entreprise non précisée")[:200],
                    location=((j.get("location") or {}).get("display_name") or ville or None),
                    contract_type=contract, salary_min=_eur(j.get("salary_min")) if j.get("salary_is_predicted") != "1" else None,
                    salary_max=_eur(j.get("salary_max")) if j.get("salary_is_predicted") != "1" else None,
                    description=f"{ADZUNA_MARK}\nIntitulé : {title}\n{html_to_text(j.get('description') or '')}",
                )
            polite_pause(0.5, 1.2)


JOOBLE_MARK = "[ANNONCE COMPLÈTE INACCESSIBLE — Jooble ne donne qu'un extrait de l'annonce]"


def from_jooble(c: dict, now: Optional[datetime] = None) -> Iterable[dict]:
    """Jooble (offres françaises agrégées). Clé gratuite sur demande (fr.jooble.org/api/about), valable pour un seul
    pays : 100 requêtes par jour et par clé. Comme Adzuna, l'API ne renvoie qu'un extrait : offre marquée partielle,
    l'annonce complète est cherchée chez l'employeur (enrich.py)."""
    from app import quotas
    s, cfg = get_settings(), _cfg(c, "jooble")
    if not s.jooble_api_key:
        log.info("Jooble : pas de clé (JOOBLE_API_KEY), source ignorée")
        return
    local = now if now is not None else datetime.now(quotas.PARIS)
    local = local.replace(tzinfo=quotas.PARIS) if local.tzinfo is None else local.astimezone(quotas.PARIS)
    jour = local.strftime("%Y-%m-%d")
    max_jour = int(cfg.get("max_requetes_jour", 95))
    etat = quotas.lire("jooble")
    curseur = int(etat.get("curseur", 0) or 0)
    requetes = int(etat.get("requetes", 0) or 0) if etat.get("jour") == jour else 0
    restants = max_jour - requetes
    if restants <= 0:
        log.info("Jooble : quota du jour utilisé (%d requêtes)", requetes)
        return
    couples = [(kw, (ville, rayon)) for kw in _keywords(c, cfg) for (ville, rayon) in jooble_lieux(c, cfg)]
    if not couples:
        return
    budget = min(int(cfg.get("max_requetes", 40)),
                 math.ceil(restants / quotas.passages_restants(quotas.collecte_heures(c), local)))
    n_appels = min(budget, len(couples))
    if n_appels <= 0:
        return
    host = cfg.get("domaine") or "fr.jooble.org"
    depart = curseur % len(couples)
    faites = 0
    for i in range(n_appels):
        kw, (ville, rayon) = couples[(depart + i) % len(couples)]
        try:
            r = httpx.post(f"https://{host}/api/{s.jooble_api_key}", timeout=30,
                           headers={"User-Agent": UA, "Content-Type": "application/json"},
                           json={"keywords": kw, "location": ville, "radius": str(rayon),
                                 "page": 1, "ResultOnPage": min(int((c.get("sourcing") or {}).get("max_offres_par_source", 50)), 50)})
            r.raise_for_status()
        finally:
            requetes += 1
            curseur += 1
            faites += 1
            quotas.ecrire("jooble", {"jour": jour, "requetes": requetes, "curseur": curseur})
        for j in r.json().get("jobs", []):
            title = html_to_text(j.get("title") or "")
            if not _keep(title, c):
                continue
            yield dict(
                source="jooble", external_id=str(j.get("id")), url=j.get("link") or "", apply_url=None, ats_type=None,
                title=title[:300], company=(j.get("company") or "Entreprise non précisée")[:200],
                location=j.get("location") or ville, contract_type=j.get("type") or None,
                description=f"{JOOBLE_MARK}\nIntitulé : {title}\n"
                            + (f"Salaire : {j['salary']}\n" if j.get("salary") else "")
                            + html_to_text(j.get("snippet") or ""),
            )
        polite_pause(0.5, 1.2)
    log.info("Jooble : %d requêtes ce passage, %d/%d aujourd'hui", faites, requetes, max_jour)


JOOBLE_RAYONS = (0, 4, 8, 16, 26, 40, 80)       # seules valeurs acceptées par l'API Jooble


def jooble_rayon(km: int) -> int:
    """Rayon Jooble juste au-dessus du tien (le Scorer coupe ensuite au kilomètre près)."""
    return next((r for r in JOOBLE_RAYONS if r >= km), JOOBLE_RAYONS[-1])


def jooble_lieux(c: dict, cfg: dict) -> list[tuple[str, int]]:
    """(lieu, rayon Jooble) : tes villes avec LEUR rayon, ou les lieux propres à Jooble (sourcing.jooble.lieux)
    avec sourcing.jooble.rayon_km. Sans ville : toute la France."""
    from app import geo
    if cfg.get("lieux"):
        return [(str(v), jooble_rayon(int(cfg.get("rayon_km", 40)))) for v in cfg["lieux"]]
    pairs = geo.villes_et_rayons(c.get("localisation") or {})
    return [(v, jooble_rayon(r)) for v, r in pairs] or [("France", 0)]


def _remote_ok(zones: Iterable[str], accepted: Iterable[str]) -> bool:
    """Poste en télétravail ouvert depuis la France : aucune restriction, ou une zone qui inclut la France."""
    zones = [str(z).lower() for z in zones or [] if str(z).strip()]
    ok = {a.lower() for a in accepted}
    return not zones or any(z in ok or any(a in z for a in ok) for z in zones)


def _remote_label(zones: list) -> str:
    zones = [str(z) for z in zones or []]
    if not zones:
        return "Télétravail (monde entier)"
    if any(z.lower() == "france" for z in zones):
        return "Télétravail (France)" if len(zones) == 1 else f"Télétravail (France et {len(zones) - 1} autres pays)"
    return f"Télétravail ({', '.join(zones[:4])})"[:200]


REMOTE_ZONES = ["france", "europe", "emea", "eu", "anywhere", "worldwide", "remote"]


def from_himalayas(c: dict) -> Iterable[dict]:
    """Himalayas : offres en télétravail, API publique sans clé (himalayas.app/docs/remote-jobs-api)."""
    cfg = _cfg(c, "himalayas")
    for kw in _keywords(c, cfg):
        data = _get_json("https://himalayas.app/jobs/api/search",
                         {"q": kw, "country": cfg.get("pays", "France"), "sort": "recent", "page": 1})
        for j in data.get("jobs", []):
            title = j.get("title") or ""
            zones = j.get("locationRestrictions") or []
            if not _keep(title, c) or not _remote_ok(zones, REMOTE_ZONES):
                continue
            eur = (j.get("currency") or "").upper() == "EUR"
            yield dict(
                source="himalayas", external_id=str(j.get("guid") or j.get("applicationLink")),
                url=j.get("applicationLink") or j.get("guid"), apply_url=None, ats_type=None, title=title[:300],
                company=(j.get("companyName") or "Entreprise non précisée")[:200],
                location=_remote_label(zones),
                remote_policy="full_remote", contract_type=j.get("employmentType"),
                salary_min=_eur(j.get("minSalary")) if eur else None, salary_max=_eur(j.get("maxSalary")) if eur else None,
                description=html_to_text(j.get("description") or j.get("excerpt") or ""),
            )
        polite_pause(0.8, 1.6)


def from_jobicy(c: dict) -> Iterable[dict]:
    """Jobicy : offres en télétravail, API publique sans clé. Le lien de candidature reste celui de Jobicy
    (condition d'utilisation de leur API)."""
    cfg = _cfg(c, "jobicy")
    for kw in _keywords(c, cfg):
        for geo in cfg.get("zones") or ["france"]:
            data = _get_json("https://jobicy.com/api/jobs", {"count": 50, "geo": geo, "tag": kw[:50]})
            for j in data.get("jobs", []):
                title = html_to_text(j.get("jobTitle") or "")
                zone = j.get("jobGeo") or ""
                if not _keep(title, c) or not _remote_ok([zone], REMOTE_ZONES):
                    continue
                eur = (j.get("salaryCurrency") or "").upper() == "EUR"
                types = j.get("jobType") or []
                yield dict(
                    source="jobicy", external_id=str(j.get("id")), url=j.get("url"), apply_url=None, ats_type=None,
                    title=title[:300], company=(j.get("companyName") or "Entreprise non précisée")[:200],
                    location=f"Télétravail ({zone or 'monde entier'})"[:200], remote_policy="full_remote",
                    contract_type=", ".join(types) if isinstance(types, list) else str(types),
                    salary_min=_eur(j.get("salaryMin")) if eur else None, salary_max=_eur(j.get("salaryMax")) if eur else None,
                    description=html_to_text(j.get("jobDescription") or j.get("jobExcerpt") or ""),
                )
            polite_pause(0.8, 1.6)


# ───────────────────────── Arbeitnow ─────────────────────────
# Base très germanique (un tiers des annonces en allemand) : on ne garde que les postes en France (sur site,
# hybride ou télétravail) et les postes en télétravail à l'étranger ACCESSIBLES depuis la France : pays de l'UE,
# de l'EEE ou Suisse, aucune obligation de résider ailleurs, et annonce en anglais ou en français sans langue
# exigée autre que l'anglais / le français (l'allemand « apprécié » passe, l'allemand exigé non).

ARBEITNOW_URL = "https://www.arbeitnow.com/api/job-board-api"

# Mots-outils propres à chaque langue (aucun mot commun à deux listes)
_STOP = {
    "en": {"the", "and", "you", "with", "our", "are", "will", "your", "for", "this", "that", "have", "from", "who"},
    "fr": {"le", "les", "et", "vous", "nous", "des", "pour", "avec", "une", "du", "est", "dans", "sur", "votre"},
    "de": {"und", "der", "die", "das", "wir", "sie", "mit", "für", "ist", "nicht", "auf", "ein", "eine", "bei",
           "oder", "auch", "sind", "werden", "deine", "dein", "ihre", "unser", "unsere", "zu", "von", "dich", "uns"},
    "nl": {"het", "een", "wij", "voor", "zijn", "jouw", "bij", "naar", "ook", "jij", "je", "onze", "wordt", "werken"},
}

# Langues qu'on ne parle pas : exigées dans l'annonce => poste hors profil
_LANGUES = r"german|deutsch|dutch|nederlands|italian|spanish|polish|swedish|danish|norwegian|finnish|czech|portuguese"
_EXIGE = re.compile(r"\b(fluent|fluency|native|mother tongue|proficien\w*|excellent|strong|business|professional|"
                    r"very good|good|working|full|required|mandatory|must|essential|c1|c2|b2|verhandlungssicher|"
                    r"fließend|fliessend|sehr gute?)\b")
_OPTION = re.compile(r"\b(plus|nice[- ]to[- ]have|bonus|advantage\w*|asset|helpful|beneficial|preferred|ideally|"
                     r"optional|not required|not a must|is welcome|a benefit|would be great|wünschenswert|von vorteil)\b")
_LANGUE_TITRE = re.compile(rf"\b({_LANGUES})\b|\bdach\b|\bbenelux\b|\(m/w/d\)|\bwerkstudent|\bworking[\s-]?students?\b", re.I)

# Télétravail : pays d'où l'on peut travailler depuis la France
_PAYS_UE = ("france|germany|deutschland|austria|österreich|belgium|netherlands|nederland|luxembourg|ireland|spain|"
            "portugal|italy|switzerland|schweiz|suisse|poland|czech|denmark|sweden|norway|finland|estonia|latvia|"
            "lithuania|greece|cyprus|malta|slovakia|slovenia|croatia|hungary|romania|bulgaria|iceland")
_EUROPE = rf"europe|european union|\beu\b|\beea\b|emea|cet|cest|{_PAYS_UE}"
_HORS_UE = re.compile(r"\b(uk|u\.k\.|united kingdom|england|scotland|wales|london|manchester|usa|u\.s\.|us|"
                      r"united states|america|americas|north america|latam|canada|toronto|new york|san francisco|"
                      r"birmingham|bristol|edinburgh|glasgow|leeds|cambridge|oxford|chelmsford|reading|belfast|"
                      r"boston|seattle|austin|chicago|los angeles|"
                      r"india|australia|singapore|apac|brazil|mexico|israel|uae|dubai|japan|south africa|"
                      r"pst|est|cst)\b", re.I)
# « must be based in Germany », « remote within Germany », « right to work in the UK », « deutschlandweit »…
_RESIDENCE = re.compile(r"\b(?:must|need to|needs to|required to|have to|should|only|exclusively|currently)\b[^.\n]{0,30}?"
                        r"\b(?:be |reside |live |located |based )?(?:based|located|living|residing|resident|reside|live)"
                        r"\s+(?:in|within)\s+(?:the\s+)?([a-zäöü .-]{2,30})", re.I)
_REMOTE_PAYS = re.compile(r"\bremote\s*(?:\(|-|–|within|in|from)\s*(?:the\s+)?([a-zäöü .]{2,25})", re.I)
_DROIT_TRAVAIL = re.compile(r"\b(?:right|authori[sz]ation|authori[sz]ed|eligible|permit)\b[^.\n]{0,25}\bwork\b[^.\n]{0,15}"
                            r"\bin\s+(?:the\s+)?([a-z .]{2,20})", re.I)
# Télétravail ouvert à toute l'Europe (ou au monde) : mention explicite dans l'intitulé, le lieu ou le texte
_LARGE = r"europe|european|\beu\b|\beea\b|emea|\bcet\b|\bcest\b|worldwide|anywhere|global|international"
_OUVERT = re.compile(rf"\b(?:remote|anywhere|work from|distributed|home ?office|location)\b[^.\n]{{0,60}}(?:{_LARGE}|\bfrance\b)|"
                     rf"(?:{_LARGE}|\bfrance\b)[^.\n]{{0,25}}\b(?:remote|based|timezones?|time zones?)\b", re.I)
_HABILITATION = re.compile(r"\b(?:sc|dv|nv1|nv2|security|government) ?(?:clear(?:ed|ance)|vetted|vetting)\b|"
                           r"\b(?:us|u\.s\.|uk) citizen", re.I)
_FRANCE = re.compile(r"\b(france|paris|rennes|vannes|nantes|lyon|lille|bordeaux|toulouse|marseille|"
                     r"[iî]le-de-france|bretagne|brittany)\b", re.I)
_REMOTE_LIEU = re.compile(r"\b(remote|home ?office|télétravail|teletravail|anywhere|worldwide|distributed)\b", re.I)


def langue_annonce(texte: str) -> str:
    """'en', 'fr', 'de' ou 'nl' : la langue dont les mots-outils sont les plus fréquents."""
    mots = re.findall(r"[a-zäöüßàâçéèêëîïôûùœ]+", texte.lower())
    scores = {lg: sum(m in s for m in mots) for lg, s in _STOP.items()}
    return max(scores, key=scores.get) if any(scores.values()) else "en"


def langue_exigee(titre: str, texte: str) -> Optional[str]:
    """Langue étrangère (hors anglais / français) exigée par l'annonce, sinon None."""
    m = _LANGUE_TITRE.search(titre)
    if m:
        return m.group(0)
    for phrase in re.split(r"(?<=[.!?;•\n])\s*|\s[-–•]\s", texte.lower()):
        for lg in re.finditer(rf"\b({_LANGUES})\b", phrase):
            if _EXIGE.search(phrase) and not _OPTION.search(phrase):
                return lg.group(1)
    return None


def _zone_ok(zone: str) -> bool:
    z = zone.strip().lower()
    return bool(re.search(_EUROPE, z)) or bool(_FRANCE.search(z)) or z in {"remote", "anywhere", "worldwide"}


def restriction_hors_france(titre: str, lieu: str, texte: str) -> Optional[str]:
    """Obligation incompatible avec un candidat qui vit et travaille en France, sinon None."""
    if _HORS_UE.search(lieu) and not re.search(_EUROPE, lieu.lower()):
        return f"poste rattaché hors UE ({lieu})"
    if _HORS_UE.search(titre) and not re.search(_EUROPE, titre.lower()):
        return f"poste rattaché hors UE ({titre[:60]})"
    if _HABILITATION.search(f"{titre} {texte}"):
        return f"habilitation ou nationalité exigée ({_HABILITATION.search(f'{titre} {texte}').group(0)})"
    for rx, quoi in ((_RESIDENCE, "résidence exigée"), (_REMOTE_PAYS, "télétravail limité"), (_DROIT_TRAVAIL, "permis de travail")):
        for m in rx.finditer(texte):
            zone = m.group(1)
            if quoi == "permis de travail" and (re.search(_EUROPE, zone.lower()) or zone.lower().startswith("country")):
                continue                    # droit de travailler dans l'UE (ou « dans le pays d'embauche ») : OK
            if quoi != "permis de travail" and _zone_ok(zone):
                continue
            if quoi == "permis de travail" or _HORS_UE.search(zone) or re.search(_PAYS_UE, zone.lower()):
                return f"{quoi} : {m.group(0).strip()[:80]}"
    if re.search(r"deutschlandweit|bundesweit|remote within germany|wohnsitz in deutschland", texte, re.I):
        return "télétravail limité à l'Allemagne"
    return None


def arbeitnow_eligible(j: dict, c: dict, cfg: dict) -> tuple[Optional[dict], str]:
    """Champs de l'offre si elle correspond au profil, sinon (None, raison du rejet)."""
    titre = html_to_text(j.get("title") or "")
    entreprise = (j.get("company_name") or "").strip()
    lieu = (j.get("location") or "").strip()
    texte = html_to_text(j.get("description") or "")
    if not _keep(titre, c):
        return None, "intitulé hors cible"
    exclues = {e.lower() for e in cfg.get("entreprises_exclues", ["Jobgether"])}
    if entreprise.lower() in exclues:
        return None, f"entreprise exclue ({entreprise})"
    lg = langue_annonce(f"{titre} {texte}")
    if lg not in ("en", "fr"):
        return None, f"annonce rédigée en {'allemand' if lg == 'de' else 'néerlandais'}"
    exigee = langue_exigee(titre, texte)
    if exigee:
        return None, f"langue exigée : {exigee}"

    # Lieu sans « France » mais annonce en français (« Grimaud », « Cournon-d'Auvergne ») : en France. Le Scorer
    # écartera ensuite, sans appel à l'IA, les villes hors de tes zones.
    loc = c.get("localisation") or {}
    villes = [str(v) for v in (loc.get("villes") or []) + (loc.get("zones_acceptees") or [])
              if len(str(v)) > 2 and not _REMOTE_LIEU.search(str(v))]       # les villes de l'utilisateur (Strasbourg…)
    chez_toi = any(re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", lieu, re.I) for v in villes)
    en_france = (bool(_FRANCE.search(lieu)) or chez_toi
                 or (lg == "fr" and not re.search(_PAYS_UE, lieu.lower())))
    distanciel = bool(j.get("remote")) or bool(_REMOTE_LIEU.search(f"{lieu} {titre} {' '.join(j.get('tags') or [])}"))
    if en_france and not distanciel:
        location, remote = lieu, None
    elif distanciel and not en_france and not cfg.get("teletravail_etranger", True):
        return None, f"télétravail à l'étranger coupé dans les réglages ({lieu})"
    elif distanciel:
        restriction = restriction_hors_france(titre, lieu, texte)
        if restriction:
            return None, restriction
        # Hors de France, « remote » seul veut souvent dire « depuis le pays de l'entreprise » (Remote-Germany,
        # Berlin + remote) : on exige une ouverture explicite à l'Europe, à la France ou au monde.
        if not en_france and not (re.search(_LARGE, f"{titre} {lieu}".lower()) or _OUVERT.search(texte)):
            return None, f"télétravail sans ouverture à la France ({lieu or 'lieu non précisé'})"
        location = ("Télétravail (France)" if en_france else
                    f"Télétravail depuis la France (entreprise : {lieu})" if lieu and not _REMOTE_LIEU.fullmatch(lieu)
                    else "Télétravail (Europe)")
        remote = "full_remote"
    else:
        return None, f"sur site hors de France ({lieu or 'lieu non précisé'})"

    types = [t for t in (j.get("job_types") or []) if t]
    return dict(
        source="arbeitnow", external_id=str(j.get("slug") or j.get("url")),
        url=j.get("url") or "",            # lien Arbeitnow conservé (demande de l'auteur de l'API)
        apply_url=None, ats_type=None, title=titre[:300],
        company=(entreprise or "Entreprise non précisée")[:200], location=location[:200], remote_policy=remote,
        contract_type=", ".join(types)[:100] or None,
        description=texte,
    ), ""


def from_arbeitnow(c: dict) -> Iterable[dict]:
    """Arbeitnow : API publique sans clé (300 offres par page, triées de la plus récente à la plus ancienne,
    sans recherche par mot-clé). On parcourt les pages des derniers jours et on filtre ici : intitulé, langue,
    lieu et éligibilité depuis la France (voir arbeitnow_eligible)."""
    from app import quotas
    cfg = _cfg(c, "arbeitnow")
    jours = int(cfg.get("jours", 3))
    dernier = int(quotas.lire("arbeitnow").get("dernier_passage", 0) or 0)
    limite = max(time.time() - 86400 * jours, dernier - 3600)
    rejets: dict[str, int] = {}
    gardees = 0
    for page in range(1, int(cfg.get("pages_max", 15)) + 1):
        data = _get_json(ARBEITNOW_URL, {"page": page})
        jobs = data.get("data") or []
        for j in jobs:
            fields, raison = arbeitnow_eligible(j, c, cfg)
            if fields:
                gardees += 1
                yield fields
            else:
                cle = raison.split(" (")[0].split(" :")[0]
                rejets[cle] = rejets.get(cle, 0) + 1
        if not jobs or not (data.get("links") or {}).get("next") or min(int(j.get("created_at") or 0) for j in jobs) < limite:
            break
        polite_pause(1.0, 2.0)
    quotas.ecrire("arbeitnow", {"dernier_passage": int(time.time())})
    log.info("Arbeitnow : %d offres gardées ; écartées : %s", gardees,
             ", ".join(f"{k} {v}" for k, v in sorted(rejets.items(), key=lambda x: -x[1])) or "aucune")


def _filtrer_requete_page(route) -> None:
    """Abandonne toute sous-requête locale/privée ou file:// lors de la lecture d'une page externe."""
    from app import urls
    req_url = str(route.request.url or "")
    low = req_url.strip().lower()
    if low.startswith("file:") or (low.startswith(("http://", "https://")) and not urls.web(req_url)):
        route.abort()
    else:
        route.continue_()


def fetch_page_text(url: str) -> str:
    """Texte d'une page carrière précise (pages rendues en JavaScript). Navigateur normal, sans maquillage."""
    from app import urls
    urls.exiger_externe(url)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            page = b.new_page(locale="fr-FR")
            page.route("**/*", _filtrer_requete_page)
            page.goto(url, wait_until="networkidle", timeout=45000)
            urls.exiger_externe(page.url)       # page.route ne voit pas les redirections
            text = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
        finally:
            b.close()
    return text.strip()


# ───────────────────────── Orchestration ─────────────────────────

def _batch_label(batch) -> str:
    """Nom lisible d'une source en cours, pour le bouton d'avancement."""
    code = getattr(batch, "gi_code", None)
    frame = getattr(batch, "gi_frame", None)
    name = code.co_name if code else ""
    if name == "from_board" and frame is not None:
        loc = frame.f_locals
        return f"Pages carrières · {loc.get('company') or loc.get('slug') or ''}".strip(" ·")
    return {"from_jooble": "Jooble", "from_adzuna": "Adzuna", "from_himalayas": "Himalayas", "from_jobicy": "Jobicy",
            "from_arbeitnow": "Arbeitnow", "from_ats_agregateur": "Agrégateur ATS (GitHub)",
            "from_vie": "VIE (Business France)",
            "search": "France Travail"}.get(name, "Sources")


def run_sourcing(db: Session) -> list[int]:
    c = load_criteres()
    src = c.get("sourcing", {})
    from app.agents.ats_boards import iter_targets

    batches: list[Iterable[dict]] = []
    try:
        batches += [from_board(ats, slug, c, company) for ats, slug, company in iter_targets(src)]
    except Exception as e:  # noqa: BLE001  la détection ne doit jamais bloquer le reste du sourcing
        log.warning("Détection des pages carrières interrompue : %s", e)
    if src.get("france_travail", {}).get("actif"):
        batches.append(FranceTravail().search(c))
    for name, fn in (("jooble", from_jooble), ("adzuna", from_adzuna), ("himalayas", from_himalayas), ("jobicy", from_jobicy),
                     ("arbeitnow", from_arbeitnow)):
        if (src.get(name) or {}).get("actif"):
            batches.append(fn(c))
    if (src.get("agregateur_ats") or {}).get("actif"):
        from app.agents.ats_agregateur import from_ats_agregateur
        batches.append(from_ats_agregateur(c))
    if (src.get("vie") or {}).get("actif"):
        from app.agents.vie import from_vie
        batches.append(from_vie(c))

    from app import progress
    progress.collect_total(len(batches) + 1)          # + 1 : les alertes email, juste après
    new_ids: list[int] = []
    for batch in batches:
        progress.step(_batch_label(batch))
        try:
            for fields in batch:
                if not fields.get("description"):
                    continue
                offer = upsert_offer(db, **fields)
                db.commit()   # tout de suite : la base n'est jamais verrouillée pendant le téléchargement des sources
                if offer:
                    new_ids.append(offer.id)
            polite_pause()
        except (httpx.HTTPError, ValueError, KeyError, RuntimeError) as e:
            log.warning("Source en échec, on continue : %s", e)
    db.commit()
    log.info("Sourcing terminé : %d nouvelles offres", len(new_ids))
    return new_ids
