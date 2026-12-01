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
