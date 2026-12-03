"""Offre d'origine d'une offre Jooble : redirection /away suivie avec Firecrawl, recherche web en secours.
Aucun réseau : client httpx avec MockTransport, clé factice."""
import json

import httpx

from app.agents import origine
from app.models import Offer

TITRE = "Directeur / Directrice communication et marketing digital"
ENTREPRISE = "Bras Droit des Dirigeants"
JOOBLE_URL = "https://fr.jooble.org/desc/5114339595364665741?ckey=x"
PMEJOB_URL = "https://www.pmejob.fr/emploi/x-1055589"
PMEJOB_Y = "https://www.pmejob.fr/emploi/y"


def _offre() -> Offer:
    return Offer(source="jooble", external_id="5114339595364665741", url=JOOBLE_URL,
                 title=TITRE, company=ENTREPRISE, location="Paris (75)",
                 description="Description de l'offre d'origine…", content_hash="origine1")


def _scrape(url_final: str, title: str = "", html: str = "", markdown: str = "") -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": {
        "metadata": {"url": url_final, "sourceURL": JOOBLE_URL, "title": title},
        "rawHtml": html, "markdown": markdown}})


def _jsonld_html(title: str, company: str) -> str:
    return ('<html><head><script type="application/ld+json">'
            + json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "title": title,
                          "hiringOrganization": {"@type": "Organization", "name": company}}, ensure_ascii=False)
            + "</script></head><body><h1>" + title + "</h1></body></html>")


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_redirection_jooble():
    appels: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        appels.append(str(request.url))
        body = json.loads(request.content)
        assert body["url"] == "https://fr.jooble.org/away/5114339595364665741"
        return _scrape(PMEJOB_URL, title=TITRE, markdown="# " + TITRE + "\n\nAnnonce complète de l'offre…")

    t = origine.trouver(_offre(), client=_client(handler), api_key="test")
    assert t == {"url": PMEJOB_URL, "methode": "redirection", "expiree": False}
    assert not any("v2/search" in u for u in appels)      # la recherche n'est pas appelée


def test_redirection_reste_sur_jooble_puis_recherche():
    lus: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "v2/scrape" in url:
            body = json.loads(request.content)
            lus.append(body["url"])
            if "/away/" in body["url"]:
                return _scrape("https://fr.jooble.org/desc/5114339595364665741?ckey=x",
                               markdown="# " + TITRE)      # la redirection reste sur Jooble
            if "pmejob.fr" in body["url"]:
                return _scrape(PMEJOB_Y, title=TITRE, html=_jsonld_html(TITRE, ENTREPRISE),
                               markdown="# " + TITRE + "\n\n" + ENTREPRISE)
            return httpx.Response(404)
        return httpx.Response(200, json={"success": True, "data": {"web": [
            {"url": "https://fr.indeed.com/viewjob?jk=1", "title": TITRE},
            {"url": PMEJOB_Y, "title": TITRE},
        ]}})

    t = origine.trouver(_offre(), client=_client(handler), api_key="test")
    assert t is not None
    assert t["url"] == PMEJOB_Y
    assert t["methode"] == "recherche"
    assert t["expiree"] is False
    assert not any("indeed.com" in u for u in lus)        # résultat agrégateur : jamais lu


def test_recherche_autre_offre_refusee():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "v2/scrape" in url:
            body = json.loads(request.content)
            if "/away/" in body["url"]:
                return _scrape("https://fr.jooble.org/desc/5114339595364665741?ckey=x", markdown="# " + TITRE)
            return _scrape(PMEJOB_Y, title="Comptable",
                           html=_jsonld_html("Comptable", "Autre Entreprise"), markdown="# Comptable")
        return httpx.Response(200, json={"success": True, "data": {"web": [
            {"url": PMEJOB_Y, "title": "Comptable"},
        ]}})

    assert origine.trouver(_offre(), client=_client(handler), api_key="test") is None


def test_expiree():
    def handler(request: httpx.Request) -> httpx.Response:
        return _scrape(PMEJOB_URL, title=TITRE,
                       markdown="# " + TITRE + "\n\nCette offre n'est plus disponible.")

    t = origine.trouver(_offre(), client=_client(handler), api_key="test")
    assert t is not None
    assert t["url"] == PMEJOB_URL
    assert t["expiree"] is True


def test_sans_cle():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("aucun appel ne doit avoir lieu sans clé Firecrawl")

    assert origine.trouver(_offre(), client=_client(handler), api_key="") is None


def test_executor_utilise_origine(monkeypatch):
    import app.agents.executor as ex
    import app.notify as notify_mod
    from app.agents import autopilot, origine
    from app.db import SessionLocal, init_db
    from app.models import Offer, OfferStatus
    from tests.test_api import _seed

    monkeypatch.setattr(notify_mod, "notify", lambda t: None)
    init_db()
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.url = JOOBLE_URL
    o.apply_url = None
    o.ats_type = None
    o.contact_email = None
    o.set_status(OfferStatus.APPROVED)
    s.commit()
    s.close()

    monkeypatch.setattr(autopilot, "find_direct_form", lambda offer: None)
    monkeypatch.setattr(origine, "trouver",
                        lambda offer: {"url": PMEJOB_URL, "methode": "redirection", "expiree": False})
    appels: list[dict] = []

    def faux_fill(url, data, **kw):
        appels.append({"url": url, "ats_type": kw.get("ats_type")})
        return ("cancelled", ex.FillReport(), None)

    monkeypatch.setattr(ex, "fill_and_wait", faux_fill)

    ex.run_for_offer(oid)

    assert appels == [{"url": PMEJOB_URL, "ats_type": None}]
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.apply_url == PMEJOB_URL
    assert o.ats_type is None
    s.close()


def test_route_origine(monkeypatch):
    from fastapi.testclient import TestClient

    from app.agents import origine
    from app.api.main import app
    from app.db import SessionLocal, init_db
    from app.models import Offer
    from tests.test_api import _seed

    init_db()
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.url = JOOBLE_URL
    o.apply_url = None
    s.commit()
    s.close()

    monkeypatch.setattr(origine, "trouver",
                        lambda offer: {"url": PMEJOB_URL, "methode": "redirection", "expiree": False})
    c = TestClient(app)

    r = c.get(f"/offers/{oid}")
    assert r.status_code == 200 and "Trouver l'offre d'origine" in r.text

    r = c.post(f"/offers/{oid}/origine", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/offers/{oid}?origine=trouvee"
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.apply_url == PMEJOB_URL
    assert o.ats_type is None
    s.close()

    r = c.get(f"/offers/{oid}?origine=trouvee")
    assert r.status_code == 200 and "Offre d'origine trouvée" in r.text
