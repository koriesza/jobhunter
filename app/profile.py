"""Chargement du profil maître + version condensée envoyée aux LLM."""
from __future__ import annotations

from functools import lru_cache

from app.config import load_profil_raw
from app.schemas import MasterProfile


@lru_cache
def get_profile() -> MasterProfile:
    return MasterProfile.model_validate(load_profil_raw())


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
