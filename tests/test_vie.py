"""Lot 6 b) : offres VIE de Mon Volontariat International (Business France). Pas d'API publique : JobHunter lit
l'adresse et la clé de l'API dans la page de recherche, comme le navigateur. Ici, page et API simulées."""
import pytest
from fastapi.testclient import TestClient

from app import features
from app.agents import vie
from app.agents.scorer import ScorerAgent
from app.api.main import app
from app.config import load_criteres
from app.models import Offer

# Extrait de la configuration publiée par la page (même forme que sur le site : barres obliques échappées)
PAGE = ('<script>window.__NUXT__={config:{OFFRE_API_ENDPOINT:"https:\\u002F\\u002Fapi.exemple.test\\u002Fapi\\u002FOffers",'
        'API_KEY:"cle\\u002Fpublique+test=",SITE_URL:"https:\\u002F\\u002Fmon-vie-via.businessfrance.fr"}}</script>')


def offre(i, titre="Growth Manager", pays="Allemagne", pays_en="Germany", type_="VIE", **kw):
    return {"id": i, "missionTitle": titre, "organizationName": "Kerlab GmbH", "cityName": "Berlin",
            "cityNameEn": "Berlin", "countryName": pays, "countryNameEn": pays_en, "countryCode": "DE",
            "missionDuration": 12, "missionType": type_, "missionStartDate": "2027-02-01T00:00:00",
            "indemnite": 2850, "missionDescription": "<p>Piloter l'<b>acquisition</b> B2B en Europe.</p>",
            "missionProfile": "<p>Bac+5, anglais courant.</p>", **kw}


@pytest.fixture
def api():
    appels = []

    def page(url):
        assert url == vie.PAGE_RECHERCHE
        return PAGE

    def post(url, body, cle):
        appels.append((url, body, cle))
        return {"count": 4, "result": [offre(1), offre(2, pays="Canada", pays_en="Canada"),
                                       offre(3, type_="VIA"), offre(4, titre="Comptable fournisseurs"), offre(1)]}
    return page, post, appels


def _crit(**vie_cfg):
    c = load_criteres()
    c["postes_cibles"] = ["Growth Manager"]
    c.setdefault("sourcing", {})["vie"] = {"actif": True, "mots_cles": ["growth"], **vie_cfg}
    return c


def test_adresse_et_cle_lues_dans_la_page():
    assert vie.config_du_site(PAGE) == ("https://api.exemple.test/api/Offers", "cle/publique+test=")
    with pytest.raises(vie.VieIndisponible, match="le site a changé"):
        vie.config_du_site("<html>nouvelle version du site</html>")


def test_offres_filtrees_et_converties(api):
    page, post, appels = api
    out = list(vie.from_vie(_crit(pays=["allemagne"]), page=page, post=post))
    assert appels == [("https://api.exemple.test/api/Offers/search",
                       {"skip": 0, "limit": 50, "query": "growth", "sort": 0}, "cle/publique+test=")]
    assert [o["external_id"] for o in out] == ["1"]          # Canada hors pays, VIA, intitulé hors cible, doublon
    o = out[0]
    assert (o["source"], o["contract_type"], o["company"], o["location"]) == ("vie", "VIE", "Kerlab GmbH", "Berlin, Allemagne")
    assert o["url"] == "https://mon-vie-via.businessfrance.fr/offres/1"
    for morceau in ("Durée : 12 mois", "Indemnité mensuelle : 2 850 €", "Début : 2027-02-01", "Piloter l'acquisition B2B",
                    "Bac+5, anglais courant", "entre 18 et 28 ans"):
        assert morceau in o["description"], morceau


def test_pays_en_anglais_ou_tous(api):
    page, post, _ = api
    assert [o["external_id"] for o in vie.from_vie(_crit(pays=["Canada", "Germany"]), page=page, post=post)] == ["1", "2"]
    assert len(list(vie.from_vie(_crit(), page=page, post=post))) == 2          # vide = tous les pays


def test_hors_filtre_de_zone_et_note_pour_l_ia():
    a = ScorerAgent.__new__(ScorerAgent)
    a.c = load_criteres()
    o = Offer(title="Growth Manager", company="Kerlab GmbH", location="Berlin, Allemagne", source="vie",
              contract_type="VIE", description="Mission sur site à Berlin.")
    assert a.hard_filters(o) is None
    a.profile = __import__("app.profile", fromlist=["get_profile"]).get_profile()
    assert "Type : VIE" in a.build_user_prompt(o) and "Distance" not in a.build_user_prompt(o)


def test_source_coupee_par_defaut_et_branchee_au_sourcing(monkeypatch, session):
    assert features.BY_KEY["vie"].default is False and not features.enabled("vie", load_criteres())
    from app.agents import sourcer
    c = _crit()
    for name in ("jooble", "adzuna", "himalayas", "jobicy", "arbeitnow", "france_travail"):
        c["sourcing"].setdefault(name, {})["actif"] = False
    monkeypatch.setattr(sourcer, "load_criteres", lambda: c)
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a: None)
    from app.agents import ats_boards
    monkeypatch.setattr(ats_boards, "iter_targets", lambda src: [])
    monkeypatch.setattr(vie, "from_vie", lambda crit: iter([vie.vers_offre(offre(9))]))
    ids = sourcer.run_sourcing(session)
    o = session.get(Offer, ids[0])
    assert o.source == "vie" and o.contract_type == "VIE" and o.title == "Growth Manager"


def test_reglages_pays_et_etiquette(session):
    from tests.test_reglages import _data, _set, form_of
    from app.config import get_settings
    path = get_settings().config_dir / "criteres.yaml"
    saved = path.read_bytes()
    c = TestClient(app)
    try:
        page = c.get("/reglages").text
        assert "Offres VIE" in page and "Pays acceptés" in page and "Offres VIE (Volontariat International en Entreprise)" in page
        fields = _set(form_of(c, "/reglages/criteres/sources"), "vie_pays", "Allemagne\nCanada")
        assert c.post("/reglages/criteres/sources", data=_data(fields), follow_redirects=False).status_code == 303
        assert load_criteres()["sourcing"]["vie"]["pays"] == ["Allemagne", "Canada"]
    finally:
        path.write_bytes(saved)


def test_donnees_reelles_de_l_api():
    """Forme constatée sur la vraie API (02/12/2026) : majuscules, nombres et booléens en texte."""
    o = vie.vers_offre(offre(249050, cityName="WATERMAEL-BOITSFORT", countryName="BELGIQUE", missionDuration="12",
                             indemnite="2978.53", teleworkingAvailable="False"))
    assert o["location"] == "Watermael-Boitsfort, Belgique" and o["remote_policy"] is None
    assert "Indemnité mensuelle : 2 979 €" in o["description"] and "Télétravail possible" not in o["description"]
    assert vie.vers_offre(offre(1, teleworkingAvailable="True"))["remote_policy"] == "hybride"
    assert vie.pays_accepte({"countryName": "BELGIQUE", "countryNameEn": "BELGIUM"}, ["Belgique"])
