"""Email du décideur pour les candidatures spontanées, avec les garanties demandées par la CNIL.

La CNIL (fiches du 16 octobre 2026 sur la « reconstitution d'adresses électroniques professionnelles »)
admet de déduire une adresse prenom.nom@entreprise.fr sur la base de l'intérêt légitime, au cas par cas,
avec des garanties. Celles appliquées ici, dans le code :

  1. Présence en ligne : la personne doit être NOMMÉE sur le site de la structure (page équipe, mentions
     légales…). Un dirigeant présent seulement dans le registre n'est jamais contacté ainsi.
  2. Format prouvé : une adresse n'est déduite que si une autre adresse nominative PUBLIÉE sur le même site
     prouve le format (prenom.nom, p.nom…) et qu'un seul format est observé. Sinon : adresse générique.
     Un site sans aucune adresse publiée (formulaire de contact seulement) n'est donc jamais concerné.
  3. Domaine qui reçoit du courrier (enregistrement MX vérifié). Aucun « sondage » SMTP des adresses.
  4. Opposition : registre Sirene (opposition à l'usage commercial des données) et « stop » reçus
     (data/oppositions.json) ; une personne ou une adresse opposée n'est plus jamais utilisée.
  5. Transparence : l'email dit où le nom a été trouvé et qu'un simple « stop » suffit (ajouté par le Rédacteur).
  6. Conservation : une adresse déduite non utilisée est effacée après `conservation_jours` (30 par défaut).
  7. Prudence d'envoi : `max_par_jour` adresses déduites par jour, et arrêt si trop de rebonds.

Une adresse nominative PUBLIÉE par la structure elle-même (ex. « Contact : marie.durand@kerlab.fr ») est
utilisée directement : la personne l'a rendue publique pour être contactée.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings, load_criteres

log = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {"actif": False, "max_par_jour": 3, "taux_rebond_max": 0.05, "conservation_jours": 30,
                            "effectif_max": 249}
# Formats d'adresse reconnus. p = prénom, n = nom, i = initiale du prénom, j = initiale du nom
FORMATS = {"prenom.nom": "{p}.{n}", "prenomnom": "{p}{n}", "p.nom": "{i}.{n}", "pnom": "{i}{n}", "prenom": "{p}",
           "prenom-nom": "{p}-{n}", "prenom_nom": "{p}_{n}", "nom.prenom": "{n}.{p}", "nom": "{n}", "nomp": "{n}{i}",
           "prenom.n": "{p}.{j}", "prenomn": "{p}{j}"}
ROLE_ORDER = [r"pr[ée]sident", r"g[ée]rant", r"directeur g[ée]n[ée]ral|directrice g[ée]n[ée]rale",
              r"fondat|co-?fondat|founder|ceo", r"publication", r"."]
PUBLICATION_RE = re.compile(
    r"(?i:directeur|directrice|directeur\W?rice|responsable)\s+(?i:de)\s+(?i:la\s+)?(?i:publication)\s*"
    r"(?:[:\-–]|(?i:est))?\s*(?:(?:M\.|Mme|Mr|Monsieur|Madame)\s+)?"
    r"((?!(?:Mme|Mr|Monsieur|Madame)\b)[A-ZÀ-Ý][a-zà-ÿ']+(?:-[A-ZÀ-Ý][a-zà-ÿ']+)?(?:[ \t]+[A-ZÀ-Ý][A-Za-zà-ÿ'-]+){1,2})")
NAME_RE = re.compile(r"\b([A-ZÀ-Ý][a-zà-ÿ]+(?:-[A-ZÀ-Ý][a-zà-ÿ]+)?)[ \t]+([A-ZÀ-Ý][A-Za-zà-ÿ'-]+(?:[ \t]+[A-ZÀ-Ý][A-Za-zà-ÿ'-]+)?)\b")


def config() -> dict[str, Any]:
    return DEFAULTS | (((load_criteres() or {}).get("spontanees") or {}).get("decideurs") or {})


def _ascii(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def _token(s: str, keep_hyphen: bool = True) -> str:
    s = _ascii(s).replace("'", "")
    s = re.sub(r"\s+", "", s) if keep_hyphen else re.sub(r"[\s-]+", "", s)
    return re.sub(r"[^a-z0-9-]", "", s)


@dataclass
class Personne:
    prenom: str
    nom: str
    role: str
    preuve_url: str          # page du site de la structure où la personne est nommée

    @property
    def complet(self) -> str:
        return f"{self.prenom} {self.nom}"


@dataclass
class Contact:
    email: str
    nature: str              # "publiee" (adresse nominative publiée par la structure) | "deduite"
    nom: str
    role: str
    preuve_url: str          # où la personne est nommée
    format: Optional[str] = None
    preuve_format: Optional[str] = None   # adresse publiée qui prouve le format (« deduite » seulement)
    trouve_le: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def local_parts(p: str, n: str) -> dict[str, set[str]]:
    """Format -> parties locales possibles pour cette personne (prénoms composés avec ou sans tiret)."""
    out: dict[str, set[str]] = {}
    for keep in (True, False):
        pp, nn = _token(p, keep), _token(n, keep)
        if not pp or not nn:
            continue
        vals = {"p": pp, "n": nn, "i": pp[0], "j": nn[0]}
        for name, fmt in FORMATS.items():
            out.setdefault(name, set()).add(fmt.format(**vals))
    return out


def formats_of(local: str, p: str, n: str) -> set[str]:
    local = local.lower()
    return {name for name, locs in local_parts(p, n).items() if local in locs}


def build(fmt: str, p: str, n: str) -> str:
    vals = {"p": _token(p), "n": _token(n, keep_hyphen=False), "i": _token(p)[:1], "j": _token(n)[:1]}
    return FORMATS[fmt].format(**vals)


# ───────────────────────── Oppositions (« stop ») ─────────────────────────

class OppositionsIllisibles(RuntimeError):
    """La liste d'opposition RGPD existe mais aucun exemplaire n'est lisible."""


_opp_lock = threading.RLock()


def _opp_path():
    return get_settings().data_dir / "oppositions.json"


def _opp_secours():
    return _opp_path().with_suffix(".bak.json")


def _lire_opp(path: Path) -> tuple[str, Optional[dict[str, list[str]]], str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "absent", None, ""
    except (OSError, ValueError) as e:
        return "illisible", None, str(e)
    if not isinstance(data, dict):
        return "illisible", None, "objet JSON attendu"
    adresses, personnes = data.get("adresses"), data.get("personnes")
    if (adresses is not None and not isinstance(adresses, list)) or (
        personnes is not None and not isinstance(personnes, list)
    ):
        return "illisible", None, "listes adresses/personnes invalides"
    return "ok", {"adresses": list(adresses or []), "personnes": list(personnes or [])}, ""


def _ecrire_opp(path: Path, data: dict[str, list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".oppositions_", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def load_oppositions() -> dict[str, list[str]]:
    with _opp_lock:
        main, bak = _opp_path(), _opp_secours()
        st_main, data_main, err_main = _lire_opp(main)
        if st_main == "ok":
            return data_main  # type: ignore[return-value]
        st_bak, data_bak, err_bak = _lire_opp(bak)
        if st_bak == "ok":
            if st_main == "illisible":
                log.error("Liste d'opposition %s illisible (%s) : lecture de la copie de secours %s", main, err_main, bak)
            else:
                log.warning("Liste d'opposition %s absente : lecture de la copie de secours %s", main, bak)
            return data_bak  # type: ignore[return-value]
        if st_main == "absent" and st_bak == "absent":
            return {"adresses": [], "personnes": []}
        cible = main if st_main == "illisible" else bak
        raison = err_main if st_main == "illisible" else err_bak
        raise OppositionsIllisibles(f"Liste d'opposition illisible ({cible}) : {raison}")


def person_key(domain: str, prenom: str, nom: str) -> str:
    return f"{domain.lower()}|{_token(prenom, False)}|{_token(nom, False)}"


def record_opposition(address: str, domain: str = "", prenom: str = "", nom: str = "") -> None:
    with _opp_lock:
        data = load_oppositions()
        if address and address.lower() not in data["adresses"]:
            data["adresses"].append(address.lower())
        if domain and nom:
            k = person_key(domain, prenom, nom)
            if k not in data["personnes"]:
                data["personnes"].append(k)
        main, bak = _opp_path(), _opp_secours()
        _ecrire_opp(main, data)
        try:
            _ecrire_opp(bak, data)
        except OSError as e:
            log.warning("Copie de secours %s non écrite : %s", bak, e)


def is_opposed(address: str = "", domain: str = "", prenom: str = "", nom: str = "",
               opp: Optional[dict[str, list[str]]] = None) -> bool:
    if opp is None:
        try:
            opp = load_oppositions()
        except OppositionsIllisibles as e:
            log.error("%s : blocage préventif", e)
            return True
    if address and address.lower() in opp["adresses"]:
        return True
    return bool(domain and nom and person_key(domain, prenom, nom) in opp["personnes"])


STOP_RE = re.compile(r"^\W*stop\b|\bne (?:plus|pas) (?:me |nous )?(?:re)?contacter\b|\bne plus (?:m'|nous )?ecrire\b"
                     r"|desinscri|unsubscribe|\bremove me\b|retirez (?:mon|notre) adresse|supprimez (?:mon|notre) adresse")


def is_stop(subject: str, body: str) -> bool:
    """Réponse « stop » : seulement le début du message écrit (pas la citation de ton email en dessous)."""
    head = _ascii(body or "").split("\n>")[0][:400]
    return bool(STOP_RE.search(head) or re.fullmatch(r"\W*(re\s*:\s*)?stop\W*", _ascii(subject or "")))


# ───────────────────────── Recherche ─────────────────────────

def _priority(role: str) -> int:
    for i, pat in enumerate(ROLE_ORDER):
        if re.search(pat, role or "", re.I):
            return i
    return len(ROLE_ORDER)


def named_on_site(site, prenom: str, nom: str) -> Optional[str]:
    """Page du site où « Prénom Nom » (ou « Nom Prénom ») apparaît, sinon None."""
    p, n = _ascii(prenom), _ascii(nom)
    if not p or len(n) < 2:
        return None
    pats = [re.compile(rf"\b{re.escape(p)}\s+{re.escape(n)}\b"), re.compile(rf"\b{re.escape(n)}\s+{re.escape(p)}\b")]
    for url, text in site.pages.items():
        t = _ascii(text)
        if any(x.search(t) for x in pats):
            return url
    return None


def people_on_site(site, dirigeants: Iterable = ()) -> list[Personne]:
    """Personnes nommées sur le site : dirigeants du registre retrouvés sur une page, et directeur de la
    publication des mentions légales."""
    out: list[Personne] = []
    for d in dirigeants or []:
        if url := named_on_site(site, d.prenom, d.nom):
            out.append(Personne(d.prenom, d.nom, d.qualite, url))
    for url, text in site.pages.items():
        for m in PUBLICATION_RE.finditer(text):
            parts = m.group(1).split()
            if len(parts) >= 2:
                out.append(Personne(parts[0], " ".join(parts[1:]), "Directeur de la publication", url))
    seen, uniq = set(), []
    for x in sorted(out, key=lambda x: _priority(x.role)):
        k = (_token(x.prenom, False), _token(x.nom, False))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq


def nominative_published(site) -> dict[str, str]:
    """Adresses nominatives publiées sur le site, sur son propre domaine : adresse -> page."""
    from app.agents.spontaneous import EXCLUDED_LOCALS, GENERIC_LOCALS, root_domain
    out = {}
    for addr, page in site.emails.items():
        local, _, dom = addr.partition("@")
        if root_domain(dom) != site.domain or EXCLUDED_LOCALS.search(local):
            continue
        if re.sub(r"[\d._-]+$", "", local) in GENERIC_LOCALS:
            continue
        out[addr] = page
    return out


def _names_near(site, addr: str) -> list[tuple[str, str]]:
    """Noms écrits juste à côté d'une adresse publiée (« Marie Durand – marie.durand@… »)."""
    out = []
    for text in site.pages.values():
        i = text.lower().find(addr)
        if i < 0:
            continue
        window = text[max(0, i - 160): i + len(addr) + 80]
        out += NAME_RE.findall(window)
    return out


def proven_format(site, people: list[Personne]) -> tuple[Optional[str], Optional[str]]:
    """(format, adresse qui le prouve) si les adresses publiées montrent UN seul format ; sinon (None, None)."""
    seen: dict[str, str] = {}
    for addr in nominative_published(site):
        local = addr.split("@")[0]
        names = [(x.prenom, x.nom) for x in people] + _names_near(site, addr)
        fmts: set[str] = set()
        for p, n in names:
            fmts |= formats_of(local, p, n)
        # « prenom » seul est ambigu si un format plus précis colle aussi
        if len(fmts) > 1:
            fmts.discard("prenom")
            fmts.discard("nom")
        for f in fmts:
            seen.setdefault(f, addr)
    if len(seen) == 1:
        return next(iter(seen.items()))
    if len(seen) > 1:
        log.info("Décideur : plusieurs formats d'adresse sur %s (%s), aucune adresse déduite", site.domain, sorted(seen))
    return None, None


def has_mx(domain: str, get: Optional[Callable[[str], dict]] = None) -> bool:
    """Le domaine reçoit-il du courrier ? (DNS MX via DNS-over-HTTPS, sans rien envoyer à la structure)."""
    try:
        if get is None:
            import httpx
            r = httpx.get("https://cloudflare-dns.com/dns-query", params={"name": domain, "type": "MX"},
                          headers={"accept": "application/dns-json"}, timeout=10)
            r.raise_for_status()
            data = r.json()
        else:
            data = get(domain)
        return any(a.get("type") == 15 for a in data.get("Answer") or [])
    except Exception as e:  # noqa: BLE001 — doute = on s'abstient
        log.info("Décideur : MX de %s non vérifiable (%s)", domain, e)
        return False


def find_contact(site, dirigeants: Iterable = (), opposition_registre: bool = False,
                 mx: Optional[Callable[[str], bool]] = None, now: Optional[datetime] = None) -> Optional[Contact]:
    """Meilleur contact nominatif pour cette structure, ou None (on garde alors l'adresse générique)."""
    try:
        opp = load_oppositions()
    except OppositionsIllisibles as e:
        log.error("%s : aucun contact nominatif retenu", e)
        return None
    people = [x for x in people_on_site(site, [] if opposition_registre else dirigeants)
              if not is_opposed(domain=site.domain, prenom=x.prenom, nom=x.nom, opp=opp)]
    if not people:
        return None
    when = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    published = nominative_published(site)
    # 1. adresse nominative publiée par la structure pour cette personne
    for x in people:
        for addr in published:
            if formats_of(addr.split("@")[0], x.prenom, x.nom) and not is_opposed(addr, opp=opp):
                return Contact(addr, "publiee", x.complet, x.role, x.preuve_url, trouve_le=when)
    # 2. adresse déduite, seulement avec un format prouvé et un domaine qui reçoit du courrier
    fmt, proof = proven_format(site, people)
    if not fmt or not (mx or has_mx)(site.domain):
        return None
    x = people[0]
    addr = f"{build(fmt, x.prenom, x.nom)}@{proof.split('@')[1]}"
    if is_opposed(addr, opp=opp):
        return None
    return Contact(addr, "deduite", x.complet, x.role, x.preuve_url, fmt, proof, when)


# ───────────────────────── Limites d'envoi et conservation ─────────────────────────

def deduced_today(db: Session, now: Optional[datetime] = None) -> int:
    from app.agents.spontaneous import SOURCE
    from app.models import Offer
    from app.suivi import local_midnight
    rows = db.scalars(select(Offer.contact_info).where(Offer.source == SOURCE, Offer.scraped_at >= local_midnight(now))).all()
    return sum(1 for r in rows if (r or {}).get("nature") == "deduite")


def deduced_bounce_rate(db: Session, days: int = 30) -> tuple[int, int]:
    """(envoyés, rebonds) sur les adresses déduites des `days` derniers jours."""
    from app.models import Offer, SentEmail
    since = datetime.now(timezone.utc) - timedelta(days=days)
    deduced = {o.contact_email for o in db.scalars(select(Offer).where(Offer.contact_info.is_not(None))).all()
               if (o.contact_info or {}).get("nature") == "deduite" and o.contact_email}
    if not deduced:
        return 0, 0
    rows = db.scalars(select(SentEmail).where(SentEmail.to_addr.in_(deduced), SentEmail.sent_at >= since)).all()
    return len(rows), sum(1 for r in rows if r.bounced_at is not None)


def may_deduce(db: Session, c: Optional[dict] = None, now: Optional[datetime] = None) -> tuple[bool, str]:
    c = c or config()
    if deduced_today(db, now) >= int(c["max_par_jour"]):
        return False, f"plafond de {c['max_par_jour']} adresses déduites par jour atteint"
    sent, bounced = deduced_bounce_rate(db)
    if sent >= 5 and bounced / sent > float(c["taux_rebond_max"]):
        return False, f"trop de rebonds sur les adresses déduites ({bounced}/{sent}) : déduction suspendue"
    return True, ""


def purge_unused(db: Session, now: Optional[datetime] = None) -> int:
    """Adresses déduites jamais utilisées : effacées après `conservation_jours` (on garde la générique s'il y en a)."""
    from app.models import Offer, OfferStatus
    days = int(config()["conservation_jours"])
    now = now or datetime.now(timezone.utc)
    n = 0
    for o in db.scalars(select(Offer).where(Offer.contact_info.is_not(None))).all():
        info = dict(o.contact_info or {})
        if info.get("nature") != "deduite" or info.get("efface"):
            continue
        if o.status in (OfferStatus.APPLIED, OfferStatus.INTERVIEW, OfferStatus.EMPLOYER_REJECTED):
            continue
        try:
            found = datetime.fromisoformat(info.get("trouve_le") or "")
        except ValueError:
            found = now
        found = found if found.tzinfo else found.replace(tzinfo=timezone.utc)
        if now - found < timedelta(days=days):
            continue
        if o.contact_email == info.get("email"):
            o.contact_email = info.get("generique") or None
        o.contact_info = {"nature": "deduite", "efface": True, "efface_le": now.isoformat(timespec="seconds")}
        n += 1
    if n:
        db.flush()
        log.info("Décideurs : %d adresse(s) déduite(s) non utilisée(s) effacée(s)", n)
    return n


def transparency_line(info: Optional[dict], lang: str = "fr") -> str:
    """Phrase ajoutée à l'email quand l'adresse a été déduite (obligation de transparence)."""
    if not info or info.get("nature") != "deduite":
        return ""
    page = info.get("preuve_url") or "votre site"
    if lang == "en":
        return (f"PS: I found your name on {page} and inferred your work email address from it. "
                "If you would rather not be contacted, simply reply \"stop\" and I will not write again.")
    return (f"PS : j'ai trouvé votre nom sur {page} et en ai déduit votre adresse professionnelle. "
            "Si vous préférez ne pas être contacté(e), répondez simplement « stop » : je ne vous réécrirai pas.")
