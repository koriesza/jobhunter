import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path

# Isole les tests : base SQLite et PDF dans un dossier temporaire, aucun appel réseau
_TMP = Path(tempfile.mkdtemp(prefix="jobhunter_tests_"))
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)  # ménage à la fin, sans planter si un fichier reste verrouillé
os.environ["DATA_DIR"] = str(_TMP)
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP / 'test.db'}"
os.environ.pop("HOST_DATABASE_URL", None)
# Jamais tes vraies clés pendant les tests : ni appel à l'IA, ni email, ni Discord/Telegram.
# Les réglages viennent d'un .env vide propre aux tests (ton .env n'est ni lu ni modifié).
for _k in ("MISTRAL_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GMAIL_ADDRESS", "MAIL_ADDRESS", "MAIL_PASSWORD", "MAIL_PROVIDER", "MS_CLIENT_ID",
           "GMAIL_APP_PASSWORD", "DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LLM_PROVIDER",
           "FIRECRAWL_API_KEY"):
    os.environ.pop(_k, None)
(_TMP / ".env").write_text("", encoding="utf-8")
import app.config as _config  # noqa: E402
_config.ENV_PATH = _TMP / ".env"
# Tâches de fond coupées : un clic dans le dashboard ne lance ni IA, ni navigateur, ni email pendant les tests
os.environ["JOBHUNTER_RUNTIME"] = "off"
# Les tests utilisent toujours le profil d'exemple, jamais ton vrai profil_maitre.json
_CFG = _TMP / "config"
_CFG.mkdir()
_SRC = Path(__file__).resolve().parent.parent / "config"
shutil.copy(Path(__file__).resolve().parent / "criteres_test.yaml", _CFG / "criteres.yaml")  # critères figés
shutil.copy(_SRC / "profil_maitre.example.json", _CFG / "profil_maitre.example.json")
shutil.copy(_SRC / "profil_maitre.example.json", _CFG / "profil_maitre.json")
os.environ["CONFIG_DIR"] = str(_CFG)
# Assistant de démarrage déjà passé : les tests du dashboard voient le dashboard (test_bienvenue le retire)
(_TMP / "bienvenue.json").write_text("{}", encoding="utf-8")

# Lieux (geo.api.gouv.fr) : réponses tirées d'un extrait figé de l'API, jamais le réseau
import app.geo as _geo  # noqa: E402

_COMMUNES = json.loads((Path(__file__).resolve().parent / "fixtures" / "communes_geo.json").read_text(encoding="utf-8"))


def fake_geo_fetch(params: dict) -> list[dict]:
    if "codePostal" in params:
        return [c for c in _COMMUNES if params["codePostal"] in c["codesPostaux"]]
    return [c for c in _COMMUNES if _geo.norm(c["nom"]).startswith(_geo.norm(params["nom"]))]


_geo.fetch = fake_geo_fetch

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.llm import LLMClient  # noqa: E402
from app.models import Base, Offer  # noqa: E402

OFFER_TEXT = """Kerlab, éditeur SaaS rennais (60 personnes), recrute son Growth Manager (H/F) en CDI.

Vos missions :
- Piloter l'acquisition payante (Google Ads, LinkedIn Ads) avec un budget mensuel de 20 k€
- Mener des A/B tests sur le site et l'onboarding
- Développer un programme de partenariats avec des intégrateurs
- Construire le reporting dans HubSpot et GA4

Profil : 4 ans minimum en growth B2B. Maîtrise de Google Ads et HubSpot indispensable. SQL apprécié.
Télétravail : 2 jours par semaine. Rennes (Cesson-Sévigné). Salaire : 45 000 – 52 000 € brut annuel."""


class FakeLLM(LLMClient):
    """Vrai LLMClient (donc vraie boucle de validation/retry), mais réponses scriptées."""

    def __init__(self, responses: list):
        super().__init__(model="fake", provider="fake")
        self.responses = list(responses)
        self.calls: list[dict] = []

    def _call(self, system, messages, schema, temperature):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages]})
        if schema.__name__ == "ScreeningResult" and not (self.responses and "decision" in str(self.responses[0])):
            return json.dumps({"decision": "retenu", "note": 80, "raisons": ["Exigences principales démontrées."]})
        r = self.responses.pop(0)
        return r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)


@pytest.fixture(autouse=True)
def _linkedin_hors_ligne(monkeypatch):
    """Aucun test ne lit le vrai LinkedIn : adresse injoignable par défaut (les tests passent un faux client)."""
    import app.agents.linkedin as _li
    monkeypatch.setattr(_li, "PUBLIC_URL", "http://127.0.0.1:9/{0}")
    monkeypatch.setattr(_li, "MIN_INTERVAL_S", 0.0)


@pytest.fixture(autouse=True)
def _pas_de_formulaire_employeur(monkeypatch):
    """Aucun test n'interroge les vraies pages carrières : pas de formulaire direct trouvé, sauf test dédié."""
    import app.agents.autopilot as _ap
    monkeypatch.setattr(_ap, "find_direct_form", lambda offer: None)


@pytest.fixture(autouse=True)
def _geo_disponible():
    """Chaque test repart avec geo.api.gouv.fr « disponible » (le coupe-circuit d'un test ne fuit pas)."""
    _geo._PANNE.update(echecs=0, jusqua=0.0)
    _geo.fetch = fake_geo_fetch
    yield
    _geo._PANNE.update(echecs=0, jusqua=0.0)


@pytest.fixture
def tmp_path(request) -> Path:
    """Dossier temporaire propre à chaque test, rangé dans le dossier des tests.

    Remplace le tmp_path de pytest : sous Windows, celui-ci passe par %TEMP%\\pytest-of-<nom>
    et échoue en PermissionError selon les droits ou les verrous (antivirus, OneDrive…)."""
    name = "".join(c if c.isalnum() else "_" for c in request.node.name)[:40]
    return Path(tempfile.mkdtemp(prefix=f"{name}_", dir=_TMP))


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


@pytest.fixture
def offer(session):
    o = Offer(
        source="manual", external_id="kerlab-growth", url="https://example.org/kerlab",
        title="Growth Manager (H/F)", company="Kerlab", location="Cesson-Sévigné (35)",
        contract_type="CDI", description=OFFER_TEXT,
        content_hash=Offer.compute_hash("Kerlab", "Growth Manager (H/F)", "Cesson-Sévigné"),
    )
    session.add(o)
    session.flush()
    return o


def good_scoring(**over) -> dict:
    d = {
        "adequation_poste": {"note": 9, "justification": "Intitulé identique à un poste cible."},
        "competences_stack": {"note": 8, "justification": "Google Ads, HubSpot, A/B tests prouvés ; SQL absent."},
        "seniorite": {"note": 8, "justification": "5 ans pour 4 demandés."},
        "localisation_teletravail": {"note": 10, "justification": "Cesson-Sévigné, 2 jours de télétravail."},
        "salaire": {"note": 9, "justification": "45-52 k€ au-dessus du minimum."},
        "culture_secteur": {"note": 8, "justification": "SaaS B2B comme l'expérience actuelle."},
        "mots_cles_ats": [
            {"terme": "Google Ads", "importance": "critique", "present_dans_profil": True, "preuve_profil": "r3"},
            {"terme": "HubSpot", "importance": "critique", "present_dans_profil": True, "preuve_profil": "competences"},
            {"terme": "LinkedIn Ads", "importance": "important", "present_dans_profil": True, "preuve_profil": "r3"},
            {"terme": "A/B tests", "importance": "important", "present_dans_profil": True, "preuve_profil": "r1"},
            {"terme": "GA4", "importance": "important", "present_dans_profil": True, "preuve_profil": "r4"},
            {"terme": "partenariats", "importance": "important", "present_dans_profil": True, "preuve_profil": "r2"},
            {"terme": "SQL", "importance": "secondaire", "present_dans_profil": False, "preuve_profil": None},
        ],
        "red_flags": [],
        "infos_extraites": {"teletravail": "hybride", "jours_teletravail": 2, "salaire_min": 45000,
                            "salaire_max": 52000, "contrat": "CDI", "annees_experience_demandees": 4,
                            "ville": "Cesson-Sévigné"},
        "resume": "Très bonne adéquation : acquisition payante et partenariats prouvés. Seul manque : SQL.",
    }
    d.update(over)
    return d
