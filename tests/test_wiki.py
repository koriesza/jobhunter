"""Page Wiki : s'affiche, montre la vraie configuration, n'affiche aucun secret."""
from fastapi.testclient import TestClient

from app.api.main import app
from app.config import get_settings


def test_wiki_affiche_la_config_sans_secret(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "gmail_app_password", "abcd efgh ijkl mnop")
    monkeypatch.setattr(s, "gmail_address", "moi@gmail.com")
    monkeypatch.setattr(s, "mistral_api_key", "sk-SECRET-123")
    r = TestClient(app).get("/wiki")
    assert r.status_code == 200
    html = r.text
    assert "Wiki de JobHunter" in html and 'id="envoi"' in html
    assert "Rien ne part sans ton clic" in html          # profil d'exemple : envoi automatique bloqué
    assert "seuil_acceptation" in html and "75" in html  # valeurs lues dans criteres.yaml
    assert "abcd efgh" not in html and "sk-SECRET" not in html
    assert 'href="/wiki" aria-current="page"' in html


def test_lien_wiki_dans_le_tableau_de_bord():
    with TestClient(app) as client:          # « with » : crée les tables au démarrage
        r = client.get("/")
    assert r.status_code == 200 and 'href="/wiki"' in r.text
