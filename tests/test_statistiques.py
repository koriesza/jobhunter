"""Tests du module `app.statistiques` et de la page `/statistiques`."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
import uuid

from fastapi.testclient import TestClient
import pytest

from app import statistiques as ST
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Application, InboxMessage, Offer, OfferStatus, StatusHistory


def _dt(annee: int, mois: int, jour: int, heure: int = 10) -> datetime:
    return datetime(annee, mois, jour, heure, 0, tzinfo=timezone.utc)


def _offre(
    s,
    ext_id: str,
    status: OfferStatus,
    scraped_at: datetime,
    *,
    source: str = "linkedin",
    applied_at: datetime | None = None,
    response_at: datetime | None = None,
    followup_at: datetime | None = None,
    creer_appli: bool = False,
) -> Offer:
    o = Offer(
        source=source,
        external_id=ext_id,
        url=f"https://example.org/{ext_id}",
        title=f"Poste {ext_id}",
        company=f"Entreprise {ext_id}",
        description="Description courte pour test.",
        content_hash=uuid.uuid4().hex,
        status=status,
        scraped_at=scraped_at,
    )
    s.add(o)
    s.flush()
    if creer_appli or applied_at is not None or response_at is not None or followup_at is not None:
        o.application = Application(
            cv_json={},
            letter_json={},
            applied_at=applied_at,
            response_at=response_at,
            followup_at=followup_at,
        )
        s.flush()
    return o


def test_jour_paris():
    assert ST.jour_paris(datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc)) == date(2026, 12, 11)
    assert ST.jour_paris(datetime(2026, 12, 10, 23, 30)) == date(2026, 12, 11)
    assert ST.jour_paris(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)) == date(2026, 12, 10)
    assert ST.jour_paris(None) is None


def test_debut_periode_et_periode_precedente():
    assert ST.debut_periode(date(2026, 12, 10), "jour") == date(2026, 12, 10)
    assert ST.debut_periode(date(2026, 12, 10), "semaine") == date(2026, 12, 7)
    assert ST.debut_periode(date(2026, 12, 7), "semaine") == date(2026, 12, 7)
    assert ST.debut_periode(date(2026, 12, 10), "mois") == date(2026, 12, 1)

    assert ST.periode_precedente(date(2026, 12, 10), "jour") == date(2026, 12, 9)
    assert ST.periode_precedente(date(2026, 12, 7), "semaine") == date(2026, 11, 30)
    assert ST.periode_precedente(date(2026, 1, 1), "mois") == date(2025, 12, 1)
    assert ST.periode_precedente(date(2026, 3, 1), "mois") == date(2026, 2, 1)

    assert ST.libelle_court(date(2026, 12, 10), "jour") == "10/12"
    assert ST.libelle_court(date(2026, 12, 7), "semaine") == "07/12"
    assert ST.libelle_court(date(2026, 12, 1), "mois") == "déc. 26"


def test_libelle_long():
    assert ST.libelle_long(date(2026, 12, 10), "jour") == "jeudi 10 décembre 2026"
    assert ST.libelle_long(date(2026, 12, 1), "jour") == "mardi 1er décembre 2026"
    assert ST.libelle_long(date(2026, 12, 7), "semaine") == "semaine du 7 au 13 décembre 2026"
    assert ST.libelle_long(date(2026, 11, 30), "semaine") == "semaine du 30 novembre au 6 décembre 2026"
    assert ST.libelle_long(date(2026, 6, 1), "semaine") == "semaine du 1er au 7 juin 2026"
    assert ST.libelle_long(date(2026, 12, 1), "mois") == "décembre 2026"


def test_collecter(session):
    # Offre SCORED et offre APPLIED sans applied_at : ignorées des candidatures, comptées dans offres_trouvees
    _offre(session, "scored", OfferStatus.SCORED, _dt(2026, 12, 1))
    _offre(session, "sans-date", OfferStatus.APPLIED, _dt(2026, 12, 1), creer_appli=True)

    # Refus daté par l'email reçu (et non par l'historique) + deux accusés (le plus ancien compte)
    o_email = _offre(
        session, "refus-email", OfferStatus.EMPLOYER_REJECTED, _dt(2026, 12, 1),
        applied_at=_dt(2026, 12, 1, 9), followup_at=_dt(2026, 12, 3, 9),
    )
    session.add_all([
        StatusHistory(
            offer_id=o_email.id, from_status=OfferStatus.APPLIED,
            to_status=OfferStatus.EMPLOYER_REJECTED, at=_dt(2026, 12, 5),
        ),
        InboxMessage(
            message_id="<refus-1@ex>", offer_id=o_email.id,
            category="refus", received_at=_dt(2026, 12, 4),
        ),
        InboxMessage(
            message_id="<acc-2@ex>", offer_id=o_email.id,
            category="accuse_reception", received_at=_dt(2026, 12, 2),
        ),
        InboxMessage(
            message_id="<acc-1@ex>", offer_id=o_email.id,
            category="accuse_reception", received_at=_dt(2026, 12, 1, 14),
        ),
    ])

    # Refus saisi à la main : daté par l'historique
    o_manuel = _offre(
        session, "refus-manuel", OfferStatus.EMPLOYER_REJECTED, _dt(2026, 12, 2),
        applied_at=_dt(2026, 12, 2),
    )
    session.add(StatusHistory(
        offer_id=o_manuel.id, from_status=OfferStatus.APPLIED,
        to_status=OfferStatus.EMPLOYER_REJECTED, at=_dt(2026, 12, 6),
    ))

    # Entretien puis refus : les deux dates sont conservées
    o_ent_refus = _offre(
        session, "ent-refus", OfferStatus.EMPLOYER_REJECTED, _dt(2026, 12, 1),
        applied_at=_dt(2026, 12, 1),
    )
    session.add_all([
        StatusHistory(
            offer_id=o_ent_refus.id, from_status=OfferStatus.APPROVED,
            to_status=OfferStatus.APPLIED, at=_dt(2026, 12, 1),
        ),
        StatusHistory(
            offer_id=o_ent_refus.id, from_status=OfferStatus.APPLIED,
            to_status=OfferStatus.INTERVIEW, at=_dt(2026, 12, 3),
        ),
        StatusHistory(
            offer_id=o_ent_refus.id, from_status=OfferStatus.INTERVIEW,
            to_status=OfferStatus.EMPLOYER_REJECTED, at=_dt(2026, 12, 8),
        ),
    ])

    # Entretien annulé (INTERVIEW -> APPLIED -> EMPLOYER_REJECTED) : entretien vaut None
    o_annule = _offre(
        session, "ent-annule", OfferStatus.EMPLOYER_REJECTED, _dt(2026, 12, 1),
        applied_at=_dt(2026, 12, 1),
    )
    session.add_all([
        StatusHistory(
            offer_id=o_annule.id, from_status=OfferStatus.APPROVED,
            to_status=OfferStatus.APPLIED, at=_dt(2026, 12, 1),
        ),
        StatusHistory(
            offer_id=o_annule.id, from_status=OfferStatus.APPLIED,
            to_status=OfferStatus.INTERVIEW, at=_dt(2026, 12, 2),
        ),
        StatusHistory(
            offer_id=o_annule.id, from_status=OfferStatus.INTERVIEW,
            to_status=OfferStatus.APPLIED, at=_dt(2026, 12, 3),
        ),
        StatusHistory(
            offer_id=o_annule.id, from_status=OfferStatus.APPLIED,
            to_status=OfferStatus.EMPLOYER_REJECTED, at=_dt(2026, 12, 7),
        ),
    ])
    session.flush()

    donnees = ST.collecter(session)
    assert len(donnees.offres_trouvees) == 6
    par_id = {c.offer_id: c for c in donnees.candidatures}
    assert set(par_id) == {o_email.id, o_manuel.id, o_ent_refus.id, o_annule.id}

    c_email = par_id[o_email.id]
    assert c_email.accuse == date(2026, 12, 1)
    assert c_email.refus == date(2026, 12, 4)
    assert c_email.entretien is None
    assert c_email.relance == date(2026, 12, 3)
    assert c_email.delai_reponse == 3

    c_manuel = par_id[o_manuel.id]
    assert c_manuel.refus == date(2026, 12, 6)
    assert c_manuel.entretien is None
    assert c_manuel.delai_reponse == 4

    c_ent = par_id[o_ent_refus.id]
    assert c_ent.entretien == date(2026, 12, 3)
    assert c_ent.refus == date(2026, 12, 8)
    assert c_ent.delai_reponse == 2

    c_ann = par_id[o_annule.id]
    assert c_ann.entretien is None
    assert c_ann.refus == date(2026, 12, 7)
    assert c_ann.delai_reponse == 6


def test_resume():
    aujourdhui = date(2026, 12, 10)   # jeudi ; semaine du 7 au 13 déc., précédente du 30 nov. au 6 déc.
    donnees = ST.Donnees(
        candidatures=[
            ST.Candidature(1, "apec", OfferStatus.APPLIED, date(2026, 12, 10)),
            ST.Candidature(2, "apec", OfferStatus.EMPLOYER_REJECTED, date(2026, 12, 9), refus=date(2026, 12, 10)),
            ST.Candidature(3, "apec", OfferStatus.APPLIED, date(2026, 12, 2)),
            ST.Candidature(4, "apec", OfferStatus.APPLIED, date(2026, 11, 15)),
            ST.Candidature(5, "apec", OfferStatus.APPLIED, date(2026, 10, 5)),
        ],
        offres_trouvees=[date(2026, 12, 10), date(2026, 12, 9), date(2026, 11, 20)],
    )
    par_cle = {r["cle"]: r for r in ST.resume(donnees, aujourdhui)}

    assert par_cle["envoyees"]["jour"] == 1
    assert par_cle["envoyees"]["jour_avant"] == 1
    assert par_cle["envoyees"]["semaine"] == 2
    assert par_cle["envoyees"]["semaine_avant"] == 1
    assert par_cle["envoyees"]["mois"] == 3
    assert par_cle["envoyees"]["mois_avant"] == 1
    assert par_cle["envoyees"]["total"] == 5

    # Le refus reçu le 10 pour une candidature envoyée le 9 compte aujourd'hui
    assert par_cle["refus"]["jour"] == 1
    assert par_cle["refus"]["jour_avant"] == 0
    assert par_cle["refus"]["semaine"] == 1
    assert par_cle["refus"]["total"] == 1

    assert par_cle["trouvees"]["jour"] == 1
    assert par_cle["trouvees"]["mois_avant"] == 1
    assert par_cle["trouvees"]["total"] == 3


def test_evolution():
    aujourdhui = date(2026, 12, 10)

    # Base vide : minimum de périodes
    ev_vide = ST.evolution(ST.Donnees([], []), "jour", aujourdhui)
    assert len(ev_vide) == ST.FENETRE["jour"][0]
    assert ev_vide[-1]["debut"] == aujourdhui and ev_vide[-1]["en_cours"] is True
    assert all(not p["en_cours"] for p in ev_vide[:-1])
    assert all(
        ev_vide[i]["debut"] - ev_vide[i - 1]["debut"] == timedelta(days=1)
        for i in range(1, len(ev_vide))
    )

    # Entre min et max : 21 jours (du 20 nov. au 10 déc. inclus)
    d_milieu = ST.Donnees([
        ST.Candidature(1, "wttj", OfferStatus.APPLIED, date(2026, 11, 20)),
        ST.Candidature(2, "wttj", OfferStatus.APPLIED, date(2026, 12, 10)),
    ], [])
    ev_milieu = ST.evolution(d_milieu, "jour", aujourdhui)
    assert len(ev_milieu) == 21
    assert ev_milieu[0]["debut"] == date(2026, 11, 20)
    assert ev_milieu[-1]["debut"] == aujourdhui
    assert sum(p["envoyees"] for p in ev_milieu) == 2

    # Au-delà du max : borné au maximum
    d_ancien = ST.Donnees([ST.Candidature(1, "wttj", OfferStatus.APPLIED, date(2024, 1, 15))], [])
    assert len(ST.evolution(d_ancien, "jour", aujourdhui)) == ST.FENETRE["jour"][1]
    assert len(ST.evolution(d_ancien, "mois", aujourdhui)) == ST.FENETRE["mois"][1]

    # Semaines consécutives, la dernière contient aujourd'hui (lundi 7 déc.)
    ev_sem = ST.evolution(d_milieu, "semaine", aujourdhui)
    assert len(ev_sem) == ST.FENETRE["semaine"][0]
    assert ev_sem[-1]["debut"] == date(2026, 12, 7) and ev_sem[-1]["en_cours"] is True
    assert all(
        ev_sem[i]["debut"] - ev_sem[i - 1]["debut"] == timedelta(days=7)
        for i in range(1, len(ev_sem))
    )
    assert sum(p["envoyees"] for p in ev_sem) == 2

    with pytest.raises(ValueError):
        ST.evolution(ST.Donnees([], []), "annee", aujourdhui)


def test_bilan():
    vide = ST.bilan(ST.Donnees([], []))
    assert vide == {
        "total": 0,
        "attente": 0,
        "entretiens": 0,
        "refus": 0,
        "reponses": 0,
        "taux_reponse": None,
        "taux_entretien": None,
        "delai_median": None,
    }

    donnees = ST.Donnees([
        ST.Candidature(1, "apec", OfferStatus.APPLIED, date(2026, 12, 1)),
        ST.Candidature(2, "apec", OfferStatus.APPLIED, date(2026, 12, 2)),
        ST.Candidature(
            3, "apec", OfferStatus.INTERVIEW, date(2026, 12, 1),
            entretien=date(2026, 12, 5), delai_reponse=4,
        ),
        ST.Candidature(
            4, "apec", OfferStatus.EMPLOYER_REJECTED, date(2026, 12, 1),
            entretien=date(2026, 12, 3), refus=date(2026, 12, 8), delai_reponse=2,
        ),
    ], [])
    b = ST.bilan(donnees)
    assert b["attente"] + b["entretiens"] + b["refus"] == b["total"] == 4
    assert b["attente"] == 2 and b["entretiens"] == 1 and b["refus"] == 1
    assert b["reponses"] == 2
    assert b["taux_reponse"] == 50
    assert b["taux_entretien"] == 50
    assert b["delai_median"] == 3


def test_par_source_et_libelle_source():
    assert ST.libelle_source("wttj") == "Welcome to the Jungle"
    assert ST.libelle_source("alerte_apec") == "APEC (alerte email)"
    assert ST.libelle_source("mon_site_perso") == "Mon site perso"

    donnees = ST.Donnees([
        ST.Candidature(1, "indeed", OfferStatus.APPLIED, date(2026, 12, 1)),
        ST.Candidature(2, "indeed", OfferStatus.EMPLOYER_REJECTED, date(2026, 12, 2), refus=date(2026, 12, 5)),
        ST.Candidature(3, "apec", OfferStatus.APPLIED, date(2026, 12, 1)),
        ST.Candidature(4, "apec", OfferStatus.APPLIED, date(2026, 12, 2)),
        ST.Candidature(5, "linkedin", OfferStatus.INTERVIEW, date(2026, 12, 3), entretien=date(2026, 12, 4)),
    ], [])
    lignes = ST.par_source(donnees)
    assert [r["source"] for r in lignes] == ["apec", "indeed", "linkedin"]
    assert lignes[0] == {
        "source": "apec", "libelle": "APEC", "envoyees": 2,
        "attente": 2, "entretiens": 0, "refus": 0, "taux_reponse": 0,
    }
    assert lignes[1]["taux_reponse"] == 50
    assert lignes[2]["taux_reponse"] == 100


def _chip_actif(html: str, par: str) -> bool:
    motif = rf'href="/statistiques\?par={par}#evolution"[^>]*aria-pressed="true"'
    return re.search(motif, html) is not None


def test_page_statistiques(monkeypatch):
    init_db()
    with SessionLocal() as s:
        _offre(
            s, f"stats-{uuid.uuid4().hex[:8]}", OfferStatus.APPLIED,
            _dt(2026, 12, 10), source="wttj", applied_at=_dt(2026, 12, 10),
        )
        s.commit()

    client = TestClient(app)

    r_jour = client.get("/statistiques")
    assert r_jour.status_code == 200
    assert '<a href="/statistiques" aria-current="page">Statistiques</a>' in r_jour.text
    assert _chip_actif(r_jour.text, "jour")
    assert not _chip_actif(r_jour.text, "semaine")
    assert not _chip_actif(r_jour.text, "mois")

    r_sem = client.get("/statistiques?par=semaine")
    assert r_sem.status_code == 200
    assert _chip_actif(r_sem.text, "semaine")
    assert not _chip_actif(r_sem.text, "jour")

    r_mois = client.get("/statistiques?par=mois")
    assert r_mois.status_code == 200
    assert _chip_actif(r_mois.text, "mois")

    r_inc = client.get("/statistiques?par=nimporte")
    assert r_inc.status_code == 200
    assert _chip_actif(r_inc.text, "jour")

    # Cas base vide : message d'état vide et uniquement le tableau « En bref »
    monkeypatch.setattr(ST, "collecter", lambda _s: ST.Donnees([], []))
    r_vide = client.get("/statistiques")
    assert r_vide.status_code == 200
    assert "Aucune candidature envoyée pour l’instant" in r_vide.text
    assert "En bref" in r_vide.text
    assert 'id="evolution"' not in r_vide.text
