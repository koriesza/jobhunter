"""Agent 4 de bout en bout sur le formulaire local (Chromium headless) : il remplit, puis refuse
d'envoyer tant que des champs requis restent vides, et n'envoie rien si on annule."""
import threading
import time
from pathlib import Path

import pytest

from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus
from tests.test_api import _seed

DEMO = (Path(__file__).resolve().parent.parent / "scripts" / "demo_form.html").as_uri()
pytest.importorskip("playwright")


def test_envoi_bloque_puis_annule(monkeypatch):
    import app.agents.executor as ex
    import app.notify as notify_mod

    sent: list[str] = []
    monkeypatch.setattr(notify_mod, "notify", lambda t: sent.append(t))

    init_db()
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.apply_url = DEMO
    o.set_status(OfferStatus.APPROVED)
    s.commit()
    s.close()

    def human():
        def app_state():
            db = SessionLocal()
            a = db.get(Offer, oid).application
            db.close()
            return a
        for _ in range(200):                      # attend le pré-remplissage
            if app_state().filled_at:
                break
            time.sleep(0.1)
        db = SessionLocal()
        db.get(Offer, oid).application.submit_decision = "confirm"
        db.commit()
        db.close()
        for _ in range(200):                      # attend le blocage (consentement non coché)
            if app_state().submit_decision is None:
                break
            time.sleep(0.1)
        db = SessionLocal()
        db.get(Offer, oid).application.submit_decision = "cancel"
        db.commit()
        db.close()

    t = threading.Thread(target=human)
    t.start()
    outcome = ex.run_for_offer(oid, headless=True)
    t.join(timeout=30)

    assert outcome == "cancelled"
    assert any("Formulaire pré-rempli" in m for m in sent)
    assert any("Envoi bloqué" in m and "24 mois" in m for m in sent)
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.APPROVED and o.application.applied_at is None
    assert o.application.fill_report["uploaded"]          # CV + lettre bien joints
    s.close()
