"""Schémas Pydantic : profil maître + sorties JSON attendues des LLM.

`extra="forbid"` partout : un champ inventé par le modèle = sortie invalide = nouvel essai.
"""
from __future__ import annotations

import difflib
import unicodedata
from typing import ClassVar, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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
    date_naissance: str = ""        # AAAA-MM-JJ : l'âge affiché sur le CV est calculé et reste à jour
    afficher_age: bool = True       # facultatif en France : décoche pour ne pas l'afficher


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


class ReponsesTypes(BaseModel):
    """Réponses factuelles aux questions récurrentes des formulaires (prétentions, dispo…).

    C'est la SEULE source autorisée pour ces questions : laisse un champ à null et la question te sera
    posée au lieu d'être devinée."""
    pretentions_min: Optional[int] = Field(default=None, description="brut annuel en euros")
    pretentions_max: Optional[int] = Field(default=None, description="brut annuel en euros")
    pretentions_chiffre_unique: Optional[int] = Field(
        default=None, description="montant donné quand le champ n'accepte qu'un nombre (défaut : pretentions_max)")
    disponibilite: Optional[str] = Field(default=None, description="date de début possible, AAAA-MM-JJ")
    preavis: Optional[str] = None
    permis_b: Optional[bool] = None
    vehicule: Optional[bool] = None
    autorisation_travail_france: Optional[bool] = None
    teletravail_souhaite: Optional[str] = None
    jours_sur_site_max: Optional[int] = Field(default=None, ge=0, le=5)
    mobilite: Optional[str] = None
    # Toute autre question qui revient : "intitulé de la question": "ta réponse"
    autres: dict[str, str] = {}


class MasterProfile(BaseModel):
    identite: Identite
    titre: str
    resume: str
    experiences: list[Experience]
    formations: list[Formation] = []
    competences: Competences = Competences()
    langues: list[Langue] = []
    certifications: list[str] = []
    centres_interet: list[str] = []
    # ton, longueur_lettre_mots_max, langue_candidature ("offre" | "fr" | "en"), lettre_reference (texte)
    preferences_redaction: dict = {}
    reponses_types: ReponsesTypes = ReponsesTypes()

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


# ───────────────────────── Agent 4 : questions des formulaires ─────────────────────────

class ReponseQuestion(Strict):
    qid: str
    categorie: Literal["fait", "choix", "ouverte", "sensible"]
    reponse: Optional[str] = Field(
        default=None, max_length=4000,
        description="null si tu ne sais pas. Choix multiple : options exactes séparées par ' | '")
    source: str = Field(max_length=120, description="clé du FAIT utilisé, 'profil', 'offre', 'memoire' ou 'aucune'")
    confiance: int = Field(ge=0, le=100)
    a_valider: bool = Field(description="true si le candidat doit relire ou trancher lui-même")


class ReponsesFormulaire(Strict):
    reponses: list[ReponseQuestion]


# ───────────────────────── Agent 2 : Scorer ─────────────────────────

def _cut(text, limit: int):
    """Texte trop long (certains modèles, comme Mistral, sont bavards) : coupé proprement plutôt que rejeté."""
    if not isinstance(text, str) or len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
    return cut + "…"


class DimensionScore(Strict):
    note: int = Field(ge=0, le=10)
    justification: str = Field(max_length=400)

    @field_validator("justification", mode="before")
    @classmethod
    def _court(cls, v):
        return _cut(v, 400)


def _repair_keys(data: dict, fields) -> dict:
    """Clé mal orthographiée par le modèle (« present_dain_profil », « importique ») : rattachée au champ attendu
    le plus proche encore absent, au lieu de rejeter toute la notation."""
    out = dict(data)
    for k in [k for k in out if k not in fields]:
        close = difflib.get_close_matches(k, [f for f in fields if f not in out], n=1, cutoff=0.6)
        if close:
            out[close[0]] = out.pop(k)
    return out


_TRUE = {"true", "oui", "yes", "vrai", "1"}


class ATSKeyword(Strict):
    terme: str = Field(max_length=80)
    importance: Literal["critique", "important", "secondaire"]
    present_dans_profil: bool
    preuve_profil: Optional[str] = Field(
        default=None, description="id de réalisation (ex: r3), 'competences' (compétences, langues, certifications), ou null"
    )

    @model_validator(mode="before")
    @classmethod
    def _repare(cls, v):
        """Petites fautes de forme réparées ici : la notation n'est pas redemandée à l'IA pour si peu.
        Le doute va toujours vers « absent du profil » (la présence est revérifiée sur le texte du profil)."""
        if not isinstance(v, dict):
            return v
        v = _repair_keys(v, cls.model_fields)
        p = v.get("present_dans_profil")
        if not isinstance(p, bool):
            v["present_dans_profil"] = str(p).strip().lower() in _TRUE if p is not None else False
        imp = unicodedata.normalize("NFKD", str(v.get("importance") or "")).encode("ascii", "ignore").decode().lower()
        if imp not in ("critique", "important", "secondaire"):
            v["importance"] = ("critique" if imp.startswith(("crit", "requis", "oblig", "indisp"))
                               else "important" if imp.startswith(("import", "souhait")) else "secondaire")
        preuve = v.get("preuve_profil")
        if isinstance(preuve, list):
            preuve = ", ".join(str(x) for x in preuve)
        v["preuve_profil"] = (str(preuve).strip() or None) if preuve is not None else None
        if v.get("terme") is not None:
            v["terme"] = str(v["terme"]).strip()
        return v


class InfosExtraites(Strict):
    teletravail: Literal["full_remote", "hybride", "presentiel", "non_precise"]
    jours_teletravail: Optional[int] = Field(default=None, ge=0, le=5)
    salaire_min: Optional[int] = Field(default=None, description="brut annuel en euros")
    salaire_max: Optional[int] = Field(default=None, description="brut annuel en euros")
    contrat: Optional[str] = None
    annees_experience_demandees: Optional[int] = None
    ville: Optional[str] = None
    date_limite: Optional[str] = Field(
        default=None, description="date limite de candidature ÉCRITE dans l'offre, AAAA-MM-JJ ; null sinon")


class ScoringResult(Strict):
    adequation_poste: DimensionScore
    competences_stack: DimensionScore
    seniorite: DimensionScore
    localisation_teletravail: DimensionScore
    salaire: DimensionScore
    culture_secteur: DimensionScore
    # Pas de minimum : une annonce courte (extrait d'alerte) n'a pas forcément 5 termes à recopier
    mots_cles_ats: list[ATSKeyword] = Field(max_length=25)
    red_flags: list[str] = Field(default_factory=list, max_length=8)
    infos_extraites: InfosExtraites
    resume: str = Field(max_length=500, description="2 phrases : pourquoi postuler ou non")

    @field_validator("mots_cles_ats", mode="before")
    @classmethod
    def _mots_cles(cls, v):
        """Phrases entières (plus de 80 caractères : ce ne sont pas des mots-clés) retirées, liste limitée à 25."""
        if not isinstance(v, list):
            return v
        keep = [k for k in v if not (isinstance(k, dict) and isinstance(k.get("terme"), str)
                                     and len(k["terme"].strip()) > 80)]
        return keep[:25]

    @field_validator("red_flags", mode="before")
    @classmethod
    def _red_flags(cls, v):
        return [str(x) for x in v if x][:8] if isinstance(v, list) else v

    @field_validator("resume", mode="before")
    @classmethod
    def _resume_court(cls, v):
        return _cut(v, 500)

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
    contexte: Optional[str] = Field(
        default=None, max_length=400,
        description="CV en anglais seulement : traduction fidèle du contexte de l'expérience (null sinon)")
    poste: Optional[str] = Field(
        default=None, max_length=120,
        description="CV en anglais seulement : traduction fidèle et usuelle de l'intitulé du poste (null sinon)")


class CVFormation(Strict):
    formation_id: str
    diplome: str = Field(min_length=2, max_length=160,
                         description="traduction anglaise fidèle de l'intitulé du diplôme (nom d'école exclu)")


class TailoredCV(Strict):
    titre_cv: str = Field(max_length=90, description="titre sous le nom, aligné sur l'intitulé de l'offre si honnête")
    accroche: str = Field(min_length=80, max_length=450)
    experiences: list[CVExperience] = Field(min_length=1, description="ordre = ordre d'affichage")
    competences_mises_en_avant: list[str] = Field(min_length=4, max_length=14)
    mots_cles_injectes: list[str] = Field(default_factory=list, description="mots-clés ATS effectivement placés")
    formations: list[CVFormation] = Field(
        default_factory=list, description="CV en anglais seulement : intitulés des diplômes traduits ([] sinon)")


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


class MailSpontane(Strict):
    """Email de candidature spontanée (CV en pièce jointe, pas de lettre séparée)."""
    objet: str = Field(max_length=160)
    salutation: str = Field(max_length=80)
    paragraphes: list[str] = Field(min_length=3, max_length=5)
    formule_fin: str = Field(max_length=200)
