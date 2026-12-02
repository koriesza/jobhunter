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


# ───────────────────────── Suivi des candidatures VIE ─────────────────────────

from datetime import datetime, timedelta, timezone  # noqa: E402

from app.models import OfferStatus  # noqa: E402

MAINTENANT = datetime(2026, 12, 10, 8, 10, tzinfo=timezone.utc)


def test_fin_de_diffusion():
    """La recherche donne endBroadcastDate ; la fiche détaillée renvoie « 0001-01-01 » : début + durée."""
    attendu = datetime(2027, 1, 1, 22, 59, tzinfo=timezone.utc)          # 01/01/2027 23 h 59, heure de Paris
    assert vie.fin_diffusion({"endBroadcastDate": "2027-01-01T00:00:00"}) == attendu
    assert vie.fin_diffusion({"endBroadcastDate": "0001-01-01T00:00:00", "startBroadcastDate": "2026-12-02T00:00:00",
                              "durationBroadcast": 30.0}) == attendu
    assert vie.fin_diffusion({"endBroadcastDate": "0001-01-01T00:00:00", "startBroadcastDate": "0001-01-01T00:00:00",
                              "durationBroadcast": 30.0}) is None
    assert vie.fin_diffusion({}) is None
    assert vie.vers_offre(offre(1, endBroadcastDate="2027-01-01T00:00:00"))["deadline"] == attendu


def _vie(session, ext="101", status=OfferStatus.APPLIED, **kw):
    o = Offer(source="vie", external_id=ext, url=f"{vie.SITE}/offres/{ext}", title="Growth Manager",
              company="Kerlab GmbH", description="Mission.", content_hash=ext, status=status, **kw)
    session.add(o)
    session.flush()
    return o


def _suivre(session, fiches, now=MAINTENANT):
    """fiches : {id: dict | None (offre retirée)} ; renvoie (rapport, notifications, ids demandés)."""
    notes, demandes = [], []

    def get(url, cle):
        assert cle == "cle/publique+test=" and url.startswith("https://api.exemple.test/api/Offers/details/")
        ext = url.rsplit("/", 1)[1]
        demandes.append(ext)
        if fiches.get(ext) is None:
            raise vie.OffreAbsente("500")
        return fiches[ext]

    rep = vie.suivre_candidatures(session, page=lambda u: PAGE, post=lambda u, b, k: {"result": []}, get=get,
                                  notify=lambda t, **k: notes.append(t), now=now)
    return rep, notes, demandes


def test_offre_en_ligne_candidats_et_fin_de_diffusion(session):
    o = _vie(session)
    _vie(session, "102", status=OfferStatus.DRAFT_READY)            # pas encore postulé : pas suivie
    rep, notes, demandes = _suivre(session, {"101": {"candidateCounter": "47", "idMotifDesactivationOffre": 0,
                                                     "startBroadcastDate": "2026-12-02T00:00:00", "durationBroadcast": 30}})
    assert demandes == ["101"] and notes == [] and rep == {"verifiees": 1, "fermees": 0, "signalees": 0}
    assert o.status == OfferStatus.APPLIED
    assert o.suivi_vie["candidats"] == 47 and o.suivi_vie["etat"] == "en ligne"
    assert o.deadline == datetime(2027, 1, 1, 22, 59, tzinfo=timezone.utc)


def test_offre_pourvue_ferme_la_candidature(session):
    o = _vie(session)
    rep, notes, _ = _suivre(session, {"101": {"candidateCounter": 12, "idMotifDesactivationOffre": 1}})
    assert o.status == OfferStatus.EMPLOYER_REJECTED and rep["fermees"] == 1
    assert "pourvue" in o.history[-1].note and notes[0].startswith("📪 VIE terminé : Growth Manager")
    assert f"/offers/{o.id}" in notes[0]


def test_offre_retiree_avant_la_fin_confirmee_le_lendemain(session):
    o = _vie(session, deadline=MAINTENANT + timedelta(days=20))
    rep, notes, _ = _suivre(session, {})                             # 1er matin absente : peut-être une panne
    assert o.status == OfferStatus.APPLIED and notes == [] and o.suivi_vie["etat"] == "retirée du site"
    _suivre(session, {}, now=MAINTENANT + timedelta(hours=2))        # même matin : toujours pas
    assert o.status == OfferStatus.APPLIED
    rep, notes, _ = _suivre(session, {}, now=MAINTENANT + timedelta(days=1))
    assert o.status == OfferStatus.EMPLOYER_REJECTED and "retirée du site avant la fin" in notes[0]


def test_offre_revenue_efface_l_absence(session):
    o = _vie(session, deadline=MAINTENANT + timedelta(days=20))
    _suivre(session, {})
    _suivre(session, {"101": {"candidateCounter": 3}}, now=MAINTENANT + timedelta(hours=22))
    assert "absente_depuis" not in o.suivi_vie
    _suivre(session, {}, now=MAINTENANT + timedelta(days=2))         # nouvelle absence : on recompte
    assert o.status == OfferStatus.APPLIED


def test_diffusion_terminee_attend_30_jours(session):
    fin = MAINTENANT - timedelta(days=5)
    o = _vie(session, deadline=fin)
    _suivre(session, {})                                             # disparue après sa fin : expirée, pas pourvue
    _suivre(session, {}, now=MAINTENANT + timedelta(days=1))
    assert o.status == OfferStatus.APPLIED
    rep, notes, _ = _suivre(session, {}, now=fin + timedelta(days=30, hours=1))
    assert o.status == OfferStatus.EMPLOYER_REJECTED and "sans nouvelles depuis 30 jours" in notes[0]


def test_entretien_jamais_ferme_prevenu_une_fois(session):
    o = _vie(session, status=OfferStatus.INTERVIEW)
    rep, notes, _ = _suivre(session, {"101": {"idMotifDesactivationOffre": 1}})
    assert o.status == OfferStatus.INTERVIEW and rep["signalees"] == 1 and notes[0].startswith("📬 VIE en entretien")
    _, notes, _ = _suivre(session, {"101": {"idMotifDesactivationOffre": 1}}, now=MAINTENANT + timedelta(days=1))
    assert notes == [] and o.suivi_vie["signale"] is True


def test_api_en_panne_rien_ne_change(session):
    o = _vie(session)

    def panne(url, body, cle):
        raise vie.httpx.ConnectError("hors ligne")
    with pytest.raises(vie.httpx.ConnectError):
        vie.suivre_candidatures(session, page=lambda u: PAGE, post=panne, get=None, notify=None, now=MAINTENANT)
    assert o.status == OfferStatus.APPLIED and o.suivi_vie is None


def test_sans_candidature_vie_aucun_appel(session):
    def interdit(*a):
        raise AssertionError("aucun appel attendu")
    assert vie.suivre_candidatures(session, page=interdit, post=interdit, get=interdit) == \
        {"verifiees": 0, "fermees": 0, "signalees": 0}


def test_tache_coupee_avec_la_fonctionnalite(monkeypatch):
    from app.worker import runtime, tasks
    monkeypatch.setattr(vie, "suivre_candidatures", lambda db: pytest.fail("fonctionnalité coupée"))
    monkeypatch.setattr(tasks.features, "enabled", lambda key, *a: False)
    assert tasks.vie_tick() == {}
    assert any(j.name == "suivi des VIE" and j.fn is tasks.vie_tick and j.catch_up for j in runtime.jobs())


def test_fiche_affiche_le_suivi():
    import uuid

    from app.db import SessionLocal, init_db
    init_db()
    s = SessionLocal()
    ext = uuid.uuid4().hex
    o = Offer(source="vie", external_id=ext, url=f"{vie.SITE}/offres/{ext}", title="Growth Manager", company="Kerlab GmbH",
              description="Mission.", content_hash=ext, status=OfferStatus.APPLIED,
              deadline=datetime(2027, 1, 1, 22, 59, tzinfo=timezone.utc),
              suivi_vie={"candidats": 47, "etat": "en ligne", "verifie_le": MAINTENANT.isoformat()})
    s.add(o)
    s.commit()
    oid = o.id
    s.close()
    page = TestClient(app).get(f"/offers/{oid}").text
    assert "Fin de diffusion" in page and "Suivi VIE" in page and "47</span> candidats" in page and "en ligne" in page
