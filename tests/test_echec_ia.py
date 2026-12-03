"""Réponse de l'IA invalide à chaque essai : pas de relance en boucle, reprise 24 h plus tard, recherche terminée."""
import uuid
from datetime import timedelta

import pytest

from app.db import init_db, session_scope
from app.llm import LLMError, LLMInvalidOutput
from app.models import ECHEC_IA, Offer, OfferStatus, Score, utcnow
from app.worker import runtime, tasks


@pytest.fixture
def env(monkeypatch):
    init_db()
    monkeypatch.setenv("JOBHUNTER_RUNTIME", "inline")
    monkeypatch.setattr(tasks, "llm_configured", lambda: True)
    later = []
    monkeypatch.setattr(runtime, "later", lambda s, fn, *a, **k: later.append(s))
    return later


def _offer(status=OfferStatus.SCRAPED) -> int:
    with session_scope() as db:
        o = Offer(source="jooble", external_id=uuid.uuid4().hex, url="u", title="Growth Manager",
                  company="Kerlab", description="x", content_hash=uuid.uuid4().hex)
        db.add(o)
        db.flush()
        if status == OfferStatus.SCORED:
            o.score = Score(total=80, breakdown={}, ats_keywords=[], red_flags=[], model="t")
            o.set_status(OfferStatus.SCORED, "score 80")
        return o.id


def _agent(exc):
    class Agent:
        def score_offer(self, db, offer):
            raise exc
        run = score_offer
    return Agent


def test_reponse_invalide_pas_relancee_puis_reprise_24h_plus_tard(env, monkeypatch):
    oid = _offer()
    monkeypatch.setattr(tasks, "ScorerAgent", _agent(LLMInvalidOutput("Sortie invalide après 3 essais : [...]")))
    tasks.pipeline.delay(oid)
    assert env == []                                               # aucune relance programmée
    with session_scope() as db:
        o = db.get(Offer, oid)
        assert o.status == OfferStatus.SCRAPED and o.history[-1].note.startswith(f"{ECHEC_IA} (notation)")
        assert o.echec_ia_recent()
        o.updated_at = utcnow() - timedelta(hours=2)               # « bloquée » pour la relance horaire

    relancees = []
    monkeypatch.setattr(tasks, "enqueue_pipeline", lambda i, *a: relancees.append(i))
    tasks.process_pending.run()
    assert oid not in relancees                                    # pas avant 24 h
    with session_scope() as db:
        db.get(Offer, oid).history[-1].at = utcnow() - timedelta(hours=25)
    tasks.process_pending.run()
    assert oid in relancees                                        # puis reprise normale


def test_ia_indisponible_toujours_reessayee(env, monkeypatch):
    oid = _offer()
    monkeypatch.setattr(tasks, "ScorerAgent", _agent(LLMError("mistral HTTP 429 : quota")))
    tasks.pipeline.delay(oid)
    assert env == [60]                                             # quota, saturation : nouvel essai dans 60 s
    with session_scope() as db:
        assert not db.get(Offer, oid).echec_ia_recent()


def test_redaction_invalide_notee_sans_relance(env, monkeypatch):
    oid = _offer(OfferStatus.SCORED)
    monkeypatch.setattr(tasks, "WriterAgent", _agent(LLMInvalidOutput("Sortie invalide après 3 essais : [...]")))
    tasks.write_draft.delay(oid, True)
    assert env == []
    with session_scope() as db:
        o = db.get(Offer, oid)
        assert o.status == OfferStatus.SCORED and o.history[-1].note.startswith(f"{ECHEC_IA} (rédaction)")


def test_recherche_terminee_meme_si_une_offre_n_a_pas_pu_etre_notee(env, monkeypatch):
    from fastapi.testclient import TestClient
    from app import progress
    from app.api.main import app
    notee, echec = _offer(), _offer()
    monkeypatch.setattr(progress, "_state", {"phase": None})
    progress.start()
    progress.notation([notee, echec])
    with session_scope() as db:
        db.get(Offer, notee).set_status(OfferStatus.REJECTED, "score 30 < seuil 70")
        db.get(Offer, echec).note_echec_ia("notation")
    st = TestClient(app).get("/sourcing/progress").json()
    assert st["done"] and st["detail"] == "0 qualifiée"
    assert "1 que l'IA n'a pas pu noter (nouvel essai dans 24 h)" in st["long"]
