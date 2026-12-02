"""Lot 4 : chaque notification est gardée (date, type, texte, offre, lue ou non) et consultable dans l'onglet
« Notifications » : pastille des non lues, filtres par type, « tout marquer comme lu », clic vers l'offre."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import notifications as N
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer
from app.notify import notify


@pytest.fixture(autouse=True)
def historique(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "_chemin", lambda: tmp_path / "notifications.sqlite")
    return tmp_path / "notifications.sqlite"


@pytest.fixture
def client():
    with TestClient(app) as c:          # « with » : tables créées au démarrage
        yield c


def _offre(titre="Growth Manager", entreprise="Kerlab") -> int:
    init_db()
    with SessionLocal() as s:
        o = Offer(source="manual", external_id=f"n-{datetime.now().timestamp()}", url="https://exemple.org/o",
                  title=titre, company=entreprise, description="x",
                  content_hash=Offer.compute_hash(entreprise, titre, f"n{datetime.now().timestamp()}"))
        s.add(o)
        s.commit()
        return o.id


@pytest.mark.parametrize("texte, attendu", [
    ("🎯 Offre qualifiée (82/100) : Growth Manager — Kerlab", "offre"),
    ("📝 Brouillon prêt (85/100) : Growth Manager — Kerlab", "a_valider"),
    ("🟠 Formulaire pré-rempli : Growth Manager — Kerlab", "a_valider"),
    ("✅ Candidature envoyée : Growth Manager — Kerlab", "envoi"),
    ("↩️ Relance envoyée (unique) : Growth Manager — Kerlab", "envoi"),
    ("📬 Réponse de Kerlab (accusé) : Growth Manager", "reponse"),
    ("📪 Réponse de Kerlab (refus) : Growth Manager", "reponse"),
    ("📅 Réponse de Kerlab (entretien) : Growth Manager", "entretien"),
    ("📭 Candidature non reçue (adresse invalide) : Growth Manager", "rebond"),
    ("⛔ Envoi automatique impossible : Growth Manager", "erreur"),
    ("🖐️ À envoyer toi-même (88/100) : Growth Manager", "action"),
    ("JobHunter 2.6.0 est disponible", "info"),
])
def test_type_devine_d_apres_l_icone(texte, attendu):
    assert N.deviner_type(texte) == attendu


def test_chaque_notification_est_gardee(monkeypatch):
    from app import features
    monkeypatch.setattr(features, "enabled", lambda key, c=None: key != "notifications")   # envois coupés
    notify("✅ Candidature envoyée : Growth Manager — Kerlab\nhttp://localhost:8765/offers/42")
    notify("📅 Réponse de Kerlab (entretien) : Growth Manager", kind="entretien", offer_id=7)
    a, b = N.lister()                                   # la plus récente d'abord
    assert (a["type"], a["offre_id"], a["titre"], a["lue_le"]) == ("entretien", 7, "📅 Réponse de Kerlab (entretien) : Growth Manager", None)
    assert (b["type"], b["offre_id"], b["details"]) == ("envoi", 42, ["http://localhost:8765/offers/42"])
    assert isinstance(b["cree_le"], datetime)
    assert N.compter_non_lues() == {"envoi": 1, "entretien": 1, "total": 2}


def test_jamais_bloquant(monkeypatch, tmp_path):
    monkeypatch.setattr(N, "_chemin", lambda: tmp_path)          # un dossier : impossible d'y ouvrir une base
    assert N.enregistrer("⛔ Erreur") is None and N.lister() == [] and N.non_lues() == 0
    notify("⛔ Erreur")                                           # ne lève rien


def test_onglet_pastille_filtres(client):
    oid = _offre()
    notify(f"🎯 Offre qualifiée (82/100) : Growth Manager — Kerlab\nLa voir : http://localhost:8765/offers/{oid}")
    notify("⛔ Envoi bloqué (Growth Manager) : complète d'abord le CV")
    notify("📭 Candidature non reçue (adresse invalide) : Growth Manager — Kerlab")
    accueil = client.get("/wiki").text
    assert 'href="/notifications"' in accueil and "non lues : </span>3</span>" in accueil      # pastille partout
    page = client.get("/notifications").text
    assert "3 non lues" in page and "Tout marquer comme lu" in page
    assert "Offre qualifiée (82/100)" in page and "Growth Manager — Kerlab" in page            # titre de l'offre liée
    assert "https://" not in page.split("notif-list")[1].split("</ul>")[0].split("notif-detail")[0]
    filtre = client.get("/notifications?type=erreur").text
    assert "Envoi bloqué" in filtre and "Offre qualifiée" not in filtre
    assert client.get("/notifications/compte").json() == {"non_lues": 3}


def test_tout_marquer_comme_lu_respecte_le_filtre(client):
    notify("⛔ Erreur 1")
    notify("⛔ Erreur 2")
    notify("🎯 Offre qualifiée : Growth Manager — Kerlab")
    r = client.post("/notifications/tout-lire", data={"type": "erreur"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/notifications?type=erreur"
    assert N.compter_non_lues() == {"offre": 1, "total": 1}
    assert "Offre qualifiée" not in client.get("/notifications?non_lues=1&type=erreur").text
    client.post("/notifications/tout-lire", data={})
    assert N.non_lues() == 0 and "Tout est lu" in client.get("/notifications").text
    assert "Rien ici" in client.get("/notifications?non_lues=1").text


def test_clic_vers_l_offre(client):
    oid = _offre()
    notify(f"📝 Brouillon prêt (85/100) : Growth Manager — Kerlab\nRelire : http://localhost:8765/offers/{oid}")
    notify("⛔ Erreur sans offre")
    avec, sans = sorted(N.lister(), key=lambda n: n["id"])
    r = client.get(f"/notifications/{avec['id']}/ouvrir", follow_redirects=False)
    assert r.headers["location"] == f"/offers/{oid}" and N.obtenir(avec["id"])["lue_le"]
    r = client.get(f"/notifications/{sans['id']}/ouvrir", follow_redirects=False)
    assert r.headers["location"] == "/notifications" and N.non_lues() == 0
    notify("📝 Brouillon prêt : http://localhost:8765/offers/999999")        # offre supprimée depuis
    n = N.lister()[0]
    assert client.get(f"/notifications/{n['id']}/ouvrir", follow_redirects=False).headers["location"] == "/notifications"
    assert "offre supprimée" in client.get("/notifications").text


def test_menage_des_vieilles_notifications_lues():
    vieille = N.enregistrer("⛔ Vieille erreur lue")
    N.enregistrer("⛔ Vieille erreur non lue")
    N.marquer_lues([vieille])
    dans_sept_mois = datetime.now(timezone.utc) + timedelta(days=N.CONSERVATION_LUES_JOURS + 30)
    assert N.purger(dans_sept_mois) == 1
    assert [n["titre"] for n in N.lister()] == ["⛔ Vieille erreur non lue"]     # les non lues restent
