"""Annonce Indeed ou Jooble complète via Monid : Keenable (fetch puis search) puis TinyFish (option, coupée par défaut).

Les alertes Indeed et Jooble ne donnent qu'un extrait. Quand l'annonce n'a pas été trouvée chez l'employeur
(app/agents/enrich.py), ce module tente de retrouver le texte complet via Monid (api.monid.ai), qui donne
accès avec une seule clé aux offres gratuites de deux services :

  1. Keenable fetch (/promo/v1/fetch) : lit directement la page Indeed à partir de son URL (Jooble la refuse)
     (30 lectures gratuites par jour pendant la promotion).
  2. Keenable search (/promo/v1/search) : si fetch ne donne rien, cherche l'URL dans l'index Keenable
     (quota séparé de 30 lectures gratuites par jour pendant la promotion).
  3. TinyFish (/free/search puis /free/fetch) : si Keenable ne donne rien, cherche l'annonce (intitulé +
     entreprise) sur d'autres sites (HelloWork, Glassdoor… — hors agrégateurs bloqués) et lit les meilleurs
     résultats.

  - Clé MONID_API_KEY (Réglages → Connexions) + interrupteur dans Réglages → Sources.
  - Coût : seules les offres gratuites de Monid sont appelées ; en cas de refus durable (clé invalide, solde
    ou budget épuisé), le lecteur s'arrête pour le reste du passage. En cas de limite de requêtes (429 ou
    quota épuisé) sur une étape, seule cette étape est désactivée pour le reste du passage.
  - Utilisé seulement si l'offre passe déjà les filtres sans IA (titre, lieu, contrat…) et avant Firecrawl.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Optional

import httpx

from app.agents import dedup, indeed
from app.agents.alerts import is_blocked_page
from app.config import get_settings, load_criteres
from app.matching import is_unknown_company, norm
from app.models import Offer

log = logging.getLogger(__name__)

API = "https://api.monid.ai"
SOURCES = indeed.SOURCES            # {"alerte_indeed", "jooble"}
AGGREGATORS = "indeed.com,fr.indeed.com,jooble.org,fr.jooble.org,linkedin.com"
MIN_TEXT = 800
POLL_S, MAX_WAIT_S = 3.0, 120.0
EXPIRED = ("cette offre est expirée", "n'est plus disponible", "this job has expired", "offre expirée",
           "n'est plus en ligne", "no longer available")

_STEPS = frozenset({"keenable_fetch", "keenable_search", "tinyfish"})
_TERMINAL = {"COMPLETED", "FAILED", "BLOCKED", "STOPPED", "TIMED_OUT", "RATE_LIMITED"}
_STOP_HTTP = {
    401: "clé Monid refusée",
    402: "solde ou budget Monid insuffisant",
    403: "accès Monid refusé",
}
_RATE_LIMIT_RE = re.compile(r"(?i)\b429\b|rate[\s_-]*limit|too many requests|quota")
_LEGAL = {"sa", "sas", "sasu", "sarl", "eurl", "group", "groupe"}


class MonidError(RuntimeError):
    """Erreur ponctuelle d'un appel Monid (réseau, délai, serveur)."""


class MonidStop(MonidError):
    """Refus durable de Monid (clé, solde ou budget) : arrêt pour ce passage."""


class MonidRateLimit(MonidError):
    """Quota ou limite de requêtes atteint sur une étape : cette étape est coupée pour le passage."""


def _is_rate_limited(data: dict) -> bool:
    """Détecte un run terminé en limite de requêtes / quota (HTTP 429 remonté dans le run ou statut dédié)."""
    status = str(data.get("status") or "").upper()
    if status == "RATE_LIMITED":
        return True
    out = data.get("output") if isinstance(data.get("output"), dict) else {}
    sources = [data] if (status == "COMPLETED" and out.get("results")) else [data, out]
    for src in sources:
        for k in ("status", "statusCode", "httpStatus", "upstreamStatus", "code"):
            v = src.get(k)
            if v == 429 or (isinstance(v, str) and _RATE_LIMIT_RE.search(v)):
                return True
        err = src.get("error")
        if isinstance(err, dict):
            for k in ("status", "statusCode", "code", "type", "message", "detail"):
                v = err.get(k)
                if v == 429 or (isinstance(v, str) and _RATE_LIMIT_RE.search(v)):
                    return True
        elif isinstance(err, str) and _RATE_LIMIT_RE.search(err):
            return True
        if status != "COMPLETED":
            for k in ("message", "errorCode", "reason", "detail"):
                v = src.get(k)
                if isinstance(v, str) and _RATE_LIMIT_RE.search(v):
                    return True
    return False


def enabled(c: Optional[dict] = None) -> bool:
    """Interrupteur coché ET clé renseignée."""
    try:
        c = load_criteres() if c is None else c
    except Exception:  # noqa: BLE001
        return False
    return bool(((c or {}).get("alertes_email") or {}).get("monid")) and bool(get_settings().monid_api_key.strip())


def _company_in(company: Optional[str], *texts: Optional[str]) -> bool:
    """Vérifie que les mots (> 2 lettres) des deux premiers mots significatifs de l'entreprise figurent
    dans les textes concaténés et normalisés (formes juridiques ignorées)."""
    words = [w for w in norm(company).split() if len(w) > 2 and w not in _LEGAL][:2]
    if not words:
        return False
    hay = norm(" ".join(t or "" for t in texts))
    return all(w in hay for w in words)


def _title_words(title: Optional[str]) -> list[str]:
    cleaned = re.sub(r"(?i)\b(?:h\s*/\s*f|f\s*/\s*h)\b", " ", title or "")
    return list(dict.fromkeys(w for w in norm(cleaned).split() if len(w) > 3))


def _valid(offer: Offer, text: Optional[str]) -> bool:
    t = (text or "").strip()
    if len(t) < MIN_TEXT or dedup.is_partial(t):
        return False
    if is_blocked_page(t[:20000], t):
        return False
    head = t[:1500].lower().replace("’", "'")
    if any(m in head for m in EXPIRED):
        return False
    words = _title_words(offer.title)
    if words:
        hay = norm(t[:6000])
        hits = sum(1 for w in words if w in hay)
        if hits * 2 < len(words):
            return False
    return True


def _merge(offer: Offer, desc: str, smin: Optional[int], smax: Optional[int]) -> str:
    fields = {"description": desc[:15000], "salary_min": smin, "salary_max": smax}
    fields = {k: v for k, v in fields.items() if v}
    fields.update(source=offer.source, external_id=offer.external_id, url=offer.url,
                  apply_url=offer.apply_url or offer.url, ats_type=offer.ats_type or "indeed")
    return dedup.merge(offer, fields)


def _keenable_text(offer: Offer, text: str) -> Optional[tuple[str, Optional[int], Optional[int]]]:
    if not _valid(offer, text):
        return None
    if indeed.JOOBLE_ID.search(offer.url or ""):
        desc = indeed.parse_jooble_page(text)["description"]
    else:
        i = text.find("Description du poste")
        desc = (text[i:] if i >= 0 else text).strip()
    if not desc or dedup.is_partial(desc):
        return None
    smin, smax = indeed.parse_salary(text[:3000])
    return desc, smin, smax


class MonidClient:
    """Client minimal de l'API Monid (POST /v1/run puis sondage GET /v1/runs/{id})."""

    def __init__(self, api_key: str, client: Optional[httpx.Client] = None, sleep=time.sleep):
        self.api_key = (api_key or "").strip()
        self.client = client or httpx.Client(timeout=90)
        self.sleep = sleep
        self.calls = 0

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "X-Monid-Client": "jobhunter",
        }

    def _check(self, r: httpx.Response) -> dict:
        try:
            data = r.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("runId") and data.get("status"):
            return data
        if r.status_code == 429:
            raise MonidRateLimit("trop de requêtes Monid (429)")
        if r.status_code in _STOP_HTTP:
            raise MonidStop(_STOP_HTTP[r.status_code])
        if r.status_code >= 400:
            raise MonidError(f"Monid HTTP {r.status_code}")
        return data if isinstance(data, dict) else {}

    def run(self, provider: str, endpoint: str, body: Optional[dict] = None,
            query: Optional[dict] = None) -> dict:
        inp: dict = {}
        if body:
            inp["body"] = body
        if query:
            inp["queryParams"] = query
        self.calls += 1
        r = self.client.post(
            f"{API}/v1/run",
            headers=self._headers(),
            json={"provider": provider, "endpoint": endpoint, "input": inp},
        )
        data = self._check(r)
        waited = 0.0
        while data.get("status") not in _TERMINAL:
            run_id = data.get("runId")
            if not run_id:
                raise MonidError("runId manquant dans la réponse Monid")
            if waited + POLL_S > MAX_WAIT_S:
                raise MonidError("délai dépassé")
            self.sleep(POLL_S)
            waited += POLL_S
            r = self.client.get(f"{API}/v1/runs/{run_id}", headers=self._headers())
            data = self._check(r)
        status = data.get("status")
        if status == "BLOCKED":
            raise MonidStop("solde ou budget Monid insuffisant")
        prov = data.get("providerResponse")
        http_status = prov.get("httpStatus") if isinstance(prov, dict) else None
        if http_status == 429 or _is_rate_limited(data):
            raise MonidRateLimit("limite de requêtes ou quota atteint")
        if (isinstance(http_status, int) and http_status >= 400) or status in {"FAILED", "STOPPED", "TIMED_OUT"}:
            detail = f"{status}, HTTP {http_status}" if isinstance(http_status, int) else str(status)
            raise MonidError(f"run Monid en échec ({detail})")
        out = data.get("output")
        return out if isinstance(out, dict) else {}


class MonidReader:
    """Un lecteur par passage : même interface que indeed.FirecrawlReader.
    Essaie Keenable (fetch puis search) sur la page de l'offre, puis TinyFish (recherche + lecture) sur d'autres sites."""

    def __init__(self, api_key: Optional[str] = None, client: Optional[httpx.Client] = None, sleep=time.sleep):
        self.key = (api_key if api_key is not None else get_settings().monid_api_key).strip()
        self.monid = MonidClient(self.key, client=client, sleep=sleep)
        self.stopped: Optional[str] = None
        self.skip: set[str] = set()
        try:
            from app.agents.scorer import ScorerAgent
            self._filters = ScorerAgent(llm=object()).hard_filters   # filtres sans IA seulement
        except Exception:  # noqa: BLE001  pas de pré-filtre : on lit quand même
            self._filters = lambda o: None

    @property
    def used(self) -> int:
        return self.monid.calls

    def applies(self, offer: Offer) -> bool:
        if self.stopped or _STEPS <= self.skip or not self.key or offer.source not in SOURCES:
            return False
        return self._filters(offer) is None

    def _from_keenable_fetch(self, offer: Offer) -> Optional[tuple[str, Optional[int], Optional[int], str]]:
        page = indeed.page_url(offer.url)
        if not page or indeed.JOOBLE_ID.search(offer.url or ""):
            return None                  # Jooble refuse la lecture Keenable (403) : quota gardé pour Indeed
        out = self.monid.run(
            "keenable",
            "/promo/v1/fetch",
            query={"url": page, "max_chars": 15000},
        )
        parsed = _keenable_text(offer, out.get("content") or "")
        return (*parsed, "keenable fetch") if parsed else None

    def _from_keenable(self, offer: Offer) -> Optional[tuple[str, Optional[int], Optional[int], str]]:
        page = indeed.page_url(offer.url)
        if not page:
            return None
        out = self.monid.run(
            "keenable",
            "/promo/v1/search",
            body={"query": page, "snippet_max_length": 10000, "max_results": 1},
        )
        results = out.get("results") or []
        if not results or not isinstance(results[0], dict):
            return None
        parsed = _keenable_text(offer, results[0].get("snippet") or "")
        return (*parsed, "keenable search") if parsed else None

    def _from_tinyfish(self, offer: Offer) -> Optional[tuple[str, Optional[int], Optional[int], str]]:
        if is_unknown_company(offer.company):
            return None
        from app.agents import enrich
        variants = enrich.title_variants(offer.title)
        titre = variants[0] if variants else (offer.title or "")
        entreprise = (offer.company or "").strip()
        out = self.monid.run(
            "tinyfish",
            "/free/search",
            query={
                "query": f"{titre} {entreprise}".strip(),
                "location": "FR",
                "language": "fr",
                "exclude_domains": AGGREGATORS,
                "purpose": "Trouver l'annonce d'emploi complète",
            },
        )
        scored = []
        for r in out.get("results") or []:
            if not isinstance(r, dict):
                continue
            url = (r.get("url") or "").strip()
            if not url:
                continue
            r_title = r.get("title") or ""
            sim = enrich._title_sim(offer.title, r_title)
            if sim >= 0.6 and _company_in(offer.company, r_title, url, r.get("site_name") or "", r.get("snippet") or ""):
                scored.append((sim, url))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        urls = list(dict.fromkeys(u for _, u in scored))[:3]
        fetched = self.monid.run(
            "tinyfish",
            "/free/fetch",
            body={"urls": urls, "format": "markdown", "per_url_timeout_ms": 60000},
        )
        best_text, best_url = "", ""
        for r in fetched.get("results") or []:
            if not isinstance(r, dict):
                continue
            text = (r.get("text") or "").strip()
            if _valid(offer, text) and len(text) > len(best_text):
                best_text, best_url = text, (r.get("url") or "")
        if not best_text:
            return None
        smin, smax = indeed.parse_salary(best_text[:3000])
        return best_text, smin, smax, f"tinyfish : {best_url}"

    def complete(self, offer: Offer) -> str:
        """Résultat de dedup.merge ('complete', 'renoter', 'alias'), ou 'introuvable'."""
        if self.stopped:
            return "introuvable"
        for label, step in (
            ("keenable_fetch", self._from_keenable_fetch),
            ("keenable_search", self._from_keenable),
            ("tinyfish", self._from_tinyfish),
        ):
            if label in self.skip:
                continue
            try:
                hit = step(offer)
            except MonidStop as e:
                self.stopped = str(e)
                log.warning("Monid : %s, plus de lecture pendant ce passage", self.stopped)
                return "introuvable"
            except MonidRateLimit as e:
                self.skip.add(label)
                log.warning("Monid (%s) : %s, étape désactivée pour ce passage", label, e)
                continue
            except Exception as e:  # noqa: BLE001  réseau, MonidError, JSON… -> étape suivante
                log.info("Monid (%s) : offre %s en échec (%s)", label, offer.id, e.__class__.__name__)
                continue
            if hit is not None:
                desc, smin, smax, detail = hit
                log.info("Monid : offre %s complétée (%s)", offer.id, detail)
                return _merge(offer, desc, smin, smax)
        log.info("Monid : offre %s introuvable", offer.id)
        return "introuvable"
