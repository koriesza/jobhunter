"""File « CAPTCHA en rafale » : pré-calcul des réponses, file d'attente, session groupée et tableau de bord.
Aucun réseau, aucun vrai LLM ; Chromium headless ignoré proprement s'il est absent."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents import autopilot, executor as ex  # noqa: E402
from app.agents.answerer import AnswerContext, Answerer, Memory, Question  # noqa: E402
import app.api.main as main  # noqa: E402
from app.models import Application, Offer, OfferStatus, Score  # noqa: E402
from app.schemas import MasterProfile  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = (Path(__file__).resolve().parent / "fixtures" / "captcha_form.html").as_uri()
CFG = {"actif": True, "seuil_confiance": 70, "modele": ""}


def _require_chromium() -> None:
    try:
        with sync_playwright() as pw:
            pw.chromium.launch(headless=True).close()
    except Exception as e:  # Chromium non installé : on saute proprement
        pytest.skip(f"Chromium indisponible : {e}")


def _profile() -> MasterProfile:
    raw = json.loads((ROOT / "config" / "profil_maitre.example.json").read_text(encoding="utf-8"))
    return MasterProfile.model_validate(raw)


def _answerer(tmp_path: Path, precomputed: list[dict]) -> Answerer:
    ctx = AnswerContext(profile=_profile(), company="Kerlab", title="Growth Manager", offer_source="ashby")
    return Answerer(ctx, llm=object(), mode="dashboard", memory=Memory(tmp_path / "memoire.json"),
                    cfg=CFG, precomputed=precomputed)


def _seed_queue_offer(session, ext_id: str, status: OfferStatus, score_total: int,
                      fill_report: dict, applied_at=None) -> Offer:
    o = Offer(
        source="manual", external_id=ext_id, url=f"https://example.org/{ext_id}",
        title=f"Poste {ext_id}", company="Acme", description="Description",
        content_hash=f"hash-{ext_id}", status=status,
    )
    o.score = Score(total=score_total, breakdown={}, ats_keywords=[])
    o.application = Application(cv_json={}, letter_json={}, fill_report=fill_report, applied_at=applied_at)
    session.add(o)
    session.flush()
    return o


# ───────────────────────── 1. Mode auto + CAPTCHA ─────────────────────────

def test_fill_and_wait_auto_captcha_appelle_repondeur(tmp_path):
    _require_chromium()
    calls: list[tuple] = []

    class FakeAnswerer:
        def run(self, page, report):
            calls.append((page, report))
            return []

    data = ex.ApplicantData(first_name="Marie", last_name="Dupont", email="marie.dupont@example.org")
    outcome, report, _ = ex.fill_and_wait(
        FIXTURE, data, mode="auto", headless=True,
        user_data_dir=tmp_path / "p", screenshot_dir=tmp_path, answerer=FakeAnswerer(),
    )
    assert outcome == "blocked"
    assert report.captcha_bloque is True
    assert len(calls) == 1


# ───────────────────────── 2. FillReport par défaut ─────────────────────────

def test_fill_report_captcha_bloque_defaut():
    assert ex.FillReport().as_dict()["captcha_bloque"] is False


# ───────────────────────── 3. Réponses pré-calculées ─────────────────────────

def test_from_precomputed(tmp_path):
    precomputed = [
        {"label": "Prétentions salariales", "kind": "text", "categorie": "fait",
         "proposed": "48000", "source": "pretentions_chiffre_unique", "confiance": 85, "a_valider": True},
        {"label": "Mode de travail", "kind": "radio", "categorie": "choix",
         "proposed": "hybride", "source": "teletravail_souhaite", "confiance": 90, "a_valider": False},
        {"label": "Disponibilité", "kind": "text", "categorie": "fait",
         "proposed": "", "source": "disponibilite", "confiance": 90, "a_valider": False},
        {"label": "Permis", "kind": "text", "categorie": "fait",
         "proposed": None, "source": "aucune", "confiance": 0, "a_valider": True},
    ]
    a = _answerer(tmp_path, precomputed)

    # Entrée texte reprise : proposed, source, confiance, a_valider gardés, why renseigné
    q_txt = Question(qid="q1", kind="text", label="Prétentions salariales")
    assert a._from_precomputed(q_txt) is True
    assert q_txt.proposed == "48000"
    assert q_txt.source == "pretentions_chiffre_unique"
    assert q_txt.confiance == 85
    assert q_txt.categorie == "fait"
    assert q_txt.a_valider is True
    assert q_txt.why.startswith("réponse préparée")

    # Type radio avec option en casse différente → casse exacte de l'option recopiée
    q_radio = Question(qid="q2", kind="radio", label="Mode de travail",
                       options=["Présentiel", "Hybride", "Télétravail complet"])
    assert a._from_precomputed(q_radio) is True
    assert q_radio.proposed == "Hybride"
    assert q_radio.source == "teletravail_souhaite"
    assert q_radio.confiance == 90
    assert q_radio.a_valider is False

    # Option absente → False
    q_absent = Question(qid="q3", kind="radio", label="Mode de travail",
                        options=["Présentiel", "Sur site"])
    assert a._from_precomputed(q_absent) is False
    assert q_absent.proposed is None

    # kind différent → False
    q_kind = Question(qid="q4", kind="textarea", label="Prétentions salariales")
    assert a._from_precomputed(q_kind) is False
    assert q_kind.proposed is None

    # proposed vide ou None → False
    q_vide = Question(qid="q5", kind="text", label="Disponibilité")
    assert a._from_precomputed(q_vide) is False
    q_none = Question(qid="q6", kind="text", label="Permis")
    assert a._from_precomputed(q_none) is False


def test_make_answerer_precomputed(session, offer):
    prof = _profile()
    # offer.application est None : pas de precomputed
    a0 = ex.make_answerer(offer, prof, "dashboard")
    assert a0 is not None and a0.precomputed == []

    qs = [{"label": "Prétentions", "kind": "text", "proposed": "45000"}]
    offer.application = Application(cv_json={}, letter_json={}, fill_report={"captcha_bloque": False, "questions": qs})
    session.flush()
    a1 = ex.make_answerer(offer, prof, "dashboard")
    assert a1 is not None and a1.precomputed == []

    offer.application.fill_report = {"captcha_bloque": True, "questions": qs}
    session.flush()
    a2 = ex.make_answerer(offer, prof, "dashboard")
    assert a2 is not None and a2.precomputed == qs


# ───────────────────────── 4. File CAPTCHA ─────────────────────────

def test_captcha_queue(session):
    o_80 = _seed_queue_offer(session, "a80", OfferStatus.APPROVED, 80, {"captcha_bloque": True})
    o_90 = _seed_queue_offer(session, "a90", OfferStatus.APPROVED, 90, {"captcha_bloque": True})
    _seed_queue_offer(session, "ano", OfferStatus.APPROVED, 95, {"captcha_bloque": False})
    _seed_queue_offer(session, "app", OfferStatus.APPLIED, 99, {"captcha_bloque": True},
                      applied_at=datetime.now(timezone.utc))

    assert ex.captcha_queue(session) == [o_90.id, o_80.id]


# ───────────────────────── 5. Session en rafale ─────────────────────────

def test_run_captcha_batch(monkeypatch):
    import app.db as db_mod
    import app.notify as notify_mod

    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr(db_mod, "session_scope", fake_scope)
    monkeypatch.setattr(ex, "captcha_queue", lambda db: [10, 20, 30])

    called: list[tuple] = []
    outcomes = iter(["submitted", "cancelled", RuntimeError("boom")])

    def fake_run(oid, mode="dashboard", **kw):
        called.append((oid, mode, kw))
        nxt = next(outcomes)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(ex, "run_for_offer", fake_run)
    notes: list[str] = []
    monkeypatch.setattr(notify_mod, "notify", notes.append)

    res = ex.run_captcha_batch(timeout_s=120)

    assert res == {"submitted": 1, "cancelled": 1, "error": 1}
    assert called == [
        (10, "dashboard", {"timeout_s": 120}),
        (20, "dashboard", {"timeout_s": 120}),
        (30, "dashboard", {"timeout_s": 120}),
    ]
    assert len(notes) == 1
    assert "1 envoyée(s), 2 laissée(s) dans la file" in notes[0]


def test_run_captcha_batch_vide_et_system_exit(monkeypatch):
    import app.db as db_mod
    import app.notify as notify_mod

    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr(db_mod, "session_scope", fake_scope)
    notes: list[str] = []
    monkeypatch.setattr(notify_mod, "notify", notes.append)

    monkeypatch.setattr(ex, "captcha_queue", lambda db: [])
    assert ex.run_captcha_batch() == {}
    assert notes == ["🧩 Aucune candidature en attente de CAPTCHA."]

    notes.clear()
    monkeypatch.setattr(ex, "captcha_queue", lambda db: [99])
    monkeypatch.setattr(ex, "run_for_offer", lambda oid, mode="dashboard", **kw: (_ for _ in ()).throw(SystemExit("pas APPROVED")))
    assert ex.run_captcha_batch() == {"error": 1}
    assert len(notes) == 1 and "0 envoyée(s), 1 laissée(s) dans la file" in notes[0]


def test_autopilot_send_one_captcha_notif(session, offer, monkeypatch):
    offer.apply_url = "https://example.org/apply"
    offer.ats_type = "generic"
    offer.set_status(OfferStatus.APPROVED, force=True)
    offer.application = Application(
        cv_json={}, letter_json={}, channel="formulaire", auto_send_at=datetime.now(timezone.utc),
    )
    session.flush()
    monkeypatch.setattr(
        autopilot, "send_by_form",
        lambda o, c, headless=True: (
            "blocked",
            {"blocked": ["CAPTCHA présent (pas de contournement : à envoyer toi-même)"],
             "captcha_bloque": True, "questions": []},
            None,
        ),
    )
    notes: list[str] = []
    out = autopilot.send_one(session, offer, dict(autopilot.DEFAULTS), notify=notes.append)
    assert out == "blocked"
    assert offer.application.auto_send_at is None
    assert offer.application.send_log.startswith("Non envoyée : CAPTCHA")
    assert offer.application.fill_report["captcha_bloque"] is True
    assert len(notes) == 1
    assert notes[0].startswith("🧩 En file CAPTCHA : ")
    assert "Valider mes CAPTCHA" in notes[0]


# ───────────────────────── 6. Routes API ─────────────────────────

def test_api_captcha_rafale_routes(monkeypatch):
    started: list[bool] = []
    stopped: list[bool] = []
    monkeypatch.setattr(main, "launch_captcha_batch", lambda: started.append(True) or True)
    monkeypatch.setattr(main, "stop_captcha_batch", lambda: stopped.append(True) or True)

    client = TestClient(main.app)
    r1 = client.post("/captcha/rafale", follow_redirects=False)
    assert r1.status_code == 303
    assert r1.headers["location"] == "/"
    assert len(started) == 1

    r2 = client.post("/captcha/rafale/arreter", follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers["location"] == "/"
    assert len(stopped) == 1


# ───────────────────────── 7. Lancement Agent 4 factorisé ─────────────────────────

def test_launch_fill_commande(monkeypatch):
    calls: list[tuple] = []

    class FakePopen:
        def __init__(self, args, **kw):
            calls.append((args, kw))

        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(main, "_FILL_PROCS", {})
    monkeypatch.setattr(main, "filling", lambda key: False)
    monkeypatch.setattr(main, "filling_other", lambda key: False)

    assert main.launch_fill(42) is True
    assert len(calls) == 1
    args, kw = calls[0]
    assert args[1:] == ["-m", "app.agents.executor", "--offer-id", "42"]
    assert kw["env"]["PYTHONIOENCODING"] == "utf-8"


def test_launch_captcha_batch_et_stop(monkeypatch):
    calls: list[tuple] = []
    terminated: list[bool] = []

    class FakePopen:
        def __init__(self, args, **kw):
            calls.append((args, kw))
            self.done = False

        def poll(self):
            return 0 if self.done else None

        def terminate(self):
            terminated.append(True)
            self.done = True

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(main, "_FILL_PROCS", {})

    assert main.launch_captcha_batch() is True
    assert len(calls) == 1
    assert calls[0][0][1:] == ["-m", "app.agents.executor", "--captcha-batch"]
    assert main.filling(main.CAPTCHA_KEY) is True
    assert main.launch_captcha_batch() is False
    assert main.launch_fill(42) is False
    assert len(calls) == 1

    assert main.stop_captcha_batch() is True
    assert len(terminated) == 1
    assert main.filling(main.CAPTCHA_KEY) is False
    assert main.stop_captcha_batch() is False
