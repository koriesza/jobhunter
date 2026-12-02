"""Lot 2 : chaque ville a son rayon en km, filtre dur avant l'IA, transmis à Jooble et à l'annuaire, et
renotation des anciennes offres. Lieux : extrait figé de geo.api.gouv.fr (conftest)."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app import geo, migration
from app.agents import scorer
from app.agents.scorer import HORS_RAYON, ScorerAgent, verdict_zone
from app.agents.sourcer import jooble_lieux, jooble_rayon
from app.api.main import app
from app.config import get_settings, load_criteres
from app.models import Application, Offer, OfferStatus, Score


def _loc(**rayons):
    return {"villes": list(rayons), "rayons_km": rayons, "rayon_km": 40, "zones_acceptees": []}


# ───────────── Distance et zone ─────────────

def test_distance_a_vol_d_oiseau():
    rennes, nantes = geo.resolve("Rennes"), geo.resolve("Nantes")
    assert 95 < geo.distance_km(rennes, nantes) < 101
    assert geo.distance_km(rennes, rennes) == 0
    assert geo.distance_km(rennes, geo.resolve("Bretagne")) is None       # région : pas de point


def test_rayon_par_ville():
    loc = {"villes": ["Rennes", "Paris", "Lyon"], "rayons_km": {"rennes": 30, "Paris": 10}, "rayon_km": 25}
    assert geo.villes_et_rayons(loc) == [("Rennes", 30), ("Paris", 10), ("Lyon", 25)]
    assert geo.villes_et_rayons({"villes": ["Lyon"]}) == [("Lyon", 40)]


def test_chaque_ville_son_rayon():
    loc = _loc(Rennes=40, Paris=10)
    assert verdict_zone("Bruz", None, loc) == (True, "Bruz : 11 km de Rennes (rayon 40 km)")
    assert verdict_zone("Saint-Denis (93)", None, loc)[0]                  # 9 km de Paris
    ok, pourquoi = verdict_zone("Saint-Malo", None, loc)
    assert not ok and pourquoi == "Saint-Malo : 64 km de Rennes, rayon 40 km"
    assert verdict_zone("Saint-Malo", None, _loc(Rennes=70, Paris=10))[0]
    assert not verdict_zone("Saint-Denis (93)", None, _loc(Rennes=40, Paris=5))[0]
    assert not verdict_zone("Nantes (44)", None, loc)[0]


def test_lieu_imprecis_l_ia_tranche():
    loc = _loc(Rennes=10)
    assert verdict_zone("Bretagne", None, loc)[0]                          # contient Rennes : l'IA tranche
    assert verdict_zone("Ille-et-Vilaine", None, loc)[0]
    assert not verdict_zone("Île-de-France", None, loc)[0]


def test_ville_qui_est_un_departement():
    loc = {"villes": ["Morbihan"], "rayons_km": {}, "zones_acceptees": []}
    assert verdict_zone("Lorient", None, loc)[0] and verdict_zone("Vannes", None, loc)[0]
    assert not verdict_zone("Brest", None, loc)[0]


def test_commune_en_plus_sans_rayon():
    loc = _loc(Rennes=20) | {"zones_acceptees": ["Saint-Malo"]}
    assert verdict_zone("Saint-Malo", None, loc)[0]
    assert not verdict_zone("Vannes", None, loc)[0]


def _agent(loc):
    a = ScorerAgent.__new__(ScorerAgent)
    a.c = load_criteres()
    a.c["localisation"] = loc | {"full_remote_accepte": True}
    return a


def test_filtre_dur_avant_l_ia_et_exceptions():
    a = _agent(_loc(Rennes=40))
    loin = Offer(title="Growth Manager", company="Kerlab", location="Nantes (44)", description="Poste sur site.")
    assert a.hard_filters(loin) == "Localisation hors zone sans télétravail (Nantes : 98 km de Rennes, rayon 40 km)"
    loin.description = "Poste en full remote."
    assert a.hard_filters(loin) is None                                    # télétravail complet : hors filtre
    vie = Offer(title="Growth Manager", company="Kerlab", location="Montréal, Canada", description="VIE", source="vie")
    assert a.hard_filters(vie) is None                                     # VIE : filtre par pays (lot 6)


def test_distance_donnee_a_l_ia():
    a = _agent(_loc(Rennes=40))
    a.profile = __import__("app.profile", fromlist=["get_profile"]).get_profile()
    o = Offer(title="Growth Manager", company="Kerlab", location="Bruz", description="Poste.")
    assert "Distance (calculée par JobHunter) : Bruz : 11 km de Rennes (rayon 40 km)" in a.build_user_prompt(o)


# ───────────── Jooble et annuaire ─────────────

def test_rayon_jooble():
    assert [jooble_rayon(k) for k in (0, 3, 10, 26, 40, 41, 300)] == [0, 4, 16, 26, 40, 80, 80]
    c = {"localisation": _loc(Rennes=40, Paris=10)}
    assert jooble_lieux(c, {}) == [("Rennes", 40), ("Paris", 16)]
    assert jooble_lieux(c, {"lieux": ["Lyon"], "rayon_km": 30}) == [("Lyon", 40)]
    assert jooble_lieux({"localisation": {}}, {}) == [("France", 0)]


# ───────────── Écrans ─────────────

@pytest.fixture
def criteres_sauves():
    path = get_settings().config_dir / "criteres.yaml"
    saved = path.read_bytes()
    yield path
    path.write_bytes(saved)


def test_ma_recherche_une_ligne_par_ville(criteres_sauves):
    client = TestClient(app)
    html = client.get("/recherche").text
    assert 'name="ville" value="Rennes"' in html and 'name="rayon" value="40"' in html
    assert "Ajouter une ville" in html and 'name="rayon_km"' not in html
    data = {"postes_cibles": "Growth Manager", "ville": ["Rennes", "Paris", "", "rennes"], "rayon": ["30", "10", "40", "5"],
            "zones_acceptees": "", "tt_min": "2", "salaire_min": "30000", "contrat_CDI": "accepte"}
    r = client.post("/reglages/criteres/recherche", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    loc = load_criteres()["localisation"]
    assert loc["villes"] == ["Rennes", "Paris"] and loc["rayons_km"] == {"Rennes": 30, "Paris": 10}
    r = client.post("/reglages/criteres/recherche", data=data | {"rayon": ["abc", "10"]}, follow_redirects=False)
    assert r.status_code == 400 and "Rayon autour de Rennes" in r.text


def test_assistant_une_ligne_par_ville(criteres_sauves, tmp_path):
    client = TestClient(app)
    assert 'name="ville"' in client.get("/bienvenue?etape=recherche").text
    r = client.post("/bienvenue/recherche", data={
        "postes_cibles": "Growth Manager", "ville": ["Lyon", "Paris"], "rayon": ["30", ""],
        "salaire_min": "30000", "contrat_CDI": "accepte"}, follow_redirects=False)
    assert r.status_code == 303
    loc = load_criteres()["localisation"]
    assert loc["villes"] == ["Lyon", "Paris"] and loc["rayons_km"] == {"Lyon": 30, "Paris": 40}


def test_migration_un_rayon_par_ville():
    assert migration.rayons_explicites({"localisation": {"villes": ["Rennes", "Paris"], "rayon_km": 25}}) == \
        {"Rennes": 25, "Paris": 25}
    assert migration.rayons_explicites({"localisation": {"villes": ["Rennes"], "rayons_km": {"Rennes": 5}}}) is None


# ───────────── Renotation des anciennes offres ─────────────

def _offre(session, key, location, status, source="ashby"):
    o = Offer(source=source, external_id=key, url="u", title="Growth Manager", company=f"Ent {key}",
              location=location, description="Poste hybride.", content_hash=key)
    session.add(o)
    session.flush()
    o.score = Score(total=82, breakdown={}, ats_keywords=[], red_flags=[], model="mistral")
    o.set_status(OfferStatus.SCORED, "score 82")
    if status == OfferStatus.DRAFT_READY:
        o.set_status(OfferStatus.DRAFT_READY, "brouillon")
    session.flush()
    return o


def _filtre_dur(session, key, location):
    o = Offer(source="ashby", external_id=key, url="u", title="Growth Manager", company=f"Ent {key}",
              location=location, description="Poste hybride.", content_hash=key)
    session.add(o)
    session.flush()
    reason = f"Localisation hors zone sans télétravail ({location})"
    o.score = Score(total=0, breakdown={}, ats_keywords=[], red_flags=[], hard_filter_reason=reason, model="filtre_dur")
    o.set_status(OfferStatus.REJECTED, reason)
    session.flush()
    return o


def _criteres(monkeypatch, **rayons):
    c = load_criteres()
    c["localisation"] = _loc(**rayons) | {"full_remote_accepte": True}
    monkeypatch.setattr(scorer, "load_criteres", lambda: c)


def test_renotation_dans_les_deux_sens(session, monkeypatch):
    malo = _offre(session, "a", "Saint-Malo", OfferStatus.SCORED)
    malo_brouillon = _offre(session, "b", "Saint-Malo (35)", OfferStatus.DRAFT_READY)
    bruz = _offre(session, "c", "Bruz", OfferStatus.DRAFT_READY)
    manuelle = _offre(session, "d", "Saint-Malo", OfferStatus.SCORED, source="manual")
    envoyee = _offre(session, "e", "Saint-Malo", OfferStatus.DRAFT_READY)
    envoyee.application = Application(cv_json={}, letter_json={})
    nantes = _filtre_dur(session, "f", "Nantes")
    session.flush()

    _criteres(monkeypatch, Rennes=40)
    assert scorer.reappliquer_zone(session) == []
    assert malo.status == OfferStatus.REJECTED and malo.history[-1].note.startswith(HORS_RAYON)
    assert "64 km de Rennes" in malo.history[-1].note
    assert malo_brouillon.status == OfferStatus.REJECTED
    assert bruz.status == OfferStatus.DRAFT_READY
    assert manuelle.status == OfferStatus.SCORED and envoyee.status == OfferStatus.DRAFT_READY
    assert nantes.status == OfferStatus.REJECTED

    _criteres(monkeypatch, Rennes=100)                                     # rayon élargi
    reprises = scorer.reappliquer_zone(session)
    assert set(reprises) == {malo.id, malo_brouillon.id, nantes.id}
    assert malo.status == OfferStatus.SCORED and malo.score.total == 82    # note gardée : pas d'appel à l'IA
    assert nantes.status == OfferStatus.SCRAPED                            # jamais notée : notation complète


def test_renotation_une_fois_par_changement(session, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    malo = _offre(session, "g", "Saint-Malo", OfferStatus.SCORED)
    session.commit()                                   # la panne annule le passage en cours, pas l'offre
    _criteres(monkeypatch, Rennes=40)

    def down(_params):
        raise httpx.ConnectError("hors ligne")
    monkeypatch.setattr(geo, "_cache_path", lambda: tmp_path / "geo.sqlite")   # cache vide
    monkeypatch.setattr(geo, "fetch", down)
    assert scorer.reappliquer_zone_si_changee(session) == []
    assert not (tmp_path / "zone_signature.txt").exists()                  # en panne : on réessaiera
    geo._PANNE.update(echecs=0, jusqua=0.0)
    from tests.conftest import fake_geo_fetch
    monkeypatch.setattr(geo, "fetch", fake_geo_fetch)
    scorer.reappliquer_zone_si_changee(session)
    assert malo.status == OfferStatus.REJECTED and (tmp_path / "zone_signature.txt").exists()
    malo.set_status(OfferStatus.SCORED, "repêchée à la main", force=True)
    scorer.reappliquer_zone_si_changee(session)
    assert malo.status == OfferStatus.SCORED                               # zone inchangée : rien ne bouge
