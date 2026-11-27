"""Agent 1 bis — lecteur d'alertes emploi reçues par email (Gmail, IMAP).

Principe : tu crées des alertes sur LinkedIn, Welcome to the Jungle, Indeed, France Travail,
HelloWork, APEC… avec tes critères. Ces sites t'envoient des emails ; ce module :
  1. lit les emails récents de ces expéditeurs (IMAP, lecture seule, rien n'est supprimé ni marqué lu) ;
  2. extrait les liens d'offres (y compris derrière les liens de suivi des newsletters) ;
  3. ouvre chaque offre une fois, comme un clic de ta part, et lit sa fiche structurée
     schema.org « JobPosting » (titre, entreprise, lieu, description, salaire) ;
  4. crée les offres en base (dédupliquées) -> le pipeline habituel prend le relais.

Pas de connexion à ton compte LinkedIn/Indeed, pas de navigation masquée, pas de contournement :
seules les pages publiques des offres que les sites t'ont eux-mêmes envoyées sont ouvertes.
"""
from __future__ import annotations

import email
import imaplib
import json
import logging
import re
import time
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.policy import default as default_policy
from html.parser import HTMLParser
from typing import Iterable, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.sourcer import html_to_text, upsert_offer
from app.config import get_settings, load_criteres
from app.models import ProcessedEmail

log = logging.getLogger(__name__)

# ───────────────────────── Reconnaissance des liens d'offres ─────────────────────────
# (nom de source, motif sur l'URL décodée, construction de l'URL canonique)
JOB_URL_PATTERNS: list[tuple[str, re.Pattern, str]] = [
    ("linkedin", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*?-)?(\d{6,})"), "https://www.linkedin.com/jobs/view/{0}/"),
    ("indeed", re.compile(r"indeed\.[a-z.]+/.*?[?&](?:jk|vjk)=([0-9a-f]{16})"), "https://fr.indeed.com/viewjob?jk={0}"),
    ("wttj", re.compile(r"welcometothejungle\.com/(?:fr|en)/companies/([\w-]+)/jobs/([\w-]+)"),
     "https://www.welcometothejungle.com/fr/companies/{0}/jobs/{1}"),
    ("france_travail", re.compile(r"francetravail\.fr/(?:candidat/)?offres/recherche/detail/([0-9A-Z]{6,8})"),
     "https://candidat.francetravail.fr/offres/recherche/detail/{0}"),
    ("hellowork", re.compile(r"hellowork\.com/fr-fr/emplois/(\d+)\.html"), "https://www.hellowork.com/fr-fr/emplois/{0}.html"),
    ("apec", re.compile(r"apec\.fr/candidat/recherche-emploi\.html/emploi/detail-offre/(\w+)"),
     "https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/{0}"),
]
TRACKING_HOST_HINTS = ("click", "track", "sendgrid", "mailchimp", "links", "link.", "lnk", "email.", "mail.", "ct.", "go.")
ATS_HOSTS = {
    "greenhouse.io": "greenhouse", "lever.co": "lever", "ashbyhq.com": "ashby", "workable.com": "workable",
    "teamtailor.com": "teamtailor", "smartrecruiters.com": "smartrecruiters", "welcomekit.co": "welcomekit",
    "myworkdayjobs.com": "workday", "recruitee.com": "recruitee", "jobs.personio": "personio",
}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


@dataclass
class JobLink:
    source: str
    external_id: str
    url: str
    anchor: str = ""


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: Optional[str] = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def _deep_unquote(url: str) -> str:
    """Les liens de suivi encodent la destination (parfois 2 fois) dans un paramètre."""
    out = url
    for _ in range(3):
        nxt = unquote(out)
        if nxt == out:
            break
        out = nxt
    return out


def match_job_url(url: str) -> Optional[tuple[str, str, str]]:
    decoded = _deep_unquote(url)
    for source, pat, canon in JOB_URL_PATTERNS:
        m = pat.search(decoded)
        if m:
            return source, ":".join(m.groups()), canon.format(*m.groups())
    return None


def extract_job_links(html: str, resolve: bool = True, max_resolve: int = 25) -> list[JobLink]:
    p = _Links()
    p.feed(html or "")
    found: dict[tuple[str, str], JobLink] = {}
    unresolved: list[tuple[str, str]] = []
    for href, text in p.links:
        if not href.startswith("http"):
            continue
        m = match_job_url(href)
        if m:
            key = (m[0], m[1])
            if key not in found or (text and len(text) > len(found[key].anchor)):
                found[key] = JobLink(m[0], m[1], m[2], text)
        elif any(h in urlparse(href).netloc for h in TRACKING_HOST_HINTS) and len(text) > 8:
            unresolved.append((href, text))

    # Liens de suivi opaques : on suit la redirection (comme un clic), sans charger la page finale
    if resolve:
        with httpx.Client(follow_redirects=True, timeout=10, headers={"User-Agent": "Mozilla/5.0"}) as client:
            for href, text in unresolved[:max_resolve]:
                try:
                    final = str(client.head(href).url)
                except httpx.HTTPError:
                    continue
                m = match_job_url(final)
                if m and (m[0], m[1]) not in found:
                    found[(m[0], m[1])] = JobLink(m[0], m[1], m[2], text)
    return list(found.values())


# ───────────────────────── Lecture des emails ─────────────────────────

def _html_of(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return ""
    content = part.get_content()
    if part.get_content_type() == "text/plain":  # liens nus -> balises <a> pour réutiliser le même parseur
        content = re.sub(r"(https?://\S+)", r'<a href="\1">\1</a>', content)
    return content


def fetch_alert_emails(days: int, senders: list[str]) -> Iterable[tuple[str, str, str]]:
    """Yield (message_id, expéditeur, html). Lecture seule : BODY.PEEK ne marque pas les emails comme lus."""
    s = get_settings()
    if not (s.gmail_address and s.gmail_app_password):
        log.info("Gmail non configuré : lecture des alertes ignorée")
        return
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    imap = imaplib.IMAP4_SSL(s.imap_host)
    try:
        imap.login(s.gmail_address, s.gmail_app_password.replace(" ", ""))
        imap.select("INBOX", readonly=True)
        seen: set[bytes] = set()
        for sender in senders:
            typ, data = imap.search(None, "SINCE", since, "FROM", f'"{sender}"')
            if typ != "OK":
                continue
            for num in data[0].split():
                if num in seen:
                    continue
                seen.add(num)
                typ, msg_data = imap.fetch(num, "(BODY.PEEK[])")
                if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = email.message_from_bytes(msg_data[0][1], policy=default_policy)
                yield (msg.get("Message-ID") or f"{sender}:{num.decode()}", msg.get("From", ""), _html_of(msg))
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


# ───────────────────────── Lecture de la fiche d'offre ─────────────────────────

def _find_jobposting(obj) -> Optional[dict]:
    if isinstance(obj, list):
        for o in obj:
            if r := _find_jobposting(o):
                return r
    elif isinstance(obj, dict):
        t = obj.get("@type")
        if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
            return obj
        for k in ("@graph", "mainEntity", "itemListElement"):
            if k in obj and (r := _find_jobposting(obj[k])):
                return r
    return None


def _location(jp: dict) -> Optional[str]:
    locs = jp.get("jobLocation")
    locs = locs if isinstance(locs, list) else [locs] if locs else []
    parts = []
    for l in locs:
        addr = (l or {}).get("address") or {}
        if isinstance(addr, str):
            parts.append(addr)
        else:
            parts.append(", ".join(x for x in (addr.get("addressLocality"), addr.get("postalCode"), addr.get("addressRegion")) if x))
    if jp.get("jobLocationType") == "TELECOMMUTE":
        parts.append("Télétravail")
    return " / ".join(p for p in parts if p) or None


def _salary(jp: dict) -> tuple[Optional[int], Optional[int]]:
    bs = jp.get("baseSalary") or {}
    val = bs.get("value") if isinstance(bs, dict) else None
    if not isinstance(val, dict):
        return None, None
    unit = (val.get("unitText") or "YEAR").upper()
    mult = {"YEAR": 1, "MONTH": 12, "HOUR": 1607, "DAY": 218}.get(unit, 1)

    def conv(x):
        try:
            return int(float(x) * mult)
        except (TypeError, ValueError):
            return None
    lo, hi = conv(val.get("minValue") or val.get("value")), conv(val.get("maxValue") or val.get("value"))
    return lo, hi


def parse_job_page(html: str, page_text: str = "") -> dict:
    """Extrait les champs d'une page d'offre à partir de son JSON-LD (ou des balises Open Graph en secours)."""
    jp = None
    for raw in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            jp = _find_jobposting(json.loads(raw.strip()))
        except json.JSONDecodeError:
            continue
        if jp:
            break
    if jp:
        org = jp.get("hiringOrganization") or {}
        smin, smax = _salary(jp)
        desc = html_to_text(jp.get("description") or "")
        etype = jp.get("employmentType")
        return {
            "title": (jp.get("title") or "").strip(),
            "company": (org.get("name") if isinstance(org, dict) else str(org)) or "",
            "location": _location(jp),
            "description": desc,
            "contract_type": ", ".join(etype) if isinstance(etype, list) else etype,
            "salary_min": smin, "salary_max": smax,
            "remote_policy": "full_remote" if jp.get("jobLocationType") == "TELECOMMUTE" else None,
        }
    og = dict(re.findall(r'<meta[^>]+property="og:(\w+)"[^>]+content="([^"]*)"', html))
    return {"title": og.get("title", ""), "company": "", "location": None,
            "description": page_text.strip() or og.get("description", ""), "contract_type": None,
            "salary_min": None, "salary_max": None, "remote_policy": None}


def detect_apply_target(description: str, page_html: str = "") -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(apply_url d'un ATS repéré, type d'ATS, email de contact) — utiles au pilote automatique."""
    blob = f"{description}\n{page_html}"
    apply_url = ats = None
    for m in re.finditer(r'https?://[^\s"\'<>)]+', blob):
        host = urlparse(m.group(0)).netloc.lower()
        for h, name in ATS_HOSTS.items():
            if h in host:
                apply_url, ats = m.group(0).rstrip(".,;"), name
                break
        if apply_url:
            break
    contact = None
    for e in EMAIL_RE.findall(description):
        e = e.rstrip(".")
        if not re.search(r"no-?reply|ne-pas-repondre|privacy|rgpd|dpo@|example\.", e, re.I):
            contact = e
            break
    return apply_url, ats, contact


def fetch_job_page(url: str, page=None) -> tuple[str, str]:
    """(html, texte visible) d'une page d'offre, rendue par Chromium (certaines sont générées en JavaScript)."""
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    html = page.content()
    text = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
    return html, text


# ───────────────────────── Orchestration ─────────────────────────

@dataclass
class AlertRunReport:
    emails: int = 0
    links: int = 0
    created: list[int] = field(default_factory=list)
    partial: int = 0
    errors: list[str] = field(default_factory=list)


def run_alert_sourcing(db: Session, messages: Optional[Iterable[tuple[str, str, str]]] = None,
                       fetch=None) -> AlertRunReport:
    """`messages` et `fetch` sont injectables pour les tests ; par défaut : Gmail + Chromium."""
    cfg = load_criteres().get("alertes_email", {})
    rep = AlertRunReport()
    if not cfg.get("actif", False):
        return rep
    if messages is None:
        messages = fetch_alert_emails(int(cfg.get("jours", 3)), cfg.get("expediteurs", []))

    pending: list[tuple[JobLink, str]] = []
    for msg_id, sender, html in messages:
        if db.scalar(select(ProcessedEmail.id).where(ProcessedEmail.message_id == msg_id[:500])):
            continue
        rep.emails += 1
        links = extract_job_links(html)
        rep.links += len(links)
        pending += [(l, msg_id) for l in links]
        db.add(ProcessedEmail(message_id=msg_id[:500], sender=sender[:300], offers_found=len(links)))
    db.flush()

    limit = int(cfg.get("max_offres_par_passage", 40))
    pending = [(l, m) for l, m in pending if not _already(db, l)][:limit]
    if not pending:
        db.commit()
        return rep

    def work(page):
        for link, _ in pending:
            try:
                html, text = (fetch or fetch_job_page)(link.url, page)
                info = parse_job_page(html, text)
            except Exception as e:  # noqa: BLE001  page bloquée / supprimée
                rep.errors.append(f"{link.source}:{link.external_id} {e.__class__.__name__}")
                html, info = "", {"title": "", "company": "", "location": None, "description": "",
                                  "contract_type": None, "salary_min": None, "salary_max": None, "remote_policy": None}
            if len(info["description"]) < 300:
                rep.partial += 1
                info["description"] = (info["description"] + "\n\n[Description partielle : page de l'offre "
                                       f"inaccessible. Extrait de l'alerte : {link.anchor}]").strip()
            title = info["title"] or link.anchor or "Offre sans titre"
            apply_url, ats, contact = detect_apply_target(info["description"], html)
            extra = {} if info["company"] else {"content_hash": f"{link.source}:{link.external_id}"}
            offer = upsert_offer(
                db, **extra, source=f"alerte_{link.source}", external_id=link.external_id, url=link.url,
                apply_url=apply_url or link.url, ats_type=ats or link.source, contact_email=contact,
                title=title[:300], company=(info["company"] or "Entreprise non précisée")[:200],
                location=info["location"], contract_type=info["contract_type"], remote_policy=info["remote_policy"],
                salary_min=info["salary_min"], salary_max=info["salary_max"], description=info["description"],
            )
            if offer:
                rep.created.append(offer.id)
            time.sleep(random.uniform(2, 5))   # rythme humain

    if fetch:
        work(None)
    else:
        with _browser_page() as page:
            work(page)
    db.commit()
    log.info("Alertes : %d emails, %d liens, %d nouvelles offres (%d partielles)",
             rep.emails, rep.links, len(rep.created), rep.partial)
    return rep


def _already(db: Session, link: JobLink) -> bool:
    from app.models import Offer
    return bool(db.scalar(select(Offer.id).where(Offer.source == f"alerte_{link.source}",
                                                 Offer.external_id == link.external_id)))


class _browser_page:
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._p = sync_playwright().start()
        self._b = self._p.chromium.launch()
        return self._b.new_page(locale="fr-FR")

    def __exit__(self, *exc):
        self._b.close()
        self._p.stop()
