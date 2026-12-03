"""Rond de progression sur les files « Scrapée » et « Scorée » du dashboard (route /pipeline/files + rendu)."""
from fastapi.testclient import TestClient

from app.api.main import app
from tests.test_api import _seed


def test_route_files():
    _seed()                      # une offre DRAFT_READY en base
    c = TestClient(app)
    r = c.get("/pipeline/files")
    assert r.status_code == 200
    data = r.json()
    assert set(data) == {"SCRAPED", "SCORED", "DRAFT_READY"}
    assert all(isinstance(v, int) for v in data.values())
    assert data["DRAFT_READY"] >= 1


def test_rond_dans_le_dashboard():
    _seed()
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200
    html = r.text
    assert 'data-file="SCRAPED"' in html
    assert 'data-file="SCORED"' in html
    assert "stage-ring" in html
    assert "/pipeline/files" in html
