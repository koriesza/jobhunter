"""Offre d'origine d'une offre d'agrégateur (Jooble) : on suit le lien « Postuler » de Jooble avec Firecrawl
(qui passe sa protection anti-robot), puis on vérifie que la page trouvée est bien la même offre.
Recherche web en secours. Une lecture Firecrawl = 1 crédit : appelé seulement pour une offre que tu envoies."""
from __future__ import annotations

import logging
import re
from typing import Optional

import httpx

from app import urls
from app.agents import alerts, indeed
from app.config import get_settings
from app.matching import company_key, is_unknown_company, title_similarity

log = logging.getLogger(__name__)

SCRAPE_API = "https://api.firecrawl.dev/v2/scrape"
SEARCH_API = "https://api.firecrawl.dev/v2/search"

AGREGATEURS = ("jooble.", "adzuna.", "talent.com", "jobijoba.", "optioncarriere.", "careerjet.", "jobrapido.",
               "trovit.", "whatjobs.", "jora.", "neuvoo.", "indeed.", "linkedin.", "google.")

EXPIREE_RE = re.compile(r"(?i)offre (?:n['’]est plus (?:disponible|en ligne)|expir[ée]e|pourvue|cl[ôo]tur[ée]e)"
                        r"|no longer (?:available|accepting)|job (?:has )?expired")


def est_agregateur(url: str) -> bool:
    h = urls.host(url)
    return any(a in h for a in AGREGATEURS)


def meme_offre(offer, page_title: str, html: str, markdown: str) -> bool:
    """La page lue est-elle bien la même offre (intitulé proche ET même entreprise) ?"""
    champs = alerts.parse_job_page(html, markdown)
    titre = champs.get("title") or page_title
    if title_similarity(offer.title, titre) < 0.6:
        return False
    if is_unknown_company(offer.company):
        return True
    key = company_key(offer.company)
    return (key in company_key(champs.get("company"))
            or key in company_key(page_title)
            or key in company_key(markdown[:3000]))


def expiree(html: str, markdown: str) -> bool:
    """La page dit-elle en toutes lettres que l'offre n'est plus en ligne ? La date limite du JSON-LD
    (validThrough) n'est pas utilisée : des sites comme pmejob.fr la laissent périmée sur des offres en ligne."""
    return bool(EXPIREE_RE.search(markdown[:4000]))


def trouver(offer, client: Optional[httpx.Client] = None, api_key: Optional[str] = None) -> Optional[dict]:
    """(url du site d'origine, méthode, expirée) ou None. Ne lève jamais d'exception."""
    api_key = (api_key if api_key is not None else get_settings().firecrawl_api_key).strip()
    if not api_key:
        return None
    client = client or httpx.Client(timeout=90)
    headers = {"Authorization": f"Bearer {api_key}"}

    def _scrape(url: str) -> dict:
        r = client.post(SCRAPE_API, headers=headers, json={
            "url": url, "formats": ["markdown", "rawHtml"], "onlyMainContent": True, "timeout": 60000})
        r.raise_for_status()
        return (r.json() or {}).get("data") or {}

    # Étape 1 — redirection Jooble : le lien « Postuler » (/away/<id>) mène au site d'origine
    m = indeed.JOOBLE_ID.search(offer.url or "")
    if m:
        try:
            data = _scrape(f"{m.group(1)}/away/{m.group(2)}")
            meta = data.get("metadata") or {}
            final = meta.get("url") or ""
            html = data.get("rawHtml") or data.get("html") or ""
            markdown = data.get("markdown") or ""
            if final and not est_agregateur(final) and not alerts.is_blocked_page(html[:20000], markdown):
                # la redirection vient de Jooble lui-même : pas besoin de vérifier que c'est la même offre
                return {"url": final, "methode": "redirection", "expiree": expiree(html, markdown)}
        except Exception as e:  # noqa: BLE001 — réseau, service indisponible… : on passe à la recherche
            log.info("Origine : lecture du lien /away de Jooble échouée : %s", e)

    # Étape 2 — recherche web (secours)
    try:
        if is_unknown_company(offer.company):
            query = f'"{offer.title}"'
        else:
            query = f'"{offer.title}" "{offer.company}"'
        r = client.post(SEARCH_API, headers=headers, json={"query": query, "limit": 8, "country": "FR"})
        r.raise_for_status()
        data = (r.json() or {}).get("data") or {}
        rows = data.get("web", []) if isinstance(data, dict) else data
    except Exception as e:  # noqa: BLE001
        log.info("Origine : recherche web échouée : %s", e)
        return None
    lus = 0
    for row in rows or []:
        url = (row or {}).get("url") or ""
        if not url or est_agregateur(url):
            continue
        if lus >= 3:
            break
        lus += 1
        try:
            data = _scrape(url)
            meta = data.get("metadata") or {}
            html = data.get("rawHtml") or data.get("html") or ""
            markdown = data.get("markdown") or ""
            if meme_offre(offer, meta.get("title") or "", html, markdown):
                return {"url": url, "methode": "recherche", "expiree": expiree(html, markdown)}
        except Exception as e:  # noqa: BLE001 — page illisible : on essaie le résultat suivant
            log.info("Origine : lecture de %s échouée : %s", url, e)
    return None


def appliquer(offer, trouve: Optional[dict]) -> None:
    """Enregistre l'offre d'origine comme lien de candidature (à appeler dans une session ouverte)."""
    if trouve and not trouve.get("expiree"):
        offer.apply_url = trouve["url"]
        offer.ats_type = None
