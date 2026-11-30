"""Agent 1 — Sourcer : collecte + déduplication.

Sources intégrées (toutes officielles ou publiques, sans contournement anti-bot) :
  - API France Travail « Offres d'emploi v2 » (retirée du libre-service : désactivée par défaut)
  - Pages carrières hébergées sur Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee et
    Teamtailor (API JSON / RSS publiques prévues pour ça, voir app/agents/ats_boards.py), avec
    détection automatique de l'ATS à partir du nom de l'entreprise (`entreprises_cibles`)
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

    new_ids: list[int] = []
    for batch in batches:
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
