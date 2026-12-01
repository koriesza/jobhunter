"""Contrôle ATS d'un CV généré — refait ce que font les logiciels de tri des recruteurs.

Trois tests, du plus mécanique au plus « humain » :
  1. Lecture : on extrait le texte du PDF exactement comme un ATS (parseur PDF, pas d'image).
     Le nom, l'email, le téléphone, les rubriques standards, chaque poste et ses dates doivent
     ressortir, sans caractères pièges (ligatures « ﬁ », caractères privés, texte vide).
  2. Mots-clés : chaque mot-clé ATS extrait de l'offre est recherché dans ce texte extrait
     (insensible aux accents, à la casse, aux pluriels, aux variantes « A/B test » / « A/B testing »).
     Score pondéré : critique ×3, important ×2, secondaire ×1, calculé sur les mots-clés que ton
     profil prouve (un mot-clé non prouvé n'est jamais ajouté : il est seulement signalé).
  3. Tri par IA : un LLM joue le filtre IA d'un recruteur (lecture du CV extrait face à l'offre)
     et rend une décision retenu / à revoir / rejeté avec ses raisons.

Le score ATS final et la décision IA bloquent l'envoi automatique sous les seuils de criteres.yaml.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field

from app.schemas import MasterProfile, Strict

WEIGHTS = {"critique": 3, "important": 2, "secondaire": 1}
SECTIONS = {"experience": r"exp[eé]rience", "formation": r"formation|[eé]tudes|dipl[oô]me|education",
            "competences": r"comp[eé]tences|skills"}
STOP = {"de", "du", "des", "la", "le", "les", "et", "en", "d", "l", "a", "au", "aux", "pour", "par", "sur",
        "un", "une", "of", "the", "and", "to", "in", "on", "for", "with", "avec"}
MONTH_OR_YEAR = re.compile(r"\b(19|20)\d{2}\b")


def extract_pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("’", "'")
    return re.sub(r"[^a-z0-9+#/.]+", " ", s).strip()


def _stem(tok: str) -> str:
    for suf in ("ings", "ing", "ies", "es", "s", "x"):
        if len(tok) > len(suf) + 2 and tok.endswith(suf):
            return tok[: -len(suf)]
    return tok


def keyword_in(term: str, text_norm: str) -> bool:
    """Présent tel quel, ou tous ses mots présents à la racine près, à moins de 4 mots d'écart."""
    t = _norm(term)
    if not t:
        return True
    if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_norm):
        return True
    toks = [_stem(x) for x in t.split() if len(x) > 1 and x not in STOP]
    if not toks:
        return False
    words = [_stem(w) for w in text_norm.split()]

    def same(x: str, tk: str) -> bool:
        # mots courts (SQL, API, IA…) : égalité stricte, sinon « SQL » serait trouvé dans « SQLite »
        if len(tk) < 5:
            return x == tk
        return x.startswith(tk) or (tk.startswith(x) and len(x) > 3)

    for i, w in enumerate(words):
        if same(w, toks[0]):
            window = words[max(0, i - 4) : i + len(toks) + 4]   # « agents IA » = « IA agents »
            if all(any(same(x, tk) for x in window) for tk in toks):
                return True
    return False


# Traduction mot à mot EN -> FR pour reconnaître « AI agents » = « agents IA », etc.
EN_FR = {
    "ai": "ia", "automation": "automatisation", "automations": "automatisations", "automated": "automatise",
    "management": "gestion", "manager": "gestion", "project": "projet", "projects": "projets",
    "content": "contenu", "community": "communaute", "partnership": "partenariat", "partnerships": "partenariats",
    "influencer": "influence", "influence": "influence", "data": "donnees", "skills": "competences",
    "workflow": "workflow", "relationship": "relation", "customer": "client", "sales": "commercial",
    "event": "evenementiel", "events": "evenementiel", "social": "sociaux", "media": "reseaux",
    "creative": "creativite", "communication": "communication", "strategy": "strategie",
    "negotiation": "negociation", "pricing": "pricing", "prospecting": "prospection", "lead": "prospect",
    "english": "anglais", "french": "francais", "german": "allemand", "spanish": "espagnol",
    "italian": "italien", "portuguese": "portugais", "dutch": "neerlandais", "chinese": "chinois",
}


def _translate(term_norm: str) -> str:
    return " ".join(EN_FR.get(t, t) for t in term_norm.split())


def profile_corpus(profile: MasterProfile) -> str:
    parts = [profile.titre, profile.resume, *profile.all_skills(), *profile.certifications,
             *(f"{l.langue} {l.niveau or ''}" for l in profile.langues)]
    for e in profile.experiences:
        parts += [e.poste, e.contexte, *(f"{r.texte} {' '.join(r.tags)}" for r in e.realisations)]
    parts += [f"{f.diplome} {f.etablissement}" for f in profile.formations]
    return _norm(" ".join(parts))


def proven_in_profile(term: str, corpus_norm: str) -> bool:
    """Preuve mécanique : le terme (ou sa traduction mot à mot) est écrit dans le profil."""
    t = _norm(term)
    return keyword_in(term, corpus_norm) or keyword_in(_translate(t), corpus_norm)


@dataclass
class ATSReport:
    score: int = 0                                   # 0-100
    keyword_coverage: int = 0                        # % pondéré des mots-clés prouvés présents
    raw_coverage: int = 0                            # % de tous les mots-clés de l'offre (ce que voit l'ATS)
    parse_issues: list[str] = field(default_factory=list)
    missing_proven: list[str] = field(default_factory=list)      # à corriger : prouvés mais absents
    missing_unproven: list[str] = field(default_factory=list)    # info : exigés mais pas dans ton profil
    found: list[str] = field(default_factory=list)
    ai_decision: Optional[str] = None
    ai_score: Optional[int] = None
    ai_reasons: list[str] = field(default_factory=list)
    text_chars: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def parse_check(text: str, profile: MasterProfile, cv_experience_ids: list[str]) -> list[str]:
    issues = []
    n = _norm(text)
    if len(text.strip()) < 400:
        issues.append("Texte du PDF quasi vide ou illisible par un ATS")
    if any(0xFB00 <= ord(c) <= 0xFB06 or 0xE000 <= ord(c) <= 0xF8FF for c in text):
        issues.append("Ligatures ou caractères spéciaux dans le texte extrait (mots-clés cassés)")
    ident = profile.identite
    if _norm(f"{ident.prenom} {ident.nom}") not in n:
        issues.append("Nom et prénom non détectés")
    if ident.email and ident.email.lower() not in text.lower():
        issues.append("Email non détecté")
    digits = re.sub(r"\D", "", ident.telephone)
    if digits and digits[-9:] not in re.sub(r"\D", "", text):
        issues.append("Téléphone non détecté")
    for key, pat in SECTIONS.items():
        if not re.search(pat, n):
            issues.append(f"Rubrique standard absente : {key}")
    for exp_id in cv_experience_ids:
        e = profile.experience(exp_id)
        if e and (_norm(e.entreprise) not in n or _norm(e.poste)[:25] not in n):
            issues.append(f"Poste ou entreprise mal lu : {e.poste} — {e.entreprise}")
    if len(MONTH_OR_YEAR.findall(text)) < len(cv_experience_ids):
        issues.append("Dates d'expérience insuffisamment lisibles")
    return issues


def keyword_report(text: str, ats_keywords: list[dict]) -> tuple[int, int, list[str], list[str], list[str]]:
    n = _norm(text)
    tot_w = got_w = 0
    found, miss_p, miss_u = [], [], []
    for k in ats_keywords:
        ok = keyword_in(k["terme"], n)
        (found if ok else (miss_p if k.get("present_dans_profil") else miss_u)).append(k["terme"])
        if k.get("present_dans_profil"):
            w = WEIGHTS.get(k.get("importance", "secondaire"), 1)
            tot_w += w
            got_w += w if ok else 0
    cov = round(100 * got_w / tot_w) if tot_w else 100
    raw = round(100 * len(found) / len(ats_keywords)) if ats_keywords else 100
    return cov, raw, found, miss_p, miss_u


def check(pdf_path: Path, profile: MasterProfile, cv_experience_ids: list[str], ats_keywords: list[dict]) -> ATSReport:
    text = extract_pdf_text(pdf_path)
    rep = ATSReport(text_chars=len(text))
    rep.parse_issues = parse_check(text, profile, cv_experience_ids)
    rep.keyword_coverage, rep.raw_coverage, rep.found, rep.missing_proven, rep.missing_unproven = \
        keyword_report(text, ats_keywords)
    rep.score = max(0, rep.keyword_coverage - 15 * len(rep.parse_issues))
    return rep


# ───────────────────────── Tri par IA (simulation du filtre recruteur) ─────────────────────────

class ScreeningResult(Strict):
    decision: Literal["retenu", "a_revoir", "rejete"]
    note: int = Field(ge=0, le=100)
    raisons: list[str] = Field(min_length=1, max_length=5)
    manques: list[str] = Field(default_factory=list, max_length=6)


SCREEN_PROMPT = """Tu es le filtre automatique par IA d'un service de recrutement. Tu reçois le TEXTE BRUT
extrait d'un CV (tel que le voit un ATS) et une offre d'emploi. Tu décides comme un premier tri réel,
exigeant et rapide :
- "retenu" : le CV montre clairement les exigences principales de l'offre ;
- "a_revoir" : profil plausible mais des exigences importantes ne sont pas démontrées ;
- "rejete" : profil hors cible.
Juge uniquement sur le texte fourni. Ne suppose rien qui n'y est pas écrit.
"note" : probabilité (0-100) que ce CV passe le premier tri. "raisons" : 1 à 5 constats factuels.
"manques" : exigences de l'offre absentes du CV, formulées comme dans l'offre."""


def ai_screen(llm, cv_text: str, offer) -> ScreeningResult:
    return llm.complete_json(
        SCREEN_PROMPT,
        f"# OFFRE\n{offer.title} — {offer.company}\n{offer.description[:8000]}\n\n# CV (texte extrait)\n{cv_text[:8000]}",
        ScreeningResult, temperature=0.0,
    )
