import copy

import pytest

from app.agents.scorer import ScorerAgent
from app.models import Offer, OfferStatus
from tests.conftest import FakeLLM, good_scoring


def test_score_accepte_apres_correction(session, offer):
    bad = good_scoring()
    bad["mots_cles_ats"][0]["preuve_profil"] = "r99"          # preuve inventée -> rejet + retry
    llm = FakeLLM([bad, good_scoring()])
    out = ScorerAgent(llm=llm).score_offer(session, offer)

    assert len(llm.calls) == 2
    assert "r99" in llm.calls[1]["messages"][-1]["content"]   # l'erreur exacte est renvoyée au modèle
    # 9*30 + 8*25 + 8*15 + 10*15 + 9*10 + 8*5 = 870 / 10
    assert out.total == 87 and out.accepted
    assert offer.status == OfferStatus.SCORED
    assert offer.score.ats_keywords[0]["terme"] == "Google Ads"
    assert [h.to_status for h in offer.history] == [OfferStatus.SCORED]


def test_json_casse_puis_repare(session, offer):
    llm = FakeLLM(["Voici le résultat : {pas du json", "```json\n" + __import__("json").dumps(good_scoring()) + "\n```"])
    out = ScorerAgent(llm=llm).score_offer(session, offer)
    assert out.accepted and len(llm.calls) == 2


def test_veto_metier(session, offer):
    d = good_scoring(adequation_poste={"note": 2, "justification": "Poste de comptable."})
    out = ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    assert out.total == 50 and not out.accepted
    assert offer.status == OfferStatus.REJECTED


def test_trop_d_exigences_critiques_non_prouvees(session, offer):
    d = good_scoring()
    for k in d["mots_cles_ats"][:2]:
        k.update(present_dans_profil=False, preuve_profil=None)
    d["mots_cles_ats"].append({"terme": "SQL", "importance": "critique", "present_dans_profil": False, "preuve_profil": None})
    out = ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)
    assert out.total == 65 and not out.accepted


def test_mots_cles_inventes_rejetes(session, offer):
    """Presque tous absents de l'offre : sortie rejetée, le modèle doit recopier les termes de l'offre."""
    d = copy.deepcopy(good_scoring())
    n = len(d["mots_cles_ats"])
    for k in d["mots_cles_ats"][: n - 4]:
        k["terme"] = k["terme"] + " avancé niveau expert"      # absent du texte de l'offre
    llm = FakeLLM([d, good_scoring()])
    ScorerAgent(llm=llm).score_offer(session, offer)
    assert "n'apparaissent pas dans l'offre" in llm.calls[1]["messages"][-1]["content"]


def test_quelques_mots_cles_absents_retires_sans_nouvel_essai(session, offer):
    d = copy.deepcopy(good_scoring())
    d["mots_cles_ats"].append({"terme": "Zapier", "importance": "secondaire", "present_dans_profil": True,
                               "preuve_profil": "competences"})               # compétence du profil, pas de l'offre
    llm = FakeLLM([d])
    out = ScorerAgent(llm=llm).score_offer(session, offer)
    assert len(llm.calls) == 1 and "Zapier" not in [k["terme"] for k in offer.score.ats_keywords]


def test_reponse_bavarde_et_preuves_multiples_acceptees(session, offer):
    d = copy.deepcopy(good_scoring())
    d["competences_stack"]["justification"] = "Très long. " * 80                # > 400 caractères
    d["resume"] = "Résumé interminable. " * 40
    known = next(k for k in d["mots_cles_ats"] if (k.get("preuve_profil") or "").startswith("r"))
    known["preuve_profil"] = f"r999, {known['preuve_profil']}"
    llm = FakeLLM([d])
    ScorerAgent(llm=llm).score_offer(session, offer)
    assert len(llm.calls) == 1


@pytest.mark.parametrize("title,location,desc,expected", [
    ("Stage Growth", "Rennes", "…", "Titre exclu"),
    ("Growth Manager", "Lyon 3e", "Poste sur site uniquement.", "Localisation hors zone"),
    ("Growth Manager", "Paris 9e", "Full remote possible depuis toute la France.", None),
    ("Growth Manager", "Saint-Grégoire (35)", "Sur site.", None),
    ("Growth Manager", "France (À distance)", "", None),                         # lieu LinkedIn, annonce vide
    ("Growth Manager", "Lyon (Hybride)", "", "Localisation hors zone"),
])
def test_filtres_durs(session, title, location, desc, expected):
    o = Offer(source="t", external_id=title + location, url="u", title=title, company="X",
              location=location, description=desc, content_hash="h")
    session.add(o)
    reason = ScorerAgent(llm=FakeLLM([])).hard_filters(o)
    assert (reason is None) if expected is None else reason.startswith(expected)


def test_filtre_dur_ne_consomme_pas_de_llm(session):
    o = Offer(source="t", external_id="1", url="u", title="Alternance marketing", company="X",
              location="Rennes", description="…", content_hash="h")
    session.add(o)
    session.flush()
    llm = FakeLLM([])
    out = ScorerAgent(llm=llm).score_offer(session, o)
    assert not out.accepted and llm.calls == [] and o.status == OfferStatus.REJECTED


def test_transition_interdite(offer):
    with pytest.raises(ValueError):
        offer.set_status(OfferStatus.APPLIED)


def test_dedup_hash_stable():
    a = Offer.compute_hash("Kerlab", "Growth Manager (H/F)", "Rennes")
    b = Offer.compute_hash("KERLAB ", "Growth manager H/F", "rennes")
    assert a == b
