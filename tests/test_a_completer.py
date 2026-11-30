"""Offres d'alerte partielles : gardées « à compléter », puis renotées sur l'annonce collée à la main."""
import uuid

from fastapi.testclient import TestClient

from app.agents.dedup import auto_rejected
from app.agents.scorer import ScorerAgent, is_a_completer
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus
from tests.conftest import OFFER_TEXT, FakeLLM, good_scoring

PARTIAL = "[ANNONCE COMPLÈTE INACCESSIBLE — alerte Indeed]\nIntitulé : Ingénieur IA H/F\nJacky Perrenot\nNoyal-sur-Vilaine (35)\nCandidature simplifiée"


def _neutre(**over):
    """Notation typique d'un extrait : intitulé moyen, lieu et salaire bons, le reste neutre (= 60/100)."""
    n5 = {"note": 5, "justification": "non précisé dans l'offre"}
    d = good_scoring(adequation_poste={"note": 4, "justification": "Intitulé technique."},
                     competences_stack=n5, seniorite=n5, culture_secteur=n5,
                     localisation_teletravail={"note": 10, "justification": "Noyal-sur-Vilaine (35)."},
                     salaire={"note": 10, "justification": "40-50 k€."})
    d["mots_cles_ats"] = [{"terme": t, "importance": "secondaire", "present_dans_profil": False, "preuve_profil": None}
                          for t in ("Ingénieur IA", "H/F", "Jacky Perrenot", "Noyal-sur-Vilaine", "Candidature simplifiée")]
    d.update(over)
    return d


def _partial_offer(session, desc=PARTIAL):
    o = Offer(source="alerte_indeed", external_id=uuid.uuid4().hex, url="https://fr.indeed.com/x",
              title="Ingénieur IA H/F", company="Jacky Perrenot", location="Noyal-sur-Vilaine (35)",
              description=desc, content_hash=uuid.uuid4().hex)
    session.add(o)
    session.flush()
    return o


def test_extrait_sous_le_seuil_garde_a_completer(session):
    o = _partial_offer(session)
    out = ScorerAgent(llm=FakeLLM([_neutre()])).score_offer(session, o)
    assert out.total == 60 and not out.accepted
    assert o.status == OfferStatus.REJECTED and is_a_completer(o)
    assert auto_rejected(o)        # toujours renotable si l'annonce complète est trouvée chez l'employeur


def test_extrait_mal_place_ou_hors_metier_reste_rejete(session):
    o = _partial_offer(session)
    ScorerAgent(llm=FakeLLM([_neutre(adequation_poste={"note": 2, "justification": "Comptable."})])).score_offer(session, o)
    assert o.status == OfferStatus.REJECTED and not is_a_completer(o)
    o2 = _partial_offer(session)
    ScorerAgent(llm=FakeLLM([_neutre(localisation_teletravail={"note": 0, "justification": "Lyon, sur site."})])
                ).score_offer(session, o2)
    assert not is_a_completer(o2)


def test_annonce_complete_sous_le_seuil_reste_rejetee(session, offer):
    d = _neutre(mots_cles_ats=good_scoring()["mots_cles_ats"])
    ScorerAgent(llm=FakeLLM([d])).score_offer(session, offer)   # annonce complète : pas d'excuse
    assert offer.status == OfferStatus.REJECTED and not is_a_completer(offer)


def test_tableau_de_bord_et_renotation():
    init_db()
    s = SessionLocal()
    o = _partial_offer(s)
    ScorerAgent(llm=FakeLLM([_neutre()])).score_offer(s, o)
    s.commit()
    oid = o.id
    s.close()

    c = TestClient(app)
    assert "à compléter" in c.get("/").text                      # visible dans « À traiter »
    r = c.get("/?status=A_COMPLETER")
    assert r.status_code == 200 and f'data-offer="{oid}"' in r.text
    assert "Renoter avec l’annonce complète" in c.get(f"/offers/{oid}").text

    assert c.post(f"/offers/{oid}/complete", data={"description": "trop court"}).status_code == 409

    import app.api.main as m
    calls = []
    real, m.dispatch_pipeline = m.dispatch_pipeline, calls.append
    try:
        r = c.post(f"/offers/{oid}/complete", data={"description": OFFER_TEXT}, follow_redirects=False)
    finally:
        m.dispatch_pipeline = real
    assert r.status_code == 303 and calls == [oid]
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.SCRAPED and o.score is None and o.description == OFFER_TEXT.strip()
    s.close()
