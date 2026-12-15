"""Lot D : candidatures spontanées (raison prouvée, adresse publique, jamais deux fois la même structure)."""
import copy

import pytest

from app import features
from app.agents import autopilot, spontaneous as sp
from app.agents.writer import WriterAgent
from app.models import Offer, OfferStatus
from app.schemas import MailSpontane
from tests.conftest import FakeLLM
from tests.test_writer import GOOD_CV

ACCUEIL = """<html><head><title>Kerlab – automatisation pour PME</title></head><body>
<h1>Kerlab automatise le marketing des PME bretonnes</h1>
<p>Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.</p>
<a href="mailto:jean.dupont@kerlab.fr">Jean</a> <a href="mailto:contact@kerlab.fr">Contact</a>
<p>Écrivez à jobs [at] kerlab [dot] fr pour nous rejoindre. Données : dpo@kerlab.fr, ami@autre.fr</p>
</body></html>"""
SITE_SANS_ADRESSE = "<html><body><h1>Nordik</h1><p>Nordik lance en novembre 2026 son agent IA pour les artisans.</p></body></html>"


def fake_get(pages: dict):
    def get(url):
        url = url.rstrip("/")
        if url in pages:
            return 200, url, pages[url]
        return 404, url, ""
    return get


def analyse(**over):
    return {"structure_active": True, "metier": "Automatisation marketing pour les PME.",
            "raison": "Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.",
            "citation": "Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.",
            "source_url": "https://kerlab.fr", "equipe_visee": "Growth", "note": 5,
            "justification": "Métier identique au poste visé."} | over


@pytest.fixture(autouse=True)
def actif(monkeypatch):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "entreprises": ["https://kerlab.fr"],
                                                             "decouverte_ia": False, "max_par_jour": 3})


def test_lecture_du_site_et_adresse_publique():
    site = sp.fetch_site("kerlab.fr", get=fake_get({"https://kerlab.fr": ACCUEIL}), pause=(0, 0))
    assert site.domain == "kerlab.fr" and list(site.pages) == ["https://kerlab.fr"]
    assert {"jean.dupont@kerlab.fr", "contact@kerlab.fr", "jobs@kerlab.fr", "dpo@kerlab.fr"} <= set(site.emails)
    # jobs@ (générique, publiée sur leur site) avant contact@ ; jamais prenom.nom@, dpo@ ni une autre structure
    assert sp.pick_public_email(site) == ("jobs@kerlab.fr", "https://kerlab.fr")
    site.emails = {"jean.dupont@kerlab.fr": "u", "dpo@kerlab.fr": "u", "ami@autre.fr": "u"}
    assert sp.pick_public_email(site) is None


def test_citation_inventee_refusee():
    site = sp.fetch_site("kerlab.fr", get=fake_get({"https://kerlab.fr": ACCUEIL}), pause=(0, 0))
    from app.profile import get_profile
    fausse = analyse(raison="Kerlab a levé 5 millions d'euros.", citation="Kerlab a levé 5 millions d'euros.")
    llm = FakeLLM([fausse, analyse()])
    a = sp.qualify(llm, site, "Kerlab", get_profile(), "Growth Manager")
    assert a.raison.startswith("Kerlab a levé 2 millions") and len(llm.calls) == 2
    assert "mot pour mot" in llm.calls[1]["messages"][-1]["content"]


def test_cible_qualifiee_puis_jamais_recontactee(session):
    get = fake_get({"https://kerlab.fr": ACCUEIL})
    ids = sp.run_spontaneous(session, llm=FakeLLM([analyse()]), get=get, pause=(0, 0))
    assert len(ids) == 1
    o = session.get(Offer, ids[0])
    assert o.status == OfferStatus.SCORED and o.source == "spontanee" and o.contact_email == "jobs@kerlab.fr"
    assert o.title.startswith("Candidature spontanée") and o.score.total == 95
    assert "levé 2 millions" in o.description and "jobs@kerlab.fr (publiée sur https://kerlab.fr)" in o.description
    assert sp.run_spontaneous(session, llm=FakeLLM([]), get=get, pause=(0, 0)) == []      # même domaine : jamais deux fois


def test_sans_raison_ou_note_basse_ecartee(session, monkeypatch):
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "decouverte_ia": False,
                                                             "entreprises": ["https://kerlab.fr", "https://nordik.io"]})
    get = fake_get({"https://kerlab.fr": ACCUEIL, "https://nordik.io": SITE_SANS_ADRESSE})
    llm = FakeLLM([analyse(raison=None, citation=None, source_url=None),
                   analyse(note=3, raison=None, citation=None, source_url=None, justification="Trop loin du poste.")])
    assert sp.run_spontaneous(session, llm=llm, get=get, pause=(0, 0)) == []
    notes = [o.history[-1].note for o in session.query(Offer).all()]
    assert sp.NO_REASON in notes and any("note 3/5" in n for n in notes)


def test_sans_adresse_a_completer_puis_saisie(session, monkeypatch):
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "decouverte_ia": False,
                                                             "entreprises": ["https://nordik.io"]})
    raison = "Nordik lance en novembre 2026 son agent IA pour les artisans."
    llm = FakeLLM([analyse(raison=raison, citation=raison, source_url="https://nordik.io")])
    assert sp.run_spontaneous(session, llm=llm, get=fake_get({"https://nordik.io": SITE_SANS_ADRESSE}), pause=(0, 0)) == []
    o = session.query(Offer).one()
    assert sp.waiting_for_address(o)
    with pytest.raises(ValueError):
        sp.set_address(session, o, "pas une adresse")
    sp.set_address(session, o, "Hello@Nordik.io")
    assert o.status == OfferStatus.SCORED and o.contact_email == "hello@nordik.io"


def test_site_qui_ne_nomme_pas_la_structure_ecarte(session, monkeypatch):
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "decouverte_ia": False, "entreprises": ["Fantome"]})
    llm = FakeLLM([{"cibles": [{"nom": "Fantome", "site": "https://kerlab.fr"}]}])     # l'IA se trompe de site
    assert sp.run_spontaneous(session, llm=llm, get=fake_get({"https://kerlab.fr": ACCUEIL}), pause=(0, 0)) == []
    assert session.query(Offer).count() == 0


GOOD_MAIL = {
    "objet": "Candidature spontanée – Growth Manager – Camille Exemple",
    "salutation": "Madame, Monsieur,",
    "paragraphes": [
        "Je vous écris pour savoir si l'équipe Growth de Kerlab pourrait accueillir un Growth Manager.",
        "Chez SaaSco, j'ai réduit le CAC de 28 % sur 15 k€ mensuels de Google Ads et LinkedIn Ads, et lancé un programme "
        "partenaires qui apporte 22 % des nouveaux clients.",
        "Vous ouvrez un bureau à Rennes après votre levée de 2 millions d'euros : c'est le moment où l'acquisition "
        "locale et les partenariats comptent le plus.",
        "Vous trouverez mon CV en pièce jointe. Existe-t-il une opportunité correspondant à ce profil ? Je peux vous "
        "présenter mon approche en 20 minutes.",
    ],
    "formule_fin": "Bien cordialement,",
}


def test_redaction_email_spontane(session):
    ids = sp.run_spontaneous(session, llm=FakeLLM([analyse()]), get=fake_get({"https://kerlab.fr": ACCUEIL}), pause=(0, 0))
    o = session.get(Offer, ids[0])
    mauvais = copy.deepcopy(GOOD_MAIL)
    mauvais["paragraphes"][0] = "Votre offre de Growth Manager chez Kerlab m'intéresse."
    llm = FakeLLM([GOOD_CV, mauvais, GOOD_MAIL])
    app = WriterAgent(llm=llm).run(session, o)
    assert "Aucune offre n'a été publiée" in llm.calls[-1]["messages"][-1]["content"]
    assert o.status == OfferStatus.DRAFT_READY
    assert app.letter_json["kind"] == "spontane" and app.letter_pdf_path is None and app.cv_pdf_path
    assert app.short_message.startswith("Madame, Monsieur,") and app.short_message.endswith("Bien cordialement,")
    assert app.email_subject == GOOD_MAIL["objet"]
    assert app.ats_report.get("ai_decision") is None                      # pas de tri IA « offre » pour une spontanée
    # envoi : validation manuelle par défaut, corps complet + signature
    assert autopilot.maybe_auto_approve(session, o, autopilot.DEFAULTS | {"actif": True, "score_min": 80}) in (
        "spontanee_manuelle", "profil_exemple")
    from app.mailer import candidature_body
    body = candidature_body(app.short_message, "Camille Exemple", "06 00 00 00 00", complete=True)
    assert body.startswith("Madame, Monsieur,") and body.count("Bonjour") == 0 and body.endswith("06 00 00 00 00")


def test_schema_mail():
    assert MailSpontane.model_validate(GOOD_MAIL).objet.startswith("Candidature spontanée")


def test_analyse_coupe_les_textes_libres_trop_longs():
    from app.agents.spontaneous import Analyse
    a = Analyse(structure_active=True, metier="m " * 200, equipe_visee="e " * 100, note=4, justification="mot " * 150)
    assert len(a.justification) <= 350 and a.justification.endswith("…")
    assert len(a.metier) <= 250 and len(a.equipe_visee) <= 120


def test_est_un_site_et_domaine_nu_sans_appel_ia(session, monkeypatch):
    for bon in ("https://kerlab.fr", "http://kerlab.fr", "HTTPS://KERLAB.FR", "www.kerlab.fr", "WWW.Kerlab.FR",
                "kerlab.fr", "KERLAB.FR", "jobs.kerlab.co.uk", "kerlab.fr/equipe"):
        assert sp._est_un_site(bon), bon
    for mauvais in ("Kerlab", "Dr. Martens", "S.A.S", "Kerlab S.A.", "kerlab.fr equipe", "https://kerlab.fr x", ""):
        assert not sp._est_un_site(mauvais), mauvais

    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "entreprises": ["kerlab.fr"],
                                                             "decouverte_ia": False, "max_par_jour": 3})
    llm = FakeLLM([analyse()])
    ids = sp.run_spontaneous(session, llm=llm, get=fake_get({"https://kerlab.fr": ACCUEIL}), pause=(0, 0))
    assert len(ids) == 1 and len(llm.calls) == 1
    assert session.get(Offer, ids[0]).status == OfferStatus.SCORED
