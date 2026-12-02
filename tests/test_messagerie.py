"""Lot 5 : Messagerie. Fils par candidature (envois, relances, réponses, rebonds, dépôts par formulaire), texte des
emails conservé, réponse depuis JobHunter toujours validée à la main (aperçu puis « Envoyer »), brouillon de l'IA."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import mailbox, mailer, messagerie as M, suivi
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Application, InboxMessage, Offer, OfferStatus, SentEmail
from tests.conftest import FakeLLM

T0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)


def _candidature(s, entreprise="Kerlab", statut=OfferStatus.APPLIED, canal="email", message="Votre poste m'intéresse."):
    key = uuid.uuid4().hex
    o = Offer(source="ashby", external_id=key, url="https://exemple.org", title="Growth Manager", company=entreprise,
              description="x", content_hash=key, contact_email="rh@kerlab.fr")
    s.add(o)
    s.flush()
    o.application = Application(cv_json={}, letter_json={}, short_message=message, channel=canal, applied_at=T0)
    o.status = statut
    s.flush()
    return o


def _recu(s, o, cat="entretien", quand=None, corps="Bonjour, seriez-vous disponible jeudi 10 h ?", **kw):
    m = InboxMessage(message_id=f"<{uuid.uuid4().hex}@kerlab.fr>", offer_id=o.id, sender="Claire Durand <claire@kerlab.fr>",
                     subject="Re: Candidature Growth Manager", received_at=quand or T0 + timedelta(days=2), category=cat,
                     summary="Entretien proposé jeudi 10 h.", action="Confirmer le créneau", body=corps, **kw)
    s.add(m)
    s.flush()
    return m


# ───────────── Fil et conversation ─────────────

def test_conversation_complete_et_ordonnee(session):
    o = _candidature(session)
    suivi.record_sent(session, o.id, "rh@kerlab.fr", "Candidature : Growth Manager", "<c1@moi>", when=T0)
    suivi.record_sent(session, o.id, "rh@kerlab.fr", "Re: Candidature : Growth Manager", "<r1@moi>", kind="relance",
                      when=T0 + timedelta(days=1), body="Bonjour, je me permets de revenir vers vous.")
    _recu(session, o)
    _recu(session, o, cat="ignore", quand=T0 + timedelta(days=3))                  # publicité : jamais affichée
    msgs = M.conversation(session, o)
    assert [(m.sens, m.titre) for m in msgs] == [("envoye", "Candidature"), ("envoye", "Relance"),
                                                  ("recu", "Entretien proposé")]
    assert msgs[0].texte == "Votre poste m'intéresse." and "reconstitué" in msgs[0].note   # avant la 2.6
    assert msgs[1].texte.startswith("Bonjour, je me permets")
    assert msgs[2].resume == "Entretien proposé jeudi 10 h." and msgs[2].action == "Confirmer le créneau"
    assert "jeudi 10 h ?" in msgs[2].texte


@pytest.mark.parametrize("prepare, statut", [
    (lambda s, o: None, "Envoyée"),
    (lambda s, o: suivi.record_sent(s, o.id, "rh@kerlab.fr", "Re", "<r@m>", kind="relance", when=T0 + timedelta(days=1)), "Relancée"),
    (lambda s, o: _recu(s, o, cat="accuse_reception"), "Réponse reçue"),
    (lambda s, o: _recu(s, o, cat="rebond", corps="Delivery failed"), "Rebond"),
])
def test_statut_du_fil(session, prepare, statut):
    o = _candidature(session)
    suivi.record_sent(session, o.id, "rh@kerlab.fr", "Candidature", "<c@m>", when=T0)
    prepare(session, o)
    assert M.fil(session, o).statut == statut


def test_statut_suit_l_offre_et_depot_par_formulaire(session):
    o = _candidature(session, statut=OfferStatus.INTERVIEW, canal="formulaire")
    f = M.fil(session, o)
    assert f.statut == "Entretien" and f.messages[0].titre == "Candidature envoyée via le formulaire de l'entreprise"
    assert not f.peut_repondre                                                   # aucun email : pas d'adresse
    o.status = OfferStatus.EMPLOYER_REJECTED
    assert M.fil(session, o).statut == "Refus"
    assert o.id in {x.offer.id for x in M.fils(session)}


def test_non_lus_et_marquer_vu(session):
    o = _candidature(session)
    _recu(session, o)
    assert M.fil(session, o).non_lu and M.non_lus(session) == 1
    M.marquer_vu(session, o)
    assert not M.fil(session, o).non_lu and M.non_lus(session) == 0
    _recu(session, o, cat="autre", quand=datetime.now(timezone.utc) + timedelta(minutes=5))   # nouvelle réponse
    assert M.non_lus(session) == 1


# ───────────── Répondre : garde-fous ─────────────

@pytest.fixture
def boite_ok(monkeypatch):
    monkeypatch.setattr(mailbox, "configured", lambda s=None: True)
    envoyes = []

    def send(msg):
        envoyes.append(msg)
        return "<rep1@moi>"
    monkeypatch.setattr(mailer, "send", send)
    return envoyes


def test_reponse_dans_le_fil_du_recruteur(session, boite_ok, monkeypatch):
    monkeypatch.setattr(M, "_signature", lambda: "Sam Martin\n06 00 00 00 00")
    o = _candidature(session)
    m = _recu(session, o)
    e = M.preparer(session, o, "Bonjour Madame Durand,\n\nJeudi 10 h me convient.\n\nBien cordialement,")
    assert (e["a"], e["nom"], e["objet"]) == ("claire@kerlab.fr", "Claire Durand", "Re: Candidature Growth Manager")
    assert e["texte"].endswith("Bien cordialement,\n\nSam Martin\n06 00 00 00 00")
    M.envoyer(session, o, "Bonjour Madame Durand,\n\nJeudi 10 h me convient.\n\nBien cordialement,")
    msg = boite_ok[0]
    assert msg["To"] == "claire@kerlab.fr" and msg["In-Reply-To"] == m.message_id and msg["References"] == m.message_id
    envoi = session.query(SentEmail).filter_by(kind="reponse").one()
    assert envoi.body == e["texte"] and envoi.offer_id == o.id
    assert [x.titre for x in M.conversation(session, o)][-1] == "Ta réponse"


@pytest.mark.parametrize("corps, attendu", [
    ("", "Écris ta réponse"),
    ("Bonjour, je suis disponible [à compléter : tes disponibilités].", "à compléter"),
])
def test_refus_texte_incomplet(session, boite_ok, corps, attendu):
    o = _candidature(session)
    _recu(session, o)
    with pytest.raises(M.EnvoiImpossible, match=attendu):
        M.preparer(session, o, corps)
    assert boite_ok == []


def test_refus_opposition_rebond_et_boite(session, boite_ok, monkeypatch):
    o = _candidature(session)
    _recu(session, o)
    from app.agents import decideurs
    monkeypatch.setattr(decideurs, "is_opposed", lambda a="", **k: a == "claire@kerlab.fr")
    with pytest.raises(M.EnvoiImpossible, match="ne plus être contacté"):
        M.preparer(session, o, "Bonjour")
    monkeypatch.setattr(decideurs, "is_opposed", lambda a="", **k: False)
    e = suivi.record_sent(session, o.id, "claire@kerlab.fr", "x", "<b@m>")
    e.bounced_at = T0
    with pytest.raises(M.EnvoiImpossible, match="rebond"):
        M.preparer(session, o, "Bonjour")
    monkeypatch.setattr(mailbox, "configured", lambda s=None: False)
    with pytest.raises(M.EnvoiImpossible, match="boîte mail"):
        M.preparer(session, _candidature(session), "Bonjour")


def test_sans_reponse_on_repond_a_sa_candidature(session, boite_ok):
    o = _candidature(session)
    suivi.record_sent(session, o.id, "rh@kerlab.fr", "Candidature : Growth Manager", "<c1@moi>", when=T0)
    e = M.preparer(session, o, "Bonjour, je complète ma candidature.")
    assert (e["a"], e["objet"], e["in_reply_to"]) == ("rh@kerlab.fr", "Re: Candidature : Growth Manager", "<c1@moi>")


# ───────────── Brouillon de l'IA ─────────────

def test_brouillon_ia(session):
    o = _candidature(session)
    _recu(session, o)
    llm = FakeLLM([{"corps": "Bonjour Madame Durand,\n\nMerci pour votre proposition. [à compléter : confirmer jeudi 10 h]\n\nBien cordialement,"}])
    corps = M.brouillon(session, o, "accepter le créneau", llm=llm)
    assert corps.startswith("Bonjour Madame Durand") and "[à compléter" in corps
    assert "accepter le créneau" in str(llm.calls[0]) and "français" in str(llm.calls[0])
    assert "N'invente RIEN" in llm.calls[0]["system"]
    with pytest.raises(M.EnvoiImpossible, match="Aucun message du recruteur"):
        M.brouillon(session, _candidature(session), llm=FakeLLM([]))


# ───────────── Texte conservé à l'envoi et à la réception ─────────────

def test_relance_garde_son_texte(session, monkeypatch):
    from app.agents import relances
    monkeypatch.setattr(mailer, "send", lambda msg: "<rel@moi>")
    o = _candidature(session)
    original = suivi.record_sent(session, o.id, "rh@kerlab.fr", "Candidature : Growth Manager", "<c1@moi>", when=T0)
    relances.send_followup(session, o, original, now=T0 + timedelta(days=8))
    rel = session.query(SentEmail).filter_by(kind="relance").one()
    assert rel.body and "Growth Manager" in rel.body


def test_reponse_recue_garde_son_texte(session):
    from app.agents import inbox
    from app.agents.inbox import ReponseRecruteur
    o = _candidature(session)
    mail = inbox.Mail(message_id="<x@kerlab.fr>", sender="claire@kerlab.fr", sender_name="Claire Durand",
                      subject="Votre candidature", date=T0 + timedelta(days=1), body="Bonjour,\nMerci pour votre candidature.")
    r = ReponseRecruteur(concerne_candidature=True, categorie="accuse_reception", resume="Accusé de réception.")
    m = inbox.apply_reply(session, o, mail, r, "fil", notify=lambda t: None)
    assert m.body == "Bonjour,\nMerci pour votre candidature."


# ───────────── Écran ─────────────

@pytest.fixture
def fil_reel():
    init_db()
    with SessionLocal() as s:
        o = _candidature(s, entreprise=f"Kerlab {uuid.uuid4().hex[:4]}")
        suivi.record_sent(s, o.id, "rh@kerlab.fr", "Candidature : Growth Manager", f"<{uuid.uuid4().hex}@moi>", when=T0,
                          body="Bonjour,\nVoici ma candidature.")
        _recu(s, o, quand=datetime.now(timezone.utc))
        s.commit()
        return o.id, o.company


def test_ecran_fils_et_conversation(fil_reel, boite_ok):
    oid, ent = fil_reel
    c = TestClient(app)
    page = c.get("/messagerie").text
    assert ent in page and "Réponse reçue" in page and "Voici ma candidature." not in page   # liste seule
    assert 'href="/messagerie"' in page and "fils non lus" in page                 # pastille de l'onglet
    page = c.get(f"/messagerie/{oid}").text
    assert "Voici ma candidature." in page and "Entretien proposé" in page and "Répondre" in page
    assert "Lire l’email complet" in page
    with SessionLocal() as s:
        assert not M.fil(s, s.get(Offer, oid)).non_lu                              # fil ouvert = vu
    assert c.get("/messagerie?filtre=rebond").text.count(f'href="/messagerie/{oid}') == 0


def test_ecran_aperçu_puis_envoi_confirme(fil_reel, boite_ok):
    oid, _ = fil_reel
    c = TestClient(app)
    assert "Ta réponse" in c.get(f"/messagerie/{oid}?repondre=1").text
    page = c.post(f"/messagerie/{oid}/apercu", data={"corps": "Bonjour,\n\nJeudi me convient.\n\nBien cordialement,"}).text
    assert "Vérifie avant d’envoyer" in page and "claire@kerlab.fr" in page and "Re: Candidature Growth Manager" in page
    assert boite_ok == []                                                          # l'aperçu n'envoie rien
    r = c.post(f"/messagerie/{oid}/envoyer", data={"corps": "Bonjour"})
    assert r.status_code == 400 and boite_ok == []                                  # pas de confirmation : rien ne part
    r = c.post(f"/messagerie/{oid}/envoyer", data={"corps": "Bonjour,\n\nJeudi me convient.", "confirme": "1"},
               follow_redirects=False)
    assert r.status_code == 303 and len(boite_ok) == 1
    assert "Réponse envoyée" in c.get(r.headers["location"]).text


def test_ecran_brouillon_sans_ia(fil_reel, monkeypatch):
    from app import llm
    monkeypatch.setattr(llm, "configured", lambda s=None: False)
    oid, _ = fil_reel
    r = TestClient(app).post(f"/messagerie/{oid}/brouillon", data={"consigne": ""})
    assert r.status_code == 400 and "Pas d&#39;IA branchée" in r.text
