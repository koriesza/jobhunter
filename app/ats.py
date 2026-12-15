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
from bisect import bisect_left
from dataclasses import asdict, dataclass, field
from functools import lru_cache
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


_ALNUM_ASCII = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


class _Index:
    """Index des racines d'un texte normalisé : positions croissantes par racine et cache par token."""

    __slots__ = ("positions", "memo")

    def __init__(self, text_norm: str) -> None:
        pos: dict[str, list[int]] = {}
        for i, w in enumerate(text_norm.split()):
            r = _stem(w)
            lst = pos.get(r)
            if lst is None:
                pos[r] = [i]
            else:
                lst.append(i)
        self.positions: dict[str, tuple[int, ...]] = {r: tuple(lst) for r, lst in pos.items()}
        self.memo: dict[str, tuple[int, ...]] = {}

    def trouver(self, tk: str) -> tuple[int, ...]:
        """Positions croissantes des mots du texte tels que `same(x, tk)` est vrai."""
        # mots courts (SQL, API, IA…) : égalité stricte, sinon « SQL » serait trouvé dans « SQLite »
        if len(tk) < 5:
            return self.positions.get(tk, ())
        res = self.memo.get(tk)
        if res is not None:
            return res
        trouvees: list[int] = []
        for x, idxs in self.positions.items():
            if x.startswith(tk) or (len(x) > 3 and tk.startswith(x)):
                trouvees.extend(idxs)
        trouvees.sort()
        res = tuple(trouvees)
        self.memo[tk] = res
        return res


@lru_cache(maxsize=16)
def _index(text_norm: str) -> _Index:
    """Index du texte à la racine : le même profil est comparé à des milliers de termes."""
    return _Index(text_norm)


def _ecrit_tel_quel(t: str, text_norm: str) -> bool:
    """Vrai si `t` (non vide) apparaît dans `text_norm` sans caractère `[a-z0-9]` ASCII collé avant ou après."""
    n = len(text_norm)
    lt = len(t)
    debut = 0
    while True:
        pos = text_norm.find(t, debut)
        if pos < 0:
            return False
        fin = pos + lt
        if (pos == 0 or text_norm[pos - 1] not in _ALNUM_ASCII) and (
            fin == n or text_norm[fin] not in _ALNUM_ASCII
        ):
            return True
        debut = pos + 1


def keyword_in(term: str, text_norm: str) -> bool:
    """Présent tel quel, ou tous ses mots présents à la racine près, à moins de 4 mots d'écart."""
    t = _norm(term)
    if not t:
        return True
    if _ecrit_tel_quel(t, text_norm):
        return True
    toks = [_stem(x) for x in t.split() if len(x) > 1 and x not in STOP]
    if not toks:
        return False
    idx = _index(text_norm)
    listes: list[tuple[int, ...]] = []
    for tk in toks:
        pos = idx.trouver(tk)
        if not pos:
            return False
        listes.append(pos)
    if len(listes) == 1:
        return True
    autres = listes[1:]
    marge_fin = len(toks) + 4
    for i in listes[0]:
        lo = i - 4 if i > 4 else 0
        hi = i + marge_fin                                      # « agents IA » = « IA agents »
        ok = True
        for pos in autres:
            k = bisect_left(pos, lo)
            if k == len(pos) or pos[k] >= hi:
                ok = False
                break
        if ok:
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


# Groupes de termes équivalents (normalisés avec _norm), faciles à compléter :
# « AI » = « IA », « B2B » = « business to business », « TPE/PME » = « TPE-PME »…
EQUIVALENCES: list[set[str]] = [
    {_norm(t) for t in ("ia", "ai", "intelligence artificielle", "artificial intelligence")},
    {_norm(t) for t in ("crm", "gestion de la relation client", "customer relationship management")},
    {_norm(t) for t in ("tpe/pme", "tpe-pme", "tpe et pme", "pme/tpe")},
    {_norm(t) for t in ("b2b", "business to business")},
    {_norm(t) for t in ("saas", "software as a service")},
]


def _equivalents(t: str) -> list[str]:
    """Le terme normalisé et ceux de son groupe d'EQUIVALENCES."""
    out = [t]
    for groupe in EQUIVALENCES:
        if t in groupe:
            out += [g for g in groupe if g != t]
    return out


def parties(term: str) -> list[str]:
    """« TPE/PME », « TPE-PME », « Growth & partnerships », « B2B, SaaS » -> leurs parties normalisées ;
    [] s'il n'y a qu'une seule partie."""
    brut = re.sub(r"[’‘ʼ`´]", "'", unicodedata.normalize("NFKD", term).encode("ascii", "ignore").decode().lower())
    morceaux = re.split(r"[/\-&+,]|\s+et\s+|\s+and\s+|\s+ou\s+", brut)
    ps = [p for p in (_norm(m) for m in morceaux) if p]
    return ps if len(ps) >= 2 else []


def profile_skills(profile: MasterProfile) -> set[str]:
    """Les compétences du profil (all_skills), normalisées : les entrées exactes de la liste."""
    return {s for s in (_norm(x) for x in profile.all_skills()) if s}


def _prouve_simple(term: str, corpus_norm: str) -> bool:
    """Le terme, sa traduction mot à mot ou un de ses équivalents est écrit dans le profil."""
    return any(keyword_in(e, corpus_norm) or keyword_in(_translate(e), corpus_norm) for e in _equivalents(_norm(term)))


# ───────────────────────── Langues ─────────────────────────
# Une offre écrit « English », « fluent English », « anglais courant », « professional working proficiency »… :
# le niveau du profil (TOEIC, CECRL, mots) est traduit en un rang, puis en tous les mots qui le décrivent.

LANG_NAMES_EN = {"francais": "French", "anglais": "English", "allemand": "German", "espagnol": "Spanish",
                 "italien": "Italian", "portugais": "Portuguese", "neerlandais": "Dutch", "chinois": "Chinese",
                 "arabe": "Arabic", "russe": "Russian", "japonais": "Japanese"}
_NOMS_LANGUES: frozenset[str] = frozenset(
    set(LANG_NAMES_EN) | {_norm(v) for v in LANG_NAMES_EN.values()} | {"francais", "anglais"}
)
# rang -> mots qui décrivent ce niveau (et tous les niveaux en dessous à partir de « courant »)
LEVEL_WORDS = {
    1: ["notions", "basic", "elementaire", "elementary"],
    2: ["intermediaire", "intermediate"],
    3: ["courant", "fluent", "professionnel", "professional", "business", "operationnel", "working proficiency",
        "professional working proficiency", "lu ecrit parle", "written and spoken", "maitrise"],
    4: ["avance", "advanced", "full professional proficiency", "excellent"],
    5: ["bilingue", "bilingual", "natif", "native", "maternelle", "native speaker", "mother tongue"],
}
LEVEL_LABEL = {3: ("courant", "fluent"), 4: ("avancé", "advanced"), 5: ("bilingue", "native")}
CEFR = {"a1": 1, "a2": 1, "b1": 2, "b2": 3, "c1": 4, "c2": 5}


def is_language_term(term: str) -> bool:
    """« English », « anglais courant », « German »… : une langue s'ajoute avec son niveau, pas comme compétence."""
    return not _NOMS_LANGUES.isdisjoint(_norm(term).split())


def language_name(name: str, lang: str = "fr") -> str:
    """« Anglais » devient « English » sur un CV en anglais : l'ATS d'une offre en anglais cherche « English »."""
    if lang != "en":
        return name
    return LANG_NAMES_EN.get(_norm(name), name)


def language_rank(niveau: Optional[str]) -> int:
    """0 inconnu, 1 notions, 2 intermédiaire, 3 courant, 4 avancé, 5 bilingue / langue maternelle."""
    n = _norm(niveau or "")
    rank = 0
    for w in re.findall(r"\b([abc][12])\b", n):
        rank = max(rank, CEFR[w])
    if m := re.search(r"toeic\D{0,10}(\d{3})", n):
        score = int(m.group(1))
        rank = max(rank, 4 if score >= 945 else 3 if score >= 785 else 2 if score >= 550 else 1)
    if m := re.search(r"ielts\D{0,10}(\d(?:[.,]\d)?)", n):
        band = float(m.group(1).replace(",", "."))
        rank = max(rank, 4 if band >= 7 else 3 if band >= 5.5 else 2)
    if m := re.search(r"toefl\D{0,15}(\d{2,3})", n):
        score = int(m.group(1))
        rank = max(rank, 4 if score >= 95 else 3 if score >= 72 else 2)
    for r in (5, 4, 3, 2, 1):
        if any(re.search(rf"\b{re.escape(w)}\b", n) for w in LEVEL_WORDS[r]) or (r == 1 and "scolaire" in n):
            rank = max(rank, r)
            break
    return rank


def level_words(rank: int) -> list[str]:
    out = list(LEVEL_WORDS.get(rank, [])) if rank < 3 else []
    for r in range(3, rank + 1):
        out += LEVEL_WORDS[r]
    return out


def language_level_label(langue, lang: str = "fr") -> str:
    """Niveau affiché sur le CV : le tien, précédé de son descriptif s'il n'en a pas (« courant – TOEIC 900 »)."""
    niveau = (langue.niveau or "").strip()
    rank = language_rank(niveau)
    if lang == "en" and rank:
        # CV en anglais : niveau écrit en anglais ; un score (TOEIC, IELTS…) est gardé tel quel
        word = {1: "basic", 2: "intermediate"}.get(rank) or LEVEL_LABEL[rank][1]
        return f"{word} – {niveau}" if re.search(r"\d", niveau) else word
    if rank < 3 or any(re.search(rf"\b{re.escape(w)}\b", _norm(niveau)) for w in level_words(rank)):
        return niveau
    word = LEVEL_LABEL[rank][1 if lang == "en" else 0]
    return f"{word} – {niveau}" if niveau else word


def language_terms(langue) -> list[str]:
    """Toutes les façons d'écrire ce niveau dans cette langue (« anglais courant », « fluent English »…)."""
    fr = _norm(langue.langue)
    en = _norm(LANG_NAMES_EN.get(fr, langue.langue))
    out = [f"{fr} {en} {langue.niveau or ''}"]
    for w in level_words(language_rank(langue.niveau)):
        out += [f"{fr} {w}", f"{w} {en}", f"{en} {w}"]
    return out + ["zzsep " * 6]      # séparateur : « fluent » de l'anglais ne doit pas qualifier la langue suivante


def profile_corpus(profile: MasterProfile) -> str:
    parts = [profile.titre, profile.resume, *profile.all_skills(), *profile.certifications,
             *(t for l in profile.langues for t in language_terms(l))]
    for e in profile.experiences:
        parts += [e.poste, e.contexte, *(f"{r.texte} {' '.join(r.tags)}" for r in e.realisations)]
    parts += [f"{f.diplome} {f.etablissement}" for f in profile.formations]
    return _norm(" ".join(parts))


def proven_composite(term: str, corpus_norm: str, competences: Optional[set[str]] = None) -> bool:
    """Prouvé seulement par les règles des termes composés ou équivalents (pas tel quel) : c'est ce cas, et lui
    seul, qui corrige un « absent » du LLM (« B2B SaaS » avec « B2B » et « SaaS » dans les compétences)."""
    t = _norm(term)
    direct = keyword_in(term, corpus_norm) or keyword_in(_translate(t), corpus_norm)
    return not direct and proven_in_profile(term, corpus_norm, competences)


def proven_in_profile(term: str, corpus_norm: str, competences: Optional[set[str]] = None) -> bool:
    """Preuve mécanique : le terme (ou sa traduction mot à mot) est écrit dans le profil.
    Un terme composé l'est aussi si chacune de ses parties l'est (« TPE/PME » avec « TPE » et
    « PME » dans le profil), et — avec `competences` (entrées de la liste du profil) — si ses
    2 ou 3 mots sont chacun exactement une compétence du profil (« B2B SaaS » avec « B2B » et
    « SaaS »). On exige une entrée de la liste, pas un mot n'importe où dans le texte."""
    if _prouve_simple(term, corpus_norm):
        return True
    ps = parties(term)
    if len(ps) >= 2 and all(_prouve_simple(p, corpus_norm) for p in ps):
        return True
    if competences:
        mots = _norm(term).split()
        if 2 <= len(mots) <= 3 and all(any(e in competences for e in _equivalents(m)) for m in mots):
            return True
    return False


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


def parse_check(text: str, profile: MasterProfile, cv_experience_ids: list[str],
                titles: Optional[dict[str, str]] = None) -> list[str]:
    """`titles` : intitulé de poste réellement affiché par expérience (traduit dans un CV en anglais)."""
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
        poste = (titles or {}).get(exp_id) or (e.poste if e else "")
        if e and (_norm(e.entreprise) not in n or _norm(poste)[:25] not in n):
            issues.append(f"Poste ou entreprise mal lu : {poste} — {e.entreprise}")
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


def check(pdf_path: Path, profile: MasterProfile, cv_experience_ids: list[str], ats_keywords: list[dict],
          titles: Optional[dict[str, str]] = None) -> ATSReport:
    text = extract_pdf_text(pdf_path)
    rep = ATSReport(text_chars=len(text))
    rep.parse_issues = parse_check(text, profile, cv_experience_ids, titles)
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
