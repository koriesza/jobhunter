"""Offres VIE (Volontariat International en Entreprise) de Mon Volontariat International, le site officiel de
Business France (mon-vie-via.businessfrance.fr, l'ancien Civiweb).

Il n'existe ni API publique documentée ni données ouvertes pour ces offres. La page de recherche du site charge
ses offres depuis l'API interne de Business France (adresse et clé publiées dans la configuration de la page,
envoyées par le navigateur de chaque visiteur dans l'en-tête X-API-KEY). JobHunter fait de même : il relit la
page à chaque passage pour connaître l'adresse et la clé du moment (rien n'est écrit en dur), puis demande les
offres une fois par jour, sans compte et sans rien envoyer d'autre. Choix de l'utilisateur, à ses risques : cette
API n'est ni publique ni documentée et peut changer sans prévenir ; la source est donc coupée par défaut.

Filtres : VIE seulement (pas les VIA de l'administration), pays acceptés (sourcing.vie.pays ; vide = tous),
intitulés proches de tes postes cibles. Les VIE échappent au filtre de zone (à l'étranger par nature).

Suivi après candidature (suivre_candidatures, chaque matin) : le site ne publie aucun refus ni entretien, même dans
ton onglet « Mes candidatures » ; il n'y affiche que « offre pourvue » ou « offre expirée ». JobHunter lit la même
chose sans compte, sur la fiche publique de l'offre : nombre de candidats, fin de diffusion, motif de désactivation.
Une offre pourvue, ou retirée avant la fin de sa diffusion, ferme la candidature (« Refus employeur ») ; une
offre dont la diffusion est finie depuis 30 jours sans nouvelles aussi. Une candidature en entretien n'est jamais
fermée : tu es seulement prévenu.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

import httpx

log = logging.getLogger(__name__)
SITE = "https://mon-vie-via.businessfrance.fr"
PAGE_RECHERCHE = f"{SITE}/offres/recherche"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JobHunter"
SOURCE = "vie"


class VieIndisponible(RuntimeError):
    pass


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def config_du_site(page_html: str) -> tuple[str, str]:
    """(adresse de l'API des offres, clé) lues dans la configuration publiée par la page de recherche."""
    def lire(nom: str) -> str:
        m = re.search(nom + r':"([^"]+)"', page_html or "")
        if not m:
            raise VieIndisponible(f"{nom} absent de la page de recherche : le site a changé")
        return m.group(1).encode().decode("unicode_escape")
    return lire("OFFRE_API_ENDPOINT").rstrip("/"), lire("API_KEY")


def _http_page(url: str) -> str:
    r = httpx.get(url, timeout=30, headers={"User-Agent": UA, "Accept": "text/html"})
    r.raise_for_status()
    return r.text


def _http_post(url: str, body: dict, key: str) -> dict:
    r = httpx.post(url, json=body, timeout=30, headers={
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json", "X-API-KEY": key,
        "Origin": SITE, "Referer": PAGE_RECHERCHE})
    r.raise_for_status()
    return r.json()


def pays_accepte(offre: dict, pays: list[str]) -> bool:
    """Pays en français ou en anglais (« Allemagne », « Germany ») ; liste vide = tous les pays."""
    if not pays:
        return True
    noms = {_norm(offre.get("countryName") or ""), _norm(offre.get("countryNameEn") or ""),
            _norm(offre.get("countryCode") or "")} - {""}
    return any(_norm(p) in noms for p in pays)


def est_vie(offre: dict) -> bool:
    t = _norm(f"{offre.get('missionType') or ''} {offre.get('missionTypeEn') or ''}")
    return "via" not in t.split() and ("vie" in t.split() or not t)


def _texte(html: Optional[str]) -> str:
    from app.agents.sourcer import html_to_text
    return html_to_text(html or "").strip()


def _vrai(v) -> bool:
    """L'API renvoie parfois les booléens en texte (« True », « False »)."""
    return v is True or str(v).strip().lower() in ("true", "1", "oui", "yes")


def _nom_propre(s: str) -> str:
    """« WATERMAEL-BOITSFORT » -> « Watermael-Boitsfort » ; un nom déjà en casse mixte est gardé."""
    s = (s or "").strip()
    return re.sub(r"[^\W\d_]+", lambda m: m.group(0).capitalize(), s.lower()) if s.isupper() else s


def _euros(v) -> str:
    try:
        return f"{round(float(str(v).replace(',', '.'))):,} €".replace(",", " ")
    except (TypeError, ValueError):
        return f"{v} €"


def vers_offre(o: dict) -> dict:
    """Offre de l'API -> champs d'une offre JobHunter (étiquette VIE : source « vie », contrat « VIE »)."""
    ville = _nom_propre(o.get("cityName") or o.get("cityNameEn") or o.get("cityAffectation") or "")
    pays = _nom_propre(o.get("countryName") or o.get("countryNameEn") or "")
    duree = o.get("missionDuration")
    teletravail = _vrai(o.get("teleworkingAvailable"))
    morceaux = [
        f"[VIE — Volontariat International en Entreprise, {pays or 'pays non précisé'}]",
        f"Durée : {duree} mois" if duree else "",
        f"Début : {str(o.get('missionStartDate'))[:10]}" if o.get("missionStartDate") else "",
        f"Indemnité mensuelle : {_euros(o.get('indemnite'))}" if o.get("indemnite") else "",
        "Télétravail possible" if teletravail else "",
        "", "--- MISSION ---", _texte(o.get("missionDescription")),
        "", "--- PROFIL ---", _texte(o.get("missionProfile")),
        "", "Conditions du VIE : avoir entre 18 et 28 ans et être ressortissant de l'Espace économique européen.",
    ]
    return dict(
        source=SOURCE, external_id=str(o.get("id")), url=f"{SITE}/offres/{o.get('id')}", apply_url=f"{SITE}/offres/{o.get('id')}",
        ats_type=None, title=(o.get("missionTitle") or "").strip()[:300],
        company=(o.get("organizationName") or "Entreprise non précisée").strip()[:200],
        location=", ".join(x for x in (ville, pays) if x)[:200] or None, contract_type="VIE",
        remote_policy="hybride" if teletravail else None, deadline=fin_diffusion(o),
        description="\n".join(m for m in morceaux if m is not None).strip(),
    )


def fin_diffusion(o: dict) -> Optional[datetime]:
    """Dernier jour de diffusion, à 23 h 59 (heure de Paris) : endBroadcastDate quand elle est renseignée (la
    recherche la donne, la fiche détaillée renvoie « 0001-01-01 »), sinon début + durée, comme le calcule le site."""
    from app.suivi import parse_deadline
    fin = str(o.get("endBroadcastDate") or "")
    if fin[:4].isdigit() and int(fin[:4]) > 1900:
        return parse_deadline(fin)
    try:
        debut = datetime.fromisoformat(str(o.get("startBroadcastDate"))[:10])
        duree = float(o.get("durationBroadcast"))
    except (TypeError, ValueError):
        return None
    if debut.year <= 1900 or duree <= 0:
        return None
    return parse_deadline((debut + timedelta(days=duree)).date().isoformat())


# ───────────────────────── Suivi des candidatures envoyées ─────────────────────────

ABSENCE_CONFIRMEE = timedelta(hours=20)    # une offre absente deux matins de suite est vraiment retirée
DELAI_APRES_DIFFUSION = timedelta(days=30)  # l'entreprise choisit souvent après la fin de la diffusion


class OffreAbsente(Exception):
    pass


def _http_get(url: str, key: str) -> dict:
    """Fiche publique d'une offre. Une offre retirée n'est plus servie : l'API répond 500 (constaté le 02/12/2026),
    parfois 404 ou une réponse vide."""
    r = httpx.get(url, timeout=30, headers={"User-Agent": UA, "Accept": "application/json", "X-API-KEY": key,
                                            "Origin": SITE, "Referer": PAGE_RECHERCHE})
    if r.status_code in (204, 404, 410, 500) or (r.status_code == 200 and not r.content.strip()):
        raise OffreAbsente(str(r.status_code))
    r.raise_for_status()
    return r.json()


def _entier(v) -> Optional[int]:
    try:
        return int(float(str(v).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def suivre_candidatures(db, page: Callable[[str], str] = _http_page,
                        post: Callable[[str, dict, str], dict] = _http_post,
                        get: Callable[[str, str], dict] = _http_get,
                        notify=None, now: Optional[datetime] = None) -> dict:
    """Un passage : relit la fiche publique de chaque offre VIE où tu as postulé (envoyée ou en entretien)."""
    from sqlalchemy import select

    from app.models import Offer, OfferStatus
    from app.notify import notify as default_notify, offer_link
    from app.suivi import _aware
    notify = notify or default_notify
    now = now or datetime.now(timezone.utc)
    rep = {"verifiees": 0, "fermees": 0, "signalees": 0}
    offres = db.scalars(select(Offer).where(
        Offer.source == SOURCE, Offer.status.in_([OfferStatus.APPLIED, OfferStatus.INTERVIEW]))).all()
    if not offres:
        return rep
    base, cle = config_du_site(page(PAGE_RECHERCHE))
    # L'API répond-elle ? Sinon une panne passerait pour des offres retirées.
    post(f"{base}/search", {"skip": 0, "limit": 1, "query": "", "sort": 0}, cle)
    for o in offres:
        db.refresh(o)
        if o.status not in (OfferStatus.APPLIED, OfferStatus.INTERVIEW):
            continue
        s = dict(o.suivi_vie or {})
        s["verifie_le"] = now.isoformat()
        raison = None
        try:
            d = get(f"{base}/details/{o.external_id}", cle)
        except OffreAbsente:
            d = None
        if d is not None:
            s.pop("absente_depuis", None)
            if _entier(d.get("candidateCounter")) is not None:
                s["candidats"] = _entier(d.get("candidateCounter"))
            o.deadline = fin_diffusion(d) or o.deadline
            if _entier(d.get("idMotifDesactivationOffre")) == 1:
                raison = "offre pourvue (indiqué par Business France)"
        fin = _aware(o.deadline)
        if d is None:
            depuis = datetime.fromisoformat(s.setdefault("absente_depuis", now.isoformat()))
            if now - depuis >= ABSENCE_CONFIRMEE and (fin is None or now < fin):
                raison = "offre retirée du site avant la fin de sa diffusion : sans doute pourvue"
        if raison is None and fin is not None and now >= fin + DELAI_APRES_DIFFUSION:
            raison = f"diffusion terminée le {fin.astimezone(_paris()).strftime('%d/%m/%Y')}, sans nouvelles depuis 30 jours"
        s["etat"] = raison or ("retirée du site" if d is None else "en ligne")
        o.suivi_vie = s
        rep["verifiees"] += 1
        msg: Optional[str] = None
        if raison is not None:
            if o.status == OfferStatus.APPLIED:
                o.set_status(OfferStatus.EMPLOYER_REJECTED, f"VIE : {raison}"[:500])
                rep["fermees"] += 1
                msg = (f"📪 VIE terminé : {o.title} — {o.company}\n{raison[0].upper() + raison[1:]}. Business France ne "
                       f"publie pas les refus : c'est une déduction. Si l'entreprise te répond quand même, remets la "
                       f"candidature en « Envoyée ». {offer_link(o.id)}")
            elif not s.get("signale"):
                o.suivi_vie = {**s, "signale": True}
                rep["signalees"] += 1
                msg = (f"📬 VIE en entretien : {o.title} — {o.company}\n{raison[0].upper() + raison[1:]}. Si ce n'est pas "
                       f"pour toi, l'entreprise devrait te le dire. {offer_link(o.id)}")
        db.commit()
        if msg:
            notify(msg, offer_id=o.id)
    log.info("Suivi VIE : %s", rep)
    return rep


def _paris():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Europe/Paris")


def from_vie(c: dict, page: Callable[[str], str] = _http_page,
             post: Callable[[str, dict, str], dict] = _http_post) -> Iterable[dict]:
    """Offres VIE du site officiel, filtrées par pays acceptés et par intitulé (postes cibles)."""
    from app.agents.sourcer import _cfg, _keep, _keywords
    cfg = _cfg(c, "vie")
    pays = [str(p) for p in cfg.get("pays") or [] if str(p).strip()]
    limite = int(cfg.get("max_offres") or c.get("sourcing", {}).get("max_offres_par_source", 50))
    base, cle = config_du_site(page(PAGE_RECHERCHE))
    vues: set[str] = set()
    rejets = {"pays": 0, "intitule": 0, "via": 0}
    for kw in _keywords(c, cfg) or [""]:
        data = post(f"{base}/search", {"skip": 0, "limit": min(limite, 100), "query": kw, "sort": 0}, cle)
        resultats = (data.get("result") or data.get("results") or []) if isinstance(data, dict) else data or []
        for o in resultats:
            oid = str(o.get("id") or "")
            if not oid or oid in vues:
                continue
            vues.add(oid)
            if not est_vie(o):
                rejets["via"] += 1
                continue
            if not pays_accepte(o, pays):
                rejets["pays"] += 1
                continue
            champs = vers_offre(o)
            if not _keep(champs["title"], c):
                rejets["intitule"] += 1
                continue
            yield champs
    log.info("VIE : %d offres lues, écartées : %s", len(vues), rejets)
