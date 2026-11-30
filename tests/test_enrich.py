"""Offres partielles (Indeed) complétées par l'annonce de l'employeur."""
from datetime import timedelta

import pytest

from app.agents import ats_boards, enrich, sourcer
from app.agents.dedup import PARTIAL_MARK
from app.models import Offer, OfferStatus, Score, utcnow

FULL = "Vos missions : piloter l'acquisition payante, A/B tests, HubSpot, partenariats. " * 10
PARTIAL = f"{PARTIAL_MARK} — seules les informations de l'email d'alerte sont connues]\nIntitulé : Growth Manager H/F\nKerlab\nRennes (35)"


def board(*jobs):
    return ats_boards.Board("teamtailor", "kerlab", "Kerlab", list(jobs))


JOB = dict(id="g9", title="Growth Manager", url="https://kerlab.teamtailor.com/jobs/9",
           apply_url="https://kerlab.teamtailor.com/jobs/9", location="Rennes, France", description=FULL)


@pytest.fixture
def ats(monkeypatch):
    state = {"board": board(JOB), "detect": {"ats": "teamtailor", "slug": "kerlab"}}
    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: state["detect"])
    monkeypatch.setattr(ats_boards, "fetch_board", lambda a, s, want=None: state["board"])
    monkeypatch.setattr(ats_boards, "Cache", lambda *a, **k: None)
    return state


def _indeed(session, **kw):
    d = dict(source="alerte_indeed", external_id="jk1", url="https://fr.indeed.com/viewjob?jk=1", apply_url="https://fr.indeed.com/viewjob?jk=1",
             ats_type="indeed", title="Growth Manager H/F", company="Kerlab", location="Rennes (35)", description=PARTIAL)
    d.update(kw)
    return sourcer.upsert_offer(session, **d)


def test_offre_indeed_completee_avant_notation(session, ats):
    o = _indeed(session)
    ids = enrich.enrich_partial_offers(session)
    assert ids == [o.id]
    assert o.description == FULL and o.ats_type == "teamtailor"
    assert o.apply_url == "https://kerlab.teamtailor.com/jobs/9"       # candidature directe chez l'employeur
    assert o.status == OfferStatus.SCRAPED and o.enrich_tried_at is not None
    assert [x["source"] for x in o.other_sources] == ["teamtailor"]


def test_offre_deja_rejetee_par_le_score_est_renotee(session, ats):
    o = _indeed(session)
    o.score = Score(total=35, breakdown={}, ats_keywords=[], red_flags=[])
    o.set_status(OfferStatus.SCORED, "score 35")
    o.set_status(OfferStatus.REJECTED, "score 35 < seuil 75")
    session.flush()
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert o.status == OfferStatus.SCRAPED and o.score is None


def test_pas_de_correspondance_pas_de_changement(session, ats):
    ats["board"] = board({**JOB, "title": "Développeur Backend"}, {**JOB, "id": "g10", "location": "Lyon, France"})
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == []
    assert o.description == PARTIAL and o.ats_type == "indeed"
    # nouvel essai seulement dans quelques jours
    ats["board"] = board(JOB)
    assert enrich.enrich_partial_offers(session) == []
    o.enrich_tried_at = utcnow() - timedelta(days=enrich.RETRY_DAYS + 1)
    assert enrich.enrich_partial_offers(session) == [o.id]


def test_entreprise_sans_page_carrieres(session, ats):
    ats["detect"] = None
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == []
    assert o.description == PARTIAL


def test_entreprise_inconnue_ignoree(session, ats, monkeypatch):
    called = []
    monkeypatch.setattr(ats_boards, "detect", lambda *a, **k: called.append(a) or None)
    _indeed(session, company="Entreprise non précisée", content_hash="alerte_indeed:jk1")
    enrich.enrich_partial_offers(session)
    assert called == []


def test_offre_employeur_deja_en_base(session, ats):
    """La page carrières est suivie : l'offre de l'ATS est en base. L'alerte Indeed n'est pas recréée."""
    ats_offer = sourcer.upsert_offer(session, **ats_boards.to_offer_fields(board(JOB), JOB, company="Kerlab"))
    assert ats_offer and _indeed(session) is None
    assert session.query(Offer).count() == 1
