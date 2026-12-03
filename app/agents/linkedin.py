"""Page publique d'une offre LinkedIn, lue sans compte ni connexion.

LinkedIn affiche chaque offre sans connexion (la page que voit un visiteur). Firecrawl refuse LinkedIn, et le
navigateur de JobHunter reçoit parfois la page « S'inscrire sur LinkedIn » à la place de l'offre : ici, on lit
la version publique de l'offre, une à la fois, avec une pause entre deux lectures. LinkedIn refuse les lectures
trop rapprochées (HTTP 429) : on s'arrête alors pour ce passage, l'offre sera reprise au suivant.
"""
from __future__ import annotations

import html as _html
import logging
import re
import time
from typing import Optional

import httpx

from app.models import Offer

log = logging.getLogger(__name__)

JOB_ID = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*?-)?(\d{6,})")
PUBLIC_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{0}"
MIN_INTERVAL_S = 8.0
MIN_DESCRIPTION = 300
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0 Safari/537.36",
           "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"}

# Page de connexion servie à la place de l'offre
_WALL_TEXT = re.compile(r"s[’']inscrire sur linkedin|rejoindre linkedin|join linkedin|sign in to linkedin|"
                        r"s[’']identifier sur linkedin|accepter et s[’']inscrire|agree & join", re.I)
_CLOSED = re.compile(r"n[’']accepte plus de candidatures|no longer accepting applications", re.I)


def job_id(url: Optional[str]) -> Optional[str]:
    m = JOB_ID.search(url or "")
    return m.group(1) if m else None


def is_login_wall(html: str, text: str) -> bool:
    """Page « S'inscrire sur LinkedIn » au lieu de l'annonce (le texte de l'offre n'y est pas)."""
    if "authwall" in (html or "")[:20000].lower():
        return True
    t = text or ""
    return len(t) < 2500 and bool(_WALL_TEXT.search(t[:1500]))


def _text(fragment: str) -> str:
    from app.agents.sourcer import html_to_text
    return html_to_text(fragment or "").strip()


def _one(pattern: str, html: str) -> str:
    m = re.search(pattern, html, re.S)
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() if m else ""


def parse_public_page(html: str) -> dict:
    """Intitulé, entreprise, lieu, contrat et annonce de la page publique ; `closed` : offre fermée."""
    m = re.search(r'class="show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', html, re.S)
    criteria = dict((_one(r"(.*)", k), _one(r"(.*)", v)) for k, v in re.findall(
        r'description__job-criteria-subheader[^>]*>(.*?)</h3>.*?description__job-criteria-text[^>]*>(.*?)</span>',
        html, re.S))
    contract = next((v for k, v in criteria.items() if k.lower().replace("’", "'") in
                     ("type d'emploi", "employment type")), None)
    return {
        "title": _one(r'<h[12][^>]*topcard__title[^>]*>(.*?)</h[12]>', html),
        "company": _one(r'<a[^>]*topcard__org-name-link[^>]*>(.*?)</a>', html)
                   or _one(r'<span[^>]*topcard__flavor"[^>]*>(.*?)</span>', html),
        "location": _one(r'<span class="topcard__flavor topcard__flavor--bullet"[^>]*>(.*?)</span>', html) or None,
        "description": _text(m.group(1)) if m else "",
        "contract_type": contract or None,
        "closed": bool(_CLOSED.search(html)),
    }


class PublicReader:
    """Un lecteur par passage : pause entre deux lectures, arrêt au premier refus de LinkedIn."""

    def __init__(self, client: Optional[httpx.Client] = None, sleep=time.sleep, interval: float = MIN_INTERVAL_S):
        self.client = client or httpx.Client(timeout=30, headers=HEADERS, follow_redirects=True)
        self.sleep, self.interval, self._last = sleep, interval, None
        self.stopped: Optional[str] = None
        self.used = 0

    def applies(self, offer: Offer) -> bool:
        return not self.stopped and job_id(offer.url) is not None

    def read(self, url: str) -> Optional[dict]:
        """Champs de l'offre, ou None (refus, page de connexion, offre supprimée, réseau)."""
        jid = job_id(url)
        if not jid or self.stopped:
            return None
        if self._last is not None:
            self.sleep(max(0.0, self.interval - (time.monotonic() - self._last)))
        try:
            r = self.client.get(PUBLIC_URL.format(jid))
        except httpx.HTTPError as e:
            log.info("LinkedIn : offre %s illisible (%s)", jid, e.__class__.__name__)
            return None
        finally:
            self._last = time.monotonic()
        self.used += 1
        if r.status_code in (429, 999):           # 999 : refus anti-robot propre à LinkedIn
            self.stopped = "LinkedIn limite les lectures"
            log.info("LinkedIn : lectures refusées (HTTP %s), reprise au prochain passage", r.status_code)
            return None
        if r.status_code != 200 or is_login_wall(r.text, ""):
            log.info("LinkedIn : offre %s non lue (HTTP %s)", jid, r.status_code)
            return None
        return parse_public_page(r.text)

    def complete(self, offer: Offer) -> str:
        """'cloturee', 'introuvable', ou le résultat de dedup.merge ('complete', 'renoter', 'alias')."""
        from app.agents import dedup
        from app.matching import is_unknown_company
        info = self.read(offer.url)
        if info is None:
            return "introuvable"
        if info.pop("closed"):
            return "cloturee"
        if len(info["description"]) < MIN_DESCRIPTION:
            return "introuvable"
        # Offre enregistrée sur un extrait (ou sur la page de connexion) : l'entreprise et le lieu de la page
        # publique sont plus sûrs que ceux devinés dans l'email (« Groupe SII · Rennes (Hybride) »)
        if dedup.is_partial(offer.description) and info["company"] and (
                is_unknown_company(offer.company) or "·" in (offer.company or "")):
            offer.company = info["company"][:200]
        fields = {k: v for k, v in info.items() if v}
        fields.update(source=offer.source, external_id=offer.external_id, url=offer.url,
                      apply_url=offer.apply_url or offer.url, ats_type=offer.ats_type or "linkedin")
        return dedup.merge(offer, fields)
