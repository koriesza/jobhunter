"""Lot 6 a) : onglet « Candidatures spontanées ». Structures trouvées (ta liste, annuaire, IA), contact retenu et sa
provenance, statut, actions (envoyer, ignorer, ne plus jamais contacter). Garde-fous CNIL : decideurs.py, inchangé."""
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import candidatures_spontanees as CS
from app.agents import decideurs, spontaneous as SP
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Application, InboxMessage, Offer, OfferStatus, Score
from app.worker import tasks

ANNUAIRE = "https://annuaire-entreprises.data.gouv.fr/entreprise/123456789"


def _cible(s, nom, statut, *, adresse="contact@kerlab.fr", note_rejet=None, info=None, annuaire=True, appli=False):
    key = uuid.uuid4().hex[:8]
    desc = "\n".join([
        "[CANDIDATURE SPONTANÉE — aucune offre publiée]", f"Structure : {nom} (https://{key}.fr)",
        "Raison du contact : levée de fonds de 2 M€ en octobre",
        f"Adresse publique : {adresse} (publiée sur https://{key}.fr/contact)" if adresse else "Adresse publique : aucune trouvée",
        f"Annuaire des entreprises : 20-49 salariés, code NAF 73.11Z ({ANNUAIRE})" if annuaire else "",
        "Évaluation : 4/5 — bonne adéquation"])
    o = Offer(source=SP.SOURCE, external_id=f"{key}.fr", url=f"https://{key}.fr", title="Candidature spontanée – Growth",
              company=nom, description=desc, contact_email=(info or {}).get("email") or adresse, contact_info=info,
              content_hash=key, ats_type="email")
    s.add(o)
    s.flush()
    o.score = Score(total=85, breakdown={"spontanee": {"note": 8, "justification": "ok"}}, ats_keywords=[], red_flags=[],
                    model="test")
    if appli or statut in (OfferStatus.DRAFT_READY, OfferStatus.APPLIED):
        o.application = Application(cv_json={}, letter_json={"kind": "spontane"}, short_message="Bonjour, je vous écris…",
                                    email_subject=f"Candidature spontanée – {nom}")
    if statut == OfferStatus.REJECTED:
        o.set_status(OfferStatus.REJECTED, note_rejet or "spontanée : note 2/5 — hors sujet")
    elif statut != OfferStatus.SCRAPED:
        o.set_status(OfferStatus.SCORED, "qualifiée")
        if statut in (OfferStatus.DRAFT_READY, OfferStatus.APPLIED):
            o.set_status(OfferStatus.DRAFT_READY, "brouillon")
        if statut == OfferStatus.APPLIED:
            o.set_status(OfferStatus.APPROVED, "validée")
            o.set_status(OfferStatus.APPLIED, "envoyée")
            o.application.applied_at = datetime.now(timezone.utc)
    s.flush()
    return o


@pytest.fixture
def oppositions(tmp_path, monkeypatch):
    monkeypatch.setattr(decideurs, "_opp_path", lambda: tmp_path / "oppositions.json")


@pytest.fixture
def cibles(oppositions, monkeypatch):
    init_db()
    monkeypatch.setattr(SP, "config", lambda: SP.DEFAULTS | {"entreprises": ["Ma Boîte Préférée"]})
    deduite = {"email": "claire.durand@kerlab.fr", "nature": "deduite", "nom": "Claire Durand", "role": "Présidente",
               "preuve_url": "https://kerlab.fr/equipe", "format": "p.n", "preuve_format": "jean.martin@kerlab.fr",
               "generique": "contact@kerlab.fr"}
    with SessionLocal() as s:
        ids = {
            "prete": _cible(s, f"Kerlab {uuid.uuid4().hex[:4]}", OfferStatus.DRAFT_READY, info=deduite).id,
            "adresse": _cible(s, f"Sans Adresse {uuid.uuid4().hex[:4]}", OfferStatus.REJECTED, adresse=None,
                              note_rejet=f"{SP.NO_ADDRESS} (à compléter)").id,
            "relancee": _cible(s, f"Relancée {uuid.uuid4().hex[:4]}", OfferStatus.APPLIED).id,
            "reponse": _cible(s, f"Répondu {uuid.uuid4().hex[:4]}", OfferStatus.APPLIED).id,
            "ecartee": _cible(s, f"Écartée {uuid.uuid4().hex[:4]}", OfferStatus.REJECTED).id,
            "liste": _cible(s, "Ma Boîte Préférée", OfferStatus.SCORED, annuaire=False).id,
            "ia": _cible(s, f"Trouvée par IA {uuid.uuid4().hex[:4]}", OfferStatus.SCORED, annuaire=False).id,
        }
        s.get(Offer, ids["relancee"]).application.followup_at = datetime.now(timezone.utc)
        s.add(InboxMessage(message_id=f"<{uuid.uuid4().hex}@x>", offer_id=ids["reponse"], sender="rh@x.fr",
                           subject="Re", category="autre", received_at=datetime.now(timezone.utc)))
        s.commit()
    return ids


def _par_id(s, ids):
    return {c.offer.id: c for c in CS.cibles(s) if c.offer.id in ids.values()}


def test_statut_origine_et_contact(cibles):
    with SessionLocal() as s:
        c = _par_id(s, cibles)
        st = {k: c[i].statut for k, i in cibles.items()}
    assert st == {"prete": "a_envoyer", "adresse": "adresse", "relancee": "relancee", "reponse": "reponse",
                  "ecartee": "ecartee", "liste": "a_rediger", "ia": "a_rediger"}
    p = c[cibles["prete"]]
    assert (p.destinataire, p.adresse) == ("Claire Durand (Présidente)", "claire.durand@kerlab.fr")
    assert "déduite du format p.n" in p.provenance and "jean.martin@kerlab.fr" in p.provenance
    assert p.origine == "Annuaire des entreprises" and p.fiche_annuaire == ANNUAIRE and p.note == 4
    g = c[cibles["relancee"]]
    assert g.destinataire == "Adresse générique" and g.provenance.startswith("Publiée sur https://")
    assert c[cibles["liste"]].origine == "Ta liste" and c[cibles["ia"]].origine.startswith("Proposée par l'IA")
    assert c[cibles["adresse"]].destinataire == "Aucune adresse trouvée"


def test_page_et_filtres(cibles):
    with SessionLocal() as s:
        ecartee = s.get(Offer, cibles["ecartee"]).company
        prete = s.get(Offer, cibles["prete"]).company
    c = TestClient(app)
    page = c.get("/spontanees").text
    assert 'href="/spontanees"' in page and "Candidatures spontanées" in page
    assert prete in page and "Relire et envoyer" in page and "Ne plus jamais contacter" in page
    assert ecartee not in page                                       # écartées : masquées par défaut
    assert ecartee in c.get("/spontanees?statut=ecartee").text
    assert "Enregistrer l’adresse" in c.get("/spontanees?statut=adresse").text


def test_envoyer_passe_par_la_validation(cibles, monkeypatch):
    envois = []
    monkeypatch.setattr(tasks.send_approved, "delay", lambda oid: envois.append(oid))
    oid = cibles["prete"]
    r = TestClient(app).post(f"/spontanees/{oid}/envoyer", data={"message": "Bonjour, message relu."},
                             follow_redirects=False)
    assert r.status_code == 303 and envois == [oid]
    with SessionLocal() as s:
        o = s.get(Offer, oid)
        assert o.status == OfferStatus.APPROVED and o.application.short_message == "Bonjour, message relu."
    assert TestClient(app).post(f"/spontanees/{cibles['liste']}/envoyer").status_code == 409   # pas prête


def test_ignorer(cibles):
    r = TestClient(app).post(f"/spontanees/{cibles['ia']}/ignorer", follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as s:
        assert _par_id(s, cibles)[cibles["ia"]].statut == "ignoree"
    assert TestClient(app).post(f"/spontanees/{cibles['relancee']}/ignorer").status_code == 409   # déjà envoyée


def test_ne_plus_jamais_contacter(cibles):
    c = TestClient(app)
    assert c.post(f"/spontanees/{cibles['prete']}/jamais").status_code == 400      # sans confirmation : rien
    assert decideurs.load_oppositions()["adresses"] == []
    c.post(f"/spontanees/{cibles['prete']}/jamais", data={"confirme": "1"})
    opp = decideurs.load_oppositions()
    assert {"claire.durand@kerlab.fr", "contact@kerlab.fr"} <= set(opp["adresses"]) and opp["personnes"]
    c.post(f"/spontanees/{cibles['relancee']}/jamais", data={"confirme": "1"})
    with SessionLocal() as s:
        par = _par_id(s, cibles)
        assert par[cibles["prete"]].statut == "opposition" and par[cibles["prete"]].offer.status == OfferStatus.REJECTED
        envoyee = par[cibles["relancee"]].offer
        assert envoyee.status == OfferStatus.APPLIED and envoyee.application.followup_note   # plus de relance


def test_adresse_saisie_relance_la_redaction(cibles, monkeypatch):
    redactions = []
    monkeypatch.setattr(tasks.write_draft, "delay", lambda oid, force=False: redactions.append((oid, force)))
    oid = cibles["adresse"]
    TestClient(app).post(f"/spontanees/{oid}/adresse", data={"email": "jobs@sansadresse.fr"})
    with SessionLocal() as s:
        o = s.get(Offer, oid)
        assert o.status == OfferStatus.SCORED and o.contact_email == "jobs@sansadresse.fr"
    assert redactions == [(oid, True)]
    decideurs.record_opposition("stop@x.fr")
    assert TestClient(app).post(f"/spontanees/{oid}/adresse", data={"email": "stop@x.fr"}).status_code == 409


def test_entreprise_reperee_ajoutee_a_la_liste(oppositions):
    from app.config import get_settings, load_criteres
    path = get_settings().config_dir / "criteres.yaml"
    saved = path.read_bytes()
    try:
        r = TestClient(app).post("/spontanees/ajouter", data={"nom": "Doctolib"}, follow_redirects=False)
        assert r.status_code == 303 and "Doctolib" in load_criteres()["spontanees"]["entreprises"]
    finally:
        path.write_bytes(saved)
