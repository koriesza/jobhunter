"""Vitesse : nombre de requêtes SQL constant sur l'accueil et la messagerie, et cache YAML."""
from contextlib import contextmanager
from dataclasses import fields
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import uuid

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app import config, messagerie as M
from app.agents.scorer import A_COMPLETER_TAG
from app.api import bienvenue
from app.api.main import _a_completer, app
from app.db import SessionLocal, engine as db_engine, init_db
from app.models import Application, InboxMessage, Offer, OfferStatus, Score, SentEmail, StatusHistory


@contextmanager
def _compter_requetes(eng):
    """Compte les requêtes SQL exécutées sur `eng` (événement before_cursor_execute)."""
    requetes: list[str] = []

    def _avant(_conn, _cursor, statement, _params, _ctx, _many):
        requetes.append(statement)

    event.listen(eng, "before_cursor_execute", _avant)
    try:
        yield requetes
    finally:
        event.remove(eng, "before_cursor_execute", _avant)


def _nouvelle_offre(
    s,
    statut: OfferStatus,
    *,
    scraped_at: datetime,
    note_hist: str,
    avec_app: bool = False,
    avec_message: bool = False,
    score_total: int = 75,
) -> Offer:
    key = uuid.uuid4().hex
    o = Offer(
        source="manual", external_id=key, url=f"https://example.org/{key}",
        title="Growth Manager", company=f"Entreprise {key[:6]}", location="Rennes",
        description="Texte de test", content_hash=key, status=statut,
        scraped_at=scraped_at, updated_at=scraped_at,
    )
    o.score = Score(total=score_total, breakdown={}, ats_keywords=[])
    o.history.append(StatusHistory(from_status=OfferStatus.SCRAPED, to_status=statut, note=note_hist, at=scraped_at))
    if avec_app:
        o.application = Application(
            cv_json={}, letter_json={}, short_message="Bonjour",
            channel="email", applied_at=scraped_at if statut == OfferStatus.APPLIED else None,
        )
    if avec_message:
        o.messages.append(InboxMessage(
            message_id=f"<{key}@ex.fr>", sender="RH <rh@ex.fr>", subject="Re: candidature",
            received_at=scraped_at + timedelta(hours=2), category="accuse_reception",
            summary="Bien reçu.", body="Merci pour votre candidature.",
        ))
    s.add(o)
    return o


# ───────────────────────── Accueil ─────────────────────────

def test_accueil_requetes_constantes():
    init_db()
    now = datetime.now(timezone.utc)
    ids_crees: list[int] = []

    def ajouter(n: int) -> None:
        with SessionLocal() as s:
            ajoutees = []
            for _ in range(n):
                ajoutees.append(_nouvelle_offre(s, OfferStatus.DRAFT_READY, scraped_at=now - timedelta(days=1),
                                                note_hist="brouillon prêt", avec_app=True))
                ajoutees.append(_nouvelle_offre(s, OfferStatus.APPLIED, scraped_at=now - timedelta(days=2),
                                                note_hist="envoyée", avec_app=True, avec_message=True))
                ajoutees.append(_nouvelle_offre(s, OfferStatus.REJECTED, scraped_at=now - timedelta(days=1),
                                                note_hist="score 40 < seuil 70", score_total=40))
                ajoutees.append(_nouvelle_offre(s, OfferStatus.REJECTED, scraped_at=now - timedelta(days=1),
                                                note_hist=f"score 60 < seuil 70 {A_COMPLETER_TAG}", score_total=60))
            s.flush()
            ids_crees.extend(o.id for o in ajoutees)
            s.commit()

    client = TestClient(app)
    urls = ("/", "/?status=APPLIED", "/?status=REJECTED", "/?status=A_COMPLETER")
    try:
        ajouter(3)
        assert client.get("/", follow_redirects=False).status_code == 200  # échauffe la connexion et les caches
        avant = {}
        for url in urls:
            with _compter_requetes(db_engine) as reqs:
                r = client.get(url, follow_redirects=False)
            assert r.status_code == 200
            avant[url] = len(reqs)

        ajouter(27)  # 30 offres supplémentaires par catégorie
        apres = {}
        for url in urls:
            with _compter_requetes(db_engine) as reqs:
                r = client.get(url, follow_redirects=False)
            assert r.status_code == 200
            apres[url] = len(reqs)

        assert apres == avant
    finally:
        if ids_crees:
            with SessionLocal() as s:
                for o in s.scalars(select(Offer).where(Offer.id.in_(ids_crees))).all():
                    s.delete(o)
                s.commit()


def test_a_completer_filtrage_et_ordre(session):
    now = datetime.now(timezone.utc)

    def creer(scraped_at, hist, *, avec_app=False):
        key = uuid.uuid4().hex
        o = Offer(
            source="alerte_indeed", external_id=key, url=f"https://example.org/{key}",
            title="Ingénieur IA", company="Entreprise", description="Extrait",
            content_hash=key, status=OfferStatus.REJECTED, scraped_at=scraped_at,
        )
        o.score = Score(total=60, breakdown={}, ats_keywords=[])
        if avec_app:
            o.application = Application(cv_json={}, letter_json={})
        for fr, to, note, at in hist:
            o.history.append(StatusHistory(from_status=fr, to_status=to, note=note, at=at))
        session.add(o)
        session.flush()
        return o

    # 1. Trouvée : le dernier rejet porte la marque
    ok1 = creer(now - timedelta(days=3), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, f"score 60 < seuil 70 {A_COMPLETER_TAG}", now - timedelta(days=3)),
    ])
    # 2. Écartée : un rejet ANCIEN porte la marque, mais pas le dernier
    creer(now - timedelta(days=3), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, f"score 60 < seuil 70 {A_COMPLETER_TAG}", now - timedelta(days=3)),
        (OfferStatus.REJECTED, OfferStatus.SCORED, "renotation", now - timedelta(days=2)),
        (OfferStatus.SCORED, OfferStatus.REJECTED, "refus manuel", now - timedelta(days=1)),
    ])
    # 3. Écartée : possède déjà une candidature
    creer(now - timedelta(days=3), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, f"score 60 < seuil 70 {A_COMPLETER_TAG}", now - timedelta(days=3)),
    ], avec_app=True)
    # 4. Écartée : plus de 30 jours
    creer(now - timedelta(days=31), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, f"score 60 < seuil 70 {A_COMPLETER_TAG}", now - timedelta(days=31)),
    ])
    # 5. Écartée : sans marque
    creer(now - timedelta(days=2), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, "score 35 < seuil 70", now - timedelta(days=2)),
    ])
    # 6. Deuxième offre valide : ordre croissant par Offer.id
    ok2 = creer(now - timedelta(days=1), [
        (OfferStatus.SCORED, OfferStatus.REJECTED, f"score 58 < seuil 70 {A_COMPLETER_TAG}", now - timedelta(days=1)),
    ])

    session.expire_all()
    assert [o.id for o in _a_completer(session)] == [ok1.id, ok2.id]


# ───────────────────────── Messagerie ─────────────────────────

def test_messagerie_fils_requetes_constantes(session):
    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)

    def ajouter_fils(n: int) -> None:
        for i in range(n):
            key = uuid.uuid4().hex
            o = Offer(
                source="ashby", external_id=key, url=f"https://example.org/{key}",
                title="Growth Manager", company=f"Kerlab {key[:5]}", description="x",
                content_hash=key, status=OfferStatus.APPLIED,
            )
            o.application = Application(
                cv_json={}, letter_json={}, short_message="Bonjour",
                channel="email", applied_at=t0 + timedelta(minutes=i),
            )
            session.add(o)
            session.flush()
            session.add(SentEmail(
                offer_id=o.id, kind="candidature", to_addr="rh@kerlab.fr",
                subject="Candidature", message_id=f"<s-{key}@moi>",
                sent_at=t0 + timedelta(minutes=i), body="Bonjour",
            ))
            session.add(InboxMessage(
                offer_id=o.id, message_id=f"<r-{key}@kerlab.fr>",
                sender="Claire <claire@kerlab.fr>", subject="Re: Candidature",
                received_at=t0 + timedelta(days=1, minutes=i), category="accuse_reception",
                summary="Bien reçu", body="Merci",
            ))
        session.flush()

    eng = session.get_bind()
    ajouter_fils(3)
    session.expire_all()
    with _compter_requetes(eng) as req3:
        f3 = M.fils(session)
    assert len(f3) == 3

    ajouter_fils(27)
    session.expire_all()
    with _compter_requetes(eng) as req30:
        f30 = M.fils(session)
    assert len(f30) == 30
    assert len(req30) == len(req3)

    # Une liste vide fournie ne relance aucune requête sur SentEmail ni InboxMessage
    o0 = f30[0].offer
    with _compter_requetes(eng) as req_vide:
        assert M.conversation(session, o0, envois=[], recus=[])
        assert M.destinataire(session, o0, envois=[], recus=[]) is None
        M.fil(session, o0, envois=[], recus=[])
    assert len(req_vide) == 0


def test_messagerie_fils_egal_fil_et_destinataire(session):
    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)

    def offre(statut=OfferStatus.APPLIED, *, canal="email", applied_at=t0, vus_le=None, avec_app=True):
        key = uuid.uuid4().hex
        o = Offer(
            source="ashby", external_id=key, url=f"https://example.org/{key}",
            title="Growth Manager", company=f"Soc {key[:5]}", description="x",
            content_hash=key, status=statut,
        )
        if avec_app:
            o.application = Application(
                cv_json={}, letter_json={}, short_message="Message court",
                channel=canal, applied_at=applied_at, messages_vus_le=vus_le,
            )
        session.add(o)
        session.flush()
        return o

    def envoi(o, *, kind="candidature", to_addr="rh@soc.fr", quand=t0, bounced_at=None, body="Texte envoyé"):
        e = SentEmail(
            offer_id=o.id, kind=kind, to_addr=to_addr, subject=f"Sujet {kind}",
            message_id=f"<{uuid.uuid4().hex}@moi>", sent_at=quand, bounced_at=bounced_at, body=body,
        )
        session.add(e)
        session.flush()
        return e

    def recu(o, *, cat="autre", sender="Claire <claire@soc.fr>", quand=t0 + timedelta(days=1),
             processed_at=None, body="Texte reçu", summary="Résumé"):
        m = InboxMessage(
            offer_id=o.id, message_id=f"<{uuid.uuid4().hex}@soc.fr>", sender=sender,
            subject=f"Re: {cat}", received_at=quand, processed_at=processed_at or (t0 + timedelta(days=1)),
            category=cat, summary=summary, body=body,
        )
        session.add(m)
        session.flush()
        return m

    attendues: list[Offer] = []

    # 1. Envoi seul
    o1 = offre()
    envoi(o1, body=None)
    attendues.append(o1)

    # 2. Relance
    o2 = offre()
    envoi(o2, kind="candidature", quand=t0)
    envoi(o2, kind="relance", to_addr="relance@soc.fr", quand=t0 + timedelta(days=7))
    attendues.append(o2)

    # 3. Réponse lue
    o3 = offre(vus_le=t0 + timedelta(days=3))
    envoi(o3)
    recu(o3, cat="accuse_reception", quand=t0 + timedelta(days=2))
    attendues.append(o3)

    # 4. Réponse non lue
    o4 = offre(vus_le=None)
    envoi(o4)
    recu(o4, cat="autre", quand=t0 + timedelta(days=2))
    attendues.append(o4)

    # 5. Deux réponses dont une sans received_at (date absente en dernier)
    o5 = offre()
    envoi(o5)
    recu(o5, cat="autre", sender="Alice <alice@soc.fr>", quand=t0 + timedelta(days=1))
    recu(o5, cat="autre", sender="Bob <bob@soc.fr>", quand=None, processed_at=t0 + timedelta(days=4))
    attendues.append(o5)

    # 6. Rebond
    o6 = offre()
    envoi(o6, bounced_at=t0 + timedelta(hours=1))
    recu(o6, cat="rebond", sender="mailer-daemon@mail.fr", quand=t0 + timedelta(hours=1), summary="550 unknown")
    attendues.append(o6)

    # 7. Formulaire sans email
    o7 = offre(canal="formulaire", applied_at=t0)
    attendues.append(o7)

    # 8. Message ignore (avec envoi + offre qui n'a que ignore)
    o8 = offre()
    envoi(o8)
    recu(o8, cat="ignore", sender="pub@spam.fr", quand=t0 + timedelta(days=5))
    attendues.append(o8)
    o_ignore_seul = offre(applied_at=None)
    recu(o_ignore_seul, cat="ignore", sender="pub@spam.fr", quand=t0 + timedelta(days=5))

    # 9. Refus
    o9 = offre(statut=OfferStatus.EMPLOYER_REJECTED)
    envoi(o9)
    recu(o9, cat="refus", sender="RH <refus@soc.fr>", quand=t0 + timedelta(days=2))
    attendues.append(o9)

    # 10. Entretien
    o10 = offre(statut=OfferStatus.INTERVIEW)
    envoi(o10)
    recu(o10, cat="entretien", sender="Manager <mgr@soc.fr>", quand=t0 + timedelta(days=2))
    attendues.append(o10)

    session.expire_all()
    tous = M.fils(session)
    assert {f.offer.id for f in tous} == {o.id for o in attendues}
    assert o_ignore_seul.id not in {f.offer.id for f in tous}

    for f_lot in tous:
        o = f_lot.offer
        f_seul = M.fil(session, o)
        for champ in fields(M.Fil):
            if champ.name == "offer":
                assert f_lot.offer.id == f_seul.offer.id
            else:
                assert getattr(f_lot, champ.name) == getattr(f_seul, champ.name), (o.id, champ.name)
        envois = session.scalars(select(SentEmail).where(SentEmail.offer_id == o.id).order_by(SentEmail.id)).all()
        recus = session.scalars(select(InboxMessage).where(InboxMessage.offer_id == o.id).order_by(InboxMessage.id)).all()
        assert M.destinataire(session, o) == M.destinataire(session, o, envois=envois, recus=recus)

    # Dates absentes classées en dernier pour le choix du destinataire
    d5 = M.destinataire(session, o5)
    assert d5 is not None and d5["a"] == "alice@soc.fr"


# ───────────────────────── Cache YAML ─────────────────────────

def test_cache_yaml(tmp_path, monkeypatch):
    appels = 0
    vrai_safe_load = yaml.safe_load

    def _compter_load(stream):
        nonlocal appels
        appels += 1
        return vrai_safe_load(stream)

    monkeypatch.setattr(yaml, "safe_load", _compter_load)

    p = tmp_path / "criteres.yaml"
    p.write_text("postes_cibles:\n  - Growth Manager\nscoring:\n  seuil: 70\n", encoding="utf-8")

    # 1. Deux appels : une seule lecture
    d1 = config._lire_yaml(p)
    d2 = config._lire_yaml(p)
    assert d1 == d2 == {"postes_cibles": ["Growth Manager"], "scoring": {"seuil": 70}}
    assert appels == 1

    # 2. Modifier le dict reçu (y compris une liste imbriquée) ne change pas l'appel suivant
    d1["postes_cibles"].append("Intrus")
    d1["scoring"]["seuil"] = 99
    d1["ajoute"] = True
    d3 = config._lire_yaml(p)
    assert d3 == {"postes_cibles": ["Growth Manager"], "scoring": {"seuil": 70}}
    assert appels == 1

    # 3. Fichier modifié -> relu
    p.write_text("postes_cibles:\n  - Product Manager\nscoring:\n  seuil: 75\n", encoding="utf-8")
    d4 = config._lire_yaml(p)
    assert d4 == {"postes_cibles": ["Product Manager"], "scoring": {"seuil": 75}}
    assert appels == 2

    # 4. Remplacé par os.replace par un fichier de même taille et même date -> relu (st_ino différent)
    st_avant = p.stat()
    contenu_avant = p.read_bytes()
    contenu_apres = contenu_avant.replace(b"75", b"85")
    assert len(contenu_apres) == len(contenu_avant)
    tmp = tmp_path / "criteres.tmp.yaml"
    tmp.write_bytes(contenu_apres)
    os.utime(tmp, ns=(st_avant.st_atime_ns, st_avant.st_mtime_ns))
    os.replace(tmp, p)
    st_apres = p.stat()
    assert st_apres.st_size == st_avant.st_size and st_apres.st_mtime_ns == st_avant.st_mtime_ns
    d5 = config._lire_yaml(p)
    assert d5 == {"postes_cibles": ["Product Manager"], "scoring": {"seuil": 85}}
    assert appels == 3

    # 5. YAML invalide lève (sans servir l'ancienne valeur ni mettre l'erreur en cache), puis fichier réparé -> relu
    p.write_text("postes_cibles: [oups\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        config._lire_yaml(p)
    with pytest.raises(yaml.YAMLError):
        config._lire_yaml(p)
    p.write_text("postes_cibles:\n  - Data Engineer\nscoring:\n  seuil: 65\n", encoding="utf-8")
    d6 = config._lire_yaml(p)
    assert d6 == {"postes_cibles": ["Data Engineer"], "scoring": {"seuil": 65}}

    # 6. criteres_exemple() et bienvenue._example_criteres() partagent le cache
    ex = tmp_path / "criteres.example.yaml"
    ex.write_text("postes_cibles:\n  - Exemple\n", encoding="utf-8")
    faux_settings = lambda: SimpleNamespace(config_dir=tmp_path)  # noqa: E731
    monkeypatch.setattr(config, "get_settings", faux_settings)
    monkeypatch.setattr(bienvenue, "get_settings", faux_settings)
    avant_ex = appels
    assert config.criteres_exemple() == {"postes_cibles": ["Exemple"]}
    assert bienvenue._example_criteres() == {"postes_cibles": ["Exemple"]}
    assert appels == avant_ex + 1
    ex.write_text("postes_cibles: [invalide\n", encoding="utf-8")
    assert config.criteres_exemple() == {}
    assert bienvenue._example_criteres() == {}
