"""Compétences manquantes cochées sur une offre : ajoutées au profil en un clic, puis offre renotée ou CV réécrit."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app import reglages as R
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus, Score
from app.profile import get_profile

KW = [{"terme": "Pipedrive", "importance": "critique", "present_dans_profil": False, "preuve_profil": None},
      {"terme": "Salesforce", "importance": "important", "present_dans_profil": False, "preuve_profil": None},
      {"terme": "English", "importance": "critique", "present_dans_profil": False, "preuve_profil": None},
      {"terme": "HubSpot", "importance": "important", "present_dans_profil": True, "preuve_profil": "competences"}]


@pytest.fixture
def profil():
    path = R.profil_path()
    before = path.read_text(encoding="utf-8")
    yield
    path.write_text(before, encoding="utf-8")
    get_profile.cache_clear()


def _offer(status=OfferStatus.SCORED, note="score 80"):
    init_db()
    s = SessionLocal()
    o = Offer(source="jooble", external_id=uuid.uuid4().hex, url="https://fr.jooble.org/desc/1", title="Growth Manager",
              company="Kerlab", description="Annonce. " * 50, content_hash=uuid.uuid4().hex)
    s.add(o)
    s.flush()
    o.score = Score(total=60, breakdown={}, ats_keywords=[dict(k) for k in KW], red_flags=[])
    o.set_status(OfferStatus.SCORED, "score 60")
    if status == OfferStatus.REJECTED:
        o.set_status(OfferStatus.REJECTED, note)
    s.commit()
    oid = o.id
    s.close()
    return oid


def test_cases_a_cocher_sans_les_langues(profil):
    oid = _offer()
    html = TestClient(app).get(f"/offers/{oid}").text
    assert 'value="Pipedrive"' in html
    assert 'value="Salesforce"' not in html          # pas critique : plus proposée sur la fiche
    assert 'value="English"' not in html and 'value="HubSpot"' not in html


def test_ajout_au_profil_puis_offre_renotee(profil, monkeypatch):
    lancees = []
    monkeypatch.setattr("app.api.main.dispatch_pipeline", lancees.append)
    oid = _offer(OfferStatus.REJECTED, "score 60 < seuil 70")
    r = TestClient(app).post(f"/offers/{oid}/competences", data={"termes": ["Pipedrive", "Inventé"]},
                             follow_redirects=False)
    assert r.status_code == 303
    comp = R.load_profil_for_edit()["competences"]["hard"]
    assert "Pipedrive" in comp and "Inventé" not in comp and "Salesforce" not in comp
    assert "Pipedrive" in get_profile().all_skills()
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.SCRAPED and o.score is None and lancees == [oid]
    s.close()


def test_pas_de_doublon(profil):
    R.add_competences(["Pipedrive"])
    assert R.add_competences(["looker studio", "Looker  Studio"]) == []
    assert R.load_profil_for_edit()["competences"]["hard"].count("Pipedrive") == 1


def test_rejet_manuel_pas_renote(profil, monkeypatch):
    lancees = []
    monkeypatch.setattr("app.api.main.dispatch_pipeline", lancees.append)
    oid = _offer(OfferStatus.REJECTED, "refus manuel")
    TestClient(app).post(f"/offers/{oid}/competences", data={"termes": ["Salesforce"]})
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.REJECTED and lancees == []
    assert next(k for k in o.score.ats_keywords if k["terme"] == "Salesforce")["present_dans_profil"] is True
    s.close()
