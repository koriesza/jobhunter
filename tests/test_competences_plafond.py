"""Tests du module `app.competences_plafond` et de la page `/competences`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import competences_plafond as CP, reglages
from app.agents.scorer import explain
from app.api import competences_web as CW
from app.api.main import app
from app.db import init_db
from app.models import Application, Base, Offer, OfferStatus, Score, StatusHistory
from app.profile import get_profile
from app.schemas import ScoringResult


@pytest.fixture(autouse=True)
def _nettoyer_choix():
    """Supprime le fichier de choix avant et après chaque test."""
    CP.choix_path().unlink(missing_ok=True)
    yield
    CP.choix_path().unlink(missing_ok=True)


@pytest.fixture
def profil_sauvegarde():
    """Sauvegarde `profil_maitre.json` avant le test, le restaure après et vide le cache."""
    path = reglages.profil_path()
    avant = path.read_bytes()
    get_profile.cache_clear()
    yield path
    path.write_bytes(avant)
    get_profile.cache_clear()


@pytest.fixture
def web_db(tmp_path):
    """Base SQLite isolée pour les routes `/competences` via `TestClient`."""
    init_db()
    eng = create_engine(
        f"sqlite:///{tmp_path / 'competences_web.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    local_session = sessionmaker(bind=eng, expire_on_commit=False)

    def _db_test():
        s = local_session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    app.dependency_overrides[CW._db] = _db_test
    try:
        yield local_session
    finally:
        app.dependency_overrides.pop(CW._db, None)
        eng.dispose()


def _kw(terme: str, *, importance: str = "critique", present: bool = False) -> dict:
    return {
        "terme": terme,
        "importance": importance,
        "present_dans_profil": present,
        "preuve_profil": "competences" if present else None,
    }


def _breakdown(
    *,
    adequation: int = 8,
    competences: int = 4,
    seniorite: int = 8,
    localisation: int = 10,
    salaire: int = 8,
    culture: int = 8,
    justif_comp: str = "Manque plusieurs compétences clés.",
) -> dict:
    return {
        "adequation_poste": {"note": adequation, "justification": "Poste proche."},
        "competences_stack": {"note": competences, "justification": justif_comp},
        "seniorite": {"note": seniorite, "justification": "Expérience alignée."},
        "localisation_teletravail": {"note": localisation, "justification": "Rennes."},
        "salaire": {"note": salaire, "justification": "Dans la fourchette."},
        "culture_secteur": {"note": culture, "justification": "SaaS B2B."},
    }


def _critiques_5(*absents: str) -> list[dict]:
    """Cinq exigences critiques : 2 prouvées dans le profil d'exemple + 3 absentes."""
    return [
        _kw("GA4", present=True),
        _kw("HubSpot", present=True),
        *(_kw(t, present=False) for t in absents),
    ]


def _offre(
    s,
    ext_id: str,
    *,
    status: OfferStatus = OfferStatus.REJECTED,
    breakdown: dict | None = None,
    ats_keywords: list[dict] | None = None,
    total: int | None = None,
    hard_filter_reason: str | None = None,
    historique: list[tuple[OfferStatus, OfferStatus, str]] | None = None,
    deadline: datetime | None = None,
    creer_appli: bool = False,
    title: str | None = None,
    company: str | None = None,
) -> Offer:
    o = Offer(
        source="linkedin",
        external_id=ext_id,
        url=f"https://example.org/{ext_id}",
        title=title or f"Poste {ext_id}",
        company=company or f"Entreprise {ext_id}",
        description="Description complète d'une annonce de test pour vérifier les compétences.",
        content_hash=uuid.uuid4().hex,
        status=status,
        deadline=deadline,
    )
    s.add(o)
    s.flush()

    if breakdown is not None or ats_keywords is not None or hard_filter_reason is not None:
        bd = {} if breakdown is None else breakdown
        kws = [] if ats_keywords is None else ats_keywords
        if total is None:
            ex = explain(SimpleNamespace(total=0, breakdown=bd, ats_keywords=kws))
            total = 0 if ex is None else ex["calcule"]
        o.score = Score(
            total=total,
            breakdown=bd,
            ats_keywords=kws,
            red_flags=[],
            hard_filter_reason=hard_filter_reason,
            model="filtre_dur" if hard_filter_reason and not bd else "fake",
        )
    if creer_appli:
        o.application = Application(cv_json={}, letter_json={})
    if historique is not None:
        for fr, to, note in historique:
            o.history.append(StatusHistory(from_status=fr, to_status=to, note=note))
    elif status == OfferStatus.REJECTED and total is not None and not hard_filter_reason:
        o.history.append(StatusHistory(
            from_status=OfferStatus.SCORED,
            to_status=OfferStatus.REJECTED,
            note=f"score {total} < seuil 70",
        ))
    s.flush()
    return o


def test_cle_et_hors_competence():
    assert CP.cle("KPI") == CP.cle("KPIs") == "kpi"
    assert CP.cle("AI") == CP.cle("IA") == CP.cle("intelligence artificielle") == "ia"
    assert CP.cle("Partnerships") == CP.cle("partenariats") == CP.cle("partenariat") == "partenariat"
    assert CP.cle("CRM") == CP.cle("Customer Relationship Management") == "crm"
    assert CP.cle("   ") == ""

    ecartes = [
        "Anglais courant",
        "English",
        "Allemand",
        "bac",
        "bac +5",
        "Bac+5",
        "Master Marketing",
        "MBA",
        "BTS",
        "Diplôme d'ingénieur",
        "École de commerce",
        "5 ans",
        "3 years",
        "Bachelor's degree",
        "Growth Manager",
        "Product Owner",
        "Data Engineer",
        "Ingénieur logiciel",
        "Responsable acquisition",
        "Directeur marketing",
        "Directrice commerciale",
        "Marketing Director",
        "Consultant SEO",
        "Consultante CRM",
        "Web Developer",
        "Développeur Python",
        "SEA Specialist",
        "Spécialiste data",
        "Chief Growth Officer",
        "Co-founder",
        "Growth Hacker",
        "Digital Marketer",
        "Marketing Associate",
        "Data Analyst",
        "Assistant marketing",
        "Alternant",
        "Stagiaire",
        "Head of Growth",
        "Chef de projet",
        "Chargé de marketing",
        "Chargé d'acquisition",
        "Chargé(e) de projet",
        "x" * 61,
        "",
    ]
    for terme in ecartes:
        assert CP.hors_competence(terme), f"devrait être écarté : {terme!r}"

    gardes = [
        "Google Tag Manager",
        "Google Ad Manager",
        "Meta Ads Manager",
        "Campaign Manager 360",
        "Meta Business Manager",
        "Scrum Master",
        "SQL",
        "Python",
        "Salesforce",
        "KPI",
        "x" * 60,
    ]
    for terme in gardes:
        assert not CP.hors_competence(terme), f"devrait être gardé : {terme!r}"


def test_lead_est_un_poste_pas_lead_generation():
    assert CP.hors_competence("Marketing Lead")
    assert not CP.hors_competence("Lead generation")


def test_prouve_rapide_identique_a_la_regle_complete():
    """Le raccourci de `prouve` rend exactement le résultat de proven_composite."""
    p = CP.Profil(corpus="b2b saas crm tpe pme ia google ads", competences={"b2b", "saas", "crm", "ia"}, cles=set())
    for t in ("B2B SaaS", "TPE/PME", "AI", "SQL", "Google Ads", "CRM & SQL", "software as a service", "SaaS CRM B2B",
              "intelligence artificielle", "growth"):
        assert CP.prouve(t, p) == CP.proven_composite(t, p.corpus, p.competences), t


def test_recalculer_ne_baisse_jamais(session):
    """Note donnée avec d'anciens poids, plus haute que le calcul actuel : elle ne baisse pas."""
    dims = {d: {"note": 5, "justification": ""} for d in ScoringResult.DIMENSIONS}
    o = Offer(source="manual", external_id="vieux-poids", url="https://example.org/v", title="Growth", company="Vieux",
              description="x", content_hash="vieux-poids", status=OfferStatus.APPLIED)
    o.score = Score(total=99, breakdown=dims, red_flags=[], model="test", ats_keywords=[
        {"terme": "Zorglub", "importance": "critique", "present_dans_profil": False, "preuve_profil": None}])
    session.add(o)
    session.flush()
    assert CP.recalculer(session, CP.profil_actuel(["Zorglub"])) == [{"id": o.id, "avant": 99, "apres": 99}]
    assert o.score.ats_keywords[0]["present_dans_profil"] is True


def test_profil_actuel_et_prouve():
    profil = CP.profil_actuel()
    assert CP.prouve("GA4", profil)
    assert CP.prouve("HubSpot", profil)
    assert CP.prouve("SEO / Zapier", profil)
    assert not CP.prouve("SQL", profil)
    assert not CP.prouve("Anglais", profil)

    profil_plus = CP.profil_actuel(en_plus=["SQL", "KPI"])
    assert CP.prouve("SQL", profil_plus)
    assert CP.prouve("KPIs", profil_plus)
    assert CP.prouve("SQL / GA4", profil_plus)


def test_plafonnees(session):
    # Plafond 65 effectif : brut 81 -> 65
    o_haut = _offre(
        session, "cap65-haut",
        breakdown=_breakdown(adequation=9, competences=6),
        ats_keywords=[
            _kw("GA4", present=True),
            _kw("SQL"), _kw("Python"), _kw("Snowflake"),
        ],
    )
    # Plafond 65 effectif : brut 73 -> 65 (créée avant ex-aequo)
    o_bas = _offre(
        session, "cap65-bas",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
    )
    # Plafond 65 effectif : brut 73 -> 65 (id plus grand -> triée avant o_bas)
    o_ex_aequo = _offre(
        session, "cap65-ex-aequo",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Airflow", "dbt"),
    )
    # Brut <= 65 : plafond non effectif
    _offre(
        session, "brut-65",
        breakdown=_breakdown(adequation=6, competences=4, seniorite=6, localisation=10, salaire=9, culture=8),
        ats_keywords=[_kw("GA4", present=True), _kw("SQL"), _kw("Python"), _kw("Snowflake")],
    )
    # Plafond 50 (adéquation <= 3) qui prime sur 65
    _offre(
        session, "cap50",
        breakdown=_breakdown(adequation=3, competences=8, seniorite=10, localisation=10, salaire=10, culture=10),
        ats_keywords=[_kw("GA4", present=True), _kw("SQL"), _kw("Python"), _kw("Snowflake")],
    )
    # Plafond 40 (localisation == 0) qui prime sur 65
    _offre(
        session, "cap40",
        breakdown=_breakdown(adequation=9, competences=8, seniorite=10, localisation=0, salaire=10, culture=10),
        ats_keywords=[_kw("GA4", present=True), _kw("SQL"), _kw("Python"), _kw("Snowflake")],
    )
    # Filtre dur sans notation et filtre dur post-notation
    _offre(session, "filtre-dur", breakdown={}, ats_keywords=[], total=0, hard_filter_reason="Titre exclu (« stage »)")
    _offre(
        session, "filtre-post",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        hard_filter_reason="Contrat refusé (Stage)",
    )
    # Candidature spontanée (pas les 6 dimensions -> explain None)
    _offre(session, "spontanee", breakdown={"note": 5}, ats_keywords=[], total=95)
    # Sans plafond (exactement la moitié des critiques manquantes)
    _offre(
        session, "sans-plafond",
        breakdown=_breakdown(),
        ats_keywords=[_kw("GA4", present=True), _kw("HubSpot", present=True), _kw("SQL"), _kw("Python")],
    )

    liste = CP.plafonnees(session)
    assert [p.offer_id for p in liste] == [o_haut.id, o_ex_aequo.id, o_bas.id]
    assert liste[0].note == 65
    assert liste[0].sans_plafond == 81
    assert liste[0].critiques == 4
    assert liste[0].manquants == ["SQL", "Python", "Snowflake"]
    assert liste[0].statut == OfferStatus.REJECTED


def test_propositions():
    profil = CP.profil_actuel()
    p1 = CP.Plafonnee(1, "A1", "E1", OfferStatus.REJECTED, 65, 80, ["KPI", "SQL", "Growth Manager"], 4)
    p2 = CP.Plafonnee(2, "A2", "E2", OfferStatus.REJECTED, 65, 79, ["KPIs", "KPIs", "Python"], 4)
    p3 = CP.Plafonnee(3, "A3", "E3", OfferStatus.REJECTED, 65, 78, ["KPIs", "Airflow", "Snowflake"], 4)
    p4 = CP.Plafonnee(4, "A4", "E4", OfferStatus.REJECTED, 65, 77, ["KPIs", "Mixpanel", "Braze", "Amplitude"], 4)
    # Déjà débloquée par le profil (GA4 + HubSpot prouvés -> 1 manquant <= 2) : ignorée
    p5 = CP.Plafonnee(5, "A5", "E5", OfferStatus.REJECTED, 65, 76, ["GA4", "HubSpot", "Terraform"], 4)
    # Deux annonces où il faut 3 compétences pour lever le plafond (utilité 1/3 chacune -> 2/3 < 1)
    p6 = CP.Plafonnee(
        6, "A6", "E6", OfferStatus.REJECTED, 65, 75,
        ["dbt", "Kafka", "Spark", "Hadoop", "Scala", "Rust"], 6,
    )
    p7 = CP.Plafonnee(
        7, "A7", "E7", OfferStatus.REJECTED, 65, 74,
        ["dbt", "Flink", "Presto", "Trino", "Hive", "Iceberg"], 6,
    )

    props = CP.propositions([p1, p2, p3, p4, p5, p6, p7], profil, decidees={"sql"})
    par_cle = {p.cle: p for p in props}

    assert "sql" not in par_cle                  # choix déjà fait absent
    assert "terraform" not in par_cle            # p5 ignorée (déjà <= moitié)
    assert all("manager" not in p.cle for p in props)

    # Regroupement KPI / KPIs : « KPIs » apparaît dans 3 annonces (1 fois par annonce) contre 1 pour « KPI »
    assert props[0].cle == "kpi"
    assert props[0].terme == "KPIs"
    assert props[0].annonces == 4
    assert props[0].utilite == pytest.approx(3.5)
    assert [ex.offer_id for ex in props[0].exemples] == [1, 2, 3]

    # Utilité 1.0 (1 annonce, besoin 1) passe avant utilité 2/3 (2 annonces, besoin 3)
    ordre = [p.cle for p in props]
    assert ordre.index("python") < ordre.index("dbt")
    assert ordre.index("airflow") < ordre.index("python") < ordre.index("snowflake")
    assert par_cle["dbt"].annonces == 2
    assert par_cle["dbt"].utilite == pytest.approx(2.0 / 3.0)

    # Validation en attente (en_plus) : lève le plafond de p2, donc Python disparaît aussi
    props_apres = CP.propositions([p2], CP.profil_actuel(en_plus=["KPI"]), decidees={"kpi"})
    assert props_apres == []


def test_choix_enregistrer_lire_oublier():
    assert CP.lire_choix() == {"oui": {}, "non": {}, "dernier": None}

    CP.choix_path().write_text("{json invalide", encoding="utf-8")
    assert CP.lire_choix() == {"oui": {}, "non": {}, "dernier": None}

    CP.enregistrer({"sql": ("SQL", "oui"), "python": ("Python", "non")})
    assert CP.lire_choix() == {"oui": {"sql": "SQL"}, "non": {"python": "Python"}, "dernier": None}

    CP.enregistrer({"sql": ("SQL", "non")})
    assert CP.lire_choix() == {"oui": {}, "non": {"python": "Python", "sql": "SQL"}, "dernier": None}

    CP.oublier("sql")
    assert CP.lire_choix() == {"oui": {}, "non": {"python": "Python"}, "dernier": None}


def test_recalculer_tous_statuts_et_persistance(session):
    statuts = [
        (OfferStatus.REJECTED, False, [(OfferStatus.SCORED, OfferStatus.REJECTED, "score 65 < seuil 70")]),
        (OfferStatus.DRAFT_READY, True, [(OfferStatus.SCORED, OfferStatus.DRAFT_READY, "brouillon prêt")]),
        (OfferStatus.APPLIED, True, [(OfferStatus.APPROVED, OfferStatus.APPLIED, "envoyée")]),
        (OfferStatus.EMPLOYER_REJECTED, True, [(OfferStatus.APPLIED, OfferStatus.EMPLOYER_REJECTED, "refus reçu")]),
    ]
    offres_statuts: list[tuple[Offer, OfferStatus, bool, list[str]]] = []
    for i, (st, appli, hist) in enumerate(statuts):
        o = _offre(
            session, f"st-{i}",
            status=st,
            breakdown=_breakdown(),
            ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
            historique=hist,
            creer_appli=appli,
        )
        assert o.score.total == 65
        offres_statuts.append((o, st, appli, [n for _, _, n in hist]))

    # Annonce sans la compétence : ne doit pas bouger
    o_autre = _offre(
        session, "sans-sql",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("Airflow", "Snowflake", "dbt"),
    )
    # Filtre dur : ignoré
    o_dur = _offre(session, "filtre-dur", breakdown={}, ats_keywords=[], total=0, hard_filter_reason="Titre exclu")
    # Mot-clé secondaire prouvé : ats_keywords mis à jour sans toucher à competences_stack
    o_sec = _offre(
        session, "secondaire",
        status=OfferStatus.SCORED,
        breakdown=_breakdown(competences=8),
        ats_keywords=[_kw("GA4", present=True), _kw("SQL", importance="secondaire", present=False)],
    )
    # Note IA déjà à 10 : pas de phrase « Note relevée de 10 à 10 »
    o_dix = _offre(
        session, "note-dix",
        status=OfferStatus.SCORED,
        breakdown=_breakdown(competences=10, justif_comp="Excellent profil."),
        ats_keywords=[_kw("GA4", present=True), _kw("HubSpot", present=True), _kw("SQL", present=False)],
    )
    session.commit()

    profil = CP.profil_actuel(en_plus=["SQL"])

    # Simulation : même retour, aucune modification en mémoire ni en base
    sim = CP.recalculer(session, profil, simuler=True)
    par_id_sim = {r["id"]: r for r in sim}
    assert set(par_id_sim) == {o.id for o, *_ in offres_statuts} | {o_sec.id, o_dix.id}
    assert o_autre.id not in par_id_sim and o_dur.id not in par_id_sim
    for o, *_ in offres_statuts:
        assert par_id_sim[o.id] == {"id": o.id, "avant": 65, "apres": 78}
        assert o.score.total == 65
        assert "note_ia" not in o.score.breakdown["competences_stack"]

    # Recalcul réel, puis relecture complète depuis SQLite après commit + expire_all
    res = CP.recalculer(session, profil, simuler=False)
    assert res == sim
    session.commit()
    session.expire_all()

    for o_orig, st_attendu, appli_attendue, notes_attendues in offres_statuts:
        o = session.get(Offer, o_orig.id)
        assert o.status == st_attendu
        assert [h.note for h in o.history] == notes_attendues
        assert o.score.hard_filter_reason is None
        assert (o.application is not None) is appli_attendue
        assert o.score.total == 78

        cs = o.score.breakdown["competences_stack"]
        assert cs["note"] == 6
        assert cs["note_ia"] == 4
        assert cs["justification_ia"] == "Manque plusieurs compétences clés."
        assert cs["ajoutees"] == ["SQL"]
        assert cs["justification"] == (
            "Manque plusieurs compétences clés. Note relevée de 4 à 6 : compétences validées (SQL)."
        )
        kw_sql = next(k for k in o.score.ats_keywords if k["terme"] == "SQL")
        assert kw_sql["present_dans_profil"] is True
        assert kw_sql["preuve_profil"] == "competences"

    o_autre_re = session.get(Offer, o_autre.id)
    assert o_autre_re.score.total == 65
    assert "note_ia" not in o_autre_re.score.breakdown["competences_stack"]

    o_dur_re = session.get(Offer, o_dur.id)
    assert o_dur_re.score.total == 0
    assert o_dur_re.score.hard_filter_reason == "Titre exclu"

    o_sec_re = session.get(Offer, o_sec.id)
    assert o_sec_re.score.total == 83
    assert "ajoutees" not in o_sec_re.score.breakdown["competences_stack"]
    kw_sec = next(k for k in o_sec_re.score.ats_keywords if k["terme"] == "SQL")
    assert kw_sec["present_dans_profil"] is True and kw_sec["preuve_profil"] == "competences"

    o_dix_re = session.get(Offer, o_dix.id)
    assert o_dix_re.score.breakdown["competences_stack"]["note"] == 10
    assert o_dix_re.score.breakdown["competences_stack"]["justification"] == "Excellent profil."

    # Idempotent : un second passage renvoie une liste vide
    assert CP.recalculer(session, profil) == []


def test_recalculer_deux_passages_egal_un_passage(session):
    o_deux = _offre(
        session, "deux-passages",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
    )
    session.commit()

    # Premier passage : SQL uniquement (note 4 -> 6, total 65 -> 78)
    r1 = CP.recalculer(session, CP.profil_actuel(en_plus=["SQL"]))
    assert r1 == [{"id": o_deux.id, "avant": 65, "apres": 78}]
    session.commit()

    # Seconde annonce identique au départ, qui recevra SQL et Python en un seul passage
    o_un = _offre(
        session, "un-passage",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
    )
    session.commit()

    # Deuxième passage : SQL + Python
    r2 = CP.recalculer(session, CP.profil_actuel(en_plus=["SQL", "Python"]))
    assert {r["id"]: r for r in r2} == {
        o_deux.id: {"id": o_deux.id, "avant": 78, "apres": 83},
        o_un.id: {"id": o_un.id, "avant": 65, "apres": 83},
    }
    session.commit()
    session.expire_all()

    s_deux = session.get(Offer, o_deux.id).score
    s_un = session.get(Offer, o_un.id).score
    assert s_deux.total == s_un.total == 83
    assert s_deux.breakdown == s_un.breakdown
    assert s_deux.ats_keywords == s_un.ats_keywords
    assert s_deux.breakdown["competences_stack"]["note_ia"] == 4
    assert s_deux.breakdown["competences_stack"]["ajoutees"] == ["SQL", "Python"]


def test_terminer_a_rediger_et_rediger(session, profil_sauvegarde):
    maintenant = datetime.now(timezone.utc)

    # Éligible (note finale 81, pas de date limite)
    o_haut = _offre(
        session, "ok-haut",
        breakdown=_breakdown(adequation=9, competences=4),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
    )
    # Éligible (note finale 78, date limite future)
    o_futur = _offre(
        session, "ok-futur",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        deadline=maintenant + timedelta(days=5),
    )
    # Exclue : rejet manuel
    o_manuel = _offre(
        session, "rejet-manuel",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        historique=[(OfferStatus.SCORED, OfferStatus.REJECTED, "Pas intéressé")],
    )
    # Exclue : date limite passée
    o_expiree = _offre(
        session, "expiree",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        deadline=maintenant - timedelta(days=2),
    )
    # Exclue : hard_filter_reason présent
    _offre(
        session, "hard-filter",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        hard_filter_reason="Contrat refusé (Stage)",
        historique=[(OfferStatus.SCORED, OfferStatus.REJECTED, "Contrat refusé (Stage)")],
    )
    # Exclue : reste sous le seuil (55 -> 60 < 70)
    _offre(
        session, "sous-seuil",
        breakdown=_breakdown(adequation=5, competences=4, seniorite=6, localisation=8, salaire=6, culture=6),
        ats_keywords=[
            _kw("GA4", present=True), _kw("HubSpot", present=True),
            _kw("SEO", present=True), _kw("Klaviyo", present=True),
            _kw("SQL", present=False),
        ],
    )
    # Exclue : candidature déjà existante
    _offre(
        session, "deja-appli",
        breakdown=_breakdown(),
        ats_keywords=_critiques_5("SQL", "Python", "Snowflake"),
        creer_appli=True,
    )
    session.commit()

    CP.enregistrer({"sql": ("SQL", "oui"), "rust": ("Rust", "non")})
    dernier = CP.terminer(session)

    assert dernier["ajoutees"] == ["SQL"]
    assert dernier["revues"] == 7
    assert dernier["montees"] == 7
    assert dernier["seuil"] == 6
    assert datetime.fromisoformat(dernier["le"]).tzinfo is not None
    assert "SQL" in get_profile().competences.hard

    choix = CP.lire_choix()
    assert choix["oui"] == {}
    assert choix["non"] == {"rust": "Rust"}
    assert choix["dernier"] == dernier

    eligibles = CP.a_rediger(session)
    assert [o.id for o in eligibles] == [o_haut.id, o_futur.id]

    faites = CP.rediger(session, [o_haut.id, o_manuel.id, o_expiree.id, 999999])
    assert faites == [o_haut.id]
    assert CP.rediger(session, []) == []

    session.expire_all()
    o_haut_re = session.get(Offer, o_haut.id)
    assert o_haut_re.status == OfferStatus.SCORED
    assert o_haut_re.history[-1].note == "compétences validées : candidature à rédiger"
    assert session.get(Offer, o_manuel.id).status == OfferStatus.REJECTED
    assert session.get(Offer, o_expiree.id).status == OfferStatus.REJECTED
    assert session.get(Offer, o_futur.id).status == OfferStatus.REJECTED


def test_routes_competences(web_db, profil_sauvegarde, monkeypatch):
    from app.worker import tasks

    appels_redaction: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        tasks.write_draft,
        "delay",
        lambda oid, force=False: appels_redaction.append((oid, force)),
    )

    client = TestClient(app)

    # 1. Page vide : 200, lien actif dans le menu, bornes de `debut`
    r_vide = client.get("/competences")
    assert r_vide.status_code == 200
    assert '<a href="/competences" aria-current="page">Compétences</a>' in r_vide.text
    assert "Aucune compétence à vérifier pour l’instant" in r_vide.text
    assert client.get("/competences?debut=-5").status_code == 200
    assert client.get("/competences?debut=999").status_code == 200

    # 2. Deux annonces plafonnées à 65, dont un terme contenant du HTML
    xss = "<script>alert(1)</script>"
    with web_db() as s:
        o1 = _offre(
            s, "web-1",
            breakdown=_breakdown(),
            ats_keywords=_critiques_5("SQL", "Python", xss),
        )
        o2 = _offre(
            s, "web-2",
            breakdown=_breakdown(),
            ats_keywords=_critiques_5("SQL", "Snowflake", "Airflow"),
        )
        s.commit()
        o1_id, o2_id = o1.id, o2.id

    # Page remplie : HTML échappé et pagination bornée
    r_remplie = client.get("/competences")
    assert r_remplie.status_code == 200
    assert "2 annonces sont bloquées à 65" in r_remplie.text
    assert "Lot de 1 à 5 sur 5" in r_remplie.text
    assert xss not in r_remplie.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r_remplie.text

    monkeypatch.setattr(CW, "LOT", 2)
    r_lot1 = client.get("/competences?debut=-3")
    assert r_lot1.status_code == 200
    assert "Lot de 1 à 2 sur 5" in r_lot1.text
    assert 'formaction="/competences/suite"' in r_lot1.text
    r_dernier_lot = client.get("/competences?debut=4")
    assert "Lot de 5 à 5 sur 5" in r_dernier_lot.text
    assert 'formaction="/competences/suite"' not in r_dernier_lot.text
    assert "Lot de 1 à 2 sur 5" in client.get("/competences?debut=50").text
    monkeypatch.setattr(CW, "LOT", 20)

    # 3. Enregistrement d'un lot : choix valides enregistrés, clé inconnue et verdict invalide ignorés
    r_suite = client.post(
        "/competences/suite",
        data={
            "debut": "0",
            "lot": ["sql", "python", "snowflake", "cle_inconnue"],
            "choix:sql": "oui",
            "choix:python": "non",
            "choix:cle_inconnue": "oui",
            "choix:snowflake": "peut-etre",
        },
        follow_redirects=False,
    )
    assert r_suite.status_code == 303
    assert r_suite.headers["location"] == "/competences?debut=1#verifier"
    assert CP.lire_choix()["oui"] == {"sql": "SQL"}
    assert CP.lire_choix()["non"] == {"python": "Python"}
    assert appels_redaction == []

    r_attente = client.get("/competences")
    assert "Terminer et reprendre les notes" in r_attente.text
    assert "Validées, en attente" in r_attente.text
    assert "Compétences écartées (1)" in r_attente.text

    # 4. Revoir : efface le choix enregistré et redirige en 303
    r_revoir = client.post("/competences/revoir", data={"cle": "python"}, follow_redirects=False)
    assert r_revoir.status_code == 303
    assert r_revoir.headers["location"] == "/competences#verifier"
    assert CP.lire_choix()["non"] == {}
    assert appels_redaction == []

    # 5. Terminer : ajoute au profil, reprend les notes, redirige en 303, sans appeler write_draft
    r_term = client.post("/competences/terminer", data={}, follow_redirects=False)
    assert r_term.status_code == 303
    assert r_term.headers["location"] == "/competences?message=repris#resultat"
    assert appels_redaction == []

    r_res = client.get("/competences?message=repris")
    assert r_res.status_code == 200
    assert "Notes reprises : 2 annonces revues," in r_res.text
    assert "2 ont monté," in r_res.text
    assert "2 passent le seuil de 70." in r_res.text
    assert "Au-dessus du seuil maintenant" in r_res.text
    assert f'name="offre" value="{o1_id}" checked' in r_res.text
    assert f'name="offre" value="{o2_id}" checked' in r_res.text

    # 6. Rédiger : appelle write_draft.delay(oid, force=True) uniquement pour l'offre choisie
    r_red = client.post(
        "/competences/rediger",
        data={"offre": [str(o1_id), "999999", "pas_un_entier"]},
        follow_redirects=False,
    )
    assert r_red.status_code == 303
    assert r_red.headers["location"] == "/competences?message=redaction&n=1#resultat"
    assert appels_redaction == [(o1_id, True)]

    r_red_page = client.get("/competences?message=redaction&n=1")
    assert r_red_page.status_code == 200
    assert "Rédaction lancée pour 1 candidature." in r_red_page.text

    with web_db() as s:
        assert s.get(Offer, o1_id).status == OfferStatus.SCORED
        assert s.get(Offer, o2_id).status == OfferStatus.REJECTED


def _score_mots(*mots):
    return SimpleNamespace(score=SimpleNamespace(ats_keywords=[
        {"terme": t, "importance": i, "present_dans_profil": False, "preuve_profil": None} for t, i in mots]))


def test_competences_manquantes_sans_faux_manques():
    """Fiche et bouton Telegram : ni intitulé de poste, ni diplôme, ni mot secondaire, ni compétence écartée."""
    from app.api.main import _missing_skills
    o = _score_mots(("Brand Partnerships Manager", "critique"), ("bac +5", "critique"), ("Zorglub", "critique"),
                    ("Écartix", "critique"), ("Annual team retreat", "secondaire"), ("Google Tag Manager", "critique"))
    CP.enregistrer({CP.cle("Écartix"): ("Écartix", "non")})
    assert [k["terme"] for k in _missing_skills(o)] == ["Zorglub", "Google Tag Manager"]
    assert len(_missing_skills(o, tout=True)) == 6


def test_avertissement_cv_ignore_les_intitules_de_poste():
    from app.agents.writer import WriterAgent
    w = WriterAgent.__new__(WriterAgent)
    w.profile, w._lang = get_profile(), "fr"
    cv = SimpleNamespace(titre_cv="", accroche="", competences_mises_en_avant=[], experiences=[])
    o = _score_mots(("Community Growth Manager", "critique"), ("Zorglub", "critique"), ("Japonais courant", "critique"))
    warns = w.coverage_warnings(o, cv)
    assert len(warns) == 2 and "Zorglub" in warns[0] and "Japonais" in warns[1]


def test_hors_competence_salaires_lieux_contrats_avantages_et_vraies_competences():
    ecartes = [
        # Montants et rémunération
        "40 k €",
        "55 k€",
        "€100M+ in revenues",
        "$120k",
        "£50,000",
        "36000.0 Euros à 45000.0 Euros",
        "Base Salary: 50k",
        "salaire",
        "Bonus / Commissions: 10%",
        "bonus",
        "onboarding commissions",
        "equity-based",
        "BSPCE",
        # Contrat et rythme
        "CDI",
        "CDD",
        "alternance",
        "stage",
        "intérim",
        "freelance",
        "remote",
        "full remote",
        "Remote (Europe)",
        "télétravail",
        "hybride",
        "hybrid",
        "remote-first",
        "temps plein",
        "full-time",
        # Lieux
        "Paris",
        "Paris 17e Arrondissement",
        "France & EU",
        "South Europe",
        # Avantages
        "Paid paternal and maternal leave",
        "Annual team retreat",
        "tickets restaurant",
        "mutuelle",
        "congés",
        # Tailles d'équipe
        "équipe de 6 chefs de projets",
        "team of 12",
        # Formules vagues, permis, mentions légales
        "expérience confirmée",
        "Confirmé / Senior",
        "Proven Track Record",
        "track record",
        "expérience significative",
        "Permis B obligatoire",
        "terms of service",
    ]
    for terme in ecartes:
        assert CP.hors_competence(terme), f"devrait être écarté : {terme!r}"

    gardes = [
        "Décommissionnement",
        "Ticketsystem",
        "architecture hybride",
        "recherche hybride",
        "création de valeur mutuelle",
        "VP Growth Europe",
        "European marketing strategy",
        "budget management",
        "Remote team management",
        "early-stage startup",
        "management d'équipe",
        "Stage management",
        "SQL",
        "n8n",
        "B2B",
        "LTV",
        "ROI",
        "Pricing",
        "Account-Based Marketing",
        "Google Tag Manager",
    ]
    for terme in gardes:
        assert not CP.hors_competence(terme), f"devrait être gardé : {terme!r}"


def test_nom_de_l_entreprise_et_propositions():
    assert CP.nom_de_l_entreprise("Coactis Santé", "Coactis Santé")
    assert CP.nom_de_l_entreprise("Brevo", "Brevo SAS")
    assert not CP.nom_de_l_entreprise("Brevo", "Autre Entreprise")
    assert not CP.nom_de_l_entreprise("Confidentiel", "Confidentiel")
    assert not CP.nom_de_l_entreprise("Entreprise non précisée", "Entreprise non précisée")
    assert not CP.nom_de_l_entreprise("SQL", None)
    assert not CP.nom_de_l_entreprise("", "Brevo")

    profil = CP.profil_actuel()
    p_coactis = CP.Plafonnee(
        1, "Growth", "Coactis Santé", OfferStatus.REJECTED, 65, 80,
        ["Coactis Santé", "40 k €", "Paris", "Alternance", "SQL"], 6,
    )
    p_brevo = CP.Plafonnee(
        2, "Growth", "Brevo SAS", OfferStatus.REJECTED, 65, 79,
        ["Brevo", "Python", "Airflow"], 4,
    )
    p_autre = CP.Plafonnee(
        3, "CRM", "Autre Entreprise", OfferStatus.REJECTED, 65, 78,
        ["Brevo", "Snowflake", "dbt"], 4,
    )

    props = CP.propositions([p_coactis, p_brevo, p_autre], profil, decidees=set())
    par_cle = {p.cle: p for p in props}

    assert CP.cle("Coactis Santé") not in par_cle
    assert CP.cle("Paris") not in par_cle
    assert CP.cle("Alternance") not in par_cle
    assert "sql" in par_cle
    # Brevo est ignoré sur sa propre offre mais reste proposé lorsqu'il est demandé par une autre entreprise
    assert "brevo" in par_cle
    assert par_cle["brevo"].annonces == 1
    assert [ex.offer_id for ex in par_cle["brevo"].exemples] == [3]


def test_missing_skills_ignore_nom_de_l_entreprise():
    from app.api.main import _missing_skills

    o = _score_mots(
        ("Coactis Santé", "critique"),
        ("Brevo", "critique"),
        ("40 k €", "critique"),
        ("Paris", "critique"),
        ("SQL", "critique"),
    )
    o.company = "Coactis Santé"
    assert [k["terme"] for k in _missing_skills(o)] == ["Brevo", "SQL"]
    assert [k["terme"] for k in _missing_skills(o, tout=True)] == [
        "Coactis Santé", "Brevo", "40 k €", "Paris", "SQL",
    ]

    # Un objet sans attribut `company` reste géré sans erreur
    sans_entreprise = _score_mots(("Coactis Santé", "critique"), ("SQL", "critique"))
    assert [k["terme"] for k in _missing_skills(sans_entreprise)] == ["Coactis Santé", "SQL"]


def test_consigne_scorer_interdit_les_fausses_competences():
    from app.agents.scorer import PROMPT

    debut = PROMPT.index("# MOTS-CLÉS ATS")
    fin = PROMPT.index("# RED FLAGS")
    rubrique = PROMPT[debut:fin]
    assert "Je maîtrise X" in rubrique
    assert "N'extrais JAMAIS" in rubrique
    assert "salaire" in rubrique
    assert "nom de l'entreprise" in rubrique
    assert "proven track record" in rubrique
