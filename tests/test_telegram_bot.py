"""Tests sans réseau des boutons Telegram et de l'écoute getUpdates."""
from __future__ import annotations

import json
import subprocess
import threading
import uuid
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
import pytest

from app import config, db, notifications, notify, telegram_bot
from app.models import Application, Offer, OfferStatus

TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"
CHAT_ID = "424242"
DISCORD_URL = "https://discord.com/api/webhooks/111111/faux-secret-discord"


@pytest.fixture
def db_session(session, monkeypatch):
    """Fait pointer app.db.session_scope vers la session SQLite en mémoire de conftest."""
    @contextmanager
    def _scope():
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise

    monkeypatch.setattr(db, "session_scope", _scope)
    return session


@pytest.fixture
def env_telegram(tmp_path, monkeypatch):
    """Configure un .env temporaire avec Telegram branché, restauré après le test."""
    for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL"):
        monkeypatch.delenv(var, raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID={CHAT_ID}\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", env_path)
    config.get_settings.cache_clear()
    yield env_path
    config.get_settings.cache_clear()


@pytest.fixture
def faux_api(monkeypatch):
    """Remplace telegram_bot._api pour enregistrer les appels sans réseau."""
    appels: list[tuple[str, str, dict]] = []

    def _fake(token: str, methode: str, payload: dict):
        appels.append((token, methode, payload))
        return {"ok": True}

    monkeypatch.setattr(telegram_bot, "_api", _fake)
    return appels


def _creer_offre(
    session,
    *,
    source: str = "manual",
    url: str = "https://example.org/offre",
    apply_url: Optional[str] = "https://jobs.lever.co/kerlab/1",
    status: OfferStatus = OfferStatus.DRAFT_READY,
    with_app: bool = True,
    channel: Optional[str] = "formulaire",
    auto_send_at: Optional[datetime] = None,
    cv_pdf_path: Optional[str] = "output/CV_Kerlab.pdf",
) -> Offer:
    cle = uuid.uuid4().hex
    o = Offer(
        source=source,
        external_id=cle,
        url=url,
        apply_url=apply_url,
        title="Growth Manager (H/F)",
        company="Kerlab",
        location="Rennes",
        description="Annonce de test",
        content_hash=cle,
        status=status,
    )
    if with_app:
        o.application = Application(
            cv_json={},
            letter_json={},
            channel=channel,
            auto_send_at=auto_send_at,
            cv_pdf_path=cv_pdf_path,
        )
    session.add(o)
    session.commit()
    return o


def _update(
    data: str,
    *,
    chat_id=int(CHAT_ID),
    from_id=int(CHAT_ID),
    text: str = "📝 Brouillon prêt (85/100) : Growth Manager — Kerlab",
    cq_id: str = "cq-1",
    message_id: int = 99,
    reply_markup: Optional[dict] = None,
) -> dict:
    msg: dict = {
        "message_id": message_id,
        "chat": {"id": chat_id, "type": "private"},
        "text": text,
    }
    if reply_markup is not None:
        msg["reply_markup"] = reply_markup
    return {
        "update_id": 100,
        "callback_query": {
            "id": cq_id,
            "from": {"id": from_id, "first_name": "Camille"},
            "message": msg,
            "data": data,
        },
    }


def _callbacks(clavier: Optional[list[list[dict]]]) -> list[str]:
    return [b["callback_data"] for ligne in (clavier or []) for b in ligne if "callback_data" in b]


def _liens(clavier: Optional[list[list[dict]]]) -> list[dict]:
    return [b for ligne in (clavier or []) for b in ligne if "url" in b]


# ───────────────────────── boutons() ─────────────────────────

def test_boutons_envoi_auto(db_session):
    o = _creer_offre(db_session, status=OfferStatus.APPROVED)
    clavier = telegram_bot.boutons("🤖 Envoi automatique programmé : Kerlab", o.id)
    assert clavier is not None
    assert clavier[0] == [{"text": "Annuler l'envoi", "callback_data": f"jh:annuler:{o.id}"}]
    assert clavier[1] == [{"text": "Voir l'annonce", "url": "https://jobs.lever.co/kerlab/1"}]


def test_boutons_brouillon_formulaire(db_session):
    o = _creer_offre(db_session, channel="formulaire", apply_url="https://jobs.lever.co/kerlab/42")
    for icone in ("📝", "🔎", "🔁"):
        clavier = telegram_bot.boutons(f"{icone} À relire : Growth Manager — Kerlab", o.id)
        assert clavier is not None
        assert clavier[0] == [
            {"text": "Valider et envoyer", "callback_data": f"jh:valider:{o.id}"},
            {"text": "Ignorer", "callback_data": f"jh:ignorer:{o.id}"},
            {"text": "Postuler dans Chrome", "callback_data": f"jh:chrome:{o.id}"},
        ]
        assert clavier[1] == [{"text": "Voir l'annonce", "url": "https://jobs.lever.co/kerlab/42"}]


def test_boutons_email_et_spontanee_sans_chrome(db_session):
    o_email = _creer_offre(db_session, channel="email", apply_url="https://example.org/postuler")
    clavier_email = telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o_email.id)
    assert _callbacks(clavier_email) == [f"jh:valider:{o_email.id}", f"jh:ignorer:{o_email.id}"]
    assert _liens(clavier_email) == [{"text": "Voir l'annonce", "url": "https://example.org/postuler"}]

    o_spont = _creer_offre(db_session, source="spontanee", channel="formulaire", apply_url="https://kerlab.fr")
    clavier_spont = telegram_bot.boutons("📝 Candidature spontanée : Kerlab", o_spont.id)
    assert _callbacks(clavier_spont) == [f"jh:valider:{o_spont.id}", f"jh:ignorer:{o_spont.id}"]


def test_boutons_a_envoyer_et_qualifiee(db_session):
    o_man = _creer_offre(db_session, channel=None, apply_url="https://www.linkedin.com/jobs/view/42")
    for icone in ("🖐️", "✋"):
        clavier = telegram_bot.boutons(f"{icone} À envoyer toi-même : Kerlab", o_man.id)
        assert clavier is not None
        assert clavier[0] == [
            {"text": "J'ai postulé", "callback_data": f"jh:postule:{o_man.id}"},
            {"text": "Postuler dans Chrome", "callback_data": f"jh:chrome:{o_man.id}"},
        ]
        assert clavier[1] == [{"text": "Voir l'annonce", "url": "https://www.linkedin.com/jobs/view/42"}]

    o_qual = _creer_offre(db_session, status=OfferStatus.SCORED, with_app=False, apply_url=None,
                          url="https://example.org/qualifiee")
    clavier_q = telegram_bot.boutons("🎯 Offre qualifiée (82/100) : Kerlab", o_qual.id)
    assert clavier_q is not None
    assert clavier_q[0] == [
        {"text": "Ignorer", "callback_data": f"jh:ignorer:{o_qual.id}"},
        {"text": "Postuler dans Chrome", "callback_data": f"jh:chrome:{o_qual.id}"},
    ]
    assert clavier_q[1] == [{"text": "Voir l'annonce", "url": "https://example.org/qualifiee"}]


def test_boutons_url_localhost_sans_bouton_lien(db_session):
    o_local = _creer_offre(db_session, url="http://localhost:8765/offers/1", apply_url=None)
    clavier = telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o_local.id)
    assert clavier is not None
    assert _liens(clavier) == []

    o_127 = _creer_offre(db_session, url="http://127.0.0.1:8765/offers/2", apply_url=None)
    assert telegram_bot.boutons("✅ Candidature envoyée : Kerlab", o_127.id) is None

    o_pub = _creer_offre(db_session, url="https://example.org/job", apply_url=None)
    assert telegram_bot.boutons("✅ Candidature envoyée : Kerlab", o_pub.id) == [
        [{"text": "Voir l'annonce", "url": "https://example.org/job"}]
    ]


def test_boutons_inexistante_sans_offre_et_ne_leve_jamais(db_session, monkeypatch):
    assert telegram_bot.boutons("📝 Brouillon prêt", 999999) is None
    assert telegram_bot.boutons("Info générale sans offre", None) is None
    assert telegram_bot.boutons("📝 Brouillon prêt", None) is None

    def _boom():
        raise RuntimeError("base indisponible")

    monkeypatch.setattr(db, "session_scope", _boom)
    assert telegram_bot.boutons("📝 Brouillon prêt", 1) is None


# ───────────────────────── traiter() ─────────────────────────

def test_traiter_chat_non_autorise_et_donnees_ignorees(db_session, env_telegram, faux_api):
    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)
    telegram_bot.traiter(_update(f"jh:ignorer:{o.id}", chat_id=999999))
    assert o.status == OfferStatus.DRAFT_READY
    assert faux_api == [(TOKEN, "answerCallbackQuery", {"callback_query_id": "cq-1", "text": "Non autorisé"})]

    faux_api.clear()
    telegram_bot.traiter(_update(f"jh:ignorer:{o.id}", from_id=888888))
    assert o.status == OfferStatus.DRAFT_READY
    assert faux_api == [(TOKEN, "answerCallbackQuery", {"callback_query_id": "cq-1", "text": "Non autorisé"})]

    faux_api.clear()
    telegram_bot.traiter(_update("autre:ignorer:1"))
    telegram_bot.traiter(_update("jh:inconnue:1"))
    assert faux_api == []


def test_traiter_annuler(db_session, env_telegram, faux_api):
    prevu = datetime.now(timezone.utc) + timedelta(hours=1)
    o = _creer_offre(db_session, status=OfferStatus.APPROVED, auto_send_at=prevu)
    telegram_bot.traiter(_update(f"jh:annuler:{o.id}", text="🤖 Envoi automatique programmé"))
    assert o.application.auto_send_at is None
    assert o.application.send_log == "Envoi automatique annulé depuis Telegram"
    methodes = {m: p for _, m, p in faux_api}
    assert methodes["answerCallbackQuery"]["text"] == "Envoi annulé"
    assert methodes["editMessageText"]["text"] == "🤖 Envoi automatique programmé\n\n→ Envoi annulé"
    assert "reply_markup" not in methodes["editMessageText"]

    faux_api.clear()
    telegram_bot.traiter(_update(f"jh:annuler:{o.id}", text="🤖 Envoi automatique programmé"))
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Plus rien de programmé"


def test_traiter_valider_et_non(db_session, env_telegram, faux_api):
    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)
    texte = "📝 Brouillon prêt (85/100) : Growth Manager — Kerlab"
    telegram_bot.traiter(_update(f"jh:valider:{o.id}", text=texte))
    assert o.status == OfferStatus.DRAFT_READY
    methodes = {m: p for _, m, p in faux_api}
    assert "editMessageText" not in methodes
    assert "editMessageReplyMarkup" in methodes
    clavier = methodes["editMessageReplyMarkup"]["reply_markup"]["inline_keyboard"]
    assert clavier == [[
        {"text": "Oui, envoyer maintenant", "callback_data": f"jh:ok:{o.id}"},
        {"text": "Non", "callback_data": f"jh:non:{o.id}"},
    ]]

    faux_api.clear()
    telegram_bot.traiter(_update(f"jh:non:{o.id}", text=texte))
    assert o.status == OfferStatus.DRAFT_READY
    methodes = {m: p for _, m, p in faux_api}
    assert "editMessageText" not in methodes
    assert methodes["editMessageReplyMarkup"]["reply_markup"]["inline_keyboard"] == telegram_bot.boutons(texte, o.id)


def test_traiter_ok_appelle_approuver(db_session, env_telegram, faux_api, monkeypatch):
    from app.api import main as api_main

    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)
    approuvees: list[int] = []

    def _faux_approuver(sess, offre):
        approuvees.append(offre.id)
        offre.set_status(OfferStatus.APPROVED, "test")

    monkeypatch.setattr(api_main, "approuver", _faux_approuver)
    telegram_bot.traiter(_update(f"jh:ok:{o.id}"))
    assert approuvees == [o.id]
    methodes = {m: p for _, m, p in faux_api}
    assert methodes["answerCallbackQuery"]["text"] == "Envoi lancé"
    assert methodes["editMessageText"]["text"].endswith("\n\n→ Envoi lancé")
    assert "reply_markup" not in methodes["editMessageText"]


def test_traiter_ignorer(db_session, env_telegram, faux_api):
    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)
    telegram_bot.traiter(_update(f"jh:ignorer:{o.id}"))
    assert o.status == OfferStatus.REJECTED
    assert o.history[-1].note == "ignorée depuis Telegram"
    methodes = {m: p for _, m, p in faux_api}
    assert methodes["answerCallbackQuery"]["text"] == "Ignorée"
    assert methodes["editMessageText"]["text"].endswith("\n\n→ Ignorée")

    faux_api.clear()
    telegram_bot.traiter(_update(f"jh:ignorer:{o.id}"))
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Déjà traitée"


def test_traiter_chrome(db_session, env_telegram, faux_api, monkeypatch):
    o = _creer_offre(db_session, apply_url="https://jobs.lever.co/kerlab/9", cv_pdf_path="output/CV_9.pdf")
    ouverts: list[tuple[str, Optional[str]]] = []
    monkeypatch.setattr(telegram_bot, "ouvrir_dans_chrome", lambda u, pdf: ouverts.append((u, pdf)))

    telegram_bot.traiter(_update(f"jh:chrome:{o.id}"))
    assert ouverts == [("https://jobs.lever.co/kerlab/9", "output/CV_9.pdf")]
    methodes = {m: p for _, m, p in faux_api}
    assert methodes["answerCallbackQuery"]["text"] == "Ouvert dans Chrome sur ton PC"
    assert methodes["editMessageText"]["text"].endswith("\n\n→ Ouvert dans Chrome sur ton PC")

    faux_api.clear()
    ouverts.clear()
    o_sans_url = _creer_offre(db_session, url="", apply_url=None)
    telegram_bot.traiter(_update(f"jh:chrome:{o_sans_url.id}"))
    assert ouverts == []
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Pas de page de candidature"


def test_traiter_postule(db_session, env_telegram, faux_api):
    prevu = datetime.now(timezone.utc) + timedelta(hours=1)
    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY, auto_send_at=prevu)
    telegram_bot.traiter(_update(f"jh:postule:{o.id}", text="🖐️ À envoyer toi-même : Kerlab"))
    assert o.status == OfferStatus.APPLIED
    assert o.application.applied_at is not None
    assert o.application.auto_send_at is None
    assert o.history[-1].note == "marquée envoyée depuis Telegram"
    methodes = {m: p for _, m, p in faux_api}
    assert methodes["answerCallbackQuery"]["text"] == "Marquée envoyée"
    assert methodes["editMessageText"]["text"] == "🖐️ À envoyer toi-même : Kerlab\n\n→ Marquée envoyée"

    faux_api.clear()
    telegram_bot.traiter(_update(f"jh:postule:{o.id}", text="🖐️ À envoyer toi-même : Kerlab"))
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Déjà marquée envoyée"


def test_traiter_offre_introuvable_et_erreur_sans_jeton(db_session, env_telegram, faux_api, monkeypatch, caplog):
    telegram_bot.traiter(_update("jh:ignorer:999999"))
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Offre introuvable"

    faux_api.clear()
    o = _creer_offre(db_session)

    def _boom(url, pdf):
        raise RuntimeError(f"échec avec {TOKEN}")

    monkeypatch.setattr(telegram_bot, "ouvrir_dans_chrome", _boom)
    telegram_bot.traiter(_update(f"jh:chrome:{o.id}"))
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == "Erreur, réessaie depuis le tableau de bord"
    assert TOKEN not in caplog.text


# ───────────────────────── ouvrir_dans_chrome() ─────────────────────────

def test_ouvrir_dans_chrome_et_explorateur(tmp_path, monkeypatch):
    chrome = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_bytes(b"")
    pdf = tmp_path / "CV.pdf"
    pdf.write_bytes(b"%PDF")

    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    lances: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: lances.append(cmd))
    telegram_bot.ouvrir_dans_chrome("https://jobs.lever.co/kerlab/1", str(pdf))
    assert lances == [
        [str(chrome), "https://jobs.lever.co/kerlab/1"],
        ["explorer", "/select,", str(pdf)],
    ]

    lances.clear()
    ouverts_web: list[tuple[str, int]] = []
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda u, new=0: ouverts_web.append((u, new)))
    telegram_bot.ouvrir_dans_chrome("https://jobs.lever.co/kerlab/1", None)
    assert lances == []
    assert ouverts_web == [("https://jobs.lever.co/kerlab/1", 2)]


# ───────────────────────── notify.py ─────────────────────────

def test_envoyer_telegram_avec_boutons_et_secours_400(monkeypatch):
    clavier = [[{"text": "Ignorer", "callback_data": "jh:ignorer:1"}]]
    envois: list[dict] = []

    def _post_ok(url, json=None, timeout=None):
        envois.append(json)
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", _post_ok)
    notify.envoyer_telegram(TOKEN, CHAT_ID, "Bonjour", boutons=clavier)
    assert len(envois) == 1
    assert envois[0]["reply_markup"] == {"inline_keyboard": clavier}

    envois.clear()
    statuts = [400, 200]

    def _post_400_puis_200(url, json=None, timeout=None):
        envois.append(json)
        return httpx.Response(statuts.pop(0), json={"ok": False}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", _post_400_puis_200)
    notify.envoyer_telegram(TOKEN, CHAT_ID, "Bonjour", boutons=clavier)
    assert len(envois) == 2
    assert "reply_markup" in envois[0]
    assert "reply_markup" not in envois[1]
    assert envois[1]["text"] == "Bonjour"


def test_notify_telegram_avec_clavier_et_discord_sans_clavier(db_session, env_telegram, tmp_path, monkeypatch):
    env_telegram.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID={CHAT_ID}\nDISCORD_WEBHOOK_URL={DISCORD_URL}\n",
        encoding="utf-8",
    )
    config.get_settings.cache_clear()
    monkeypatch.setattr(notifications, "_chemin", lambda: tmp_path / "notifications.sqlite")

    o = _creer_offre(db_session, channel="formulaire", apply_url="https://jobs.lever.co/kerlab/7")
    posts: list[tuple[str, dict]] = []

    def _fake_post(url, json=None, timeout=None):
        posts.append((url, json))
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", _fake_post)
    notify.notify(f"📝 Brouillon prêt (85/100) : Growth Manager — Kerlab\nhttp://localhost:8765/offers/{o.id}")

    discord_posts = [p for u, p in posts if u == DISCORD_URL]
    telegram_posts = [p for u, p in posts if u.endswith("/sendMessage")]
    assert len(discord_posts) == 1
    assert "reply_markup" not in discord_posts[0]
    assert len(telegram_posts) == 1
    clavier = telegram_posts[0]["reply_markup"]["inline_keyboard"]
    assert f"jh:valider:{o.id}" in _callbacks(clavier)
    assert _liens(clavier) == [{"text": "Voir l'annonce", "url": "https://jobs.lever.co/kerlab/7"}]


def test_detecter_chat_id_retombe_sur_dernier_chat(monkeypatch):
    def _fake_get(url, timeout=None):
        return httpx.Response(200, json={"ok": True, "result": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", _fake_get)
    monkeypatch.setattr(notify, "_DERNIER_CHAT", {TOKEN: (CHAT_ID, "Camille")})
    assert notify.detecter_chat_id(TOKEN) == (CHAT_ID, "Camille")


def test_boucle_memorise_dernier_chat_et_traite_callback(env_telegram, monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(notify, "_DERNIER_CHAT", {})
    recus_get: list[dict] = []
    traites: list[dict] = []

    def _fake_get(url, params=None, timeout=None):
        recus_get.append({"url": url, "params": params, "timeout": timeout})
        stop.set()
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": [
                    {
                        "update_id": 50,
                        "message": {
                            "chat": {"id": int(CHAT_ID), "type": "private", "first_name": "Camille"},
                            "text": "/start",
                        },
                    },
                    _update("jh:ignorer:1"),
                ],
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", _fake_get)
    monkeypatch.setattr(telegram_bot, "traiter", traites.append)

    telegram_bot._boucle(stop)

    assert len(recus_get) == 1
    assert recus_get[0]["timeout"] == 35
    assert recus_get[0]["params"]["timeout"] == 25
    assert json.loads(recus_get[0]["params"]["allowed_updates"]) == ["callback_query", "message"]
    assert notify._DERNIER_CHAT[TOKEN] == (CHAT_ID, "Camille")
    assert len(traites) == 1


def test_boutons_sans_chrome_si_adresse_de_contact_avant_enregistrement(db_session):
    o = _creer_offre(db_session, with_app=False, apply_url="https://example.org/postuler")
    o.contact_email = "recrutement@example.org"
    db_session.commit()
    assert f"jh:chrome:{o.id}" not in _callbacks(telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o.id))


# ───────────────────────── Compétences manquantes ─────────────────────────

def test_boutons_competences_manquantes(db_session, monkeypatch):
    from app.api import main as api_main

    manquantes = [
        {"terme": "SQL", "importance": "critique"},
        {"terme": "HubSpot", "importance": "secondaire"},
    ]
    monkeypatch.setattr(api_main, "_missing_skills", lambda o: manquantes)

    o = _creer_offre(db_session, channel="formulaire", apply_url="https://jobs.lever.co/kerlab/42")
    clavier = telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o.id)
    assert clavier is not None
    assert len(clavier) == 3
    assert clavier[1] == [{"text": "🧩 Compétences manquantes (2)", "callback_data": f"jh:comp:{o.id}"}]
    assert clavier[2] == [{"text": "Voir l'annonce", "url": "https://jobs.lever.co/kerlab/42"}]

    # Pas de bouton pour 🤖
    clavier_auto = telegram_bot.boutons("🤖 Envoi automatique programmé : Kerlab", o.id)
    assert f"jh:comp:{o.id}" not in _callbacks(clavier_auto)

    # Pas de bouton si déjà envoyée (application.applied_at renseigné)
    o.application.applied_at = datetime.now(timezone.utc)
    db_session.commit()
    clavier_envoyee = telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o.id)
    assert f"jh:comp:{o.id}" not in _callbacks(clavier_envoyee)

    # Pas de bouton sans compétences manquantes
    o2 = _creer_offre(db_session, channel="formulaire", apply_url="https://jobs.lever.co/kerlab/43")
    monkeypatch.setattr(api_main, "_missing_skills", lambda o: [])
    clavier_vide = telegram_bot.boutons("📝 Brouillon prêt : Kerlab", o2.id)
    assert f"jh:comp:{o2.id}" not in _callbacks(clavier_vide)


def test_traiter_comp_ouvre_selecteur(db_session, env_telegram, faux_api, monkeypatch):
    from app.api import main as api_main

    manquantes = [
        {"terme": "SQL", "importance": "critique"},
        {"terme": "HubSpot", "importance": "secondaire"},
    ]
    monkeypatch.setattr(api_main, "_missing_skills", lambda o: manquantes)
    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)

    telegram_bot.traiter(_update(f"jh:comp:{o.id}"))
    methodes = {m: p for _, m, p in faux_api}
    assert "editMessageText" not in methodes
    assert methodes["answerCallbackQuery"]["text"] == "Coche seulement celles que tu as vraiment"
    assert methodes["editMessageReplyMarkup"]["reply_markup"]["inline_keyboard"] == [
        [
            {"text": "☐ SQL ⚠", "callback_data": f"jh:sk:{o.id}:0"},
            {"text": "☐ HubSpot", "callback_data": f"jh:sk:{o.id}:1"},
        ],
        [
            {"text": "Ajouter et mettre à jour", "callback_data": f"jh:skok:{o.id}"},
            {"text": "Retour", "callback_data": f"jh:non:{o.id}"},
        ],
    ]

    faux_api.clear()
    monkeypatch.setattr(api_main, "_missing_skills", lambda o: [])
    telegram_bot.traiter(_update(f"jh:comp:{o.id}"))
    assert faux_api == [(TOKEN, "answerCallbackQuery", {"callback_query_id": "cq-1", "text": "Plus rien à ajouter"})]


def test_traiter_sk_bascule_coche(env_telegram, faux_api):
    clavier_init = {
        "inline_keyboard": [
            [
                {"text": "☐ SQL ⚠", "callback_data": "jh:sk:7:0"},
                {"text": "☐ HubSpot", "callback_data": "jh:sk:7:1"},
            ],
            [
                {"text": "Ajouter et mettre à jour", "callback_data": "jh:skok:7"},
                {"text": "Retour", "callback_data": "jh:non:7"},
            ],
        ]
    }
    telegram_bot.traiter(_update("jh:sk:7:0", reply_markup=clavier_init))
    methodes = {m: p for _, m, p in faux_api}
    assert "editMessageText" not in methodes
    assert methodes["answerCallbackQuery"] == {"callback_query_id": "cq-1"}
    clavier_apres = methodes["editMessageReplyMarkup"]["reply_markup"]
    assert clavier_apres["inline_keyboard"][0][0] == {"text": "✅ SQL ⚠", "callback_data": "jh:sk:7:0"}
    assert clavier_apres["inline_keyboard"][0][1] == {"text": "☐ HubSpot", "callback_data": "jh:sk:7:1"}

    faux_api.clear()
    telegram_bot.traiter(_update("jh:sk:7:0", reply_markup=clavier_apres))
    methodes2 = {m: p for _, m, p in faux_api}
    assert methodes2["editMessageReplyMarkup"]["reply_markup"]["inline_keyboard"][0][0] == {
        "text": "☐ SQL ⚠",
        "callback_data": "jh:sk:7:0",
    }


def test_traiter_skok_ajoute_competences_et_refuse_si_vide(db_session, env_telegram, faux_api, monkeypatch):
    from app.api import main as api_main

    o = _creer_offre(db_session, status=OfferStatus.DRAFT_READY)
    appels_add: list[tuple[int, list[str]]] = []
    monkeypatch.setattr(api_main, "add_skills", lambda oid, termes, sess: appels_add.append((oid, list(termes))))

    clavier_rien = {
        "inline_keyboard": [
            [
                {"text": "☐ SQL ⚠", "callback_data": f"jh:sk:{o.id}:0"},
                {"text": "☐ HubSpot", "callback_data": f"jh:sk:{o.id}:1"},
            ],
            [
                {"text": "Ajouter et mettre à jour", "callback_data": f"jh:skok:{o.id}"},
                {"text": "Retour", "callback_data": f"jh:non:{o.id}"},
            ],
        ]
    }
    telegram_bot.traiter(_update(f"jh:skok:{o.id}", reply_markup=clavier_rien))
    assert appels_add == []
    assert faux_api == [
        (TOKEN, "answerCallbackQuery", {"callback_query_id": "cq-1", "text": "Coche au moins une compétence"})
    ]

    faux_api.clear()
    clavier_coche = {
        "inline_keyboard": [
            [
                {"text": "✅ SQL ⚠", "callback_data": f"jh:sk:{o.id}:0"},
                {"text": "☐ HubSpot", "callback_data": f"jh:sk:{o.id}:1"},
            ],
            [
                {"text": "Ajouter et mettre à jour", "callback_data": f"jh:skok:{o.id}"},
                {"text": "Retour", "callback_data": f"jh:non:{o.id}"},
            ],
        ]
    }
    telegram_bot.traiter(_update(f"jh:skok:{o.id}", reply_markup=clavier_coche))
    assert appels_add == [(o.id, ["SQL"])]
    methodes = {m: p for _, m, p in faux_api}
    assert "Ajouté à ton profil : SQL" in methodes["editMessageText"]["text"]
    assert "CV et lettre en cours de réécriture" in methodes["editMessageText"]["text"]
    assert "reply_markup" not in methodes["editMessageText"]
    assert methodes["answerCallbackQuery"]["text"] == "Ajouté à ton profil : SQL. CV et lettre en cours de réécriture"

    faux_api.clear()
    appels_add.clear()
    o_scored = _creer_offre(db_session, status=OfferStatus.SCORED, with_app=False)
    clavier_scored = {
        "inline_keyboard": [
            [{"text": "✅ SQL ⚠", "callback_data": f"jh:sk:{o_scored.id}:0"}],
        ]
    }
    telegram_bot.traiter(_update(f"jh:skok:{o_scored.id}", reply_markup=clavier_scored))
    assert appels_add == [(o_scored.id, ["SQL"])]
    assert {m: p for _, m, p in faux_api}["answerCallbackQuery"]["text"] == (
        "Ajouté à ton profil : SQL. Nouvelle analyse en cours"
    )


def test_traiter_sk_sans_index_ignore(env_telegram, faux_api):
    telegram_bot.traiter(_update("jh:sk:42"))
    assert faux_api == []
