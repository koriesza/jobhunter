"""Onglet Réglages : écrit criteres.yaml, profil_maitre.json et .env sans les casser."""
import html
import json
from html.parser import HTMLParser

import pytest
import yaml
from fastapi.testclient import TestClient

from app import config
from app.api.main import app
from app.config import get_settings, load_criteres
from app.profile import get_profile


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def cfg_files():
    """Remet criteres.yaml et le profil de test dans leur état d'origine après chaque test."""
    d = get_settings().config_dir
    saved = {p: p.read_bytes() for p in (d / "criteres.yaml", d / "profil_maitre.json")}
    yield d
    for p, b in saved.items():
        p.write_bytes(b)
    get_profile.cache_clear()


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("# Mon fichier\nLLM_PROVIDER=mistral\nMISTRAL_API_KEY=cle-secrete-123\n"
                 "# --- Gmail ---\nGMAIL_ADDRESS=moi@gmail.com\nPOSTGRES_PASSWORD=pg\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", p)
    get_settings.cache_clear()
    yield p
    get_settings.cache_clear()


class _Form(HTMLParser):
    """Récupère les champs d'un <form action=…> tels qu'un navigateur les enverrait."""

    def __init__(self, action):
        super().__init__()
        self.action, self.inside, self.fields = action, False, []
        self._ta = self._sel = None
        self._opt = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
        if not self.inside:
            return
        if tag == "input" and a.get("name"):
            t = a.get("type", "text")
            if t in ("checkbox", "radio") and "checked" not in a:
                return
            if t in ("submit", "button"):
                return
            self.fields.append((a["name"], a.get("value", "on" if t == "checkbox" else "")))
        elif tag == "textarea" and a.get("name"):
            self._ta = [a["name"], ""]
        elif tag == "select":
            self._sel = a.get("name")
        elif tag == "option" and self._sel and "selected" in a:
            self.fields.append((self._sel, a.get("value", "")))

    def handle_data(self, data):
        if self._ta is not None:
            self._ta[1] += data

    def handle_endtag(self, tag):
        if tag == "textarea" and self._ta is not None:
            v = self._ta[1]
            self.fields.append((self._ta[0], v[1:] if v.startswith("\n") else v))
            self._ta = None
        elif tag == "select":
            self._sel = None
        elif tag == "form":
            self.inside = False


def form_of(client, action):
    url = "/profil" if action == "/reglages/profil" else "/recherche" if action.endswith("/recherche") else "/reglages"
    page = client.get(url).text
    f = _Form(action)
    f.feed(page)
    assert f.fields, f"formulaire {action} introuvable"
    return [(k, html.unescape(v)) for k, v in f.fields]


def _data(fields):
    """Liste (nom, valeur) -> dict accepté par le client de test (ordre et champs répétés gardés)."""
    out = {}
    for k, v in fields:
        out.setdefault(k, []).append(v)
    return out


def _set(fields, name, value):
    return [(k, value if k == name else v) for k, v in fields]


def test_page_affiche_les_onglets(client, env_file):
    r = client.get("/reglages")
    assert r.status_code == 200
    for t in ("Fonctionnalités", "Notation", "Sources", "Envoi", "Connexions", "Avancé"):
        assert f">{t}<" in r.text
    assert 'id="profil"' not in r.text and 'id="recherche"' not in r.text      # ont leur propre page
    assert "<h1>Mon profil</h1>" in client.get("/profil").text and 'action="/reglages/profil"' in client.get("/profil").text
    assert "<h1>Ma recherche</h1>" in client.get("/recherche").text
    assert client.get("/reglages?ok=profil", follow_redirects=False).headers["location"] == "/profil?ok=profil"
    assert "cle-secrete-123" not in r.text          # un secret n'est jamais renvoyé au navigateur
    assert "remplie" in r.text


def test_tous_les_formulaires_se_renvoient_sans_rien_changer(client, cfg_files, env_file):
    before_c, before_p = load_criteres(), json.loads((cfg_files / "profil_maitre.json").read_text(encoding="utf-8"))
    for action in ("/reglages/criteres/recherche", "/reglages/criteres/notation",
                   "/reglages/criteres/sources", "/reglages/criteres/envoi", "/reglages/profil"):
        r = client.post(action, data=_data(form_of(client, action)), follow_redirects=False)
        assert r.status_code == 303, (action, r.text[r.text.find("Rien n"):][:400])
    assert load_criteres() == before_c
    after_p = json.loads((cfg_files / "profil_maitre.json").read_text(encoding="utf-8"))
    assert after_p == before_p | {"valide": bool(before_p.get("valide"))}


def test_recherche_modifiee_et_commentaires_gardes(client, cfg_files):
    fields = _set(form_of(client, "/reglages/criteres/recherche"), "postes_cibles", "Growth Manager\nHead of Ops\n")
    fields = _set(fields, "zones_acceptees", "Rennes\n35\nremote")
    r = client.post("/reglages/criteres/recherche", data=_data(fields), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/recherche?ok=recherche")
    c = load_criteres()
    assert c["postes_cibles"] == ["Growth Manager", "Head of Ops"]
    assert c["localisation"]["zones_acceptees"] == ["Rennes", "35", "remote"]   # "35" reste du texte
    text = (cfg_files / "criteres.yaml").read_text(encoding="utf-8")
    assert "# Critères de recherche" in text and "# Poids de chaque dimension" in text
    assert "Critères de recherche enregistrés" in client.get(r.headers["location"]).text


def test_poids_faux_refuses(client, cfg_files):
    before = (cfg_files / "criteres.yaml").read_text(encoding="utf-8")
    fields = _set(form_of(client, "/reglages/criteres/notation"), "poids_salaire", "40")
    r = client.post("/reglages/criteres/notation", data=_data(fields))
    assert r.status_code == 400 and "totaliser 100" in r.text
    assert (cfg_files / "criteres.yaml").read_text(encoding="utf-8") == before


def test_yaml_brut_invalide_refuse_puis_restauration(client, cfg_files):
    before = (cfg_files / "criteres.yaml").read_text(encoding="utf-8")
    r = client.post("/reglages/avance/criteres", data={"contenu": "postes_cibles: [oups\n"})
    assert r.status_code == 400 and "YAML illisible" in r.text and "oups" in r.text   # le texte saisi est gardé
    assert (cfg_files / "criteres.yaml").read_text(encoding="utf-8") == before

    modif = before.replace("seuil_acceptation: 70", "seuil_acceptation: 55")
    assert client.post("/reglages/avance/criteres", data={"contenu": modif}, follow_redirects=False).status_code == 303
    assert load_criteres()["scoring"]["seuil_acceptation"] == 55

    from app.reglages import list_backups
    b = next(x for x in list_backups() if x["nom"] == "criteres.yaml")
    assert client.post("/reglages/restaurer", data={"fichier": b["fichier"]}, follow_redirects=False).status_code == 303
    assert load_criteres()["scoring"]["seuil_acceptation"] == 70
    assert client.post("/reglages/restaurer", data={"fichier": "../../.env"}).status_code == 400


def test_connexions_env(client, env_file):
    fields = form_of(client, "/reglages/connexions")
    assert ("MISTRAL_API_KEY", "") in fields                       # champ secret vide = inchangé
    fields = _set(fields, "LLM_PROVIDER", "gemini")
    fields = _set(fields, "GEMINI_API_KEY", "nouvelle cle")
    assert ("MAIL_ADDRESS", "moi@gmail.com") in fields and ("MAIL_PROVIDER", "gmail") in fields   # ancien GMAIL_ADDRESS
    assert ("IMAP_HOST", "") in fields                             # serveurs de Gmail implicites, jamais recopiés
    fields = _set(fields, "MAIL_PASSWORD", "abcd efgh ijkl mnop")
    r = client.post("/reglages/connexions", data=_data(fields), follow_redirects=False)
    assert r.status_code == 303
    text = env_file.read_text(encoding="utf-8")
    assert "# Mon fichier" in text and "# --- Gmail ---" in text and "POSTGRES_PASSWORD=pg" in text
    assert "MISTRAL_API_KEY=cle-secrete-123" in text
    assert 'GEMINI_API_KEY="nouvelle cle"' in text
    s = get_settings()                                              # relu sans redémarrage
    assert s.llm_provider == "gemini" and s.gemini_api_key == "nouvelle cle"
    assert s.mail_password == "abcdefghijklmnop" and s.mail_address == "moi@gmail.com"
    assert "IMAP_HOST" not in text and s.imap_host == "imap.gmail.com"

    fields = form_of(client, "/reglages/connexions") + [("clear_MISTRAL_API_KEY", "1")]
    assert client.post("/reglages/connexions", data=_data(fields), follow_redirects=False).status_code == 303
    assert get_settings().mistral_api_key == ""


class _FormNames(HTMLParser):
    """Tous les noms de champs présents dans <form action=…>, cases décochées comprises."""

    def __init__(self, action):
        super().__init__()
        self.action, self.inside, self.names = action, False, set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
        elif self.inside and tag in ("input", "select", "textarea") and a.get("name") and not a.get("form"):
            self.names.add(a["name"])

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


def test_connexions_tous_les_champs_env_et_firecrawl(client, env_file):
    from app.reglages import ENV_FIELDS

    parser = _FormNames("/reglages/connexions")
    parser.feed(client.get("/reglages").text)
    attendues = {k for k, *_ in ENV_FIELDS} - {"TELEGRAM_BOT_TOKEN"}
    assert attendues <= parser.names
    assert "TELEGRAM_BOT_TOKEN" not in parser.names

    fields = _set(form_of(client, "/reglages/connexions"), "FIRECRAWL_API_KEY", "fc-test-123")
    r = client.post("/reglages/connexions", data=_data(fields), follow_redirects=False)
    assert r.status_code == 303
    assert "FIRECRAWL_API_KEY=fc-test-123" in env_file.read_text(encoding="utf-8")
    assert get_settings().firecrawl_api_key == "fc-test-123"


def test_profil_modifie_ajout_experience(client, cfg_files):
    fields = form_of(client, "/reglages/profil")
    fields = _set(fields, "titre", "Growth & automatisation")
    fields += [("exp-nX-poste", "Consultant"), ("exp-nX-entreprise", "Freelance"), ("exp-nX-debut", "2026-12"),
               ("exp-nX-r-nY-texte", "Automatisé la facturation de 3 artisans"), ("exp-nX-r-nY-tags", "n8n, Make")]
    r = client.post("/reglages/profil", data=_data(fields), follow_redirects=False)
    assert r.status_code == 303, r.text[:2000]
    p = get_profile()
    assert p.titre == "Growth & automatisation"
    new = p.experiences[-1]
    assert new.entreprise == "Freelance" and new.realisations[0].tags == ["n8n", "Make"]
    ids = [r.id for e in p.experiences for r in e.realisations]
    assert len(ids) == len(set(ids))                                # identifiant neuf, sans doublon


def test_profil_incomplet_refuse(client, cfg_files):
    before = (cfg_files / "profil_maitre.json").read_text(encoding="utf-8")
    fields = _set(form_of(client, "/reglages/profil"), "id_email", "pas-un-email")
    r = client.post("/reglages/profil", data=_data(fields))
    assert r.status_code == 400 and "Rien n'a été enregistré" in html.unescape(r.text)
    assert (cfg_files / "profil_maitre.json").read_text(encoding="utf-8") == before


def test_criteres_relus_a_chaud(cfg_files):
    """Les agents relisent criteres.yaml à chaque analyse : un enregistrement sert tout de suite."""
    from app import reglages as R
    R.update_criteres({("envoi_automatique", "max_par_jour"): 2})
    from app.agents.autopilot import load_criteres as lc
    assert lc()["envoi_automatique"]["max_par_jour"] == 2
    assert yaml.safe_load((cfg_files / "criteres.yaml").read_text(encoding="utf-8"))["envoi_automatique"]["max_par_jour"] == 2


# ───────────────────────── Menu du profil et photo ─────────────────────────

def test_photo_de_profil(client):
    import io
    from PIL import Image
    from app.api.reglages_web import photo_path
    from app.db import init_db
    init_db()
    photo_path().unlink(missing_ok=True)
    page = client.get("/").text
    assert 'data-menu' in page and 'href="/profil"' in page and 'href="/recherche"' in page and "/profil/photo?v=" not in page
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), (200, 30, 30)).save(buf, "JPEG")
    r = client.post("/profil/photo", files={"photo": ("moi.jpg", buf.getvalue(), "image/jpeg")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/profil?ok=photo"
    assert Image.open(photo_path()).size == (512, 512)                  # recadrée en carré
    assert "/profil/photo?v=" in client.get("/").text and "Photo enregistrée" in client.get("/profil?ok=photo").text
    assert client.get("/profil/photo").headers["content-type"] == "image/png"
    r = client.post("/profil/photo", files={"photo": ("cv.pdf", b"%PDF-1.4 pas une image", "application/pdf")})
    assert r.status_code == 400 and "pas une image lisible" in html.unescape(r.text)
    client.post("/profil/photo/supprimer")
    assert not photo_path().exists() and client.get("/profil/photo").status_code == 404
