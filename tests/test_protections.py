"""Tests des protections : masquage du journal, adresses externes, CV, Outlook, SQLite, 500 et désinstallation.

Aucun appel réseau ni DNS.
"""
from __future__ import annotations

import logging
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, cv_import, geo, notifications, notify as notify_mod, oauth_ms, run, urls
from app.agents import alerts, executor, linkedin, sourcer, spontaneous
from app.api import bienvenue, mail_web
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Application, Offer, OfferStatus

ROOT = Path(__file__).resolve().parent.parent


# ───────────────────────── 1. Journal masqué ─────────────────────────

def test_1_journal_masque_secrets_trace_et_url_encodee(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    secret = "sk-secret/123+abc=xyz"
    webhook = "https://discord.com/api/webhooks/123456/tok_secret_999"
    tg = "123456:AA-secret-token-xyz"
    env.write_text(
        f"MISTRAL_API_KEY={secret}\n"
        f"DISCORD_WEBHOOK_URL={webhook}\n"
        f"TELEGRAM_BOT_TOKEN={tg}\n"
        "OPENAI_API_KEY=12345\n"
        "MAIL_PASSWORD=a/b/c\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "ENV_PATH", env)
    config.get_settings.cache_clear()
    try:
        fmt = run.FormateurMasque("%(levelname)s : %(message)s")

        # Message contenant des secrets bruts
        rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "échec %s et %s et %s", (secret, webhook, tg), None)
        out = fmt.format(rec)
        assert secret not in out and webhook not in out and tg not in out
        assert "•••" in out

        # Trace d'une exception contenant un secret
        try:
            raise RuntimeError(f"appel refusé avec {secret}")
        except RuntimeError:
            exc_info = sys.exc_info()
        rec_exc = logging.LogRecord("t", logging.ERROR, __file__, 1, "plantage", (), exc_info)
        out_exc = fmt.format(rec_exc)
        assert secret not in out_exc
        assert "RuntimeError" in out_exc and "•••" in out_exc

        # Secret sous forme encodée pour une URL
        enc = quote(secret, safe="")
        assert enc != secret
        rec_enc = logging.LogRecord("t", logging.WARNING, __file__, 1, f"GET /api?k={enc}", (), None)
        out_enc = fmt.format(rec_enc)
        assert enc not in out_enc and "•••" in out_enc

        # Valeurs courtes (< 6) non masquées et ligne ordinaire inchangée
        rec_court = logging.LogRecord("t", logging.INFO, __file__, 1, "code 12345 et a/b/c et a%2Fb%2Fc", (), None)
        assert fmt.format(rec_court) == "INFO : code 12345 et a/b/c et a%2Fb%2Fc"
        rec_ok = logging.LogRecord("t", logging.INFO, __file__, 1, "Collecte terminée : 4 offres", (), None)
        assert fmt.format(rec_ok) == "INFO : Collecte terminée : 4 offres"

        # Clé changée dans .env : prise en compte sans redémarrer (taille différente → cache invalidé)
        nouvelle = "sk-nouvelle-cle-secrete-987654321"
        env.write_text(f"MISTRAL_API_KEY={nouvelle}\n", encoding="utf-8")
        rec_new = logging.LogRecord("t", logging.ERROR, __file__, 1, f"clé : {nouvelle}", (), None)
        out_new = fmt.format(rec_new)
        assert nouvelle not in out_new and "•••" in out_new

        # Si la lecture des réglages échoue, la ligne est écrite quand même
        monkeypatch.setattr(config, "get_settings", lambda: (_ for _ in ()).throw(RuntimeError("env cassé")))
        assert fmt.format(rec_ok) == "INFO : Collecte terminée : 4 offres"
    finally:
        monkeypatch.undo()
        config.get_settings.cache_clear()


def test_1_setup_logging_pose_formateur_masque(tmp_path, monkeypatch):
    root = logging.getLogger()
    anciens_handlers = list(root.handlers)
    ancien_niveau = root.level
    ancien_httpx = logging.getLogger("httpx").level
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    try:
        run.setup_logging(console=True)
        nouveaux = list(root.handlers)
        assert len(nouveaux) >= 1
        assert all(isinstance(h.formatter, run.FormateurMasque) for h in nouveaux)
        assert all(h.formatter._fmt == run.LOG_FORMAT for h in nouveaux)
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            if h not in anciens_handlers:
                h.close()
        for h in anciens_handlers:
            root.addHandler(h)
        root.setLevel(ancien_niveau)
        logging.getLogger("httpx").setLevel(ancien_httpx)
        config.get_settings.cache_clear()


# ───────────────────────── 2. urls.web, externe, page_interne ─────────────────────────

@pytest.mark.parametrize("url", [
    "https://example.org/offre",
    "http://jobs.lever.co/kerlab/1",
    "https://www.welcometothejungle.com/fr/companies/acme/jobs/dev?utm=1#haut",
    "http://exemple.fr:8080/annonces",
    "https://93.184.216.34/offre",
    "https://[2606:2800:220:1:248:1893:25c8:1946]/offre",
])
def test_2_urls_web_acceptees(url):
    assert urls.web(url) is True


@pytest.mark.parametrize("url", [
    "file:///C:/x",
    "javascript:alert(1)",
    "ftp://example.org/offre",
    "http://localhost:8765",
    "http://app.localhost/x",
    "http://127.0.0.1",
    "http://127.1",
    "http://2130706433",
    "http://[::1]",
    "http://[::ffff:127.0.0.1]",
    "http://192.168.1.1",
    "http://10.0.0.5",
    "http://169.254.169.254",
    "http://0.0.0.0",
    "http://routeur",
    "http://nas.local",
    "http://srv.internal",
    "http://box.lan",
    "http://nas.home.arpa",
    "http://exemple.fr@127.0.0.1/",
    "",
    None,
    "http://[cassé",
])
def test_2_urls_web_refusees(url):
    assert urls.web(url) is False


def test_2_externe_avec_resoudre_remplace(monkeypatch):
    # Public → accepté
    monkeypatch.setattr(urls, "resoudre", lambda h: ["93.184.216.34"])
    assert urls.externe("https://example.org/offre") is True
    assert urls.exiger_externe("https://example.org/offre") == "https://example.org/offre"

    # Privé → refusé
    for privee in ("127.0.0.1", "10.0.0.5", "::1", "::ffff:127.0.0.1"):
        monkeypatch.setattr(urls, "resoudre", lambda h, ip=privee: [ip])
        assert urls.externe("https://example.org/offre") is False
        with pytest.raises(urls.AdresseLocale, match="pages web publiques"):
            urls.exiger_externe("https://example.org/offre")

    # Mélange public + privé → refusé
    monkeypatch.setattr(urls, "resoudre", lambda h: ["93.184.216.34", "192.168.1.10"])
    assert urls.externe("https://example.org/offre") is False

    # Échec DNS → accepté (la requête échouera d'elle-même)
    monkeypatch.setattr(urls, "resoudre", lambda h: (_ for _ in ()).throw(socket.gaierror("inconnu")))
    assert urls.externe("https://inexistant.example.org/offre") is True

    # Adresse locale littérale : refusée sans appel DNS
    monkeypatch.setattr(urls, "resoudre", lambda h: (_ for _ in ()).throw(AssertionError("DNS appelé")))
    assert urls.externe("http://127.0.0.1/offre") is False


def test_2_page_interne_et_redirections(monkeypatch):
    assert urls.page_interne("/reglages#x") == "/reglages#x"
    assert urls.page_interne("/bienvenue?etape=boite", "/reglages") == "/bienvenue?etape=boite"
    for mauvais in ("//evil.com", "/\\evil.com", "/\t/evil.com", "https://evil.com", "", None):
        assert urls.page_interne(mauvais) == "/"
        assert urls.page_interne(mauvais, "/reglages") == "/reglages"

    assert mail_web._retour_sur("/\\evil.com", mail="ok").headers["location"] == "/reglages?mail=ok"
    assert mail_web._retour_sur("/\t/evil.com", mail="ok").headers["location"] == "/reglages?mail=ok"
    assert mail_web._retour_sur("/reglages#connexions", mail="ok").headers["location"] == "/reglages?mail=ok#connexions"

    oauth_ms._EN_COURS.clear()
    try:
        loc = oauth_ms.url_connexion("http://localhost:8765/mail/microsoft/retour", retour="/\\evil.com")
        state = loc.split("state=")[1].split("&")[0]
        assert oauth_ms._EN_COURS[state]["retour"] == "/"
    finally:
        oauth_ms._EN_COURS.clear()

    r = TestClient(app).post("/bienvenue/terminer", data={"vers": "/\\evil.com"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


# ───────────────────────── 3. Import, fetch_page_text, fetch_job_page, crochet httpx ─────────────────────────

@pytest.mark.parametrize("bad_url", [
    "file:///C:/Windows/win.ini",
    "http://127.0.0.1:8765/sante",
])
def test_3_import_refuse_adresses_locales(bad_url, monkeypatch):
    init_db()
    monkeypatch.setattr(sourcer, "fetch_page_text", lambda u: (_ for _ in ()).throw(AssertionError("page lue")))
    monkeypatch.setattr(linkedin.PublicReader, "read", lambda self, u: (_ for _ in ()).throw(AssertionError("linkedin lu")))

    with SessionLocal() as s:
        avant = s.query(Offer).count()

    r = TestClient(app).post(
        "/import",
        data={"url": bad_url, "title": "Offre", "company": "Test", "description": ""},
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert "Adresse invalide" in r.text

    with SessionLocal() as s:
        assert s.query(Offer).count() == avant


def test_3_fetch_page_text_et_fetch_job_page_refusent_avant_ouverture(monkeypatch):
    monkeypatch.setattr(urls, "resoudre", lambda h: (_ for _ in ()).throw(AssertionError("DNS appelé")))
    try:
        import playwright.sync_api as pw_sync
        monkeypatch.setattr(pw_sync, "sync_playwright", lambda: (_ for _ in ()).throw(AssertionError("Chromium lancé")))
    except ImportError:
        pass

    for bad in ("file:///C:/x", "http://127.0.0.1:8765/"):
        with pytest.raises(urls.AdresseLocale):
            sourcer.fetch_page_text(bad)

    class FauxRoute:
        def __init__(self, url: str):
            self.request = SimpleNamespace(url=url)
            self.action = ""

        def abort(self):
            self.action = "abort"

        def continue_(self):
            self.action = "continue"

    for bad in ("file:///C:/x", "http://127.0.0.1/x", "http://localhost:8765/"):
        rt = FauxRoute(bad)
        sourcer._filtrer_requete_page(rt)
        assert rt.action == "abort", bad
    for ok in ("https://cdn.example.com/a.js", "data:text/plain,ok", "blob:https://example.com/1", "about:blank"):
        rt = FauxRoute(ok)
        sourcer._filtrer_requete_page(rt)
        assert rt.action == "continue", ok

    class FaussePage:
        def goto(self, *a, **k):
            raise AssertionError("page ouverte")

    for bad in ("file:///C:/x", "http://127.0.0.1/offre"):
        with pytest.raises(urls.AdresseLocale):
            alerts.fetch_job_page(bad, FaussePage())


def test_3_crochet_httpx_refuse_redirection_locale(monkeypatch):
    monkeypatch.setattr(urls, "resoudre", lambda h: ["93.184.216.34"])
    vues: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        vues.append(u)
        if "127.0.0.1" in u:
            raise AssertionError("requête locale envoyée au transport")
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8765/secret"}, request=request)

    transport = httpx.MockTransport(handler)
    with httpx.Client(
        transport=transport,
        follow_redirects=True,
        event_hooks={"request": [urls.verifier_requete_httpx]},
    ) as client:
        with pytest.raises(httpx.RequestError):
            client.get("https://click.example.com/go")
    assert vues == ["https://click.example.com/go"]

    # Même protection dans alerts.extract_job_links et spontaneous._http_get
    vues.clear()
    vrai_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: vrai_client(*a, transport=transport, **kw))

    html = (
        '<a href="https://click.example.com/go">Offre intéressante redirigée</a>'
        '<a href="http://click.localhost/r">Lien local trompeur</a>'
    )
    assert alerts.extract_job_links(html, resolve=True) == []
    assert vues == ["https://click.example.com/go"]

    vues.clear()
    with pytest.raises(httpx.RequestError):
        spontaneous._http_get("https://click.example.com/go")
    assert vues == ["https://click.example.com/go"]


# ───────────────────────── 4. CV importé ─────────────────────────

def test_4_cv_trop_lourd_refuse_sans_ia(monkeypatch):
    monkeypatch.setattr(bienvenue, "CV_MAX", 64)
    monkeypatch.setattr(cv_import, "text_from_upload", lambda *a, **k: (_ for _ in ()).throw(AssertionError("lecture appelée")))
    monkeypatch.setattr(cv_import, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("IA appelée")))

    contenu = b"%PDF-" + b"a" * 60   # 65 octets = CV_MAX + 1
    r = TestClient(app).post(
        "/bienvenue/cv",
        files={"fichier": ("cv.pdf", contenu, "application/pdf")},
    )
    assert r.status_code == 400
    assert "CV trop lourd" in r.text


# ───────────────────────── 5. Outlook (OAuth2) ─────────────────────────

def test_5_outlook_un_seul_renouvellement_8_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth_ms, "_chemin", lambda: tmp_path / "mail_oauth.json")
    oauth_ms._enregistrer({
        "access_token": "OLD", "refresh_token": "R1",
        "expires_at": time.time() - 10, "address": "sam@outlook.fr",
    })
    appels: list[dict] = []

    def fake_post(url, data):
        appels.append(data)
        time.sleep(0.05)
        return {"access_token": "NEW", "refresh_token": "R2", "expires_in": 3600}

    monkeypatch.setattr(oauth_ms, "post", fake_post)
    barriere = threading.Barrier(8)
    resultats: list[str] = []
    erreurs: list[BaseException] = []
    verrou_res = threading.Lock()

    def worker():
        try:
            barriere.wait(timeout=5)
            tok = oauth_ms.access_token()
            with verrou_res:
                resultats.append(tok)
        except BaseException as e:  # noqa: BLE001
            with verrou_res:
                erreurs.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert erreurs == []
    assert resultats == ["NEW"] * 8
    assert len(appels) == 1


def test_5_outlook_deconnexion_pendant_renouvellement(tmp_path, monkeypatch):
    chemin = tmp_path / "mail_oauth.json"
    monkeypatch.setattr(oauth_ms, "_chemin", lambda: chemin)
    oauth_ms._enregistrer({
        "access_token": "OLD", "refresh_token": "R1",
        "expires_at": time.time() - 10, "address": "sam@outlook.fr",
    })
    dans_post = threading.Event()
    deco_lancee = threading.Event()

    def fake_post(url, data):
        dans_post.set()
        deco_lancee.wait(timeout=2)
        time.sleep(0.03)
        return {"access_token": "NEW", "refresh_token": "R2", "expires_in": 3600}

    monkeypatch.setattr(oauth_ms, "post", fake_post)
    t_renouv = threading.Thread(target=oauth_ms.access_token)
    t_renouv.start()
    assert dans_post.wait(timeout=2)

    t_deco = threading.Thread(target=oauth_ms.deconnecter)
    t_deco.start()
    deco_lancee.set()

    t_renouv.join(timeout=5)
    t_deco.join(timeout=5)
    assert not oauth_ms.connecte()
    assert not chemin.exists()


def test_5_outlook_ecriture_interrompue_garde_ancien_fichier(tmp_path, monkeypatch):
    chemin = tmp_path / "mail_oauth.json"
    monkeypatch.setattr(oauth_ms, "_chemin", lambda: chemin)
    oauth_ms._enregistrer({
        "access_token": "ORIG", "refresh_token": "R0",
        "expires_at": time.time() + 3600, "address": "sam@outlook.fr",
    })
    monkeypatch.setattr(oauth_ms.os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disque plein")))

    with pytest.raises(OSError, match="disque plein"):
        oauth_ms._enregistrer({"access_token": "NOUVEAU", "refresh_token": "R1"})

    assert oauth_ms.jetons()["access_token"] == "ORIG"
    assert [p.name for p in tmp_path.iterdir()] == ["mail_oauth.json"]


def test_5_outlook_ecriture_pendant_des_lectures(tmp_path, monkeypatch):
    """Windows refuse de remplacer un fichier ouvert : lire le jeton ne doit pas faire échouer son enregistrement."""
    monkeypatch.setattr(oauth_ms, "_chemin", lambda: tmp_path / "mail_oauth.json")
    oauth_ms._enregistrer({"refresh_token": "R"})
    fini, vides = threading.Event(), []

    def lire():
        while not fini.is_set():
            if not oauth_ms.connecte():
                vides.append(1)

    lecteurs = [threading.Thread(target=lire) for _ in range(3)]
    for t in lecteurs:
        t.start()
    try:
        for n in range(100):
            oauth_ms._enregistrer({"refresh_token": "R", "n": n})
    finally:
        fini.set()
        for t in lecteurs:
            t.join(timeout=5)
    assert vides == []


def test_5_page_publique_redirigee_vers_une_adresse_locale(monkeypatch):
    monkeypatch.setattr(urls, "resoudre", lambda h: ["93.184.216.34"])

    class PageRedirigee:
        url = "http://127.0.0.1:8765/secret"

        def goto(self, *a, **k):
            pass

        def content(self):
            raise AssertionError("page locale lue")

    with pytest.raises(urls.AdresseLocale):
        alerts.fetch_job_page("https://example.org/offre", PageRedirigee())


# ───────────────────────── 6. Petites bases SQLite ─────────────────────────

def test_6_petites_bases_connexions_fermees_et_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(notifications, "_chemin", lambda: tmp_path / "notif.sqlite")
    monkeypatch.setattr(geo, "_cache_path", lambda: tmp_path / "geo.sqlite")

    vraie_connect = sqlite3.connect
    ouvertes: list[sqlite3.Connection] = []

    def tracer_connect(*args, **kwargs):
        conn = vraie_connect(*args, **kwargs)
        ouvertes.append(conn)
        return conn

    def verifier_fermees():
        assert ouvertes
        for conn in ouvertes:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        ouvertes.clear()

    # notifications : chaque fonction ferme sa connexion
    monkeypatch.setattr(notifications.sqlite3, "connect", tracer_connect)
    nid = notifications.enregistrer("🎯 Offre test")
    verifier_fermees()
    assert len(notifications.lister()) == 1
    verifier_fermees()
    assert notifications.compter_non_lues()["total"] == 1
    verifier_fermees()
    assert notifications.non_lues() == 1
    verifier_fermees()
    assert notifications.obtenir(nid)["id"] == nid
    verifier_fermees()
    assert notifications.marquer_lues([nid]) == 1
    verifier_fermees()
    assert notifications.purger(datetime.now(timezone.utc) + timedelta(days=365)) == 1
    verifier_fermees()

    # notifications : erreur dans le bloc → rollback + fermeture
    with pytest.raises(RuntimeError, match="panne"):
        with notifications._connect() as conn:
            conn.execute(
                "INSERT INTO notifications (cree_le, type, texte) VALUES (?, ?, ?)",
                ("2026-12-15T12:00:00+00:00", "info", "annulée"),
            )
            raise RuntimeError("panne")
    verifier_fermees()
    assert notifications.lister() == []
    verifier_fermees()

    # geo : cache miss (lecture + écriture) puis cache hit → connexions fermées
    monkeypatch.setattr(geo.sqlite3, "connect", tracer_connect)
    assert geo.resolve("Rennes") is not None
    verifier_fermees()
    assert geo.resolve("Rennes") is not None
    verifier_fermees()

    # geo : erreur dans le bloc → rollback + fermeture
    with pytest.raises(RuntimeError, match="panne"):
        with geo._connect() as conn:
            conn.execute("INSERT INTO geo VALUES (?, ?, ?)", ("nom:rollback", "[]", 1.0))
            raise RuntimeError("panne")
    verifier_fermees()
    with geo._connect() as conn:
        assert conn.execute("SELECT 1 FROM geo WHERE cle = ?", ("nom:rollback",)).fetchone() is None
    verifier_fermees()

    # Échec pendant la préparation du schéma : connexion fermée quand même
    class ConnEchecSchema(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if "CREATE TABLE" in str(sql):
                raise sqlite3.OperationalError("schéma cassé")
            return super().execute(sql, *args, **kwargs)

    def connect_echec_schema(*args, **kwargs):
        conn = vraie_connect(*args, factory=ConnEchecSchema, **kwargs)
        ouvertes.append(conn)
        return conn

    monkeypatch.setattr(geo.sqlite3, "connect", connect_echec_schema)
    with pytest.raises(sqlite3.OperationalError, match="schéma cassé"):
        with geo._connect():
            pass
    verifier_fermees()


# ───────────────────────── 7. Plus d'erreur 500 sans candidature ─────────────────────────

def test_7_actions_sans_candidature_redirection_303():
    init_db()
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as s:
        o = Offer(
            source="manual", external_id=f"sans-app-{tag}", url="https://example.org/o",
            title="Growth Manager", company="Kerlab", location="Rennes",
            description="Annonce de test.", content_hash=f"h-sans-app-{tag}",
            status=OfferStatus.SCORED,
        )
        s.add(o)
        s.commit()
        oid = o.id

    client = TestClient(app)
    try:
        for route in ("approve", "confirm-submit", "cancel-submit", "cancel-auto", "mark-applied"):
            r = client.post(f"/offers/{oid}/{route}", follow_redirects=False)
            assert r.status_code == 303, route
            assert r.headers["location"] == f"/offers/{oid}", route
            with SessionLocal() as s:
                o = s.get(Offer, oid)
                assert o.status == OfferStatus.SCORED, route
                assert o.application is None, route
    finally:
        with SessionLocal() as s:
            o = s.get(Offer, oid)
            if o is not None:
                s.delete(o)
                s.commit()


def test_7_executor_brouillon_eml_sans_cv(tmp_path, monkeypatch):
    init_db()
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as s:
        o = Offer(
            source="manual", external_id=f"eml-{tag}", url="https://example.org/eml",
            ats_type="email", contact_email="rh@example.org",
            title="Growth Manager", company="Kerlab", location="Rennes",
            description="Annonce.", content_hash=f"h-eml-{tag}",
            status=OfferStatus.APPROVED,
        )
        o.application = Application(
            cv_json={}, letter_json={}, cv_pdf_path=None, letter_pdf_path=None,
            short_message="Bonjour", email_subject="Candidature", langue="fr",
        )
        s.add(o)
        s.commit()
        oid = o.id

    notes: list[str] = []
    faux_settings = config.get_settings().model_copy(update={"data_dir": tmp_path})
    monkeypatch.setattr(executor, "get_settings", lambda: faux_settings)
    monkeypatch.setattr(notify_mod, "notify", notes.append)
    try:
        res = executor.run_for_offer(oid)
        assert res == "email_draft"
        assert (tmp_path / "output" / "candidature.eml").exists()
        assert len(notes) == 1
    finally:
        with SessionLocal() as s:
            o = s.get(Offer, oid)
            if o is not None:
                s.delete(o)
                s.commit()


# ───────────────────────── 8. Désinstallation NSIS ─────────────────────────

def test_8_desinstallation_sans_rmdir_instdir_ni_joker():
    nsi = ROOT / "installateur" / "jobhunter.nsi"
    nsh = ROOT / "installateur" / "suppression.nsh"
    assert nsi.exists() and nsh.exists()

    for chemin in (nsi, nsh):
        brut = chemin.read_bytes()
        assert not brut.startswith(b"\xef\xbb\xbf"), f"BOM interdit dans {chemin.name}"
        texte = brut.decode("utf-8")
        assert 'RMDir /r "$INSTDIR"' not in texte, chemin.name
        for ligne in texte.splitlines():
            code = ligne.split(";", 1)[0].strip()
            if re.match(r"(?i)^(Delete|RMDir)\b", code):
                assert "*" not in code, f"joker interdit dans {chemin.name} : {code}"
                assert not re.fullmatch(r'(?i)RMDir\s+/r\s+"?\$INSTDIR"?', code), code

    nsi_txt = nsi.read_text(encoding="utf-8")
    assert '!include "suppression.nsh"' in nsi_txt
    assert "/SD IDNO" in nsi_txt
    # la réponse ne doit pas être dans $0, que StopJobHunter écrase (Pop $0)
    assert 'StrCpy $R9 "oui"' in nsi_txt and '${If} $R9 == "oui"' in nsi_txt
    assert 'SetOutPath "$TEMP"' in nsi_txt
    assert '!insertmacro SupprimerProgramme "$INSTDIR"' in nsi_txt
    assert '!insertmacro SupprimerDonnees "$INSTDIR"' in nsi_txt
    assert re.search(r'(?m)^\s*RMDir\s+"\$INSTDIR"\s*$', nsi_txt)

    nsh_txt = nsh.read_text(encoding="utf-8")
    m_prog = re.search(r"!macro\s+SupprimerProgramme\b(.*?)!macroend", nsh_txt, re.S | re.I)
    m_data = re.search(r"!macro\s+SupprimerDonnees\b(.*?)!macroend", nsh_txt, re.S | re.I)
    assert m_prog is not None and m_data is not None
    prog_dirs = set(re.findall(r'(?i)RMDir\s+/r\s+"\$\{DOSSIER\}\\([^"\\]+)"', m_prog.group(1)))
    prog_files = set(re.findall(r'(?i)Delete\s+"\$\{DOSSIER\}\\([^"\\]+)"', m_prog.group(1)))
    assert "config" not in prog_dirs and "data" not in prog_dirs and ".env" not in prog_files
    data_dirs = set(re.findall(r'(?i)RMDir\s+/r\s+"\$\{DOSSIER\}\\([^"\\]+)"', m_data.group(1)))
    data_files = set(re.findall(r'(?i)Delete\s+"\$\{DOSSIER\}\\([^"\\]+)"', m_data.group(1)))
    assert {"config", "data", "logs"} <= data_dirs and ".env" in data_files


def test_8_desinstallation_couvre_les_fichiers_git():
    git = shutil.which("git")
    if not git:
        pytest.skip("git absent")
    proc = subprocess.run(
        [git, "-c", "core.quotepath=false", "ls-files"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip("dépôt git indisponible")

    dossiers_git: set[str] = set()
    fichiers_git: set[str] = set()
    for rel in proc.stdout.splitlines():
        rel = rel.strip()
        if not rel:
            continue
        parts = rel.split("/")
        racine = parts[0]
        if racine in ("config", "data"):
            continue
        if len(parts) > 1:
            dossiers_git.add(racine)
        else:
            fichiers_git.add(racine)

    nsh = (ROOT / "installateur" / "suppression.nsh").read_text(encoding="utf-8")
    m = re.search(r"!macro\s+SupprimerProgramme\b(.*?)!macroend", nsh, re.S | re.I)
    assert m is not None
    bloc = m.group(1)
    dossiers_nsh = set(re.findall(r'(?i)RMDir\s+/r\s+"\$\{DOSSIER\}\\([^"\\]+)"', bloc))
    fichiers_nsh = set(re.findall(r'(?i)Delete\s+"\$\{DOSSIER\}\\([^"\\]+)"', bloc))

    assert dossiers_git <= dossiers_nsh, f"dossiers absents de SupprimerProgramme : {sorted(dossiers_git - dossiers_nsh)}"
    assert fichiers_git <= fichiers_nsh, f"fichiers absents de SupprimerProgramme : {sorted(fichiers_git - fichiers_nsh)}"
