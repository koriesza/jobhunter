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

    assert f"/files/{oid}/cv?v=" in r.text      # adresse qui change à chaque rédaction : jamais l'ancien PDF en cache
    r = c.get(f"/files/{oid}/cv")
    assert r.content[:4] == b"%PDF"
    assert r.headers["cache-control"] == "no-cache"     # CV régénéré : pas d'ancienne copie réaffichée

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


def test_bouton_remplir_le_formulaire(monkeypatch):
    """Envoi automatique bloqué (CAPTCHA) : la fiche lance l'Agent 4 pour cette offre, sans le .bat."""
    import subprocess

    import app.api.main as main
    lances = []

    class FauxProcessus:
        def __init__(self, args, **kw):
            lances.append((args, kw))
            self.fini = False

        def poll(self):
            return 0 if self.fini else None

    monkeypatch.setattr(subprocess, "Popen", FauxProcessus)
    monkeypatch.setattr(main, "_FILL_PROCS", {})
    oid = _seed()
    c = TestClient(app)
    c.post(f"/offers/{oid}/approve", data={"message": "Message."}, follow_redirects=False)
    s = SessionLocal()
    s.get(Offer, oid).application.send_log = "Non envoyée : CAPTCHA présent (pas de contournement : à envoyer toi-même)"
    s.commit()
    s.close()

    bouton = f'action="/offers/{oid}/fill"'
    assert bouton in c.get(f"/offers/{oid}").text
    assert c.post(f"/offers/{oid}/fill", follow_redirects=False).status_code == 303
    args, kw = lances[0]
    assert args[1:] == ["-m", "app.agents.executor", "--offer-id", str(oid)]
    assert kw["env"]["PYTHONIOENCODING"] == "utf-8"
    page = c.get(f"/offers/{oid}").text
    assert "Formulaire en cours de remplissage" in page and bouton not in page
    c.post(f"/offers/{oid}/fill")            # double clic : pas de deuxième Chromium
    assert len(lances) == 1

    autre = _seed()                          # le profil Chromium est déjà pris : on attend
    c.post(f"/offers/{autre}/approve", data={"message": "Message."}, follow_redirects=False)
    s = SessionLocal()
    s.get(Offer, autre).application.send_log = "Non envoyée : CAPTCHA présent"
    s.commit()
    s.close()
    assert "Un autre formulaire est ouvert" in c.get(f"/offers/{autre}").text
    c.post(f"/offers/{autre}/fill")
    assert len(lances) == 1

    main._FILL_PROCS[oid].fini = True        # Chromium fermé : le bouton revient
    assert bouton in c.get(f"/offers/{oid}").text
