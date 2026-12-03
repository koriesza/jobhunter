"""Chargement du profil maître + version condensée envoyée aux LLM."""
from __future__ import annotations

import re

from app.config import get_settings, load_profil_raw
from app.schemas import MasterProfile


_cache: dict = {"stamp": None, "value": None}


def _profil_stamp():
    cfg = get_settings().config_dir
    out = []
    for name in ("profil_maitre.json", "profil_maitre.example.json"):
        try:
            st = (cfg / name).stat()
            out.append((name, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((name, None, None))
    return (str(cfg), tuple(out))


def get_profile() -> MasterProfile:
    """Relu dès que profil_maitre.json change (onglet Réglages) : aucun redémarrage."""
    stamp = _profil_stamp()
    if _cache["value"] is None or stamp != _cache["stamp"]:
        _cache["value"], _cache["stamp"] = MasterProfile.model_validate(load_profil_raw()), stamp
    return _cache["value"]


def _clear() -> None:
    _cache["value"] = None


get_profile.cache_clear = _clear  # type: ignore[attr-defined]


PERSONAL_RE = re.compile(r"projets? perso|personal projects?|side projects?|auto-?entrepreneur perso", re.I)


def current_employer(p: MasterProfile) -> str:
    """« Entreprise actuelle ou dernière entreprise » d'un formulaire : l'expérience en cours, sinon la plus
    récente, sans les projets personnels (« Projets personnels » n'est pas une entreprise)."""
    pros = [e for e in p.experiences if e.entreprise and not PERSONAL_RE.search(e.entreprise)]
    if not pros:
        return ""
    return max(pros, key=lambda e: (e.fin is None, e.fin or "", e.debut or "")).entreprise


def profile_for_prompt(p: MasterProfile) -> str:
    """Texte compact (≈ 2× moins de tokens que le JSON brut), avec les ids visibles."""
    lines = [f"TITRE : {p.titre}", f"RÉSUMÉ : {p.resume}", "", "EXPÉRIENCES :"]
    for e in p.experiences:
        lines.append(f"[{e.id}]{' (facultative)' if e.facultative else ''} {e.poste} — {e.entreprise} ({e.lieu}) {e.debut} → {e.fin or 'aujourd’hui'}")
        if e.contexte:
            lines.append(f"   contexte : {e.contexte}")
        for r in e.realisations:
            tags = f"  #{' #'.join(r.tags)}" if r.tags else ""
            lines.append(f"   ({r.id}) {r.texte}{tags}")
    lines.append("")
    lines.append("COMPÉTENCES : " + ", ".join(p.competences.hard))
    lines.append("OUTILS : " + ", ".join(p.competences.outils))
    lines.append("SAVOIR-ÊTRE : " + ", ".join(p.competences.soft))
    if p.formations:
        lines.append("FORMATION : " + " ; ".join(f"{f.diplome}, {f.etablissement} ({f.annee})" for f in p.formations))
    if p.langues:
        lines.append("LANGUES : " + ", ".join(f"{l.langue} {l.niveau}" for l in p.langues))
    if p.certifications:
        lines.append("CERTIFICATIONS : " + ", ".join(p.certifications))
    return "\n".join(lines)


def age(date_naissance: str, today=None):
    """Âge en années révolues à partir de « AAAA-MM-JJ » (None si la date est absente ou illisible)."""
    from datetime import date
    try:
        y, m, d = (int(x) for x in (date_naissance or "").split("-")[:3])
        born = date(y, m, d)
    except (TypeError, ValueError):
        return None
    t = today or date.today()
    years = t.year - born.year - ((t.month, t.day) < (born.month, born.day))
    return years if 14 <= years <= 100 else None


def cv_manquants(p: dict) -> list[tuple[str, str]]:
    """Ce qui manque au profil pour faire un CV complet : [(quoi, où le remplir)].
    Où : 'identite' (assistant, étape Profil), 'parcours' (import du CV) ou 'reglages' (Mon profil)."""
    p = p or {}
    ident = p.get("identite") or {}
    out: list[tuple[str, str]] = []
    for k, lib in (("prenom", "Prénom"), ("nom", "Nom"), ("email", "Email"), ("telephone", "Téléphone"), ("ville", "Ville")):
        if not str(ident.get(k) or "").strip():
            out.append((lib, "identite"))
    if not str(p.get("titre") or "").strip():
        out.append(("Titre du CV (le métier que tu vises)", "identite"))
    exps = p.get("experiences") or []
    if not exps:
        out.append(("Au moins une expérience (stage, emploi, alternance, projet)", "parcours"))
    elif not all(e.get("realisations") for e in exps):
        out.append(("Des réalisations pour chaque expérience", "reglages"))
    if not p.get("formations"):
        out.append(("Ta formation (diplômes, écoles, années)", "parcours"))
    comp = p.get("competences") or {}
    if not (comp.get("hard") or comp.get("outils")):
        out.append(("Tes compétences et outils", "parcours"))
    if not p.get("langues"):
        out.append(("Tes langues et leur niveau", "identite"))
    if not str(p.get("resume") or "").strip() and exps:
        out.append(("Un résumé de 2 ou 3 phrases", "reglages"))
    return out
