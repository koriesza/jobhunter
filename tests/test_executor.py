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


# ───────────────────────── Garde-fou contrat lu sur la page de l'offre ─────────────────────────

FIXTURE = Path(__file__).parent / "fixtures" / "workday_stage_bdf.json"


def test_contrat_refuse_sur_page():
    import json

    import app.agents.executor as ex
    from app.agents.sourcer import html_to_text
    from app.config import load_criteres

    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    texte = html_to_text(d["jobPostingInfo"]["jobDescription"])

    class FaussePage:
        """Juste les deux méthodes utilisées : wait_for_load_state et inner_text."""
        def __init__(self, texte):
            self.texte = texte

        def wait_for_load_state(self, *a, **k):
            return None

        def inner_text(self, *a, **k):
            return self.texte

    c = load_criteres()                    # critères de test : « stage » dans exclusions_titre et contrat.refuses
    r = ex.contrat_refuse_sur_page(FaussePage(texte), c)
    assert r is not None and r.startswith("Stage") and "stage" in r
    # annonce de CDI neutre : rien
    assert ex.contrat_refuse_sur_page(FaussePage("CDI. Rattaché au RSSI, vous participez à la supervision du SOC."), c) is None
    # mêmes critères sans « stage » : le stage détecté n'est plus refusé
    sans_stage = dict(c)
    sans_stage["contrat"] = {"refuses": [x for x in (c.get("contrat") or {}).get("refuses", [])
                                         if x.lower() not in ("stage", "alternance")]}
    sans_stage["exclusions_titre"] = [w for w in c.get("exclusions_titre", [])
                                      if w.lower() not in ("stage", "stagiaire", "intern", "internship")]
    assert ex.contrat_refuse_sur_page(FaussePage(texte), sans_stage) is None


def test_fill_and_wait_contrat_refuse_sur_page_locale(tmp_path):
    import app.agents.executor as ex
    from app.config import load_criteres

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    try:
        pw = sync_playwright().start()
        pw.chromium.launch(headless=True).close()
        pw.stop()
    except Exception as e:  # Chromium non installé : on saute proprement
        pytest.skip(f"Chromium indisponible : {e}")

    html = ("<html><body><h1>Automatisation IA de process en Cybersécurité H/F</h1>"
            "<p>Type de recrutement : Stage</p>"
            "<p>Durée du stage : 5 à 6 mois à temps plein. Pas d’alternance possible pour cette mission.</p>"
            "<form><input name='name' required><input type='file' name='cv'>"
            "<button type='submit'>Envoyer</button></form></body></html>")
    page_offre = tmp_path / "offre.html"
    page_offre.write_text(html, encoding="utf-8")
    data = ex.ApplicantData(first_name="Jean", last_name="Dupont", email="jean.dupont@example.fr", phone="0600000000")
    outcome, report, shot = ex.fill_and_wait(
        page_offre.as_uri(), data, mode="auto", headless=True,
        screenshot_dir=tmp_path, user_data_dir=tmp_path / "browser", criteres=load_criteres(),
    )
    assert outcome == "contrat_refuse"
    assert report.contrat_detecte is not None and report.contrat_detecte.startswith("Stage")
    assert not report.filled and not report.uploaded and shot is None   # rien n'a été rempli ni capturé


def test_send_one_contrat_refuse(monkeypatch):
    from datetime import datetime, timezone

    from app.agents import autopilot

    notes = []
    monkeypatch.setattr(autopilot, "send_by_form", lambda offer, c, headless=True: (
        "contrat_refuse",
        {"blocked": ["contrat refusé d'après la page de l'offre (Stage : durée du stage : 5 à 6 mois…)"],
         "contrat_detecte": "Stage : durée du stage : 5 à 6 mois…"},
        None,
    ))
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.apply_url = "https://bdf.wd103.myworkdayjobs.com/recrutement-banque-de-france/job/PARIS/Stage-IA_JR101806"
    o.ats_type = "generic"
    o.set_status(OfferStatus.APPROVED)
    o.application.channel = "formulaire"
    o.application.auto_send_at = datetime.now(timezone.utc)
    s.commit()
    out = autopilot.send_one(s, o, dict(autopilot.DEFAULTS), notes.append)
    s.commit()
    assert out == "contrat_refuse"
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.REJECTED
    assert o.application.auto_send_at is None
    assert o.application.send_log.startswith("Non envoyée : contrat refusé")
    assert any("Candidature arrêtée" in n and "Stage" in n for n in notes)
    s.close()
