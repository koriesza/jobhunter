from fastapi.testclient import TestClient

from app.api.main import app
from app.db import SessionLocal
from app.models import Offer, OfferStatus
from tests.test_api import _seed


def test_plus_dispo():
    """« Plus disponible » : l'offre passe en REJECTED et sort de la liste, avec la note dans l'historique."""
    oid = _seed()
    c = TestClient(app)
    r = c.post(f"/offers/{oid}/plus-dispo", follow_redirects=False)
    assert r.status_code == 303
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o is not None                      # reste en base : ne sera pas re-scrapée
    assert o.status == OfferStatus.REJECTED
    assert "plus en ligne" in (o.history[-1].note or "")
    s.close()


def test_plus_dispo_ignore_si_envoyee():
    """Candidature déjà partie (APPLIED) : « Plus disponible » ne change rien."""
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.set_status(OfferStatus.APPLIED, "envoyée", force=True)
    s.commit()
    s.close()
    c = TestClient(app)
    r = c.post(f"/offers/{oid}/plus-dispo", follow_redirects=False)
    assert r.status_code == 303
    s = SessionLocal()
    assert s.get(Offer, oid).status == OfferStatus.APPLIED
    s.close()


def test_supprimer():
    """« Supprimer » : l'offre disparaît complètement de la base et la fiche renvoie 404."""
    oid = _seed()
    c = TestClient(app)
    r = c.post(f"/offers/{oid}/supprimer", follow_redirects=False)
    assert r.status_code == 303
    s = SessionLocal()
    assert s.get(Offer, oid) is None
    s.close()
    assert c.get(f"/offers/{oid}").status_code == 404


def test_boutons_sur_la_fiche():
    """La fiche d'une offre à traiter propose « Plus disponible » et « Supprimer »."""
    oid = _seed()
    c = TestClient(app)
    r = c.get(f"/offers/{oid}")
    assert r.status_code == 200
    assert "/plus-dispo" in r.text
    assert "/supprimer" in r.text
