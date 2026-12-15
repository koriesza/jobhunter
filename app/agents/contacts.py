"""Pistes de contact pour une offre qualifiée : email de l'entreprise et personnes à contacter sur LinkedIn.

Pour chaque offre qui passe ton seuil (notée, brouillon prêt ou validée), une fois :
  1. Site de l'entreprise : domaine de l'adresse de contact ou de la page de candidature (hors plateformes et
     logiciels de recrutement), sinon demandé à l'IA, puis ouvert et vérifié (il doit nommer l'entreprise).
  2. Emails : l'adresse générique publiée sur ce site (recrutement@, jobs@, contact@…) et, si les candidatures
     spontanées nominatives sont activées, le contact nominatif avec les garanties de app/agents/decideurs.py.
  3. LinkedIn :
     - toujours, deux liens de recherche LinkedIn déjà filtrés (recrutement de l'entreprise, équipe du poste) :
       tu choisis toi-même la personne, rien n'est collecté ;
     - en option (`contacts.linkedin_auto`), 1 à 3 profils publics : Monid gratuit (recherche ciblée recruteur en
       France puis entreprise seule, puis recherche web), Firecrawl en secours (2 crédits) : seulement des profils
       qui nomment l'entreprise.
  4. Email professionnel d'un profil LinkedIn (au clic uniquement, jamais automatique) : Monid gratuit
     (`/free/people/enrich`), gardé seulement s'il appartient à l'entreprise et sans opposition ; l'email envoyé
     porte alors un post-scriptum de transparence.

Rien n'est envoyé à une adresse trouvée ici sans ton clic « Utiliser cette adresse » (elle devient alors le
canal de candidature, pilote automatique compris). Les profils LinkedIn et emails Monid d'une offre abandonnée
sont effacés après `conservation_jours`, ainsi que les emails Monid inutilisés après ce même délai.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app import urls
from app.agents import monid
from app.config import get_settings, load_criteres
from app.matching import company_key, is_unknown_company
from app.models import Offer, OfferStatus, utcnow

log = logging.getLogger(__name__)
DEFAULTS: dict[str, Any] = {"actif": True, "linkedin_auto": False, "max_par_passage": 5, "conservation_jours": 30}
STATUSES = (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED)
CLOSED = (OfferStatus.REJECTED, OfferStatus.EMPLOYER_REJECTED)
NATURE_MONID = "monid"
EMAIL_SEARCH_STALE_S = 300
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")
SEARCH_API = "https://api.firecrawl.dev/v2/search"
# Hôtes qui ne sont pas le site de l'entreprise : plateformes d'offres, logiciels de recrutement, messageries
NOT_COMPANY_HOSTS = ("linkedin.", "indeed.", "jooble.", "welcometothejungle.", "welcomekit.", "hellowork.", "apec.fr",
                     "francetravail.", "glassdoor.", "google.", "greenhouse.io", "lever.co", "ashbyhq.", "workable.",
                     "teamtailor.", "smartrecruiters.", "recruitee.", "personio.", "myworkdayjobs.", "jobteaser.",
                     "monster.", "cadremploi.", "meteojob.", "free-work.", "gmail.", "outlook.", "hotmail.", "yahoo.",
                     "orange.fr", "wanadoo.", "laposte.net", "free.fr", "sfr.fr")
RECRUIT_RE = re.compile(r"(?i)recrut|talent|\brh\b|\bhr\b|human resources|ressources humaines|people|recruit|hiring")
FAMILIES: list[tuple[str, list[str]]] = [
    (r"growth|acquisition", ["growth", "acquisition", "marketing"]),
    (r"partenariat|partnership|alliances?", ["partenariats", "partnerships", "business development"]),
    (r"communication|influence", ["communication", "marketing"]),
    (r"crm|automati|no-?code|\bia\b|\bai\b", ["CRM", "automation", "marketing", "ops"]),
    (r"marketing|digital|seo|sea|brand", ["marketing", "digital"]),
    (r"commercial|business developer|sales|vente|account", ["sales", "commercial"]),
    (r"produit|product", ["product", "produit"]),
]


def config() -> dict[str, Any]:
    return DEFAULTS | ((load_criteres() or {}).get("contacts") or {})


def family_terms(title: str) -> list[str]:
    t = (title or "").lower()
    for pattern, terms in FAMILIES:
        if re.search(pattern, t):
            return terms
    words = [w for w in re.findall(r"[a-zà-ÿ]{4,}", t) if w not in {"chef", "projet", "charge", "chargee", "manager"}]
    return words[:2] or ["marketing"]


# ───────────────────────── LinkedIn ─────────────────────────

def _people_search(keywords: str) -> str:
    return "https://www.linkedin.com/search/results/people/?keywords=" + quote(keywords)


def linkedin_links(offer: Offer) -> list[dict[str, str]]:
    """Recherches LinkedIn prêtes à ouvrir (tu choisis la personne, rien n'est collecté)."""
    if is_unknown_company(offer.company):
        return []
    company = offer.company.strip()
    fam = " OR ".join(f'"{t}"' if " " in t else t for t in family_terms(offer.title))
    return [
        {"label": "Recrutement", "url": _people_search(
            f'"{company}" (recrutement OR recruteur OR recruteuse OR "talent acquisition" OR RH OR recruiter)')},
        {"label": "Équipe du poste", "url": _people_search(
            f'"{company}" ({fam}) (head OR directeur OR directrice OR responsable OR lead OR manager)')},
    ]


LINKEDIN_IN_RE = re.compile(r"linkedin\.com/in/[^/?#]+")
_LINKEDIN_CLEAN_RE = re.compile(r"(https://[a-z]{0,3}\.?linkedin\.com/in/[^/?#]+)")
_PROFILE_ORDER = {"recrutement": 0, "équipe": 1, "entreprise": 2}


def _names_company(text: str, company: str) -> bool:
    key = company_key(company)
    norm = company_key(text)
    return bool(key) and bool(re.search(rf"(?:^|\s){re.escape(key)}(?:\s|$)", norm))


def _profile_dict(name: str, role: str, url: str, terms: list[str]) -> dict[str, str]:
    kind = "recrutement" if RECRUIT_RE.search(role) else (
        "équipe" if any(t.lower() in role.lower() for t in terms) else "entreprise")
    clean = _LINKEDIN_CLEAN_RE.match(url)
    return {"nom": name[:80], "poste": role[:160], "url": (clean.group(1) if clean else url)[:300], "type": kind}


def _rank_profiles(profiles: list[Optional[dict[str, str]]], limit: int) -> list[dict[str, str]]:
    found, seen = [], set()
    for p in profiles:
        if p and p["url"] not in seen:
            seen.add(p["url"])
            found.append(p)
    found.sort(key=lambda p: _PROFILE_ORDER[p["type"]])
    return found[:limit]


def _roles_query(terms: list[str]) -> str:
    return " OR ".join(['recruteur', 'recrutement', '"talent acquisition"', 'RH', 'recruiter',
                        *[f'"{t}"' if " " in t else t for t in terms]])


def parse_profile(url: str, title: str, company: str, terms: list[str]) -> Optional[dict[str, str]]:
    """« Prénom Nom - Talent Acquisition chez Kerlab | LinkedIn » -> {nom, poste, url, type}."""
    if not LINKEDIN_IN_RE.search(url or "") or not _names_company(title, company):
        return None
    title = re.sub(r"\s*[|·]\s*LinkedIn.*$", "", title or "").strip()
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    name, role = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
    if not name or len(name.split()) > 5 or not role:
        return None
    return _profile_dict(name, role, url, terms)


def linkedin_profiles(offer: Offer, api_key: str, client: Optional[httpx.Client] = None, limit: int = 3) -> list[dict]:
    """Profils publics qui nomment l'entreprise : recrutement d'abord, puis l'équipe du poste."""
    terms = family_terms(offer.title)
    roles = _roles_query(terms)
    query = f'site:linkedin.com/in "{offer.company.strip()}" ({roles})'
    client = client or httpx.Client(timeout=60)
    r = client.post(SEARCH_API, headers={"Authorization": f"Bearer {api_key}"},
                    json={"query": query, "limit": 10, "country": "FR"})
    r.raise_for_status()
    data = (r.json() or {}).get("data") or {}
    rows = data.get("web", []) if isinstance(data, dict) else data
    parsed = [parse_profile(row.get("url") or "", row.get("title") or "", offer.company, terms)
              for row in (rows or []) if isinstance(row, dict)]
    return _rank_profiles(parsed, limit)


class LinkedinFinder:
    """Profils LinkedIn pour un passage : Monid gratuit (sft puis tinyfish), Firecrawl en secours."""

    def __init__(self, monid_key: Optional[str] = None, firecrawl_key: Optional[str] = None,
                 client: Optional[httpx.Client] = None, sleep=time.sleep):
        s = get_settings() if (monid_key is None or firecrawl_key is None) else None
        self.monid_key = (monid_key if monid_key is not None else getattr(s, "monid_api_key", "") or "").strip()
        self.firecrawl_key = (firecrawl_key if firecrawl_key is not None else getattr(s, "firecrawl_api_key", "") or "").strip()
        self.client = client
        self.monid = monid.MonidClient(self.monid_key, client=client, sleep=sleep) if self.monid_key else None
        self.skip: set[str] = set()

    def available(self) -> bool:
        return bool(self.monid_key or self.firecrawl_key)

    def _parse_sft(self, out: dict, offer: Offer, terms: list[str], limit: int) -> list[dict]:
        parsed: list[Optional[dict[str, str]]] = []
        for person in out.get("people") or []:
            if not isinstance(person, dict):
                continue
            url = (person.get("linkedinUrl") or "").strip()
            if not LINKEDIN_IN_RE.search(url):
                continue
            name = (person.get("name") or "").strip()
            if not name or len(name.split()) > 5:
                continue
            headline = (person.get("headline") or "").strip()
            title = (person.get("title") or "").strip()
            comp = (person.get("company") or "").strip()
            poste = headline or title
            if not _names_company(f"{poste} {comp}", offer.company):
                continue
            parsed.append(_profile_dict(name, poste, url, terms))
        return _rank_profiles(parsed, limit)

    def _from_sft(self, offer: Offer, terms: list[str], limit: int) -> list[dict]:
        company = offer.company.strip()
        try:
            out = self.monid.run(
                "sft",
                "/free/linkedin/search",
                body={"company": company, "title": "Talent Acquisition", "location": "France"},
            )
            found = self._parse_sft(out, offer, terms, limit)
        except (monid.MonidStop, monid.MonidRateLimit):
            raise
        except monid.MonidError:
            found = []
        if found:
            return found
        out = self.monid.run("sft", "/free/linkedin/search", body={"company": company})
        return self._parse_sft(out, offer, terms, limit)

    def _from_tinyfish(self, offer: Offer, terms: list[str], limit: int) -> list[dict]:
        company = offer.company.strip()
        out = self.monid.run(
            "tinyfish",
            "/free/search",
            query={
                "query": f'"{company}" ({_roles_query(terms)})',
                "include_domains": "linkedin.com",
                "location": "FR",
                "language": "fr",
                "purpose": "Trouver les recruteurs et l'équipe d'un poste",
            },
        )
        parsed = [parse_profile(row.get("url") or "", row.get("title") or "", offer.company, terms)
                  for row in (out.get("results") or []) if isinstance(row, dict)]
        return _rank_profiles(parsed, limit)

    def profiles(self, offer: Offer, limit: int = 3) -> list[dict]:
        if is_unknown_company(offer.company):
            return []
        terms = family_terms(offer.title)
        steps: list[tuple[str, Callable[[], list[dict]]]] = []
        if self.monid is not None:
            steps.append(("sft", lambda: self._from_sft(offer, terms, limit)))
            steps.append(("tinyfish", lambda: self._from_tinyfish(offer, terms, limit)))
        if self.firecrawl_key:
            steps.append(("firecrawl", lambda: linkedin_profiles(offer, self.firecrawl_key, self.client, limit=limit)))
        for name, step in steps:
            if name in self.skip:
                continue
            try:
                found = step()
            except monid.MonidStop as e:
                self.skip.update(("sft", "tinyfish"))
                log.warning("Profils LinkedIn (%s) : %s, Monid coupé pour ce passage", name, e)
                continue
            except monid.MonidRateLimit as e:
                self.skip.add(name)
                log.warning("Profils LinkedIn (%s) : %s, étape coupée pour ce passage", name, e)
                continue
            except Exception as e:  # noqa: BLE001  404 aucun profil, réseau, Firecrawl indisponible -> étape suivante
                log.info("Profils LinkedIn de l'offre %s (%s) : %s", offer.id, name, e)
                continue
            if found:
                log.info("Profils LinkedIn de l'offre %s : %d trouvé(s) via %s", offer.id, len(found), name)
                return found
        return []


# ───────────────────────── Email ─────────────────────────

def _company_host(url_or_email: Optional[str]) -> Optional[str]:
    v = (url_or_email or "").strip()
    if not v:
        return None
    host = v.split("@", 1)[1] if "@" in v and "//" not in v else urls.host(v if "//" in v else "https://" + v)
    host = (host or "").lower()
    if not host or any(h in host for h in NOT_COMPANY_HOSTS):
        return None
    return host


def site_candidates(offer: Offer, llm=None) -> list[str]:
    out = []
    for v in (offer.contact_email, offer.apply_url, offer.url):
        if (h := _company_host(v)) and h not in out:
            out.append(h)
    if not out and llm is not None and not is_unknown_company(offer.company):
        from app.agents.spontaneous import resolve_sites
        try:
            out += [c.site for c in resolve_sites(llm, [offer.company]) if _company_host(c.site)]
        except Exception as e:  # noqa: BLE001  l'IA ne connaît pas le site : pas d'email, LinkedIn quand même
            log.info("Site de %s introuvable : %s", offer.company, e)
    if not out and not is_unknown_company(offer.company):
        # dernier recours : nom.fr / nom.com, gardé seulement si le site nomme bien l'entreprise (find_emails)
        key = re.sub(r"[^a-z0-9-]", "", company_key(offer.company).replace(" ", ""))
        if len(key) >= 3:
            out += [f"{key}.fr", f"{key}.com"]
    return out[:2]


def site_is_company(site, company: str) -> bool:
    """Le site est-il celui de l'entreprise ? Son nom figure sur une page, ou c'est le nom de domaine lui-même."""
    key = company_key(company)
    if not key:
        return False
    if key.replace(" ", "") == site.domain.split(".")[0].replace("-", ""):
        return True
    first = key.split()[0]
    return any(re.search(rf"\b{re.escape(first)}\b", company_key(t)) for t in site.pages.values())


def find_emails(db: Session, offer: Offer, llm=None, get: Optional[Callable] = None) -> tuple[Optional[str], list[dict]]:
    """(site vérifié, adresses trouvées). Adresse générique publiée ; contact nominatif si activé (decideurs.py)."""
    from app.agents import decideurs, spontaneous
    for cand in site_candidates(offer, llm):
        try:
            site = spontaneous.fetch_site(cand, **({"get": get} if get else {}), max_pages=8)
        except Exception as e:  # noqa: BLE001
            log.info("Site %s illisible : %s", cand, e)
            continue
        if not site.pages or not site_is_company(site, offer.company):
            continue                      # site absent ou d'une autre structure : on ne s'en sert pas
        emails: list[dict] = []
        if (generic := spontaneous.pick_public_email(site)) and not decideurs.is_opposed(generic[0]):
            emails.append({"email": generic[0], "nature": "generique", "page": generic[1]})
        contact = spontaneous.decision_maker(db, site)
        if contact is not None:
            emails.append({"email": contact.email, "nature": contact.nature, "nom": contact.nom, "role": contact.role,
                           "page": contact.preuve_url, "format": contact.format, "preuve_format": contact.preuve_format})
        return site.url, emails
    return None, []


# ───────────────────────── Email professionnel (Monid, au clic) ─────────────────────────

def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def email_search_stale(profile: Optional[dict], now: Optional[datetime] = None) -> bool:
    """Recherche d'email restée « en_cours » depuis plus de 5 minutes."""
    if not isinstance(profile, dict) or profile.get("email_etat") != "en_cours":
        return False
    dt = _parse_iso(profile.get("email_le"))
    if dt is None:
        return True
    return ((now or utcnow()) - dt).total_seconds() > EMAIL_SEARCH_STALE_S


def _same_company(addr: str, employer_name: Optional[str], offer: Offer, site: Optional[str]) -> bool:
    """L'adresse trouvée est-elle bien rattachée à l'entreprise de l'offre ?"""
    host = _company_host(addr)
    if not host:
        return False
    from app.agents.spontaneous import root_domain
    dom = root_domain(host)
    if site and dom == root_domain(site):
        return True
    key = company_key(offer.company).replace(" ", "")
    if key and dom.split(".")[0].replace("-", "") == key:
        return True
    if employer_name and _names_company(employer_name, offer.company):
        return True
    return False


def mark_email_search(offer: Offer, url: str) -> None:
    """Passe le profil LinkedIn à `email_etat = 'en_cours'` (ValueError si absent ou déjà lancé depuis < 5 min)."""
    url = (url or "").strip()
    info = dict(offer.contact_info or {})
    pistes = dict(info.get("pistes") or {})
    linkedin = [dict(p) for p in (pistes.get("linkedin") or []) if isinstance(p, dict)]
    idx = next((i for i, p in enumerate(linkedin) if p.get("url") == url), None)
    if idx is None:
        raise ValueError("Ce profil LinkedIn ne figure pas dans les pistes de cette offre.")
    if linkedin[idx].get("email_etat") == "en_cours" and not email_search_stale(linkedin[idx]):
        raise ValueError("Une recherche d'email est déjà en cours pour cette personne.")
    linkedin[idx] = dict(linkedin[idx], email_etat="en_cours", email_le=utcnow().isoformat(timespec="seconds"))
    pistes["linkedin"] = linkedin
    info["pistes"] = pistes
    offer.contact_info = info


def set_email_state(offer: Offer, url: str, etat: str) -> bool:
    """Enregistre `email_etat` sur le profil LinkedIn si celui-ci est toujours dans les pistes."""
    url = (url or "").strip()
    info = dict(offer.contact_info or {})
    pistes = dict(info.get("pistes") or {})
    linkedin = [dict(p) for p in (pistes.get("linkedin") or []) if isinstance(p, dict)]
    idx = next((i for i, p in enumerate(linkedin) if p.get("url") == url), None)
    if idx is None:
        return False
    linkedin[idx] = dict(linkedin[idx], email_etat=etat)
    pistes["linkedin"] = linkedin
    info["pistes"] = pistes
    offer.contact_info = info
    return True


def find_work_email(db: Session, offer: Offer, url: str, client: Optional[httpx.Client] = None,
                    sleep=time.sleep) -> str:
    """Cherche l'email professionnel d'un profil LinkedIn via Monid (`/free/people/enrich`), au clic seulement."""
    url = (url or "").strip()
    pistes0 = (offer.contact_info or {}).get("pistes") or {}
    if not any(isinstance(p, dict) and p.get("url") == url for p in (pistes0.get("linkedin") or [])):
        raise ValueError("Ce profil LinkedIn ne figure pas dans les pistes de cette offre.")
    key = (getattr(get_settings(), "monid_api_key", "") or "").strip()
    out: Optional[dict] = None
    etat: Optional[str] = None
    if not key:
        etat = "erreur"
    else:
        try:
            out = monid.MonidClient(key, client=client, sleep=sleep).run(
                "sft", "/free/people/enrich", body={"url": url},
            )
        except monid.MonidRateLimit as e:
            log.warning("Email Monid (offre %s) : %s", offer.id, e)
            etat = "quota"
        except monid.MonidStop as e:
            log.warning("Email Monid (offre %s) : %s", offer.id, e)
            etat = "erreur"
        except monid.MonidError as e:
            if "HTTP 404" in str(e):
                log.info("Email Monid (offre %s) : aucun email (%s)", offer.id, e)
                etat = "introuvable"
            else:
                log.warning("Email Monid (offre %s) : %s", offer.id, e)
                etat = "erreur"
        except Exception as e:  # noqa: BLE001  erreur réseau, JSON…
            log.warning("Email Monid (offre %s) : %s", offer.id, e)
            etat = "erreur"

    if db is not None and sa_inspect(offer).persistent and not db.is_modified(offer):
        try:
            db.refresh(offer)
        except Exception:  # noqa: BLE001  offre supprimée pendant l'appel
            return etat or "erreur"

    info = dict(offer.contact_info or {})
    pistes = dict(info.get("pistes") or {})
    linkedin = [dict(p) for p in (pistes.get("linkedin") or []) if isinstance(p, dict)]
    idx = next((i for i, p in enumerate(linkedin) if p.get("url") == url), None)
    if idx is None:
        return etat or "introuvable"
    profile = linkedin[idx]

    entry: Optional[dict[str, Any]] = None
    if etat is None:
        raw = (out or {}).get("email")
        addr = raw.strip().lower() if isinstance(raw, str) else ""
        if not addr or not _EMAIL_RE.fullmatch(addr):
            etat = "introuvable"
        else:
            emp = (out or {}).get("employer")
            emp_name = (emp.get("name") or "").strip() if isinstance(emp, dict) else ""
            if not _same_company(addr, emp_name, offer, pistes.get("site")):
                etat = "autre_entreprise"
            else:
                from app.agents import decideurs, spontaneous
                nom_complet = (profile.get("nom") or "").strip()
                parts = nom_complet.split(None, 1)
                prenom = parts[0] if parts else ""
                nom = parts[1] if len(parts) > 1 else ""
                dom = spontaneous.root_domain(addr.split("@", 1)[1])
                if decideurs.is_opposed(addr, domain=dom, prenom=prenom, nom=nom):
                    etat = "opposee"
                else:
                    etat = "trouvee"
                    entry = {
                        "email": addr,
                        "nature": NATURE_MONID,
                        "nom": nom_complet,
                        "role": (profile.get("poste") or "").strip(),
                        "page": url,
                        "verifiee": bool((out or {}).get("verified")),
                        "trouve_le": utcnow().isoformat(timespec="seconds"),
                    }

    emails = [dict(e) for e in (pistes.get("emails") or []) if isinstance(e, dict)]
    if entry is not None:
        existing = {(e.get("email") or "").strip().lower() for e in emails}
        if entry["email"].lower() not in existing:
            emails.append(entry)
    linkedin[idx] = dict(profile, email_etat=etat)
    pistes["linkedin"] = linkedin
    pistes["emails"] = emails
    info["pistes"] = pistes
    offer.contact_info = info
    return etat


def transparency_ps(offer: Optional[Offer], lang: Optional[str] = "fr") -> str:
    """Post-scriptum de transparence si l'adresse utilisée vient de Monid, sinon chaîne vide."""
    if offer is None:
        return ""
    addr = (offer.contact_email or "").strip().lower()
    if not addr:
        return ""
    emails = ((offer.contact_info or {}).get("pistes") or {}).get("emails") or []
    if not any(isinstance(e, dict) and e.get("nature") == NATURE_MONID
               and (e.get("email") or "").strip().lower() == addr for e in emails):
        return ""
    if lang == "en":
        return (
            "PS: I found your work email address through a contact search service (Monid), based on your public "
            'LinkedIn profile. If you would rather not be contacted, simply reply "stop" and I will not write again.'
        )
    return (
        "PS : j'ai trouvé votre adresse professionnelle grâce à un service de recherche de contacts (Monid), "
        "à partir de votre profil LinkedIn public. Si vous préférez ne pas être contacté(e), répondez simplement "
        "« stop » : je ne vous réécrirai pas."
    )


# ───────────────────────── Orchestration ─────────────────────────

def search_offer(db: Session, offer: Offer, llm=None, get: Optional[Callable] = None,
                 client: Optional[httpx.Client] = None, c: Optional[dict] = None,
                 finder: Optional[LinkedinFinder] = None) -> dict:
    c = c or config()
    old_emails = ((offer.contact_info or {}).get("pistes") or {}).get("emails") or []
    kept_monid = [dict(e) for e in old_emails if isinstance(e, dict) and e.get("nature") == NATURE_MONID]
    pistes: dict[str, Any] = {"cherche_le": utcnow().isoformat(timespec="seconds"), "emails": [], "linkedin": []}
    try:
        pistes["site"], pistes["emails"] = find_emails(db, offer, llm, get)
    except Exception as e:  # noqa: BLE001
        log.warning("Emails de l'offre %s : %s", offer.id, e)
    seen = {(e.get("email") or "").strip().lower() for e in pistes["emails"] if isinstance(e, dict)}
    for e in kept_monid:
        addr = (e.get("email") or "").strip().lower()
        if addr and addr not in seen:
            seen.add(addr)
            pistes["emails"].append(e)
    finder = finder or LinkedinFinder(client=client)
    if c.get("linkedin_auto") and finder.available() and not is_unknown_company(offer.company):
        pistes["linkedin"] = finder.profiles(offer)
    offer.contact_info = dict(offer.contact_info or {}) | {"pistes": pistes}
    log.info("Pistes de contact pour l'offre %s : %d email(s), %d profil(s) LinkedIn", offer.id,
             len(pistes["emails"]), len(pistes["linkedin"]))
    return pistes


def purge_old_profiles(db: Session, days: int) -> int:
    """Profils LinkedIn et emails Monid des offres abandonnées (rejetées, refus) : effacés après `days` jours."""
    n = 0
    limit = utcnow() - timedelta(days=days)
    for o in db.scalars(select(Offer).where(Offer.status.in_(CLOSED), Offer.updated_at < limit)).all():
        p = (o.contact_info or {}).get("pistes") or {}
        has_li = bool(p.get("linkedin"))
        emails = list(p.get("emails") or [])
        kept = [dict(e) for e in emails if not (isinstance(e, dict) and e.get("nature") == NATURE_MONID)]
        if has_li or len(kept) != len(emails):
            o.contact_info = dict(o.contact_info) | {"pistes": dict(p) | {"linkedin": [], "emails": kept}}
            n += 1
    return n


def purge_unused_work_emails(db: Session, days: int) -> int:
    """Emails Monid de plus de `days` jours qui ne sont pas utilisés pour postuler : retirés des pistes."""
    n = 0
    limit = utcnow() - timedelta(days=days)
    for o in db.scalars(select(Offer).where(Offer.contact_info.is_not(None))).all():
        p = (o.contact_info or {}).get("pistes") or {}
        emails = p.get("emails") or []
        if not emails:
            continue
        used = (o.contact_email or "").strip().lower()
        kept = []
        for e in emails:
            if isinstance(e, dict) and e.get("nature") == NATURE_MONID:
                addr = (e.get("email") or "").strip().lower()
                dt = _parse_iso(e.get("trouve_le"))
                if addr != used and dt is not None and dt < limit:
                    continue
            kept.append(dict(e) if isinstance(e, dict) else e)
        if len(kept) != len(emails):
            # la personne redevient cherchable : plus de « email trouvé » sans adresse
            gone = {e.get("page") for e in emails if e not in kept}
            li = [{k: v for k, v in x.items() if k not in ("email_etat", "email_le")} if x.get("url") in gone else x
                  for x in p.get("linkedin") or []]
            o.contact_info = dict(o.contact_info) | {"pistes": dict(p) | {"emails": kept, "linkedin": li}}
            n += 1
    return n


def run_contacts(db: Session, llm=None, get: Optional[Callable] = None, client: Optional[httpx.Client] = None) -> int:
    c = config()
    if not c.get("actif"):
        return 0
    from app.agents.spontaneous import SOURCE
    todo = [o for o in db.scalars(select(Offer).where(Offer.status.in_(STATUSES), Offer.source != SOURCE)
                                  .order_by(Offer.id.desc())).all()
            if not (o.contact_info or {}).get("pistes")][: int(c.get("max_par_passage", 5))]
    if todo and llm is None:
        try:
            from app.llm import LLMClient, configured
            llm = LLMClient(model=get_settings().llm_model_scorer) if configured() else None
        except Exception:  # noqa: BLE001
            llm = None
    finder = LinkedinFinder(client=client)
    for o in todo:
        db.refresh(o)
        search_offer(db, o, llm, get, client, c, finder=finder)
        db.commit()
    days = int(c.get("conservation_jours", 30))
    purged = purge_old_profiles(db, days) + purge_unused_work_emails(db, days)
    db.commit()
    return len(todo) + purged
