import httpx

from app.agents import sourcer
from app.config import load_criteres

GH = {"jobs": [
    {"id": 1, "title": "Growth Marketing Manager", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
     "location": {"name": "Rennes"}, "content": "&lt;p&gt;Pilotez l&amp;#39;acquisition.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Google Ads&lt;/li&gt;&lt;/ul&gt;"},
    {"id": 2, "title": "Senior Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
     "location": {"name": "Paris"}, "content": "Go, Kubernetes"},
]}


def test_greenhouse_filtre_et_nettoie(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json=GH, request=httpx.Request("GET", a[0])))
    jobs = list(sourcer.from_greenhouse("acme", load_criteres()))
    assert [j["title"] for j in jobs] == ["Growth Marketing Manager"]      # le poste de dev est écarté
    assert "Pilotez l'acquisition." in jobs[0]["description"] and "- Google Ads" in jobs[0]["description"]


def test_dedup_inter_sources(session):
    base = dict(url="u", title="Growth Manager (H/F)", company="Kerlab", location="Rennes", description="x")
    assert sourcer.upsert_offer(session, source="lever", external_id="1", **base)
    assert sourcer.upsert_offer(session, source="lever", external_id="1", **base) is None          # même id
    assert sourcer.upsert_offer(session, source="france_travail", external_id="9",
                                **{**base, "title": "Growth manager - CDI"}) is None               # même offre, autre site
