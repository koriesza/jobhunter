"""Annonces Indeed lues avec Firecrawl (option) quand l'employeur ne publie pas l'annonce."""
import json

import httpx
import pytest

from app import reglages as R
from app.agents import ats_boards, enrich, indeed, sourcer
from app.agents.dedup import PARTIAL_MARK
from app.models import OfferStatus, Score

PARTIAL = f"{PARTIAL_MARK} — seules les informations de l'email d'alerte sont connues]\nIntitulé : Chargé de marketing H/F\nKerlab\nRennes (35)"
MISSIONS = "Vos missions : piloter les campagnes d'acquisition, HubSpot, automatisations n8n, reporting. " * 8
DESC_HTML = "<div><h2>Description du poste</h2><p>" + MISSIONS + "</p><ul><li>CDI à Rennes</li></ul></div>"
MARKDOWN = "##### Chargé de marketing digital H/F\n\nKerlab\n\nRennes (35)\n\nDe 32 000 € à 38 000 € par an - CDI\n\nDescription du poste\n\n" + MISSIONS


def page(desc_html: str = DESC_HTML) -> str:
    data = {"jobInfoWrapperModel": {"jobInfoModel": {
        "jobInfoHeaderModel": {"companyName": "Kerlab", "formattedLocation": "35000 Rennes",
                               "jobTitle": "Chargé de marketing digital H/F"},
        "jobMetadataHeaderModel": {"jobType": "CDI"},
        "sanitizedJobDescription": desc_html}}}
    return "<html><script>window._rootProps = " + json.dumps(data) + ";</script></html>"


class Fake:
    """Firecrawl simulé : réponses données dans l'ordre, requêtes notées."""
    def __init__(self, *responses):
        self.responses, self.calls, self.pauses = list(responses), [], []

    def client(self):
        def handler(request):
            self.calls.append(json.loads(request.content))
            status, body = self.responses.pop(0) if self.responses else (200, {"data": {"rawHtml": page(), "markdown": MARKDOWN}})
            return httpx.Response(status, json=body)
        return httpx.Client(transport=httpx.MockTransport(handler))


OK = (200, {"success": True, "data": {"rawHtml": page(), "markdown": MARKDOWN}})


@pytest.fixture
def fc(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: None)     # pas de page carrières
    monkeypatch.setattr(ats_boards, "Cache", lambda *a, **k: None)
    monkeypatch.setattr(indeed, "enabled", lambda c=None: True)
    real = indeed.FirecrawlReader
    monkeypatch.setattr(indeed, "FirecrawlReader", lambda: real(api_key="fc-test", client=fake.client(), sleep=fake.pauses.append))
    return fake


def _indeed(session, **kw):
    d = dict(source="alerte_indeed", external_id="jk1", url="https://fr.indeed.com/viewjob?jk=1",
             apply_url="https://fr.indeed.com/viewjob?jk=1", ats_type="indeed", title="Chargé de marketing H/F",
             company="Kerlab", location="Rennes (35)", description=PARTIAL)
    d.update(kw)
    return sourcer.upsert_offer(session, **d)


def test_lecture_de_la_page_indeed():
    f = indeed.parse_indeed_page(page(), MARKDOWN)
    assert f["title"] == "Chargé de marketing digital H/F" and f["company"] == "Kerlab"
    assert f["location"] == "35000 Rennes" and f["contract_type"] == "CDI"
    assert f["description"].startswith("Description du poste") and "HubSpot" in f["description"]
    assert (f["salary_min"], f["salary_max"]) == (32000, 38000)


@pytest.mark.parametrize("text,expected", [
    ("De 22 300 € à 35 000 € par an", (22300, 35000)),
    ("2 500 € par mois", (30000, 30000)),
    ("De 12,50 € à 14 € par heure", (20087, 22498)),
    ("Salaire selon profil", (None, None)),
])
def test_salaire(text, expected):
    assert indeed.parse_salary(text) == expected


def test_page_sans_donnees_embarquees_lit_le_texte():
    f = indeed.parse_indeed_page("<html></html>", "Menu\nRechercher\n" + MARKDOWN)
    assert f["description"].startswith("Description du poste") and not f["title"]


def test_offre_completee_avant_notation(session, fc):
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert "HubSpot" in o.description and o.title == "Chargé de marketing digital H/F"
    assert o.salary_min == 32000 and o.contract_type == "CDI" and o.firecrawl_tried_at is not None
    assert o.status == OfferStatus.SCRAPED and o.apply_url == "https://fr.indeed.com/viewjob?jk=1"
    assert fc.calls[0]["url"] == "https://fr.indeed.com/viewjob?jk=1"


def test_ancienne_offre_rejetee_par_le_score_est_renotee(session, fc):
    o = _indeed(session)
    o.score = Score(total=40, breakdown={}, ats_keywords=[], red_flags=[])
    o.set_status(OfferStatus.SCORED, "score 40")
    o.set_status(OfferStatus.REJECTED, "score 40 < seuil 70")
    o.enrich_tried_at = enrich.utcnow()          # employeur déjà cherché récemment : seul Firecrawl est essayé
    session.flush()
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert o.status == OfferStatus.SCRAPED and o.score is None and "HubSpot" in o.description


def test_offre_ecartee_par_un_filtre_pas_de_credit(session, fc):
    _indeed(session, title="Stage marketing digital", external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2")
    _indeed(session, location="Lyon (69)", external_id="jk3", url="https://fr.indeed.com/viewjob?jk=3")
    assert enrich.enrich_partial_offers(session) == []
    assert fc.calls == []


def test_page_bloquee_ou_vide(session, fc):
    fc.responses = [(200, {"data": {"rawHtml": "<div id='cf-chl-widget'></div>", "markdown": "Requête bloquée"}})]
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == []
    assert o.description == PARTIAL and o.firecrawl_tried_at is not None
    # pas de nouvel essai avant quelques jours
    assert enrich.enrich_partial_offers(session) == [] and len(fc.calls) == 1


def test_credits_epuises_arrete_le_passage(session, fc):
    fc.responses = [(402, {"error": "Payment required"})]
    _indeed(session)
    _indeed(session, external_id="jk4", url="https://fr.indeed.com/viewjob?jk=4", company="Breizh Auto")
    enrich.enrich_partial_offers(session)
    assert len(fc.calls) == 1


def test_option_coupee_aucun_appel(session, fc, monkeypatch):
    monkeypatch.setattr(indeed, "enabled", lambda c=None: False)
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == []
    assert fc.calls == [] and o.firecrawl_tried_at is None


def test_enabled_demande_la_cle(monkeypatch):
    from app import config
    class S:
        firecrawl_api_key = ""
    monkeypatch.setattr(indeed, "get_settings", lambda: S)
    assert indeed.enabled({"alertes_email": {"firecrawl": True}}) is False
    S.firecrawl_api_key = "fc-x"
    assert indeed.enabled({"alertes_email": {"firecrawl": True}}) is True
    assert indeed.enabled({"alertes_email": {}}) is False


def test_interrupteur_du_formulaire():
    assert R._firecrawl_changes({}) == {}
    assert R._firecrawl_changes({"firecrawl_form": "1", "alertes_firecrawl": "on"}) == {("alertes_email", "firecrawl"): True}
    assert R._firecrawl_changes({"firecrawl_form": "1"}) == {}       # coupé et absent du fichier : rien n'est écrit


JOOBLE_MD = ("[aller sur la page d'accueil](https://fr.jooble.org/)\n\nCréer un profil\n\n# Growth Manager, Acquisition\n\n"
             "2 500 € a 3 100 €Estimé\n\nUpway\n\n[Paris](https://fr.jooble.org/emploi/Paris)\n\n"
             "[Postuler](https://fr.jooble.org/away/42?p=1)\n\nCe poste exige une présence locale. Veuillez consulter les offres.\n\n"
             + MISSIONS + "\n\nKey Responsibilities : Google Ads, Meta Ads.\n\n[Postuler](https://fr.jooble.org/away/42)\n\n"
             "L'offre d'emploi a été publiée il y a 3 jours\n\nSignaler cette offre d'emploi\n\nOffres d'emploi similaires\n\n- [Assistant social](x)")


def test_page_jooble():
    f = indeed.parse_jooble_page(JOOBLE_MD)
    assert f["title"] == "Growth Manager, Acquisition"
    assert f["description"].startswith("Vos missions") and f["description"].endswith("Meta Ads.")
    assert "Postuler" not in f["description"] and "Estimé" not in f["description"] and "Assistant social" not in f["description"]


def test_lien_jooble_away_lu_par_sa_page_desc():
    assert indeed.page_url("https://fr.jooble.org/away/-850?p=1&pos=43") == "https://fr.jooble.org/desc/-850"
    assert indeed.page_url("https://fr.jooble.org/desc/316?ckey=growth") == "https://fr.jooble.org/desc/316"
    assert indeed.page_url("https://www.welcometothejungle.com/fr/jobs/x") is None


def test_offre_jooble_completee(session, fc):
    fc.responses = [(200, {"data": {"rawHtml": "<html></html>", "markdown": JOOBLE_MD}})]
    o = _indeed(session, source="jooble", external_id="j42", url="https://fr.jooble.org/away/42?p=1", ats_type="jooble",
                title="Growth Manager, Acquisition", company="Upway", location="Rennes")
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert fc.calls[0]["url"] == "https://fr.jooble.org/desc/42" and "Google Ads" in o.description


def test_limite_par_minute_pause_puis_reprise(session, fc):
    fc.responses = [(429, {"error": "Rate limit exceeded"}), OK]
    a = _indeed(session)
    b = _indeed(session, external_id="jk5", url="https://fr.indeed.com/viewjob?jk=5", company="Breizh Auto")
    assert sorted(enrich.enrich_partial_offers(session)) == sorted([a.id, b.id])
    assert len(fc.calls) == 3 and 60 in fc.pauses              # pause, nouvel essai, puis l'offre suivante
    assert all(p <= indeed.MIN_INTERVAL_S for p in fc.pauses if p != 60)
