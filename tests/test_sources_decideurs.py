"""Sources Adzuna / Himalayas / Jobicy, annuaire des entreprises, email du décideur (garanties CNIL),
CV « design » et explication de la note."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import features
from app.agents import decideurs, registre, sourcer, spontaneous as sp
from app.config import load_criteres
from app.models import Offer, OfferStatus
from tests.conftest import FakeLLM
from tests.test_spontanees import analyse, fake_get


# ───────────────────────── Sources ─────────────────────────

def _resp(payload):
    return lambda url, **k: httpx.Response(200, json=payload, request=httpx.Request("GET", url))


@pytest.fixture(autouse=True)
def sans_pause(monkeypatch):
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a, **k: None)


def test_himalayas_filtre_titre_et_zone(monkeypatch):
    jobs = {"jobs": [
        {"title": "Growth Marketing Manager", "companyName": "Kyra", "guid": "g1", "applicationLink": "https://h/1",
         "locationRestrictions": ["France", "Spain"], "description": "<p>Pilote l'acquisition.</p>", "employmentType": "Full Time",
         "currency": "EUR", "minSalary": 45000, "maxSalary": 55000},
        {"title": "Growth Marketing Manager", "companyName": "Usa Only", "guid": "g2", "applicationLink": "https://h/2",
         "locationRestrictions": ["United States"], "description": "x"},
        {"title": "Senior Backend Engineer", "companyName": "Kyra", "guid": "g3", "applicationLink": "https://h/3",
         "locationRestrictions": [], "description": "Go"},
    ]}
    monkeypatch.setattr(httpx, "get", _resp(jobs))
    c = load_criteres() | {"sourcing": {"himalayas": {"actif": True, "mots_cles": ["growth"]}}}
    out = list(sourcer.from_himalayas(c))
    assert [j["company"] for j in out] == ["Kyra"]
    j = out[0]
    assert j["location"] == "Télétravail (France et 1 autres pays)" and j["remote_policy"] == "full_remote"
    assert j["salary_min"] == 45000 and "Pilote l'acquisition." in j["description"]


def test_jobicy_garde_le_lien_jobicy(monkeypatch):
    jobs = {"jobs": [{"id": 7, "url": "https://jobicy.com/jobs/7", "jobTitle": "Marketing Automation Manager",
                      "companyName": "Acme", "jobGeo": "Europe", "jobType": ["Full-Time"],
                      "jobDescription": "<p>HubSpot, n8n</p>"}]}
    monkeypatch.setattr(httpx, "get", _resp(jobs))
    c = load_criteres() | {"sourcing": {"jobicy": {"actif": True, "mots_cles": ["automation"]}}}
    out = list(sourcer.from_jobicy(c))
    assert out and out[0]["url"] == "https://jobicy.com/jobs/7" and out[0]["location"] == "Télétravail (Europe)"


def test_adzuna_sans_cle_ignoree_puis_extrait_marque_partiel(monkeypatch):
    c = load_criteres() | {"sourcing": {"adzuna": {"actif": True, "mots_cles": ["growth"], "lieux": ["Rennes"]},
                                        "max_offres_par_source": 20}}
    assert list(sourcer.from_adzuna(c)) == []                       # pas de clé : rien, sans erreur
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "adzuna_app_id", "id")
    monkeypatch.setattr(s, "adzuna_app_key", "key")
    seen = {}

    def get(url, params=None, **k):
        seen.update(params)
        return httpx.Response(200, request=httpx.Request("GET", url), json={"results": [
            {"id": "99", "title": "<strong>Growth</strong> Manager", "company": {"display_name": "Kerlab"},
             "location": {"display_name": "Rennes, Ille-et-Vilaine"}, "description": "Pilotez l'acquisition…",
             "redirect_url": "https://adzuna.fr/land/99", "contract_type": "permanent", "salary_min": 45000,
             "salary_is_predicted": "1"}]})
    monkeypatch.setattr(httpx, "get", get)
    out = list(sourcer.from_adzuna(c))
    assert seen["where"] == "Rennes" and seen["what"] == "growth" and seen["app_key"] == "key"
    j = out[0]
    assert j["title"] == "Growth Manager" and j["contract_type"] == "CDI" and j["salary_min"] is None  # salaire estimé : ignoré
    from app.agents.dedup import PARTIAL_MARK, is_partial
    assert j["description"].startswith(PARTIAL_MARK) and is_partial(j["description"])   # complétée chez l'employeur


# ───────────────────────── Annuaire des entreprises ─────────────────────────

RESULT = {
    "siren": "123456789", "nom_raison_sociale": "KERLAB CONSEIL", "sigle": None, "activite_principale": "73.11Z",
    "tranche_effectif_salarie": "12", "opposition_diffusion_commerciale": False,
    "siege": {"departement": "75", "libelle_commune": "PARIS", "liste_enseignes": ["KERLAB"]},
    "matching_etablissements": [{"etat_administratif": "A", "code_postal": "35000", "commune": "35238",
                                 "departement": "35", "libelle_commune": "RENNES",
                                 "latitude": "48.1125", "longitude": "-1.6800"}],
    "dirigeants": [
        {"type_dirigeant": "personne physique", "prenoms": "JEAN-MARC ANDRE", "nom": "DUPONT (MARTIN)", "qualite": "Président de SAS"},
        {"type_dirigeant": "personne physique", "prenoms": "OLIVIER", "nom": "AUDIT", "qualite": "Commissaire aux comptes titulaire"},
        {"type_dirigeant": "personne morale", "qualite": "Directeur Général"},
    ],
}


def test_annuaire_lecture_et_pagination(tmp_path):
    e = registre.parse(RESULT, ["35"])
    assert e.nom == "Kerlab Conseil" and e.ville == "Rennes" and e.effectif == "20-49" and e.noms_alternatifs == ["Kerlab"]
    assert [(d.prenom, d.nom, d.qualite) for d in e.dirigeants] == [("Jean-Marc", "Dupont", "Président de SAS")]
    assert registre.departements_of(["Rennes", "Vannes", "Paris", "Atlantide"]) == ["35", "56", "75"]
    assert "https://www.kerlab.fr" in registre.domain_guesses(e)
    pages = []

    def get(params):
        pages.append(params["page"])
        return {"results": [RESULT], "total_pages": 2}
    assert len(registre.search({}, ["Rennes"], 1, get=get)) == 1
    registre.search({}, ["Rennes"], 1, get=get)
    registre.search({}, ["Rennes"], 1, get=get)
    assert pages == [1, 2, 1]                       # page suivante chaque matin, puis on repart du début
    assert registre.parse(RESULT | {"matching_etablissements": [{"etat_administratif": "F", "code_postal": "35000"}]},
                          ["35"]) is None           # plus d'établissement ouvert dans la zone


def test_annuaire_autour_des_villes_avec_leur_rayon():
    vus = []

    def get(params):
        vus.append(params)
        return {"results": [RESULT], "total_pages": 1}
    loc = {"rayons_km": {"Rennes": 80, "Brest": 10}, "rayon_km": 40}
    assert [e.nom for e in registre.search({}, ["Rennes"], 1, get=get, remember=False, loc=loc)] == ["Kerlab Conseil"]
    assert vus[0]["radius"] == 50 and "lat" in vus[0]         # 80 km demandés : 50 km, plafond de l'API
    assert "tranche_effectif_salarie" not in vus[0]           # ignoré dans ce mode : filtré par JobHunter
    vus.clear()
    assert registre.search({}, ["Brest"], 1, get=get, remember=False, loc=loc) == []   # Kerlab est à Rennes
    assert vus[0]["radius"] == 10
    petite = RESULT | {"tranche_effectif_salarie": "01"}
    assert registre.search({}, ["Rennes"], 1, get=lambda p: {"results": [petite], "total_pages": 1},
                           remember=False, loc=loc) == []
    # Départements choisis à la main : recherche par département, comme avant
    vus.clear()
    registre.search({"departements": ["35"]}, ["Rennes"], 1, get=get, remember=False, loc=loc)
    assert vus[0]["departement"] == "35" and "lat" not in vus[0]


# ───────────────────────── Email du décideur ─────────────────────────

def site_of(pages: dict, emails: dict) -> sp.Site:
    s = sp.Site(url="https://kerlab.fr", domain="kerlab.fr")
    s.pages, s.emails = pages, emails
    return s


DIR = [registre.Dirigeant("Jean-Marc", "Dupont", "Président de SAS")]
EQUIPE = "Notre équipe : Jean-Marc Dupont, fondateur. Marie Durand, responsable marketing – marie.durand@kerlab.fr"


@pytest.fixture(autouse=True)
def oppositions_vides():
    for p in (decideurs._opp_path(), decideurs._opp_secours()):
        p.unlink(missing_ok=True)
    yield
    for p in (decideurs._opp_path(), decideurs._opp_secours()):
        p.unlink(missing_ok=True)


def test_adresse_deduite_seulement_avec_format_prouve():
    site = site_of({"https://kerlab.fr/equipe": EQUIPE},
                   {"marie.durand@kerlab.fr": "https://kerlab.fr/equipe", "contact@kerlab.fr": "https://kerlab.fr"})
    c = decideurs.find_contact(site, DIR, mx=lambda d: True)
    assert c.email == "jean-marc.dupont@kerlab.fr" and c.nature == "deduite" and c.format == "prenom.nom"
    assert c.preuve_format == "marie.durand@kerlab.fr" and c.preuve_url == "https://kerlab.fr/equipe"
    # domaine sans MX : on s'abstient
    assert decideurs.find_contact(site, DIR, mx=lambda d: False) is None
    # aucune adresse nominative publiée (formulaire seulement) : jamais de déduction
    assert decideurs.find_contact(site_of({"https://kerlab.fr/equipe": EQUIPE}, {"contact@kerlab.fr": "u"}),
                                  DIR, mx=lambda d: True) is None


def test_pas_de_presence_en_ligne_pas_de_contact():
    site = site_of({"https://kerlab.fr": "Kerlab, agence. Marie Durand – marie.durand@kerlab.fr"},
                   {"marie.durand@kerlab.fr": "https://kerlab.fr"})
    assert decideurs.find_contact(site, DIR, mx=lambda d: True) is None      # Jean-Marc Dupont n'est pas sur le site


def test_adresse_publiee_du_dirigeant_et_formats_ambigus():
    site = site_of({"https://kerlab.fr/equipe": "Jean-Marc Dupont (CEO) : jmdupont@kerlab.fr"},
                   {"jmdupont@kerlab.fr": "https://kerlab.fr/equipe"})
    assert decideurs.formats_of("jean-marc.dupont", "Jean-Marc", "Dupont") == {"prenom.nom"}
    c = decideurs.find_contact(site, DIR, mx=lambda d: False)
    # « jmdupont » ne correspond à aucun format connu pour Jean-Marc : pas « publiée » ; pas de format prouvé non plus
    assert c is None
    site = site_of({"https://kerlab.fr/equipe": "Jean-Marc Dupont, président : jean-marc.dupont@kerlab.fr"},
                   {"jean-marc.dupont@kerlab.fr": "https://kerlab.fr/equipe"})
    c = decideurs.find_contact(site, DIR, mx=lambda d: False)
    assert c.nature == "publiee" and c.email == "jean-marc.dupont@kerlab.fr"     # publiée : pas besoin de MX
    # deux formats différents observés sur le site : on ne devine pas
    site = site_of({"https://kerlab.fr/equipe": EQUIPE + " Paul Martin – pmartin@kerlab.fr"},
                   {"marie.durand@kerlab.fr": "u", "pmartin@kerlab.fr": "u"})
    assert decideurs.find_contact(site, DIR, mx=lambda d: True) is None


def test_mentions_legales_et_opposition():
    ml = "Mentions légales. Le Directeur de la publication est Reynald Marien, Président."
    site = site_of({"https://kerlab.fr/mentions-legales": ml, "https://kerlab.fr/contact": "Paul Martin – paul.martin@kerlab.fr"},
                   {"paul.martin@kerlab.fr": "https://kerlab.fr/contact"})
    c = decideurs.find_contact(site, [], mx=lambda d: True)
    assert c.email == "reynald.marien@kerlab.fr" and c.role == "Directeur de la publication"
    # registre en opposition : les dirigeants du registre ne servent pas, le site seul compte
    site2 = site_of({"https://kerlab.fr/equipe": EQUIPE}, {"marie.durand@kerlab.fr": "u"})
    assert decideurs.find_contact(site2, DIR, opposition_registre=True, mx=lambda d: True) is None
    # « stop » reçu : plus jamais
    decideurs.record_opposition("x@y.fr", "kerlab.fr", "Reynald", "Marien")
    assert decideurs.find_contact(site, [], mx=lambda d: True) is None
    assert decideurs.is_stop("Re: Candidature", "STOP merci\n> Bonjour, je vous écris…")
    assert decideurs.is_stop("Re: Candidature", "Merci de ne plus me contacter.")
    assert not decideurs.is_stop("Re: Candidature", "Bonjour, pouvez-vous m'appeler ?\n> Si vous préférez, répondez stop")


def test_oppositions_secours_atomique_et_concurrence(tmp_path, monkeypatch):
    import os
    import threading

    main = tmp_path / "oppositions.json"
    bak = tmp_path / "oppositions.bak.json"
    monkeypatch.setattr(decideurs, "_opp_path", lambda: main)

    # Aucun fichier : installation neuve
    assert decideurs.is_opposed("x@y.fr") is False

    # Principal tronqué avec copie de secours : l'adresse reste opposée et un nouveau stop garde les anciens
    decideurs.record_opposition("ancien@kerlab.fr", "kerlab.fr", "Paul", "Martin")
    assert main.exists() and bak.exists()
    main.write_text('{"adresses": ["ancien', encoding="utf-8")
    assert decideurs.is_opposed("ancien@kerlab.fr") is True
    decideurs.record_opposition("nouveau@kerlab.fr")
    assert decideurs.is_opposed("ancien@kerlab.fr") is True
    assert decideurs.is_opposed("nouveau@kerlab.fr") is True
    assert decideurs.is_opposed(domain="kerlab.fr", prenom="Paul", nom="Martin") is True

    # Principal supprimé avec copie de secours : toujours opposée
    main.unlink()
    assert decideurs.is_opposed("ancien@kerlab.fr") is True

    # Les deux abîmés : blocage préventif, record_opposition lève sans toucher aux fichiers
    main.write_text("{json cassé", encoding="utf-8")
    bak.write_text("[]", encoding="utf-8")
    assert decideurs.is_opposed("x@y.fr") is True
    site = site_of({"https://kerlab.fr/equipe": EQUIPE}, {"marie.durand@kerlab.fr": "https://kerlab.fr/equipe"})
    assert decideurs.find_contact(site, DIR, mx=lambda d: True) is None
    with pytest.raises(decideurs.OppositionsIllisibles, match="oppositions"):
        decideurs.record_opposition("autre@kerlab.fr")
    assert main.read_text(encoding="utf-8") == "{json cassé"
    assert bak.read_text(encoding="utf-8") == "[]"

    # Échec de os.replace : ancien fichier intact et aucun fichier temporaire laissé
    main.unlink()
    bak.unlink()
    decideurs.record_opposition("garde@kerlab.fr")
    avant = main.read_text(encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disque plein")))
        with pytest.raises(OSError):
            decideurs.record_opposition("echec@kerlab.fr")
    assert main.read_text(encoding="utf-8") == avant
    assert list(tmp_path.glob("*.tmp")) == []

    # 20 enregistrements simultanés : aucune adresse perdue
    main.unlink()
    bak.unlink()
    barriere = threading.Barrier(20)
    erreurs: list[Exception] = []

    def ajouter(i: int) -> None:
        try:
            barriere.wait(timeout=5)
            decideurs.record_opposition(f"u{i}@kerlab.fr")
        except Exception as e:  # noqa: BLE001
            erreurs.append(e)

    threads = [threading.Thread(target=ajouter, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not erreurs
    enregistrees = decideurs.load_oppositions()["adresses"]
    assert len(enregistrees) == 20 and set(enregistrees) == {f"u{i}@kerlab.fr" for i in range(20)}


def test_spontanee_vers_le_dirigeant_avec_ps_et_effacement(session, monkeypatch):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "entreprises": ["https://kerlab.fr"],
                                                             "decouverte_ia": False})
    monkeypatch.setattr(decideurs, "config", lambda: decideurs.DEFAULTS | {"actif": True})
    accueil = ("<html><body><h1>Kerlab</h1><p>Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes.</p>"
               "<p>Contact : contact@kerlab.fr</p></body></html>")
    equipe = ("<html><body><h2>Équipe</h2><p>Paul Martin, directeur général</p>"
              "<p>Marie Durand – marie.durand@kerlab.fr</p></body></html>")
    ml = "<html><body>Kerlab. Responsable de la publication : Paul Martin</body></html>"
    get = fake_get({"https://kerlab.fr": accueil, "https://kerlab.fr/equipe": equipe, "https://kerlab.fr/mentions-legales": ml})
    ids = sp.run_spontaneous(session, llm=FakeLLM([analyse()]), get=get, pause=(0, 0), mx=lambda d: True)
    o = session.get(Offer, ids[0])
    assert o.contact_email == "paul.martin@kerlab.fr" and o.contact_info["nature"] == "deduite"
    assert o.contact_info["generique"] == "contact@kerlab.fr" and "Destinataire : Paul Martin" in o.description
    line = decideurs.transparency_line(o.contact_info)
    assert "stop" in line and "kerlab.fr" in line
    from app.agents.writer import recipient_name
    assert recipient_name(o) == "Paul Martin"
    from app.mailer import candidature_body
    body = candidature_body("Bonjour Paul Martin,\n\nTexte.\n\nBien cordialement,", "Camille Exemple", complete=True, ps=line)
    assert body.endswith(line) and body.index("Camille Exemple") < body.index("PS")
    # plafond quotidien d'adresses déduites
    monkeypatch.setattr(decideurs, "config", lambda: decideurs.DEFAULTS | {"actif": True, "max_par_jour": 1})
    assert decideurs.may_deduce(session)[0] is False
    # jamais utilisée : effacée après 30 jours, l'adresse générique revient
    later = datetime.now(timezone.utc) + timedelta(days=31)
    assert decideurs.purge_unused(session, now=later) == 1
    assert o.contact_email == "contact@kerlab.fr" and o.contact_info["efface"] and "nom" not in o.contact_info


def test_annuaire_dans_les_spontanees(session, monkeypatch):
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    monkeypatch.setattr(sp, "config", lambda: sp.DEFAULTS | {"actif": True, "entreprises": [], "decouverte_ia": False,
                                                             "decouverte_registre": True})
    accueil = ("<html><body><h1>Kerlab Conseil</h1><p>Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un "
               "bureau à Rennes.</p><p>jobs@kerlab.fr</p></body></html>")
    get = fake_get({"https://www.kerlab.fr": accueil})
    raison = "Kerlab a levé 2 millions d'euros en octobre 2026 pour ouvrir un bureau à Rennes."
    ids = sp.run_spontaneous(session, llm=FakeLLM([analyse(source_url="https://www.kerlab.fr", citation=raison)]),
                             get=get, pause=(0, 0), registry_get=lambda p: {"results": [RESULT], "total_pages": 1})
    o = session.get(Offer, ids[0])
    assert o.company == "Kerlab" and o.location == "Rennes" and o.contact_email == "jobs@kerlab.fr"
    assert "Annuaire des entreprises : 20-49 salariés" in o.description


# ───────────────────────── CV design et note expliquée ─────────────────────────

def test_cv_design_html():
    from app.pdf.render import render_cv_design_html
    from app.profile import get_profile
    from app.schemas import TailoredCV
    from tests.test_writer import GOOD_CV
    p = get_profile()
    html = render_cv_design_html(p, TailoredCV(**GOOD_CV))
    assert p.identite.nom in html and "<aside>" in html and "<img" not in html     # sans photo : pas d'image


def test_explication_de_la_note(offer, session):
    from app.agents.scorer import explain
    from app.models import Score
    b = {d: {"note": 8, "justification": ""} for d in ("adequation_poste", "competences_stack", "seniorite",
                                                     "localisation_teletravail", "salaire", "culture_secteur")}
    kws = [{"terme": "SQL", "importance": "critique", "present_dans_profil": False},
           {"terme": "dbt", "importance": "critique", "present_dans_profil": False},
           {"terme": "HubSpot", "importance": "critique", "present_dans_profil": True}]
    offer.score = Score(total=65, breakdown=b, ats_keywords=kws, red_flags=[])
    ex = explain(offer.score, {"adequation_poste": 30, "competences_stack": 25, "seniorite": 15,
                               "localisation_teletravail": 15, "salaire": 10, "culture_secteur": 5})
    assert ex["brut"] == 80 and ex["calcule"] == 65 and ex["plafonds"][0]["max"] == 65
    assert ex["critiques_manquants"] == ["SQL", "dbt"] and ex["parts"][0]["points"] == 24


def test_reglages_sources_et_decideurs():
    from app import reglages
    f = {"himalayas_mots": "growth\nAI automation", "himalayas_actif": "1", "adzuna_mots": "", "jobicy_mots": "",
         "spont_max": "3", "spont_note": "4", "spont_naf": "73.11z\n62.01Z", "spont_tranches": "11", "spont_deps": "",
         "spont_registre": "1", "dec_actif": "1", "dec_max": "2"}
    ch = reglages._agregateurs_changes(f) | reglages._spontanees_changes(f)
    assert ch[("sourcing", "himalayas", "actif")] is True and ch[("sourcing", "himalayas", "mots_cles")] == ["growth", "AI automation"]
    assert ch[("spontanees", "codes_naf")] == ["73.11Z", "62.01Z"] and ch[("spontanees", "decideurs", "actif")] is True
    assert ch[("spontanees", "decideurs", "max_par_jour")] == 2
    with pytest.raises(reglages.ReglageError):
        reglages._spontanees_changes(f | {"spont_naf": "marketing"})


def test_stop_recu_bloque_envoi_et_relance(offer, session):
    from app.agents import autopilot, inbox
    offer.contact_email = "paul.martin@kerlab.fr"
    offer.contact_info = {"nature": "deduite", "nom": "Paul Martin", "email": "paul.martin@kerlab.fr"}
    m = inbox.Mail(message_id="<1>", sender="paul.martin@kerlab.fr", subject="Re: Candidature spontanée", body="Stop.\n> ...")
    sent = []
    assert inbox.apply_stop(offer, m, notify=sent.append) and "ne plus être contacté" in sent[0]
    assert decideurs.is_opposed("paul.martin@kerlab.fr") and decideurs.is_opposed(domain="kerlab.fr", prenom="Paul", nom="Martin")
    assert autopilot._opposed("paul.martin@kerlab.fr")
    assert not inbox.apply_stop(offer, inbox.Mail(message_id="<2>", sender="x@kerlab.fr", subject="Re", body="Avec plaisir !"))


def test_jooble_sans_cle_ignoree_puis_extrait_marque_partiel(monkeypatch):
    c = load_criteres() | {"sourcing": {"jooble": {"actif": True, "mots_cles": ["growth"], "lieux": ["Rennes"]},
                                        "max_offres_par_source": 20}}
    assert list(sourcer.from_jooble(c)) == []
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "jooble_api_key", "k-123")
    seen = {}

    def post(url, json=None, **k):
        seen.update(url=url, **json)
        return httpx.Response(200, request=httpx.Request("POST", url), json={"totalCount": 1, "jobs": [
            {"id": 5, "title": "Growth Manager H/F", "company": "Kerlab", "location": "Rennes (35)",
             "snippet": "Pilotez l'acquisition…", "salary": "45k€", "link": "https://fr.jooble.org/desc/5", "type": "CDI"},
            {"id": 6, "title": "Comptable", "company": "X", "location": "Rennes", "snippet": "y", "link": "l"}]})
    monkeypatch.setattr(httpx, "post", post)
    out = list(sourcer.from_jooble(c))
    assert seen["url"] == "https://fr.jooble.org/api/k-123" and seen["location"] == "Rennes" and seen["radius"] == "40"
    assert [j["title"] for j in out] == ["Growth Manager H/F"]
    from app.agents.dedup import PARTIAL_MARK
    assert out[0]["description"].startswith(PARTIAL_MARK) and "Salaire : 45k€" in out[0]["description"]


# ───────────────────────── Bouton : avancement de la recherche ─────────────────────────

def test_avancement_de_la_recherche(session, monkeypatch):
    from app import progress
    monkeypatch.setattr(progress, "_state", {"phase": None})
    assert progress.snapshot() == {"running": False}
    assert progress.start() and not progress.start()            # une seule collecte à la fois
    progress.collect_total(4)
    progress.step("Jooble")
    st = progress.snapshot()
    assert st["running"] and st["phase"] == "collecte" and st["percent"] == 9 and st["detail"] == "Jooble"
    progress.phase("complement")
    assert progress.snapshot()["percent"] == 40
    progress.notation([1, 2, 3, 4])
    assert not progress.busy() and progress.start() is True       # la notation ne bloque pas la recherche suivante
    progress.notation([1, 2, 3, 4])
    st = progress.snapshot(scraped_left=1)
    assert st["percent"] == 86 and st["detail"] == "3 / 4 offres notées"
    progress.set_summary("2 qualifiées", "4 nouvelles offres, 2 qualifiées")
    progress.finish()
    st = progress.snapshot()
    assert st["done"] and st["detail"] == "2 qualifiées" and st["long"] == "4 nouvelles offres, 2 qualifiées"


def test_progress_endpoint_finit_quand_tout_est_note(monkeypatch):
    from fastapi.testclient import TestClient
    from app import progress
    from app.api.main import app
    from app.db import init_db, session_scope
    init_db()
    monkeypatch.setattr(progress, "_state", {"phase": None})
    with session_scope() as db:
        o = Offer(source="jooble", external_id="p1", url="u", title="Growth Manager", company="Kerlab Progress",
                  description="x", content_hash="hp1")
        db.add(o)
        db.flush()
        oid = o.id
    progress.start()
    progress.notation([oid])
    c = TestClient(app)
    st = c.get("/sourcing/progress").json()
    assert st["running"] and st["percent"] == 45 and st["detail"] == "0 / 1 offres notées"
    with session_scope() as db:
        db.get(Offer, oid).set_status(OfferStatus.REJECTED, "test")
    st = c.get("/sourcing/progress").json()
    assert st["done"] and st["detail"] == "0 qualifiée" and st["long"].startswith("1 nouvelle offre trouvée")
    # le bouton lance la recherche sans recharger la page
    from app.worker import tasks
    calls = []
    monkeypatch.setattr(tasks.source_all, "delay", lambda: calls.append(1))
    assert c.post("/sourcing/run", headers={"Accept": "application/json"}).json() == {"ok": True} and calls
    page = c.get("/")
    assert "data-sourcing" in page.text and "/sourcing/progress" in page.text
