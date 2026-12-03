"""Registre en mémoire des offres en cours de traitement (app/avancement.py) + appels faits par WriterAgent."""
import time
import uuid

import pytest

from app import avancement
from app.agents.scorer import ScorerAgent
from app.agents.writer import WriterAgent
from app.db import SessionLocal, init_db
from app.models import Offer
from tests.conftest import OFFER_TEXT, FakeLLM, good_scoring
from tests.test_writer import GOOD_CV, GOOD_LETTER


@pytest.fixture(autouse=True)
def _registre_vide():
    avancement._etat.clear()
    yield
    avancement._etat.clear()


def test_etape_en_cours():
    avancement.etape(1, "CV", 10)
    e = avancement.en_cours()[1]
    assert e["etape"] == "CV"
    assert e["pct"] == 10
    assert isinstance(e["depuis_s"], int) and e["depuis_s"] >= 0


def test_pct_borne():
    avancement.etape(2, "X", 150)
    assert avancement.en_cours()[2]["pct"] == 100
    avancement.etape(3, "X", -5)
    assert avancement.en_cours()[3]["pct"] == 0


def test_fin():
    avancement.etape(1, "CV", 10)
    avancement.fin(1)
    assert 1 not in avancement.en_cours()
    avancement.fin(999)      # offre absente : aucune erreur


def test_entree_perimee():
    avancement.etape(4, "X", 50)
    avancement._etat[4]["maj"] = time.time() - avancement.PERIME_S - 1
    assert 4 not in avancement.en_cours()


def test_writer_enregistre_les_etapes(monkeypatch):
    labels = []

    def espion(offer_id, label, pct):
        labels.append(label)

    monkeypatch.setattr(avancement, "etape", espion)
    init_db()
    s = SessionLocal()
    key = uuid.uuid4().hex
    o = Offer(source="manual", external_id=key, url="https://example.org", title="Growth Manager (H/F)",
              company="Kerlab", location="Rennes", description=OFFER_TEXT, content_hash=key)
    s.add(o)
    s.flush()
    ScorerAgent(llm=FakeLLM([good_scoring()])).score_offer(s, o)
    WriterAgent(llm=FakeLLM([GOOD_CV, GOOD_LETTER])).run(s, o)
    s.commit()
    s.close()
    assert "CV" in labels and "Lettre" in labels and "Finalisation" in labels
    assert labels.index("CV") < labels.index("Lettre") < labels.index("Finalisation")
