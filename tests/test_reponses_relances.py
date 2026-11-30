"""Lot C : réponses des recruteurs lues dans Gmail, rebonds, relance unique, compte rendu du matin."""
from datetime import datetime, timedelta, timezone

import pytest

from app import features, suivi
from app.agents import autopilot, inbox, recap, relances
from app.agents.inbox import Mail, run_inbox
from app.models import Application, InboxMessage, Offer, OfferStatus, Score, SentEmail
from tests.conftest import FakeLLM

MARDI_10H = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def tout_active(monkeypatch):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)
    monkeypatch.setattr(autopilot, "config", lambda: autopilot.DEFAULTS | {"actif": True})


def _sent(session, company="Kerlab", email="recrutement@kerlab.fr", days_ago=8, mid="<cand@jh>", title="Growth Manager"):
    o = Offer(source="manual", external_id=f"{company}-{mid}", url="https://example.org", title=title, company=company,
              location="Rennes", description="x" * 400, contact_email=email, content_hash=f"h-{company}-{mid}")
    session.add(o)
    session.flush()
    o.score = Score(total=90, breakdown={}, ats_keywords=[], red_flags=[])
    o.application = Application(cv_json={}, letter_json={}, channel="email",
                                email_subject=f"Candidature {title}", langue="fr",
                                applied_at=MARDI_10H - timedelta(days=days_ago))
    for st in (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED, OfferStatus.APPLIED):
        o.set_status(st)
    suivi.record_sent(session, o.id, email, f"Candidature {title}", mid, when=MARDI_10H - timedelta(days=days_ago))
    session.flush()
    return o


def refus(**over):
    return {"concerne_candidature": True, "categorie": "refus", "resume": "Candidature non retenue.", "action": None,
            "date_entretien": None} | over


# ───────────────────────── Réponses ─────────────────────────

def test_refus_dans_le_fil(session):
    o = _sent(session)
    m = Mail(message_id="<rep1@kerlab>", sender="marie@kerlab.fr", sender_name="Marie", subject="Re: Candidature",
             in_reply_to="<cand@jh>", body="Bonjour, malheureusement nous ne donnerons pas suite.")
    notes = []
    rep = run_inbox(session, [m], llm=FakeLLM([refus()]), notify=notes.append)
    assert rep.reponses == 1 and o.status == OfferStatus.EMPLOYER_REJECTED
    assert o.application.response_at is not None
    assert o.messages[0].category == "refus" and o.messages[0].matched_by == "fil"
    assert any("Réponse de Kerlab (refus)" in n for n in notes)
    # le même email n'est jamais traité deux fois
    assert run_inbox(session, [m], llm=FakeLLM([]), notify=notes.append).reponses == 0


def test_entretien_par_domaine_avec_date(session):
    o = _sent(session, "Pigment", "jobs@pigment.com", mid="<p@jh>")
    m = Mail(message_id="<rep2@pigment>", sender="lea@pigment.com", subject="Votre candidature",
             body="Seriez-vous disponible jeudi 10 décembre à 14h pour un entretien ?")
    r = {"concerne_candidature": True, "categorie": "entretien", "resume": "Entretien proposé jeudi 14 h.",
         "action": "Confirmer le créneau", "date_entretien": "2027-01-14T14:00"}
    run_inbox(session, [m], llm=FakeLLM([r]), notify=lambda t: None)
    assert o.status == OfferStatus.INTERVIEW and o.application.interview_at is not None
    assert "Confirmer le créneau" in o.application.interview_note


def test_reconnu_par_le_nom_et_repli_mots_cles(session):
    o = _sent(session, "Lemlist", "contact@lemlist.com", mid="<l@jh>")
    m = Mail(message_id="<rep3@ats>", sender="no-reply@ashbyhq.com", sender_name="Lemlist Recruiting",
             subject="Update on your application", body="Unfortunately we have decided to move forward with other candidates.")
    run_inbox(session, [m], llm=FakeLLM([]), notify=lambda t: None)       # IA en panne : mots-clés
    assert o.status == OfferStatus.EMPLOYER_REJECTED
    assert o.messages[0].matched_by == "nom" and "mots-clés" in o.messages[0].summary


def test_alertes_et_inconnus_ignores(session):
    _sent(session)
    alerte = Mail(message_id="<al@li>", sender="jobs-noreply@linkedin.com", subject="Kerlab recrute : 3 nouvelles offres")
    inconnu = Mail(message_id="<x@y>", sender="promo@boutique.fr", subject="Soldes")
    assert inbox.match_offer(session, alerte, ["linkedin.com"])[0] is None
    assert inbox.match_offer(session, inconnu)[0] is None


def test_accuse_de_reception_ne_change_rien(session):
    o = _sent(session)
    m = Mail(message_id="<ack@kerlab>", sender="rh@kerlab.fr", subject="Accusé de réception", in_reply_to="<cand@jh>")
    run_inbox(session, [m], llm=FakeLLM([refus(categorie="accuse_reception", resume="Bien reçu.")]), notify=lambda t: None)
    assert o.status == OfferStatus.APPLIED and o.application.response_at is None


def test_rebond(session):
    o = _sent(session, email="inexistant@kerlab.fr", days_ago=0)
    m = Mail(message_id="<bounce@google>", sender="mailer-daemon@googlemail.com", sender_name="Mail Delivery Subsystem",
             subject="Delivery Status Notification (Failure)", failed_recipients=["inexistant@kerlab.fr"],
             body="Address not found. Your message wasn't delivered to inexistant@kerlab.fr")
    notes = []
    rep = run_inbox(session, [m], notify=notes.append)
    assert rep.rebonds == 1
    assert o.status == OfferStatus.APPROVED and "Rebond" in o.application.send_log
    assert suivi.address_bounced(session, "inexistant@kerlab.fr")
    assert any("adresse invalide" in n for n in notes)


# ───────────────────────── Relances ─────────────────────────

@pytest.fixture
def envois(monkeypatch):
    from app import mailer
    out = []
    monkeypatch.setattr(mailer, "send", lambda msg: out.append(msg) or f"<relance{len(out)}@jh>")
    return out


def test_relance_unique_dans_le_fil(session, envois):
    o = _sent(session, days_ago=8)
    _sent(session, "Recente", "rh@recente.fr", days_ago=2, mid="<r@jh>")
    notes = []
    stats = relances.tick(session, MARDI_10H, notes.append, has_mail_from=lambda d, s: False)
    assert stats["relancees"] == 1 and len(envois) == 1
    msg = envois[0]
    assert msg["In-Reply-To"] == "<cand@jh>" and msg["Subject"].startswith("Re: Candidature")
    assert msg["To"] == "recrutement@kerlab.fr" and not list(msg.iter_attachments())
    assert "Je reviens vers vous" in msg.get_content() and "Growth Manager" in msg.get_content()
    assert o.application.followup_at is not None
    assert session.query(SentEmail).filter_by(kind="relance").count() == 1
    # jamais deux relances
    later = MARDI_10H + timedelta(hours=2)
    assert relances.tick(session, later, notes.append, has_mail_from=lambda d, s: False)["relancees"] == 0


def test_pas_de_relance_si_reponse(session, envois):
    o = _sent(session)
    session.add(InboxMessage(message_id="<r@k>", offer_id=o.id, category="autre", received_at=MARDI_10H))
    session.flush()
    stats = relances.tick(session, MARDI_10H, lambda t: None, has_mail_from=lambda d, s: False)
    assert stats == {"relancees": 0, "annulees": 1} and not envois
    assert "réponse reçue" in o.application.followup_note


def test_pas_de_relance_si_email_du_domaine(session, envois):
    o = _sent(session)
    notes = []
    relances.tick(session, MARDI_10H, notes.append, has_mail_from=lambda d, s: d == "kerlab.fr")
    assert not envois and "@kerlab.fr" in o.application.followup_note and notes


def test_relance_en_anglais_et_hors_horaires(session, envois):
    o = _sent(session)
    o.application.langue = "en"
    samedi = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
    assert relances.tick(session, samedi, lambda t: None, has_mail_from=lambda d, s: False)["relancees"] == 0
    relances.tick(session, MARDI_10H, lambda t: None, has_mail_from=lambda d, s: False)
    assert "I am following up" in envois[0].get_content()


# ───────────────────────── Compte rendu ─────────────────────────

def test_compte_rendu_vide_part_quand_meme(session):
    subject, text = recap.build(session, MARDI_10H)
    assert subject.startswith("JobHunter – compte rendu du 07/12")
    assert "Rien de neuf" in text and "Dashboard" in text


def test_compte_rendu_complet(session):
    o = _sent(session, days_ago=0)
    session.add(InboxMessage(message_id="<x@k>", offer_id=o.id, category="entretien", summary="Entretien proposé.",
                             action="Donner ses disponibilités", received_at=MARDI_10H, processed_at=MARDI_10H))
    near = Offer(source="manual", external_id="near", url="u", title="Traffic Manager", company="Proche",
                 description="x" * 400, content_hash="near", scraped_at=MARDI_10H)
    session.add(near)
    session.flush()
    near.score = Score(total=64, breakdown={}, ats_keywords=[], red_flags=[], summary="Presque.", created_at=MARDI_10H)
    near.set_status(OfferStatus.REJECTED, "score 64 < seuil 70")
    session.flush()
    subject, text = recap.build(session, MARDI_10H + timedelta(hours=1))
    assert "1 réponse" in subject
    assert text.index("RÉPONSES DE RECRUTEURS") < text.index("EN BREF") < text.index("CANDIDATURES ENVOYÉES")
    assert "Donner ses disponibilités" in text and "ÉCARTÉES MAIS PROCHES" in text and "Traffic Manager" in text


def test_compte_rendu_une_fois_par_jour(session, monkeypatch, tmp_path):
    monkeypatch.setattr(recap, "_state_path", lambda: tmp_path / "etat.json")
    sent = []
    avant = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)          # 7 h à Paris : trop tôt
    assert recap.tick(session, avant, sent.append) is None
    assert recap.tick(session, MARDI_10H, sent.append) == "notification"
    assert recap.tick(session, MARDI_10H + timedelta(hours=3), sent.append) is None
    assert len(sent) == 1 and "compte rendu" in sent[0]
