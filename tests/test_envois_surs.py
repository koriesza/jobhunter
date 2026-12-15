"""Envois sûrs : réservation en base avant envoi, reprise après coupure et base libre pendant le réseau."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import config as appconfig, db as app_db, features, mailer, notify as notify_mod, suivi
from app.agents import autopilot, contacts, enrich, inbox, relances, spontaneous as sp, vie
from app.agents.inbox import Mail, ReponseRecruteur
from app.api import main as api_main
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Application, InboxMessage, Offer, OfferStatus, Score, SentEmail, utcnow
from app.worker import tasks
from tests.conftest import FakeLLM
from tests.test_autopilot import CFG, MARDI_10H, _offer


class Coupure(BaseException):
    """Arrêt brutal simulé : échappe à `except Exception` comme une coupure de courant ou un kill."""


@pytest.fixture(autouse=True)
def profil_reel(monkeypatch):
    init_db()
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)
    monkeypatch.setattr(autopilot, "config", lambda: CFG)


@pytest.fixture
def cleanup():
    offer_ids: list[int] = []
    yield offer_ids
    if not offer_ids:
        return
    s = SessionLocal()
    try:
        s.execute(delete(SentEmail).where(SentEmail.offer_id.in_(offer_ids)))
        s.execute(delete(InboxMessage).where(InboxMessage.offer_id.in_(offer_ids)))
        for oid in offer_ids:
            o = s.get(Offer, oid)
            if o is not None:
                s.delete(o)
        s.commit()
    finally:
        s.close()


def _new_offer(offer_ids: list[int], **fields) -> int:
    oid = _offer(**fields)
    offer_ids.append(oid)
    return oid


def _make_approved(
    offer_ids: list[int],
    channel: str = "email",
    auto_send_at: Optional[datetime] = MARDI_10H,
    **fields,
) -> int:
    oid = _new_offer(offer_ids, **fields)
    s = SessionLocal()
    try:
        o = s.get(Offer, oid)
        o.set_status(OfferStatus.APPROVED, "test")
        o.application.channel = channel
        o.application.approved_at = MARDI_10H
        o.application.auto_send_at = auto_send_at
        s.commit()
    finally:
        s.close()
    return oid


def _make_sent_offer(
    offer_ids: list[int],
    company: str,
    email: str,
    days_ago: int,
    mid: str,
    title: str = "Growth Manager",
) -> int:
    s = SessionLocal()
    try:
        o = Offer(
            source="manual",
            external_id=f"{company}-{mid}",
            url="https://example.org",
            title=title,
            company=company,
            location="Rennes",
            description="x" * 400,
            contact_email=email,
            content_hash=f"h-{company}-{mid}",
        )
        s.add(o)
        s.flush()
        o.score = Score(total=90, breakdown={}, ats_keywords=[], red_flags=[])
        o.application = Application(
            cv_json={},
            letter_json={},
            channel="email",
            email_subject=f"Candidature {title}",
            langue="fr",
            applied_at=MARDI_10H - timedelta(days=days_ago),
        )
        for st in (OfferStatus.SCORED, OfferStatus.DRAFT_READY, OfferStatus.APPROVED, OfferStatus.APPLIED):
            o.set_status(st)
        suivi.record_sent(s, o.id, email, f"Candidature {title}", mid, when=MARDI_10H - timedelta(days=days_ago))
        s.commit()
        oid = o.id
        offer_ids.append(oid)
        return oid
    finally:
        s.close()


def _assert_db_libre() -> None:
    """Vérifie qu'aucune écriture non validée ne verrouille SQLite pendant un appel réseau."""
    conn = sqlite3.connect(app_db.engine.url.database, timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    finally:
        conn.close()


# ───────────────────────── 1. Coupure juste après l'envoi ─────────────────────────

def test_1_coupure_juste_apres_envoi(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    addr = f"rh-{tag}@envois-surs.test"
    company = f"Kerlab-{tag}"
    oid = _make_approved(cleanup, contact_email=addr, company=company, auto_send_at=MARDI_10H - timedelta(minutes=5))

    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or f"<m-{len(sent)}@test>")

    def notify_coupe(texte: str):
        if "✅" in texte and company in texte:
            raise Coupure("coupure après envoi")

    s1 = SessionLocal()
    try:
        with pytest.raises(Coupure):
            autopilot.tick(s1, now=MARDI_10H, notify=notify_coupe)
        s1.rollback()
    finally:
        s1.close()

    s2 = SessionLocal()
    try:
        autopilot.tick(s2, now=MARDI_10H, notify=lambda t: None)
        o = s2.get(Offer, oid)
        assert o.status == OfferStatus.APPLIED
        assert o.application.send_started_at is None
        assert len([m for m in sent if m["To"] == addr]) == 1
        assert s2.query(SentEmail).filter_by(offer_id=oid).count() == 1
    finally:
        s2.close()


# ───────────────────────── 2. Coupure pendant l'envoi ─────────────────────────

def test_2_coupure_pendant_envoi_et_reprise(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    addr = f"rh-{tag}@envois-surs.test"
    company = f"Kerlab-{tag}"
    oid = _make_approved(cleanup, contact_email=addr, company=company, auto_send_at=MARDI_10H - timedelta(minutes=5))

    sent = []
    couper = True

    def send_coupe(msg):
        sent.append(msg)
        if couper and msg["To"] == addr:
            raise Coupure("coupure pendant l'envoi")
        return f"<m-{len(sent)}@test>"

    monkeypatch.setattr(mailer, "send", send_coupe)

    s1 = SessionLocal()
    try:
        with pytest.raises(Coupure):
            autopilot.tick(s1, now=MARDI_10H, notify=lambda t: None)
        s1.rollback()
    finally:
        s1.close()

    assert len([m for m in sent if m["To"] == addr]) == 1

    couper = False
    s2 = SessionLocal()
    try:
        # Un nouveau passage ne renvoie rien tant que la réservation est en place
        autopilot.tick(s2, now=MARDI_10H, notify=lambda t: None)
        assert len([m for m in sent if m["To"] == addr]) == 1
        assert s2.get(Offer, oid).application.send_started_at is not None

        # Reprise des envois interrompus
        notes: list[str] = []
        n = autopilot.reprendre_interrompus(s2, avant=utcnow() + timedelta(minutes=1), notify=notes.append)
        assert n == 1
        o = s2.get(Offer, oid)
        assert o.status == OfferStatus.APPROVED
        assert o.application.send_log == autopilot.ENVOI_INTERROMPU
        assert o.application.auto_send_at is None
        assert o.application.send_started_at is None
        assert len(notes) == 1 and "Envoi interrompu" in notes[0] and company in notes[0]

        # Un autre tick ne renvoie toujours rien (envoi automatique coupé)
        autopilot.tick(s2, now=MARDI_10H, notify=lambda t: None)
        assert len([m for m in sent if m["To"] == addr]) == 1

        # Clic volontaire (send_after_approval) : envoie bien
        monkeypatch.setattr(
            appconfig,
            "load_profil_raw",
            lambda: {"identite": {"prenom": "Alex", "nom": "Martin", "email": "alex@gmail.com"}, "valide": True},
        )
        notes_clic: list[str] = []
        assert autopilot.send_after_approval(s2, o, notify=notes_clic.append) == "submitted"
        assert o.status == OfferStatus.APPLIED
        assert len([m for m in sent if m["To"] == addr]) == 2
    finally:
        s2.close()


# ───────────────────────── 3. Réservation ─────────────────────────

def test_3_reservation_deux_sessions(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    oid = _make_approved(cleanup, contact_email=f"rh-{tag}@envois-surs.test", company=f"Resa-{tag}")

    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<m@test>")

    s1, s2 = SessionLocal(), SessionLocal()
    try:
        o1 = s1.get(Offer, oid)
        o2 = s2.get(Offer, oid)
        assert autopilot._reserver(s1, o1, programme=False) is True
        started_at = o1.application.send_started_at
        assert started_at is not None

        notes: list[str] = []
        res = autopilot.send_one(s2, o2, CFG, notify=notes.append, programme=False)
        assert res == "deja_en_cours"
        assert sent == []
        assert notes == []

        s1.refresh(o1)
        s1.refresh(o1.application)
        assert o1.status == OfferStatus.APPROVED
        assert o1.application.send_started_at == started_at
        assert o1.application.auto_send_at == MARDI_10H
        assert o1.application.send_log is None
        assert o1.application.applied_at is None
    finally:
        s1.close()
        s2.close()


# ───────────────────────── 4. Annulée ou rejetée entre-temps ─────────────────────────

@pytest.mark.parametrize("action", ["annulee", "rejetee"])
def test_4_annulee_ou_rejetee_entre_temps(action, monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    addr1 = f"rh1-{tag}@envois-surs.test"
    addr2 = f"rh2-{tag}@envois-surs.test"
    oid1 = _make_approved(cleanup, contact_email=addr1, company=f"Un-{tag}", auto_send_at=MARDI_10H - timedelta(minutes=20))
    oid2 = _make_approved(cleanup, contact_email=addr2, company=f"Deux-{tag}", auto_send_at=MARDI_10H - timedelta(minutes=10))

    sent = []

    def fake_send(msg):
        sent.append(msg["To"])
        if msg["To"] == addr1:
            autre = SessionLocal()
            try:
                o2 = autre.get(Offer, oid2)
                if action == "annulee":
                    o2.application.auto_send_at = None
                else:
                    o2.set_status(OfferStatus.REJECTED, "rejetée entre-temps")
                autre.commit()
            finally:
                autre.close()
        return f"<m-{len(sent)}@test>"

    monkeypatch.setattr(mailer, "send", fake_send)

    s = SessionLocal()
    try:
        stats = autopilot.tick(s, now=MARDI_10H, notify=lambda t: None)
        assert addr1 in sent
        assert addr2 not in sent
        assert stats["bloquees"] == 0
        s.expire_all()
        assert s.get(Offer, oid1).status == OfferStatus.APPLIED
        o2 = s.get(Offer, oid2)
        assert o2.application.applied_at is None
        if action == "annulee":
            assert o2.status == OfferStatus.APPROVED and o2.application.auto_send_at is None
        else:
            assert o2.status == OfferStatus.REJECTED
    finally:
        s.close()


# ───────────────────────── 5. Enregistré avant de notifier ─────────────────────────

def test_5_enregistre_avant_de_notifier(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]

    # Succès : l'autre session lit déjà APPLIED au moment où notify reçoit « ✅ »
    oid_ok = _make_approved(cleanup, contact_email=f"ok-{tag}@envois-surs.test", company=f"Ok-{tag}")
    monkeypatch.setattr(mailer, "send", lambda msg: "<ok@test>")
    vu_ok = []

    def check_ok(texte: str):
        if "✅" in texte:
            s_ext = SessionLocal()
            try:
                o = s_ext.get(Offer, oid_ok)
                vu_ok.append((o.status, o.application.send_started_at))
            finally:
                s_ext.close()

    s = SessionLocal()
    try:
        assert autopilot.send_one(s, s.get(Offer, oid_ok), CFG, notify=check_ok) == "submitted"
        assert vu_ok == [(OfferStatus.APPLIED, None)]
    finally:
        s.close()

    # Erreur : l'autre session lit déjà send_log « Erreur… » et send_started_at nul
    oid_err = _make_approved(cleanup, contact_email=f"err-{tag}@envois-surs.test", company=f"Err-{tag}")

    def boom(msg):
        raise RuntimeError("SMTP en panne")

    monkeypatch.setattr(mailer, "send", boom)
    vu_err = []

    def check_err(texte: str):
        if "⛔" in texte:
            s_ext = SessionLocal()
            try:
                o = s_ext.get(Offer, oid_err)
                vu_err.append((o.application.send_log, o.application.send_started_at))
            finally:
                s_ext.close()

    s = SessionLocal()
    try:
        assert autopilot.send_one(s, s.get(Offer, oid_err), CFG, notify=check_err) == "error"
        assert len(vu_err) == 1
        assert (vu_err[0][0] or "").startswith("Erreur") and "SMTP en panne" in vu_err[0][0]
        assert vu_err[0][1] is None
    finally:
        s.close()


# ───────────────────────── 6. Base libre pendant le réseau ─────────────────────────

def test_6a_base_libre_pendant_envoi_email(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    oid = _make_approved(cleanup, contact_email=f"libre-{tag}@envois-surs.test", company=f"Libre-{tag}")
    checked = []

    def fake_send(msg):
        _assert_db_libre()
        checked.append(True)
        return "<libre@test>"

    monkeypatch.setattr(mailer, "send", fake_send)
    s = SessionLocal()
    try:
        assert autopilot.send_one(s, s.get(Offer, oid), CFG, notify=lambda t: None) == "submitted"
        assert checked == [True]
    finally:
        s.close()


def test_6b_base_libre_pendant_link_employer_drafts(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    _new_offer(
        cleanup,
        url=f"https://fr.jooble.org/desc/{tag}-1",
        apply_url=f"https://fr.jooble.org/away/{tag}-1",
        company=f"Joob1-{tag}",
        enrich_tried_at=None,
    )
    _new_offer(
        cleanup,
        url=f"https://fr.jooble.org/desc/{tag}-2",
        apply_url=f"https://fr.jooble.org/away/{tag}-2",
        company=f"Joob2-{tag}",
        enrich_tried_at=None,
    )
    monkeypatch.setattr(enrich.ats_boards, "Cache", lambda *a, **k: None)

    appels = 0
    checked = []

    def fake_direct_apply(offer, cache=None):
        nonlocal appels
        appels += 1
        if appels >= 2:
            _assert_db_libre()
            checked.append(offer.id)
        return {"apply_url": f"https://jobs.lever.co/co/{offer.id}", "ats_type": "lever"}

    monkeypatch.setattr(enrich, "direct_apply", fake_direct_apply)

    s = SessionLocal()
    try:
        res = enrich.link_employer_drafts(s, limit=2)
        assert res == {"examinees": 2, "trouvees": 2}
        assert appels == 2 and len(checked) == 1
    finally:
        s.close()


def test_6c_base_libre_pendant_run_inbox(monkeypatch, cleanup):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    tag = uuid.uuid4().hex[:8]
    mid1, mid2 = f"<inb1-{tag}@jh>", f"<inb2-{tag}@jh>"
    _make_sent_offer(cleanup, company=f"Inb1-{tag}", email=f"rh@inb1-{tag}.fr", days_ago=3, mid=mid1)
    _make_sent_offer(cleanup, company=f"Inb2-{tag}", email=f"rh@inb2-{tag}.fr", days_ago=3, mid=mid2)

    m1 = Mail(message_id=f"<rep1-{tag}@ex>", sender=f"rh@inb1-{tag}.fr", subject="Re: 1", in_reply_to=mid1, body="Bien reçu.")
    m2 = Mail(message_id=f"<rep2-{tag}@ex>", sender=f"rh@inb2-{tag}.fr", subject="Re: 2", in_reply_to=mid2, body="Bien reçu.")

    appels = 0
    checked = []

    def fake_classify(m, offer, llm=None):
        nonlocal appels
        appels += 1
        if appels >= 2:
            _assert_db_libre()
            checked.append(m.message_id)
        return ReponseRecruteur(concerne_candidature=True, categorie="accuse_reception", resume="Bien reçu.")

    monkeypatch.setattr(inbox, "classify", fake_classify)

    s = SessionLocal()
    try:
        rep = inbox.run_inbox(s, mails=[m1, m2], notify=lambda t: None)
        assert rep.reponses == 2 and appels == 2 and checked == [m2.message_id]
    finally:
        s.close()


def test_6d_base_libre_pendant_run_contacts(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    monkeypatch.setattr(contacts, "config", lambda: contacts.DEFAULTS | {"actif": True, "max_par_passage": 2})

    s_seed = SessionLocal()
    try:
        for i in (1, 2):
            o = Offer(
                source="manual",
                external_id=f"ct-{tag}-{i}",
                url=f"https://example.org/ct-{tag}-{i}",
                title="Growth Manager",
                company=f"Ct{i}-{tag}",
                location="Rennes",
                description="x" * 400,
                content_hash=f"h-ct-{tag}-{i}",
                status=OfferStatus.SCORED,
            )
            s_seed.add(o)
            s_seed.flush()
            cleanup.append(o.id)
        s_seed.commit()
    finally:
        s_seed.close()

    appels = 0
    checked = []

    def fake_search_offer(db, offer, *args, **kwargs):
        nonlocal appels
        appels += 1
        if appels >= 2:
            _assert_db_libre()
            checked.append(offer.id)
        pistes = {"cherche_le": utcnow().isoformat(timespec="seconds"), "emails": [], "linkedin": []}
        offer.contact_info = dict(offer.contact_info or {}) | {"pistes": pistes}
        return pistes

    monkeypatch.setattr(contacts, "search_offer", fake_search_offer)

    s = SessionLocal()
    try:
        contacts.run_contacts(s, llm=object())
        assert appels == 2 and len(checked) == 1
    finally:
        s.close()


def test_6e_base_libre_pendant_suivre_candidatures(cleanup):
    tag = uuid.uuid4().hex[:8]
    s_seed = SessionLocal()
    try:
        for i in (1, 2):
            ext = f"vie-{tag}-{i}"
            o = Offer(
                source="vie",
                external_id=ext,
                url=f"{vie.SITE}/offres/{ext}",
                title="Growth Manager",
                company=f"Vie{i}-{tag}",
                description="Mission.",
                content_hash=ext,
                status=OfferStatus.APPLIED,
            )
            s_seed.add(o)
            s_seed.flush()
            cleanup.append(o.id)
        s_seed.commit()
    finally:
        s_seed.close()

    page_html = (
        '<script>window.__NUXT__={config:{OFFRE_API_ENDPOINT:"https:\\u002F\\u002Fapi.exemple.test\\u002Fapi\\u002FOffers",'
        'API_KEY:"cle",SITE_URL:"https:\\u002F\\u002Fmon-vie-via.businessfrance.fr"}}</script>'
    )
    appels = 0
    checked = []

    def fake_get(url, cle):
        nonlocal appels
        appels += 1
        if appels >= 2:
            _assert_db_libre()
            checked.append(url)
        return {"candidateCounter": 10, "idMotifDesactivationOffre": 0}

    s = SessionLocal()
    try:
        rep = vie.suivre_candidatures(
            s,
            page=lambda u: page_html,
            post=lambda u, b, k: {"result": []},
            get=fake_get,
            notify=lambda t, **k: None,
            now=MARDI_10H,
        )
        assert rep["verifiees"] >= 2 and appels >= 2 and len(checked) >= 1
    finally:
        s.close()


def test_6f_base_libre_pendant_relance_has_mail_from(monkeypatch, cleanup):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    tag = uuid.uuid4().hex[:8]
    oid1 = _make_sent_offer(cleanup, company=f"R1-{tag}", email=f"rh@r1-{tag}.fr", days_ago=92, mid=f"<r1-{tag}@jh>")
    _make_sent_offer(cleanup, company=f"R2-{tag}", email=f"rh@r2-{tag}.fr", days_ago=91, mid=f"<r2-{tag}@jh>")
    _make_sent_offer(cleanup, company=f"R3-{tag}", email=f"rh@r3-{tag}.fr", days_ago=90, mid=f"<r3-{tag}@jh>")

    # 1re relance annulée par réponse connue ; 2e annulée par has_mail_from ; 3e consulte has_mail_from aussi
    s_seed = SessionLocal()
    try:
        s_seed.add(InboxMessage(message_id=f"<rep-r1-{tag}@ex>", offer_id=oid1, category="autre", received_at=MARDI_10H))
        s_seed.commit()
    finally:
        s_seed.close()

    checked = []

    def fake_has_mail_from(domain: str, since: datetime) -> bool:
        if domain in (f"r2-{tag}.fr", f"r3-{tag}.fr"):
            _assert_db_libre()
            checked.append(domain)
        return True

    s = SessionLocal()
    try:
        stats = relances.tick(s, now=MARDI_10H, notify=lambda t: None, has_mail_from=fake_has_mail_from)
        assert stats["annulees"] >= 3
        assert checked == [f"r2-{tag}.fr", f"r3-{tag}.fr"]
    finally:
        s.close()


def test_6g_base_libre_pendant_run_spontaneous(monkeypatch, cleanup):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    tag = uuid.uuid4().hex[:8]
    dom1, dom2 = f"alpha{tag}.fr", f"beta{tag}.fr"
    name1, name2 = f"Alpha{tag}", f"Beta{tag}"
    url1, url2 = f"https://{dom1}", f"https://{dom2}"
    r1 = f"{name1} a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes."
    r2 = f"{name2} a levé 3 millions d'euros en novembre 2026 pour lancer son produit."
    pages = {
        url1: f"<html><body><h1>{name1}</h1><p>{r1}</p><a href='mailto:jobs@{dom1}'>Jobs</a></body></html>",
        url2: f"<html><body><h1>{name2}</h1><p>{r2}</p><a href='mailto:jobs@{dom2}'>Jobs</a></body></html>",
    }
    monkeypatch.setattr(
        sp,
        "config",
        lambda: sp.DEFAULTS | {"actif": True, "entreprises": [url1, url2], "decouverte_ia": False, "max_par_jour": 50},
    )

    fetch_checked = []
    qualify_checked = []

    def fake_get(url: str):
        u = url.rstrip("/")
        if dom2 in u and not fetch_checked:
            _assert_db_libre()
            fetch_checked.append(u)
        if u in pages:
            return 200, u, pages[u]
        return 404, u, ""

    orig_qualify = sp.qualify

    def checked_qualify(llm, site, company, profile, poste):
        if site.domain == dom2:
            _assert_db_libre()
            qualify_checked.append(company)
        return orig_qualify(llm, site, company, profile, poste)

    monkeypatch.setattr(sp, "qualify", checked_qualify)

    llm = FakeLLM([
        {
            "structure_active": True,
            "metier": "Automatisation marketing pour les PME.",
            "raison": r1,
            "citation": r1,
            "source_url": url1,
            "equipe_visee": "Growth",
            "note": 5,
            "justification": "Métier identique au poste visé.",
        },
        {
            "structure_active": True,
            "metier": "Logiciel SaaS B2B.",
            "raison": r2,
            "citation": r2,
            "source_url": url2,
            "equipe_visee": "Growth",
            "note": 5,
            "justification": "Très bonne adéquation.",
        },
    ])

    s = SessionLocal()
    try:
        ids = sp.run_spontaneous(s, llm=llm, get=fake_get, pause=(0, 0))
        created = list(s.scalars(select(Offer.id).where(Offer.source == sp.SOURCE, Offer.external_id.in_([dom1, dom2]))).all())
        cleanup.extend(created)
        assert len(ids) == 2
        assert len(fetch_checked) == 1
        assert qualify_checked == [name2]
    finally:
        s.close()


# ───────────────────────── 7. Relance : coupure et erreur ─────────────────────────

def test_7_relance_coupure_et_erreur(monkeypatch, cleanup):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    tag = uuid.uuid4().hex[:8]

    # Coupure pendant mailer.send : pas de 2e relance au passage suivant
    addr1 = f"rel1-{tag}@envois-surs.test"
    oid1 = _make_sent_offer(cleanup, company=f"Rel1-{tag}", email=addr1, days_ago=95, mid=f"<rel1-{tag}@jh>")
    sent = []

    def send_coupe(msg):
        sent.append(msg)
        if msg["To"] == addr1:
            raise Coupure("coupure pendant relance")
        return "<rel@jh>"

    monkeypatch.setattr(mailer, "send", send_coupe)
    s1 = SessionLocal()
    try:
        with pytest.raises(Coupure):
            relances.tick(s1, now=MARDI_10H, notify=lambda t: None, has_mail_from=lambda d, dt: False)
        s1.rollback()
    finally:
        s1.close()

    assert len([m for m in sent if m["To"] == addr1]) == 1

    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<rel2@jh>")
    s2 = SessionLocal()
    try:
        assert s2.get(Offer, oid1).application.followup_at is not None
        relances.tick(s2, now=MARDI_10H + timedelta(hours=1), notify=lambda t: None, has_mail_from=lambda d, dt: False)
        assert len([m for m in sent if m["To"] == addr1]) == 1
    finally:
        s2.close()

    # RuntimeError pendant mailer.send : followup_at redevient nul
    addr2 = f"rel2-{tag}@envois-surs.test"
    oid2 = _make_sent_offer(cleanup, company=f"Rel2-{tag}", email=addr2, days_ago=96, mid=f"<rel2-{tag}@jh>")

    def send_err(msg):
        raise RuntimeError("SMTP refusé")

    monkeypatch.setattr(mailer, "send", send_err)
    notes_err: list[str] = []
    s3 = SessionLocal()
    try:
        relances.tick(s3, now=MARDI_10H, notify=notes_err.append, has_mail_from=lambda d, dt: False)
    finally:
        s3.close()

    s_check = SessionLocal()
    try:
        assert s_check.get(Offer, oid2).application.followup_at is None
        assert any("Relance non envoyée" in n and f"Rel2-{tag}" in n for n in notes_err)
    finally:
        s_check.close()


# ───────────────────────── 8. Erreur d'enregistrement après envoi ─────────────────────────

def test_8_erreur_enregistrement_apres_envoi(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    addr = f"rec-{tag}@envois-surs.test"
    oid = _make_approved(cleanup, contact_email=addr, company=f"Rec-{tag}", auto_send_at=MARDI_10H - timedelta(minutes=5))

    sent = []
    monkeypatch.setattr(mailer, "send", lambda msg: sent.append(msg) or "<rec@test>")

    def boom_record(*args, **kwargs):
        raise RuntimeError("disque plein")

    monkeypatch.setattr(suivi, "record_sent", boom_record)
    notes: list[str] = []

    s1 = SessionLocal()
    try:
        with pytest.raises(RuntimeError, match="disque plein"):
            autopilot.send_one(s1, s1.get(Offer, oid), CFG, notify=notes.append, programme=True)
        s1.rollback()
    finally:
        s1.close()

    assert len([m for m in sent if m["To"] == addr]) == 1
    assert not any("⛔ Envoi automatique impossible" in n for n in notes)

    # Passage suivant : la réservation déjà validée empêche tout renvoi
    s2 = SessionLocal()
    try:
        assert s2.get(Offer, oid).application.send_started_at is not None
        autopilot.tick(s2, now=MARDI_10H, notify=notes.append)
        assert len([m for m in sent if m["To"] == addr]) == 1
    finally:
        s2.close()


# ───────────────────────── 9. send_stalled et POST /offers/{id}/send ─────────────────────────

def test_9_send_stalled_et_post_send_bloques_si_en_cours(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    oid = _make_approved(cleanup, contact_email=f"stalled-{tag}@envois-surs.test", company=f"Stalled-{tag}")

    s = SessionLocal()
    try:
        o = s.get(Offer, oid)
        o.application.approved_at = utcnow() - timedelta(minutes=15)
        o.application.send_log = None
        o.application.send_started_at = None
        s.commit()
        assert api_main.send_stalled(o.application) is True

        o.application.send_started_at = utcnow()
        s.commit()
        assert api_main.send_stalled(o.application) is False
    finally:
        s.close()

    lances = []
    monkeypatch.setattr(tasks.send_approved, "delay", lambda offer_id: lances.append(offer_id))
    c = TestClient(app)
    r = c.post(f"/offers/{oid}/send", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/offers/{oid}"
    assert lances == []


# ───────────────────────── 10. Démarrage : reprise_envois ─────────────────────────

def test_10_reprise_envois_ignore_reservation_recente(monkeypatch, cleanup):
    tag = uuid.uuid4().hex[:8]
    ref = utcnow()
    oid_ancienne = _make_approved(cleanup, contact_email=f"old-{tag}@envois-surs.test", company=f"Old-{tag}")
    oid_recente = _make_approved(cleanup, contact_email=f"new-{tag}@envois-surs.test", company=f"New-{tag}")

    s = SessionLocal()
    try:
        s.get(Offer, oid_ancienne).application.send_started_at = ref - timedelta(minutes=5)
        s.get(Offer, oid_recente).application.send_started_at = ref + timedelta(minutes=1)
        s.commit()
    finally:
        s.close()

    notes: list[str] = []
    monkeypatch.setattr(notify_mod, "notify", notes.append)

    n = tasks.reprise_envois(ref)
    assert n == 1

    s2 = SessionLocal()
    try:
        o_old = s2.get(Offer, oid_ancienne)
        o_new = s2.get(Offer, oid_recente)
        assert o_old.application.send_started_at is None
        assert o_old.application.auto_send_at is None
        assert o_old.application.send_log == autopilot.ENVOI_INTERROMPU
        assert o_new.application.send_started_at is not None
        assert o_new.application.send_log is None
        assert len(notes) == 1 and f"Old-{tag}" in notes[0]
    finally:
        s2.close()
