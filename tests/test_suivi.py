"""Suivi après envoi : entretien, refus de l'employeur, annulation, KPI du cockpit, aperçu PDF."""
from datetime import timezone

from fastapi.testclient import TestClient

from app.api.main import _parse_local, app
from app.db import SessionLocal
from app.models import Offer, OfferStatus
from tests.test_api import _seed


def _applied() -> int:
    oid = _seed()
    c = TestClient(app)
    c.post(f"/offers/{oid}/approve", data={"message": "ok"})
    c.post(f"/offers/{oid}/mark-applied")
    return oid


def _status(oid: int) -> OfferStatus:
    s = SessionLocal()
    try:
        return s.get(Offer, oid).status
    finally:
        s.close()


def test_parse_local_utilise_le_fuseau_du_navigateur():
    d = _parse_local("2026-12-03T14:30", "-60")          # Paris en hiver = UTC+1
    assert d.tzinfo == timezone.utc and (d.hour, d.minute) == (13, 30)
    assert _parse_local("", "-60") is None


def test_entretien_puis_refus_puis_annulation():
    oid = _applied()
    c = TestClient(app)
    assert "Entretien obtenu" in c.get(f"/offers/{oid}").text

    r = c.post(f"/offers/{oid}/interview", data={"interview_at": "2026-12-03T14:30", "tz": "-60", "note": "Visio avec la DRH"},
               follow_redirects=False)
    assert r.status_code == 303 and _status(oid) == OfferStatus.INTERVIEW
    s = SessionLocal()
    a = s.get(Offer, oid).application
    assert a.interview_note == "Visio avec la DRH" and a.response_at is not None
    assert a.interview_at.replace(tzinfo=None).hour == 13
    s.close()

    page = c.get("/").text                               # entretien visible dans « À traiter » et le cockpit
    assert "Growth Manager" in page and "entretien" in page

    c.post(f"/offers/{oid}/employer-reject", data={"note": "Profil plus senior retenu"})
    assert _status(oid) == OfferStatus.EMPLOYER_REJECTED
    assert "Profil plus senior retenu" in c.get(f"/offers/{oid}").text

    c.post(f"/offers/{oid}/reopen")                      # erreur de clic : retour à l'entretien
    assert _status(oid) == OfferStatus.INTERVIEW
    c.post(f"/offers/{oid}/reopen")                      # puis à « Envoyée »
    assert _status(oid) == OfferStatus.APPLIED


def test_refus_sans_entretien_et_taux_de_reponse():
    oid = _applied()
    c = TestClient(app)
    c.post(f"/offers/{oid}/employer-reject")
    assert _status(oid) == OfferStatus.EMPLOYER_REJECTED
    assert "taux de réponse" in c.get("/").text


def test_suivi_refuse_avant_envoi():
    oid = _seed()                                        # DRAFT_READY : pas encore envoyée
    r = TestClient(app).post(f"/offers/{oid}/interview", data={"interview_at": ""})
    assert r.status_code == 409 and _status(oid) == OfferStatus.DRAFT_READY


def test_apercu_pdf_inline():
    oid = _seed()
    c = TestClient(app)
    assert c.get(f"/files/{oid}/cv").headers["content-disposition"].startswith("attachment")
    r = c.get(f"/files/{oid}/cv?inline=1")
    assert r.headers["content-disposition"].startswith("inline") and r.content[:4] == b"%PDF"
