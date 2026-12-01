"""Agent 1 — Sourcer : collecte + déduplication.

Sources intégrées (toutes officielles ou publiques, sans contournement anti-bot) :
  - API France Travail « Offres d'emploi v2 » (retirée du libre-service : désactivée par défaut)
  - Pages carrières hébergées sur Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee et
    Teamtailor (API JSON / RSS publiques prévues pour ça, voir app/agents/ats_boards.py), avec
    détection automatique de l'ATS à partir du nom de l'entreprise (`entreprises_cibles`)
  - Agrégateurs à API publique : Jooble (clé gratuite sur demande, 100 requêtes par jour, offres françaises,
    extraits complétés chez l'employeur), Adzuna (clé payante, offres françaises, extraits complétés chez
    l'employeur), Himalayas et Jobicy (télétravail, sans clé)
  - Import manuel depuis le dashboard (URL + texte collé) pour LinkedIn, WTTJ, Indeed…
  - `fetch_page_text` : rendu Playwright d'une page carrière précise, à rythme humain

Chaque offre passe par `upsert_offer` : rejet si (source, external_id) existe déjà ; si la même annonce
existe via une autre source (même entreprise, intitulé proche, lieu compatible), on garde une seule
offre, la plus complète (app/agents/dedup.py).
"""
from __future__ import annotations

import html
import logging
import random
import re
import time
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
        for kw in cfg["mots_cles"]:
            for dep in cfg["departements"]:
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


def from_jooble(c: dict) -> Iterable[dict]:
    """Jooble (offres françaises agrégées). Clé gratuite sur demande (fr.jooble.org/api/about), valable pour un seul
    pays : 100 requêtes par jour et par clé. Comme Adzuna, l'API ne renvoie qu'un extrait : offre marquée partielle,
    l'annonce complète est cherchée chez l'employeur (enrich.py)."""
    s, cfg = get_settings(), _cfg(c, "jooble")
    if not s.jooble_api_key:
        log.info("Jooble : pas de clé (JOOBLE_API_KEY), source ignorée")
        return
    host = cfg.get("domaine") or "fr.jooble.org"
    villes = cfg.get("lieux") or (c.get("localisation") or {}).get("villes") or ["France"]
    calls = 0
    for kw in _keywords(c, cfg):
        for ville in villes:
            calls += 1
            if calls > int(cfg.get("max_requetes", 40)):     # garde de la marge sur les 100 requêtes par jour
                log.info("Jooble : plafond de requêtes par passage atteint")
                return
            r = httpx.post(f"https://{host}/api/{s.jooble_api_key}", timeout=30,
                           headers={"User-Agent": UA, "Content-Type": "application/json"},
                           json={"keywords": kw, "location": ville, "radius": str(cfg.get("rayon_km", 40)),
                                 "page": 1, "ResultOnPage": min(int(c["sourcing"].get("max_offres_par_source", 50)), 50)})
            r.raise_for_status()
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


def fetch_page_text(url: str) -> str:
    """Texte d'une page carrière précise (pages rendues en JavaScript). Navigateur normal, sans maquillage."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(locale="fr-FR")
        page.goto(url, wait_until="networkidle", timeout=45000)
        text = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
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
    for name, fn in (("jooble", from_jooble), ("adzuna", from_adzuna), ("himalayas", from_himalayas), ("jobicy", from_jobicy)):
        if (src.get(name) or {}).get("actif"):
            batches.append(fn(c))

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
                if offer:
                    new_ids.append(offer.id)
            polite_pause()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("Source en échec, on continue : %s", e)
    db.commit()
    log.info("Sourcing terminé : %d nouvelles offres", len(new_ids))
    return new_ids
