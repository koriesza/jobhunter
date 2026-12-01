"""Source Arbeitnow : intitulé, langue de l'annonce, langue exigée, éligibilité depuis la France."""
import httpx
import pytest

from app.agents import sourcer
from app.config import load_criteres

EN = ("You will own our growth experiments and work with the sales team. We are a small team and you will "
      "report to the CEO. Fluent English is required.")


def job(title="Growth Marketing Manager", location="Paris", remote=False, description=EN, company="Kyra", **kw):
    return {"slug": f"{company}-{title}-{location}".lower().replace(" ", "-"), "company_name": company, "title": title,
            "description": f"<p>{description}</p>", "remote": remote, "url": f"https://www.arbeitnow.com/jobs/{company}",
            "tags": [], "job_types": ["Full Time"], "location": location, "created_at": 2_000_000_000} | kw


@pytest.fixture
def c():
    return load_criteres()


def keep(j, c, **cfg):
    return sourcer.arbeitnow_eligible(j, c, cfg)


def test_poste_a_paris_en_anglais_garde(c):
    f, _ = keep(job(), c)
    assert f["location"] == "Paris" and f["remote_policy"] is None and f["source"] == "arbeitnow"
    assert f["url"].startswith("https://www.arbeitnow.com/")       # lien Arbeitnow conservé


def test_intitule_hors_cible(c):
    assert keep(job(title="Senior Backend Engineer"), c)[0] is None


@pytest.mark.parametrize("title,description,raison", [
    ("Growth Marketing Manager (m/w/d)", EN, "langue exigée"),
    ("Growth Marketing Manager", "Wir suchen dich für unser Team und du bist mit dabei. Die Aufgaben sind spannend.", "allemand"),
    ("Growth Marketing Manager", EN + " Fluent German (C1) is required.", "german"),
    ("Content Marketing Specialist (German-speaking)", EN, "German"),
    ("Growth Marketing Manager", "Wij zoeken een collega voor ons team. Het werk is leuk en je werkt bij ons.", "néerlandais"),
])
def test_langues(c, title, description, raison):
    f, why = keep(job(title=title, description=description), c)
    assert f is None and raison in why


def test_allemand_apprecie_passe(c):
    assert keep(job(description=EN + " German is a plus."), c)[0] is not None


def test_annonce_en_francais_ville_sans_pays(c):
    f, _ = keep(job(title="Responsable marketing digital", location="Grimaud",
                    description="Vous piloterez nos campagnes et nous vous accompagnerons dans vos missions."), c)
    assert f["location"] == "Grimaud"           # le Scorer l'écartera ensuite s'il est hors de tes zones


@pytest.mark.parametrize("title,location,description", [
    ("Growth Marketing Manager (Remote Europe)", "Berlin, Germany", EN),
    ("Growth Marketing Manager", "Remote", EN + " This role is remote, open to candidates anywhere in Europe."),
    ("Growth Marketing Manager - EMEA", "Germany", EN),
])
def test_teletravail_etranger_ouvert_a_la_france(c, title, location, description):
    f, why = keep(job(title=title, location=location, remote=True, description=description), c)
    assert f is not None, why
    assert f["remote_policy"] == "full_remote" and f["location"].startswith("Télétravail")


@pytest.mark.parametrize("title,location,description", [
    ("Growth Marketing Manager", "Remote, UK", EN),                                   # rattaché au Royaume-Uni
    ("Growth Marketing Manager (US)", "Remote", EN),
    ("Growth Marketing Manager", "Remote", EN + " You must be based in Germany."),   # résidence imposée
    ("Growth Marketing Manager", "Remote", EN + " Candidates must have the right to work in the UK."),
    ("Growth Marketing Manager", "Remote", EN + " Active SC clearance is needed for this role in Europe."),
    ("Growth Marketing Manager", "Berlin", EN),                    # « remote » sans ouverture à l'Europe
    ("Growth Marketing Manager", "Remote-Germany", EN),
])
def test_teletravail_inaccessible_depuis_la_france(c, title, location, description):
    assert keep(job(title=title, location=location, remote=True, description=description), c)[0] is None


def test_permis_ue_ou_pays_d_embauche_accepte(c):
    d = EN + " Remote across Europe. You must be authorized to work in the EU."
    assert keep(job(location="Remote", remote=True, description=d), c)[0] is not None


def test_teletravail_etranger_coupe_dans_les_reglages(c):
    j = job(title="Growth Marketing Manager (Remote Europe)", location="Berlin", remote=True)
    assert keep(j, c, teletravail_etranger=False)[0] is None
    assert keep(job(location="France (Remote)", remote=True), c, teletravail_etranger=False)[0]["location"] == "Télétravail (France)"


def test_sur_site_a_l_etranger_et_revendeur_exclus(c):
    assert keep(job(location="London"), c)[0] is None
    assert keep(job(location="Amsterdam"), c)[0] is None
    assert keep(job(company="Jobgether"), c)[0] is None


def test_pagination_s_arrete_aux_offres_trop_anciennes(monkeypatch, c):
    pages = []

    def fake_get(url, params=None, **k):
        pages.append(params["page"])
        old = params["page"] >= 2
        data = [job(created_at=1 if old else 2_000_000_000, company=f"Co{params['page']}")]
        return httpx.Response(200, json={"data": data, "links": {"next": "x"}}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a, **k: None)
    out = list(sourcer.from_arbeitnow(c | {"sourcing": {"arbeitnow": {"actif": True, "jours": 3}}}))
    assert pages == [1, 2] and [o["company"] for o in out] == ["Co1", "Co2"]


def test_reglages_arbeitnow():
    from app import reglages
    f = {"himalayas_mots": "", "adzuna_mots": "", "jobicy_mots": "", "arbeitnow_form": "1", "arbeitnow_actif": "1"}
    ch = reglages._agregateurs_changes(f)
    assert ch[("sourcing", "arbeitnow", "actif")] is True
    assert ch.get(("sourcing", "arbeitnow", "teletravail_etranger"), False) is False


def test_villes_de_l_utilisateur_comptent_comme_france(c):
    """Un ami à Strasbourg : « Strasbourg » sans « France » dans le lieu reste un poste en France."""
    assert keep(job(location="Strasbourg"), c)[0] is None
    c2 = c | {"localisation": (c.get("localisation") or {}) | {"villes": ["Strasbourg"]}}
    assert keep(job(location="Strasbourg"), c2)[0]["location"] == "Strasbourg"
