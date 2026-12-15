"""Agent 1 bis — lecteur d'alertes emploi reçues par email (ta boîte mail, IMAP).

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
import json
import logging
import re
import time
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.policy import default as default_policy
from html import unescape
from html.parser import HTMLParser
from typing import Iterable, Optional
from urllib.parse import parse_qs, unquote

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.sourcer import html_to_text, upsert_offer
from app.agents.linkedin import is_login_wall
from app.suivi import parse_deadline
from app import urls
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
# Sites qui bloquent les navigateurs automatisés (et peuvent bannir ton adresse IP) : on ne charge pas leurs pages,
# on se sert des informations de l'email d'alerte.
NO_FETCH_SOURCES = {"indeed"}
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
    context: str = ""   # lignes qui suivent l'intitulé dans l'email (entreprise, ville, salaire…)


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
        elif any(h in urls.host(href) for h in TRACKING_HOST_HINTS) and len(text) > 8:
            unresolved.append((href, text))

    # Liens de suivi opaques : on suit la redirection (comme un clic), sans charger la page finale
    if resolve and unresolved:
        with httpx.Client(
            follow_redirects=True,
            timeout=10,
            event_hooks={"request": [urls.verifier_requete_httpx]},
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:
            for href, text in unresolved[:max_resolve]:
                if not urls.externe(href):
                    continue
                try:
                    final = str(client.head(href).url)
                except httpx.HTTPError:
                    continue
                m = match_job_url(final)
                if m and (m[0], m[1]) not in found:
                    found[(m[0], m[1])] = JobLink(m[0], m[1], m[2], text)
    links = list(found.values())
    _add_email_context(html, links)
    return links


_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u034f\u200b\u200c\u200d\u2060\ufeff"), None)


def _clean(text: str) -> str:
    """Espaces insécables, caractères invisibles des emails marketing : on compare des textes propres."""
    return " ".join((text or "").translate(_INVISIBLE).split())


def _add_email_context(html: str, links: list[JobLink], max_lines: int = 5) -> None:
    """Dans une alerte, l'intitulé (lien) est suivi de l'entreprise, la ville, le salaire… On garde ces lignes :
    c'est souvent la seule info fiable quand la page de l'offre est bloquée (Indeed, Cloudflare)."""
    # chaque lien sur sa propre ligne, même quand l'email colle les blocs les uns aux autres
    # les retours à la ligne du code HTML (lignes coupées à 76 caractères) ne sont pas des lignes de texte
    html = re.sub(r"[\r\n]+", " ", html or "")
    html = re.sub(r"(?i)</a\s*>", "</a>\n", re.sub(r"(?i)<a\b", "\n<a", html))
    lines = [_clean(l) for l in html_to_text(html).splitlines()]
    lines = [l for l in lines if l]
    anchors = {_clean(l.anchor) for l in links if l.anchor}
    for link in links:
        if not link.anchor:
            continue
        try:
            title = _clean(link.anchor)
            i = next(k for k, line in enumerate(lines) if line == title or line.startswith(title))
        except StopIteration:
            continue
        ctx = []
        for line in lines[i + 1:i + 1 + max_lines]:
            if line in anchors or any(line.startswith(x) for x in anchors):
                break
            ctx.append(line)
        link.context = "\n".join(ctx)


_BLOCK_STRONG = ("cf-chl", "challenge-platform", "/cdn-cgi/challenge", "ray id", "cloudflare")
_BLOCK_WEAK = ("requête bloquée", "vous avez été bloqué", "just a moment", "attention required",
               "verify you are human", "vérifiez que vous êtes", "additional verification required",
               "access denied", "accès refusé", "captcha")


def is_blocked_page(html: str, text: str) -> bool:
    """Page anti-robot (Cloudflare, captcha…) au lieu de l'annonce."""
    h, t = (html or "").lower(), (text or "").lower()
    if any(m in h for m in ("cf-chl", "challenge-platform", "/cdn-cgi/challenge")):
        return True
    return len(t) < 2500 and (any(m in t for m in _BLOCK_WEAK) or any(m in t for m in _BLOCK_STRONG[3:]))


def titre_propre(titre: str) -> str:
    """« Growth Manager chez Sage — Paris | LinkedIn Jobs » (titre de la page LinkedIn) -> « Growth Manager »."""
    titre = unescape(unescape(titre or ""))          # LinkedIn échappe deux fois : « &amp;amp; »
    return re.sub(r"\s+chez\s+(?:(?!\schez\s).)+\|\s*LinkedIn(?: Jobs)?\s*$", "", titre).strip()


def _info_from_context(context: str) -> dict:
    """Entreprise et lieu tirés des lignes de l'alerte (heuristique prudente : rien plutôt que faux)."""
    company, location = "", None
    rest = [l for l in context.splitlines() if l]
    # LinkedIn met l'entreprise et le lieu sur la même ligne : « Groupe SII · Rennes (Hybride) »
    tete, _, lieu = rest[0].partition(" · ") if rest else ("", "", "")
    if tete and len(tete) <= 60 and "€" not in rest[0] and not re.search(r"\(\d{2,3}\)", tete):
        company = tete.strip()
    for l in rest:
        if re.search(r"\(\d{2,3}\)|télétravail|remote|à distance", l, re.I) and len(l) <= 80:
            location = lieu.strip() if lieu and l == rest[0] else l
            break
    return {"company": company, "location": location}


# ───────────────────────── Lecture des emails ─────────────────────────

def _html_of(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return ""
    content = part.get_content()
    if part.get_content_type() == "text/plain":  # liens nus -> balises <a> pour réutiliser le même parseur
        content = re.sub(r"(https?://\S+)", r'<a href="\1">\1</a>', content)
    return content


def _junk_folders(imap) -> list[str]:
    from app.mailbox import junk_folders
    return junk_folders(imap)


def fetch_alert_emails(days: int, senders: list[str]) -> Iterable[tuple[str, str, str]]:
    """Yield (message_id, expéditeur, html). Lecture seule : BODY.PEEK ne marque pas les emails comme lus."""
    from app import mailbox
    if not mailbox.configured():
        log.info("Boîte mail non connectée : lecture des alertes ignorée")
        return
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    imap = mailbox.imap_connect()
    try:
        # Boîte de réception + Spam : les alertes redirigées d'une autre boîte finissent souvent en Spam
        for box in ["INBOX", *_junk_folders(imap)]:
            typ, _ = imap.select(f'"{box}"', readonly=True)
            if typ != "OK":
                continue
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
                    yield (msg.get("Message-ID") or f"{box}:{sender}:{num.decode()}", msg.get("From", ""), _html_of(msg))
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


def count_alert_emails(days: int, senders: list[str], imap_factory=None) -> dict[str, dict[str, int]]:
    """Combien d'alertes reçues par site sur les `days` derniers jours, dans la boîte de réception et dans le Spam.
    Sert au bouton « Vérifier mes alertes » de l'assistant. Lecture seule, rien n'est ouvert ni marqué comme lu."""
    from app import mailbox
    if not mailbox.configured():
        raise RuntimeError("Ta boîte mail n'est pas encore connectée")
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    counts = {d: {"inbox": 0, "spam": 0} for d in senders}
    try:
        imap = mailbox.imap_connect(factory=(lambda *a, **k: imap_factory()) if imap_factory else None)
    except mailbox.MailError as e:
        raise RuntimeError(str(e)) from None
    try:
        for box, where in [("INBOX", "inbox"), *((b, "spam") for b in _junk_folders(imap))]:
            typ, _ = imap.select(f'"{box}"', readonly=True)
            if typ != "OK":
                continue
            for sender in senders:
                typ, data = imap.search(None, "SINCE", since, "FROM", f'"{sender}"')
                if typ == "OK" and data and data[0]:
                    counts[sender][where] += len(data[0].split())
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return counts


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
            "deadline": jp.get("validThrough") or None,      # date limite de candidature (schema.org)
        }
    og = dict(re.findall(r'<meta[^>]+property="og:(\w+)"[^>]+content="([^"]*)"', html))
    text = strip_page_noise(page_text)
    ft = _france_travail_fields(text)
    return {"title": og.get("title", ""), "company": ft.get("company", ""), "location": ft.get("location"),
            "description": text or og.get("description", ""), "contract_type": ft.get("contract_type"),
            "salary_min": None, "salary_max": None, "remote_policy": None, "deadline": None}


# Début des blocs qui entourent l'annonce sur une page d'offre (offres voisines, services du site) : tout ce qui
# suit est coupé. Si l'annonce elle-même n'a pas été lue, il reste moins de 300 caractères et l'offre est marquée
# partielle, au lieu d'être notée sur le texte des autres offres.
_PAGE_NOISE = re.compile(r"D['’]autres offres peuvent vous int[ée]resser|D[ée]couvrez d['’]autres services web", re.I)


def strip_page_noise(text: str) -> str:
    m = _PAGE_NOISE.search(text or "")
    return (text[:m.start()] if m else text or "").strip()


def _france_travail_fields(text: str) -> dict:
    """Entreprise, lieu et contrat de la rubrique « Critères de l'offre » d'une page France Travail."""
    if not re.search(r"Crit[èe]res de l['’]offre", text or ""):
        return {}
    out = {}
    for key, pat in (("location", r"^Lieu de travail\s+(.+)$"), ("contract_type", r"^Contrat\s+(.+)$"),
                     ("company", r"^L['’]employeur\s*\n+\s*(.+)$")):
        m = re.search(pat, text, re.M)
        if m and m.group(1).strip():
            out[key] = m.group(1).strip()[:200]
    return out


def detect_apply_target(description: str, page_html: str = "") -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(apply_url d'un ATS repéré, type d'ATS, email de contact) — utiles au pilote automatique."""
    blob = f"{description}\n{page_html}"
    apply_url = ats = None
    for m in re.finditer(r'https?://[^\s"\'<>)]+', blob):
        host = urls.host(m.group(0))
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


# Texte des composants web (shadow DOM) : France Travail affiche l'annonce dans <descriptif-offre>, que
# innerText ne lit pas. Chaque bloc est lu à part, composants imbriqués compris, styles et scripts exclus.
_SHADOW_TEXT_JS = """(sel) => {
  const root = document.querySelector(sel) || document.body;
  const out = [];
  const visit = (scope) => {
    for (const host of scope.querySelectorAll('*')) {
      if (!host.shadowRoot) continue;
      const t = [...host.shadowRoot.children]
        .filter(c => !['STYLE', 'SCRIPT', 'LINK', 'TEMPLATE'].includes(c.tagName))
        .map(c => c.innerText || '').join('\\n').trim();
      if (t) out.push(t);
      visit(host.shadowRoot);
    }
  };
  visit(root);
  return out;
}"""


def fetch_job_page(url: str, page=None) -> tuple[str, str]:
    """(html, texte visible) d'une page d'offre, rendue par Chromium (certaines sont générées en JavaScript).
    Le texte des composants web (shadow DOM) passe en premier : c'est là que certains sites mettent l'annonce."""
    urls.exiger_externe(url)
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    urls.exiger_externe(page.url)               # redirection vers une adresse locale
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    html = page.content()
    sel = "main" if page.locator("main").count() else "body"
    text = page.inner_text(sel)
    try:
        shadow = page.evaluate(_SHADOW_TEXT_JS, sel) or []
    except Exception:  # noqa: BLE001  le texte ordinaire reste utilisable
        shadow = []
    return html, "\n\n".join([*shadow, text]).strip()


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
    """`messages` et `fetch` sont injectables pour les tests ; par défaut : ta boîte mail + Chromium."""
    cfg = load_criteres().get("alertes_email", {})
    rep = AlertRunReport()
    if not cfg.get("actif", False):
        return rep
    if messages is None:
        if purge_blocked_offers(db):
            # les emails de ces offres seront relus et les offres recréées avec les infos de l'email
            db.query(ProcessedEmail).filter(
                ProcessedEmail.processed_at >= datetime.now().astimezone() - timedelta(days=int(cfg.get("jours", 3)) + 1)
            ).delete(synchronize_session=False)
            db.commit()   # avant la lecture des emails : la base ne reste pas verrouillée pendant ce temps
        try:   # pages mal lues (France Travail, composants web) : relues, et renotées comme de nouvelles offres
            rep.created += repair_noisy_offers(db)
        except Exception:  # noqa: BLE001  la réparation ne bloque jamais la lecture des alertes
            log.exception("Alertes : relecture des pages mal lues en échec")
            db.rollback()
        messages = fetch_alert_emails(int(cfg.get("jours", 3)), cfg.get("expediteurs", []))

    pending: list[tuple[JobLink, str]] = []
    # Emails marqués « traités » seulement à la fin : les offres, elles, sont enregistrées une à une (la base
    # n'est pas verrouillée pendant la lecture des pages) ; si le passage s'interrompt, les emails sont relus.
    processed: list[ProcessedEmail] = []
    seen: set[str] = set()
    for msg_id, sender, html in messages:
        if msg_id[:500] in seen or db.scalar(select(ProcessedEmail.id).where(ProcessedEmail.message_id == msg_id[:500])):
            continue
        seen.add(msg_id[:500])
        rep.emails += 1
        links = extract_job_links(html)
        rep.links += len(links)
        pending += [(l, msg_id) for l in links]
        processed.append(ProcessedEmail(message_id=msg_id[:500], sender=sender[:300], offers_found=len(links)))

    limit = int(cfg.get("max_offres_par_passage", 40))
    pending = [(l, m) for l, m in pending if not _already(db, l)][:limit]
    if not pending:
        db.add_all(processed)
        db.commit()
        return rep

    empty = {"title": "", "company": "", "location": None, "description": "",
             "contract_type": None, "salary_min": None, "salary_max": None, "remote_policy": None, "deadline": None}

    def work(page):
        for link, _ in pending:
            html, info = "", dict(empty)
            if link.source not in NO_FETCH_SOURCES:
                try:
                    html, text = (fetch or fetch_job_page)(link.url, page)
                    if is_blocked_page(html, text) or is_login_wall(html, text):
                        # page anti-robot, ou « S'inscrire sur LinkedIn » : l'offre part de l'email, et le
                        # complément relit sa page publique juste après (app/agents/linkedin.py)
                        rep.errors.append(f"{link.source}:{link.external_id} page anti-robot")
                        html = ""
                    else:
                        info = parse_job_page(html, text)
                except Exception as e:  # noqa: BLE001  page bloquée / supprimée
                    rep.errors.append(f"{link.source}:{link.external_id} {e.__class__.__name__}")
            ctx = _info_from_context(link.context)
            info["company"] = info["company"] or ctx["company"]
            info["location"] = info["location"] or ctx["location"]
            if len(info["description"]) < 300:
                rep.partial += 1
                info["description"] = (
                    (info["description"] + "\n\n" if info["description"] else "")
                    + "[ANNONCE COMPLÈTE INACCESSIBLE — seules les informations de l'email d'alerte sont connues]\n"
                    + f"Intitulé : {link.anchor}\n{link.context}").strip()
            title = titre_propre(info["title"]) or link.anchor or "Offre sans titre"
            apply_url, ats, contact = detect_apply_target(info["description"], html)
            extra = {} if info["company"] else {"content_hash": f"{link.source}:{link.external_id}"}
            offer = upsert_offer(
                db, **extra, source=f"alerte_{link.source}", external_id=link.external_id, url=link.url,
                apply_url=apply_url or link.url, ats_type=ats or link.source, contact_email=contact,
                title=title[:300], company=(info["company"] or "Entreprise non précisée")[:200],
                location=info["location"], contract_type=info["contract_type"], remote_policy=info["remote_policy"],
                salary_min=info["salary_min"], salary_max=info["salary_max"], description=info["description"],
                deadline=parse_deadline(info.get("deadline")),
            )
            db.commit()
            if offer:
                rep.created.append(offer.id)
            time.sleep(random.uniform(2, 5))   # rythme humain

    if fetch:
        work(None)
    else:
        with _browser_page() as page:
            work(page)
    db.add_all(processed)
    db.commit()
    log.info("Alertes : %d emails, %d liens, %d nouvelles offres (%d partielles)",
             rep.emails, rep.links, len(rep.created), rep.partial)
    return rep


def _empty_alert_context(description: str) -> bool:
    """Offre créée depuis l'email sans aucune info après l'intitulé (bug d'extraction corrigé depuis)."""
    if not description.startswith("[ANNONCE COMPLÈTE INACCESSIBLE"):
        return False
    lines = [l for l in description.splitlines()[1:] if l.strip()]
    return len(lines) <= 1


def purge_blocked_offers(db: Session) -> int:
    """Offres d'alerte créées à partir d'une page anti-robot (« Requête bloquée », Cloudflare) avant la
    correction : on les supprime pour les recréer à partir de l'email. Jamais une offre validée ou envoyée."""
    from app.models import Offer, OfferStatus
    bad = [o for o in db.scalars(select(Offer).where(
        Offer.source.like("alerte_%"),
        Offer.status.in_([OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED]))).all()
        if is_blocked_page("", (o.description or "")[:2500]) or _empty_alert_context(o.description or "")]
    for o in bad:
        db.delete(o)
    if bad:
        db.flush()
        log.info("Alertes : %d offres issues d'une page bloquée supprimées pour être recréées", len(bad))
    return len(bad)


_OFFER_CLOSED = re.compile(r"n['’]est plus en ligne|offre cl[ôo]tur[ée]e", re.I)


def noisy_description(description: str) -> bool:
    """Texte enregistré sans l'annonce : seulement les boutons de la page puis les offres voisines
    (pages France Travail lues avant la lecture des composants web)."""
    d = description or ""
    return bool(_PAGE_NOISE.search(d)) and len(strip_page_noise(d)) < 300


def repair_noisy_offers(db: Session, fetch=None) -> list[int]:
    """Offres d'alerte enregistrées avec le texte des offres voisines au lieu de l'annonce : la page est relue et
    l'offre repart en notation. Seulement celles en attente de note ou rejetées par la notation automatique, jamais
    une offre rejetée par toi, validée ou envoyée. Page toujours illisible : offre marquée partielle (plus de
    notation sur un texte qui n'est pas l'annonce). Renvoie les offres à noter."""
    from app.agents import dedup
    from app.matching import is_unknown_company
    from app.models import Offer, OfferStatus
    todo = [o for o in db.scalars(select(Offer).where(
        Offer.source.like("alerte_%"),
        Offer.status.in_([OfferStatus.SCRAPED, OfferStatus.SCORED, OfferStatus.REJECTED]))).all()
        if noisy_description(o.description)
        and o.application is None
        and (o.status != OfferStatus.REJECTED or dedup.auto_rejected(o))]
    if not todo:
        return []

    out: list[int] = []

    def work(page):
        for o in todo:
            info = None
            try:
                html, text = (fetch or fetch_job_page)(o.url, page)
                if not is_blocked_page(html, text):
                    info = parse_job_page(html, text)
            except Exception as e:  # noqa: BLE001  page retirée ou bloquée
                log.info("Offre %s : page illisible (%s)", o.id, e.__class__.__name__)
            if info and _OFFER_CLOSED.search(info["description"][:600]):
                o.score = None
                o.set_status(OfferStatus.REJECTED, "offre plus en ligne (clôturée)", force=True)
                db.commit()
                continue
            if info and len(info["description"]) >= 300:
                o.description = info["description"]
                for k in ("location", "contract_type", "salary_min", "salary_max", "remote_policy"):
                    if not getattr(o, k) and info.get(k):
                        setattr(o, k, info[k])
                if is_unknown_company(o.company) and info.get("company"):
                    o.company = info["company"][:200]
                note = "annonce relue (page mal lue la première fois) : nouvelle analyse"
            else:
                o.description = (f"{dedup.PARTIAL_MARK} — la page de l'offre n'a pas pu être lue]\n"
                                 f"Intitulé : {o.title}\n{o.company}\n{o.location or ''}").strip()
                note = "page illisible : notation sur l'intitulé seul"
            if o.status != OfferStatus.SCRAPED or o.score is not None:
                o.score = None
                o.set_status(OfferStatus.SCRAPED, note, force=True)
            db.commit()                     # offre par offre : la base n'est pas verrouillée pendant la lecture
            out.append(o.id)
            if fetch is None:
                time.sleep(random.uniform(2, 5))   # rythme humain

    if fetch:
        work(None)
    else:
        with _browser_page() as page:
            work(page)
    log.info("Alertes : %d offres relues (annonce mal lue la première fois)", len(out))
    return out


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
