"""La Bonne Boîte v2 (France Travail) : recherche, filtrage, enrichissement et intégration spontanées."""
from __future__ import annotations

import json

from app import features
from app.agents import labonneboite as lbb, registre, spontaneous as sp
from app.models import Offer, OfferStatus
from tests.conftest import FakeLLM


def fake_web_get(pages: dict[str, str]):
    def get(url: str):
        u = url.rstrip("/")
        if u in pages:
            return 200, u, pages[u]
        return 404, u, ""
    return get


def _lbb_item(**over) -> dict:
    return {
        "siret": "12345678900014",
        "company_name": "KERLAB SAS",
        "naf": "7311Z",
        "naf_label": "Activités des agences de publicité",
        "rome": "M1705",
        "headcount_min": 20,
        "headcount_max": 49,
        "city": "RENNES",
        "postcode": "35000",
        "department_number": "35",
        "location": {"lat": 48.1159, "lon": -1.6884},
        "email": "ne-jamais-utiliser@kerlab.fr",
    } | over


def _annuaire_result(**over) -> dict:
    return {
        "siren": "123456789",
        "nom_raison_sociale": "KERLAB SAS",
        "activite_principale": "73.11Z",
        "tranche_effectif_salarie": "12",
        "opposition_diffusion_commerciale": False,
        "siege": {"libelle_commune": "RENNES", "departement": "35", "code_postal": "35000"},
        "matching_etablissements": [{"etat_administratif": "A", "code_postal": "35000", "libelle_commune": "RENNES"}],
        "dirigeants": [
            {"type_dirigeant": "personne physique", "nom": "DURAND", "prenoms": "Marie Claire", "qualite": "Président"},
            {"type_dirigeant": "personne morale", "denomination": "AUDIT CO", "qualite": "Commissaire aux comptes"},
        ],
    } | over


def test_naf_et_tranches():
    assert lbb._naf("73.11Z") == "7311Z"
    assert lbb._naf("62.02a") == "6202A"
    assert lbb._tranche_bornes(["11", "12"]) == (10, 49)
    assert lbb._tranche_bornes(["00"]) == (0, 0)
    assert lbb._tranche_bornes([]) == (10, 199)


def test_parse_filtrage_et_prudence():
    bornes = lbb._tranche_bornes(["11", "12"])  # 10 à 49

    # Intérim écarté
    assert lbb.parse(_lbb_item(naf="7820Z"), bornes) is None
    # Taille 200-499 hors bornes de ["11", "12"]
    assert lbb.parse(_lbb_item(headcount_min=200, headcount_max=499), bornes) is None
    # SIRET invalide ou nom absent
    assert lbb.parse(_lbb_item(siret="123456789"), bornes) is None
    assert lbb.parse(_lbb_item(company_name=""), bornes) is None

    # Item valide : SIREN 9 chiffres, opposition=True, dirigeants=[]
    e = lbb.parse(_lbb_item(), bornes)
    assert e is not None
    assert e.siren == "123456789" and len(e.siren) == 9
    assert e.nom == "Kerlab Sas"
    assert e.ville == "Rennes"
    assert e.departement == "35"
    assert e.naf == "7311Z"
    assert e.effectif == "20-49"
    assert e.opposition is True
    assert e.dirigeants == []
    assert e.noms_alternatifs == []

    # Valeurs d'effectif absentes = on garde ; département déduit du code postal si absent
    e2 = lbb.parse(_lbb_item(headcount_min=None, headcount_max=None, department_number=None, postcode="44000"), bornes)
    assert e2 is not None and e2.effectif == "?" and e2.departement == "44"


def test_token_scope():
    seen = {}

    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"access_token": "jeton-test"}

    def fake_post(url, *, params=None, timeout=None, data=None):
        seen["url"], seen["params"], seen["data"] = url, params, data
        return Resp()

    assert lbb._token(post=fake_post) == "jeton-test"
    assert seen["url"] == lbb.TOKEN_URL
    assert seen["params"] == {"realm": "/partenaire"}
    assert seen["data"]["grant_type"] == "client_credentials"
    assert seen["data"]["scope"] == "api_labonneboitev2 search office"


def test_search_rome_ou_naf_et_departements():
    calls_rome: list[dict] = []

    def get_rome(params: dict) -> dict:
        calls_rome.append(params)
        return {"hits": 1, "items": [_lbb_item()]}

    res = lbb.search(
        {"codes_rome": ["M1705"], "departements": ["35"]},
        villes=[], want=5, get=get_rome, remember=False, loc={},
        registry_get=lambda p: {"results": []},
    )
    assert len(res) == 1 and len(calls_rome) == 1
    assert calls_rome[0]["rome"] == ["M1705"]
    assert calls_rome[0]["department_number"] == ["35"]
    assert "naf" not in calls_rome[0]

    calls_naf: list[dict] = []

    def get_naf(params: dict) -> dict:
        calls_naf.append(params)
        return {"hits": 1, "items": [_lbb_item()]}

    res2 = lbb.search(
        {"codes_rome": [], "codes_naf": ["73.11Z", "62.01Z"], "departements": ["35"]},
        villes=[], want=5, get=get_naf, remember=False, loc={},
        registry_get=lambda p: {"results": []},
    )
    assert len(res2) == 1 and len(calls_naf) == 1
    assert calls_naf[0]["naf"] == ["7311Z", "6201Z"]
    assert "rome" not in calls_naf[0]
    assert calls_naf[0]["department_number"] == ["35"]


def test_search_autour_des_villes_et_distance_plafonnee():
    calls: list[dict] = []

    def fake_get(params: dict) -> dict:
        calls.append(params)
        return {"hits": 1, "items": [_lbb_item()]}

    res = lbb.search(
        {"codes_rome": ["M1705"]},
        villes=["Rennes"], want=5, get=fake_get, remember=False,
        loc={"rayons_km": {"Rennes": 250}, "rayon_km": 40},
        registry_get=lambda p: {"results": []},
    )
    assert len(res) == 1 and len(calls) == 1
    assert calls[0]["latitude"] == 48.1159
    assert calls[0]["longitude"] == -1.6884
    assert calls[0]["distance"] == lbb.DISTANCE_MAX_KM
    assert "department_number" not in calls[0]


def test_search_pagination_et_dedoublonnage_siren():
    calls: list[dict] = []
    pages = {
        1: {"hits": 2 * lbb.PAGE_SIZE, "items": [
            _lbb_item(siret="11111111100011", company_name="ALPHA"),
            _lbb_item(siret="22222222200011", company_name="BETA"),
        ]},
        2: {"hits": 2 * lbb.PAGE_SIZE, "items": [
            _lbb_item(siret="11111111100022", company_name="ALPHA"),   # même SIREN : doublon
            _lbb_item(siret="33333333300011", company_name="GAMMA"),
        ]},
    }

    def fake_get(params: dict) -> dict:
        calls.append(params)
        return pages.get(params["page"], {"hits": 2 * lbb.PAGE_SIZE, "items": []})

    res = lbb.search(
        {"codes_rome": ["M1705"], "departements": ["35"]},
        villes=[], want=20, get=fake_get, remember=False, loc={},
        registry_get=lambda p: {"results": []},
    )
    assert [p["page"] for p in calls] == [1, 2]
    assert [e.siren for e in res] == ["111111111", "222222222", "333333333"]


def test_curseur_memorise(tmp_path, monkeypatch):
    cur_file = tmp_path / "lbb_curseur.json"
    monkeypatch.setattr(lbb, "_cursor_path", lambda: cur_file)
    seen_pages: list[int] = []

    def fake_get(params: dict) -> dict:
        p = params["page"]
        seen_pages.append(p)
        return {"hits": 3 * lbb.PAGE_SIZE, "items": [_lbb_item(siret=f"{p}1111111100011", company_name=f"BOITE {p}")]}

    cfg = {"codes_rome": ["M1705"], "departements": ["35"]}
    lbb.search(cfg, villes=[], want=1, get=fake_get, remember=True, loc={}, registry_get=lambda p: {"results": []})
    assert cur_file.exists()
    saved = json.loads(cur_file.read_text(encoding="utf-8"))
    assert list(saved.values()) == [2]

    lbb.search(cfg, villes=[], want=1, get=fake_get, remember=True, loc={}, registry_get=lambda p: {"results": []})
    assert seen_pages == [1, 2]


def test_search_sans_identifiants_renvoie_vide(monkeypatch):
    monkeypatch.setattr(lbb, "configured", lambda: False)
    assert lbb.search({"codes_rome": ["M1705"], "departements": ["35"]}, villes=[], want=5, remember=False, loc={}) == []


def test_enrichir_succes_et_echec():
    orig = lbb.parse(_lbb_item(), lbb._tranche_bornes(["11", "12"]))
    assert orig is not None and orig.opposition is True and orig.dirigeants == []

    # Succès : dirigeant président + opposition de l'annuaire (False)
    enr = lbb.enrichir(orig, get=lambda p: {"results": [_annuaire_result()]})
    assert enr.siren == "123456789"
    assert enr.opposition is False
    assert len(enr.dirigeants) == 1
    assert enr.dirigeants[0].complet == "Marie Durand"
    assert enr.dirigeants[0].qualite == "Président"
    assert enr.effectif == "20-49"

    # Si l'annuaire ne donne pas de ville, on garde celle de La Bonne Boîte
    sans_ville = _annuaire_result(
        siege={"libelle_commune": "", "departement": "35", "code_postal": "35000"},
        matching_etablissements=[{"etat_administratif": "A", "code_postal": "35000", "libelle_commune": ""}],
    )
    enr2 = lbb.enrichir(orig, get=lambda p: {"results": [sans_ville]})
    assert enr2.ville == "Rennes" and enr2.departement == "35"

    # Exception : on renvoie l'entreprise d'origine telle quelle (opposition=True, dirigeants=[])
    def boom(_params):
        raise RuntimeError("annuaire hors ligne")

    fallback = lbb.enrichir(orig, get=boom)
    assert fallback is orig
    assert fallback.opposition is True and fallback.dirigeants == []


def test_spontaneous_registry_targets_avec_source():
    ent = registre.Entreprise(
        nom="Kerlab", siren="123456789", ville="Rennes", departement="35",
        naf="7311Z", effectif="20-49", opposition=True,
    )
    pages = {
        "https://www.kerlab.fr": "<html><body><h1>Kerlab</h1><p>Agence marketing à Rennes.</p></body></html>",
    }
    found, by_dom, unres = sp.registry_targets(
        sp.DEFAULTS, ["Rennes"], 2, fake_web_get(pages), set(), set(),
        source=lambda c, villes, want, **kw: [ent],
    )
    assert len(found) == 1
    assert found[0].nom == "Kerlab"
    assert found[0].site == "https://www.kerlab.fr"
    assert by_dom["kerlab.fr"] is ent
    assert unres == []


def test_run_spontaneous_lbb_avant_annuaire_et_tolerance_panne(session, monkeypatch):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {
        "actif": True, "decouverte_lbb": True, "decouverte_registre": True,
        "decouverte_ia": False, "codes_rome": ["M1705"], "departements": ["35"], "max_par_jour": 3,
    })

    pages = {
        "https://www.kerlab.fr": (
            "<html><body><h1>Kerlab</h1>"
            "<p>Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.</p>"
            "<a href='mailto:jobs@kerlab.fr'>Jobs</a></body></html>"
        ),
        "https://www.nordik.fr": (
            "<html><body><h1>Nordik</h1>"
            "<p>Nordik ouvre une agence à Rennes en novembre 2026.</p>"
            "<a href='mailto:contact@nordik.fr'>Contact</a></body></html>"
        ),
    }

    def fake_lbb(_params):
        return {"hits": 1, "items": [_lbb_item(siret="12345678900014", company_name="KERLAB")]}

    def fake_reg(params):
        if "q" in params:
            return {"results": [_annuaire_result(nom_raison_sociale="KERLAB")]}
        return {"total_pages": 1, "results": [
            _annuaire_result(siren="123456789", nom_raison_sociale="KERLAB"),
            _annuaire_result(siren="987654321", nom_raison_sociale="NORDIK"),
        ]}

    llm = FakeLLM([
        {
            "structure_active": True, "metier": "Agence marketing à Rennes.",
            "raison": "Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.",
            "citation": "Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.",
            "source_url": "https://www.kerlab.fr", "equipe_visee": "Growth", "note": 5,
            "justification": "Très bon fit.",
        },
        {
            "structure_active": True, "metier": "Conseil digital à Rennes.",
            "raison": "Nordik ouvre une agence à Rennes en novembre 2026.",
            "citation": "Nordik ouvre une agence à Rennes en novembre 2026.",
            "source_url": "https://www.nordik.fr", "equipe_visee": "Marketing", "note": 4,
            "justification": "Bon fit.",
        },
    ])

    ids = sp.run_spontaneous(
        session, llm=llm, get=fake_web_get(pages), pause=(0, 0),
        registry_get=fake_reg, lbb_get=fake_lbb,
    )
    assert len(ids) == 2
    offers = [session.get(Offer, i) for i in ids]
    assert [o.company for o in offers] == ["Kerlab", "Nordik"]
    assert all(o.status == OfferStatus.SCORED for o in offers)

    # Panne de La Bonne Boîte : loguée et ignorée, l'annuaire continue normalement
    def lbb_down(_params):
        raise RuntimeError("503 Service Unavailable")

    pages_panne = {
        "https://www.breizh.fr": (
            "<html><body><h1>Breizh</h1>"
            "<p>Breizh recrute son équipe marketing à Rennes en décembre 2026.</p>"
            "<a href='mailto:jobs@breizh.fr'>Jobs</a></body></html>"
        ),
    }
    llm2 = FakeLLM([{
        "structure_active": True, "metier": "Studio web à Rennes.",
        "raison": "Breizh recrute son équipe marketing à Rennes en décembre 2026.",
        "citation": "Breizh recrute son équipe marketing à Rennes en décembre 2026.",
        "source_url": "https://www.breizh.fr", "equipe_visee": "Marketing", "note": 5,
        "justification": "Très bon fit.",
    }])
    ids2 = sp.run_spontaneous(
        session, llm=llm2, get=fake_web_get(pages_panne), pause=(0, 0),
        registry_get=lambda p: {"total_pages": 1, "results": [_annuaire_result(siren="555555555", nom_raison_sociale="BREIZH")]},
        lbb_get=lbb_down,
    )
    assert len(ids2) == 1
    assert session.get(Offer, ids2[0]).company == "Breizh"
