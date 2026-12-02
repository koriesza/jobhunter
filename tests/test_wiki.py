"""Page Wiki : s'affiche, montre la vraie configuration, n'affiche aucun secret."""
from fastapi.testclient import TestClient

from app.api.main import app
from app.config import get_settings


def test_wiki_affiche_la_config_sans_secret(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "mail_password", "abcd efgh ijkl mnop")
    monkeypatch.setattr(s, "mail_address", "moi@gmail.com")
    monkeypatch.setattr(s, "mail_provider", "gmail")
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


def test_wiki_montre_la_zone_deduite_des_villes():
    html = TestClient(app).get("/wiki").text
    assert "Ta zone" in html and "40 km autour (Ille-et-Vilaine (35))" in html     # villes de test : Rennes 40 km
    assert "Hors rayon" in html and "Rennes 40 km" in html
    assert "Lieux acceptés en plus" in html


def test_wiki_explique_la_messagerie():
    html = TestClient(app).get("/wiki").text
    assert 'id="messagerie"' in html and 'href="/messagerie"' in html and "[à compléter : …]" in html


def test_wiki_explique_les_notifications():
    html = TestClient(app).get("/wiki").text
    assert 'id="notifications"' in html and 'href="/notifications"' in html and "Tout marquer comme lu" in html


def test_wiki_explique_la_boite_mail(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "mail_address", "sam@hotmail.fr")
    monkeypatch.setattr(s, "mail_provider", "outlook")
    html = TestClient(app).get("/wiki").text
    assert "Boîte mail (alertes, réponses, envoi par email)" in html and "Se connecter avec Microsoft" in html
    assert "OAuth2" in html and "Transfert et IMAP" in html and "GMAIL_ADDRESS" not in html
