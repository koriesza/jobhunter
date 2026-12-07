"""Lot 3 — tri-offres : stage/alternance détectés dans l'annonce (hors titre), lecture Workday (CXS),
compétences composées prouvées par le profil (« B2B SaaS »), « working student » exclu du titre,
migration de criteres.yaml (working student ajouté après werkstudent)."""
import json
from pathlib import Path

import httpx
import yaml

from app import ats, type_contrat
from app.agents import workday
from app.agents.scorer import ScorerAgent
from app.agents.sourcer import html_to_text, title_excluded
from app.config import load_criteres
from app.models import Offer
from app.schemas import MasterProfile
from tests.conftest import FakeLLM

FIXTURE = Path(__file__).parent / "fixtures" / "workday_stage_bdf.json"
URL_304 = ("https://bdf.wd103.myworkdayjobs.com/recrutement-banque-de-france/job/PARIS/"
           "Automatisation-IA-de-process-en-Cyberscurit-H-F_JR101806")
URL_CXS = ("https://bdf.wd103.myworkdayjobs.com/wday/cxs/bdf/recrutement-banque-de-france/job/PARIS/"
           "Automatisation-IA-de-process-en-Cyberscurit-H-F_JR101806")
TITRE_304 = "Automatisation IA de process en Cybersécurité H/F"


def _fixture_description() -> str:
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return html_to_text(d["jobPostingInfo"]["jobDescription"])


def _offer_304(description: str, titre: str = TITRE_304) -> Offer:
    return Offer(
        source="jooble", external_id="bdf-jr101806", url=URL_304, apply_url=URL_304,
        title=titre, company="Banque de France", location="Paris",
        contract_type=None, description=description,
        content_hash=Offer.compute_hash("Banque de France", titre, "Paris"),
    )


# ───────────────────────── 1. Détection dans le texte ─────────────────────────

def test_detecter_indices_forts():
    d = type_contrat.detecter(_fixture_description())
    assert d is not None and d[0] == "Stage" and "stage" in d[1]
    assert type_contrat.detecter("CDI. Vous encadrerez nos stagiaires et alternants.") is None
    assert type_contrat.detecter("Pas d’alternance possible.") is None
    d = type_contrat.detecter("Type de contrat : Alternance (rythme 3 semaines / 1 semaine)")
    assert d is not None and d[0] == "Alternance"
    d = type_contrat.detecter("6-month internship in Berlin")
    assert d is not None and d[0] == "Stage"
    assert type_contrat.detecter("CDD de 6 mois") is None
    # prérequis de CDI juniors : un mot isolé ne suffit jamais
    assert type_contrat.detecter("Vous avez réalisé un stage de fin d'études de 6 mois. CDI.") is None
    assert type_contrat.detecter("Vous encadrerez deux personnes en alternance.") is None


def test_normaliser_champ_structure():
    assert type_contrat.normaliser("Intern") == type_contrat.normaliser("INTERNSHIP") == "Stage"
    assert type_contrat.normaliser("Apprentissage") == "Alternance"
    assert type_contrat.normaliser("Full-time") is None          # inchangé : pas « Stage »
    assert type_contrat.normaliser("CDI") is None


# ───────────────────────── 2. Filtre dur du Scorer ─────────────────────────

def test_filtre_dur_contrat_detecte_dans_l_annonce():
    agent = ScorerAgent(llm=FakeLLM([]), criteres=load_criteres())
    raison = agent.hard_filters(_offer_304(_fixture_description()))
    assert raison is not None and raison.startswith("Contrat refusé (Stage")
    # même offre, annonce de CDI neutre : aucune raison liée au contrat
    o = _offer_304("CDI. Rattaché au RSSI, vous participez à la supervision du SOC et aux comités de pilotage.")
    r = agent.hard_filters(o)
    assert r is None or not r.startswith("Contrat refusé")


# ───────────────────────── 3. Workday (API CXS) ─────────────────────────

def test_cxs_url():
    assert workday.cxs_url(URL_304) == URL_CXS
    assert workday.cxs_url(
        "https://bdf.wd103.myworkdayjobs.com/fr-FR/recrutement-banque-de-france/job/PARIS/"
        "Automatisation-IA-de-process-en-Cyberscurit-H-F_JR101806?foo=1#bar") == URL_CXS
    assert workday.cxs_url("https://example.org/offre") is None


def test_lire_avec_fixture():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=fixture)))
    champs = workday.lire(URL_304, client=client)
    assert champs is not None
    assert "Durée du stage" in champs["description"] and len(champs["description"]) > 300
    assert champs["title"] == TITRE_304 and champs["location"] == "PARIS"
    assert champs["contract_type"] is None                      # timeType vide
    assert champs["apply_url"] == URL_304


# ───────────────────────── 4. Compétences composées ─────────────────────────

def _profil_competences() -> MasterProfile:
    return MasterProfile.model_validate({
        "identite": {"prenom": "Jean", "nom": "Dupont", "email": "jean.dupont@example.fr"},
        "titre": "Growth Manager",
        "resume": "Growth dans des éditeurs de logiciels.",
        "experiences": [],
        "competences": {"hard": ["B2B", "SaaS", "TPE", "PME", "IA"], "outils": [], "soft": []},
    })


def test_proven_in_profile_competences_composees():
    p = _profil_competences()
    corpus = ats.profile_corpus(p)
    competences = ats.profile_skills(p)
    assert ats.proven_in_profile("B2B SaaS", corpus, competences)
    assert ats.proven_in_profile("TPE/PME", corpus, competences)
    assert ats.proven_in_profile("TPE-PME", corpus, competences)
    assert ats.proven_in_profile("AI", corpus, competences)
    assert not ats.proven_in_profile("Gestion de projet agile", corpus, competences)
    assert not ats.proven_in_profile("B2C SaaS", corpus, competences)


# ───────────────────────── 5. « Working student » exclu du titre ─────────────────────────

def test_working_student_exclu_du_titre():
    c = load_criteres()
    assert title_excluded("Working Student Marketing (m/w/d)", c)
    assert title_excluded("Marketing Intern - Working-Student", c)
    assert title_excluded("Growth (Working Student)", c)
    agent = ScorerAgent(llm=FakeLLM([]), criteres=c)
    o = _offer_304("CDI. Rattaché au RSSI, vous participez à la supervision du SOC.",
                   titre="Working Student Marketing (m/w/d)")
    raison = agent.hard_filters(o)
    assert raison is not None and raison.startswith("Titre exclu")


# ───────────────────────── 6. Migration criteres.yaml ─────────────────────────

def test_migration_ajoute_working_student_apres_werkstudent():
    from app import migration
    from app.config import get_settings

    src = Path(__file__).parent / "criteres_test.yaml"
    avant = [x for x in yaml.safe_load(src.read_text(encoding="utf-8"))["exclusions_titre"] if x != "working student"]
    text = src.read_text(encoding="utf-8").replace("  - working student\r\n", "").replace("  - working student\n", "")
    assert "working student" not in text
    path = get_settings().config_dir / "criteres.yaml"
    original = path.read_text(encoding="utf-8")
    try:
        path.write_text(text, encoding="utf-8")
        assert migration.migrer_criteres() is True
        apres = yaml.safe_load(path.read_text(encoding="utf-8"))["exclusions_titre"]
        i = avant.index("werkstudent")
        assert apres == avant[:i + 1] + ["working student"] + avant[i + 1:]
        assert apres[:2] == ["stage", "stagiaire"]
        assert migration.migrer_criteres() is False               # déjà à jour : aucun effet
    finally:
        path.write_text(original, encoding="utf-8")
