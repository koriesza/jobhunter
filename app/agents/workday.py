"""Annonces Workday lues via l'API CXS publique (JSON, sans navigateur ni compte).

Les agrégateurs (Jooble…) ne donnent qu'un extrait de l'annonce et un lien « myworkdayjobs.com »
comme lien de candidature. L'annonce complète est lisible publiquement via l'API CXS du tenant :

  https://{tenant}.wdN.myworkdayjobs.com/[{locale}/]{site}/job/{reste}
    -> https://{tenant}.wdN.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{reste}
       (en-tête « Accept: application/json »)

`WorkdayReader` branche cette lecture dans le complément des offres partielles (enrich.py) :
l'annonce complète remplace l'extrait, l'offre est renotée, et le filtre dur du Scorer voit
enfin « Type de recrutement : Stage ».
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import httpx

from app import type_contrat
from app.agents import dedup
from app.agents.sourcer import html_to_text

log = logging.getLogger(__name__)
UA = "JobHunter/1.0 (usage personnel ; recherche d'emploi)"

_URL = re.compile(
    r"^https?://(?P<host>[a-z0-9.-]+\.wd\d+\.myworkdayjobs\.com)/"
    r"(?:(?P<locale>[a-z]{2}-[A-Z]{2})/)?"
    r"(?P<reste>[^?#]*)(?:[?#].*)?$",
    re.I,
)


def cxs_url(url: str) -> Optional[str]:
    """URL d'offre Workday -> URL CXS de l'API publique ; None si ce n'est pas une URL d'offre Workday.

    La locale facultative (fr-FR, en-US…) est retirée, ainsi que la requête et le fragment."""
    m = _URL.match((url or "").strip())
    if not m:
        return None
    host = m.group("host")
    tenant = host.split(".")[0]
    seg = m.group("reste").strip("/").split("/")
    if len(seg) < 3 or seg[1].lower() != "job":
        return None
    site, reste = seg[0], "/".join(seg[1:])
    return f"https://{host}/wday/cxs/{tenant}/{site}/{reste}"


def lire(url: str, client: Optional[httpx.Client] = None) -> Optional[dict]:
    """Champs de l'offre Workday, ou None (URL invalide, erreur HTTP/JSON, annonce vide).

    Le HTML de jobDescription est aplati en texte (balises de bloc -> retours à la ligne)."""
    cxs = cxs_url(url)
    if not cxs:
        return None
    propre = client is None
    client = client or httpx.Client(timeout=20, headers={"User-Agent": UA}, follow_redirects=True)
    try:
        r = client.get(cxs, headers={"Accept": "application/json"})
        if r.status_code != 200:
            log.info("Workday %s : HTTP %s", cxs, r.status_code)
            return None
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        log.info("Workday %s illisible : %s", cxs, e.__class__.__name__)
        return None
    finally:
        if propre:
            client.close()
    info = (data or {}).get("jobPostingInfo") or {}
    description = html_to_text(info.get("jobDescription") or "")
    if not description:
        return None
    time_type = str(info.get("timeType") or "").strip()
    return {
        "description": description,
        "title": html_to_text(str(info.get("title") or "")) or None,
        "location": str(info.get("location") or "") or None,
        "contract_type": type_contrat.normaliser(time_type) or (time_type or None),
        "apply_url": url,
    }


class WorkdayReader:
    """Un lecteur par passage : complète les offres dont la source n'a donné qu'un extrait
    et dont le lien de candidature est une URL d'offre Workday."""

    def __init__(self, client: Optional[httpx.Client] = None):
        self.client = client or httpx.Client(timeout=20, headers={"User-Agent": UA}, follow_redirects=True)
        self.used = 0

    def applies(self, offer) -> bool:
        url = offer.apply_url or offer.url or ""
        return cxs_url(url) is not None and dedup.is_partial(offer.description)

    def complete(self, offer) -> str:
        """lire() puis fusion dans l'offre : 'complete', 'renoter', 'alias' (dedup.merge) ou 'introuvable'."""
        url = offer.apply_url or offer.url
        champs = lire(url, client=self.client)
        self.used += 1
        if not champs:
            return "introuvable"
        champs.setdefault("source", "workday")
        champs.setdefault("external_id", url)
        champs.setdefault("url", url)
        return dedup.merge(offer, champs)
