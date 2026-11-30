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
