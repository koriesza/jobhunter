"""Lecteurs d'ATS et détection automatique, sans réseau (réponses simulées)."""
import httpx
import pytest

from app.agents import ats_boards, sourcer
from app.config import load_criteres

TT_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel><title>Kerlab</title>
<item><title>Growth Manager</title><description>&lt;p&gt;Pilotez l'acquisition.&lt;/p&gt;</description>
<link>https://kerlab.teamtailor.com/jobs/9-growth-manager</link><remoteStatus>hybrid</remoteStatus><guid>g9</guid>
<tt:locations><tt:location><tt:name>Rennes</tt:name><tt:city>Rennes</tt:city><tt:country>France</tt:country></tt:location></tt:locations>
</item></channel></rss>"""

ROUTES = {
    "https://kerlab.teamtailor.com/jobs.rss": (200, TT_RSS),
    "https://bunq.recruitee.com/api/offers/": (200, {"offers": [
        {"id": 7, "title": "Partnership Manager", "company_name": "bunq", "careers_url": "https://c/o/pm",
         "careers_apply_url": "https://c/o/pm/c/new", "location": "Amsterdam", "remote": False, "hybrid": True,
         "salary": {"min": "4000", "max": "5000", "period": "month"}, "description": "<p>Deals</p>",
         "requirements": "<ul><li>3 ans</li></ul>", "employment_type_code": "fulltime_permanent"}]}),
    "https://apply.workable.com/api/v1/widget/accounts/acme": (200, {"name": "Acme Corp", "jobs": [
        {"title": "Head of Growth", "shortcode": "AB12", "url": "https://apply.workable.com/j/AB12",
         "application_url": "https://apply.workable.com/j/AB12/apply", "city": "Paris", "country": "France",
         "telecommuting": True, "description": "<p>Growth</p>"}]}),
    "https://api.smartrecruiters.com/v1/companies/ubi/postings": (200, {"totalFound": 1, "content": [
        {"id": "55", "name": "Growth Manager", "company": {"name": "Ubi"}, "location": {"city": "Rennes", "country": "fr"},
         "ref": "https://api.smartrecruiters.com/v1/companies/ubi/postings/55"}]}),
    "https://api.smartrecruiters.com/v1/companies/ubi/postings/55": (200, {
        "postingUrl": "https://jobs.smartrecruiters.com/Ubi/55", "applyUrl": "https://jobs.smartrecruiters.com/Ubi/55?oga=true",
        "jobAd": {"sections": {"jobDescription": {"title": "Missions", "text": "<p>Acquisition</p>"}}}}),
    "https://api.ashbyhq.com/posting-api/job-board/alan": (200, {"jobs": [
        {"id": "u1", "title": "Growth Lead", "location": "Paris", "isRemote": True, "workplaceType": "Hybrid",
         "jobUrl": "https://jobs.ashbyhq.com/alan/u1", "applyUrl": "https://jobs.ashbyhq.com/alan/u1/application",
         "descriptionPlain": "Lead growth", "isListed": True}]}),
}


@pytest.fixture
def fake_http(monkeypatch):
    calls = []

    def get(url, params=None, **kw):
        calls.append(url)
        status, body = ROUTES.get(url, (404, "Not Found"))
        req = httpx.Request("GET", url)
        if isinstance(body, dict):
            return httpx.Response(status, json=body, request=req)
        return httpx.Response(status, text=body, request=req)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(ats_boards.time, "sleep", lambda s: None)
    return calls


def test_lecteurs(fake_http):
    tt = ats_boards.fetch_board("teamtailor", "kerlab")
    assert tt.company_name == "Kerlab" and tt.jobs[0]["location"] == "Rennes, France"
    assert tt.jobs[0]["remote_policy"] == "hybride" and "Pilotez l'acquisition." in tt.jobs[0]["description"]

    rc = ats_boards.fetch_board("recruitee", "bunq").jobs[0]
    assert rc["salary_min"] == 48000 and "- 3 ans" in rc["description"] and rc["apply_url"].endswith("/c/new")

    wk = ats_boards.fetch_board("workable", "acme")
    assert wk.company_name == "Acme Corp" and wk.jobs[0]["remote_policy"] == "full_remote"

    sr = ats_boards.fetch_board("smartrecruiters", "ubi").jobs[0]
    assert "Acquisition" in sr["description"] and sr["apply_url"].endswith("oga=true")

    ab = ats_boards.fetch_board("ashby", "alan").jobs[0]
    assert ab["remote_policy"] == "hybride" and ab["apply_url"].endswith("/application")

    with pytest.raises(ats_boards.BoardNotFound):
        ats_boards.fetch_board("recruitee", "inconnue")


def test_detail_smartrecruiters_seulement_si_utile(fake_http):
    ats_boards.fetch_board("smartrecruiters", "ubi", want=lambda t: False)
    assert not any(u.endswith("/55") for u in fake_http)


def test_detection_par_nom_avec_cache(fake_http, tmp_path):
    cache = ats_boards.Cache(tmp_path / "ats.json")
    assert ats_boards.detect("Kerlab SAS", cache) == {"ats": "teamtailor", "slug": "kerlab"}
    n = len(fake_http)
    assert ats_boards.detect("Kerlab", cache) == {"ats": "teamtailor", "slug": "kerlab"}   # cache : 0 requête
    assert len(fake_http) == n
    assert ats_boards.detect("Entreprise Fantôme", cache) is None
    assert ats_boards.Cache(tmp_path / "ats.json").get("entreprise fantome") == (True, None)  # échec mémorisé


def test_detection_refuse_un_homonyme():
    B = ats_boards.Board
    assert ats_boards._name_ok("Acme", B("workable", "acme", "Acme Corp"))
    assert not ats_boards._name_ok("Acme Énergie", B("workable", "acme", "Acme Pharma"))
    # ATS sans nom affiché : l'identifiant doit reprendre le nom entier
    assert ats_boards._name_ok("Kerlab Group", B("lever", "kerlab"))
    assert not ats_boards._name_ok("Kerlab Santé", B("lever", "kerlab"))


def test_detection_par_url():
    assert ats_boards.parse_ats_url("https://jobs.eu.lever.co/qonto/123") == ("lever", "qonto")
    assert ats_boards.parse_ats_url("https://job-boards.greenhouse.io/doctolib/jobs/1") == ("greenhouse", "doctolib")
    assert ats_boards.parse_ats_url("https://kerlab.teamtailor.com/jobs") == ("teamtailor", "kerlab")
    assert ats_boards.parse_ats_url("https://apply.workable.com/j/AB12") is None


def test_sourcing_depuis_la_config(fake_http, tmp_path):
    cache = ats_boards.Cache(tmp_path / "c.json")
    cache.put("ubi", {"ats": "smartrecruiters", "slug": "ubi"}, "Ubi")      # entreprise vue dans une alerte
    src = {"ats_boards": ["recruitee:bunq", "mauvais-format"], "entreprises_cibles": ["Kerlab"]}
    targets = list(ats_boards.iter_targets(src, cache))
    assert targets == [("recruitee", "bunq", None), ("teamtailor", "kerlab", "Kerlab"), ("smartrecruiters", "ubi", "Ubi")]
    assert len(list(ats_boards.iter_targets({**src, "suivre_entreprises_detectees": False}, cache))) == 2
    jobs = list(sourcer.from_board("teamtailor", "kerlab", load_criteres(), "Kerlab"))
    assert jobs[0]["source"] == "teamtailor" and jobs[0]["external_id"] == "kerlab:g9" and jobs[0]["company"] == "Kerlab"


def test_stages_ecartes_des_la_collecte():
    c = load_criteres()
    assert sourcer.title_excluded("Growth Operations Apprentice", c)
    assert sourcer.title_excluded("Marketing Operations Intern (x/f/m) - Milan", c)
    assert not sourcer.title_excluded("International Growth Manager", c)
