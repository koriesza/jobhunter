"""Pistes de contact des offres qualifiées : email publié par l'entreprise et LinkedIn."""
import json
import uuid
from datetime import timedelta
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import contacts
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus, utcnow

KERLAB_HOME = "<html><body><h1>Kerlab</h1><p>Kerlab accompagne les PME bretonnes dans leur croissance.</p></body></html>"
KERLAB_CONTACT = "<html><body><p>Kerlab, 12 rue de Brest, Rennes.</p><p>Candidatures : recrutement@kerlab.fr</p></body></html>"


def fake_get(pages: dict):
    def get(url):
        url = url.rstrip("/")
        return (200, url, pages[url]) if url in pages else (404, url, "")
    return get


SITE = fake_get({"https://kerlab.fr": KERLAB_HOME, "https://kerlab.fr/contact": KERLAB_CONTACT})


def _offer(session, **kw):
    d = dict(source="jooble", external_id=uuid.uuid4().hex, url="https://fr.jooble.org/desc/42",
             apply_url="https://fr.jooble.org/away/42", title="Growth Manager (H/F)", company="Kerlab",
             location="Rennes", description="Annonce. " * 50, content_hash=uuid.uuid4().hex, status=OfferStatus.SCORED)
    d.update(kw)
    o = Offer(**d)
    session.add(o)
    session.flush()
    return o


class FakeSite:
    """IA qui donne le site de l'entreprise."""
    def __init__(self, site="https://kerlab.fr"):
        self.site, self.calls = site, 0

    def complete_json(self, system, user, schema, validate=None, temperature=0.2):
        self.calls += 1
        return schema.model_validate({"cibles": [{"nom": "Kerlab", "site": self.site}]})


def search_client(rows, status=200):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(status, json={"success": True, "data": {"web": rows}})
    c = httpx.Client(transport=httpx.MockTransport(handler))
    c.calls = calls
    return c


ROWS = [
    {"url": "https://fr.linkedin.com/in/marie-durand-123?trk=x", "title": "Marie Durand - Talent Acquisition chez Kerlab | LinkedIn"},
    {"url": "https://www.linkedin.com/in/paul-martin", "title": "Paul Martin - Head of Growth @Kerlab | LinkedIn"},
    {"url": "https://www.linkedin.com/in/autre", "title": "Jean Autre - Recruteur chez Breizh Auto"},          # autre entreprise
    {"url": "https://www.google.com/goto?url=abc", "title": "Léa Roux - RH Kerlab"},                            # pas un lien LinkedIn
    {"url": "https://www.linkedin.com/company/kerlab", "title": "Kerlab | LinkedIn"},                            # page entreprise
]


def test_liens_de_recherche_linkedin():
    o = Offer(title="Responsable des partenariats H/F", company="Kerlab")
    links = contacts.linkedin_links(o)
    assert [l["label"] for l in links] == ["Recrutement", "Équipe du poste"]
    assert all(l["url"].startswith("https://www.linkedin.com/search/results/people/?keywords=") for l in links)
    assert '"Kerlab"' in unquote(links[0]["url"]) and "partenariats" in unquote(links[1]["url"])
    assert contacts.linkedin_links(Offer(title="X", company="Entreprise non précisée")) == []


def test_profils_linkedin_filtres_et_tries():
    o = Offer(title="Growth Manager", company="Kerlab")
    client = search_client(ROWS)
    found = contacts.linkedin_profiles(o, "fc-test", client)
    assert [(p["nom"], p["type"]) for p in found] == [("Marie Durand", "recrutement"), ("Paul Martin", "équipe")]
    assert found[0]["url"] == "https://fr.linkedin.com/in/marie-durand-123"
    assert 'site:linkedin.com/in "Kerlab"' in client.calls[0]["query"]


def test_candidats_de_site_hors_plateformes():
    o = Offer(company="Kerlab", contact_email="jobs@kerlab.fr", apply_url="https://kerlab.teamtailor.com/jobs/1",
              url="https://fr.indeed.com/viewjob?jk=1")
    assert contacts.site_candidates(o) == ["kerlab.fr"]
    o2 = Offer(company="Kerlab", url="https://fr.jooble.org/desc/1", apply_url=None, contact_email="x@gmail.com")
    llm = FakeSite()
    assert contacts.site_candidates(o2, llm) == ["https://kerlab.fr"] and llm.calls == 1


def test_pistes_trouvees_pour_une_offre_qualifiee(session, monkeypatch):
    monkeypatch.setattr(contacts, "config", lambda: contacts.DEFAULTS | {"linkedin_auto": True})
    monkeypatch.setattr(contacts, "get_settings", lambda: type("S", (), {"firecrawl_api_key": "fc-test"}))
    o = _offer(session)
    rejected = _offer(session, status=OfferStatus.REJECTED)
    n = contacts.run_contacts(session, llm=FakeSite(), get=SITE, client=search_client(ROWS))
    p = o.contact_info["pistes"]
    assert n == 1 and p["site"] == "https://kerlab.fr"
    assert p["emails"] == [{"email": "recrutement@kerlab.fr", "nature": "generique", "page": "https://kerlab.fr/contact"}]
    assert [x["nom"] for x in p["linkedin"]] == ["Marie Durand", "Paul Martin"]
    assert o.contact_email is None                       # rien n'est utilisé sans ton clic
    assert not (rejected.contact_info or {}).get("pistes")
    # une seule recherche par offre
    assert contacts.run_contacts(session, llm=FakeSite(), get=SITE, client=search_client(ROWS)) == 0


def test_site_d_une_autre_structure_ignore(session):
    o = _offer(session, company="Breizh Auto")
    contacts.run_contacts(session, llm=FakeSite(), get=SITE)
    assert o.contact_info["pistes"]["emails"] == [] and o.contact_info["pistes"]["site"] is None


def test_linkedin_auto_coupe_pas_de_credit(session, monkeypatch):
    monkeypatch.setattr(contacts, "get_settings", lambda: type("S", (), {"firecrawl_api_key": "fc-test"}))
    client = search_client(ROWS)
    o = _offer(session)
    contacts.run_contacts(session, llm=FakeSite(), get=SITE, client=client)
    assert client.calls == [] and o.contact_info["pistes"]["linkedin"] == []


def test_option_coupee(session, monkeypatch):
    monkeypatch.setattr(contacts, "config", lambda: contacts.DEFAULTS | {"actif": False})
    o = _offer(session)
    assert contacts.run_contacts(session, llm=FakeSite(), get=SITE) == 0 and not o.contact_info


def test_profils_effaces_apres_abandon(session):
    o = _offer(session, status=OfferStatus.REJECTED,
               contact_info={"pistes": {"emails": [], "linkedin": [{"nom": "Marie Durand"}]}})
    o.updated_at = utcnow() - timedelta(days=40)
    session.flush()
    assert contacts.purge_old_profiles(session, 30) == 1
    assert o.contact_info["pistes"]["linkedin"] == []


def test_fiche_et_bouton_utiliser_cette_adresse():
    init_db()
    s = SessionLocal()
    o = Offer(source="jooble", external_id=uuid.uuid4().hex, url="https://fr.jooble.org/desc/7", title="Growth Manager",
              company="Kerlab", location="Rennes", description="Annonce. " * 50, content_hash=uuid.uuid4().hex,
              status=OfferStatus.SCORED,
              contact_info={"pistes": {"site": "https://kerlab.fr", "linkedin": [
                  {"nom": "Marie Durand", "poste": "Talent Acquisition", "url": "https://www.linkedin.com/in/md", "type": "recrutement"}],
                  "emails": [{"email": "recrutement@kerlab.fr", "nature": "generique", "page": "https://kerlab.fr/contact"}]}})
    s.add(o)
    s.commit()
    oid = o.id
    s.close()
    c = TestClient(app)
    html = c.get(f"/offers/{oid}").text
    assert "recrutement@kerlab.fr" in html and "Marie Durand" in html and "LinkedIn : Recrutement" in html
    assert "Utiliser cette adresse pour postuler" in html
    r = c.post(f"/offers/{oid}/utiliser-adresse", data={"email": "pirate@exemple.fr"}, follow_redirects=False)
    assert r.status_code >= 400
    r = c.post(f"/offers/{oid}/utiliser-adresse", data={"email": "recrutement@kerlab.fr"}, follow_redirects=False)
    assert r.status_code == 303
    s = SessionLocal()
    assert s.get(Offer, oid).contact_email == "recrutement@kerlab.fr"
    s.close()
    assert "utilisée pour postuler" in c.get(f"/offers/{oid}").text


def test_site_devine_quand_l_ia_ne_sait_pas(session):
    class NoSite(FakeSite):
        def complete_json(self, *a, **k):
            return a[2].model_validate({"cibles": []})
    o = _offer(session)
    assert contacts.site_candidates(o, NoSite()) == ["kerlab.fr", "kerlab.com"]
    contacts.run_contacts(session, llm=NoSite(), get=SITE)
    assert o.contact_info["pistes"]["emails"][0]["email"] == "recrutement@kerlab.fr"


# ───────────────────────── LinkedinFinder (Monid + Firecrawl) ─────────────────────────

def _monid_ok(output: dict, run_id: str = "r1") -> tuple[int, dict]:
    return 200, {"runId": run_id, "status": "COMPLETED", "output": output}


class FakeMonid:
    """Simule Monid (/v1/run) et Firecrawl (/v2/search) via httpx.MockTransport, sans réseau."""

    def __init__(self, handlers=None, firecrawl_rows=None, monid_key="monid-test", firecrawl_key="fc-test"):
        self.handlers = dict(handlers or {})
        self.firecrawl_rows = list(firecrawl_rows or [])
        self.monid_key = monid_key
        self.firecrawl_key = firecrawl_key
        self.monid_calls: list[dict] = []
        self.firecrawl_calls: list[dict] = []

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if request.url.path == "/v1/run":
                assert request.headers.get("authorization") == f"Bearer {self.monid_key}"
                assert request.headers.get("x-monid-client") == "jobhunter"
                self.monid_calls.append(body)
                spec = self.handlers.get((body["provider"], body["endpoint"]))
                if callable(spec):
                    status, data = spec(body)
                elif isinstance(spec, list):
                    status, data = spec.pop(0) if len(spec) > 1 else spec[0]
                elif spec is not None:
                    status, data = spec
                else:
                    status, data = _monid_ok({"results": []})
                return httpx.Response(status, json=data)
            if request.url.path == "/v2/search":
                assert request.headers.get("authorization") == f"Bearer {self.firecrawl_key}"
                self.firecrawl_calls.append(body)
                return httpx.Response(200, json={"success": True, "data": {"web": self.firecrawl_rows}})
            raise AssertionError(f"URL inattendue : {request.url}")
        return httpx.Client(transport=httpx.MockTransport(handler))


def test_monid_sft_filtre_trie_et_arrete():
    fake = FakeMonid(
        handlers={
            ("sft", "/free/linkedin/search"): _monid_ok({"people": [
                {"name": "Paul Martin", "headline": "Head of Marketing", "title": "Head of Marketing",
                 "company": "Kerlab", "location": "Rennes", "linkedinUrl": "https://www.linkedin.com/in/paul-martin?trk=x"},
                {"name": "Marie Durand", "headline": "Talent Acquisition", "title": "Recruteuse",
                 "company": "Kerlab", "location": "Rennes", "linkedinUrl": "https://fr.linkedin.com/in/marie-durand"},
                {"name": "Jean Autre", "headline": "Recruteur", "title": "Recruteur",
                 "company": "Breizh Auto", "location": "Rennes", "linkedinUrl": "https://www.linkedin.com/in/jean-autre"},
                {"name": "Lucie SansLien", "headline": "RH", "title": "RH",
                 "company": "Kerlab", "location": "Rennes", "linkedinUrl": None},
            ]}),
        },
        firecrawl_rows=ROWS,
    )
    finder = contacts.LinkedinFinder(monid_key="monid-test", firecrawl_key="fc-test", client=fake.client(), sleep=lambda _: None)
    found = finder.profiles(Offer(title="Growth Manager (H/F)", company="Kerlab"))
    assert [(p["nom"], p["type"]) for p in found] == [("Marie Durand", "recrutement"), ("Paul Martin", "équipe")]
    assert found[1]["url"] == "https://www.linkedin.com/in/paul-martin"
    assert fake.monid_calls == [{
        "provider": "sft",
        "endpoint": "/free/linkedin/search",
        "input": {"body": {"company": "Kerlab"}},
    }]
    assert fake.firecrawl_calls == []


def test_monid_sft_404_bascule_tinyfish():
    fake = FakeMonid(
        handlers={
            ("sft", "/free/linkedin/search"): (
                200,
                {"runId": "r-404", "status": "COMPLETED", "output": None, "providerResponse": {"httpStatus": 404}},
            ),
            ("tinyfish", "/free/search"): _monid_ok({"results": [
                {"url": "https://fr.linkedin.com/in/marie-durand-123?trk=x",
                 "title": "Marie Durand - Talent Acquisition chez Kerlab | LinkedIn",
                 "snippet": "...", "site_name": "LinkedIn"},
                {"url": "https://www.linkedin.com/in/autre",
                 "title": "Jean Autre - Recruteur chez Breizh Auto | LinkedIn",
                 "snippet": "...", "site_name": "LinkedIn"},
            ]}),
        },
        firecrawl_rows=ROWS,
    )
    finder = contacts.LinkedinFinder(monid_key="monid-test", firecrawl_key="fc-test", client=fake.client(), sleep=lambda _: None)
    found = finder.profiles(Offer(title="Growth Manager (H/F)", company="Kerlab"))
    assert [(p["nom"], p["type"], p["url"]) for p in found] == [
        ("Marie Durand", "recrutement", "https://fr.linkedin.com/in/marie-durand-123"),
    ]
    assert finder.skip == set()
    assert [(c["provider"], c["endpoint"]) for c in fake.monid_calls] == [
        ("sft", "/free/linkedin/search"),
        ("tinyfish", "/free/search"),
    ]
    qp = fake.monid_calls[1]["input"]["queryParams"]
    assert qp["include_domains"] == "linkedin.com"
    assert '"Kerlab"' in qp["query"]
    assert fake.firecrawl_calls == []


def test_monid_sft_429_coupe_pour_offre_suivante():
    fake = FakeMonid(
        handlers={
            ("sft", "/free/linkedin/search"): (429, {"error": "Rate limit exceeded"}),
            ("tinyfish", "/free/search"): [
                _monid_ok({"results": [
                    {"url": "https://www.linkedin.com/in/marie-kerlab",
                     "title": "Marie Durand - Recruteuse chez Kerlab | LinkedIn"},
                ]}),
                _monid_ok({"results": [
                    {"url": "https://www.linkedin.com/in/luc-breizh",
                     "title": "Luc Morel - Talent Acquisition chez Breizh Auto | LinkedIn"},
                ]}),
            ],
        },
    )
    finder = contacts.LinkedinFinder(monid_key="monid-test", firecrawl_key="", client=fake.client(), sleep=lambda _: None)
    p1 = finder.profiles(Offer(title="Growth Manager", company="Kerlab"))
    assert [p["nom"] for p in p1] == ["Marie Durand"]
    assert "sft" in finder.skip

    p2 = finder.profiles(Offer(title="Growth Manager", company="Breizh Auto"))
    assert [p["nom"] for p in p2] == ["Luc Morel"]
    assert [(c["provider"], c["endpoint"]) for c in fake.monid_calls] == [
        ("sft", "/free/linkedin/search"),
        ("tinyfish", "/free/search"),
        ("tinyfish", "/free/search"),
    ]


def test_monid_vide_secours_firecrawl_ou_vide():
    empty_handlers = {
        ("sft", "/free/linkedin/search"): _monid_ok({"people": []}),
        ("tinyfish", "/free/search"): _monid_ok({"results": []}),
    }
    fake_fc = FakeMonid(handlers=empty_handlers, firecrawl_rows=ROWS)
    finder_fc = contacts.LinkedinFinder(monid_key="monid-test", firecrawl_key="fc-test", client=fake_fc.client(), sleep=lambda _: None)
    found = finder_fc.profiles(Offer(title="Growth Manager", company="Kerlab"))
    assert [(p["nom"], p["type"]) for p in found] == [("Marie Durand", "recrutement"), ("Paul Martin", "équipe")]
    assert [(c["provider"], c["endpoint"]) for c in fake_fc.monid_calls] == [
        ("sft", "/free/linkedin/search"),
        ("tinyfish", "/free/search"),
    ]
    assert len(fake_fc.firecrawl_calls) == 1
    assert 'site:linkedin.com/in "Kerlab"' in fake_fc.firecrawl_calls[0]["query"]

    fake_no_fc = FakeMonid(handlers=empty_handlers, firecrawl_rows=ROWS)
    finder_no_fc = contacts.LinkedinFinder(monid_key="monid-test", firecrawl_key="", client=fake_no_fc.client(), sleep=lambda _: None)
    assert finder_no_fc.profiles(Offer(title="Growth Manager", company="Kerlab")) == []
    assert fake_no_fc.firecrawl_calls == []


def test_aucune_cle_linkedin_pas_de_recherche(session, monkeypatch):
    monkeypatch.setattr(contacts, "get_settings", lambda: type("S", (), {"monid_api_key": "", "firecrawl_api_key": ""}))
    finder = contacts.LinkedinFinder()
    assert finder.available() is False
    called = []
    client = httpx.Client(transport=httpx.MockTransport(lambda req: (called.append(req), httpx.Response(500))[1]))
    o = _offer(session)
    pistes = contacts.search_offer(session, o, llm=FakeSite(), get=SITE, client=client,
                                   c=contacts.DEFAULTS | {"linkedin_auto": True})
    assert pistes["linkedin"] == []
    assert called == []


def test_monid_stop_coupe_monid_et_partage_dans_run_contacts(session, monkeypatch):
    fake = FakeMonid(
        handlers={("sft", "/free/linkedin/search"): (402, {"error": "Payment required"})},
        firecrawl_rows=ROWS,
    )
    monkeypatch.setattr(contacts, "config", lambda: contacts.DEFAULTS | {"linkedin_auto": True})
    monkeypatch.setattr(contacts, "get_settings", lambda: type("S", (), {"monid_api_key": "monid-test", "firecrawl_api_key": "fc-test"}))
    o1 = _offer(session)
    o2 = _offer(session)
    n = contacts.run_contacts(session, llm=FakeSite(), get=SITE, client=fake.client())
    assert n == 2
    assert len(fake.monid_calls) == 1
    assert len(fake.firecrawl_calls) == 2
    assert [x["nom"] for x in o1.contact_info["pistes"]["linkedin"]] == ["Marie Durand", "Paul Martin"]
    assert [x["nom"] for x in o2.contact_info["pistes"]["linkedin"]] == ["Marie Durand", "Paul Martin"]
