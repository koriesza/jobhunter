import uuid

from fastapi.testclient import TestClient

from app.agents.scorer import ScorerAgent
from app.agents.writer import WriterAgent
from app.api.main import app
from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus
from tests.conftest import OFFER_TEXT, FakeLLM, good_scoring
from tests.test_writer import GOOD_CV, GOOD_LETTER


def _seed() -> int:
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
    oid = o.id
    s.close()
    return oid


def test_parcours_validation():
    oid = _seed()
    c = TestClient(app)

    r = c.get("/")
    assert r.status_code == 200 and "Growth Manager" in r.text

    r = c.get(f"/offers/{oid}")
    assert r.status_code == 200 and "Approuver" in r.text and "87" in r.text

    assert c.get(f"/files/{oid}/cv").content[:4] == b"%PDF"

    # pas de formulaire rempli -> confirmer l'envoi est refusé
    assert c.post(f"/offers/{oid}/confirm-submit", follow_redirects=False).status_code == 409

    r = c.post(f"/offers/{oid}/approve", data={"message": "Message retouché à la main."}, follow_redirects=False)
    assert r.status_code == 303

    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.APPROVED and o.application.short_message == "Message retouché à la main."
    o.application.filled_at = o.application.approved_at   # simule l'Agent 4 en attente
    s.commit()
    s.close()

    assert "Confirmer l'envoi" in c.get(f"/offers/{oid}").text
    c.post(f"/offers/{oid}/confirm-submit")
    s = SessionLocal()
    assert s.get(Offer, oid).application.submit_decision == "confirm"
    s.close()
