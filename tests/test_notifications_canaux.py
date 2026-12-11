"""Lot 4 — notifications multi-canaux : Discord + Telegram + email, chacun indépendant (app/notify.py),
panneaux de Réglages et de l'assistant, détection de la conversation Telegram.

Sans réseau : app.notify.httpx.post / app.notify.httpx.get et app.mailer.send sont remplacés par des faux."""
from html.parser import HTMLParser

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, notify
from app.api.main import app
from app.config import get_settings
from app.notify import CanalError, canaux_branches, detecter_chat_id
from app.notify import notify as notify_fn
from tests.test_bienvenue import first_launch  # noqa: F401  (fixture partagée : .env de test isolé)

TOKEN = "123456789:" + "A" * 35          # format valide pour TOKEN_RE
CHAT_ID = "123456789"
WEBHOOK = "https://discord.com/api/webhooks/111111/aaaabbbbccccddddeeee"


class FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = {"ok": True} if payload is None else payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("GET", "https://api.telegram.org")
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req,
                                          response=httpx.Response(self.status_code, request=req))


class FakePost:
    """Remplace app.notify.httpx.post : enregistre les appels, peut échouer sur certains fragments d'URL."""

    def __init__(self, echecs=()):
        self.calls = []
        self.echecs = echecs

    def __call__(self, url, json=None, timeout=None, **kw):
        self.calls.append({"url": url, "json": json})
        for frag in self.echecs:
            if frag in url:
                req = httpx.Request("POST", url)
                raise httpx.HTTPStatusError(f"Server error for url '{url}'", request=req,
                                              response=httpx.Response(500, request=req))
        return FakeResp(200)


@pytest.fixture
def env_iso(monkeypatch, tmp_path):
    """.env de test isolé et vide (comme first_launch) : les réglages des autres tests ne fuient pas."""
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", env)
    get_settings.cache_clear()
    yield env
    get_settings.cache_clear()


def _ecrire_env(env, lignes: list[str]) -> None:
    env.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    get_settings.cache_clear()


def _env_3_canaux(env) -> None:
    _ecrire_env(env, [
        f"DISCORD_WEBHOOK_URL={WEBHOOK}",
        f"TELEGRAM_BOT_TOKEN={TOKEN}",
        f"TELEGRAM_CHAT_ID={CHAT_ID}",
        "NOTIFY_BY_EMAIL=true",
        "MAIL_PROVIDER=gmail",
        "MAIL_ADDRESS=moi@gmail.com",
        "MAIL_PASSWORD=abcdefabcdef",
    ])


# ───────────────────────── notify() : chaque canal branché reçoit, même si un autre échoue ─────────────────────────

def test_notify_envoie_sur_discord_telegram_et_email(env_iso, monkeypatch):
    _env_3_canaux(env_iso)
    post = FakePost()
    monkeypatch.setattr(notify.httpx, "post", post)
    mails = []
    monkeypatch.setattr("app.mailer.send", lambda msg: mails.append(msg))
    notify_fn("🎯 Offre qualifiée : Growth Manager — Kerlab")
    urls = [c["url"] for c in post.calls]
    assert WEBHOOK in urls                                          # Discord
    assert f"{notify.TELEGRAM_API}/bot{TOKEN}/sendMessage" in urls  # Telegram
    assert len(mails) == 1                                          # email
    assert post.calls[0]["json"]["content"].startswith("🎯 Offre qualifiée")
    tg = next(c for c in post.calls if "telegram" in c["url"])
    assert tg["json"]["chat_id"] == CHAT_ID and tg["json"]["disable_web_page_preview"] is True
    assert mails[0]["To"] == "moi@gmail.com"


def test_echec_discord_n_empeche_pas_telegram_et_email(env_iso, monkeypatch):
    _env_3_canaux(env_iso)
    post = FakePost(echecs=("discord.com",))
    monkeypatch.setattr(notify.httpx, "post", post)
    mails = []
    monkeypatch.setattr("app.mailer.send", lambda msg: mails.append(msg))
    notify_fn("x")                                  # ne lève aucune exception
    assert any("telegram" in c["url"] for c in post.calls)   # Telegram tenté malgré l'échec de Discord
    assert len(mails) == 1


def test_canaux_branches(env_iso):
    _ecrire_env(env_iso, [f"DISCORD_WEBHOOK_URL={WEBHOOK}", f"TELEGRAM_BOT_TOKEN={TOKEN}"])
    assert canaux_branches() == ["discord"]                      # Telegram sans chat_id : pas branché
    _ecrire_env(env_iso, [f"TELEGRAM_BOT_TOKEN={TOKEN}", f"TELEGRAM_CHAT_ID={CHAT_ID}", "NOTIFY_BY_EMAIL=false"])
    assert canaux_branches() == ["telegram"]                     # email sans notify_by_email : pas branché
    _env_3_canaux(env_iso)
    assert canaux_branches() == ["discord", "telegram", "email"]


# ───────────────────────── detecter_chat_id ─────────────────────────

def test_detecter_chat_id_trouve_la_conversation_privee(monkeypatch):
    updates = {"ok": True, "result": [
        {"update_id": 1, "message": {"chat": {"id": -555, "type": "group", "title": "Équipe"}, "text": "salut"}},
        {"update_id": 2, "message": {"chat": {"id": 123456789, "type": "private", "first_name": "Camille"},
                                     "from": {"first_name": "Camille", "username": "camille"}, "text": "/start"}},
    ]}
    appels = []

    def fake_get(url, timeout=None, **kw):
        appels.append(url)
        return FakeResp(200, updates)

    monkeypatch.setattr(notify.httpx, "get", fake_get)
    assert detecter_chat_id(TOKEN) == ("123456789", "Camille")
    assert appels == [f"{notify.TELEGRAM_API}/bot{TOKEN}/getUpdates"]


def test_detecter_chat_id_sans_conversation_privee(monkeypatch):
    monkeypatch.setattr(notify.httpx, "get", lambda url, timeout=None, **kw: FakeResp(200, {"ok": True, "result": []}))
    with pytest.raises(CanalError, match="/start"):
        detecter_chat_id(TOKEN)


def test_detecter_chat_id_jeton_refuse(monkeypatch):
    monkeypatch.setattr(notify.httpx, "get", lambda url, timeout=None, **kw: FakeResp(401))
    with pytest.raises(CanalError, match="refuse ce jeton"):
        detecter_chat_id(TOKEN)


def test_detecter_chat_id_jeton_invalide_sans_appel_reseau(monkeypatch):
    def interdit(url, timeout=None, **kw):
        raise AssertionError("pas d'appel réseau avec un jeton invalide")

    monkeypatch.setattr(notify.httpx, "get", interdit)
    with pytest.raises(CanalError, match="invalide"):
        detecter_chat_id("abc")


# ───────────────────────── Routes ─────────────────────────

def test_route_reglages_detecter_telegram_ecrit_env_sans_fuite_du_jeton(env_iso, monkeypatch):
    monkeypatch.setattr(notify, "detecter_chat_id", lambda token: ("999888", "Camille"))
    monkeypatch.setattr(notify, "nom_du_bot", lambda token: "@mon_bot")
    r = TestClient(app).post("/reglages/notifications/telegram", data={"telegram_bot_token": TOKEN})
    assert r.status_code == 200
    texte_env = env_iso.read_text(encoding="utf-8")
    assert f"TELEGRAM_BOT_TOKEN={TOKEN}" in texte_env
    assert "TELEGRAM_CHAT_ID=999888" in texte_env
    assert TOKEN not in r.text                      # le jeton n'est jamais renvoyé au navigateur
    assert "Telegram branché" in r.text and "Camille" in r.text


def test_route_tester_telegram_envoie_le_test(env_iso, monkeypatch):
    monkeypatch.setattr(notify, "nom_du_bot", lambda token: None)
    post = FakePost()
    monkeypatch.setattr(notify.httpx, "post", post)
    _ecrire_env(env_iso, [f"TELEGRAM_BOT_TOKEN={TOKEN}", f"TELEGRAM_CHAT_ID={CHAT_ID}"])
    r = TestClient(app).post("/reglages/tester/telegram")
    assert r.status_code == 200 and "envoyée sur Telegram" in r.text
    assert any("telegram" in c["url"] for c in post.calls)


def test_route_tester_telegram_sans_chat_id_affiche_une_erreur(env_iso, monkeypatch):
    monkeypatch.setattr(notify, "nom_du_bot", lambda token: None)
    _ecrire_env(env_iso, [f"TELEGRAM_BOT_TOKEN={TOKEN}"])
    r = TestClient(app).post("/reglages/tester/telegram")
    assert r.status_code == 200 and "Échec du test" in r.text


def test_route_bienvenue_tester_discord_reste_sur_etape_sources(first_launch, monkeypatch):
    first_launch.write_text(f"LLM_PROVIDER=mistral\nDISCORD_WEBHOOK_URL={WEBHOOK}\n", encoding="utf-8")
    get_settings.cache_clear()
    post = FakePost()
    monkeypatch.setattr(notify.httpx, "post", post)
    r = TestClient(app).post("/bienvenue/tester/discord", data={}, follow_redirects=False)
    assert r.status_code == 200                     # pas de redirection : on reste sur l'étape sources
    assert "prévenu" in r.text
    assert "envoyée sur Discord" in r.text
    assert WEBHOOK in [c["url"] for c in post.calls]


def test_erreur_affichee_ne_contient_ni_jeton_ni_webhook(env_iso, monkeypatch):
    monkeypatch.setattr(notify, "nom_du_bot", lambda token: None)
    _ecrire_env(env_iso, [f"DISCORD_WEBHOOK_URL={WEBHOOK}",
                          f"TELEGRAM_BOT_TOKEN={TOKEN}", f"TELEGRAM_CHAT_ID={CHAT_ID}"])

    def post_qui_fuit(url, json=None, timeout=None, **kw):
        req = httpx.Request("POST", url)
        raise httpx.HTTPStatusError(f"POST {url} refusé (jeton {TOKEN}, webhook {WEBHOOK})",
                                      request=req, response=httpx.Response(500, request=req))

    monkeypatch.setattr(notify.httpx, "post", post_qui_fuit)
    c = TestClient(app)
    r = c.post("/reglages/tester/discord")
    assert WEBHOOK not in r.text and TOKEN not in r.text and "•••" in r.text
    r = c.post("/reglages/tester/telegram")
    assert TOKEN not in r.text and WEBHOOK not in r.text


class _FormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.nested = False
        self.forms = []
        self.inputs = []
        self.buttons = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == "form":
            self.depth += 1
            if self.depth > 1:
                self.nested = True
            self.forms.append(attr_map)
        elif tag == "input":
            self.inputs.append(attr_map)
        elif tag == "button":
            self.buttons.append(attr_map)

    def handle_endtag(self, tag):
        if tag == "form":
            self.depth -= 1


def test_reglages_affiche_un_bouton_de_test_par_canal(env_iso):
    html = TestClient(app).get("/reglages").text
    for canal in ("discord", "telegram", "email"):      # « canaux » d'envoi ne doit pas écraser cette liste
        assert f'action="/reglages/tester/{canal}"' in html
        assert f'form="f-test-{canal}"' in html


def test_reglages_une_seule_section_notifications_sans_form_imbrique(env_iso):
    html = TestClient(app).get("/reglages").text
    assert html.count('id="notifications"') == 1
    assert html.count("<h2>Notifications</h2>") == 1

    parser = _FormParser()
    parser.feed(html)
    assert not parser.nested and parser.depth == 0

    token_inputs = [i for i in parser.inputs if i.get("name") == "telegram_bot_token"]
    assert len(token_inputs) == 1
    assert token_inputs[0].get("form") == "f-telegram"
    assert token_inputs[0].get("id") == "wz-telegram-token"
    assert token_inputs[0].get("type") == "password"
    assert token_inputs[0].get("value", "") == ""

    assert any(f.get("id") == "f-telegram" and f.get("action") == "/reglages/notifications/telegram"
               for f in parser.forms)
    assert any(b.get("type") == "submit" and b.get("form") == "f-telegram" for b in parser.buttons)


def test_reglages_un_seul_champ_pour_le_jeton_telegram(env_iso):
    _ecrire_env(env_iso, [f"TELEGRAM_BOT_TOKEN={TOKEN}"])
    client = TestClient(app)
    html = client.get("/reglages").text
    assert html.count('name="telegram_bot_token"') == 1 and 'name="TELEGRAM_BOT_TOKEN"' not in html
    assert 'form="f-telegram"' in html
    r = client.post("/reglages/connexions", data={"LLM_PROVIDER": "mistral", "LLM_MODEL_SCORER": "a", "LLM_MODEL_WRITER": "b",
                                                  "MAIL_PROVIDER": "gmail"}, follow_redirects=False)
    assert r.status_code == 303
    assert f"TELEGRAM_BOT_TOKEN={TOKEN}" in env_iso.read_text(encoding="utf-8")   # enregistrer ne l'efface pas
