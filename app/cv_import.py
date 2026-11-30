"""Import d'un CV (PDF ou texte collé) vers profil_maitre.json, pour l'assistant de démarrage.

L'IA structure le CV ; elle n'invente rien : tout chiffre qu'elle écrit doit figurer dans le CV,
sinon sa réponse est refusée et elle recommence (même principe que les garde-fous du Rédacteur).
Le profil obtenu n'est jamais « validé » : la personne le relit avant tout envoi automatique.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Optional

from pydantic import Field

from app.schemas import Strict

MAX_CHARS = 20000

SYSTEM = """Tu transformes un CV en données structurées pour un outil qui rédige des candidatures.
Règles absolues :
- N'invente RIEN : ni poste, ni entreprise, ni date, ni outil, ni chiffre. Une information absente reste vide.
- Chaque réalisation = une phrase nominale courte (« Refonte de… », « Lancement de… », « Animation de… »)
  qui reprend fidèlement le CV.
  Garde les chiffres exacts du CV ; n'en ajoute aucun.
- Dates au format AAAA-MM (AAAA seul si le mois est inconnu). Poste en cours : fin = null.
- Expériences de la plus récente à la plus ancienne. Jobs étudiants ou sans lien avec le métier : facultative = true.
- titre = le métier visé ou, à défaut, le dernier poste. resume = 2 à 3 phrases fidèles au CV.
- competences = savoir-faire métier ; outils = logiciels et plateformes ; savoir_etre = qualités humaines citées.
- tags de réalisation = 1 à 4 mots-clés (outils, domaines) tirés du texte de la réalisation.
- date_naissance : AAAA-MM-JJ seulement si la date complète est écrite (un âge seul ne suffit pas : vide).
- centres_interet : tels qu'ils sont écrits dans le CV (sport, associations, projets perso…).
- Le texte peut aussi être une description libre du parcours, écrite par la personne : même règles."""


class CVRealisation(Strict):
    texte: str = Field(max_length=400)
    tags: list[str] = []


class CVExperience(Strict):
    poste: str
    entreprise: str
    lieu: str = ""
    debut: str = Field(default="", description="AAAA-MM, vide si inconnu")
    fin: Optional[str] = Field(default=None, description="AAAA-MM, null si en cours")
    contexte: str = Field(default="", description="une phrase sur l'entreprise ou la mission, si le CV la donne")
    realisations: list[CVRealisation] = []
    competences: list[str] = []
    facultative: bool = False


class CVFormation(Strict):
    diplome: str
    etablissement: str = ""
    annee: str = ""


class CVLangue(Strict):
    langue: str
    niveau: str = ""


class CVExtrait(Strict):
    prenom: str = ""
    nom: str = ""
    email: str = ""
    telephone: str = ""
    ville: str = ""
    linkedin: str = ""
    portfolio: str = ""
    date_naissance: str = ""
    titre: str
    resume: str
    experiences: list[CVExperience]
    formations: list[CVFormation] = []
    competences: list[str] = []
    outils: list[str] = []
    savoir_etre: list[str] = []
    langues: list[CVLangue] = []
    certifications: list[str] = []
    centres_interet: list[str] = []


# ───────────────────────── Lecture du fichier ─────────────────────────

def text_from_upload(filename: str, data: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        from app.ats import extract_pdf_text
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(data)
            tmp = Path(f.name)
        try:
            return extract_pdf_text(tmp)
        finally:
            tmp.unlink(missing_ok=True)
    if name.endswith((".txt", ".md")):
        return data.decode("utf-8", errors="replace")
    raise ValueError("Format non pris en charge : dépose un PDF, ou copie-colle le texte de ton CV.")


# ───────────────────────── Garde-fou : aucun chiffre inventé ─────────────────────────

_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _numbers(text: str) -> set[str]:
    t = re.sub(r"(?<=\d)[\s  ](?=\d{3}\b)", "", text or "")     # 15 000 -> 15000
    return {n.replace(",", ".") for n in _NUM.findall(t)}


def invented_numbers(x: CVExtrait, cv_text: str) -> list[str]:
    known = _numbers(cv_text)
    out: list[str] = []
    fields = [("résumé", x.resume)] + [(f"« {e.poste} »", e.contexte) for e in x.experiences]
    fields += [(f"réalisation « {r.texte[:50]} »", r.texte) for e in x.experiences for r in e.realisations]
    for where, text in fields:
        bad = sorted(_numbers(text) - known)
        if bad:
            out.append(f"{where} : chiffre(s) absent(s) du CV {', '.join(bad)} — retire-les ou reprends ceux du CV")
    return out


# ───────────────────────── Extraction et conversion ─────────────────────────

def extract(cv_text: str, llm=None) -> CVExtrait:
    text = (cv_text or "").strip()
    if len(text) < 200:
        raise ValueError("CV trop court ou illisible : colle le texte complet (un PDF scanné en image ne se lit pas).")
    if llm is None:
        from app.config import get_settings
        from app.llm import LLMClient
        # Modèle de notation : rapide et largement suffisant pour ranger un CV (le modèle de rédaction
        # peut dépasser le délai de réponse sur un CV complet)
        llm = LLMClient(model=get_settings().llm_model_scorer)
    text = text[:MAX_CHARS]
    return llm.complete_json(SYSTEM, f"CV :\n\n{text}", CVExtrait,
                             validate=lambda obj: invented_numbers(obj, text), temperature=0.1)


DEFAULT_PREFS = {"tutoiement_si_startup": False, "ton": "direct, concret, chiffré", "longueur_lettre_mots_max": 250}


def to_profile(x: CVExtrait, previous: Optional[dict] = None, keep_previous_extras: bool = False) -> dict:
    """Profil au format profil_maitre.json. Jamais validé : la personne relit avant tout envoi."""
    previous = previous or {}
    exps, n = [], 0
    for i, e in enumerate(x.experiences, 1):
        reals = []
        for r in e.realisations:
            n += 1
            reals.append({"id": f"r{n}", "texte": r.texte.strip(), "tags": r.tags})
        exps.append({"id": f"exp_{i}", "poste": e.poste, "entreprise": e.entreprise, "lieu": e.lieu,
                     "debut": e.debut, "fin": e.fin, "contexte": e.contexte, "realisations": reals,
                     "competences": e.competences, **({"facultative": True} if e.facultative else {})})
    todo = []
    if not x.email:
        todo.append("Ajoute ton email (Identité).")
    if not x.telephone:
        todo.append("Ajoute ton téléphone si tu veux qu'il figure sur tes CV.")
    if n == 0 or n < len(exps):
        todo.append("Ajoute des réalisations à tes expériences : ce sont les preuves que l'IA cite dans les lettres.")
    if not any(_numbers(r["texte"]) for e in exps for r in e["realisations"]):
        todo.append("Ajoute des chiffres à tes réalisations (%, €, nombre de clients…) : c'est ce qui convainc.")
    todo.append("Relis tout, puis coche « Profil relu et validé ».")
    # Ce que tu as saisi toi-même dans l'assistant (identité, titre, langues…) passe avant ce que l'IA lit dans le CV
    keep = previous if keep_previous_extras else {}
    prev_id = keep.get("identite") or {}
    extracted = {"prenom": x.prenom, "nom": x.nom, "email": x.email, "telephone": x.telephone, "ville": x.ville,
                 "linkedin": x.linkedin, "portfolio": x.portfolio, "date_naissance": x.date_naissance}
    identite = {k: (prev_id.get(k) or v) for k, v in extracted.items()}
    if "afficher_age" in prev_id:
        identite["afficher_age"] = prev_id["afficher_age"]
    if identite["email"]:
        todo = [t for t in todo if not t.startswith("Ajoute ton email")]
    if identite["telephone"]:
        todo = [t for t in todo if not t.startswith("Ajoute ton téléphone")]
    return {
        "valide": False,
        "_a_completer": todo,
        "identite": identite,
        "titre": keep.get("titre") or x.titre,
        "resume": x.resume,
        "experiences": exps,
        "formations": [{"id": f"f{i}", **f.model_dump()} for i, f in enumerate(x.formations, 1)],
        "competences": {"hard": x.competences, "outils": x.outils, "soft": x.savoir_etre},
        "langues": keep.get("langues") or [lg.model_dump() for lg in x.langues],
        "certifications": x.certifications,
        "centres_interet": keep.get("centres_interet") or x.centres_interet,
        "preferences_redaction": previous.get("preferences_redaction") if keep_previous_extras else DEFAULT_PREFS,
        "reponses_types": previous.get("reponses_types", {}) if keep_previous_extras else {},
    }
