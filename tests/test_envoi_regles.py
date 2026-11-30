"""Lot B : une candidature par entreprise, plafond qui monte, étalement, rebonds, dates limites."""
from datetime import datetime, timedelta, timezone

import pytest

from app import suivi
from app.agents import autopilot
from app.agents.alerts import parse_job_page
from app.agents.scorer import ScorerAgent
from app.models import Application, Offer, OfferStatus, Score, SentEmail
from tests.conftest import FakeLLM, good_scoring

MARDI_10H = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
CFG = autopilot.DEFAULTS | {"actif": True, "score_min": 80, "max_par_jour": 20, "delai_annulation_minutes": 0}


@pytest.fixture(autouse=True)
def profil_reel(monkeypatch):
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)


def _draft(session, company="Kerlab", email="rh@kerlab.fr", **fields) -> Offer:
    o = Offer(source="manual", external_id=f"{company}-{fields.get('title', 'x')}-{len(session.new)}",
              url="https://example.org", title=fields.pop("title", "Growth Manager"), company=company,
              location="Rennes", description="x" * 400, contact_email=email,
              content_hash=Offer.compute_hash(company, "Growth", "Rennes"), **fields)
    session.add(o)
    session.flush()
    o.score = Score(total=90, breakdown={}, ats_keywords=[], red_flags=[])
    o.application = Application(cv_json={}, letter_json={})
    o.set_status(OfferStatus.SCORED)
    o.set_status(OfferStatus.DRAFT_READY)
    session.flush()
    return o


def _applied(session, company, days_ago, email="rh@kerlab.fr") -> Offer:
    o = _draft(session, company, email, title=f"Ancienne {days_ago}")
    o.set_status(OfferStatus.APPROVED)
    o.set_status(OfferStatus.APPLIED)
    o.application.applied_at = MARDI_10H - timedelta(days=days_ago)
    session.flush()
    return o


def test_nom_d_entreprise_normalise():
    assert suivi.company_key("Alan SAS") == suivi.company_key("alan") == suivi.company_key("Alan France") == "alan"
    assert suivi.company_key("Kerlab Technologies") == "kerlab"


def test_une_seule_candidature_par_entreprise(session):
    _applied(session, "Kerlab SAS", days_ago=10)
    o = _draft(session, "Kerlab")
    assert autopilot.maybe_auto_approve(session, o, CFG, MARDI_10H) == "meme_entreprise"
    assert autopilot.maybe_auto_approve(session, o, CFG | {"delai_meme_entreprise_jours": 5}, MARDI_10H) == "email"


def test_message_et_notification_meme_entreprise(session, monkeypatch):
    monkeypatch.setattr(autopilot, "config", lambda: CFG)
    _applied(session, "Kerlab", days_ago=3)
    o = _draft(session, "Kerlab", title="Head of Growth")
    notes = []
    assert autopilot.consider(session, o, CFG, MARDI_10H, notes.append) == "meme_entreprise"
    assert "Déjà une candidature récente chez Kerlab" in o.application.send_log
    assert any("Déjà candidat" in n for n in notes)


def test_plafond_qui_monte_chaque_semaine(session):
    c = CFG | {"max_par_jour": 20}
    assert suivi.email_cap(session, c, MARDI_10H)[0] == 5            # aucun email encore : 1re semaine
    suivi.record_sent(session, None, "a@x.fr", "s", "<1@x>", when=MARDI_10H - timedelta(days=15))
    cap, why = suivi.email_cap(session, c, MARDI_10H)
    assert cap == 15 and "semaine 3" in why
    assert suivi.email_cap(session, c | {"montee_en_charge": {"actif": False}}, MARDI_10H)[0] == 20


def test_plafond_divise_si_rebonds(session):
    for i in range(10):
        e = suivi.record_sent(session, None, f"r{i}@x.fr", "s", f"<{i}@x>", when=MARDI_10H - timedelta(days=30 if i == 0 else 1))
        if i in (1, 2):
            e.bounced_at = MARDI_10H
    session.flush()
    cap, why = suivi.email_cap(session, CFG | {"max_par_jour": 20}, MARDI_10H)
    assert cap == 10 and "rebonds" in why


def test_budget_epuise_bloque_l_envoi_email(session):
    for i in range(5):
        suivi.record_sent(session, None, f"r{i}@x.fr", "s", f"<b{i}@x>", when=MARDI_10H - timedelta(minutes=30))
    o = _draft(session, "Nouvelle")
    assert autopilot.maybe_auto_approve(session, o, CFG, MARDI_10H) == "plafond"


def test_etalement(session):
    c = CFG | {"espacement_minutes": 20}
    assert suivi.spacing_ok(session, c, MARDI_10H)
    suivi.record_sent(session, None, "a@x.fr", "s", "<e@x>", when=MARDI_10H - timedelta(minutes=5))
    assert not suivi.spacing_ok(session, c, MARDI_10H)
    assert suivi.spacing_ok(session, c, MARDI_10H + timedelta(minutes=16))


def test_adresse_en_rebond_jamais_reutilisee(session):
    e = suivi.record_sent(session, None, "Faux@Kerlab.fr", "s", "<r@x>", when=MARDI_10H - timedelta(days=2))
    e.bounced_at = MARDI_10H
    session.flush()
    o = _draft(session, "Autre", email="faux@kerlab.fr")
    assert autopilot.maybe_auto_approve(session, o, CFG, MARDI_10H) == "rebond"


def test_date_limite(session):
    assert suivi.parse_deadline("2026-12-15") == datetime(2026, 12, 15, 22, 59, tzinfo=timezone.utc)
    assert suivi.parse_deadline("15/12/2026") == suivi.parse_deadline("2026-12-15T10:00:00+01:00")
    assert suivi.parse_deadline("bientôt") is None
    o = _draft(session, "Tardive", deadline=MARDI_10H - timedelta(days=1))
    assert suivi.deadline_passed(o, MARDI_10H)
    assert autopilot.maybe_auto_approve(session, o, CFG, MARDI_10H) == "date_limite"
    o2 = _draft(session, "Pressee", deadline=MARDI_10H + timedelta(days=2))
    assert suivi.deadline_soon(o2, now=MARDI_10H)


def test_date_limite_lue_dans_la_fiche_et_dans_le_texte(session, offer):
    html = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Growth", "description": "x",'
            ' "hiringOrganization": {"name": "Kerlab"}, "validThrough": "2026-12-20T23:59"}</script>')
    assert parse_job_page(html)["deadline"] == "2026-12-20T23:59"
    d = good_scoring()
    d["infos_extraites"]["date_limite"] = "2026-12-18"
    ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    assert offer.deadline.date().isoformat() == "2026-12-18"


def test_journal_des_emails_a_l_envoi(session, monkeypatch):
    from app import mailer
    monkeypatch.setattr(mailer, "send", lambda msg: "<cand-1@x>")
    monkeypatch.setattr(autopilot, "send_by_email", lambda offer: "<cand-1@x>")
    o = _draft(session, "Journal")
    o.application.channel = "email"
    o.set_status(OfferStatus.APPROVED)
    assert autopilot.send_one(session, o, CFG, notify=lambda t: None) == "submitted"
    sent = session.query(SentEmail).filter_by(offer_id=o.id).one()
    assert sent.message_id == "<cand-1@x>" and sent.kind == "candidature" and sent.to_addr == "rh@kerlab.fr"
