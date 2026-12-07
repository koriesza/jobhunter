"""Assistant de démarrage : ouverture au premier lancement, enregistrement de chaque étape, import du CV."""
import json

import pytest
from fastapi.testclient import TestClient

from app import config, cv_import
from app.api import bienvenue as B
from app.api.main import app
from app.config import get_settings, load_criteres, load_profil_raw
from app.profile import get_profile

CV = """Alex Martin — alex.martin@example.org — 06 11 22 33 44 — Rennes
Chef de projet digital
Expérience
2022-2025 Chef de projet web, Agence Kerweb, Rennes
- Refonte de 12 sites clients, délais tenus à 95 %
- Animation d'une équipe de 4 développeurs
2019-2022 Chargé de communication, Mairie de Vannes
- Lancement de la newsletter municipale : 8000 abonnés
Formation : Master Communication digitale, Université Rennes 2, 2019
Outils : WordPress, Figma, Jira. Langues : anglais B2."""


def extrait(**over) -> cv_import.CVExtrait:
    data = dict(prenom="Alex", nom="Martin", email="alex.martin@example.org", telephone="06 11 22 33 44", ville="Rennes",
                titre="Chef de projet digital", resume="Chef de projet web avec une expérience en communication publique.",
                experiences=[
                    dict(poste="Chef de projet web", entreprise="Agence Kerweb", lieu="Rennes", debut="2022", fin="2025",
                         realisations=[dict(texte="Refonte de 12 sites clients, délais tenus à 95 %", tags=["web"]),
                                       dict(texte="Animation d'une équipe de 4 développeurs", tags=["management"])]),
                    dict(poste="Chargé de communication", entreprise="Mairie de Vannes", debut="2019", fin="2022",
                         realisations=[dict(texte="Lancement de la newsletter municipale : 8000 abonnés", tags=["emailing"])])],
                formations=[dict(diplome="Master Communication digitale", etablissement="Université Rennes 2", annee="2019")],
                outils=["WordPress", "Figma", "Jira"], langues=[dict(langue="Anglais", niveau="B2")])
    data.update(over)
    return cv_import.CVExtrait.model_validate(data)


class FakeLLM:
    def __init__(self, *answers):
        self.answers, self.errors = list(answers), []

    def complete_json(self, system, user, schema, validate=None, temperature=0.2):
        for a in self.answers:                    # comme LLMClient : réessaie tant que la validation échoue
            errs = validate(a) if validate else []
            if not errs:
                return a
            self.errors.append(errs)
        raise AssertionError("aucune réponse valide")


@pytest.fixture
def first_launch(monkeypatch, tmp_path):
    """Installation neuve : profil d'exemple, assistant jamais passé, .env et config isolés."""
    d = get_settings().config_dir
    saved = {p: p.read_bytes() for p in (d / "criteres.yaml", d / "profil_maitre.json")}
    flag = get_settings().data_dir / "bienvenue.json"
    flag.unlink(missing_ok=True)
    choix = get_settings().data_dir / "choix_exemple.json"     # valider « Ce que tu cherches » l'écrit
    choix.unlink(missing_ok=True)
    env = tmp_path / ".env"
    env.write_text("LLM_PROVIDER=mistral\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_PATH", env)
    get_settings.cache_clear()
    yield env
    for p, b in saved.items():
        p.write_bytes(b)
    flag.write_text("{}", encoding="utf-8")
    choix.unlink(missing_ok=True)
    get_settings.cache_clear()
    get_profile.cache_clear()


def test_premier_lancement_ouvre_l_assistant(first_launch):
    from app.db import init_db
    init_db()
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/bienvenue"
    for step in B.STEP_IDS:
        page = c.get(f"/bienvenue?etape={step}")
        assert page.status_code == 200, step
    assert "Bienvenue dans JobHunter" in c.get("/bienvenue").text
    r = c.post("/bienvenue/terminer", follow_redirects=False)
    assert r.headers["location"] == "/"
    assert c.get("/", follow_redirects=False).status_code == 200


def test_terminer_refuse_les_redirections_externes(first_launch):
    r = TestClient(app).post("/bienvenue/terminer", data={"vers": "//exemple.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_recherche_enregistre_postes_villes_contrats(first_launch):
    r = TestClient(app).post("/bienvenue/recherche", data={
        "postes_cibles": "Chef de projet digital\nProduct Owner", "villes": "Nantes\nSaint-Herblain",
        "salaire_min": "32000", "full_remote": "1",
        "contrat_CDI": "accepte", "contrat_CDD": "accepte", "contrat_Stage": "refuse", "contrat_Freelance": "neutre"},
        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("etape=sources")
    c = load_criteres()
    assert c["postes_cibles"] == ["Chef de projet digital", "Product Owner"]
    assert c["localisation"]["villes"] == ["Nantes", "Saint-Herblain"]
    assert c["localisation"]["zones_acceptees"] == []     # la zone se déduit des villes (app/geo.py)
    assert c["contrat"]["acceptes"] == ["CDI", "CDD"] and c["contrat"]["refuses"] == ["Stage"]
    assert c["salaire"]["brut_annuel_min"] == 32000


def test_recherche_sans_poste_refusee(first_launch):
    r = TestClient(app).post("/bienvenue/recherche", data={"postes_cibles": "", "contrat_CDI": "accepte"})
    assert r.status_code == 400 and "au moins un poste" in r.text


def test_connexions_enregistre_et_teste(first_launch, monkeypatch):
    from app.api import reglages_web
    monkeypatch.setattr(reglages_web, "_test_llm", lambda: "L'IA répond (gemini:test).")
    r = TestClient(app).post("/bienvenue/connexions", data={"provider": "gemini", "api_key": "AIza-cle-de-test"})
    assert r.status_code == 200 and "IA répond (gemini:test)" in r.text
    env = first_launch.read_text(encoding="utf-8")
    assert "LLM_PROVIDER=gemini" in env and "GEMINI_API_KEY=AIza-cle-de-test" in env
    assert "LLM_MODEL_WRITER=gemini-flash-latest" in env


def test_garde_fou_chiffres_inventes():
    bad = extrait(experiences=[dict(poste="Chef de projet web", entreprise="Agence Kerweb",
                                    realisations=[dict(texte="Refonte de 40 sites clients")])])
    assert cv_import.invented_numbers(bad, CV)
    assert cv_import.invented_numbers(extrait(), CV) == []


def test_extraction_reessaie_puis_accepte():
    bad = extrait(resume="10 ans d'expérience en gestion de projet.")
    llm = FakeLLM(bad, extrait())
    out = cv_import.extract(CV, llm=llm)
    assert out.resume.startswith("Chef de projet web") and llm.errors


def test_profil_obtenu_valide_le_schema_et_n_est_pas_valide():
    from app.schemas import MasterProfile
    prof = cv_import.to_profile(extrait())
    MasterProfile.model_validate(prof)
    assert prof["valide"] is False
    ids = [r["id"] for e in prof["experiences"] for r in e["realisations"]]
    assert ids == ["r1", "r2", "r3"] and prof["reponses_types"] == {}


def test_import_cv_remplace_le_profil_d_exemple(first_launch, monkeypatch):
    monkeypatch.setattr(cv_import, "extract", lambda text, llm=None: extrait())
    c = TestClient(app)
    r = c.post("/bienvenue/cv", data={"texte": CV})
    assert r.status_code == 200 and "Parcours importé" in r.text
    p = load_profil_raw()
    assert p["identite"]["nom"] == "Martin" and p["valide"] is False
    assert not B.should_show()                    # profil réel : l'assistant ne s'impose plus
    r = c.post("/bienvenue/reponses", data={"pretentions_min": "32000", "pretentions_max": "38000",
                                            "disponibilite": "2027-01-04", "permis_b": "oui", "autorisation": ""},
               follow_redirects=False)
    assert r.status_code == 303
    rt = load_profil_raw()["reponses_types"]
    assert rt["pretentions_min"] == 32000 and rt["permis_b"] is True and rt["autorisation_travail_france"] is None


def test_cv_trop_court_refuse(first_launch):
    r = TestClient(app).post("/bienvenue/cv", data={"texte": "Alex Martin"})
    assert r.status_code == 400 and "trop court" in r.text


def test_valeurs_d_exemple_non_preremplies(first_launch):
    import shutil
    from pathlib import Path
    d = get_settings().config_dir
    shutil.copy(Path(__file__).resolve().parent.parent / "config" / "criteres.example.yaml", d / "criteres.example.yaml")
    shutil.copy(d / "criteres.example.yaml", d / "criteres.yaml")
    try:
        page = TestClient(app).get("/bienvenue?etape=recherche").text
        assert ">Growth Manager" not in page and "Aucun poste" not in page
        assert "Aucun poste visé" in TestClient(app).get("/bienvenue?etape=fin").text
    finally:
        (d / "criteres.example.yaml").unlink()


def test_assistant_propose_chatgpt(first_launch, monkeypatch):
    from app.api import reglages_web
    page = TestClient(app).get("/bienvenue?etape=connexions").text
    assert "ChatGPT (OpenAI)" in page and "platform.openai.com/api-keys" in page
    monkeypatch.setattr(reglages_web, "_test_llm", lambda: "L'IA répond (openai:gpt-6-luna).")
    TestClient(app).post("/bienvenue/connexions", data={"provider": "openai", "api_key": "sk-test-123456"})
    env = first_launch.read_text(encoding="utf-8")
    assert "LLM_PROVIDER=openai" in env and "OPENAI_API_KEY=sk-test-123456" in env
    assert "LLM_MODEL_SCORER=gpt-6-luna" in env and "LLM_MODEL_WRITER=gpt-6.1-terra" in env


def test_client_openai_appelle_chat_completions(monkeypatch):
    import httpx
    from pydantic import BaseModel

    from app.llm import LLMClient

    class Ping(BaseModel):
        ok: bool

    seen = {}

    def fake_post(self, url, headers=None, json=None, **kw):
        seen.update(url=url, headers=headers, body=json)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    s = get_settings().model_copy(update={"llm_provider": "openai", "openai_api_key": "sk-abc"})
    out = LLMClient(model="gpt-6-luna", settings=s).complete_json("système", "test", Ping)
    assert out.ok is True
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer sk-abc"
    assert seen["body"]["response_format"] == {"type": "json_object"} and "temperature" not in seen["body"]


def test_changer_de_fournisseur_sans_cle_refuse(first_launch):
    r = TestClient(app).post("/bienvenue/connexions", data={"provider": "openai", "api_key": ""})
    assert r.status_code == 400 and "Colle ta clé ChatGPT (OpenAI)" in r.text
    assert "LLM_PROVIDER=openai" not in first_launch.read_text(encoding="utf-8")


# ───────────────────────── « Qui tu es » : tout ce qu'il faut pour un CV ─────────────────────────

IDENT = {"prenom": "Sam", "nom": "Durand", "date_naissance": "2000-05-12", "afficher_age": "1",
         "email": "sam.durand@example.org", "telephone": "06 00 00 00 00", "ville": "Rennes",
         "linkedin": "https://www.linkedin.com/in/sam-durand", "portfolio": "", "titre": "Automatisation IA | Marketing digital",
         "langues": "Français : langue maternelle\nAnglais : B2\nEspagnol (notions)", "centres_interet": "Course à pied\nJeux de stratégie",
         "permis_b": "oui"}


def test_parse_langues():
    assert B.parse_langues("Anglais : B2\nEspagnol (notions)\nAllemand - A2\nItalien") == [
        {"langue": "Anglais", "niveau": "B2"}, {"langue": "Espagnol", "niveau": "notions"},
        {"langue": "Allemand", "niveau": "A2"}, {"langue": "Italien", "niveau": ""}]


def test_identite_cree_le_profil_puis_l_import_la_garde(first_launch, monkeypatch):
    c = TestClient(app)
    page = c.get("/bienvenue?etape=profil").text
    assert "Qui tu es" in page and "Date de naissance" in page and "il manque encore" in page
    r = c.post("/bienvenue/identite", data=IDENT)
    assert r.status_code == 200 and "Tes informations sont enregistrées" in r.text
    p = load_profil_raw()
    assert p["identite"]["nom"] == "Durand" and p["identite"]["date_naissance"] == "2000-05-12"
    assert p["experiences"] == [] and p["valide"] is False and p["reponses_types"]["permis_b"] is True
    assert p["langues"][1] == {"langue": "Anglais", "niveau": "B2"} and p["centres_interet"] == ["Course à pied", "Jeux de stratégie"]
    assert not B.should_show()
    # ce qu'il reste à faire pour un CV complet : le parcours
    assert "Au moins une expérience" in r.text and "Ta formation" in r.text and "Prénom —" not in r.text

    # import du CV ensuite : le parcours arrive, ton identité et tes langues saisies sont gardées
    monkeypatch.setattr(cv_import, "extract", lambda text, llm=None: extrait())
    r = c.post("/bienvenue/cv", data={"texte": CV})
    p = load_profil_raw()
    assert p["identite"]["nom"] == "Durand" and p["identite"]["telephone"] == "06 00 00 00 00"
    assert p["titre"] == "Automatisation IA | Marketing digital" and len(p["langues"]) == 3
    assert len(p["experiences"]) == 2 and p["centres_interet"] == ["Course à pied", "Jeux de stratégie"]
    assert "Tout ce qu’il faut pour un CV complet" in c.get("/bienvenue?etape=fin").text or \
        "pour un CV complet" in c.get("/bienvenue?etape=fin").text


def test_identite_refusee_si_incomplete(first_launch):
    c = TestClient(app)
    assert "titre de ton CV" in c.post("/bienvenue/identite", data=IDENT | {"titre": ""}).text
    assert "Date de naissance" in c.post("/bienvenue/identite", data=IDENT | {"date_naissance": "1850-01-01"}).text
    assert load_profil_raw()["identite"]["nom"] == "Exemple"            # rien n'a été écrit


def test_cv_affiche_age_permis_et_centres_d_interet(first_launch):
    from app.pdf.render import render_cv_html
    from app.profile import age
    from app.schemas import TailoredCV
    from tests.test_writer import GOOD_CV
    prof = get_profile().model_copy(deep=True)
    prof.identite.date_naissance = "2000-05-12"
    prof.reponses_types.permis_b = True
    prof.centres_interet = ["Course à pied"]
    html = render_cv_html(prof, TailoredCV.model_validate(GOOD_CV))
    assert f"{age('2000-05-12')} ans" in html and "Permis B" in html and "Centres d’intérêt" in html
    prof.identite.afficher_age = False
    assert " ans</span>" not in render_cv_html(prof, TailoredCV.model_validate(GOOD_CV))
    assert "years old" in render_cv_html(prof.model_copy(update={"identite": prof.identite.model_copy(update={"afficher_age": True})}),
                                         TailoredCV.model_validate(GOOD_CV), "en")


# ───────────────────────── Sans IA : l'étape se passe, JobHunter se contente de collecter ─────────────────────────

def test_etape_ia_facultative_avec_confirmation(first_launch):
    c = TestClient(app)
    page = c.get("/bienvenue?etape=connexions").text
    assert "Continuer sans IA" in page and 'id="sans-ia"' in page and "Ce que tu perds" in page
    assert 'data-key-saved hidden' in page                       # pas de faux « déjà enregistrée »
    r = c.post("/bienvenue/connexions", data={"provider": "gemini", "api_key": "", "sans_ia": "1"}, follow_redirects=False)
    assert r.status_code == 303 and "etape=recherche" in r.headers["location"]
    assert first_launch.read_text(encoding="utf-8") == "LLM_PROVIDER=mistral\n"   # rien de changé dans .env


def test_badge_cle_enregistree_vraiment_cache():
    css = (config.ROOT / "app" / "api" / "templates" / "ui.css").read_text(encoding="utf-8")
    assert ".tag[hidden]" in css


def test_avec_une_cle_pas_de_fenetre_sans_ia(first_launch, monkeypatch):
    first_launch.write_text("LLM_PROVIDER=gemini\nGEMINI_API_KEY=AIza-test\n", encoding="utf-8")
    page = TestClient(app).get("/bienvenue?etape=connexions").text
    assert 'id="sans-ia"' not in page and "data-key-saved hidden" not in page


def test_sans_ia_les_offres_attendent_sans_erreur(first_launch, monkeypatch):
    from app.agents import inbox
    from app.llm import LLMClient, configured
    from app.worker import tasks
    assert not configured()
    monkeypatch.setattr(tasks, "score_offer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("appel IA")))
    assert tasks.pipeline.run(1) is None and tasks.process_pending.run() == 0 and tasks.spontaneous_tick.run() == 0
    monkeypatch.setattr(LLMClient, "complete_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("appel IA")))
    m = inbox.Mail(message_id="<a@b>", sender="rh@kerlab.fr", sender_name="RH", subject="Votre candidature",
                   body="Nous ne donnerons pas suite à votre candidature.")
    assert "mots-clés" in inbox.classify(m, offer=None).resume
    (get_settings().data_dir / "bienvenue.json").write_text("{}", encoding="utf-8")   # assistant terminé
    page = TestClient(app).get("/").text
    assert "Pas d’IA branchée" in page and "/reglages#connexions" in page


# ───────────────────────── « Tes sources d'offres » : Gmail, alertes, entreprises, notifications ─────────────────────────

class FakeIMAP:
    """Gmail simulé : 2 alertes LinkedIn dans la boîte, 1 alerte Indeed dans le Spam."""
    found = {("INBOX", "linkedin.com"): b"4 9", ("[Gmail]/Spam", "indeed.com"): b"12"}

    def __init__(self):
        self.box = None

    def login(self, user, pwd):
        assert pwd == "abcdabcdabcdabcd"

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"']

    def select(self, box, readonly=False):
        self.box = box.strip('"')
        return "OK", [b"1"]

    def search(self, charset, *crit):
        return "OK", [self.found.get((self.box, crit[-1].strip('"')), b"")]

    def logout(self):
        pass


def test_etape_sources_liens_prets(first_launch):
    from app import reglages as R
    R.update_criteres({("postes_cibles",): ["Growth Manager"], ("localisation", "villes"): ["Rennes"]})
    c = TestClient(app)
    page = c.get("/bienvenue?etape=sources").text
    assert "Tes sources d’offres" in page and "Ta boîte : " in page and 'href="/bienvenue?etape=boite"' in page
    assert "mot de passe d’application" not in page                   # la boîte se choisit à l'étape 2
    assert "https://www.linkedin.com/jobs/search/?keywords=Growth+Manager&amp;location=Rennes" in page
    assert "fr.indeed.com/jobs?q=Growth+Manager" in page and "« Rediriger »" in page and "Vérifier mes alertes" in page
    assert 'name="mail_address"' not in c.get("/bienvenue?etape=connexions").text   # la boîte a quitté l'étape IA


def test_sources_enregistre_entreprises_et_notifications(first_launch):
    c = TestClient(app)
    r = c.post("/bienvenue/sources", data={"entreprises_cibles": "Doctolib\nhttps://jobs.kerlab.fr", "discord_webhook_url": "https://exemple.org/x"})
    assert r.status_code == 400 and "webhook Discord invalide" in r.text
    r = c.post("/bienvenue/sources", data={"entreprises_cibles": "Doctolib\nhttps://jobs.kerlab.fr"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("etape=profil")
    assert load_criteres()["sourcing"]["entreprises_cibles"] == ["Doctolib", "https://jobs.kerlab.fr"]
    assert "NOTIFY_BY_EMAIL=false" in first_launch.read_text(encoding="utf-8")
    r = c.post("/bienvenue/sources", data={"notify_by_email": "1"}, follow_redirects=False)
    env = first_launch.read_text(encoding="utf-8")
    assert r.status_code == 303 and "NOTIFY_BY_EMAIL=true" in env and "MAIL_" not in env


def test_verifier_mes_alertes(first_launch):
    first_launch.write_text("MAIL_PROVIDER=gmail\nMAIL_ADDRESS=sam@gmail.com\nMAIL_PASSWORD=abcdabcdabcdabcd\n", encoding="utf-8")
    res = B.verify_alerts(imap_factory=FakeIMAP)
    rows = {r["label"]: (r["inbox"], r["spam"]) for r in res["rows"]}
    assert rows["LinkedIn"] == (2, 0) and rows["Indeed"] == (0, 1) and rows["APEC"] == (0, 0)
    assert res["sites_ok"] == 2 and res["spam"] == 1
    c = TestClient(app)
    page = c.get("/bienvenue?etape=sources").text
    assert "<b>LinkedIn</b> : 2 alertes" in page and "dont 1 dans le Spam" in page and "aucune pour l’instant" in page
    assert "Alertes emploi reçues de 2 sites" in c.get("/bienvenue?etape=fin").text


def test_verifier_sans_boite_message_clair(first_launch):
    r = TestClient(app).post("/bienvenue/alertes/verifier", data={})
    assert r.status_code == 200 and "Ta boîte mail n&#39;est pas encore connectée" in r.text


# ───────────────────────── « Profil complété à X % » ─────────────────────────

def test_avancement_du_demarrage(first_launch, monkeypatch):
    from app import reglages as R
    (get_settings().data_dir / "bienvenue_etapes.json").unlink(missing_ok=True)
    R.update_criteres({("sourcing", "entreprises_cibles"): []})
    exemple = {"postes_cibles": list(load_criteres()["postes_cibles"])}      # installation neuve : postes d'exemple
    monkeypatch.setattr(B, "_example_criteres", lambda: exemple)
    flag = get_settings().data_dir / "bienvenue.json"
    p = B.progress()
    assert p["pct"] == 0 and len(p["restantes"]) == 6
    c = TestClient(app)
    flag.write_text("{}", encoding="utf-8")                  # assistant passé : on arrive sur le tableau de bord
    page = c.get("/").text
    assert "Profil complété à 0 %" in page and "Continuer le démarrage" in page
    c.post("/bienvenue/connexions", data={"provider": "gemini", "sans_ia": "1"})      # IA écartée, en connaissance de cause
    assert B.progress()["pct"] == 33                                                  # Bienvenue + Ton IA
    R.update_criteres({("postes_cibles",): ["Chargé de veille unique"]})
    first_launch.write_text(first_launch.read_text(encoding="utf-8") + "GMAIL_ADDRESS=sam@gmail.com\nGMAIL_APP_PASSWORD=abcd\n",     # anciens noms : encore lus
                            encoding="utf-8")
    p = B.progress()
    assert p["pct"] == 83 and p["restantes"] == [("profil", "Ton profil")]             # boîte, recherche, sources
    assert "Profil complété à 83 %" in c.get("/bienvenue?etape=sources").text
    monkeypatch.setattr(B, "profile_is_example", lambda p=None: False)
    page = c.get("/").text
    assert B.progress()["pct"] == 100 and "Continuer le démarrage" not in page   # bandeau parti
    assert "Profil complété à 100 %" in page                                     # reste visible dans le menu du profil
