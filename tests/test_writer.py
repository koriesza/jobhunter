import copy
from pathlib import Path

from app.agents.scorer import ScorerAgent
from app.agents.writer import WriterAgent, banned_found, numbers_in
from app.models import OfferStatus
from tests.conftest import FakeLLM, good_scoring

GOOD_CV = {
    "titre_cv": "Growth Manager, SaaS B2B",
    "accroche": "Acquisition payante et partenariats en SaaS B2B : CAC réduit de 28 % sur 15 k€/mois de Google Ads "
                "et LinkedIn Ads, et un programme partenaires qui apporte 22 % des nouveaux clients.",
    "experiences": [
        {"experience_id": "exp_ecom", "bullets": [
            {"texte": "Automatisé 9 scénarios emailing sous Klaviyo, à l'origine de 18 % du CA en ligne.", "source_ids": ["r5"]},
        ]},
        {"experience_id": "exp_saas", "bullets": [
            {"texte": "Piloté l'acquisition payante Google Ads et LinkedIn Ads (15 k€/mois) : CAC réduit de 28 %.", "source_ids": ["r3"]},
            {"texte": "Mené les A/B tests du funnel d'inscription : conversion visiteur → essai de 1,8 % à 3,1 % en 6 mois.", "source_ids": ["r1"]},
            {"texte": "Lancé un programme de partenariats avec 12 cabinets comptables : 22 % des nouveaux clients en 2024.", "source_ids": ["r2"]},
            {"texte": "Construit le reporting GA4, Segment et Looker Studio pour l'équipe commerciale.", "source_ids": ["r4"]},
        ]},
    ],
    "competences_mises_en_avant": ["Google Ads", "LinkedIn Ads", "HubSpot", "GA4", "CRO / A/B testing",
                                   "Programmes partenaires", "Looker Studio", "Klaviyo"],
    "mots_cles_injectes": ["Google Ads", "LinkedIn Ads", "A/B tests", "partenariats", "GA4", "HubSpot"],
}

GOOD_LETTER = {
    "objet": "Candidature : Growth Manager (H/F)",
    "salutation": "Madame, Monsieur,",
    "paragraphes": [
        "Kerlab cherche quelqu'un pour piloter l'acquisition payante et bâtir un programme de partenariats avec des "
        "intégrateurs. C'est exactement le double chantier que je mène chez SaaSco depuis 2023.",
        "Sur l'acquisition, j'ai réduit le CAC de 28 % en pilotant 15 k€ mensuels de Google Ads et LinkedIn Ads, un "
        "ordre de grandeur proche de votre budget de 20 k€. Sur les partenariats, le programme lancé avec 12 cabinets "
        "comptables apporte 22 % de nos nouveaux clients.",
        "Je peux vous présenter en 20 minutes la façon dont j'ai structuré ce programme partenaires, et ce que j'en "
        "transposerais à vos intégrateurs.",
    ],
    "formule_fin": "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.",
    "message_court": "Bonjour, je candidate au poste de Growth Manager chez Kerlab. Chez SaaSco, j'ai réduit le CAC de 28 % "
                     "sur 15 k€ mensuels de Google Ads et LinkedIn Ads, et lancé un programme partenaires qui apporte 22 % "
                     "des nouveaux clients. Vos deux chantiers prioritaires sont ceux que je mène aujourd'hui. "
                     "Seriez-vous disponible pour un échange de 20 minutes cette semaine ?",
    "objet_email": "Candidature Growth Manager – Camille Exemple",
}


def _scored(session, offer):
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(session, offer)
    assert offer.status == OfferStatus.SCORED
    return offer


def test_numbers_in():
    assert numbers_in("de 1,8 % à 3,1 %, 1 200 €, 15 k€, x2,40") == {"1.8", "3.1", "1200", "15", "2.4"}


def test_numbers_in_ignore_chiffres_dans_les_mots():
    assert numbers_in("B2B SaaS, B2C, n8n, Web3, GA4") == set()
    assert numbers_in("Été2024") == set()
    assert numbers_in("x3 le trafic") == {"3"}
    assert numbers_in("trafic X2") == {"2"}
    assert numbers_in("1 200 €, 1,8 %, 15 k€") == {"1200", "1.8", "15"}
    assert numbers_in("10M€ levés en 2023") == {"10", "2023"}
    assert numbers_in("box3") == set()


def test_banned():
    assert banned_found("Je suis passionnée et dynamique — vraiment") == ["passionne", "dynamique", "—"]
    assert banned_found("Un texte sobre.") == []


def test_redaction_complete(session, offer):
    _scored(session, offer)

    cv_invente = copy.deepcopy(GOOD_CV)
    cv_invente["experiences"][1]["bullets"][0]["texte"] = "Piloté 50 k€/mois de Google Ads : CAC réduit de 40 %."
    cv_invente["competences_mises_en_avant"].append("Salesforce")
    letter_cliche = copy.deepcopy(GOOD_LETTER)
    letter_cliche["paragraphes"][0] = "Passionné par le growth, je me permets de vous adresser ma candidature chez Kerlab."

    llm = FakeLLM([cv_invente, GOOD_CV, letter_cliche, GOOD_LETTER])
    app = WriterAgent(llm=llm).run(session, offer)

    feedback_cv = [c for c in llm.calls if len(c["messages"]) > 1][0]["messages"][-1]["content"]
    assert "['40', '50']" in feedback_cv and "Salesforce" in feedback_cv
    retries = [c for c in llm.calls if len(c["messages"]) > 1]          # les essais corrigés
    feedback_letter = retries[-1]["messages"][-1]["content"]
    assert "passionne" in feedback_letter and "je me permets" in feedback_letter

    assert offer.status == OfferStatus.DRAFT_READY
    assert app.ats_report["score"] >= 90 and app.ats_report["parse_issues"] == []
    assert app.ats_report["ai_decision"] == "retenu"
    # remis dans l'ordre du profil (exp_saas d'abord), quel que soit l'ordre renvoyé
    assert [e["experience_id"] for e in app.cv_json["experiences"]] == ["exp_saas", "exp_ecom"]
    from app.config import get_settings
    for rel in (app.cv_pdf_path, app.letter_pdf_path):
        path = get_settings().data_dir / rel
        assert path.exists() and Path(path).read_bytes()[:4] == b"%PDF"
    print("\nPDF :", app.cv_pdf_path, app.letter_pdf_path)


def test_experience_manquante_refusee(session, offer):
    _scored(session, offer)
    cv = copy.deepcopy(GOOD_CV)
    cv["experiences"] = cv["experiences"][1:]
    errors = WriterAgent(llm=FakeLLM([]))._cv_validator(__import__("app.schemas", fromlist=["TailoredCV"]).TailoredCV.model_validate(cv))
    assert any("manquantes" in e for e in errors)


def test_source_d_une_autre_experience(session, offer):
    from app.schemas import TailoredCV
    cv = copy.deepcopy(GOOD_CV)
    cv["experiences"][0]["bullets"][0]["source_ids"] = ["r1"]   # r1 appartient à exp_saas
    errors = WriterAgent(llm=FakeLLM([]))._cv_validator(TailoredCV.model_validate(cv))
    assert any("appartient à exp_saas" in e for e in errors)


def test_experience_facultative_omissible(session, offer):
    from app.schemas import TailoredCV
    from app.profile import get_profile
    prof = get_profile().model_copy(deep=True)
    prof.experiences[1].facultative = True                    # exp_ecom
    cv = copy.deepcopy(GOOD_CV)
    cv["experiences"] = cv["experiences"][1:]                 # exp_ecom omise
    errors = WriterAgent(llm=FakeLLM([]), profile=prof)._cv_validator(TailoredCV.model_validate(cv))
    assert not any("manquantes" in e for e in errors)


def test_entreprise_inconnue_pas_exigee_dans_la_lettre(session, offer):
    """Alerte sans nom d'employeur : la lettre ne peut pas le citer, et l'IA ne doit pas en inventer un."""
    _scored(session, offer)
    offer.company = "Entreprise non précisée"
    w = WriterAgent(llm=FakeLLM([]))
    letter = copy.deepcopy(GOOD_LETTER)
    letter["paragraphes"] = [p.replace("Kerlab", "votre entreprise") for p in letter["paragraphes"]]
    from app.schemas import CoverLetter, TailoredCV
    assert not any("ne nomme pas" in e for e in w._letter_validator_for(offer)(CoverLetter.model_validate(letter)))
    assert "n'invente aucun nom" in w._letter_user_prompt(offer, TailoredCV.model_validate(GOOD_CV))


def test_redaction_n_ecrit_rien_en_base_pendant_les_appels_ia(session, offer, monkeypatch):
    """Une écriture en attente (mots-clés rafraîchis après un ajout de compétences) ne doit partir en base qu'à
    la fin : sous SQLite, une écriture ouvre un verrou gardé jusqu'au commit, donc pendant tous les appels à l'IA."""
    from sqlalchemy import event
    _scored(session, offer)
    session.commit()
    flushes = []
    event.listen(session, "after_flush", lambda s, ctx: flushes.append(1))
    orig = WriterAgent.refresh_keywords

    def refresh(self, o):
        orig(self, o)
        o.score.ats_keywords = [dict(k) for k in o.score.ats_keywords]   # modification en attente
    monkeypatch.setattr(WriterAgent, "refresh_keywords", refresh)
    llm = FakeLLM([GOOD_CV, GOOD_LETTER])
    vus, orig_cj = [], llm.complete_json

    def cj(*a, **k):
        vus.append(len(flushes))
        return orig_cj(*a, **k)
    llm.complete_json = cj
    WriterAgent(llm=llm).run(session, offer)
    assert vus and set(vus) == {0}       # aucune écriture avant ou pendant les appels à l'IA
    assert flushes                       # tout est écrit à la fin
