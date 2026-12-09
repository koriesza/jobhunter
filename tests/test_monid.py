"""Annonces Indeed et Jooble complétées via Monid : Keenable (fetch puis search) puis TinyFish (option)."""
from __future__ import annotations

import json

import httpx
import pytest

from app import reglages as R
from app.agents import ats_boards, enrich, indeed, monid, sourcer
from app.agents.dedup import PARTIAL_MARK
from app.models import OfferStatus

PARTIAL = f"{PARTIAL_MARK} — seules les informations de l'email d'alerte sont connues]\nIntitulé : Chargé de marketing H/F\nKerlab\nRennes (35)"
MISSIONS = "Vos missions : piloter les campagnes d'acquisition, HubSpot, automatisations n8n, reporting. " * 12
INDEED_MD = (
    "##### Chargé de marketing digital H/F\n\nKerlab\n\nRennes (35)\n\n"
    "De 32 000 € à 38 000 € par an - CDI\n\nDescription du poste\n\n" + MISSIONS
)
TINYFISH_MD = "# Chargé de marketing digital H/F — Kerlab\n\nDe 34 000 € à 40 000 € par an - CDI\n\n" + MISSIONS


_REAL_READER = monid.MonidReader


class FakeMonid:
    """Monid simulé : répond selon (provider, endpoint) du corps POST et gère le sondage GET /v1/runs/{id}."""

    def __init__(self, handlers=None, runs=None):
        self.handlers = dict(handlers or {})
        self.runs = {k: list(v) for k, v in (runs or {}).items()}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.pauses: list[float] = []

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("authorization") == "Bearer monid-test"
            assert request.headers.get("x-monid-client") == "jobhunter"
            if request.method == "POST":
                body = json.loads(request.content)
                self.calls.append(("POST", request.url.path, body))
                spec = self.handlers.get((body["provider"], body["endpoint"]))
                if callable(spec):
                    status, data = spec(body)
                elif isinstance(spec, list):
                    status, data = spec.pop(0) if len(spec) > 1 else spec[0]
                elif spec is not None:
                    status, data = spec
                else:
                    status, data = 200, {"runId": "r0", "status": "COMPLETED", "output": {"results": []}}
                return httpx.Response(status, json=data)
            run_id = request.url.path.rsplit("/", 1)[-1]
            self.calls.append(("GET", request.url.path, None))
            seq = self.runs.get(run_id) or [(200, {"runId": run_id, "status": "COMPLETED", "output": {}})]
            status, data = seq.pop(0) if len(seq) > 1 else seq[0]
            return httpx.Response(status, json=data)
        return httpx.Client(transport=httpx.MockTransport(handler))

    def reader(self) -> monid.MonidReader:
        return _REAL_READER(api_key="monid-test", client=self.client(), sleep=self.pauses.append)


def _ok(output: dict, run_id: str = "r1") -> tuple[int, dict]:
    return 200, {"runId": run_id, "status": "COMPLETED", "output": output}


@pytest.fixture
def no_employer(monkeypatch):
    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: None)
    monkeypatch.setattr(ats_boards, "Cache", lambda *a, **k: None)
    monkeypatch.setattr(indeed, "enabled", lambda c=None: False)


def _indeed(session, **kw):
    d = dict(source="alerte_indeed", external_id="jk1", url="https://fr.indeed.com/viewjob?jk=1",
             apply_url="https://fr.indeed.com/viewjob?jk=1", ats_type="indeed", title="Chargé de marketing H/F",
             company="Kerlab", location="Rennes (35)", description=PARTIAL)
    d.update(kw)
    return sourcer.upsert_offer(session, **d)


# 1. Keenable fetch vide puis search renvoie la page Indeed -> offre complétée, salaire lu.
def test_keenable_complete_offre_indeed(session, no_employer, monkeypatch):
    fake = FakeMonid({("keenable", "/promo/v1/search"): _ok({"results": [{"snippet": INDEED_MD}]})})
    monkeypatch.setattr(monid, "enabled", lambda c=None: True)
    monkeypatch.setattr(monid, "MonidReader", fake.reader)
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert o.description.startswith("Description du poste") and "HubSpot" in o.description
    assert (o.salary_min, o.salary_max) == (32000, 38000)
    assert o.status == OfferStatus.SCRAPED and o.apply_url == "https://fr.indeed.com/viewjob?jk=1"
    assert len(fake.calls) == 2
    assert fake.calls[0][2]["provider"] == "keenable"
    assert fake.calls[0][2]["endpoint"] == "/promo/v1/fetch"
    assert fake.calls[1][2]["provider"] == "keenable"
    assert fake.calls[1][2]["endpoint"] == "/promo/v1/search"
    assert fake.calls[1][2]["input"]["body"]["query"] == "https://fr.indeed.com/viewjob?jk=1"


# 2. Keenable vide -> TinyFish search (bon résultat + autre entreprise) -> fetch sur la seule bonne URL -> complétée.
def test_tinyfish_search_puis_fetch(session, no_employer):
    good_url = "https://www.hellowork.com/fr-fr/emplois/999.html"
    bad_url = "https://www.hellowork.com/fr-fr/emplois/888.html"
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): _ok({"results": []}),
        ("tinyfish", "/free/search"): _ok({"results": [
            {"title": "Chargé de marketing H/F", "url": bad_url, "site_name": "HelloWork",
             "snippet": "AutreBoite recrute un chargé de marketing à Rennes."},
            {"title": "Chargé de marketing digital H/F", "url": good_url, "site_name": "HelloWork",
             "snippet": "Kerlab recrute un chargé de marketing digital à Rennes."},
        ]}),
        ("tinyfish", "/free/fetch"): _ok({"results": [
            {"url": good_url, "title": "Chargé de marketing digital H/F", "text": TINYFISH_MD},
        ]}),
    })
    o = _indeed(session)
    reader = fake.reader()
    assert reader.complete(o) == "complete"
    assert "HubSpot" in o.description and (o.salary_min, o.salary_max) == (34000, 40000)
    assert reader.used == 4
    fetch_call = next(body for _, _, body in fake.calls if body and body["endpoint"] == "/free/fetch")
    assert fetch_call["input"]["body"]["urls"] == [good_url]


# 3. Texte trop court / page anti-robot / « Cette offre est expirée » -> "introuvable".
@pytest.mark.parametrize("bad_text", [
    "Chargé de marketing H/F chez Kerlab — annonce trop courte.",
    "Chargé de marketing H/F — Kerlab\nVerify you are human — Cloudflare\n" + "vérification requise " * 45,
    "Chargé de marketing H/F — Kerlab\nCette offre est expirée.\n" + MISSIONS,
    "Chargé de marketing H/F\nCette offre d'emploi chez Kerlab n’est plus disponible\n" + MISSIONS,
])
def test_texte_invalide_rejete(session, bad_text):
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): _ok({"results": [{"snippet": bad_text}]}),
        ("tinyfish", "/free/search"): _ok({"results": []}),
    })
    o = _indeed(session)
    assert fake.reader().complete(o) == "introuvable"
    assert o.description == PARTIAL


# 4. HTTP 402 au premier run -> stopped renseigné, "introuvable", plus aucun appel pour l'offre suivante.
def test_http_402_arrete_le_lecteur(session, no_employer, monkeypatch):
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): (402, {"error": "Payment required"}),
    })
    reader = fake.reader()
    monkeypatch.setattr(monid, "enabled", lambda c=None: True)
    monkeypatch.setattr(monid, "MonidReader", lambda: reader)
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert enrich.enrich_partial_offers(session) == []
    assert reader.stopped
    assert reader.applies(o2) is False
    assert o1.description == PARTIAL and o2.description == PARTIAL
    assert len(fake.calls) == 2


# 5. Run RUNNING puis GET COMPLETED -> sondage (pause notée), résultat lu.
def test_sondage_running_puis_completed(session):
    fake = FakeMonid(
        handlers={
            ("keenable", "/promo/v1/search"): (200, {"runId": "run-42", "status": "RUNNING", "output": None}),
        },
        runs={
            "run-42": [
                (200, {"runId": "run-42", "status": "RUNNING", "output": None}),
                _ok({"results": [{"snippet": INDEED_MD}]}, run_id="run-42"),
            ],
        },
    )
    o = _indeed(session)
    reader = fake.reader()
    assert reader.complete(o) == "complete"
    assert "HubSpot" in o.description
    assert fake.pauses == [monid.POLL_S, monid.POLL_S]
    assert [(m, p) for m, p, _ in fake.calls] == [
        ("POST", "/v1/run"),
        ("POST", "/v1/run"),
        ("GET", "/v1/runs/run-42"),
        ("GET", "/v1/runs/run-42"),
    ]
    assert reader.used == 2


# 6. Offre écartée par un filtre dur -> applies False, aucun appel.
def test_filtre_dur_pas_d_appel(session, no_employer, monkeypatch):
    fake = FakeMonid({("keenable", "/promo/v1/search"): _ok({"results": [{"snippet": INDEED_MD}]})})
    reader = fake.reader()
    o_stage = _indeed(session, title="Stage marketing digital", external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2")
    o_lyon = _indeed(session, location="Lyon (69)", external_id="jk3", url="https://fr.indeed.com/viewjob?jk=3")
    assert reader.applies(o_stage) is False
    assert reader.applies(o_lyon) is False
    monkeypatch.setattr(monid, "enabled", lambda c=None: True)
    monkeypatch.setattr(monid, "MonidReader", lambda: reader)
    assert enrich.enrich_partial_offers(session) == []
    assert fake.calls == []


# 7. enrich_offer : employeur introuvable -> Monid réussit -> Firecrawl jamais appelé ; Monid échoue -> Firecrawl appelé.
def test_ordre_enrich_offer_monid_avant_firecrawl(session, no_employer):
    class SpyFirecrawl:
        def __init__(self, result="complete"):
            self.calls = []
            self.result = result

        def applies(self, offer):
            return True

        def complete(self, offer):
            self.calls.append(offer.id)
            return self.result

    # Cas A : Monid réussit -> Firecrawl jamais appelé
    o1 = _indeed(session)
    fake_ok = FakeMonid({("keenable", "/promo/v1/search"): _ok({"results": [{"snippet": INDEED_MD}]})})
    fc1 = SpyFirecrawl()
    assert enrich.enrich_offer(session, o1, web=fake_ok.reader(), reader=fc1) == "complete"
    assert "HubSpot" in o1.description and fc1.calls == [] and o1.firecrawl_tried_at is None

    # Cas B : Monid échoue -> Firecrawl appelé
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    fake_empty = FakeMonid({
        ("keenable", "/promo/v1/search"): _ok({"results": []}),
        ("tinyfish", "/free/search"): _ok({"results": []}),
    })
    fc2 = SpyFirecrawl()
    assert enrich.enrich_offer(session, o2, web=fake_empty.reader(), reader=fc2) == "complete"
    assert fc2.calls == [o2.id] and o2.firecrawl_tried_at is not None


# 8. enabled() demande la clé et l'interrupteur ; _monid_changes lit la case du formulaire.
def test_enabled_et_interrupteur_formulaire(monkeypatch):
    class S:
        monid_api_key = ""

    monkeypatch.setattr(monid, "get_settings", lambda: S)
    assert monid.enabled({"alertes_email": {"monid": True}}) is False
    S.monid_api_key = "monid_test"
    assert monid.enabled({"alertes_email": {"monid": True}}) is True
    assert monid.enabled({"alertes_email": {"monid": False}}) is False
    assert monid.enabled({"alertes_email": {}}) is False

    assert R._monid_changes({}) == {}
    assert R._monid_changes({"monid_form": "1", "alertes_monid": "on"}) == {("alertes_email", "monid"): True}
    assert R._monid_changes({"monid_form": "1"}) == {}


# 9. HTTP 429 sur Keenable search -> TinyFish appelé quand même, et l'offre suivante n'appelle plus Keenable search.
def test_429_keenable_continue_tinyfish_et_skip_suivante(session, no_employer):
    u1 = "https://www.hellowork.com/fr-fr/emplois/901.html"
    u2 = "https://www.hellowork.com/fr-fr/emplois/902.html"
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): (429, {"error": "Rate limit exceeded"}),
        ("tinyfish", "/free/search"): [
            _ok({"results": [
                {"title": "Chargé de marketing digital H/F", "url": u1, "site_name": "HelloWork",
                 "snippet": "Kerlab recrute un chargé de marketing digital à Rennes."},
            ]}),
            _ok({"results": [
                {"title": "Chargé de marketing digital H/F", "url": u2, "site_name": "HelloWork",
                 "snippet": "Breizh Auto recrute un chargé de marketing digital à Rennes."},
            ]}),
        ],
        ("tinyfish", "/free/fetch"): [
            _ok({"results": [{"url": u1, "title": "Chargé de marketing digital H/F", "text": TINYFISH_MD}]}),
            _ok({"results": [{"url": u2, "title": "Chargé de marketing digital H/F", "text": TINYFISH_MD}]}),
        ],
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")

    assert reader.complete(o1) == "complete"
    assert reader.stopped is None
    assert reader.skip == {"keenable_search"}
    assert reader.applies(o2) is True
    assert "HubSpot" in o1.description

    assert reader.complete(o2) == "complete"
    assert "HubSpot" in o2.description
    assert [(b["provider"], b["endpoint"]) for _, _, b in fake.calls] == [
        ("keenable", "/promo/v1/fetch"),
        ("keenable", "/promo/v1/search"),
        ("tinyfish", "/free/search"),
        ("tinyfish", "/free/fetch"),
        ("keenable", "/promo/v1/fetch"),
        ("tinyfish", "/free/search"),
        ("tinyfish", "/free/fetch"),
    ]


# 10. Rate-limit sur toutes les étapes (fetch, search, TinyFish) -> toutes dans skip, applies False, stopped reste None.
def test_rate_limit_deux_etapes_desactive_applies(session):
    fake = FakeMonid({
        ("keenable", "/promo/v1/fetch"): (429, {"error": "Too many requests"}),
        ("keenable", "/promo/v1/search"): (
            200, {"runId": "r1", "status": "FAILED", "error": "429 Too Many Requests: daily quota exceeded"},
        ),
        ("tinyfish", "/free/search"): (429, {"error": "Too many requests"}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert reader.complete(o1) == "introuvable"
    assert reader.stopped is None
    assert reader.skip == {"keenable_fetch", "keenable_search", "tinyfish"}
    assert reader.applies(o2) is False
    assert [(b["provider"], b["endpoint"]) for _, _, b in fake.calls] == [
        ("keenable", "/promo/v1/fetch"),
        ("keenable", "/promo/v1/search"),
        ("tinyfish", "/free/search"),
    ]


# 11. 401/403 et statut BLOCKED arrêtent tout le lecteur (TinyFish non appelé, applies False).
@pytest.mark.parametrize("resp", [
    (401, {"error": "Unauthorized"}),
    (403, {"error": "Forbidden"}),
    (200, {"runId": "r1", "status": "BLOCKED", "output": None}),
])
def test_auth_et_blocked_arretent_tout(session, resp):
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): resp,
        ("tinyfish", "/free/search"): _ok({"results": []}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert reader.complete(o1) == "introuvable"
    assert reader.stopped
    assert reader.skip == set()
    assert reader.applies(o2) is False
    assert len(fake.calls) == 2


# 12. HTTP 403 + run (providerResponse.httpStatus 403) sur Keenable -> TinyFish tenté, stopped None, skip vide.
def test_http_403_run_fournisseur_continue_tinyfish(session):
    good_url = "https://www.hellowork.com/fr-fr/emplois/999.html"
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): (
            403,
            {
                "runId": "r-403",
                "status": "COMPLETED",
                "output": None,
                "providerResponse": {"httpStatus": 403, "error": {"code": "target_blocked"}},
            },
        ),
        ("tinyfish", "/free/search"): _ok({"results": [
            {"title": "Chargé de marketing digital H/F", "url": good_url, "site_name": "HelloWork",
             "snippet": "Kerlab recrute un chargé de marketing digital à Rennes."},
        ]}),
        ("tinyfish", "/free/fetch"): _ok({"results": [
            {"url": good_url, "title": "Chargé de marketing digital H/F", "text": TINYFISH_MD},
        ]}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert reader.complete(o1) == "complete"
    assert "HubSpot" in o1.description
    assert reader.stopped is None
    assert reader.skip == set()
    assert reader.applies(o2) is True
    assert [(b["provider"], b["endpoint"]) for _, _, b in fake.calls] == [
        ("keenable", "/promo/v1/fetch"),
        ("keenable", "/promo/v1/search"),
        ("tinyfish", "/free/search"),
        ("tinyfish", "/free/fetch"),
    ]


# 13. HTTP 429 + run (providerResponse.httpStatus 429) sur Keenable search -> "keenable_search" dans skip, TinyFish tenté.
def test_http_429_run_fournisseur_skip_keenable(session):
    good_url = "https://www.hellowork.com/fr-fr/emplois/998.html"
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): (
            429,
            {
                "runId": "r-429",
                "status": "COMPLETED",
                "output": None,
                "providerResponse": {"httpStatus": 429, "error": {"code": "too_many_requests"}},
            },
        ),
        ("tinyfish", "/free/search"): _ok({"results": [
            {"title": "Chargé de marketing digital H/F", "url": good_url, "site_name": "HelloWork",
             "snippet": "Kerlab recrute un chargé de marketing digital à Rennes."},
        ]}),
        ("tinyfish", "/free/fetch"): _ok({"results": [
            {"url": good_url, "title": "Chargé de marketing digital H/F", "text": TINYFISH_MD},
        ]}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert reader.complete(o1) == "complete"
    assert reader.stopped is None
    assert "keenable_search" in reader.skip
    assert reader.skip == {"keenable_search"}
    assert reader.applies(o2) is True
    assert [(b["provider"], b["endpoint"]) for _, _, b in fake.calls] == [
        ("keenable", "/promo/v1/fetch"),
        ("keenable", "/promo/v1/search"),
        ("tinyfish", "/free/search"),
        ("tinyfish", "/free/fetch"),
    ]


# 14. HTTP 403 avec un corps qui n'est pas un run -> stopped renseigné, TinyFish non appelé.
def test_http_403_corps_non_run_arrete_le_lecteur(session):
    fake = FakeMonid({
        ("keenable", "/promo/v1/search"): (403, {"message": "Forbidden", "code": "invalid_key"}),
        ("tinyfish", "/free/search"): _ok({"results": []}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")
    assert reader.complete(o1) == "introuvable"
    assert reader.stopped
    assert reader.skip == set()
    assert reader.applies(o2) is False
    assert len(fake.calls) == 2


# 15. Keenable fetch renvoie la page Indeed -> offre complétée, salaire lu, 1 seul run en queryParams.
def test_keenable_fetch_complete_offre_indeed(session, no_employer, monkeypatch):
    fake = FakeMonid({
        ("keenable", "/promo/v1/fetch"): _ok({
            "url": "https://fr.indeed.com/viewjob?jk=1",
            "title": "Chargé de marketing digital H/F",
            "content": INDEED_MD,
        }),
    })
    monkeypatch.setattr(monid, "enabled", lambda c=None: True)
    monkeypatch.setattr(monid, "MonidReader", fake.reader)
    o = _indeed(session)
    assert enrich.enrich_partial_offers(session) == [o.id]
    assert o.description.startswith("Description du poste") and "HubSpot" in o.description
    assert (o.salary_min, o.salary_max) == (32000, 38000)
    assert o.status == OfferStatus.SCRAPED and o.apply_url == "https://fr.indeed.com/viewjob?jk=1"
    assert len(fake.calls) == 1
    assert fake.calls[0][2]["provider"] == "keenable"
    assert fake.calls[0][2]["endpoint"] == "/promo/v1/fetch"
    assert fake.calls[0][2]["input"] == {
        "queryParams": {"url": "https://fr.indeed.com/viewjob?jk=1", "max_chars": 15000},
    }


# 16. HTTP 429 sur Keenable fetch -> search essayé sur la 1re offre, puis plus aucun fetch sur la 2e.
def test_429_keenable_fetch_continue_search_et_skip_suivante(session, no_employer):
    fake = FakeMonid({
        ("keenable", "/promo/v1/fetch"): (429, {"error": "Rate limit exceeded"}),
        ("keenable", "/promo/v1/search"): _ok({"results": [{"snippet": INDEED_MD}]}),
    })
    reader = fake.reader()
    o1 = _indeed(session)
    o2 = _indeed(session, external_id="jk2", url="https://fr.indeed.com/viewjob?jk=2", company="Breizh Auto")

    assert reader.complete(o1) == "complete"
    assert reader.stopped is None
    assert reader.skip == {"keenable_fetch"}
    assert reader.applies(o2) is True
    assert "HubSpot" in o1.description

    assert reader.complete(o2) == "complete"
    assert "HubSpot" in o2.description
    assert [(b["provider"], b["endpoint"]) for _, _, b in fake.calls] == [
        ("keenable", "/promo/v1/fetch"),
        ("keenable", "/promo/v1/search"),
        ("keenable", "/promo/v1/search"),
    ]


# 17. Offre Jooble -> pas de Keenable fetch (Jooble le refuse en 403), on passe directement à Keenable search.
def test_jooble_saute_keenable_fetch(session, no_employer):
    fake = FakeMonid()
    reader = fake.reader()
    o = _indeed(session, source="jooble", external_id="jb1",
                url="https://fr.jooble.org/desc/-5614547467896838246?ckey=growth",
                apply_url="https://fr.jooble.org/desc/-5614547467896838246?ckey=growth")
    assert reader.complete(o) == "introuvable"
    endpoints = [b["endpoint"] for _, _, b in fake.calls]
    assert "/promo/v1/fetch" not in endpoints
    assert endpoints[0] == "/promo/v1/search"
