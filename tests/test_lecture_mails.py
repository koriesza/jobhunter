"""Lecture des mails : créneau manqué, plateformes emploi, noms d'entreprise, HTML et accusés conditionnels."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from app import suivi
from app.agents.inbox import Mail, _text_of, classify_keywords, mail_from_message, match_offer
from app.models import Application, Offer, OfferStatus
from app.worker import runtime
from app.worker.runtime import PARIS, Job, missed_slot, tick

_SEQ = 0


def _sent(session, company: str, contact_email: str | None = None, days_ago: int = 2) -> Offer:
    """Crée une candidature envoyée en base (sans SentEmail quand `contact_email` est None)."""
    global _SEQ
    _SEQ += 1
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    o = Offer(source="manual", external_id=f"{company}-{_SEQ}", url="https://example.org", title="Lead IA",
              company=company, location="Rennes", description="x" * 400, contact_email=contact_email,
              content_hash=f"h-{company}-{_SEQ}")
    session.add(o)
    session.flush()
    o.application = Application(cv_json={}, letter_json={}, channel="email" if contact_email else "formulaire",
                                applied_at=when)
    for st in (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED, OfferStatus.APPLIED):
        o.set_status(st)
    if contact_email:
        suivi.record_sent(session, o.id, contact_email, f"Candidature {o.title}", f"<cand-{_SEQ}@jh>", when=when)
    session.flush()
    return o


# ───────────────────────── 1. Rattrapage d'un créneau manqué ─────────────────────────

def test_rattrapage_creneau_manque(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "_state_path", lambda: tmp_path / "planning.json")
    job = Job("réponses des recruteurs", lambda: None, {35}, set(range(7, 22, 2)), catch_up_slot=True)
    state: dict[str, str] = {}
    runs: list[str] = []

    # 10 h 01 avec état vide : créneau de 9 h 35 manqué -> lancé une fois
    t_1001 = datetime(2026, 12, 1, 10, 1, tzinfo=PARIS)
    assert missed_slot(job, t_1001, state)
    tick([job], t_1001, state, lambda j: runs.append("10:01"))
    assert runs == ["10:01"] and state[job.name] == "2026-12-01 10:01"

    # 10 h 02 : déjà rattrapé pour le créneau de 9 h 35 -> pas relancé
    t_1002 = datetime(2026, 12, 1, 10, 2, tzinfo=PARIS)
    assert not missed_slot(job, t_1002, state)
    tick([job], t_1002, state, lambda j: runs.append("10:02"))
    assert runs == ["10:01"]

    # 11 h 35 : nouveau créneau -> relancé une fois, pas à 11 h 36
    t_1135 = datetime(2026, 12, 1, 11, 35, tzinfo=PARIS)
    tick([job], t_1135, state, lambda j: runs.append("11:35"))
    assert runs == ["10:01", "11:35"] and state[job.name] == "2026-12-01 11:35"
    t_1136 = datetime(2026, 12, 1, 11, 36, tzinfo=PARIS)
    tick([job], t_1136, state, lambda j: runs.append("11:36"))
    assert runs == ["10:01", "11:35"]

    # 6 h 00 : aucun créneau encore passé aujourd'hui -> rien
    t_0600 = datetime(2026, 12, 2, 6, 0, tzinfo=PARIS)
    assert not missed_slot(job, t_0600, {})
    tick([job], t_0600, {}, lambda j: runs.append("06:00"))
    assert runs == ["10:01", "11:35"]

    # Créneau de 9 h 35 déjà exécuté aujourd'hui : 10 h 01 -> rien
    job2 = Job("réponses des recruteurs", lambda: None, {35}, set(range(7, 22, 2)), catch_up_slot=True)
    state_ok = {job2.name: "2026-12-01 09:35"}
    assert not missed_slot(job2, t_1001, state_ok)
    tick([job2], t_1001, state_ok, lambda j: runs.append("deja"))
    assert runs == ["10:01", "11:35"]

    # La tâche « réponses des recruteurs » du planning active bien catch_up_slot
    reponses = next(j for j in runtime.jobs() if j.name == "réponses des recruteurs")
    assert reponses.catch_up_slot is True


# ───────────────────────── 2 à 4. Relais et plateformes emploi ─────────────────────────

def test_relais_hellowork(session):
    sander = _sent(session, "SANDER & PARTNERS")
    m = Mail(message_id="<rel1@hw>", sender="r-c-1@reply.hellowork.com", sender_name="SANDER & PARTNERS",
             subject="Merci de votre candidature pour être Lead IA")
    offer, how = match_offer(session, m, alert_senders=["hellowork.com"])
    assert offer == sander and how == "nom"


def test_plateforme_hellowork_filtrage_et_retrait_nom(session):
    _sent(session, "HELLOWORK")
    sander = _sent(session, "SANDER & PARTNERS")
    alerts = ["hellowork.com"]

    ok = Mail(message_id="<hw1@hw>", sender="contact@emails.hellowork.com", sender_name="Hellowork Candidature",
              subject="Votre candidature est arrivée chez SANDER & PARTNERS")
    assert match_offer(session, ok, alert_senders=alerts) == (sander, "nom")

    vue = Mail(message_id="<hw2@hw>", sender="contact@emails.hellowork.com", sender_name="Hellowork Candidature",
               subject="Votre candidature a été vue")
    assert match_offer(session, vue, alert_senders=alerts)[0] is None

    rappel = Mail(message_id="<hw3@hw>", sender="contact@emails.hellowork.com", sender_name="Hellowork Candidature",
                  subject="Finalisez votre candidature sur le site de SANDER & PARTNERS")
    assert match_offer(session, rappel, alert_senders=alerts)[0] is None

    alerte = Mail(message_id="<hw4@hw>", sender="contact@emails.hellowork.com", sender_name="Hellowork",
                  subject="SANDER & PARTNERS recrute : 3 offres")
    assert match_offer(session, alerte, alert_senders=alerts)[0] is None


def test_plateforme_apec_nommant_hellowork(session):
    hw = _sent(session, "HELLOWORK")
    m = Mail(message_id="<apec1@apec>", sender="no-reply@apec.fr", sender_name="Apec",
             subject="Candidature sur offre d'emploi N° 1 - HELLOWORK - Business Apps")
    offer, how = match_offer(session, m, alert_senders=["hellowork.com", "apec.fr"])
    assert offer == hw and how == "nom"


# ───────────────────────── 5. Reconnaissance des noms d'entreprise ─────────────────────────

def test_reconnaissance_noms_entreprises(session):
    mp = _sent(session, "MICHAEL PAGE INTERNATIONAL FRANCE")
    fnac = _sent(session, "Fnac Darty")
    mb = _sent(session, "muchbetter.ai")

    m_mp = Mail(message_id="<n1@mp>", sender="noreply@michaelpage.fr", sender_name="Michael Page France",
                subject="Suivi de votre candidature")
    assert match_offer(session, m_mp) == (mp, "nom")

    m_fnac = Mail(message_id="<n2@ts>", sender="recrutement.fnacdarty@talent-soft.com", sender_name="",
                  subject="Accusé de réception")
    assert match_offer(session, m_fnac) == (fnac, "nom")

    m_mb = Mail(message_id="<n3@ats>", sender="hello@ashbyhq.com", sender_name="Equipe muchbetter.ai",
                subject="Update")
    assert match_offer(session, m_mb) == (mb, "nom")

    # Deux entreprises nommées dans le même objet -> ambigu, ignoré
    m_deux = Mail(message_id="<n4@x>", sender="info@autre.fr",
                  subject="Votre candidature chez Fnac Darty et muchbetter.ai")
    assert match_offer(session, m_deux)[0] is None


# ───────────────────────── 6. Nettoyage HTML ─────────────────────────

def test_html_retire_css_commentaires_et_garde_header():
    msg = EmailMessage()
    msg["From"] = "Recrutement <rh@exemple.fr>"
    msg["Subject"] = "Suite à votre candidature"
    msg["Message-ID"] = "<html1@exemple.fr>"
    html = (
        "<html><head><title>Ignore</title><style type='text/css'>\n"
        "body { font-family: Arial; color: #333; }\n"
        "</style><script>console.log('secret');</script></head>"
        "<body><!-- commentaire\nmulti-ligne -->"
        "<style>.hidden { display: none; }</style>"
        "<header><h1>Cabinet Exemple</h1></header>"
        "<p>Bonjour, nous aimerions planifier un entretien.</p>"
        "</body></html>"
    )
    msg.set_content(html, subtype="html")

    text = _text_of(msg)
    mail = mail_from_message(msg)
    for body in (text, mail.body):
        assert "font-family" not in body
        assert "display: none" not in body
        assert "console.log" not in body
        assert "commentaire" not in body
        assert "Cabinet Exemple" in body
        assert "planifier un entretien" in body


# ───────────────────────── 7. Accusé de réception conditionnel ─────────────────────────

def test_classify_keywords_accuse_conditionnel_vs_refus():
    ack = Mail(
        message_id="<k1@ex>", sender="rh@exemple.fr", subject="Accusé de réception",
        body=("Nous avons bien reçu votre candidature.\n"
              "Sans contact de notre part sous 15 jours, considérez que votre profil n'a pas été retenu."),
    )
    r_ack = classify_keywords(ack)
    assert r_ack.categorie == "accuse_reception" and "mots-clés" in r_ack.resume

    # autre formulation réelle : « confirmons la bonne réception… sans retour… n'aura pas été retenue »
    ack.body = ("Nous confirmons la bonne réception de votre candidature. Sans retour de notre part sous quatre "
                "semaines, considérez que votre candidature n'aura pas été retenue.")
    assert classify_keywords(ack).categorie == "accuse_reception"

    refus = Mail(
        message_id="<k2@ex>", sender="rh@exemple.fr", subject="Votre candidature",
        body="Nous avons bien reçu votre candidature. Malheureusement, elle n'a pas été retenue.",
    )
    r_refus = classify_keywords(refus)
    assert r_refus.categorie == "refus"


# ───────────────────────── 8. Email sans Message-ID ─────────────────────────

def test_email_sans_message_id_stable():
    import hashlib

    msg = EmailMessage()
    msg["From"] = "Recrutement <rh@exemple.fr>"
    msg["Date"] = "Tue, 15 Dec 2026 10:00:00 +0100"
    msg["Subject"] = "Suite à votre candidature"
    msg.set_content("Bonjour, nous avons bien reçu votre candidature.")

    brut = "Recrutement <rh@exemple.fr>\nTue, 15 Dec 2026 10:00:00 +0100\nSuite à votre candidature"
    attendu = f"<sans-id-{hashlib.sha256(brut.encode('utf-8', errors='replace')).hexdigest()[:32]}>"
    avec_corps = mail_from_message(msg, with_body=True)
    sans_corps = mail_from_message(msg, with_body=False)
    assert avec_corps.message_id == attendu
    assert sans_corps.message_id == attendu

    # Même objet, date ou expéditeur différent -> identifiant différent
    autre_date = EmailMessage()
    autre_date["From"] = msg["From"]
    autre_date["Date"] = "Wed, 16 Dec 2026 10:00:00 +0100"
    autre_date["Subject"] = msg["Subject"]
    assert mail_from_message(autre_date, with_body=False).message_id != attendu

    autre_exp = EmailMessage()
    autre_exp["From"] = "Autre <autre@exemple.fr>"
    autre_exp["Date"] = msg["Date"]
    autre_exp["Subject"] = msg["Subject"]
    assert mail_from_message(autre_exp, with_body=False).message_id != attendu

    # Un vrai Message-ID est gardé tel quel
    msg["Message-ID"] = "<vrai-id@exemple.fr>"
    assert mail_from_message(msg).message_id == "<vrai-id@exemple.fr>"
