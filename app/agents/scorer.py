"""Agent 2 — Analyste & Scorer.

Pipeline pour une offre :
  1. Filtres durs en Python (gratuits, déterministes) : titre exclu, entreprise exclue,
     contrat refusé, salaire max < minimum, localisation hors zone sans télétravail.
  2. Appel LLM -> ScoringResult (6 sous-notes 0-10, mots-clés ATS, red flags, infos extraites).
  3. Validation métier (preuves du profil réelles, mots-clés réellement présents dans l'offre).
  4. Score final calculé EN PYTHON à partir des poids de criteres.yaml (+ règles de veto).
  5. Persistance : Score + statut SCORED ou REJECTED.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import geo, type_contrat
from app.config import get_settings, load_criteres
from app.llm import LLMClient
from app.models import Offer, OfferStatus, Score
from app.profile import get_profile, profile_for_prompt
from app.schemas import MasterProfile, ScoringResult

log = logging.getLogger(__name__)
PROMPT = (Path(__file__).resolve().parent.parent / "prompts" / "scorer_system.md").read_text(encoding="utf-8")
# Seules les mentions de télétravail TOTAL sauvent une offre hors zone (l'hybride à Paris reste à Paris)
FULL_REMOTE_WORDS = ("full remote", "full-remote", "fully remote", "100% remote", "100 % remote",
                     "100% teletravail", "100 % teletravail", "teletravail complet", "teletravail total",
                     "remote first", "remote-first", "entierement a distance")


# Lieu ou politique affichés en télétravail total : « France (À distance) » (LinkedIn), « Remote », « Télétravail »,
# « full_remote ». Un lieu marqué hybride ne compte pas (l'hybride à Paris reste à Paris).
REMOTE_LOCATION = re.compile(r"(?<![a-z])(a distance|remote|teletravail|telecommute)(?![a-z])")


def _remote_location(offer) -> bool:
    s = _norm(f"{offer.location or ''} {offer.remote_policy or ''}")
    return bool(REMOTE_LOCATION.search(s)) and "hybrid" not in s


def _norm(s: str | None) -> str:
    # Apostrophe typographique (« d’alternance ») : gardée comme séparateur, sinon les mots se collent
    # (« dalternance ») et un mot exclu n'est plus reconnu
    s = re.sub(r"[’‘ʼ`´]", "'", s or "")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s)


ZONE_TELETRAVAIL = geo.MOTS_TELETRAVAIL     # toujours dans la zone
ZONE_REFUS = "Localisation hors zone sans télétravail"


def verdict_zone(location: Optional[str], remote_policy: Optional[str], loc: dict,
                 strict: bool = False) -> tuple[bool, str]:
    """(dans la zone, explication). Zone déduite des villes de l'utilisateur, chacune avec SON rayon en km
    (localisation.rayons_km, sinon rayon_km) : distance à vol d'oiseau entre la commune de l'offre et chaque ville.
    Toujours dans la zone : le télétravail, les lieux ajoutés en plus (département entier ou commune) et, faute
    de point pour mesurer, un département ou une région qui touche la zone (l'IA tranche). geo.api.gouv.fr en
    panne et lieu inconnu du cache : dans la zone aussi (l'IA tranche plutôt que de perdre une offre)."""
    haystack = _norm(f"{location or ''} {remote_policy or ''}")

    def cite(z: str) -> bool:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(_norm(z))}(?![a-z0-9])", haystack))
    if any(cite(z) for z in ZONE_TELETRAVAIL):
        return True, "télétravail"
    villes = [v for v, _ in geo.villes_et_rayons(loc)]
    en_plus = [str(z) for z in loc.get("zones_acceptees") or [] if str(z).strip() and not geo.est_teletravail(str(z))]
    for z in (*villes, *en_plus):
        if cite(z):                                       # la ville elle-même : 0 km, sans appel à l'API
            return True, f"{z} : dans ta zone"
    try:
        zone = geo.zone_de(loc)
        lieux = geo.resolve_tous(location, prefer=zone.departements)
    except geo.GeoIndisponible as e:
        if strict:                                        # renotation : on réessaiera plus tard
            raise
        log.warning("Lieu « %s » non vérifié (%s) : l'IA tranche", location, e)
        return True, "lieu non vérifié (geo.api.gouv.fr ne répond pas), l'IA tranche"
    if not lieux:
        return False, f"{location} : lieu introuvable en France"
    refus = []
    for lieu in lieux:
        ok, pourquoi, _ = zone.contient(lieu)
        if ok:
            return True, pourquoi
        refus.append(pourquoi)
    return False, " ; ".join(refus)


def lieu_dans_zone(location: Optional[str], remote_policy: Optional[str], loc: dict) -> bool:
    return verdict_zone(location, remote_policy, loc)[0]


@dataclass
class ScoreOutcome:
    total: int
    accepted: bool
    hard_reason: Optional[str]
    result: Optional[ScoringResult]


class ScorerAgent:
    def __init__(
        self,
        llm: Optional[LLMClient] = None,
        criteres: Optional[dict[str, Any]] = None,
        profile: Optional[MasterProfile] = None,
    ):
        self.c = criteres or load_criteres()
        self.profile = profile or get_profile()
        self.llm = llm or LLMClient(model=get_settings().llm_model_scorer)
        self.threshold = int(self.c["scoring"]["seuil_acceptation"])
        self.complete_threshold = int(self.c["scoring"].get("seuil_a_completer", 50))
        self.weights: dict[str, int] = self.c["scoring"]["poids"]
        if sum(self.weights.values()) != 100:
            raise ValueError(f"Les poids de scoring doivent totaliser 100 (actuel : {sum(self.weights.values())})")

    # ───────────── 1. Filtres durs ─────────────

    def hard_filters(self, offer: Offer) -> Optional[str]:
        title = _norm(offer.title)
        for word in self.c.get("exclusions_titre", []):
            if re.search(rf"\b{re.escape(_norm(word))}\b", title):
                return f"Titre exclu (« {word} »)"

        if _norm(offer.company) in {_norm(x) for x in self.c.get("entreprises_exclues", [])}:
            return f"Entreprise exclue ({offer.company})"

        if self.contrat_refuse(offer.contract_type):
            return f"Contrat refusé ({offer.contract_type})"

        # Contrat dit seulement dans l'annonce (la source ne le donnait pas : extrait d'agrégateur, alerte…)
        detecte = type_contrat.detecter(f"{offer.contract_type or ''}\n{offer.description or ''}")
        if detecte and type_contrat.exclu(detecte[0], self.c):
            return f"Contrat refusé ({detecte[0]} d'après l'annonce : « {detecte[1]} »)"

        min_salary = self.c.get("salaire", {}).get("brut_annuel_min")
        if min_salary and offer.salary_max and offer.salary_max < min_salary:
            return f"Salaire max affiché {offer.salary_max} € < minimum {min_salary} €"

        loc = self.c.get("localisation", {})
        # VIE (Volontariat International en Entreprise) : à l'étranger par nature, filtrés par pays acceptés
        if offer.location and offer.source != "vie":
            full_remote = (any(w in _norm(offer.description) for w in FULL_REMOTE_WORDS)
                           or _remote_location(offer))
            remote_ok = loc.get("full_remote_accepte") and full_remote
            if not remote_ok:
                ok, pourquoi = verdict_zone(offer.location, offer.remote_policy, loc,
                                            strict=getattr(self, "zone_stricte", False))
                if not ok:
                    return f"{ZONE_REFUS} ({pourquoi})"
        return None

    def contrat_refuse(self, contrat: Optional[str]) -> bool:
        """« Alternance », « Contrat d'alternance », « Stage de fin d'études »… : un contrat refusé cité en mot entier.
        « Intern » (Lever) vaut « Stage » : la comparaison passe aussi par type_contrat.normaliser."""
        refuges = [_norm(x) for x in self.c.get("contrat", {}).get("refuses", []) if str(x).strip()]
        for val in (_norm(contrat), _norm(type_contrat.normaliser(contrat) or "")):
            if val and any(re.search(rf"(?<![a-z0-9]){re.escape(r)}(?![a-z0-9])", val) for r in refuges):
                return True
        return False

    # ───────────── 2. Appel LLM ─────────────

    def build_user_prompt(self, offer: Offer) -> str:
        crit = {k: self.c.get(k) for k in ("postes_cibles", "titres_proches", "localisation", "teletravail", "salaire", "contrat")}
        salary = (
            f"{offer.salary_min or '?'} – {offer.salary_max or '?'} € brut/an"
            if (offer.salary_min or offer.salary_max) else "non renseigné par la source"
        )
        distance = ""
        if offer.source == "vie":
            distance = ("Type : VIE (Volontariat International en Entreprise), à l'étranger par nature, dans un pays "
                        "que le candidat accepte : ne pénalise ni le pays, ni le contrat VIE, ni l'absence de "
                        "télétravail depuis la France.\n")
        elif offer.location:
            try:
                pourquoi = verdict_zone(offer.location, offer.remote_policy, self.c.get("localisation") or {})[1]
                distance = f"Distance (calculée par JobHunter) : {pourquoi}\n"
            except Exception:  # noqa: BLE001 — simple indication pour l'IA
                distance = ""
        return (
            "# CRITÈRES DU CANDIDAT\n"
            f"{yaml.safe_dump(crit, allow_unicode=True, sort_keys=False)}\n"
            "# PROFIL DU CANDIDAT\n"
            f"{profile_for_prompt(self.profile)}\n\n"
            "# OFFRE À ÉVALUER\n"
            f"Intitulé : {offer.title}\nEntreprise : {offer.company}\n"
            f"Lieu : {offer.location or 'non renseigné'}\nTélétravail (source) : {offer.remote_policy or 'non renseigné'}\n"
            f"{distance}"
            f"Contrat : {offer.contract_type or 'non renseigné'}\nSalaire (source) : {salary}\n\n"
            f"--- TEXTE DE L'OFFRE ---\n{offer.description[:12000]}\n--- FIN ---"
        )

    # ───────────── 3. Validation métier ─────────────

    def validator_for(self, offer: Offer):
        known_ids = set(self.profile.all_realisations())
        offer_text = _norm(f"{offer.title} {offer.description}")

        def validate(res: ScoringResult) -> list[str]:
            """Corrige les mots-clés en Python, sans jamais redemander la notation à l'IA : une preuve mal citée
            ou un terme absent de l'offre ne change pas les 6 notes. La présence dans le profil est ensuite
            revérifiée sur le texte du profil (score_offer), donc le doute ne fabrique rien."""
            missing_terms = []
            for kw in res.mots_cles_ats:
                # « r21, r22 » : plusieurs preuves citées -> la première qui existe
                if kw.preuve_profil and kw.preuve_profil.lower() in ("langues", "langue", "certifications", "certification"):
                    kw.preuve_profil = "competences"      # langues et certifications : rubrique du profil, comme les compétences
                if kw.preuve_profil and kw.preuve_profil not in known_ids and kw.preuve_profil != "competences":
                    ids = [x for x in re.split(r"[\s,;/]+", kw.preuve_profil) if x]
                    kw.preuve_profil = next((x for x in ids if x in known_ids or x == "competences"), None)
                if kw.present_dans_profil and not kw.preuve_profil:
                    # Preuve inventée (« contrat », « SAVOIR-ÊTRE ») ou oubliée : on cherche dans la liste de
                    # compétences ; si le texte du profil ne contient pas le terme, il redevient « absent ».
                    kw.preuve_profil = "competences"
                if not kw.present_dans_profil:
                    kw.preuve_profil = None
                if _norm(kw.terme) not in offer_text:
                    missing_terms.append(kw.terme)
            if missing_terms:
                # Mots-clés absents de l'offre (souvent des compétences du profil) : retirés, la notation reste
                log.info("Mots-clés absents de l'offre retirés : %s", missing_terms)
                res.mots_cles_ats = [k for k in res.mots_cles_ats if k.terme not in missing_terms]
            return []

        return validate

    # ───────────── 4. Score final ─────────────

    def compute_total(self, res: ScoringResult) -> int:
        total = sum(getattr(res, dim).note * self.weights[dim] / 10 for dim in ScoringResult.DIMENSIONS)
        # Vetos : un bon salaire ne rattrape pas un mauvais métier
        if res.adequation_poste.note <= 3:
            total = min(total, 50)
        if res.localisation_teletravail.note == 0:
            total = min(total, 40)
        critiques = [k for k in res.mots_cles_ats if k.importance == "critique"]
        if critiques and sum(not k.present_dans_profil for k in critiques) / len(critiques) > 0.5:
            total = min(total, 65)  # plus de la moitié des exigences critiques non prouvées
        return round(total)

    def post_filters(self, res: ScoringResult) -> Optional[str]:
        # Contrat lu dans l'annonce par l'IA (la source ne le donnait pas : extrait Jooble, alerte email…)
        if self.contrat_refuse(res.infos_extraites.contrat):
            return f"Contrat refusé ({res.infos_extraites.contrat})"
        min_salary = self.c.get("salaire", {}).get("brut_annuel_min")
        if min_salary and res.infos_extraites.salaire_max and res.infos_extraites.salaire_max < min_salary:
            return f"Salaire max détecté dans le texte ({res.infos_extraites.salaire_max} €) < minimum"
        return None

    def worth_completing(self, offer: Offer, res: ScoringResult, total: int) -> bool:
        """Offre d'alerte partielle (intitulé seul, sans l'annonce) sous le seuil, mais bien placée :
        la note ne reflète pas l'annonce, on la garde « à compléter » au lieu de la perdre dans les rejets."""
        from app.agents.dedup import is_partial
        return (is_partial(offer.description) and total >= self.complete_threshold
                and res.localisation_teletravail.note > 0 and res.adequation_poste.note > 3)

    # ───────────── 5. Orchestration ─────────────

    def score_offer(self, session: Session, offer: Offer) -> ScoreOutcome:
        if offer.status != OfferStatus.SCRAPED:
            raise ValueError(f"Offre {offer.id} au statut {offer.status.value}, attendu SCRAPED")

        reason = self.hard_filters(offer)
        if reason:
            _set_score(session, offer, Score(total=0, breakdown={}, ats_keywords=[], red_flags=[],
                                             hard_filter_reason=reason, model="filtre_dur"))
            offer.set_status(OfferStatus.REJECTED, reason)
            session.flush()
            log.info("Offre %s rejetée (filtre dur) : %s", offer.id, reason)
            return ScoreOutcome(0, False, reason, None)

        res = self.llm.complete_json(
            system=PROMPT,
            user=self.build_user_prompt(offer),
            schema=ScoringResult,
            validate=self.validator_for(offer),
            temperature=0.1,
        )
        # Preuve mécanique : un mot-clé n'est « présent dans le profil » que s'il y est écrit
        # (ou sa traduction directe, ou un équivalent, ou chaque partie / chaque mot comme compétence).
        # Évite qu'une extrapolation du LLM (ex. Superset -> SQL) finisse sur le CV.
        from app.ats import profile_corpus, profile_skills, proven_composite, proven_in_profile
        corpus = profile_corpus(self.profile)
        competences = profile_skills(self.profile)
        for k in res.mots_cles_ats:
            if k.present_dans_profil and not proven_in_profile(k.terme, corpus, competences):
                log.info("Mot-clé « %s » non prouvé par le texte du profil : retiré", k.terme)
                k.present_dans_profil, k.preuve_profil = False, None
            elif not k.present_dans_profil and proven_composite(k.terme, corpus, competences):
                # Compétence composée prouvée par le profil (« B2B SaaS » avec « B2B » et « SaaS ») :
                # le LLM l'avait marquée absente, la preuve mécanique la rétablit.
                k.present_dans_profil, k.preuve_profil = True, "competences"
        # Nettoyage : on retire les quelques mots-clés tolérés mais absents du texte
        offer_text = _norm(f"{offer.title} {offer.description}")
        res.mots_cles_ats = [k for k in res.mots_cles_ats if _norm(k.terme) in offer_text] or res.mots_cles_ats

        # Signaux détectés en Python (consignes cachées, arnaques) : ajoutés même si l'IA ne les a pas vus
        from app.safety import red_flags as text_red_flags
        known = " ".join(_norm(f) for f in res.red_flags)
        for flag in text_red_flags(f"{offer.title}\n{offer.description}"):
            key = _norm(flag.split(":")[0])
            if key not in known:
                res.red_flags.append(flag)

        total = self.compute_total(res)
        reason = self.post_filters(res)

        # Les infos extraites complètent l'offre si la source ne les donnait pas
        ie = res.infos_extraites
        offer.salary_min = offer.salary_min or ie.salaire_min
        offer.salary_max = offer.salary_max or ie.salaire_max
        offer.remote_policy = offer.remote_policy or (None if ie.teletravail == "non_precise" else ie.teletravail)
        offer.contract_type = offer.contract_type or ie.contrat
        if reason is None:
            # Contrat rempli après l'appel LLM (champ source ou lu par l'IA) : refusé = rejet comme un filtre dur
            n = type_contrat.normaliser(offer.contract_type)
            if self.contrat_refuse(offer.contract_type) or (n is not None and type_contrat.exclu(n, self.c)):
                reason = f"Contrat refusé ({offer.contract_type})"
        if not offer.deadline and ie.date_limite:
            from app.suivi import parse_deadline
            offer.deadline = parse_deadline(ie.date_limite)

        _set_score(session, offer, Score(
            total=total,
            breakdown={d: getattr(res, d).model_dump() for d in ScoringResult.DIMENSIONS}
                      | {"infos_extraites": ie.model_dump()},
            ats_keywords=[k.model_dump() for k in res.mots_cles_ats],
            red_flags=res.red_flags,
            hard_filter_reason=reason,
            summary=res.resume,
            model=self.llm.label,
        ))
        offer.set_status(OfferStatus.SCORED, f"score {total}")
        accepted = reason is None and total >= self.threshold
        if not accepted:
            note = reason or f"score {total} < seuil {self.threshold}"
            if reason is None and self.worth_completing(offer, res, total):
                note += f" {A_COMPLETER_TAG}"
            offer.set_status(OfferStatus.REJECTED, note)
        session.flush()
        log.info("Offre %s : %s/100 -> %s", offer.id, total, "OK" if accepted else "rejet")
        return ScoreOutcome(total, accepted, reason, res)


def _set_score(session: Session, offer: Offer, score: Score) -> None:
    """Remplace la note de l'offre. Une ancienne note peut être restée en base alors que l'offre est repassée
    « à noter » (offre remise en notation depuis une session périmée pendant qu'un autre thread la notait) :
    elle est effacée AVANT l'ajout de la nouvelle. Sinon SQLAlchemy insère la nouvelle d'abord, la contrainte
    UNIQUE(scores.offer_id) refuse, et l'offre est renotée pour rien à chaque relance."""
    with session.no_autoflush:
        old = session.scalar(select(Score).where(Score.offer_id == offer.id)) if offer.id is not None else None
    if old is not None:
        session.delete(old)
        session.flush()
        session.expire(offer, ["score"])
    offer.score = score


A_COMPLETER_TAG = "— à compléter (annonce partielle)"


def is_a_completer(offer: Offer) -> bool:
    """Rejetée par le Scorer sur un simple extrait d'alerte, en attente du texte complet de l'annonce."""
    if offer.status != OfferStatus.REJECTED or offer.application is not None:
        return False
    last = next((h for h in reversed(offer.history) if h.to_status == OfferStatus.REJECTED), None)
    return bool(last and A_COMPLETER_TAG in (last.note or ""))


def refilter_rejected(db, days: int = 30, strict: bool = False) -> list[int]:
    """Après un changement de criteres.yaml : les offres récentes écartées par un filtre dur qui le passent
    désormais repartent en notation ; celles dont la note atteint le nouveau seuil passent en rédaction.
    Jamais une offre que tu as rejetée toi-même, ni une offre avec une candidature."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select

    from app.models import Score

    import re as _re

    since = datetime.now(timezone.utc) - timedelta(days=days)
    offers = db.scalars(select(Offer).join(Score).where(
        Offer.status == OfferStatus.REJECTED, Offer.scraped_at >= since)).all()
    if not offers:
        return []
    agent = ScorerAgent.__new__(ScorerAgent)      # filtres durs seulement : pas besoin de client LLM
    agent.c = load_criteres()
    agent.zone_stricte = strict                   # strict : GeoIndisponible remonte à l'appelant
    threshold = int(agent.c["scoring"]["seuil_acceptation"])
    reopened = []
    for o in offers:
        last = next((h for h in reversed(o.history) if h.to_status == OfferStatus.REJECTED), None)
        if o.application is not None or last is None:
            continue
        if o.score.model == "filtre_dur" and last.note == (o.score.hard_filter_reason or "")[:500]:
            # 1. Écartée par un filtre sans IA qui passe désormais : notation complète
            if agent.hard_filters(o) is None:
                o.score = None
                o.set_status(OfferStatus.SCRAPED, "critères modifiés : nouvelle analyse", force=True)
                reopened.append(o.id)
        elif _re.match(r"score \d+ < seuil", last.note or "") and not o.score.hard_filter_reason \
                and o.score.total >= threshold:
            # 2. Note sous l'ancien seuil mais au-dessus du nouveau : rédaction de la candidature
            o.set_status(OfferStatus.SCORED, f"seuil abaissé à {threshold} : candidature à rédiger", force=True)
            reopened.append(o.id)
    db.flush()
    log.info("Filtres réappliqués : %d offres renotées sur %d écartées", len(reopened), len(offers))
    return reopened


HORS_RAYON = "Hors rayon (zone modifiée)"


def zone_signature(c: dict) -> str:
    """Ce qui définit la zone : villes et rayons, lieux en plus, télétravail."""
    import json as _json
    loc = c.get("localisation") or {}
    return _json.dumps({"villes": geo.villes_et_rayons(loc), "en_plus": loc.get("zones_acceptees") or [],
                        "remote": bool(loc.get("full_remote_accepte"))}, sort_keys=True, ensure_ascii=False)


def reappliquer_zone(db) -> list[int]:
    """Zone changée (villes, rayons) : renotation dans les deux sens.
    1. Offres écartées sans IA ces 30 derniers jours qui passent désormais : renotées (refilter_rejected).
    2. Offres notées ou avec brouillon prêt, sans candidature, désormais hors zone : rejetées (« Hors rayon »).
    3. Offres rejetées par l'étape 2 qui repassent dans la zone : reprises telles quelles, sans nouvel appel à l'IA.
    Jamais une offre approuvée, envoyée, ajoutée ou rejetée par toi-même. Renvoie les offres à repasser dans le
    pipeline. Lève GeoIndisponible si un lieu ne peut pas être vérifié (on réessaie plus tard)."""
    from sqlalchemy import select

    reprises = refilter_rejected(db, strict=True)
    agent = ScorerAgent.__new__(ScorerAgent)
    agent.c = load_criteres()
    agent.zone_stricte = True
    rejetees = 0
    for o in db.scalars(select(Offer).where(Offer.status.in_([OfferStatus.SCORED, OfferStatus.DRAFT_READY]))).all():
        if o.application is not None or o.source == "manual":      # ajoutée par toi : ton choix prime
            continue
        raison = agent.hard_filters(o)
        if raison and raison.startswith(ZONE_REFUS):
            o.set_status(OfferStatus.REJECTED, f"{HORS_RAYON} : {raison}"[:500], force=True)
            rejetees += 1
    for o in db.scalars(select(Offer).where(Offer.status == OfferStatus.REJECTED)).all():
        last = next((h for h in reversed(o.history) if h.to_status == OfferStatus.REJECTED), None)
        if o.application is not None or last is None or not (last.note or "").startswith(HORS_RAYON):
            continue
        if agent.hard_filters(o) is None:
            o.set_status(OfferStatus.SCORED, "zone modifiée : offre reprise", force=True)
            reprises.append(o.id)
    db.flush()
    log.info("Zone réappliquée : %d offres reprises, %d rejetées hors rayon", len(reprises), rejetees)
    return reprises


def reappliquer_zone_si_changee(db) -> list[int]:
    """Une fois par changement de zone (et une fois à la mise à jour vers la 2.6). La signature n'est enregistrée
    qu'après un passage complet : si geo.api.gouv.fr est en panne, on recommence au prochain appel."""
    path = get_settings().data_dir / "zone_signature.txt"
    sig = zone_signature(load_criteres() or {})
    try:
        if path.read_text(encoding="utf-8") == sig:
            return []
    except OSError:
        pass
    try:
        ids = reappliquer_zone(db)
    except geo.GeoIndisponible as e:
        log.warning("Renotation selon la zone remise à plus tard : %s", e)
        db.rollback()
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sig, encoding="utf-8")
    return ids


def explain(score, weights: Optional[dict] = None) -> Optional[dict]:
    """Comment la note se calcule, pour la fiche : points de chaque critère (note × poids), plafonds appliqués
    et mots-clés critiques manquants. Même calcul que ScorerAgent.compute_total, à partir de ce qui est en base."""
    if score is None or not isinstance(score.breakdown, dict):
        return None
    if weights is None:
        weights = ((load_criteres() or {}).get("scoring") or {}).get("poids") or {}
    b = score.breakdown
    if not all(isinstance(b.get(d), dict) and b[d].get("note") is not None for d in ScoringResult.DIMENSIONS):
        return None          # candidature spontanée ou ancienne fiche : pas de calcul par critère
    parts = [{"dim": d, "note": b[d]["note"], "poids": weights.get(d, 0),
              "points": round(b[d]["note"] * weights.get(d, 0) / 10, 1)} for d in ScoringResult.DIMENSIONS]
    raw = sum(p["points"] for p in parts)
    caps = []
    if b["adequation_poste"]["note"] <= 3:
        caps.append((50, "le métier ne correspond pas (adéquation du poste ≤ 3/10)"))
    if b["localisation_teletravail"]["note"] == 0:
        caps.append((40, "lieu ou télétravail impossible"))
    crit = [k for k in (score.ats_keywords or []) if k.get("importance") == "critique"]
    missing = [k["terme"] for k in crit if not k.get("present_dans_profil")]
    if crit and len(missing) / len(crit) > 0.5:
        caps.append((65, f"plus de la moitié des exigences critiques ne sont pas prouvées par ton profil ({len(missing)}/{len(crit)})"))
    applied = [c for c in caps if c[0] < raw]
    final = min([raw] + [c[0] for c in applied])
    best = sorted(parts, key=lambda p: -p["note"])
    return {"parts": parts, "brut": round(raw), "plafonds": [{"max": m, "raison": r} for m, r in applied],
            "calcule": round(final), "en_base": score.total, "forts": [p["dim"] for p in best if p["note"] >= 8][:3],
            "faibles": [p["dim"] for p in best[::-1] if p["note"] <= 5][:3], "critiques_manquants": missing}
