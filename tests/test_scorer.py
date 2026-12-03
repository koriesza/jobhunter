import copy

import pytest

from app.agents.scorer import ScorerAgent
from app.models import Offer, OfferStatus
from tests.conftest import FakeLLM, good_scoring


def test_preuve_inventee_corrigee_sans_nouvel_essai(session, offer):
    bad = good_scoring()
    bad["mots_cles_ats"][0]["preuve_profil"] = "r99"          # preuve inventée : corrigée en Python
    llm = FakeLLM([bad])
    out = ScorerAgent(llm=llm).score_offer(session, offer)

    assert len(llm.calls) == 1
    # 9*30 + 8*25 + 8*15 + 10*15 + 9*10 + 8*5 = 870 / 10
    assert out.total == 87 and out.accepted
    assert offer.status == OfferStatus.SCORED
    kw = offer.score.ats_keywords[0]
    assert kw["terme"] == "Google Ads" and kw["preuve_profil"] != "r99"
    assert kw["present_dans_profil"] is False or kw["preuve_profil"] == "competences"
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


def test_mots_cles_inventes_retires_sans_nouvel_essai(session, offer):
    """Presque tous absents de l'offre (compétences du profil recopiées) : retirés, la notation est gardée."""
    d = copy.deepcopy(good_scoring())
    n = len(d["mots_cles_ats"])
    for k in d["mots_cles_ats"][: n - 4]:
        k["terme"] = k["terme"] + " avancé niveau expert"      # absent du texte de l'offre
    llm = FakeLLM([d])
    out = ScorerAgent(llm=llm).score_offer(session, offer)
    assert len(llm.calls) == 1 and out.total > 0
    assert len(offer.score.ats_keywords) == 4
    assert not any("avancé niveau expert" in k["terme"] for k in offer.score.ats_keywords)


def test_reponse_mal_formee_reparee_sans_nouvel_essai(session, offer):
    """Fautes de forme vues dans le journal : clés mal orthographiées, booléen illisible, preuve hors liste,
    terme-phrase de plus de 80 caractères, plus de 25 mots-clés. Tout est réparé en Python, un seul appel."""
    d = copy.deepcopy(good_scoring())
    kws = d["mots_cles_ats"]
    kws[0]["present_dain_profil"] = kws[0].pop("present_dans_profil")            # « present_dain_profil »
    kws[1]["importique"] = kws[1].pop("importance")                               # « importique »
    kws[2]["present_dans_profil"] = None                                          # « valid boolean »
    kws[3].update(present_dans_profil=True, preuve_profil="SAVOIR-ÊTRE")           # preuve inventée
    kws.append({"terme": "Capacité à piloter des projets transverses avec de nombreuses parties prenantes internes",
                "importance": "Critique", "present_dans_profil": "oui", "preuve_profil": ["r1"]})
    kws += [dict(kws[-2]) for _ in range(30)]                                     # plus de 25
    llm = FakeLLM([d])
    out = ScorerAgent(llm=llm).score_offer(session, offer)
    assert len(llm.calls) == 1 and out.total == 87
    termes = [k["terme"] for k in offer.score.ats_keywords]
    assert termes[0] == "Google Ads" and not any(len(t) > 80 for t in termes)


def test_extrait_court_sans_mot_cle_note_quand_meme(session):
    """Extrait d'alerte de 500 caractères : aucun terme recopiable. Avant, 3 essais refusés puis abandon."""
    o = Offer(source="jooble", external_id="court", url="u", title="Directeur communication et marketing digital",
              company="Bras Droit des Dirigeants", location="Rennes (35)", content_hash="court",
              description="Directeur communication et marketing digital à Rennes. " * 8)
    session.add(o)
    session.flush()
    d = good_scoring()
    for k in d["mots_cles_ats"]:
        k["terme"] = "Automatisation " + k["terme"]                                 # compétences du profil
    llm = FakeLLM([d])
    out = ScorerAgent(llm=llm).score_offer(session, o)
    assert len(llm.calls) == 1 and o.score is not None and o.score.ats_keywords == []
    assert out.total == 87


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
    ("Offre d’alternance - Chargé(e) de Communication", "Rennes", "…", "Titre exclu"),   # apostrophe typographique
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


def test_contrat_refuse_lu_dans_l_annonce_par_l_ia(session):
    """Extrait Jooble sans contrat : l'IA lit « Contrat d'alternance » dans l'annonce, l'offre est écartée
    (et pas gardée « à compléter »)."""
    o = Offer(source="jooble", external_id="alt", url="u", title="Assistant marketing et communication H/F",
              company="IPAC", location="Rennes", description="Assistant marketing et communication. " * 20,
              content_hash="alt")
    session.add(o)
    session.flush()
    d = good_scoring()
    d["infos_extraites"]["contrat"] = "Contrat d'alternance"
    out = ScorerAgent(llm=FakeLLM([d])).score_offer(session, o)
    assert not out.accepted and o.status == OfferStatus.REJECTED
    assert o.history[-1].note == "Contrat refusé (Contrat d'alternance)"
    assert ScorerAgent(llm=FakeLLM([])).contrat_refuse("Stage de fin d’études")
    assert not ScorerAgent(llm=FakeLLM([])).contrat_refuse("CDI")


def test_transition_interdite(offer):
    with pytest.raises(ValueError):
        offer.set_status(OfferStatus.APPLIED)


def test_dedup_hash_stable():
    a = Offer.compute_hash("Kerlab", "Growth Manager (H/F)", "Rennes")
    b = Offer.compute_hash("KERLAB ", "Growth manager H/F", "rennes")
    assert a == b



def test_ancienne_note_restee_en_base_remplacee(session, offer):
    """Offre remise « à noter » alors que son ancienne note est restée en base (session périmée pendant une
    notation en parallèle) : la nouvelle note la remplace au lieu de planter (UNIQUE scores.offer_id)."""
    from app.models import Score
    session.add(Score(offer_id=offer.id, total=41, breakdown={}, ats_keywords=[], red_flags=[], model="ancienne"))
    session.commit()
    session.expire_all()
    out = ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(session, offer)
    session.commit()
    assert session.query(Score).filter_by(offer_id=offer.id).one().total == out.total
    # même chose quand un filtre sans IA rejette l'offre
    offer.set_status(OfferStatus.SCRAPED, "renotation", force=True)
    offer.location = "Lyon (69)"
    session.commit()
    ScorerAgent(llm=FakeLLM([])).score_offer(session, offer)
    session.commit()
    assert session.query(Score).filter_by(offer_id=offer.id).one().model == "filtre_dur"

