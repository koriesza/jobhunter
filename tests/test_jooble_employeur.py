"""Jooble : recherche du formulaire de l'employeur dès le brouillon et rapprochement de titres plus souple."""
from datetime import timedelta
import uuid

from app.agents import ats_boards, enrich
from app.models import Application, Offer, OfferStatus, utcnow
from app.worker import runtime, tasks


def _draft(session, *, status=OfferStatus.DRAFT_READY, url="https://fr.jooble.org/desc/-1",
           apply_url=None, company="AssoConnect", title="Growth Manager",
           with_application=True, enrich_tried_at=None, ats_type=None) -> Offer:
    key = uuid.uuid4().hex
    o = Offer(
        source="jooble", external_id=key, url=url, apply_url=apply_url, ats_type=ats_type,
        title=title, company=company, location="Paris", description="Annonce complète. " * 20,
        content_hash=key, status=status, enrich_tried_at=enrich_tried_at,
    )
    if with_application:
        o.application = Application(cv_json={}, letter_json={})
    session.add(o)
    session.flush()
    return o


def test_title_variants():
    v1 = enrich.title_variants("Head of Studio | Agence Growth | Paris | 50K")
    assert "Head of Studio" in v1
    assert all("50k" not in v.lower() for v in v1)

    for titre in (
        "Growth Marketer 45-55k€",
        "Growth Marketer 45 – 55 k€",
        "Growth Marketer 45K-55K",
        "Growth Marketer 45 à 55 k€",
    ):
        vs = enrich.title_variants(titre)
        assert vs and all("45" not in v and "55" not in v for v in vs)

    for titre in ("Growth Marketer 40 000 €", "Growth Marketer 40000€"):
        vs = enrich.title_variants(titre)
        assert vs and all("40" not in v and "€" not in v for v in vs)

    assert enrich.title_variants("Web3 Growth Lead") == ["Web3 Growth Lead"]
    assert enrich.title_variants("Support Level 2") == ["Support Level 2"]
    assert enrich.title_variants("Dev Python - Django") == ["Dev Python - Django"]
    assert enrich.title_variants(None) == []
    assert enrich.title_variants("") == []


def test_best_match_titre_jooble():
    job = dict(title="Head of Studio", location="Paris", url="https://apply.workable.com/data-recrutement/j/1")
    board = ats_boards.Board("workable", "data-recrutement", "Data Recrutement", [job])
    offer = Offer(
        title="Head of Studio | Agence Growth | Paris | 50K",
        company="Data Recrutement",
        location="Paris",
    )
    assert enrich.best_match(offer, board) == job

    other = ats_boards.Board(
        "workable", "data-recrutement", "Data Recrutement",
        [dict(title="Data Engineer", location="Paris", url="https://apply.workable.com/data-recrutement/j/2")],
    )
    assert enrich.best_match(offer, other) is None


def test_direct_apply_filtre_want_utilise_title_sim(monkeypatch):
    job = dict(title="Head of Studio", location="Paris", url="https://apply.workable.com/data-recrutement/j/1")
    board = ats_boards.Board("workable", "data-recrutement", "Data Recrutement", [job])
    seen_want = {}

    def fake_fetch(ats, slug, want=None):
        seen_want["studio"] = want("Head of Studio")
        seen_want["other"] = want("Data Engineer")
        return board

    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: {"ats": "workable", "slug": "data-recrutement"})
    monkeypatch.setattr(ats_boards, "fetch_board", fake_fetch)

    offer = Offer(
        title="Head of Studio | Agence Growth | Paris | 50K",
        company="Data Recrutement",
        location="Paris",
        url="https://fr.jooble.org/desc/-1",
    )
    assert enrich.direct_apply(offer) == {
        "apply_url": "https://apply.workable.com/data-recrutement/j/1",
        "ats_type": "workable",
    }
    assert seen_want == {"studio": True, "other": False}


def test_link_employer_drafts_trouve(session, monkeypatch):
    o = _draft(session, url="https://fr.jooble.org/desc/-1", apply_url=None)
    monkeypatch.setattr(
        enrich,
        "direct_apply",
        lambda offer, cache=None: {"apply_url": "https://assoconnect.teamtailor.com/jobs/1", "ats_type": "teamtailor"},
    )

    res = enrich.link_employer_drafts(session)

    assert res == {"examinees": 1, "trouvees": 1}
    assert o.apply_url == "https://assoconnect.teamtailor.com/jobs/1"
    assert o.ats_type == "teamtailor"
    assert o.enrich_tried_at is not None
    assert o.status == OfferStatus.DRAFT_READY
    assert o.history and "formulaire de l'employeur trouvé" in o.history[-1].note


def test_link_employer_drafts_rien_trouve_puis_en_panne(session, monkeypatch):
    o1 = _draft(session, url="https://fr.jooble.org/desc/-10", apply_url=None)
    monkeypatch.setattr(enrich, "direct_apply", lambda offer, cache=None: None)

    res1 = enrich.link_employer_drafts(session)
    assert res1 == {"examinees": 1, "trouvees": 0}
    assert o1.apply_url is None
    assert o1.enrich_tried_at is not None
    assert o1.status == OfferStatus.DRAFT_READY

    o2 = _draft(session, url="https://fr.jooble.org/desc/-11", apply_url=None)

    def boom(offer, cache=None):
        raise RuntimeError("réseau en panne")

    monkeypatch.setattr(enrich, "direct_apply", boom)
    res2 = enrich.link_employer_drafts(session)
    assert res2 == {"examinees": 1, "trouvees": 0}
    assert o2.apply_url is None
    assert o2.enrich_tried_at is not None
    assert o2.status == OfferStatus.DRAFT_READY


def test_link_employer_drafts_delai_reessai(session, monkeypatch):
    now = utcnow()
    o = _draft(session, enrich_tried_at=now - timedelta(days=1))
    monkeypatch.setattr(
        enrich,
        "direct_apply",
        lambda offer, cache=None: {"apply_url": "https://assoconnect.teamtailor.com/jobs/1", "ats_type": "teamtailor"},
    )

    assert enrich.link_employer_drafts(session, now=now) == {"examinees": 0, "trouvees": 0}

    o.enrich_tried_at = now - timedelta(days=enrich.RETRY_DAYS + 1)
    session.flush()
    assert enrich.link_employer_drafts(session, now=now) == {"examinees": 1, "trouvees": 1}


def test_link_employer_drafts_ignorees(session, monkeypatch):
    _draft(session, url="https://fr.jooble.org/desc/-2", apply_url="https://jobs.lever.co/kerlab/1")
    _draft(session, status=OfferStatus.SCORED, url="https://fr.jooble.org/desc/-3", apply_url=None)
    _draft(session, company="", url="https://fr.jooble.org/desc/-4", apply_url=None)
    _draft(session, with_application=False, url="https://fr.jooble.org/desc/-5", apply_url=None)

    called = []
    monkeypatch.setattr(enrich, "direct_apply", lambda offer, cache=None: called.append(offer.id))

    assert enrich.link_employer_drafts(session) == {"examinees": 0, "trouvees": 0}
    assert called == []


def test_on_aggregator_et_planning(monkeypatch):
    assert enrich.on_aggregator(Offer(url="https://FR.JOOBLE.ORG/desc/-1", apply_url=None))
    assert enrich.on_aggregator(Offer(url="https://himalayas.app/companies/acme/jobs/1", apply_url=None))
    assert not enrich.on_aggregator(Offer(url="https://fr.jooble.org/desc/-1", apply_url="https://jobs.lever.co/acme/1"))
    assert not enrich.on_aggregator(Offer(url="https://jobs.ashbyhq.com/acme/1", apply_url=None))

    jobs = runtime.jobs()
    noms = [j.name for j in jobs]
    idx = noms.index("pilote automatique")
    assert noms[idx + 1] == "formulaires employeurs"
    job = jobs[idx + 1]
    assert job.fn is tasks.employer_links_tick
    assert job.minutes == {45}
    assert job.hours is None

    monkeypatch.setattr(enrich, "link_employer_drafts", lambda db: {"examinees": 0, "trouvees": 0})
    assert tasks.employer_links_tick() == {"examinees": 0, "trouvees": 0}
