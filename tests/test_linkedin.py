"""Offres LinkedIn : page publique relue quand l'annonce manque (page de connexion, offre ajoutée à la main)."""
import httpx
import pytest

from app.agents import ats_boards, enrich, linkedin, sourcer
from app.models import Offer, OfferStatus, Score

ANNONCE = "Dans le cadre d'un programme d'adoption de l'IA générative, vous accompagnerez les équipes. " * 6
PAGE = f"""<html><body>
<h2 class="top-card-layout__title font-sans topcard__title">Développeur IA (F/H)</h2>
<a class="topcard__org-name-link topcard__flavor--black-link" href="x"> Groupe SII </a>
<span class="topcard__flavor topcard__flavor--bullet"> Rennes </span>
<div class="show-more-less-html__markup show-more-less-html__markup--clamp-after-5"><strong>Contexte</strong><p>{ANNONCE}</p></div>
<ul class="description__job-criteria-list"><li class="description__job-criteria-item">
<h3 class="description__job-criteria-subheader"> Type d’emploi </h3>
<span class="description__job-criteria-text description__job-criteria-text--criteria"> Temps plein </span></li></ul>
</body></html>"""
MUR = ("S’inscrire sur LinkedIn\nE-mail\nMot de passe (6 caractères ou plus)\n\nEn cliquant sur Accepter et "
       "s’inscrire, vous acceptez les Conditions d’utilisation de LinkedIn.\n\nAccepter et s’inscrire\n\n"
       "[ANNONCE COMPLÈTE INACCESSIBLE — seules les informations de l'email d'alerte sont connues]\n"
       "Intitulé : Développeur IA (F/H)\nGroupe SII · Rennes (Hybride)\nRecrutement actif")


@pytest.fixture
def pages(monkeypatch):
    """Faux LinkedIn : réponses servies dans l'ordre, adresses demandées notées."""
    state = {"reponses": [], "urls": []}

    def handler(req):
        state["urls"].append(str(req.url))
        code, body = state["reponses"].pop(0) if state["reponses"] else (200, PAGE)
        return httpx.Response(code, text=body)
    real = linkedin.PublicReader.__init__

    def init(self, client=None, sleep=lambda s: None, interval=0):
        real(self, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=sleep, interval=interval)
    monkeypatch.setattr(linkedin.PublicReader, "__init__", init)
    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: None)     # pas de page carrières
    monkeypatch.setattr(ats_boards, "Cache", lambda *a, **k: None)
    return state


def _rejetee_a_completer(session, **kw) -> Offer:
    d = dict(source="alerte_linkedin", external_id="4480516567", url="https://www.linkedin.com/jobs/view/4480516567/",
             apply_url="https://www.linkedin.com/jobs/view/4480516567/", ats_type="linkedin",
             title="S’inscrire | LinkedIn", company="Groupe SII · Rennes (Hybride)", location=None, description=MUR)
    d.update(kw)
    o = sourcer.upsert_offer(session, **d)
    o.score = Score(total=64, breakdown={}, ats_keywords=[], red_flags=[])
    o.set_status(OfferStatus.SCORED, "score 64")
    o.set_status(OfferStatus.REJECTED, "score 64 < seuil 70 — à compléter (annonce partielle)")
    session.flush()
    return o


def test_page_publique_lue():
    d = linkedin.parse_public_page(PAGE)
    assert d["title"] == "Développeur IA (F/H)" and d["company"] == "Groupe SII" and d["location"] == "Rennes"
    assert d["contract_type"] == "Temps plein" and d["description"].startswith("Contexte") and not d["closed"]
    assert linkedin.job_id("https://fr.linkedin.com/jobs/view/developpeur-ia-f-h-at-sii-4480516567?trk=x") == "4480516567"


def test_page_de_connexion_reconnue():
    assert linkedin.is_login_wall("", MUR)
    assert linkedin.is_login_wall('<a href="https://www.linkedin.com/authwall?x">', "")
    assert not linkedin.is_login_wall(PAGE, ANNONCE * 6)


def test_offre_enregistree_sur_la_page_de_connexion_completee_et_renotee(session, pages):
    o = _rejetee_a_completer(session)
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert pages["urls"] == [linkedin.PUBLIC_URL.format("4480516567")]
    assert o.status == OfferStatus.SCRAPED and o.score is None
    assert o.title == "Développeur IA (F/H)" and o.company == "Groupe SII" and o.location == "Rennes"
    assert o.description.startswith("Contexte") and "S’inscrire" not in o.description


def test_offre_ajoutee_a_la_main_sans_texte_completee(session, pages):
    o = _rejetee_a_completer(session, source="manual", external_id="m1", title="AI Generalist Paris 2026",
                             company="RemoExperts", location="France (À distance)", description="")
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert o.description.startswith("Contexte") and o.company == "RemoExperts"   # entreprise sûre : gardée


def test_offre_fermee_rejetee(session, pages):
    pages["reponses"] = [(200, PAGE.replace("</body>", "<figcaption>N’accepte plus de candidatures</figcaption></body>"))]
    o = _rejetee_a_completer(session)
    assert enrich.enrich_partial_offers(session) == []
    assert o.status == OfferStatus.REJECTED and o.history[-1].note == enrich.CLOSED_NOTE


def test_linkedin_refuse_on_s_arrete_et_on_reessaie_plus_tard(session, pages):
    a = _rejetee_a_completer(session)
    b = _rejetee_a_completer(session, external_id="4480516568", url="https://www.linkedin.com/jobs/view/4480516568/",
                             company="Autre · Brest", title="Autre poste")
    pages["reponses"] = [(429, "Too many requests")]
    assert enrich.enrich_partial_offers(session) == []
    assert len(pages["urls"]) == 1                                   # plus aucune lecture après le refus
    assert a.description == MUR and b.description == MUR


def test_alerte_linkedin_separe_l_entreprise_et_le_lieu():
    from app.agents.alerts import _info_from_context
    from app.matching import is_unknown_company

    assert _info_from_context("Fastly · Paris (À distance)\nRecrutement actif") == {
        "company": "Fastly", "location": "Paris (À distance)"}
    assert _info_from_context("Apaleo · Paris, Île-de-France, France") == {"company": "Apaleo", "location": None}
    assert _info_from_context("Brevo\nRennes (35)\nCDI") == {"company": "Brevo", "location": "Rennes (35)"}
    assert _info_from_context("") == {"company": "", "location": None}
    assert is_unknown_company("Enseigne non disponible")


def test_titre_de_page_linkedin_nettoye():
    from app.agents.alerts import titre_propre

    assert titre_propre("Growth Manager, Sage Experience chez Sage — Paris | LinkedIn Jobs") == \
        "Growth Manager, Sage Experience"
    assert titre_propre("AI Deployment &amp;amp; Value Lead H/F chez Manutan Group — Gonesse | LinkedIn Jobs") == \
        "AI Deployment & Value Lead H/F"
    assert titre_propre("Chargé de marketing chez le client") == "Chargé de marketing chez le client"
    assert titre_propre("") == ""
