"""CV en anglais : intitulés de poste et de diplôme traduits (contrôlés), CV français inchangé."""
import copy

from app import ats
from app.agents.scorer import ScorerAgent
from app.agents.writer import WriterAgent, degree_translation_issues, title_translation_issues
from app.config import get_settings
from app.pdf.render import render_cv_html
from app.profile import get_profile
from app.schemas import TailoredCV
from tests.conftest import FakeLLM, good_scoring
from tests.test_writer import GOOD_CV, GOOD_LETTER

# Profil d'exemple : exp_saas « Growth Marketing Manager », exp_ecom « Chargée de marketing digital »,
# formation f1 « Master Marketing Digital » (IAE Rennes, 2020)
CV_EN = copy.deepcopy(GOOD_CV)
CV_EN["experiences"][0]["poste"] = "Digital Marketing Officer"
CV_EN["experiences"][1]["poste"] = "Growth Marketing Manager"
CV_EN["formations"] = [{"formation_id": "f1", "diplome": "Master's degree in Digital Marketing"}]


def _profil_en():
    prof = get_profile().model_copy(deep=True)
    prof.preferences_redaction["langue_candidature"] = "en"
    return prof


def test_cv_anglais_affiche_les_intitules_traduits(session, offer):
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(session, offer)
    gonfle = copy.deepcopy(CV_EN)
    gonfle["experiences"][0]["poste"] = "Senior Digital Marketing Manager"     # niveau inventé
    llm = FakeLLM([gonfle, CV_EN, GOOD_LETTER])
    app = WriterAgent(llm=llm, profile=_profil_en()).run(session, offer)

    assert app.langue == "en"
    cv_prompt = llm.calls[0]["messages"][0]["content"]
    assert "INTITULÉS EN ANGLAIS" in cv_prompt and "[f1] Master Marketing Digital" in cv_prompt
    feedback = llm.calls[1]["messages"][-1]["content"]
    assert "niveau ajouté" in feedback and "senior" in feedback and "manager" in feedback

    text = ats.extract_pdf_text(get_settings().data_dir / app.cv_pdf_path)
    assert "Digital Marketing Officer" in text and "Chargée de marketing digital" not in text
    assert "Master's degree in Digital Marketing" in text and "Master Marketing Digital" not in text
    assert "BoutiqueBreizh" in text and "IAE Rennes" in text and "2020" in text   # noms propres et année gardés
    # le contrôle ATS cherche l'intitulé affiché (traduit) : pas de « poste mal lu », pas de 2e version du CV
    assert app.ats_report["parse_issues"] == []
    assert not any("Poste ou entreprise" in w for w in app.guard_warnings)
    postes = {e["experience_id"]: e["poste"] for e in app.cv_json["experiences"]}
    assert postes == {"exp_saas": "Growth Marketing Manager", "exp_ecom": "Digital Marketing Officer"}
    # la lettre reprend les intitulés anglais du CV
    letter_prompt = llm.calls[-1]["messages"][0]["content"]
    assert "intitulé ANGLAIS du CV adapté" in letter_prompt and "Digital Marketing Officer" in letter_prompt


def test_cv_francais_garde_les_intitules_du_profil():
    p = get_profile()
    w = WriterAgent(llm=FakeLLM([]), profile=p)
    assert w._lang == "fr" and "INTITULÉS EN ANGLAIS" not in w._cv_language_block()
    cv = TailoredCV.model_validate(CV_EN)       # le modèle a rempli les traductions malgré tout
    assert w._cv_validator(cv) == []
    assert cv.experiences[0].poste is None and cv.formations == []     # effacées en français
    html = render_cv_html(p, cv, "fr")
    assert "Chargée de marketing digital" in html and "Master Marketing Digital" in html
    assert "Digital Marketing Officer" not in html and "Master&#39;s degree" not in html
    # même si les champs restaient remplis, le rendu français ignore les traductions
    html = render_cv_html(p, TailoredCV.model_validate(CV_EN), "fr")
    assert "Chargée de marketing digital" in html and "Digital Marketing Officer" not in html


def test_rendu_anglais_sans_traduction_garde_le_profil():
    """Ancien CV (avant les champs traduits) ou traduction absente : l'intitulé du profil s'affiche."""
    p = get_profile()
    html = render_cv_html(p, TailoredCV.model_validate(GOOD_CV), "en")
    assert "Chargée de marketing digital" in html and "Master Marketing Digital" in html


def test_traductions_controlees():
    w = WriterAgent(llm=FakeLLM([]), profile=get_profile())
    w._lang = "en"
    assert w._cv_validator(TailoredCV.model_validate(CV_EN)) == []
    bad = copy.deepcopy(CV_EN)
    bad["experiences"][0]["poste"] = "Head of Klaviyo Marketing"          # niveau et outil inventés
    bad["formations"] = [{"formation_id": "f1", "diplome": "MBA in Digital Marketing (2 years)"},
                         {"formation_id": "f9", "diplome": "Bachelor's degree"}]
    errors = " | ".join(w._cv_validator(TailoredCV.model_validate(bad)))
    assert "niveau ajouté ['head']" in errors and "klaviyo" in errors
    assert "niveau « mba »" in errors and "['2']" in errors and "'f9' inconnu" in errors


def test_regles_de_traduction():
    assert title_translation_issues("Chargé de marketing digital", "Digital Marketing Officer") == []
    assert title_translation_issues("Responsable marketing", "Marketing Manager") == []
    assert title_translation_issues("Chef de projet web", "Web Project Manager") == []
    assert title_translation_issues("Chargé de communication", "Communications Manager")
    assert title_translation_issues("Stagiaire marketing", "Marketing Assistant")          # stage effacé
    assert title_translation_issues("Alternante chargée de marketing", "Marketing Apprentice") == []
    assert degree_translation_issues("Master 2 Marketing", "Master's degree (M2) in Marketing") == []
    assert degree_translation_issues("Licence Économie-Gestion", "Bachelor's degree in Economics and Management") == []
    assert degree_translation_issues("Diplôme d'ingénieur", "Master's degree in Engineering") == []
    assert degree_translation_issues("BTS Communication", "Bachelor's degree in Communication")   # niveau haussé
    assert degree_translation_issues("Master 1 Marketing", "Master's degree in Marketing")       # M1 ≠ master
    assert degree_translation_issues("Master 1 Marketing", "Master's degree in Marketing (first year)") == []


def test_controle_ats_utilise_l_intitule_affiche():
    p = get_profile()
    ids = [e.id for e in p.experiences]
    titles = {e.id: e.poste for e in p.experiences} | {"exp_ecom": "Digital Marketing Officer"}
    html_text = ("Experience Skills Education " + " ".join(f"{t} {p.experience(i).entreprise} 2023" for i, t in
                                                             titles.items()) + f" {p.identite.prenom} {p.identite.nom}")
    issues = ats.parse_check(html_text, p, ids, titles)
    assert not any("Poste ou entreprise" in i for i in issues)
    assert any("Chargée de marketing digital" in i for i in ats.parse_check(html_text, p, ids))
