"""Lot 2 « assistant-demarrage » (essai 2) : installation neuve sans rien de pré-rempli (les valeurs
d'exemple ne s'affichent qu'en placeholder, jamais en value), VIE depuis l'assistant, libellé
« mot de passe d'application » de Gmail, et aucune recherche tant que les postes ne sont pas choisis."""
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api.main import app
from app.config import (criteres_exemple, enregistrer_choix_exemple, get_settings, load_criteres,
                        postes_cibles_non_choisis, valeur_ou_exemple)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def install_neuve(tmp_path, monkeypatch):
    """Installation neuve isolée : config_dir ne contient au départ que criteres.example.yaml et
    profil_maitre.example.json (copiés depuis config/) ; data_dir et .env sont vides."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    shutil.copy(ROOT / "config" / "criteres.example.yaml", cfg / "criteres.example.yaml")
    shutil.copy(ROOT / "config" / "profil_maitre.example.json", cfg / "profil_maitre.example.json")
    data = tmp_path / "data"
    data.mkdir()
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", env)
    monkeypatch.setenv("CONFIG_DIR", str(cfg))
    monkeypatch.setenv("DATA_DIR", str(data))
    get_settings.cache_clear()
    from app.profile import get_profile
    get_profile.cache_clear()
    yield cfg, data
    get_settings.cache_clear()
    get_profile.cache_clear()


# ───────────────────────── 1. Installation neuve : fichier propre, aucune recherche ─────────────────────────

def test_install_neuve_fichier_propre_et_aucune_recherche(install_neuve, monkeypatch):
    from app import progress
    from app.worker import tasks
    import app.agents.alerts as alerts

    def interdit(*a, **k):
        raise AssertionError("une collecte a été appelée alors que postes_cibles n'est pas choisi")

    monkeypatch.setattr(tasks, "run_sourcing", interdit)
    monkeypatch.setattr(tasks, "_complete_partial_offers", interdit)
    monkeypatch.setattr(alerts, "run_alert_sourcing", interdit)
    progress.finish()                                   # pas de recherche en cours d'un autre test

    cfg = install_neuve[0]
    assert not (cfg / "criteres.yaml").exists()
    c = load_criteres()                                 # premier lancement : crée le fichier propre
    assert (cfg / "criteres.yaml").exists()
    assert c["postes_cibles"] == [] and c["titres_proches"] == []
    assert c["localisation"]["villes"] == [] and c["localisation"]["rayons_km"] == {}
    for nom in ("france_travail", "jooble", "adzuna", "himalayas", "jobicy", "vie"):
        assert c["sourcing"][nom]["mots_cles"] == [], nom
    assert postes_cibles_non_choisis(c) is True
    assert tasks.source_all() == 0
    assert tasks.source_alerts() == 0


# ───────────────────────── 2. Aucune valeur d'exemple en value, seulement en placeholder ─────────────────────────

# Contenus du profil d'exemple (config/profil_maitre.example.json) et de criteres.example.yaml
INTERDITS = ["Growth Manager", "Head of Growth", "Traffic Manager", "Rennes", "marketing digital",
            "Camille", "Exemple", "camille.exemple@mail.fr", "Growth & Marketing Digital"]
PAGES = ["/bienvenue?etape=recherche", "/bienvenue?etape=sources", "/bienvenue?etape=profil",
         "/reglages", "/recherche", "/profil"]


class _Scan(HTMLParser):
    """Attributs value des <input>, contenu des <textarea> et attributs placeholder d'une page.

    Les <textarea name="contenu"> de l'onglet Avancé (édition du fichier brut) sont exclus : ils
    montrent le contenu du fichier lui-même (commentaires compris), ce ne sont pas des champs pré-remplis.
    """

    VOID = {"input", "br", "img", "hr", "meta", "link"}

    def __init__(self):
        super().__init__()
        self.values, self.textareas, self.placeholders = [], {}, []
        self._ta, self._ta_name = None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and "value" in a:
            self.values.append(a["value"])
        if "placeholder" in a:
            self.placeholders.append(a["placeholder"])
        if tag == "textarea":
            self._ta_name, self._ta = a.get("name"), []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self._ta is not None:
            self._ta.append(data)

    def handle_endtag(self, tag):
        if tag == "textarea" and self._ta is not None:
            if self._ta_name != "contenu":
                self.textareas[self._ta_name] = "".join(self._ta)
            self._ta = self._ta_name = None


def _scan(client):
    values, textareas, placeholders = [], {}, []
    for url in PAGES:
        r = client.get(url)
        assert r.status_code == 200, url
        s = _Scan()
        s.feed(r.text)
        values += s.values
        textareas.update(s.textareas)
        placeholders += s.placeholders
    return values, textareas, placeholders


def test_aucune_valeur_d_exemple_en_value(install_neuve):
    from app.db import init_db
    init_db()
    client = TestClient(app)
    cfg = install_neuve[0]

    # Installation neuve : le premier chargement crée un criteres.yaml propre, rien n'est pré-rempli
    load_criteres()
    values, textareas, _ = _scan(client)
    for v in values:
        assert not any(x in v for x in INTERDITS), v
    for nom, contenu in textareas.items():
        assert not any(x in contenu for x in INTERDITS), (nom, contenu)
    assert "stage" in textareas["exclusions_titre"]         # réglage protecteur = vraie valeur, gardée

    # Mise à jour d'une ancienne installation (criteres.yaml = copie de l'exemple) : les valeurs
    # d'exemple passent en placeholder (texte grisé), jamais en value
    shutil.copy(cfg / "criteres.example.yaml", cfg / "criteres.yaml")
    values, textareas, placeholders = _scan(client)
    for v in values:
        assert not any(x in v for x in INTERDITS), v
    for nom, contenu in textareas.items():
        assert not any(x in contenu for x in INTERDITS), (nom, contenu)
    assert "stage" in textareas["exclusions_titre"]
    assert textareas["postes_cibles"] == ""                 # textarea vide…
    assert any("Growth Manager" in p for p in placeholders)  # …et l'exemple en placeholder


# ───────────────────────── 3. VIE depuis l'assistant ─────────────────────────

def test_vie_depuis_l_assistant(install_neuve):
    from app import features as F
    load_criteres()
    client = TestClient(app)
    r = client.post("/bienvenue/sources", data={"vie_actif": "on", "vie_pays": "Allemagne\nCanada"},
                    follow_redirects=False)
    assert r.status_code == 303
    c = load_criteres()
    assert F.enabled("vie", c) is True
    assert c["sourcing"]["vie"]["pays"] == ["Allemagne", "Canada"]
    assert F.enabled("vie") is True                          # relu depuis le fichier
    r = client.post("/bienvenue/sources", data={"vie_pays": "Allemagne\nCanada"}, follow_redirects=False)
    assert r.status_code == 303
    c = load_criteres()
    assert F.enabled("vie", c) is False                      # interrupteur coupé
    assert c["sourcing"]["vie"]["pays"] == ["Allemagne", "Canada"]


# ───────────────────────── 4. Gmail : mot de passe d'application, bloc visible ─────────────────────────

class _Boite(HTMLParser):
    """Radio fournisseur cochée, champ mail_password et son état (caché par un ancêtre ?), libellé du champ."""

    VOID = {"input", "br", "img", "hr", "meta", "link"}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.gmail_checked = False
        self.mpwd_existe = False
        self.mpwd_cache = None
        self.label = None
        self._in_label = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name") == "provider" and a.get("value") == "gmail" and "checked" in a:
            self.gmail_checked = True
        if tag == "input" and a.get("name") == "mail_password":
            self.mpwd_existe = True
            self.mpwd_cache = any("hidden" in x for x in self.stack)   # un ancêtre a l'attribut hidden
        if tag == "label" and a.get("for") == "wz-mpwd":
            self._in_label, self.label = True, []
        if tag not in self.VOID:
            self.stack.append(a)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_data(self, data):
        if self._in_label and self.label is not None:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "label" and self._in_label:
            self._in_label = False
            self.label = "".join(self.label or [])
        if tag not in self.VOID and self.stack:
            self.stack.pop()


def test_gmail_mot_de_passe_d_application_visible(install_neuve):
    load_criteres()                                          # installation neuve : ni adresse ni mot de passe
    page = TestClient(app).get("/bienvenue?etape=boite").text
    b = _Boite()
    b.feed(page)
    assert b.gmail_checked                                   # la radio gmail est cochée
    assert b.mpwd_existe                                     # le champ mail_password existe
    assert b.mpwd_cache is False                             # aucun ancêtre n'a l'attribut hidden
    assert "Mot de passe d’application" in (b.label or "")


# ───────────────────────── 5. valeur_ou_exemple ─────────────────────────

def test_valeur_ou_exemple(install_neuve):
    ex = ["Growth Manager", "Responsable Marketing Digital"]
    assert valeur_ou_exemple(list(ex), ex, "postes_cibles") == ([], ex)     # identique à l'exemple -> placeholder
    enregistrer_choix_exemple("postes_cibles", "garde")
    assert valeur_ou_exemple(list(ex), ex, "postes_cibles") == (ex, [])     # identique mais « garde » -> valeurs
    assert valeur_ou_exemple(["Chef de projet digital"], ex, "postes_cibles") == (["Chef de projet digital"], [])
    assert valeur_ou_exemple([], ex, "postes_cibles") == ([], [])           # vide -> rien, pas de placeholder


# ───────────────────────── 6. Valider l'étape recherche avec les postes de l'exemple vaut choix ─────────────────────────

def test_save_recherche_avec_les_postes_de_l_exemple(install_neuve):
    load_criteres()                                          # fichier propre : postes vides
    assert postes_cibles_non_choisis(load_criteres()) is True
    ex = criteres_exemple()
    r = TestClient(app).post("/bienvenue/recherche",
                             data={"postes_cibles": "\n".join(ex["postes_cibles"]), "contrat_CDI": "accepte"},
                             follow_redirects=False)
    assert r.status_code == 303, r.text[:400]
    c = load_criteres()
    assert c["postes_cibles"] == ex["postes_cibles"]         # retapé à l'identique…
    assert postes_cibles_non_choisis(c) is False              # …vaut choix explicite : la recherche peut partir
