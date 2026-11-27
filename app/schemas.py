"""Schémas Pydantic : profil maître + sorties JSON attendues des LLM.

`extra="forbid"` partout : un champ inventé par le modèle = sortie invalide = nouvel essai.
"""
from __future__ import annotations

from typing import ClassVar, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ───────────────────────── Profil maître ─────────────────────────

class Identite(BaseModel):
    prenom: str
    nom: str
    email: str
    telephone: str = ""
    ville: str = ""
    linkedin: str = ""
    portfolio: str = ""


class Realisation(BaseModel):
    id: str
    texte: str
    tags: list[str] = []


class Experience(BaseModel):
    id: str
    poste: str
    entreprise: str
    lieu: str = ""
    debut: str
    fin: Optional[str] = None
    contexte: str = ""
    realisations: list[Realisation]
    competences: list[str] = []
    facultative: bool = False   # job étudiant, etc. : le Rédacteur peut l'omettre si elle n'apporte rien


class Formation(BaseModel):
    id: str
    diplome: str
    etablissement: str
    annee: str


class Competences(BaseModel):
    hard: list[str] = []
    outils: list[str] = []
    soft: list[str] = []


class Langue(BaseModel):
    langue: str
    niveau: str


class MasterProfile(BaseModel):
    identite: Identite
    titre: str
    resume: str
    experiences: list[Experience]
    formations: list[Formation] = []
    competences: Competences = Competences()
    langues: list[Langue] = []
    certifications: list[str] = []
    preferences_redaction: dict = {}

    # Index pratiques pour les garde-fous
    def experience(self, exp_id: str) -> Optional[Experience]:
        return next((e for e in self.experiences if e.id == exp_id), None)

    def all_realisations(self) -> dict[str, tuple[Experience, Realisation]]:
        return {r.id: (e, r) for e in self.experiences for r in e.realisations}

    def all_skills(self) -> list[str]:
        skills = [*self.competences.hard, *self.competences.outils, *self.competences.soft]
        for e in self.experiences:
            skills += e.competences
            for r in e.realisations:
                skills += r.tags
        seen, out = set(), []
        for s in skills:
            if s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
        return out


# ───────────────────────── Agent 2 : Scorer ─────────────────────────

class DimensionScore(Strict):
    note: int = Field(ge=0, le=10)
    justification: str = Field(max_length=400)


class ATSKeyword(Strict):
    terme: str = Field(max_length=80)
    importance: Literal["critique", "important", "secondaire"]
    present_dans_profil: bool
    preuve_profil: Optional[str] = Field(
        default=None, description="id de réalisation (ex: r3), 'competences', ou null"
    )


class InfosExtraites(Strict):
    teletravail: Literal["full_remote", "hybride", "presentiel", "non_precise"]
    jours_teletravail: Optional[int] = Field(default=None, ge=0, le=5)
    salaire_min: Optional[int] = Field(default=None, description="brut annuel en euros")
    salaire_max: Optional[int] = Field(default=None, description="brut annuel en euros")
    contrat: Optional[str] = None
    annees_experience_demandees: Optional[int] = None
    ville: Optional[str] = None


class ScoringResult(Strict):
    adequation_poste: DimensionScore
    competences_stack: DimensionScore
    seniorite: DimensionScore
    localisation_teletravail: DimensionScore
    salaire: DimensionScore
    culture_secteur: DimensionScore
    mots_cles_ats: list[ATSKeyword] = Field(min_length=5, max_length=25)
    red_flags: list[str] = Field(default_factory=list, max_length=8)
    infos_extraites: InfosExtraites
    resume: str = Field(max_length=500, description="2 phrases : pourquoi postuler ou non")

    DIMENSIONS: ClassVar[tuple[str, ...]] = (
        "adequation_poste", "competences_stack", "seniorite",
        "localisation_teletravail", "salaire", "culture_secteur",
    )


# ───────────────────────── Agent 3 : Rédacteur ─────────────────────────

class CVBullet(Strict):
    texte: str = Field(min_length=10, max_length=260)
    source_ids: list[str] = Field(min_length=1, description="ids des réalisations du profil dont ce point est tiré")


class CVExperience(Strict):
    experience_id: str
    bullets: list[CVBullet] = Field(min_length=1, max_length=5)


class TailoredCV(Strict):
    titre_cv: str = Field(max_length=90, description="titre sous le nom, aligné sur l'intitulé de l'offre si honnête")
    accroche: str = Field(min_length=80, max_length=450)
    experiences: list[CVExperience] = Field(min_length=1, description="ordre = ordre d'affichage")
    competences_mises_en_avant: list[str] = Field(min_length=4, max_length=14)
    mots_cles_injectes: list[str] = Field(default_factory=list, description="mots-clés ATS effectivement placés")


class CoverLetter(Strict):
    objet: str = Field(max_length=150)
    salutation: str = Field(max_length=80)
    paragraphes: list[str] = Field(min_length=2, max_length=4)
    formule_fin: str = Field(max_length=200)
    message_court: str = Field(
        min_length=150, max_length=900,
        description="version courte pour email / LinkedIn / champ 'message' d'un formulaire",
    )
    objet_email: str = Field(max_length=120)
