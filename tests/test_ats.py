import copy

import pytest

from app import ats
from app.agents import autopilot
from app.agents.scorer import ScorerAgent
from app.agents.writer import WriterAgent
from app.config import get_settings
from app.models import OfferStatus
from tests.conftest import FakeLLM, good_scoring
from tests.test_writer import GOOD_CV, GOOD_LETTER


@pytest.mark.parametrize("term,text,expected", [
    ("Google Ads", "Piloté Google Ads et LinkedIn Ads", True),
    ("acquisition payante", "Piloté l'acquisition payante (15 k€)", True),
    ("A/B tests", "Mené les A/B testing du funnel", True),
    ("tableaux de bord", "création d'un tableau de bord", True),
    ("Gestion de projet", "gestion complète du projet client", True),
    ("SQL", "bases MySQL", False),
    ("Python", "Make, Zapier et n8n", False),
    ("Événementiel", "gestion evenementielle des salons", True),
])
def test_correspondance_des_mots_cles(term, text, expected):
    assert ats.keyword_in(term, ats._norm(text)) is expected


def _scored(session, offer):
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(session, offer)


def test_cv_regenere_si_mot_cle_prouve_absent(session, offer):
    _scored(session, offer)
    sans = copy.deepcopy(GOOD_CV)
    sans["competences_mises_en_avant"] = [s for s in sans["competences_mises_en_avant"] if s not in ("HubSpot", "GA4")]
    sans["experiences"][1]["bullets"][3]["texte"] = "Construit le reporting Segment et Looker Studio pour l'équipe commerciale."
    llm = FakeLLM([sans, GOOD_CV, GOOD_LETTER])
    app = WriterAgent(llm=llm).run(session, offer)

    feedback = [c for c in llm.calls if "CONTRÔLE ATS" in c["messages"][0]["content"]]
    assert feedback and "HubSpot" in feedback[0]["messages"][0]["content"] and "GA4" in feedback[0]["messages"][0]["content"]
    r = app.ats_report
    assert r["missing_proven"] == [] and r["score"] >= 90
    assert "SQL" in r["missing_unproven"]               # exigé mais pas dans le profil : signalé, jamais inventé
    text = ats.extract_pdf_text(get_settings().data_dir / app.cv_pdf_path)
    assert "HubSpot" in text and "GA4" in text


def test_lecture_du_pdf_par_un_ats(session, offer):
    _scored(session, offer)
    app = WriterAgent(llm=FakeLLM([GOOD_CV, GOOD_LETTER])).run(session, offer)
    text = ats.extract_pdf_text(get_settings().data_dir / app.cv_pdf_path)
    assert "camille.exemple@mail.fr" in text and "EXPÉRIENCE PROFESSIONNELLE" in text.upper()
    assert not any(0xFB00 <= ord(c) <= 0xFB06 for c in text)        # pas de ligature « ﬁ »
    assert app.ats_report["parse_issues"] == []


def test_envoi_auto_bloque_sous_le_seuil_ats(session, offer, monkeypatch):
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)
    _scored(session, offer)
    WriterAgent(llm=FakeLLM([GOOD_CV, GOOD_LETTER])).run(session, offer)
    offer.contact_email = "rh@kerlab.fr"
    cfg = autopilot.DEFAULTS | {"actif": True, "score_min": 80}
    offer.application.ats_report = offer.application.ats_report | {"score": 55}
    assert autopilot.maybe_auto_approve(session, offer, cfg) == "ats"
    offer.application.ats_report = offer.application.ats_report | {"score": 95, "ai_decision": "rejete"}
    assert autopilot.maybe_auto_approve(session, offer, cfg) == "ats"
    offer.application.ats_report = offer.application.ats_report | {"ai_decision": "retenu"}
    assert autopilot.maybe_auto_approve(session, offer, cfg) == "email"
    assert offer.status == OfferStatus.APPROVED


def test_competence_dans_la_langue_de_l_offre(session, offer):
    from app.schemas import TailoredCV
    d = good_scoring()
    d["mots_cles_ats"].append({"terme": "partnerships", "importance": "important",
                               "present_dans_profil": True, "preuve_profil": "r2"})
    offer.description += " Experience with partnerships."
    ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    w = WriterAgent(llm=FakeLLM([]))
    cv = copy.deepcopy(GOOD_CV)
    cv["competences_mises_en_avant"].append("partnerships")          # = « partenariats » du profil, dans la langue de l offre
    w._proven_keywords = [k for k in offer.score.ats_keywords if k.get("present_dans_profil") and k.get("preuve_profil")]
    assert not any("hors profil" in e for e in w._cv_validator(TailoredCV.model_validate(cv)))
    cv["competences_mises_en_avant"].append("Kubernetes")             # ni profil ni offre prouvée : refusé
    assert any("hors profil" in e for e in w._cv_validator(TailoredCV.model_validate(cv)))


def test_preuve_mecanique_des_mots_cles(session, offer):
    from app.profile import get_profile
    corpus = ats.profile_corpus(get_profile())
    assert ats.proven_in_profile("Google Ads", corpus)
    assert ats.proven_in_profile("paid acquisition", corpus) is False       # pas de traduction évidente : prudence
    assert ats.proven_in_profile("SQL", corpus) is False
    # Le scoring corrige une extrapolation du LLM : SQL « prouvé » par r4 -> non prouvé
    d = good_scoring()
    d["mots_cles_ats"][-1].update(present_dans_profil=True, preuve_profil="r4")   # SQL
    ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    sql = next(k for k in offer.score.ats_keywords if k["terme"] == "SQL")
    assert sql["present_dans_profil"] is False


def test_cv_refuse_une_exigence_non_prouvee(session, offer):
    from app.schemas import TailoredCV
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(session, offer)
    w = WriterAgent(llm=FakeLLM([]))
    w._all_keywords = offer.score.ats_keywords
    cv = copy.deepcopy(GOOD_CV)
    cv["accroche"] += " Requêtes SQL au quotidien sur les données d'acquisition."
    assert any("SQL" in e for e in w._cv_validator(TailoredCV.model_validate(cv)))


@pytest.mark.parametrize("term,corpus,expected", [
    ("AI agents", "agent IA de tri entraîné sur l'historique", True),
    ("LLMs", "analyse par plusieurs LLM", True),
    ("automations", "mise en place d'automatisations", True),
    ("SQL", "connexion à Superset", False),
    ("Python", "Claude Code et Docker", False),
])
def test_traductions_et_pluriels(term, corpus, expected):
    assert ats.proven_in_profile(term, ats._norm(corpus)) is expected


def test_competences_dedoublonnees_et_titre_honnete(session, offer):
    from app.schemas import TailoredCV
    d = good_scoring()
    d["mots_cles_ats"].append({"terme": "partnerships", "importance": "important",
                               "present_dans_profil": True, "preuve_profil": "r2"})
    offer.description += " Strong partnerships background."
    ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    cv = copy.deepcopy(GOOD_CV)
    cv["competences_mises_en_avant"] = ["partnerships", "Programmes partenaires", "GA4", "HubSpot", "Google Ads", "Klaviyo"]
    cv["competences_mises_en_avant"].insert(1, "partenariats")
    out = WriterAgent(llm=FakeLLM([cv])).tailor_cv(offer)
    assert "partenariats" not in out.competences_mises_en_avant           # doublon de « partnerships »
    w = WriterAgent(llm=FakeLLM([]))
    w._offer_title = offer.title
    copie = copy.deepcopy(GOOD_CV) | {"titre_cv": offer.title}
    assert any("recopie l'intitulé" in e for e in w._cv_validator(TailoredCV.model_validate(copie)))


def test_mot_court_pas_de_faux_positif():
    assert ats.proven_in_profile("SQL", ats._norm("QuestBoard (FastAPI, SQLite)")) is False
    assert ats.proven_in_profile("API", ats._norm("connexion par API Twitch")) is True
    assert ats.proven_in_profile("Python", ats._norm("développé en Python")) is True
