"""Déduplication inter-sources : une seule offre, la plus complète."""
from app.agents import sourcer
from app.agents.dedup import PARTIAL_MARK
from app.matching import location_compatible, same_company, same_offer, similar_titles
from app.models import Offer, OfferStatus, Score

FULL = "Missions : piloter l'acquisition, A/B tests, HubSpot, Google Ads. " * 12
PARTIAL = f"{PARTIAL_MARK} — seules les informations de l'email d'alerte sont connues]\nIntitulé : Growth Manager\nKerlab\nRennes (35)"


def test_regles_de_comparaison():
    assert same_company("Kerlab SAS", "KERLAB")
    assert same_company("Kerlab", "Kerlab Technologies")
    assert not same_company("Entreprise non précisée", "Entreprise non précisée")
    assert similar_titles("Growth Manager (H/F)", "Growth manager - CDI")
    assert similar_titles("Chargée de marketing digital", "Chargé de Marketing Digital H/F")
    assert similar_titles("Responsable Marketing Digital", "Responsable Marketing Digital & Communication")
    assert not similar_titles("Marketing Manager", "Product Marketing Manager")
    assert not similar_titles("Growth Manager", "Stage Growth Manager")       # un stage n'est pas le CDI
    assert location_compatible("Rennes (35)", "35000 Rennes, Bretagne")
    assert location_compatible("Cesson-Sévigné (35)", "Rennes (35)")           # même département
    assert location_compatible("Rennes", "Télétravail")
    assert not location_compatible("Rennes (35)", "Nantes (44)")
    assert not location_compatible("Barcelona, Spain", "Remote - Germany")
    # même intitulé, deux pays : deux postes (cas réel Qonto)
    assert not similar_titles("Business Developer France - Account Growth France",
                              "Business Developer Germany - Account Growth Germany (m/w/d)")
    assert similar_titles("Growth Manager - Rennes", "Growth Manager H/F")
    assert same_offer({"company": "Kerlab", "title": "Growth Manager - Rennes", "location": "Rennes"},
                      {"company": "Kerlab SAS", "title": "Growth Manager H/F", "location": "Rennes (35)"})


def _base(**kw):
    d = dict(url="https://x", title="Growth Manager (H/F)", company="Kerlab", location="Rennes (35)", description=FULL)
    d.update(kw)
    return d


def test_doublon_flou_entre_sites(session):
    first = sourcer.upsert_offer(session, source="alerte_linkedin", external_id="1", **_base())
    assert first
    dup = sourcer.upsert_offer(session, source="alerte_hellowork", external_id="2",
                               **_base(title="Growth manager - CDI - Rennes", company="KERLAB SAS",
                                       location="35000 Rennes", url="https://hw"))
    assert dup is None
    assert session.query(Offer).count() == 1
    assert first.other_sources == [{"source": "alerte_hellowork", "external_id": "2", "url": "https://hw"}]


def test_deux_villes_deux_offres(session):
    assert sourcer.upsert_offer(session, source="lever", external_id="1", **_base())
    assert sourcer.upsert_offer(session, source="lever", external_id="2", **_base(location="Nantes (44)"))


def test_version_complete_remplace_l_extrait_et_renote(session):
    partial = sourcer.upsert_offer(session, source="alerte_indeed", external_id="jk1",
                                   **_base(description=PARTIAL, title="Growth Manager", url="https://indeed"))
    partial.score = Score(total=40, breakdown={}, ats_keywords=[], red_flags=[])
    partial.set_status(OfferStatus.SCORED, "score 40")
    partial.set_status(OfferStatus.REJECTED, "score 40 < seuil 75")
    session.flush()

    again = sourcer.upsert_offer(session, source="teamtailor", external_id="kerlab:9", ats_type="teamtailor",
                                 apply_url="https://kerlab.teamtailor.com/jobs/9", salary_min=45000,
                                 **_base(url="https://kerlab.teamtailor.com/jobs/9"))
    assert again is partial                          # renvoyée pour repasser dans le pipeline
    assert partial.status == OfferStatus.SCRAPED and partial.score is None
    assert partial.description == FULL and partial.ats_type == "teamtailor"
    assert partial.apply_url == "https://kerlab.teamtailor.com/jobs/9" and partial.salary_min == 45000
    assert session.query(Offer).count() == 1


def test_rejet_manuel_et_offre_envoyee_intouchables(session):
    o = sourcer.upsert_offer(session, source="alerte_indeed", external_id="jk2", **_base(description=PARTIAL))
    o.score = Score(total=80, breakdown={}, ats_keywords=[], red_flags=[])
    o.set_status(OfferStatus.SCORED, "score 80")
    o.set_status(OfferStatus.REJECTED, "pas intéressé")              # refus manuel dans le dashboard
    session.flush()
    assert sourcer.upsert_offer(session, source="lever", external_id="k:1", ats_type="lever", **_base()) is None
    assert o.status == OfferStatus.REJECTED and o.description == PARTIAL
    assert [x["source"] for x in o.other_sources] == ["lever"]


def test_version_moins_riche_n_ecrase_rien(session):
    o = sourcer.upsert_offer(session, source="lever", external_id="k:1", ats_type="lever", **_base())
    assert sourcer.upsert_offer(session, source="alerte_indeed", external_id="jk3",
                                **_base(description=PARTIAL, contact_email="rh@kerlab.fr")) is None
    assert o.description == FULL and o.ats_type == "lever"
    assert o.contact_email == "rh@kerlab.fr"                          # info manquante récupérée
