from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from app.agents import autopilot
from app.db import SessionLocal, add_missing_columns
from app.models import Offer, OfferStatus
from tests.test_api import _seed

DEMO = Path(__file__).resolve().parent.parent / "scripts" / "demo_form.html"
CFG = autopilot.DEFAULTS | {"actif": True, "score_min": 80, "max_par_jour": 999, "delai_annulation_minutes": 0,
                            "cocher_consentements": True,
                            # règles de délivrabilité testées à part (test_envoi_regles.py)
                            "montee_en_charge": {"actif": False}, "espacement_minutes": 0,
                            "delai_meme_entreprise_jours": 0}
MARDI_10H = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)      # 10 h à Paris
SAMEDI = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)


def _offer(**fields) -> tuple[int, list[str]]:
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    for k, v in fields.items():
        setattr(o, k, v)
    s.commit()
    s.close()
    return oid


@pytest.fixture(autouse=True)
def profil_reel(monkeypatch):
    # Les tests utilisent le profil d'exemple : on lève le verrou, sauf dans test_verrou_profil_exemple
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)


@pytest.fixture
def notes(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(autopilot, "config", lambda: CFG)
    return sent


def test_verrou_profil_exemple(monkeypatch, notes):
    import json
    import app.config as appconfig
    monkeypatch.undo()
    monkeypatch.setattr(autopilot, "config", lambda: CFG)
    example = json.loads((appconfig.get_settings().config_dir / "profil_maitre.example.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(appconfig, "load_profil_raw", lambda: example)
    assert autopilot.profile_is_example()
    oid = _offer(contact_email="rh@verrou.fr")
    s = SessionLocal()
    assert autopilot.maybe_auto_approve(s, s.get(Offer, oid), CFG, MARDI_10H) == "profil_exemple"
    assert autopilot.tick(s, now=MARDI_10H, notify=notes.append) == {"approuvees": 0, "envoyees": 0, "bloquees": 0}
    s.close()


def test_canal():
    o = Offer(contact_email="rh@x.fr", ats_type="linkedin")
    assert autopilot.channel_for(o, CFG) == "email"
    assert autopilot.channel_for(Offer(ats_type="lever", apply_url="https://jobs.lever.co/a/b"), CFG) == "formulaire"
    assert autopilot.channel_for(Offer(ats_type="linkedin", apply_url="https://www.linkedin.com/jobs/view/1"), CFG) is None
    assert autopilot.channel_for(Offer(ats_type=None, apply_url="https://carrieres.acme.fr/postuler/42"), CFG) == "formulaire"
    assert autopilot.channel_for(Offer(ats_type="indeed", apply_url="https://fr.indeed.com/viewjob?jk=1"), CFG) is None


def test_plage_horaire():
    assert autopilot.in_send_window(CFG, MARDI_10H)
    assert not autopilot.in_send_window(CFG, SAMEDI)
    assert not autopilot.in_send_window(CFG, MARDI_10H.replace(hour=20))


def test_envoi_email_de_bout_en_bout(notes, monkeypatch):
    from app import mailer
    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<id@x>")
    oid = _offer(contact_email="recrutement@kerlab.fr")
    s = SessionLocal()
    stats = autopilot.tick(s, now=MARDI_10H, notify=notes.append)
    s.commit()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.APPLIED and o.application.channel == "email"
    msg = sent[-1]
    assert msg["To"] == "recrutement@kerlab.fr" and "Camille Exemple" in msg["From"]
    assert sorted(p.get_filename()[:3] for p in msg.iter_attachments()) == ["CV_", "Let"]
    assert any("programmé" in n for n in notes) and any("✅" in n for n in notes)
    assert stats["envoyees"] >= 1
    s.close()


def test_le_weekend_rien_ne_part(notes, monkeypatch):
    from app import mailer
    monkeypatch.setattr(mailer, "send", lambda msg: pytest.fail("aucun envoi le samedi"))
    oid = _offer(contact_email="rh@samedi.fr")
    s = SessionLocal()
    autopilot.tick(s, now=SAMEDI, notify=notes.append)
    s.commit()
    assert s.get(Offer, oid).status == OfferStatus.APPROVED       # programmée, partira lundi
    s.close()


def test_plateforme_reste_manuelle_et_red_flags(notes):
    a = _offer(ats_type="linkedin", apply_url="https://www.linkedin.com/jobs/view/42/")
    b = _offer(contact_email="rh@b.fr")
    s = SessionLocal()
    s.get(Offer, b).score.red_flags = ["statut freelance déguisé"]
    s.commit()
    assert autopilot.consider(s, s.get(Offer, a), CFG, MARDI_10H, notes.append) == "manuel"
    assert autopilot.consider(s, s.get(Offer, b), CFG, MARDI_10H, notes.append) == "red_flags"
    s.commit()
    assert s.get(Offer, a).status == OfferStatus.DRAFT_READY
    assert any("toi-même" in n and "linkedin.com/jobs/view/42" in n for n in notes)
    s.close()


def test_plafond_quotidien(notes):
    cfg = dict(CFG)
    ids = [_offer(contact_email=f"rh{i}@p.fr") for i in range(2)]
    s = SessionLocal()
    # neutralise ce que d'autres tests ont déjà approuvé aujourd'hui (même base de test)
    base = autopilot.auto_count_today(s, MARDI_10H)
    cfg["max_par_jour"] = base + 1
    r = [autopilot.maybe_auto_approve(s, s.get(Offer, i), cfg, MARDI_10H) for i in ids]
    assert r == ["email", "plafond"]
    s.close()


def _form_offer(html: str) -> int:
    import tempfile
    p = Path(tempfile.mkdtemp()) / "form.html"
    p.write_text(html, encoding="utf-8")
    return _offer(ats_type="generic", apply_url=p.as_uri(), contact_email=None)


def test_formulaire_incomplet_bloque(notes):
    # liste déroulante obligatoire que rien ne permet de deviner (« comment avez-vous connu l'offre », elle,
    # est désormais toujours remplie : voir test_agent4_erreurs.py)
    html = DEMO.read_text(encoding="utf-8").replace("Comment avez-vous connu cette offre ?", "Quelle équipe vous intéresse ?")
    oid = _form_offer(html)
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert autopilot.maybe_auto_approve(s, o, CFG, MARDI_10H) == "formulaire"
    out = autopilot.send_one(s, o, CFG, notes.append)
    s.commit()
    assert out == "blocked" and o.status == OfferStatus.APPROVED and o.application.auto_send_at is None
    assert "Quelle équipe vous intéresse" in o.application.send_log
    assert o.application.fill_report["consents_checked"]          # la case RGPD, elle, a été cochée
    assert any("Pas envoyée automatiquement" in n for n in notes)
    s.close()


def test_formulaire_complet_envoye(notes):
    html = DEMO.read_text(encoding="utf-8").replace(" required></select>", "></select>").replace(
        '<select id="source" name="source" required>', '<select id="source" name="source">')
    oid = _form_offer(html)
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert autopilot.maybe_auto_approve(s, o, CFG, MARDI_10H) == "formulaire"
    out = autopilot.send_one(s, o, CFG, notes.append)
    s.commit()
    assert out == "submitted" and o.status == OfferStatus.APPLIED
    assert o.application.fill_report["confirmed"] is True        # « Candidature envoyée » détecté
    assert o.application.submission_screenshot
    s.close()


def test_migration_colonnes_manquantes(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE applications (id INTEGER PRIMARY KEY, offer_id INTEGER)"))
    added = add_missing_columns(eng)
    assert "applications.auto_send_at" in added and "applications.channel" in added
    cols = {c["name"] for c in inspect(eng).get_columns("applications")}
    assert {"auto_send_at", "channel", "send_log", "fill_report"} <= cols


def test_verrou_tant_que_profil_non_valide(monkeypatch):
    import app.config as appconfig
    monkeypatch.undo()
    reel = {"identite": {"prenom": "Alex", "nom": "Martin", "email": "alex.martin@example.org"}}
    monkeypatch.setattr(appconfig, "load_profil_raw", lambda: reel)
    assert autopilot.profile_is_example()                      # pas encore validé
    monkeypatch.setattr(appconfig, "load_profil_raw", lambda: reel | {"valide": True})
    assert not autopilot.profile_is_example()


# ───────────── Bouton « Approuver et envoyer » ─────────────

def _approved(**fields):
    oid = _offer(**fields)
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.set_status(OfferStatus.APPROVED, "test")
    s.commit()
    return s, o


@pytest.fixture
def profil_non_exemple(monkeypatch):
    import app.config as appconfig
    monkeypatch.setattr(appconfig, "load_profil_raw",
                        lambda: {"identite": {"prenom": "Alex", "nom": "Martin", "email": "alex@gmail.com"}, "valide": False})


def test_approuver_envoie_par_email(notes, monkeypatch, profil_non_exemple):
    from app import mailer
    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<id@x>")
    s, o = _approved(contact_email="rh@approuve.fr")
    assert autopilot.send_after_approval(s, o, notify=notes.append) == "submitted"
    assert o.status == OfferStatus.APPLIED and sent[-1]["To"] == "rh@approuve.fr"
    s.close()


def test_approuver_plateforme_reste_manuelle(notes, profil_non_exemple):
    s, o = _approved(contact_email=None, ats_type="linkedin", apply_url="https://www.linkedin.com/jobs/view/9")
    assert autopilot.send_after_approval(s, o, notify=notes.append) == "manuel"
    assert o.status == OfferStatus.APPROVED and "toi-même" in o.application.send_log
    s.close()


def test_approuver_refuse_le_profil_exemple(notes):
    s, o = _approved(contact_email="rh@exemple.fr")
    assert autopilot.send_after_approval(s, o, notify=notes.append) == "profil_exemple"
    assert o.status == OfferStatus.APPROVED
    s.close()
