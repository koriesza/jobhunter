"""Offre d'origine d'une offre Jooble : redirection /away suivie avec Firecrawl, recherche web via Monid
(gratuit) puis Firecrawl en secours. Aucun réseau : client httpx avec MockTransport, clés factices."""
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


def _monid_ok(output: dict, run_id: str = "r1") -> httpx.Response:
    return httpx.Response(200, json={"runId": run_id, "status": "COMPLETED", "output": output})


def test_redirection_jooble():
    appels: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        appels.append(str(request.url))
        body = json.loads(request.content)
        assert body["url"] == "https://fr.jooble.org/away/5114339595364665741"
        return _scrape(PMEJOB_URL, title=TITRE, markdown="# " + TITRE + "\n\nAnnonce complète de l'offre…")

    t = origine.trouver(_offre(), client=_client(handler), api_key="test", monid_key="")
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

    t = origine.trouver(_offre(), client=_client(handler), api_key="test", monid_key="")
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

    assert origine.trouver(_offre(), client=_client(handler), api_key="test", monid_key="") is None


def test_expiree():
    def handler(request: httpx.Request) -> httpx.Response:
        return _scrape(PMEJOB_URL, title=TITRE,
                       markdown="# " + TITRE + "\n\nCette offre n'est plus disponible.")

    t = origine.trouver(_offre(), client=_client(handler), api_key="test", monid_key="")
    assert t is not None
    assert t["url"] == PMEJOB_URL
    assert t["expiree"] is True


def test_sans_cle():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("aucun appel ne doit avoir lieu sans clé")

    assert origine.trouver(_offre(), client=_client(handler), api_key="", monid_key="") is None


def test_monid_seul_recherche_et_fetch():
    appels: list[tuple[str, str]] = []
    fetch_urls: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert "firecrawl.dev" not in url
        assert url == "https://api.monid.ai/v1/run"
        assert request.headers.get("authorization") == "Bearer monid-test"
        body = json.loads(request.content)
        appels.append((body["provider"], body["endpoint"]))
        if body["endpoint"] == "/free/search":
            qp = body["input"]["queryParams"]
            assert qp["query"] == f'"{TITRE}" "{ENTREPRISE}"'
            assert qp["exclude_domains"] == origine.EXCLUS_MONID
            assert qp["location"] == "FR"
            assert qp["language"] == "fr"
            assert qp["purpose"] == "Retrouver l'offre d'emploi sur le site de l'employeur"
            return _monid_ok({"results": [
                {"url": "https://fr.indeed.com/viewjob?jk=1", "title": TITRE, "snippet": ENTREPRISE},
                {"url": PMEJOB_Y, "title": TITRE, "snippet": ENTREPRISE},
            ]}, run_id="r-search")
        if body["endpoint"] == "/free/fetch":
            fb = body["input"]["body"]
            assert fb["format"] == "markdown"
            assert fb["per_url_timeout_ms"] == 60000
            fetch_urls.append(fb["urls"])
            return _monid_ok({"results": [
                {"url": PMEJOB_Y, "title": "", "text": f"# {TITRE}\n\n{ENTREPRISE}\n\nAnnonce complète…"},
            ]}, run_id="r-fetch")
        raise AssertionError(f"endpoint inattendu : {body}")

    t = origine.trouver(_offre(), client=_client(handler), api_key="", monid_key="monid-test")
    assert t == {"url": PMEJOB_Y, "methode": "recherche", "expiree": False}
    assert appels == [("tinyfish", "/free/search"), ("tinyfish", "/free/fetch")]
    assert fetch_urls == [[PMEJOB_Y]]


def test_monid_erreur_500_secours_firecrawl():
    appels: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        appels.append(url)
        if "api.monid.ai" in url:
            return httpx.Response(500, json={"error": "Internal Server Error"})
        if "v2/scrape" in url:
            body = json.loads(request.content)
            if "/away/" in body["url"]:
                return _scrape("https://fr.jooble.org/desc/5114339595364665741?ckey=x", markdown="# " + TITRE)
            if body["url"] == PMEJOB_Y:
                return _scrape(PMEJOB_Y, title=TITRE, html=_jsonld_html(TITRE, ENTREPRISE),
                               markdown=f"# {TITRE}\n\n{ENTREPRISE}")
            return httpx.Response(404)
        if "v2/search" in url:
            return httpx.Response(200, json={"success": True, "data": {"web": [
                {"url": PMEJOB_Y, "title": TITRE},
            ]}})
        raise AssertionError(f"URL inattendue : {url}")

    t = origine.trouver(_offre(), client=_client(handler), api_key="fc-test", monid_key="monid-test")
    assert t == {"url": PMEJOB_Y, "methode": "recherche", "expiree": False}
    assert any("api.monid.ai/v1/run" in u for u in appels)
    assert any("v2/search" in u for u in appels)


def test_monid_max_3_urls_ordre_et_expiree():
    u1 = "https://www.pmejob.fr/emploi/1"
    u2 = "https://www.pmejob.fr/emploi/2"
    u3 = "https://www.pmejob.fr/emploi/3"
    u4 = "https://www.pmejob.fr/emploi/4"
    fetch_urls: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["endpoint"] == "/free/search":
            return _monid_ok({"results": [
                {"url": u1, "title": "Offre 1"},
                {"url": u2, "title": "Offre 2"},
                {"url": u3, "title": "Offre 3"},
                {"url": u4, "title": "Offre 4"},
            ]})
        if body["endpoint"] == "/free/fetch":
            fetch_urls.append(body["input"]["body"]["urls"])
            # Retournés dans le désordre : u1 doit quand même être testé avant u2
            return _monid_ok({"results": [
                {"url": u2, "title": TITRE, "text": f"# {TITRE}\n\n{ENTREPRISE}\n\nOffre active."},
                {"url": u1, "title": TITRE, "text": f"# {TITRE}\n\n{ENTREPRISE}\n\nCette offre n'est plus disponible."},
            ]})
        raise AssertionError(f"endpoint inattendu : {body}")

    t = origine.trouver(_offre(), client=_client(handler), api_key="", monid_key="monid-test")
    assert fetch_urls == [[u1, u2, u3]]
    assert t == {"url": u1, "methode": "recherche", "expiree": True}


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
