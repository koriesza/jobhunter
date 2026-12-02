"""Localisation générique (lot 1) : la zone se déduit des villes de l'utilisateur, pour n'importe quelle ville
de France, sans liste de communes écrite à la main. Réponses de geo.api.gouv.fr : extrait figé (conftest)."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app import geo, migration
from app.agents import registre
from app.agents.scorer import ScorerAgent, lieu_dans_zone
from app.api.main import app
from app.config import get_settings, load_criteres
from app.matching import location_compatible
from app.models import Offer
from tests.conftest import fake_geo_fetch


@pytest.fixture
def cache_neuf(tmp_path, monkeypatch):
    """Cache vide propre au test, et compteur d'appels à l'API."""
    monkeypatch.setattr(geo, "_cache_path", lambda: tmp_path / "geo.sqlite")
    calls = []

    def fetch(params):
        calls.append(params)
        return fake_geo_fetch(params)
    monkeypatch.setattr(geo, "fetch", fetch)
    return calls


def _panne(monkeypatch):
    def down(_params):
        raise httpx.ConnectError("hors ligne")
    monkeypatch.setattr(geo, "fetch", down)


# ───────────── Lecture d'un lieu ─────────────

@pytest.mark.parametrize("texte, nom, dep", [
    ("Rennes", "Rennes", "35"),
    ("Cesson-Sévigné (35)", "Cesson-Sévigné", "35"),
    ("35510 Cesson-Sévigné", "Cesson-Sévigné", "35"),
    ("Hybrid - Lyon, Auvergne-Rhône-Alpes, France", "Lyon", "69"),
    ("Paris 8e", "Paris", "75"),
    ("Paris La Défense", "Paris", "75"),
    ("St Malo", "Saint-Malo", "35"),
    ("Strasbourg", "Strasbourg", "67"),
    ("Saint-Denis (93)", "Saint-Denis", "93"),
])
def test_commune_reconnue(cache_neuf, texte, nom, dep):
    lieu = geo.resolve(texte)
    assert lieu.niveau == "commune" and lieu.nom == nom and lieu.departement == dep
    assert lieu.lat and lieu.lon                               # coordonnées pour le rayon en km (lot 2)


def test_departement_et_region_sans_reseau(cache_neuf):
    assert geo.resolve("Ille-et-Vilaine").departements == ("35",)
    assert geo.resolve("Loire-Atlantique (44)").departements == ("44",)
    assert geo.resolve("56").departements == ("56",)
    bretagne = geo.resolve("Bretagne")                         # région, pas le village du Territoire de Belfort
    assert bretagne.niveau == "region" and set(bretagne.departements) == {"22", "29", "35", "56"}
    assert geo.resolve("Île-de-France").niveau == "region"
    assert cache_neuf == []                                    # aucun appel à l'API


def test_lieux_etrangers_ou_teletravail(cache_neuf):
    assert geo.resolve("Berlin") is None
    assert geo.resolve("Remote") is None
    assert geo.resolve("France (Remote)") is None
    assert geo.resolve("") is None


def test_homonymes_departages(cache_neuf):
    assert geo.resolve("Saint-Denis").departement == "974"               # le plus peuplé
    assert geo.resolve("Saint-Denis", prefer=["75"]).departement == "93"  # même région qu'un Parisien
    assert geo.resolve("Saint-Grégoire", prefer=["35"]).departement == "35"
    assert geo.resolve("Saint-Grégoire", prefer=["31"]).departement == "81"


def test_plusieurs_lieux(cache_neuf):
    assert [lieu.nom for lieu in geo.resolve_tous("Rennes or Paris")] == ["Rennes", "Paris"]


def test_departements_des_villes_quelconques(cache_neuf):
    assert geo.departements_of(["Lyon", "Strasbourg", "Atlantide", "56"]) == ["69", "67", "56"]
    assert registre.departements_of(["Lyon", "Brest"]) == ["69", "29"]
    assert registre.departements_of(["Lyon"], explicit=["1"]) == ["01"]


# ───────────── Cache SQLite ─────────────

def test_cache_une_seule_question_par_ville(cache_neuf):
    geo.resolve("Strasbourg")
    n = len(cache_neuf)
    geo.resolve("Strasbourg")
    geo.resolve("Strasbourg, France")
    assert len(cache_neuf) == n


def test_api_en_panne(cache_neuf, monkeypatch):
    geo.resolve("Strasbourg")                                  # en cache
    _panne(monkeypatch)
    assert geo.resolve("Strasbourg").departement == "67"       # le cache sert toujours
    with pytest.raises(geo.GeoIndisponible):
        geo.resolve("Grimaud")
    assert geo.departements_of(["Grimaud", "Strasbourg"]) == ["67"]
    with pytest.raises(geo.GeoIndisponible):
        geo.departements_of(["Grimaud"], lever=True)
    assert geo.villes_introuvables(["Grimaud"]) == []          # panne : rien à reprocher à l'utilisateur


def test_coupe_circuit(cache_neuf, monkeypatch):
    essais = []

    def down(params):
        essais.append(params)
        raise httpx.ReadTimeout("lent")
    monkeypatch.setattr(geo, "fetch", down)
    for ville in ("Grimaud", "Vannes", "Brest", "Lorient"):
        with pytest.raises(geo.GeoIndisponible):
            geo.resolve(ville)
    assert len(essais) == 2                                    # ensuite, plus d'attente pendant 5 min
    monkeypatch.setattr(geo, "fetch", fake_geo_fetch)
    geo._PANNE.update(echecs=0, jusqua=0.0)                    # 5 min plus tard
    assert geo.resolve("Brest").departement == "29"


def test_a_distance_n_interroge_pas_l_api(cache_neuf):
    assert geo.resolve("France (à distance)") is None and cache_neuf == []


def test_entree_perimee_reutilisee_si_panne(cache_neuf, monkeypatch):
    geo.resolve("Grimaud")
    monkeypatch.setattr(geo, "TTL_TROUVE", -1)                # tout est périmé
    _panne(monkeypatch)
    assert geo.resolve("Grimaud").departement == "83"


# ───────────── Filtre de zone du Scorer ─────────────

def test_zone_deduite_pour_un_lyonnais(cache_neuf):
    loc = {"villes": ["Lyon"], "zones_acceptees": []}
    assert lieu_dans_zone("Lyon (69)", None, loc)
    assert lieu_dans_zone("Auvergne-Rhône-Alpes", None, loc)    # région qui contient le Rhône : l'IA tranche
    assert lieu_dans_zone("Remote", None, loc)
    assert lieu_dans_zone("Anywhere in France", None, loc)
    assert not lieu_dans_zone("Rennes (35)", None, loc)         # plus rien de rennais écrit en dur
    assert not lieu_dans_zone("Berlin", None, loc)


def test_zone_rennaise_sans_liste_de_communes(cache_neuf):
    loc = {"villes": ["Rennes"], "zones_acceptees": []}           # rayon par défaut : 40 km
    for lieu in ("Bruz", "Noyal-sur-Vilaine (35)", "35000 Rennes", "Ille-et-Vilaine"):
        assert lieu_dans_zone(lieu, None, loc), lieu
    assert not lieu_dans_zone("Saint-Malo", None, loc)             # même département, mais à 64 km
    assert not lieu_dans_zone("Vannes", None, loc)
    assert lieu_dans_zone("Vannes", None, {"villes": ["Rennes"], "zones_acceptees": ["Morbihan"]})
    assert lieu_dans_zone("Vannes", None, {"villes": ["Rennes"], "zones_acceptees": ["56"]})


def test_lieux_en_plus(cache_neuf):
    loc = {"villes": ["Paris"], "rayons_km": {"Paris": 5}, "zones_acceptees": []}
    assert not lieu_dans_zone("Saint-Denis", None, loc)           # 9 km de Paris
    assert lieu_dans_zone("Saint-Denis", None, loc | {"zones_acceptees": ["93"]})


def test_panne_l_ia_tranche(cache_neuf, monkeypatch):
    _panne(monkeypatch)
    c = load_criteres()
    c["localisation"] = {"villes": ["Lyon"], "zones_acceptees": [], "full_remote_accepte": True}
    agent = ScorerAgent.__new__(ScorerAgent)
    agent.c = c
    offre = Offer(title="Growth Manager", company="Kerlab", location="Grimaud", description="Poste sur site.")
    assert agent.hard_filters(offre) is None                    # pas rejetée faute de réseau


def test_hors_zone_rejete_avant_l_ia(cache_neuf):
    c = load_criteres()
    c["localisation"] = {"villes": ["Strasbourg"], "zones_acceptees": [], "full_remote_accepte": True}
    agent = ScorerAgent.__new__(ScorerAgent)
    agent.c = c
    offre = Offer(title="Growth Manager", company="Kerlab", location="Grimaud", description="Poste sur site.")
    assert "hors zone" in agent.hard_filters(offre)
    offre.location = "Strasbourg"
    assert agent.hard_filters(offre) is None


# ───────────── Réglages, assistant, migration ─────────────

def test_ville_introuvable_refusee_dans_les_reglages(cache_neuf):
    d = get_settings().config_dir
    saved = (d / "criteres.yaml").read_bytes()
    try:
        client = TestClient(app)
        html = client.get("/recherche").text
        assert "Lieux acceptés en plus" in html
        data = {"postes_cibles": "Growth Manager", "villes": "Lyon\nAtlantide", "zones_acceptees": "remote",
                "rayon_km": "40", "tt_min": "2", "salaire_min": "30000", "contrat_CDI": "accepte"}
        r = client.post("/reglages/criteres/recherche", data=data, follow_redirects=False)
        assert r.status_code == 400 and "Atlantide" in r.text and "introuvable" in r.text
        assert load_criteres()["localisation"]["villes"] == ["Rennes"]          # rien d'enregistré
    finally:
        (d / "criteres.yaml").write_bytes(saved)


def test_migration_des_anciennes_zones(cache_neuf):
    ancien = ["Rennes", "Cesson", "Saint-Grégoire", "Bruz", "Saint-Jacques", "Betton", "Pacé", "Thorigné",
              "Chantepie", "Ille-et-Vilaine", "35", "remote", "télétravail", "teletravail", "Anywhere in France",
              "partout en France", "toute la France"]
    # Exemple rennais jamais adapté par un Lyonnais : tout part, la zone vient de « Lyon »
    assert migration.zones_nettoyees({"localisation": {"villes": ["Lyon"], "zones_acceptees": ancien}}) == []
    # Liste faite par l'assistant : villes + mots du télétravail -> vide
    assistant = ["Nantes", "remote", "télétravail", "teletravail", "Anywhere in France"]
    assert migration.zones_nettoyees({"localisation": {"villes": ["Nantes"], "zones_acceptees": assistant}}) == []
    # Choix personnels gardés
    perso = ["Morbihan", "Rennes", "remote"]
    assert migration.zones_nettoyees({"localisation": {"villes": ["Paris"], "zones_acceptees": perso}}) == ["Morbihan", "Rennes"]
    assert migration.zones_nettoyees({"localisation": {"villes": ["Paris"], "zones_acceptees": ["Morbihan"]}}) is None


def test_migration_au_demarrage_reecrit_le_fichier(cache_neuf):
    d = get_settings().config_dir
    path = d / "criteres.yaml"
    saved = path.read_bytes()
    try:
        text = path.read_text(encoding="utf-8").replace("zones_acceptees: []", "zones_acceptees: [Rennes, remote, Morbihan]")
        path.write_text(text, encoding="utf-8")
        assert migration.migrer_criteres() is True
        assert load_criteres()["localisation"]["zones_acceptees"] == ["Morbihan"]
        assert migration.migrer_criteres() is False                            # déjà fait
        assert "# La zone se déduit de tes villes" in path.read_text(encoding="utf-8")   # commentaires gardés
    finally:
        path.write_bytes(saved)


def test_comparaison_de_lieux_hors_bretagne():
    assert location_compatible("Lyon, Auvergne-Rhône-Alpes", "Lyon")
    assert location_compatible("Auvergne-Rhône-Alpes", "Lyon")
    assert not location_compatible("Paris", "Lyon")


def test_code_pays_a_l_etranger(cache_neuf):
    # « US » est aussi la commune d'Us (Val-d'Oise) : un code pays en majuscules signale l'étranger
    for lieu in ("US - San Francisco", "NL - Amsterdam", "IL - Tel Aviv"):
        assert geo.resolve_tous(lieu) == []
    assert cache_neuf == []
    assert geo.resolve("FR - Paris").departement == "75"
    assert geo.resolve("Paris, FR").departement == "75"
