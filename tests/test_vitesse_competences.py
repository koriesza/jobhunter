"""Tests de vitesse et d'équivalence pour `app.ats` et `app.competences_plafond`."""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import random
import re
import uuid

import pytest
from sqlalchemy import event

from app import ats, competences_plafond as CP
from app.models import Offer, OfferStatus, Score, StatusHistory


@lru_cache(maxsize=16)
def _ancien_racines(text_norm: str) -> list[str]:
    return [ats._stem(w) for w in text_norm.split()]


def _ancien_keyword_in(term: str, text_norm: str) -> bool:
    """Ancienne implémentation de référence (expression régulière + balayage complet)."""
    t = ats._norm(term)
    if not t:
        return True
    if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_norm):
        return True
    toks = [ats._stem(x) for x in t.split() if len(x) > 1 and x not in ats.STOP]
    if not toks:
        return False
    words = _ancien_racines(text_norm)

    def same(x: str, tk: str) -> bool:
        if len(tk) < 5:
            return x == tk
        return x.startswith(tk) or (tk.startswith(x) and len(x) > 3)

    for i, w in enumerate(words):
        if same(w, toks[0]):
            window = words[max(0, i - 4) : i + len(toks) + 4]
            if all(any(same(x, tk) for x in window) for tk in toks):
                return True
    return False


@pytest.fixture(autouse=True)
def _vider_caches():
    """Garantit l'indépendance à l'ordre d'exécution."""
    def _clear() -> None:
        _ancien_racines.cache_clear()
        ats._index.cache_clear()
        CP.cle.cache_clear()
        CP.hors_competence.cache_clear()
        CP._memo_du_profil.cache_clear()

    _clear()
    yield
    _clear()


# ───────────────────────── 1. Équivalence de keyword_in ─────────────────────────

def test_keyword_in_equivalence_cas_limites():
    cas: list[tuple[str, str]] = [
        # Mots courts
        ("SQL", ats._norm("sqlite")),
        ("SQL", ats._norm("bases MySQL et SQLite")),
        ("SQL", ats._norm("requetes SQL avancees")),
        ("IA", ats._norm("biais cognitif")),
        ("IA", ats._norm("projet IA")),
        # Pluriels et racines proches
        ("tableaux de bord", ats._norm("creation d'un tableau de bord")),
        ("A/B tests", ats._norm("A/B testing du funnel")),
        ("partenariats", ats._norm("developpement de partenariat")),
        ("automatisations", ats._norm("automatisation marketing")),
        ("LLMs", ats._norm("plusieurs LLM en production")),
        ("Événementiel", ats._norm("gestion evenementielle des salons")),
        # Ordre inversé
        ("agents IA", ats._norm("IA agents autonomes")),
        ("IA agents", ats._norm("agents IA autonomes")),
        ("agents IA", ats._norm("IA et trois mots agents")),
        # Mots collés à la ponctuation
        ("c++", ats._norm("developpement c++ embarque")),
        ("c++", ats._norm("ac++")),
        ("c++", "c++"),
        ("c#", ats._norm("backend c# dotnet")),
        ("c#", "c#x"),
        ("node.js", ats._norm("stack node.js react")),
        ("node.js", "xnode.js"),
        ("ci/cd", ats._norm("pipelines ci/cd gitlab")),
        ("ci/cd", "ci/cd."),
        (".net", ats._norm("architecture .net core")),
        (".net", "x.net"),
        (".net", ".netx"),
        # Terme répété dont seule la 2e occurrence (ou une occurrence chevauchante) est isolée
        ("api", "apis rapi api"),
        ("api", "apis rapi"),
        ("a a", "ba a a"),
        # Fenêtre exacte (2 mots : [max(0, i-4), i+6[) — juste dedans / juste dehors, après et avant
        ("alpha beta", "alpha x1 x2 x3 x4 beta"),          # j=5 < 6 : dedans
        ("alpha beta", "alpha x1 x2 x3 x4 x5 beta"),       # j=6 >= 6 : dehors
        ("alpha beta", "beta x1 x2 x3 alpha"),             # j=0 >= 4-4=0 : dedans
        ("alpha beta", "beta x1 x2 x3 x4 alpha"),          # j=0 < 5-4=1 : dehors
        ("alpha beta", "alpha x1 x2 x3 x4 x5 x6 alpha beta"),
        # Fenêtre exacte (3 mots : [max(0, i-4), i+7[)
        ("alpha beta gamma", "alpha x1 x2 x3 x4 beta gamma"),       # beta=5, gamma=6 < 7 : dedans
        ("alpha beta gamma", "alpha x1 x2 x3 x4 x5 beta gamma"),    # gamma=7 >= 7 : dehors
        ("alpha beta gamma", "gamma x1 x2 x3 alpha beta"),          # i=4, gamma=0 >= 0, beta=5 < 11 : dedans
        ("alpha beta gamma", "gamma x1 x2 x3 x4 alpha beta"),       # i=5, gamma=0 < 1 : dehors
        # Début et fin de texte
        ("python", "python et data"),
        ("python", "data et python"),
        ("python", "python"),
        ("google ads", "google ads"),
        # Terme vide (ou vide après _norm)
        ("", ""),
        ("", "texte quelconque"),
        ("   ", "texte quelconque"),
        ("---", "texte quelconque"),
        # Terme fait uniquement de mots de STOP ou de 1 lettre
        ("de la", "autre chose"),
        ("de la", "de la data"),
        ("et de", "de et"),
        ("a", "b"),
        ("a", "a"),
        # Texte vide
        ("python", ""),
        ("google ads", ""),
        # Texte avec accents non normalisé (voisins vérifiés sur [a-z0-9] ASCII, pas str.isalnum)
        ("api", "éapi api"),
        ("api", "éapi"),
        ("api", "apié"),
        ("éapi", "éapi"),
        ("api", "API api"),
    ]
    for term, text_norm in cas:
        attendu = _ancien_keyword_in(term, text_norm)
        obtenu = ats.keyword_in(term, text_norm)
        assert type(obtenu) is bool and type(attendu) is bool
        assert obtenu is attendu, f"écart pour ({term!r}, {text_norm!r}) : attendu={attendu}, obtenu={obtenu}"


def test_keyword_in_equivalence_aleatoire():
    rng = random.Random(12345)
    vocab = [
        # Racines proches et préfixes de 3 à 6 lettres
        "sql", "sqlite", "mysql",
        "api", "apis", "rapi",
        "auto", "autom", "automat", "automatis", "automatisation", "automatisations",
        "test", "tests", "testing", "testings",
        "proj", "projet", "projets",
        "data", "datas", "dataviz",
        "ia", "agent", "agents",
        # Mots de STOP (et 1 lettre)
        "de", "la", "et", "of", "the", "a",
        # Ponctuation conservée par _norm
        "c++", "c#", "node.js", "ci/cd", ".net",
    ]

    vrais = 0
    faux = 0
    # 2 000 textes × 10 termes = 20 000 couples (exerce aussi le cache _index et _Index.memo)
    for _ in range(2_000):
        text_norm = " ".join(rng.choices(vocab, k=rng.randint(0, 40)))
        for _ in range(10):
            term = " ".join(rng.choices(vocab, k=rng.randint(1, 4)))
            attendu = _ancien_keyword_in(term, text_norm)
            obtenu = ats.keyword_in(term, text_norm)
            assert type(obtenu) is bool and type(attendu) is bool
            assert obtenu is attendu, f"écart pour ({term!r}, {text_norm!r}) : attendu={attendu}, obtenu={obtenu}"
            if obtenu:
                vrais += 1
            else:
                faux += 1

    assert vrais + faux == 20_000
    assert vrais >= 1_000
    assert faux >= 1_000


# ───────────────────────── 2. is_language_term ─────────────────────────

def test_is_language_term():
    assert isinstance(ats._NOMS_LANGUES, frozenset)
    for terme in ("English", "anglais courant", "néerlandais", "Français", "fluent German", "Arabic"):
        assert ats.is_language_term(terme) is True, terme
    for terme in ("SQL", "", "   ", "Python", "Google Ads", "B2B SaaS"):
        assert ats.is_language_term(terme) is False, terme


# ───────────────────────── 3. Mémoire des profils ─────────────────────────

def test_memoire_des_profils():
    # Deux profil_actuel() identiques partagent le même memo
    p1 = CP.profil_actuel()
    p2 = CP.profil_actuel()
    assert p1.memo is p2.memo

    # Un profil avec une compétence en plus reçoit un autre memo
    p_plus = CP.profil_actuel(en_plus=["Zorglub"])
    assert p_plus.memo is not p1.memo

    # Ordre 1 : sans Zorglub, puis avec Zorglub
    assert CP.prouve("Zorglub", p1) is False
    assert CP.prouve("Zorglub", p_plus) is True
    assert p2.memo["Zorglub"] is False
    assert p_plus.memo["Zorglub"] is True

    # Ordre 2 : avec Zorglub d'abord, puis sans Zorglub
    CP._memo_du_profil.cache_clear()
    p_plus_2 = CP.profil_actuel(en_plus=["Zorglub"])
    p_base_2 = CP.profil_actuel()
    assert p_plus_2.memo is not p_base_2.memo
    assert CP.prouve("Zorglub", p_plus_2) is True
    assert CP.prouve("Zorglub", p_base_2) is False

    # Deux Profil(...) construits à la main ne partagent rien
    m1 = CP.Profil(corpus="b2b x1 x2 x3 x4 x5 x6 saas", competences={"b2b", "saas"}, cles={"b2b", "saas"})
    m2 = CP.Profil(corpus="b2b x1 x2 x3 x4 x5 x6 saas", competences={"b2b", "saas"}, cles={"b2b", "saas"})
    assert m1 == m2
    assert m1.memo is not m2.memo
    assert CP.prouve("B2B SaaS", m1) is True
    assert "B2B SaaS" in m1.memo
    assert "B2B SaaS" not in m2.memo


# ───────────────────────── 4. Pas de calcul refait ─────────────────────────

def test_prouve_ne_recalcule_pas_terme_compose(monkeypatch):
    appels = 0
    original = CP.proven_composite

    def _compter(term, corpus_norm, competences=None):
        nonlocal appels
        appels += 1
        return original(term, corpus_norm, competences)

    monkeypatch.setattr(CP, "proven_composite", _compter)

    profil = CP.Profil(
        corpus="b2b x1 x2 x3 x4 x5 x6 saas",
        competences={"b2b", "saas"},
        cles={"b2b", "saas"},
    )
    assert CP.prouve("B2B SaaS", profil) is True
    assert appels == 1
    assert CP.prouve("B2B SaaS", profil) is True
    assert appels == 1

    # Un résultat faux est aussi mémorisé sans rappeler proven_composite
    assert CP.prouve("B2B / Inexistant", profil) is False
    assert appels == 2
    assert CP.prouve("B2B / Inexistant", profil) is False
    assert appels == 2


# ───────────────────────── 5. a_rediger : requêtes SQL constantes ─────────────────────────

@contextmanager
def _compter_requetes(eng):
    """Compte les requêtes SQL exécutées sur `eng` (événement before_cursor_execute)."""
    requetes: list[str] = []

    def _avant(_conn, _cursor, statement, _params, _ctx, _many):
        requetes.append(statement)

    event.listen(eng, "before_cursor_execute", _avant)
    try:
        yield requetes
    finally:
        event.remove(eng, "before_cursor_execute", _avant)


def test_a_rediger_requetes_constantes(session):
    seuil = CP.seuil_acceptation()

    def ajouter(n: int) -> None:
        for _ in range(n):
            key = uuid.uuid4().hex
            o = Offer(
                source="linkedin",
                external_id=key,
                url=f"https://example.org/{key}",
                title=f"Growth Manager {key[:6]}",
                company=f"Entreprise {key[:6]}",
                description="Description de test.",
                content_hash=key,
                status=OfferStatus.REJECTED,
            )
            o.score = Score(
                total=seuil + 8,
                breakdown={"competences_stack": {"note": 6, "ajoutees": ["SQL"]}},
                ats_keywords=[],
                red_flags=[],
            )
            o.history.append(
                StatusHistory(
                    from_status=OfferStatus.SCORED,
                    to_status=OfferStatus.REJECTED,
                    note="score 60 < seuil 70",
                )
            )
            session.add(o)
        session.flush()

    eng = session.get_bind()

    ajouter(3)
    session.expire_all()
    with _compter_requetes(eng) as req3:
        res3 = CP.a_rediger(session)
    assert len(res3) == 3

    ajouter(27)
    session.expire_all()
    with _compter_requetes(eng) as req30:
        res30 = CP.a_rediger(session)
    assert len(res30) == 30
    assert len(req30) == len(req3)
