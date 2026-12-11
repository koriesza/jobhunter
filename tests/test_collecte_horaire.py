"""Collecte horaire : heures de collecte, quotas JSON, budget/rotation Jooble et dernier passage Arbeitnow."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx
import pytest

from app import quotas
from app.agents import sourcer
from app.config import get_settings
from app.quotas import PARIS


@pytest.fixture(autouse=True)
def _isoler_quotas(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)
    monkeypatch.setattr(s, "jooble_api_key", "cle-test")
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a, **k: None)
    return tmp_path


def _criteres_jooble(heures=None, max_jour: int = 95) -> dict:
    return {
        "postes_cibles": ["Growth Manager", "Marketing Manager", "Traffic Manager", "SEO Manager"],
        "titres_proches": [],
        "exclusions_titre": [],
        "localisation": {"villes": ["Rennes", "Nantes", "Paris"], "rayon_km": 40},
        "sourcing": {
            "collecte_heures": list(range(7, 22)) if heures is None else heures,
            "max_offres_par_source": 50,
            "jooble": {
                "actif": True,
                "max_requetes_jour": max_jour,
            },
        },
    }


def _couples_jooble(c: dict) -> list[tuple[str, str]]:
    return [
        (kw, ville)
        for kw in c["postes_cibles"]
        for ville in c["localisation"]["villes"]
    ]


def test_collecte_heures(monkeypatch):
    assert quotas.collecte_heures({}) == [7]
    assert quotas.collecte_heures({"sourcing": {"collecte_heures": [21, 7, 7, "x", 30]}}) == [7, 21]
    assert quotas.collecte_heures({"sourcing": {"collecte_heures": [-1, True, False, 24, 9]}}) == [9]
    assert quotas.collecte_heures({"sourcing": {"collecte_heures": []}}) == [7]
    assert quotas.collecte_heures({"sourcing": {"collecte_heures": "invalide"}}) == [7]

    def _boom():
        raise OSError("criteres illisible")

    monkeypatch.setattr(quotas, "load_criteres", _boom)
    assert quotas.collecte_heures() == [7]


def test_passages_restants():
    assert quotas.passages_restants([7, 8, 9], datetime(2026, 12, 1, 8, 10, tzinfo=PARIS)) == 2
    assert quotas.passages_restants([7, 8, 9], datetime(2026, 12, 1, 22, 0, tzinfo=PARIS)) == 1
    # 07:10 UTC en hiver = 08:10 heure de Paris -> 2 passages restants (8 h et 9 h)
    assert quotas.passages_restants([7, 8, 9], datetime(2026, 12, 1, 7, 10, tzinfo=timezone.utc)) == 2


def test_stockage_quotas_tolerant_et_atomique(tmp_path):
    assert quotas.lire("jooble") == {}
    (tmp_path / "quotas.json").write_text("{json casse", encoding="utf-8")
    assert quotas.lire("jooble") == {}

    quotas.ecrire("jooble", {"jour": "2026-12-01", "requetes": 3, "curseur": 3})
    quotas.ecrire("arbeitnow", {"dernier_passage": 1_700_000_000})
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 3, "curseur": 3}
    assert quotas.lire("arbeitnow") == {"dernier_passage": 1_700_000_000}
    assert [p.name for p in tmp_path.iterdir()] == ["quotas.json"]


def test_jooble_budget_et_rotation(monkeypatch):
    c = _criteres_jooble(heures=list(range(7, 22)), max_jour=95)
    tous = _couples_jooble(c)
    assert len(tous) == 12

    appels: list[tuple[str, str]] = []

    def fake_post(url, json=None, **kwargs):
        appels.append((json["keywords"], json["location"]))
        return httpx.Response(200, json={"jobs": []}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)

    # Passage 1 à 7 h 40 : 15 passages restants -> ceil(95 / 15) = 7 requêtes
    list(sourcer.from_jooble(c, now=datetime(2026, 12, 1, 7, 40, tzinfo=PARIS)))
    assert len(appels) == 7
    assert len(set(appels)) == 7
    assert appels == tous[:7]
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 7, "curseur": 7}

    # Passage 2 à 8 h 40 : 14 passages restants, 88 requêtes restantes -> ceil(88 / 14) = 7, reprend au couple n° 8
    appels.clear()
    list(sourcer.from_jooble(c, now=datetime(2026, 12, 1, 8, 40, tzinfo=PARIS)))
    assert len(appels) == 7
    assert len(set(appels)) == 7
    assert appels[0] == tous[7]
    assert appels == [tous[(7 + i) % 12] for i in range(7)]
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 14, "curseur": 14}


def test_jooble_quota_atteint_puis_remise_a_zero_lendemain(monkeypatch):
    c = _criteres_jooble(heures=list(range(7, 22)), max_jour=95)
    tous = _couples_jooble(c)
    quotas.ecrire("jooble", {"jour": "2026-12-01", "requetes": 95, "curseur": 10})

    appels: list[tuple[str, str]] = []

    def fake_post(url, json=None, **kwargs):
        appels.append((json["keywords"], json["location"]))
        return httpx.Response(200, json={"jobs": []}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)

    # Même jour : compteur à 95 -> aucune requête
    list(sourcer.from_jooble(c, now=datetime(2026, 12, 1, 15, 40, tzinfo=PARIS)))
    assert appels == []
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 95, "curseur": 10}

    # Lendemain : compteur remis à zéro, curseur conservé
    list(sourcer.from_jooble(c, now=datetime(2026, 12, 2, 7, 40, tzinfo=PARIS)))
    assert len(appels) == 7
    assert appels[0] == tous[10]
    assert quotas.lire("jooble") == {"jour": "2026-12-02", "requetes": 7, "curseur": 17}


def test_jooble_requete_en_erreur_compte_dans_quota(monkeypatch):
    c = _criteres_jooble(heures=list(range(7, 22)), max_jour=95)
    t = datetime(2026, 12, 1, 7, 40, tzinfo=PARIS)

    def fake_post_500(url, json=None, **kwargs):
        return httpx.Response(500, json={"error": "server"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post_500)
    with pytest.raises(httpx.HTTPStatusError):
        list(sourcer.from_jooble(c, now=t))
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 1, "curseur": 1}

    def fake_post_reseau(url, json=None, **kwargs):
        raise httpx.ConnectError("reseau indisponible")

    monkeypatch.setattr(httpx, "post", fake_post_reseau)
    with pytest.raises(httpx.ConnectError):
        list(sourcer.from_jooble(c, now=t))
    assert quotas.lire("jooble") == {"jour": "2026-12-01", "requetes": 2, "curseur": 2}


def test_arbeitnow_arret_au_dernier_passage_et_enregistrement(monkeypatch):
    maintenant = int(time.time())
    dernier = maintenant - 1800
    quotas.ecrire("arbeitnow", {"dernier_passage": dernier})

    c = {
        "postes_cibles": ["Growth Manager"],
        "titres_proches": [],
        "exclusions_titre": [],
        "localisation": {"villes": ["Paris"]},
        "sourcing": {"arbeitnow": {"actif": True, "jours": 3, "pages_max": 5}},
    }
    en = ("You will own our growth experiments and work with the sales team. We are a small team and you will "
          "report to the CEO. Fluent English is required.")
    pages: list[int] = []

    def fake_get(url, params=None, **kwargs):
        pages.append(params["page"])
        data = [
            {"slug": "new-1", "company_name": "Acme", "title": "Growth Manager", "description": f"<p>{en}</p>",
             "remote": False, "url": "https://www.arbeitnow.com/jobs/new-1", "tags": [], "job_types": ["Full Time"],
             "location": "Paris", "created_at": maintenant - 600},
            {"slug": "old-1", "company_name": "Beta", "title": "Growth Manager", "description": f"<p>{en}</p>",
             "remote": False, "url": "https://www.arbeitnow.com/jobs/old-1", "tags": [], "job_types": ["Full Time"],
             "location": "Paris", "created_at": dernier - 4000},
        ]
        return httpx.Response(200, json={"data": data, "links": {"next": "https://www.arbeitnow.com/api/job-board-api?page=2"}},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    out = list(sourcer.from_arbeitnow(c))
    assert pages == [1]
    assert len(out) == 2
    assert quotas.lire("arbeitnow")["dernier_passage"] >= maintenant

    # En cas d'erreur, dernier_passage n'est pas écrasé
    quotas.ecrire("arbeitnow", {"dernier_passage": 12345})

    def fake_get_err(*a, **k):
        raise httpx.ConnectError("panne")

    monkeypatch.setattr(httpx, "get", fake_get_err)
    with pytest.raises(httpx.ConnectError):
        list(sourcer.from_arbeitnow(c))
    assert quotas.lire("arbeitnow")["dernier_passage"] == 12345
