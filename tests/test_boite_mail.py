"""Lot 3 : boîte mail au choix (Gmail, Outlook / Hotmail, autre), connexion Microsoft (OAuth2) pour Outlook,
réglages aux noms neutres avec migration de l'ancien .env, test « envoi + lecture ». Aucun appel réseau."""
import base64
import json
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from app import config, mailbox, oauth_ms
from app.api.main import app
from app.config import Settings, get_settings
from app.migration import migrer_env


@pytest.fixture
def env(tmp_path, monkeypatch):
    """.env propre au test ; écrire dedans puis get_settings() relit."""
    p = tmp_path / ".env"
    p.write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", p)
    get_settings.cache_clear()
    oauth_ms.deconnecter()
    oauth_ms._EN_COURS.clear()

    def ecrire(text):
        p.write_text(text, encoding="utf-8")
        get_settings.cache_clear()
    ecrire.path = p
    yield ecrire
    oauth_ms.deconnecter()
    get_settings.cache_clear()


# ───────────── Faux serveurs ─────────────

class FakeIMAP:
    recus: dict = {}                # dossier -> sujets reçus
    vus: list = []                  # (hôte, port, mode d'authentification, identifiant)

    def __init__(self, host, port=993, timeout=None):
        self.host, self.port, self.box = host, port, None

    def login(self, user, pwd):
        if pwd == "mauvais":
            import imaplib
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        FakeIMAP.vus.append((self.host, self.port, "password", pwd))

    def authenticate(self, mech, cb):
        FakeIMAP.vus.append((self.host, self.port, mech, cb(b"").decode()))
        return "OK", [b""]

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Junk) "/" "Courrier ind&AOk-sirable"']

    def select(self, box, readonly=False):
        self.box = box.strip('"')
        return "OK", [b"1"]

    def search(self, charset, *crit):
        jeton = crit[-1].strip('"')
        n = [str(i + 1).encode() for i, sujet in enumerate(FakeIMAP.recus.get(self.box, [])) if jeton in sujet]
        return "OK", [b" ".join(n)]

    def logout(self):
        pass


class FakeSMTP:
    envois: list = []
    ou = "INBOX"

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.auth = host, port, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def starttls(self):
        self.tls = True

    def login(self, user, pwd):
        self.auth = ("password", pwd)

    def docmd(self, cmd, arg):
        self.auth = (cmd, arg)
        return 235, b"2.7.0 Authentication successful"

    def send_message(self, msg):
        FakeSMTP.envois.append((self.host, self.port, self.auth, msg["Subject"]))
        FakeIMAP.recus.setdefault(FakeSMTP.ou, []).append(msg["Subject"])


@pytest.fixture(autouse=True)
def _remise_a_zero():
    FakeIMAP.recus, FakeIMAP.vus, FakeSMTP.envois, FakeSMTP.ou = {}, [], [], "INBOX"


def _tester(**kw):
    return mailbox.tester(imap_factory=FakeIMAP, smtp_factory=FakeSMTP, sleep=lambda s: None, **kw)


# ───────────── Réglages : fournisseurs, anciens noms ─────────────

def test_serveurs_du_fournisseur():
    s = Settings(_env_file=None, mail_provider="outlook", mail_address="sam@hotmail.fr")
    assert (s.imap_host, s.smtp_host, s.smtp_port, s.smtp_security) == \
        ("outlook.office365.com", "smtp-mail.outlook.com", 587, "starttls")
    s = Settings(_env_file=None, mail_address="sam@gmail.com", mail_password="x")
    assert s.mail_provider == "gmail" and s.imap_host == "imap.gmail.com"
    assert Settings(_env_file=None, mail_address="sam@live.com").mail_provider == "outlook"
    s = Settings(_env_file=None, mail_provider="autre", mail_address="sam@orange.fr", imap_host="imap.orange.fr",
                 smtp_host="smtp.orange.fr", smtp_port=465, smtp_security="ssl")
    assert (s.imap_host, s.smtp_port, s.smtp_security) == ("imap.orange.fr", 465, "ssl")


def test_anciens_noms_gmail_encore_lus():
    s = Settings(_env_file=None, gmail_address="sam@gmail.com", gmail_app_password="abcd efgh")
    assert (s.mail_provider, s.mail_address, s.mail_password) == ("gmail", "sam@gmail.com", "abcd efgh")


def test_migration_du_env(env):
    env("# Mes réglages\nLLM_PROVIDER=mistral\n# --- Gmail ---\nGMAIL_ADDRESS=sam@gmail.com\n"
        "GMAIL_APP_PASSWORD=abcdefghijklmnop\nNOTIFY_BY_EMAIL=true\n")
    assert migrer_env(env.path) is True
    text = env.path.read_text(encoding="utf-8")
    assert "MAIL_ADDRESS=sam@gmail.com" in text and "MAIL_PASSWORD=abcdefghijklmnop" in text
    assert "MAIL_PROVIDER=gmail" in text and "# Mes réglages" in text and "NOTIFY_BY_EMAIL=true" in text
    assert "GMAIL_ADDRESS=" not in text and text.count("abcdefghijklmnop") == 1    # mot de passe pas en double
    assert "# GMAIL_APP_PASSWORD renommé MAIL_PASSWORD" in text
    s = get_settings()
    assert s.mail_address == "sam@gmail.com" and s.gmail_address == ""
    assert migrer_env(env.path) is False                                        # déjà fait
    env("LLM_PROVIDER=mistral\n")
    assert migrer_env(env.path) is False                                        # rien à renommer


# ───────────── Connexion IMAP / SMTP ─────────────

def test_gmail_mot_de_passe_sans_espaces(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcd efgh ijkl mnop\n")
    assert mailbox.configured() and mailbox.libelle() == "Gmail (sam@gmail.com)"
    mailbox.imap_connect(factory=FakeIMAP).logout()
    assert FakeIMAP.vus == [("imap.gmail.com", 993, "password", "abcdefghijklmnop")]
    msg = EmailMessage()
    msg["Subject"], msg["Message-ID"] = "Candidature", "<x@gmail.com>"
    mailbox.smtp_send(msg, factory=FakeSMTP)
    assert FakeSMTP.envois == [("smtp.gmail.com", 587, ("password", "abcdefghijklmnop"), "Candidature")]


def test_autre_boite_mot_de_passe_garde_ses_espaces(env):
    env("MAIL_PROVIDER=autre\nMAIL_ADDRESS=sam@orange.fr\nMAIL_PASSWORD=mon mot de passe\n"
        "IMAP_HOST=imap.orange.fr\nSMTP_HOST=smtp.orange.fr\nSMTP_PORT=465\nSMTP_SECURITY=ssl\n")
    mailbox.imap_connect(factory=FakeIMAP).logout()
    assert FakeIMAP.vus == [("imap.orange.fr", 993, "password", "mon mot de passe")]
    assert mailbox.junk_folders(FakeIMAP("x")) == ["Courrier ind&AOk-sirable"]


def test_mauvais_mot_de_passe_message_clair(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=mauvais\n")
    with pytest.raises(mailbox.MailError, match="mot de passe d'application"):
        mailbox.imap_connect(factory=FakeIMAP)


def _jeton_id(claims: dict) -> str:
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{b({'alg': 'none'})}.{b(claims)}.signature"


def _outlook_connecte(env, monkeypatch, expire_dans=3600):
    env("MAIL_PROVIDER=outlook\nMAIL_ADDRESS=sam@hotmail.fr\nMS_CLIENT_ID=id-de-test\n")
    oauth_ms._enregistrer({"access_token": "jeton-acces", "refresh_token": "jeton-renouv",
                           "expires_at": time.time() + expire_dans, "address": "sam@hotmail.fr"})


def test_outlook_xoauth2(env, monkeypatch):
    env("MAIL_PROVIDER=outlook\nMAIL_ADDRESS=sam@hotmail.fr\n")
    assert not mailbox.configured()                               # pas encore connecté à Microsoft
    _outlook_connecte(env, monkeypatch)
    assert mailbox.configured() and mailbox.oauth()
    mailbox.imap_connect(factory=FakeIMAP).logout()
    assert FakeIMAP.vus == [("outlook.office365.com", 993, "XOAUTH2",
                             "user=sam@hotmail.fr\x01auth=Bearer jeton-acces\x01\x01")]
    msg = EmailMessage()
    msg["Subject"], msg["Message-ID"] = "Candidature", "<x@hotmail.fr>"
    mailbox.smtp_send(msg, factory=FakeSMTP)
    host, port, (cmd, arg), _ = FakeSMTP.envois[0]
    assert (host, port, cmd) == ("smtp-mail.outlook.com", 587, "AUTH")
    assert base64.b64decode(arg.split()[1]).decode() == "user=sam@hotmail.fr\x01auth=Bearer jeton-acces\x01\x01"


# ───────────── « Tester la connexion » : envoi + lecture ─────────────

def test_tester_envoi_et_lecture(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcdabcdabcdabcd\n")
    res = _tester()
    assert [r["ok"] for r in res] == [True, True]
    assert "l'email de test est arrivé" in res[1]["text"] and FakeSMTP.envois[0][3].startswith("[JobHunter] Test")


def test_tester_message_dans_le_spam(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcdabcdabcdabcd\n")
    FakeSMTP.ou = "Courrier ind&AOk-sirable"
    assert "Spam" in _tester()[1]["text"]


def test_tester_message_pas_arrive(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcdabcdabcdabcd\n")
    FakeSMTP.ou = "Ailleurs"
    res = _tester(attente_s=0)
    assert res[0]["ok"] and not res[1]["ok"] and "pas encore arrivé" in res[1]["text"]


def test_tester_lecture_refusee(env):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=mauvais\n")
    res = _tester()
    assert len(res) == 1 and not res[0]["ok"] and FakeSMTP.envois == []


# ───────────── Connexion Microsoft (OAuth2) ─────────────

def test_connexion_microsoft_complete(env, monkeypatch):
    env("MS_CLIENT_ID=id-de-test\n")
    appels = []

    def post(url, data):
        appels.append(data)
        return {"access_token": "A1", "refresh_token": "R1", "expires_in": 3600,
                "id_token": _jeton_id({"preferred_username": "sam@outlook.fr"})}
    monkeypatch.setattr(oauth_ms, "post", post)
    c = TestClient(app)
    r = c.get("/mail/microsoft/connexion?retour=/bienvenue?etape=boite", follow_redirects=False)
    loc = r.headers["location"]
    assert r.status_code == 303 and loc.startswith("https://login.microsoftonline.com/common/oauth2/v2.0/authorize?")
    assert "client_id=id-de-test" in loc and "code_challenge_method=S256" in loc
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A" in loc and "IMAP.AccessAsUser.All" in loc
    state = loc.split("state=")[1].split("&")[0]
    r = c.get(f"/mail/microsoft/retour?code=CODE&state={state}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/bienvenue?etape=boite&mail=microsoft"
    assert appels[0]["grant_type"] == "authorization_code" and appels[0]["code_verifier"]
    text = env.path.read_text(encoding="utf-8")
    assert "MAIL_PROVIDER=outlook" in text and "MAIL_ADDRESS=sam@outlook.fr" in text
    assert mailbox.configured() and oauth_ms.access_token() == "A1"
    # Le même « state » ne sert qu'une fois
    r = c.get(f"/mail/microsoft/retour?code=CODE&state={state}", follow_redirects=False)
    assert "mail_erreur=" in r.headers["location"]


def test_jeton_renouvele_seul(env, monkeypatch):
    _outlook_connecte(env, monkeypatch, expire_dans=60)           # expire dans moins de 2 min
    monkeypatch.setattr(oauth_ms, "post", lambda url, data: {"access_token": "A2", "expires_in": 3600}
                        if data["grant_type"] == "refresh_token" and data["refresh_token"] == "jeton-renouv" else {})
    assert oauth_ms.access_token() == "A2"
    assert oauth_ms.jetons()["refresh_token"] == "jeton-renouv"   # gardé si Microsoft n'en renvoie pas de nouveau


def test_connexion_annulee_ou_impossible(env, monkeypatch):
    monkeypatch.setattr(oauth_ms, "CLIENT_ID_JOBHUNTER", "")      # version sans application Microsoft
    c = TestClient(app)
    r = c.get("/mail/microsoft/connexion?retour=/bienvenue?etape=boite", follow_redirects=False)
    assert "mail_erreur=" in r.headers["location"] and "identifiant" in r.headers["location"]  # pas d'ID d'application
    env("MS_CLIENT_ID=id-de-test\n")
    loc = c.get("/mail/microsoft/connexion?retour=/bienvenue?etape=boite", follow_redirects=False).headers["location"]
    state = loc.split("state=")[1].split("&")[0]
    r = c.get(f"/mail/microsoft/retour?error=access_denied&state={state}", follow_redirects=False)
    assert r.headers["location"].startswith("/bienvenue?etape=boite&mail_erreur=")
    page = c.get(r.headers["location"]).text
    assert "Connexion Microsoft annulée." in page


# ───────────── Assistant : étape « Ta boîte mail » ─────────────

@pytest.fixture
def assistant(env):
    flag = get_settings().data_dir / "bienvenue.json"
    yield TestClient(app)
    flag.write_text("{}", encoding="utf-8")


def test_etape_boite_au_debut(assistant):
    from app.api import bienvenue as B
    assert B.STEP_IDS[:3] == ["accueil", "boite", "connexions"]
    page = assistant.get("/bienvenue?etape=boite").text
    for t in ("Gmail", "Outlook / Hotmail", "Autre (IMAP/SMTP)", "Enregistrer et tester", "Passer cette étape",
              "Transfert et IMAP"):
        assert t in page, t


def test_gmail_enregistre_et_teste(assistant, monkeypatch):
    monkeypatch.setattr(mailbox, "tester", lambda: [{"ok": True, "text": "Lecture : OK."},
                                                    {"ok": True, "text": "Envoi et réception : arrivé."}])
    r = assistant.post("/bienvenue/boite", data={"provider": "gmail", "mail_address": "sam@gmail.com",
                                                 "mail_password": "abcd efgh ijkl mnop", "action": "tester"})
    assert r.status_code == 200 and "Envoi et réception : arrivé." in r.text and 'href="/bienvenue?etape=connexions"' in r.text
    s = get_settings()
    assert (s.mail_provider, s.mail_address, s.mail_password) == ("gmail", "sam@gmail.com", "abcdefghijklmnop")


def test_outlook_part_vers_microsoft(assistant):
    r = assistant.post("/bienvenue/boite", data={"provider": "outlook", "mail_address": "sam@hotmail.fr", "action": "tester"},
                       follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/mail/microsoft/connexion")
    assert get_settings().mail_provider == "outlook"


def test_autre_boite_serveurs_obligatoires(assistant, monkeypatch):
    r = assistant.post("/bienvenue/boite", data={"provider": "autre", "mail_address": "sam@orange.fr",
                                                 "mail_password": "secret", "imap_host": ""})
    assert r.status_code == 400 and "serveurs" in r.text
    monkeypatch.setattr(mailbox, "tester", lambda: [{"ok": False, "text": "Lecture : refusée (secret)."}])
    r = assistant.post("/bienvenue/boite", data={"provider": "autre", "mail_address": "sam@orange.fr",
                                                 "mail_password": "secret12", "imap_host": "imap.orange.fr",
                                                 "smtp_host": "smtp.orange.fr", "smtp_port": "465", "smtp_security": "ssl"})
    s = get_settings()
    assert (s.imap_host, s.smtp_host, s.smtp_port, s.smtp_security) == ("imap.orange.fr", "smtp.orange.fr", 465, "ssl")
    # Retour à Gmail : les serveurs saisis à la main sont effacés
    monkeypatch.setattr(mailbox, "tester", lambda: [])
    assistant.post("/bienvenue/boite", data={"provider": "gmail", "mail_address": "sam@gmail.com", "mail_password": "x"})
    s = get_settings()
    assert (s.imap_host, s.smtp_host, s.smtp_port) == ("imap.gmail.com", "smtp.gmail.com", 587)


def test_passer_l_etape(assistant):
    from app.api import bienvenue as B
    r = assistant.post("/bienvenue/boite", data={"action": "passer"}, follow_redirects=False)
    assert r.headers["location"].endswith("etape=connexions") and B.progress()["done"]["boite"]


# ───────────── Réglages → Connexions ─────────────

def test_reglages_boite_mail(env, monkeypatch):
    env("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcdabcdabcdabcd\n")
    c = TestClient(app)
    page = c.get("/reglages").text
    assert "Boîte mail" in page and "Tester la boîte mail" in page and 'placeholder="imap.gmail.com"' in page
    assert "Outlook / Hotmail : connexion Microsoft" in page
    monkeypatch.setattr(mailbox, "tester", lambda: [{"ok": True, "text": "Lecture : OK."}, {"ok": True, "text": "Arrivé."}])
    r = c.post("/reglages/tester/mail")
    assert "Lecture : OK. Arrivé." in r.text
    monkeypatch.setattr(mailbox, "tester", lambda: [{"ok": False, "text": "Lecture : refusée."}])
    assert "Échec du test : Lecture : refusée." in c.post("/reglages/tester/mail").text
