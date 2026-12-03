"""Fiche de l'offre : l'envoi d'une candidature se suit en direct (étapes, puis résultat), sans actualiser."""
from fastapi.testclient import TestClient

from app import envoi
from app.api.main import app
from app.db import SessionLocal
from app.models import Offer, OfferStatus
from tests.test_api import _seed


def test_etapes_en_memoire():
    envoi.debut(-1, "Envoi demandé")
    envoi.etape(-1, "Envoi de l'email à rh@exemple.fr")
    e = envoi.etat(-1)
    assert e["etapes"] == ["Envoi demandé", "Envoi de l'email à rh@exemple.fr"] and e["en_cours"]
    envoi.fin(-1)
    assert envoi.etat(-1)["en_cours"] is False
    assert envoi.etat(-2) is None


def test_fiche_suit_l_envoi(monkeypatch):
    import app.worker.tasks as tasks
    monkeypatch.setattr(tasks.send_approved, "delay", lambda oid: None)   # le worker ne part pas
    oid = _seed()
    c = TestClient(app)
    c.post(f"/offers/{oid}/approve", data={"message": "Message."}, follow_redirects=False)

    page = c.get(f"/offers/{oid}").text
    assert f'data-envoi="{oid}"' in page                    # la fiche interroge l'avancement toute seule
    st = c.get(f"/offers/{oid}/envoi").json()
    assert not st["fini"] and st["en_cours"] and st["etapes"] == ["Envoi demandé, démarrage…"]

    envoi.etape(oid, "Ouverture de la page de candidature")
    assert c.get(f"/offers/{oid}/envoi").json()["etapes"][-1] == "Ouverture de la page de candidature"

    s = SessionLocal()
    o = s.get(Offer, oid)
    o.application.send_log = "Email envoyé à rh@exemple.fr (<id>)"
    o.set_status(OfferStatus.APPLIED, "test")
    s.commit()
    s.close()
    envoi.fin(oid)
    st = c.get(f"/offers/{oid}/envoi").json()
    assert st["fini"] and st["envoyee"] and "Email envoyé" in st["compte_rendu"]
    assert 'data-envoi="' not in c.get(f"/offers/{oid}").text    # plus rien à suivre


def test_echec_affiche_le_compte_rendu(monkeypatch):
    import app.worker.tasks as tasks
    monkeypatch.setattr(tasks.send_approved, "delay", lambda oid: None)
    oid = _seed()
    c = TestClient(app)
    c.post(f"/offers/{oid}/approve", data={"message": "Message."}, follow_redirects=False)
    s = SessionLocal()
    s.get(Offer, oid).application.send_log = "Non envoyée : CAPTCHA présent"
    s.commit()
    s.close()
    envoi.fin(oid)
    st = c.get(f"/offers/{oid}/envoi").json()
    assert st["fini"] and not st["envoyee"] and st["compte_rendu"] == "Non envoyée : CAPTCHA présent"
