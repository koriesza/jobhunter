import json

import pytest

from app.agents import alerts
from app.models import Offer

LD = {
    "@context": "https://schema.org",
    "@graph": [
        {"@type": "WebPage", "name": "x"},
        {"@type": "JobPosting", "title": "Chargé d'automatisation IA (H/F)",
         "hiringOrganization": {"@type": "Organization", "name": "Breizh Automation"},
         "jobLocation": {"@type": "Place", "address": {"addressLocality": "Rennes", "postalCode": "35000"}},
         "employmentType": "FULL_TIME",
         "baseSalary": {"@type": "MonetaryAmount", "currency": "EUR",
                        "value": {"@type": "QuantitativeValue", "minValue": 3000, "maxValue": 3500, "unitText": "MONTH"}},
         "description": "<p>Vous automatisez les process de nos clients TPE avec <b>Make</b>, n8n et des LLM.</p>"
                        "<ul><li>Conception de workflows</li><li>Intégration d'API</li></ul>"
                        "<p>Postulez sur https://jobs.lever.co/breizh/abc-123 ou écrivez à recrutement@breizh-auto.fr</p>"
                        + "<p>Détail du poste. </p>" * 20},
    ],
}
JOB_HTML = f'<html><head><script type="application/ld+json">{json.dumps(LD)}</script></head><body>…</body></html>'

ALERT_HTML = """
<p>Nouvelles offres pour « automatisation IA »</p>
<a href="https://www.linkedin.com/comm/jobs/view/3999888777/?trackingId=abc&refId=xyz">Chargé d'automatisation IA</a>
<a href="https://www.linkedin.com/comm/jobs/view/3999888777/?trk=2">Voir</a>
<a href="https://click.e.example.com/r?url=https%3A%2F%2Ffr.indeed.com%2Frc%2Fclk%3Fjk%3D0123456789abcdef%26from%3Dja">Consultant n8n</a>
<a href="https://www.welcometothejungle.com/fr/companies/acme/jobs/ai-automation-engineer_rennes?utm_source=alert">AI Automation Engineer</a>
<a href="https://candidat.francetravail.fr/offres/recherche/detail/193XKLM">Technicien automatisation</a>
<a href="https://www.linkedin.com/comm/psettings/email-unsubscribe?x=1">Se désabonner</a>
"""


def test_extraction_des_liens():
    links = {(l.source, l.external_id): l for l in alerts.extract_job_links(ALERT_HTML, resolve=False)}
    assert set(links) == {("linkedin", "3999888777"), ("indeed", "0123456789abcdef"),
                          ("wttj", "acme:ai-automation-engineer_rennes"), ("france_travail", "193XKLM")}
    assert links[("linkedin", "3999888777")].url == "https://www.linkedin.com/jobs/view/3999888777/"
    assert links[("linkedin", "3999888777")].anchor == "Chargé d'automatisation IA"   # le libellé le plus parlant gagne
    assert links[("indeed", "0123456789abcdef")].url == "https://fr.indeed.com/viewjob?jk=0123456789abcdef"


def test_fiche_jsonld():
    info = alerts.parse_job_page(JOB_HTML)
    assert info["title"] == "Chargé d'automatisation IA (H/F)"
    assert info["company"] == "Breizh Automation"
    assert info["location"] == "Rennes, 35000"
    assert (info["salary_min"], info["salary_max"]) == (36000, 42000)          # mensuel -> annuel
    assert "- Conception de workflows" in info["description"]


def test_cible_de_candidature():
    info = alerts.parse_job_page(JOB_HTML)
    url, ats, mail = alerts.detect_apply_target(info["description"])
    assert (url, ats, mail) == ("https://jobs.lever.co/breizh/abc-123", "lever", "recrutement@breizh-auto.fr")


def test_lecture_alertes_bout_en_bout(session, monkeypatch):
    monkeypatch.setattr(alerts.time, "sleep", lambda *_: None)
    fetched = []

    def fake_fetch(url, page):
        fetched.append(url)
        if "indeed" in url:
            raise RuntimeError("403 Cloudflare")             # page bloquée -> offre partielle
        return JOB_HTML.replace("Breizh Automation", f"Boite {len(fetched)}"), ""

    msgs = [("<m1@linkedin.com>", "LinkedIn <jobalerts-noreply@linkedin.com>", ALERT_HTML)]
    rep = alerts.run_alert_sourcing(session, messages=msgs, fetch=fake_fetch)
    assert rep.emails == 1 and rep.links == 4 and len(rep.created) == 4 and rep.partial == 1
    offers = {o.source: o for o in session.query(Offer).all()}
    assert offers["alerte_linkedin"].ats_type == "lever"                        # ATS repéré dans l'annonce
    assert offers["alerte_linkedin"].contact_email == "recrutement@breizh-auto.fr"
    assert "ANNONCE COMPLÈTE INACCESSIBLE" in offers["alerte_indeed"].description
    assert offers["alerte_indeed"].title == "Consultant n8n"                     # repli sur le libellé de l'alerte

    # Même email relu : ignoré ; aucune page rouverte
    n = len(fetched)
    rep2 = alerts.run_alert_sourcing(session, messages=msgs, fetch=fake_fetch)
    assert rep2.emails == 0 and rep2.created == [] and len(fetched) == n


def test_alertes_desactivees(session, monkeypatch):
    monkeypatch.setattr(alerts, "load_criteres", lambda: {"alertes_email": {"actif": False}})
    assert alerts.run_alert_sourcing(session, messages=[("x", "y", ALERT_HTML)]).emails == 0


# ───────────── Pages bloquées (Cloudflare) et infos tirées de l'email ─────────────

def test_contexte_email_indeed():
    from app.agents.alerts import extract_job_links, _info_from_context
    html = ('<a href="https://fr.indeed.com/rc/clk?jk=abc123def4567890">CRM Manager en CDD F/H</a>'
            '<p>Avanci</p><p>Cesson-Sévigné (35)</p><p>De 32 000 € à 40 000 € par an</p>'
            '<a href="https://fr.indeed.com/rc/clk?jk=fff123def4567890">Chef de projet SEO (H/F)</a><p>Dream me up</p>')
    links = {l.anchor: l for l in extract_job_links(html, resolve=False)}
    crm = links["CRM Manager en CDD F/H"]
    assert "Avanci" in crm.context and "Chef de projet SEO" not in crm.context
    assert _info_from_context(crm.context) == {"company": "Avanci", "location": "Cesson-Sévigné (35)"}


def test_page_anti_robot_detectee():
    from app.agents.alerts import is_blocked_page
    assert is_blocked_page("", "Requête bloquée. Vous avez été bloqué(e). Votre Ray ID pour cette requête : a6")
    assert is_blocked_page('<div id="cf-chl-widget"></div>', "")
    assert not is_blocked_page("<html>", "Nous recrutons un responsable marketing digital. " * 80)


def test_contexte_avec_espaces_insecables():
    from app.agents.alerts import extract_job_links, _info_from_context
    html = ('<h2> <a href="https://fr.indeed.com/rc/clk?jk=abc123def4567890">CRM Manager en CDD&nbsp;F/H</a></h2>'
            '<p> Avanci­</p><p> Cesson-Sévigné&nbsp;(35)</p><p> De 32 000 €</p>')
    link = extract_job_links(html, resolve=False)[0]
    assert _info_from_context(link.context) == {"company": "Avanci", "location": "Cesson-Sévigné (35)"}


def test_contexte_intitule_coupe_dans_le_html():
    from app.agents.alerts import extract_job_links, _info_from_context
    html = ('<h2>\r\n <a href="https://fr.indeed.com/rc/clk?jk=abc123def4567890" style="color:#2d2d2d">CRM Manager en\r\n CDD F/H</a>\r\n</h2>\r\n'
            '<p style="margin:0">\r\nAvanci</p><p>Cesson-Sévigné (35)</p>')
    link = extract_job_links(html, resolve=False)[0]
    assert link.anchor == "CRM Manager en CDD F/H"
    assert _info_from_context(link.context) == {"company": "Avanci", "location": "Cesson-Sévigné (35)"}


def test_lien_mal_forme_ne_bloque_pas_la_collecte():
    """Python 3.13 refuse « http://[… » (Invalid IPv6 URL) : une adresse cassée dans une page est ignorée."""
    from app.agents.alerts import detect_apply_target, extract_job_links
    assert detect_apply_target("Postuler : http://[cassé/x puis https://jobs.lever.co/kerlab/1 ou rh@kerlab.fr",
                               '<a href="http://[oops">x</a>') == ("https://jobs.lever.co/kerlab/1", "lever", "rh@kerlab.fr")
    assert extract_job_links('<a href="http://click.[x/abc">Growth Manager chez Kerlab</a>', resolve=False) == []


# ───────────── Pages France Travail : annonce dans un composant web (shadow DOM) ─────────────

OFFRE_FT = ("Offre n° 217CXMC\nCHARGE DE WEBMARKETING RENNES (H/F)\n"
            + "Vous concevez les campagnes d'e-mailing, animez les sites internet et suivez les indicateurs. " * 6
            + "\nCritères de l’offre\nLieu de travail 35 - RENNES\nContrat CDD - 3 Mois - Contrat travail\n"
              "L'employeur\nASKORIA\nSecteur d'activité Formation")
AUTOUR_FT = ("Aide\nPostuler à l'offre CHARGE DE WEBMARKETING RENNES (H/F)\nAjouter cette offre à ma sélection\n"
             "D'autres offres peuvent vous intéresser :\n" + "Chargé de communication (F/H) RANDSTAD 35 - RENNES CDI\n" * 30
             + "Découvrez d'autres services web\nRéussir son CV et sa lettre de motivation")


def test_annonce_dans_un_composant_web_est_lue(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(alerts.urls, "exiger_externe", lambda u: u)      # page de test locale (file://)
    html = tmp_path / "ft.html"
    html.write_text(
        "<html><body><main><pre>" + AUTOUR_FT.split("D'autres")[0] + "</pre><descriptif-offre></descriptif-offre>"
        "<pre>D'autres" + AUTOUR_FT.split("D'autres", 1)[1] + "</pre></main><script>"
        "const r = document.querySelector('descriptif-offre').attachShadow({mode: 'open'});"
        f"r.innerHTML = '<style>p{{color:red}}</style><div style=\"white-space:pre-line\">' + {json.dumps(OFFRE_FT)} + '</div>';"
        "</script></body></html>", encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            _, text = alerts.fetch_job_page(html.as_uri(), b.new_page())
        finally:
            b.close()
    assert text.startswith("Offre n° 217CXMC") and "color:red" not in text
    info = alerts.parse_job_page("<html></html>", text)
    assert "e-mailing" in info["description"] and "RANDSTAD" not in info["description"]   # offres voisines coupées
    assert (info["company"], info["location"], info["contract_type"]) == (
        "ASKORIA", "35 - RENNES", "CDD - 3 Mois - Contrat travail")


def test_page_sans_l_annonce_marquee_partielle(session, monkeypatch):
    """Annonce non lue : il ne reste que les boutons de la page -> offre partielle, pas notée sur les offres voisines."""
    monkeypatch.setattr(alerts.time, "sleep", lambda *_: None)
    msgs = [("<m2@ft>", "France Travail <offres@francetravail.fr>",
             '<a href="https://candidat.francetravail.fr/offres/recherche/detail/217CXMC">CHARGE DE WEBMARKETING</a>'
             "<p>ASKORIA</p><p>Rennes (35)</p>")]
    rep = alerts.run_alert_sourcing(session, messages=msgs, fetch=lambda url, page: ("<html></html>", AUTOUR_FT))
    assert rep.partial == 1
    o = session.query(Offer).one()
    assert "ANNONCE COMPLÈTE INACCESSIBLE" in o.description and "RANDSTAD" not in o.description


def test_offres_mal_lues_relues_et_renotees(session):
    from app.models import OfferStatus, Score
    def offre(ext, status, rejet=None, url="https://candidat.francetravail.fr/offres/recherche/detail/X"):
        o = Offer(source="alerte_france_travail", external_id=ext, url=url, title="CHARGE DE WEBMARKETING",
                  company="Entreprise non précisée", description=AUTOUR_FT, content_hash=ext)
        session.add(o)
        session.flush()
        if status != OfferStatus.SCRAPED:
            o.score = Score(total=40, breakdown={}, ats_keywords=[], red_flags=[], model="m")
            o.set_status(OfferStatus.SCORED, "score 40")
            o.set_status(OfferStatus.REJECTED, rejet)
        return o
    attente = offre("a", OfferStatus.SCRAPED)
    auto = offre("b", OfferStatus.REJECTED, "score 40 < seuil 70")
    a_la_main = offre("c", OfferStatus.REJECTED, "rejetée par toi")
    disparue = offre("d", OfferStatus.SCRAPED, url="https://candidat.francetravail.fr/offres/recherche/detail/GONE")
    close = offre("e", OfferStatus.REJECTED, "score 40 < seuil 70",
                  url="https://candidat.francetravail.fr/offres/recherche/detail/CLOSED")
    session.commit()

    def fetch(url, page):
        if url.endswith("GONE"):
            raise RuntimeError("404")
        if url.endswith("CLOSED"):
            return "<html></html>", ("Aide\nL'offre de CHARGE DE WEBMARKETING n°X n'est plus en ligne (offre clôturée). "
                                     + "Si vous le souhaitez vous pouvez effectuer une nouvelle recherche. " * 5)
        return "<html></html>", OFFRE_FT + "\n\n" + AUTOUR_FT

    ids = alerts.repair_noisy_offers(session, fetch=fetch)
    assert sorted(ids) == sorted([attente.id, auto.id, disparue.id])
    assert auto.status == OfferStatus.SCRAPED and auto.score is None          # repart en notation
    assert "e-mailing" in auto.description and auto.company == "ASKORIA" and auto.location == "35 - RENNES"
    assert a_la_main.status == OfferStatus.REJECTED and a_la_main.description == AUTOUR_FT   # ton choix prime
    assert disparue.description.startswith("[ANNONCE COMPLÈTE INACCESSIBLE")              # plus de boucle d'échecs
    assert close.status == OfferStatus.REJECTED and close.score is None and close.id not in ids   # plus en ligne
    assert close.history[-1].note == "offre plus en ligne (clôturée)"
    assert alerts.repair_noisy_offers(session, fetch=fetch) == []                          # une seule fois
