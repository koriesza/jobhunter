"""La recherche d'offres ne doit jamais garder la base verrouillée pendant ses appels réseau / IA :
sinon un clic sur le tableau de bord (ex. « ajouter ces compétences ») échoue avec « database is locked »."""
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.agents import ats_boards, enrich, sourcer
from app.agents.dedup import PARTIAL_MARK
from app.models import Base

FULL = "Vos missions : piloter l'acquisition payante, A/B tests, HubSpot, partenariats. " * 10


@pytest.fixture
def fichier_db(tmp_path):
    """Vraie base SQLite sur disque (le verrou n'existe pas avec une base en mémoire)."""
    path = tmp_path / "verrou.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s, path
    s.close()
    engine.dispose()


def _ecriture_possible(path) -> bool:
    """Ce que fait le tableau de bord pendant la tâche de fond : une écriture, avec un délai court."""
    con = sqlite3.connect(path, timeout=0.3)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS _clic (x INTEGER)")
        con.execute("INSERT INTO _clic VALUES (1)")
        con.commit()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()


def test_complement_des_offres_partielles_libere_la_base(fichier_db, monkeypatch):
    s, path = fichier_db
    for i in range(3):
        sourcer.upsert_offer(s, source="alerte_indeed", external_id=f"jk{i}", url=f"https://fr.indeed.com/viewjob?jk={i}",
                             apply_url=f"https://fr.indeed.com/viewjob?jk={i}", ats_type="indeed",
                             title="Growth Manager H/F", company=f"Entreprise{i}", location="Rennes (35)",
                             description=f"{PARTIAL_MARK} — seules les informations de l'email d'alerte sont connues]\nx")
    s.commit()
    pendant_le_reseau = []
    job = dict(id="g9", title="Growth Manager", url="https://e.teamtailor.com/jobs/9",
               apply_url="https://e.teamtailor.com/jobs/9", location="Rennes, France", description=FULL)

    def detect(name, cache=None):          # appel réseau / IA : le tableau de bord doit pouvoir écrire
        pendant_le_reseau.append(_ecriture_possible(path))
        return {"ats": "teamtailor", "slug": name.lower()}

    def fetch_board(a, slug, want=None):   # chaque entreprise publie l'annonce complète : l'offre est complétée
        return ats_boards.Board("teamtailor", slug, slug.capitalize(), [dict(job, id=slug)])

    monkeypatch.setattr(ats_boards, "detect", detect)
    monkeypatch.setattr(ats_boards, "fetch_board", fetch_board)
    monkeypatch.setattr(ats_boards, "Cache", lambda *a, **k: None)
    enrich.enrich_partial_offers(s)
    assert pendant_le_reseau and all(pendant_le_reseau)


def test_collecte_des_sources_libere_la_base(fichier_db, monkeypatch):
    s, path = fichier_db
    pendant_le_reseau = []

    def source(*a, **k):
        for i in range(3):
            pendant_le_reseau.append(_ecriture_possible(path))   # page suivante en cours de téléchargement
            yield dict(source="greenhouse", external_id=f"g{i}", url=f"https://x.org/{i}", apply_url=f"https://x.org/{i}",
                       ats_type="greenhouse", title=f"Growth Manager {i}", company=f"Boite{i}", location="Rennes",
                       description=FULL)

    monkeypatch.setattr(ats_boards, "iter_targets", lambda src: [("greenhouse", "boite", None)])
    monkeypatch.setattr(sourcer, "from_board", source)
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a, **k: None)
    sourcer.run_sourcing(s)
    assert len(pendant_le_reseau) >= 3 and all(pendant_le_reseau)


def test_base_occupee_message_lisible():
    from fastapi.testclient import TestClient
    from app.api.main import app

    def occupee():
        raise OperationalError("UPDATE scores", {}, sqlite3.OperationalError("database is locked"))

    app.add_api_route("/_test_base_occupee", occupee, methods=["POST"])
    try:
        r = TestClient(app, raise_server_exceptions=False).post("/_test_base_occupee", headers={"referer": "http://testserver/offers/321"})
    finally:
        app.router.routes = [rt for rt in app.router.routes if getattr(rt, "path", "") != "/_test_base_occupee"]
    assert r.status_code == 503
    assert "occupée" in r.text and "/offers/321" in r.text
