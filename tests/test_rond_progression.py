"""Progression en direct du dashboard : rond par offre + ligne des files (route /pipeline/files + rendu)."""
import uuid

from fastapi.testclient import TestClient

from app import avancement
from app.agents.scorer import ScorerAgent
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer
from tests.conftest import OFFER_TEXT, FakeLLM, good_scoring
from tests.test_api import _seed


def test_route_files():
    _seed()                      # une offre DRAFT_READY en base
    c = TestClient(app)
    r = c.get("/pipeline/files")
    assert r.status_code == 200
    data = r.json()
    for k in ("SCRAPED", "SCORED", "DRAFT_READY"):
        assert isinstance(data[k], int)
    assert data["DRAFT_READY"] >= 1
    assert isinstance(data["en_cours"], dict)


def test_en_cours_dans_la_route():
    _seed()
    c = TestClient(app)
    oid = 987654
    avancement.etape(oid, "Lettre", 75)
    try:
        data = c.get("/pipeline/files").json()
        assert data["en_cours"][str(oid)]["etape"] == "Lettre"
        assert data["en_cours"][str(oid)]["pct"] == 75
    finally:
        avancement.fin(oid)
    assert str(oid) not in c.get("/pipeline/files").json()["en_cours"]


def test_dashboard_ligne_des_files():
    _seed()
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200
    html = r.text
    assert "stage-bar" in html
    assert 'data-file="SCRAPED"' in html
    assert 'data-file="SCORED"' in html
    assert "/pipeline/files" in html
    assert "stage-ring" not in html      # l'ancien rond est parti


def test_rond_par_offre_en_scored():
    init_db()
    s = SessionLocal()
    key = uuid.uuid4().hex
    o = Offer(source="manual", external_id=key, url="https://example.org", title="Growth Manager (H/F)",
              company="Kerlab", location="Rennes", description=OFFER_TEXT, content_hash=key)
    s.add(o)
    s.flush()
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(s, o)   # l'offre passe en SCORED
    s.commit()
    oid = o.id
    s.close()
    c = TestClient(app)
    html = c.get("/?status=SCORED").text
    assert f'data-offer-ring="{oid}"' in html
