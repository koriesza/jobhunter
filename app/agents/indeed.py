"""Annonce Indeed (ou Jooble) complète, lue avec Firecrawl (option, coupée par défaut).

Les emails d'alerte Indeed ne donnent que l'intitulé, l'entreprise, la ville et parfois le salaire. JobHunter
n'ouvre plus les pages Indeed lui-même : Indeed bloque les navigateurs automatisés et peut bannir l'adresse IP
de ta box. Avec cette option, la page publique de l'offre (celle du lien reçu par email) est lue par Firecrawl
(firecrawl.dev), un service en ligne, depuis ses propres serveurs.

  - Jooble ne donne qu'un extrait par son API : sa page « desc » de l'offre contient l'annonce entière.
  - Clé FIRECRAWL_API_KEY (Réglages → Connexions) + interrupteur dans Réglages → Sources.
  - 1 crédit par annonce ; formule gratuite : 1 000 crédits par mois.
  - Utilisé seulement si l'annonce n'a pas été trouvée chez l'employeur (app/agents/enrich.py) et si l'offre
    passe déjà les filtres sans IA (titre, lieu, contrat…) : pas de crédit dépensé pour une offre écartée d'avance.
  - Les conditions d'utilisation d'Indeed interdisent la lecture automatique de ses pages : option à activer
    en connaissance de cause.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional

import httpx

from app.agents import dedup
from app.agents.alerts import is_blocked_page
from app.agents.sourcer import html_to_text
from app.config import get_settings, load_criteres
from app.models import Offer

log = logging.getLogger(__name__)
API = "https://api.firecrawl.dev/v2/scrape"
SOURCES = {"alerte_indeed", "jooble"}
JOOBLE_ID = re.compile(r"(https://[a-z]+\.jooble\.org)/(?:desc|away)/(-?\d+)")
MIN_DESCRIPTION = 300
MIN_INTERVAL_S = 6.5      # formule gratuite : 10 lectures par minute au plus


def enabled(c: Optional[dict] = None) -> bool:
    """Interrupteur coché ET clé renseignée."""
    try:
        c = load_criteres() if c is None else c
    except Exception:  # noqa: BLE001
        return False
    return bool(((c or {}).get("alertes_email") or {}).get("firecrawl")) and bool(get_settings().firecrawl_api_key.strip())


def _js_string(html: str, key: str, start: int = 0) -> str:
    """Valeur texte de `"key":"…"` dans les données JSON embarquées de la page (première occurrence après `start`)."""
    m = re.compile(r'"%s"\s*:\s*("(?:[^"\\]|\\.)*")' % re.escape(key)).search(html, max(start, 0))
    if not m:
        return ""
    try:
        return json.loads(m.group(1)).strip()
    except json.JSONDecodeError:
        return ""


_SALARY = re.compile(r"(?:de|à partir de|jusqu'à|jusqu’à)?\s*(\d[\d\s  .,]*)\s*€"
                     r"(?:\s*(?:à|-|–)\s*(\d[\d\s  .,]*)\s*€)?\s*par\s+(an|mois|jour|heure)", re.I)
_PER = {"an": 1, "mois": 12, "jour": 218, "heure": 1607}


def _amount(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    s = re.sub(r"[\s  ]", "", s).replace(",", ".")
    s = s.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+", s) else s
    try:
        return float(s)
    except ValueError:
        return None


def parse_salary(text: str) -> tuple[Optional[int], Optional[int]]:
    """« De 22 300 € à 35 000 € par an » -> (22300, 35000) ; montants mensuels/horaires ramenés à l'année."""
    m = _SALARY.search(text or "")
    if not m:
        return None, None
    mult = _PER[m.group(3).lower()]
    lo, hi = _amount(m.group(1)), _amount(m.group(2))
    lo = int(lo * mult) if lo else None
    hi = int(hi * mult) if hi else lo
    return lo, hi


def parse_indeed_page(html: str, markdown: str = "") -> dict:
    """Champs d'une page « viewjob » d'Indeed : données embarquées de la page, le texte en secours."""
    head = html.find('"jobInfoHeaderModel"')
    title = _js_string(html, "jobTitle", head) if head >= 0 else ""
    company = _js_string(html, "companyName", head) if head >= 0 else ""
    location = _js_string(html, "formattedLocation", head) if head >= 0 else ""
    desc_html = _js_string(html, "sanitizedJobDescription")
    description = html_to_text(desc_html) if desc_html else ""
    if len(description) < MIN_DESCRIPTION and markdown:
        i = markdown.find("Description du poste")
        description = (markdown[i:] if i >= 0 else markdown).strip()
    contract = _js_string(html, "jobType", html.find('"jobMetadataHeaderModel"')) \
        if '"jobMetadataHeaderModel"' in html else ""
    smin, smax = parse_salary(markdown[:3000])
    return {"title": title, "company": company, "location": location or None, "description": description,
            "contract_type": contract or None, "salary_min": smin, "salary_max": smax}


def page_url(url: Optional[str]) -> Optional[str]:
    """Page à lire : celle d'Indeed, ou la page « desc » de Jooble (un lien « away » redirige vers une
    recherche, mais la même offre a sa page « desc » avec le même numéro)."""
    u = url or ""
    if "indeed." in u and "jk=" in u:
        return u
    m = JOOBLE_ID.search(u)
    return f"{m.group(1)}/desc/{m.group(2)}" if m else None


def readable(url: Optional[str]) -> bool:
    return page_url(url) is not None


_JOOBLE_NOISE = re.compile(r"^(\[Postuler\]\(.*\)|Ce poste exige une présence locale.*|L'offre d'emploi a été publiée.*|"
                           r"Signaler cette offre d'emploi|.*€.*Estimé)$")


def parse_jooble_page(markdown: str) -> dict:
    """Page « desc » de Jooble : intitulé (titre de niveau 1) puis l'annonce, jusqu'aux offres similaires."""
    m = re.search(r"(?m)^# (.+)$", markdown or "")
    if not m:
        return {"title": "", "description": ""}
    body = markdown[m.end():]
    for end in ("Signaler cette offre d'emploi", "Offres d'emploi similaires"):
        if (i := body.find(end)) >= 0:
            body = body[:i]
    lines = [l.strip() for l in body.splitlines() if l.strip() and not _JOOBLE_NOISE.match(l.strip())]
    # en tête : salaire estimé, entreprise, ville (liens) ; l'annonce est le premier long paragraphe et la suite
    start = next((i for i, l in enumerate(lines) if len(l) > 120), len(lines))
    return {"title": m.group(1).strip(), "description": "\n\n".join(lines[start:]).strip()}


class FirecrawlReader:
    """Un lecteur par passage : s'arrête au premier refus du service (clé invalide, crédits épuisés, quota)."""

    def __init__(self, api_key: Optional[str] = None, client: Optional[httpx.Client] = None, timeout: float = 90,
                 sleep=time.sleep, interval: float = MIN_INTERVAL_S):
        self.key = (api_key if api_key is not None else get_settings().firecrawl_api_key).strip()
        self.client = client or httpx.Client(timeout=timeout)
        self.sleep, self.interval, self._last = sleep, interval, None
        self.stopped: Optional[str] = None
        self.used = 0
        try:
            from app.agents.scorer import ScorerAgent
            self._filters = ScorerAgent(llm=object()).hard_filters   # filtres sans IA seulement
        except Exception:  # noqa: BLE001  pas de pré-filtre : on lit quand même
            self._filters = lambda o: None

    def applies(self, offer: Offer) -> bool:
        if self.stopped or not self.key or offer.source not in SOURCES or not readable(offer.url):
            return False
        return self._filters(offer) is None    # offre écartée d'avance (titre, lieu, contrat…) : pas de crédit

    def scrape(self, url: str) -> tuple[str, str]:
        """(html brut, texte en markdown) de la page, ou exception. Rythme limité (10 lectures par minute en
        formule gratuite) ; « trop de requêtes » : une pause, puis un seul nouvel essai."""
        for attempt in (1, 2):
            if self._last is not None:
                self.sleep(max(0.0, self.interval - (time.monotonic() - self._last)))
            r = self.client.post(API, headers={"Authorization": f"Bearer {self.key}"},
                                 json={"url": url, "formats": ["markdown", "rawHtml"], "onlyMainContent": True,
                                       "timeout": 60000})
            self._last = time.monotonic()
            if r.status_code != 429 or attempt == 2:
                break
            try:
                wait = float(r.headers.get("retry-after") or 60)
            except ValueError:
                wait = 60.0
            log.info("Firecrawl : limite par minute atteinte, pause de %.0f s", min(wait, 90))
            self.sleep(min(wait, 90))
        if r.status_code in (401, 402, 403, 429):
            self.stopped = {401: "clé Firecrawl refusée", 402: "crédits Firecrawl épuisés",
                            403: "accès Firecrawl refusé", 429: "trop de requêtes Firecrawl"}[r.status_code]
            log.warning("Firecrawl : %s, plus de lecture Indeed pendant ce passage", self.stopped)
        r.raise_for_status()
        data = (r.json() or {}).get("data") or {}
        self.used += 1
        return data.get("rawHtml") or data.get("html") or "", data.get("markdown") or ""

    def complete(self, offer: Offer) -> str:
        """Résultat de dedup.merge ('complete', 'renoter', 'alias'), ou 'introuvable'."""
        try:
            html, md = self.scrape(page_url(offer.url))
        except Exception as e:  # noqa: BLE001  réseau, service indisponible, offre expirée…
            log.info("Firecrawl : offre %s illisible (%s)", offer.id, e.__class__.__name__)
            return "introuvable"
        if is_blocked_page(html[:20000], md):
            log.info("Firecrawl : page anti-robot pour l'offre %s", offer.id)
            return "introuvable"
        if JOOBLE_ID.search(offer.url or ""):
            fields = parse_jooble_page(md)
        else:
            fields = parse_indeed_page(html, md)
        if len(fields["description"]) < MIN_DESCRIPTION or dedup.is_partial(fields["description"]):
            return "introuvable"
        fields = {k: v for k, v in fields.items() if v}
        fields.update(source=offer.source, external_id=offer.external_id, url=offer.url,
                      apply_url=offer.apply_url or offer.url, ats_type=offer.ats_type or "indeed")
        return dedup.merge(offer, fields)
