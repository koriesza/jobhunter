"""Réglages → Thème : choix Classique / Liquid glass, enregistré dans data/interface.json."""
import json

import pytest
from fastapi.testclient import TestClient

from app import theme
from app.api.main import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def fichier(tmp_path, monkeypatch):
    p = tmp_path / "interface.json"
    monkeypatch.setattr(theme, "_path", lambda: p)
    return p


def test_classique_par_defaut(fichier, client):
    assert theme.actuel() == "classique"
    assert '<html lang="fr" data-theme="classique" data-mode="systeme">' in client.get("/wiki").text


def test_onglet_theme_dans_les_reglages(fichier, client):
    page = client.get("/reglages").text
    assert 'data-tab="theme"' in page
    assert 'action="/reglages/theme"' in page
    assert "Liquid glass" in page


def test_choisir_liquid_glass(fichier, client):
    r = client.post("/reglages/theme", data={"theme": "verre"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("ok=theme#theme")
    assert json.loads(fichier.read_text(encoding="utf-8")) == {"theme": "verre"}
    assert 'data-theme="verre"' in client.get("/wiki").text
    assert 'data-theme="verre"' in client.get("/reglages").text
    assert "Thème enregistré" in client.get("/reglages?ok=theme").text


def test_theme_inconnu_refuse(fichier, client):
    theme.choisir("verre")
    r = client.post("/reglages/theme", data={"theme": "neon"})
    assert r.status_code == 400
    assert theme.actuel() == "verre"


def test_fichier_illisible_revient_au_classique(fichier):
    fichier.write_text("{pas du json", encoding="utf-8")
    assert theme.actuel() == "classique"
    theme.choisir("verre")
    assert theme.actuel() == "verre"
