"""Fonctionnalités activables : chaque interrupteur coupe bien ce qu'il annonce, et rien d'autre."""
import pytest
import yaml
from fastapi.testclient import TestClient

from app import features, notify as notify_mod
from app.api.main import app
from app.config import get_settings, load_criteres


@pytest.fixture
def cfg_files():
    """Remet criteres.yaml de test dans son état d'origine après chaque test."""
    p = get_settings().config_dir / "criteres.yaml"
    saved = p.read_bytes()
    yield p
    p.write_bytes(saved)


def _set(**paths):
    p = get_settings().config_dir / "criteres.yaml"
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    for dotted, value in paths.items():
        node = data
        *parents, last = dotted.split("__")
        for k in parents:
            node = node.setdefault(k, {})
        node[last] = value
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_cle_absente_vaut_le_defaut():
    assert features.enabled("redaction", {}) is True
    assert features.enabled("pages_carrieres", {}) is True
    assert features.enabled("notifications", {}) is True
    assert features.enabled("pilote", {}) is False
    assert features.enabled("alertes", {}) is False


def test_lit_les_cles_existantes():
    c = {"envoi_automatique": {"actif": True}, "fonctionnalites": {"redaction": False}}
    assert features.enabled("pilote", c) is True
    assert features.enabled("redaction", c) is False


def test_formulaire_ecrit_chaque_interrupteur():
    ch = features.form_changes({"feat_alertes": "1", "feat_redaction": "1"})
    assert ch[("alertes_email", "actif")] is True
    assert ch[("fonctionnalites", "redaction")] is True
    assert ch[("fonctionnalites", "pages_carrieres")] is False
    assert ch[("envoi_automatique", "actif")] is False


def test_onglet_fonctionnalites_enregistre(cfg_files):
    client = TestClient(app)
    page = client.get("/reglages")
    assert page.status_code == 200 and "Ce que JobHunter fait pour toi" in page.text
    r = client.post("/reglages/criteres/fonctionnalites",
                    data={"feat_alertes": "1", "feat_pages_carrieres": "1", "feat_notifications": "1"},
                    follow_redirects=False)
    assert r.status_code == 303
    c = load_criteres()
    assert c["fonctionnalites"]["redaction"] is False
    assert c["fonctionnalites"]["pages_carrieres"] is True
    assert c["questions_personnalisees"]["actif"] is False
    assert c["envoi_automatique"]["actif"] is False


def test_notifications_coupees(cfg_files, monkeypatch):
    sent = []
    monkeypatch.setattr(notify_mod.httpx, "post", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(get_settings(), "discord_webhook_url", "https://discord.example/hook")
    _set(fonctionnalites__notifications=False)
    notify_mod.notify("test")
    assert sent == []


def test_redaction_coupee_garde_l_offre_qualifiee(cfg_files, monkeypatch, session, offer):
    from app.models import OfferStatus, Score
    from app.worker import tasks
    _set(fonctionnalites__redaction=False)
    offer.status = OfferStatus.SCORED
    offer.score = Score(total=80, breakdown={}, ats_keywords=[], model="t")
    session.commit()
    notes = []
    monkeypatch.setattr(tasks, "notify", notes.append)
    monkeypatch.setattr(tasks, "session_scope", _scope(session))
    called = []
    monkeypatch.setattr(tasks.WriterAgent, "run", lambda self, db, o: called.append(o.id))
    assert tasks.write_draft.run(offer.id) is None
    assert called == [] and notes and "qualifiée" in notes[0]
    assert offer.status == OfferStatus.SCORED


def _scope(session):
    from contextlib import contextmanager

    @contextmanager
    def scope():
        yield session
    return scope
