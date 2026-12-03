"""Jooble sans navigateur : une offre qui pointe vers Jooble (pas de lien employeur) ne doit plus
ouvrir le navigateur — sauf si le formulaire de l'employeur a été trouvé, auquel cas on y postule."""
import pytest

from app.db import SessionLocal, init_db
from app.models import Offer, OfferStatus
from tests.test_api import _seed

JOOBLE_URL = "https://fr.jooble.org/desc/-123?ckey=x"
LEVER_URL = "https://jobs.lever.co/kerlab/1"


@pytest.fixture
def notifs(monkeypatch):
    import app.notify as notify_mod
    sent: list[str] = []
    monkeypatch.setattr(notify_mod, "notify", lambda t: sent.append(t))
    return sent


@pytest.fixture
def offre_jooble():
    init_db()
    oid = _seed()
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.url = JOOBLE_URL
    o.apply_url = None
    o.ats_type = None
    o.contact_email = None
    o.set_status(OfferStatus.APPROVED)
    s.commit()
    s.close()
    return oid


def _faux_fill(appels):
    import app.agents.executor as ex

    def faux(url, data, **kw):
        appels.append({"url": url, "ats_type": kw.get("ats_type")})
        return ("cancelled", ex.FillReport(), None)
    return faux


def test_jooble_employeur_trouve(monkeypatch, notifs, offre_jooble):
    import app.agents.executor as ex
    from app.agents import autopilot

    oid = offre_jooble
    monkeypatch.setattr(autopilot, "find_direct_form",
                        lambda offer: {"apply_url": LEVER_URL, "ats_type": "lever"})
    appels: list[dict] = []
    monkeypatch.setattr(ex, "fill_and_wait", _faux_fill(appels))

    ex.run_for_offer(oid)

    assert appels == [{"url": LEVER_URL, "ats_type": "lever"}]
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.apply_url == LEVER_URL
    assert o.ats_type == "lever"
    s.close()


def test_jooble_rien_trouve(monkeypatch, notifs, offre_jooble):
    import app.agents.executor as ex
    from app.agents import autopilot

    oid = offre_jooble
    monkeypatch.setattr(autopilot, "find_direct_form", lambda offer: None)
    appels: list[dict] = []
    monkeypatch.setattr(ex, "fill_and_wait", _faux_fill(appels))

    outcome = ex.run_for_offer(oid)

    assert outcome == "jooble_manuel"
    assert not appels                                   # aucun navigateur ouvert
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.APPROVED             # le statut ne change pas
    assert o.application.send_log.startswith("À envoyer toi-même : Jooble")
    s.close()
    assert any(JOOBLE_URL in m for m in notifs)


def test_jooble_recherche_en_panne(monkeypatch, notifs, offre_jooble):
    import app.agents.executor as ex
    from app.agents import autopilot

    oid = offre_jooble

    def boom(offer):
        raise RuntimeError("réseau en panne")

    monkeypatch.setattr(autopilot, "find_direct_form", boom)
    appels: list[dict] = []
    monkeypatch.setattr(ex, "fill_and_wait", _faux_fill(appels))

    outcome = ex.run_for_offer(oid)

    assert outcome == "jooble_manuel"
    assert not appels
    s = SessionLocal()
    o = s.get(Offer, oid)
    assert o.status == OfferStatus.APPROVED
    assert o.application.send_log.startswith("À envoyer toi-même : Jooble")
    s.close()
    assert any(JOOBLE_URL in m for m in notifs)
