"""Réappliquer les filtres après une modification de criteres.yaml."""
from app.agents import scorer
from app.models import Application, Offer, OfferStatus, Score


def _rejected(session, key, location, note=None):
    o = Offer(source="ashby", external_id=key, url="u", title="Growth Marketer", company="Alan",
              location=location, description="Hybrid role.", content_hash=key)
    session.add(o)
    session.flush()
    reason = f"Localisation hors zone sans télétravail ({location})"
    o.score = Score(total=0, breakdown={}, ats_keywords=[], red_flags=[], hard_filter_reason=reason, model="filtre_dur")
    o.set_status(OfferStatus.REJECTED, note or reason)
    session.flush()
    return o


def test_offre_ecartee_renotee_si_le_filtre_passe(session, monkeypatch):
    paris = _rejected(session, "a", "Paris, France")
    berlin = _rejected(session, "b", "Berlin, Germany")
    manuel = _rejected(session, "c", "Paris", note="pas pour moi")          # rejet manuel : intouchable
    c = scorer.load_criteres()
    c["localisation"]["zones_acceptees"] = list(c["localisation"]["zones_acceptees"]) + ["Paris"]
    monkeypatch.setattr(scorer, "load_criteres", lambda: c)

    assert scorer.refilter_rejected(session) == [paris.id]
    assert paris.status == OfferStatus.SCRAPED and paris.score is None
    assert berlin.status == OfferStatus.REJECTED and manuel.status == OfferStatus.REJECTED


def test_seuil_abaisse_envoie_en_redaction(session, monkeypatch):
    def scored(key, total, note):
        o = Offer(source="ashby", external_id=key, url="u", title="Growth Ops", company="Pennylane",
                  location="Paris", description="x", content_hash=key)
        session.add(o)
        session.flush()
        o.score = Score(total=total, breakdown={}, ats_keywords=[], red_flags=[], model="gemini")
        o.set_status(OfferStatus.SCORED, f"score {total}")
        o.set_status(OfferStatus.REJECTED, note)
        session.flush()
        return o
    a73 = scored("s1", 73, "score 73 < seuil 75")
    a60 = scored("s2", 60, "score 60 < seuil 75")
    a74_manuel = scored("s3", 74, "refus manuel")
    c = scorer.load_criteres()
    c["scoring"]["seuil_acceptation"] = 70
    monkeypatch.setattr(scorer, "load_criteres", lambda: c)
    assert scorer.refilter_rejected(session) == [a73.id]
    assert a73.status == OfferStatus.SCORED and a73.score.total == 73          # note gardée, pas de nouvel appel IA
    assert a60.status == OfferStatus.REJECTED and a74_manuel.status == OfferStatus.REJECTED


def test_offre_avec_candidature_intouchable(session, monkeypatch):
    o = _rejected(session, "d", "Paris")
    o.application = Application(cv_json={}, letter_json={})
    session.flush()
    c = scorer.load_criteres()
    c["localisation"]["zones_acceptees"] = ["Paris"]
    monkeypatch.setattr(scorer, "load_criteres", lambda: c)
    assert scorer.refilter_rejected(session) == []
