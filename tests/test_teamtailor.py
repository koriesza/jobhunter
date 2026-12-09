"""Teamtailor et formulaires précédés d'un autre formulaire (connexion, newsletter, recherche…) :
submit_button ne prend jamais « Connexion » pour le bouton d'envoi, TeamtailorAdapter remplit
les champs dédiés, aucun réseau et aucun clic d'envoi (Chromium headless sur fixture locale)."""
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents.executor import (  # noqa: E402
    ApplicantData,
    GenericAdapter,
    OTHER_FORM_RE,
    TeamtailorAdapter,
    pick_adapter,
)

FIXTURE = (Path(__file__).resolve().parent / "fixtures" / "teamtailor_like.html").as_uri()


@pytest.fixture
def browser():
    try:
        pw = sync_playwright().start()
        b = pw.chromium.launch(headless=True)
    except Exception as e:  # Chromium non installé : on saute proprement
        pytest.skip(f"Chromium indisponible : {e}")
    yield b
    b.close()
    pw.stop()


def _data(tmp_path: Path) -> ApplicantData:
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
    return ApplicantData(
        first_name="Marie",
        last_name="Dupont",
        email="marie.dupont@example.org",
        phone="0612345678",
        cv_path=cv,
    )


def test_pick_adapter_teamtailor():
    a1 = pick_adapter("https://dotworld.teamtailor.com/jobs/1")
    a2 = pick_adapter("https://careers.acme.fr/jobs/1", "teamtailor")
    assert isinstance(a1, TeamtailorAdapter) and a1.name == "teamtailor"
    assert isinstance(a2, TeamtailorAdapter) and a2.name == "teamtailor"


def test_teamtailor_open_form_et_submit_button(browser):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = TeamtailorAdapter()
        adapter.open_form(page)
        assert page.locator("#job-application-form").is_visible()
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "envoyer"                  # pas #connexion
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_generic_submit_button_apres_fill(browser, tmp_path):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = GenericAdapter()
        adapter.open_form(page)
        adapter.fill(page, _data(tmp_path))
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "envoyer"                  # règle 1 : formulaire avec data-jh="1"
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_generic_submit_button_sans_fill(browser):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = GenericAdapter()
        adapter.open_form(page)
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "envoyer"                  # règle 2 : auto_join écarté
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_generic_submit_button_none_si_seulement_connexion(browser):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        page.evaluate("""() => {
          document.getElementById('postuler').remove();
          document.getElementById('job-application-form').remove();
        }""")
        assert GenericAdapter().submit_button(page) is None
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_teamtailor_fill(browser, tmp_path):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = TeamtailorAdapter()
        adapter.open_form(page)
        report = adapter.fill(page, _data(tmp_path))
        assert page.locator("#candidate_first_name").input_value() == "Marie"
        assert page.locator("#candidate_last_name").input_value() == "Dupont"
        assert page.locator("#candidate_email").input_value() == "marie.dupont@example.org"
        assert page.locator("#candidate_phone").input_value() == "0612345678"
        assert page.locator("#candidate_resume_remote_url").evaluate(
            "el => el.files.length ? el.files[0].name : ''"
        ) == "cv.pdf"
        assert {"first_name", "last_name", "email", "phone"} <= set(report.filled.values())
        assert "cv.pdf" in report.uploaded.values()
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_generic_priorite_formulaire_rempli(browser, tmp_path):
    """Entre deux formulaires neutres, submit_button choisit celui rempli par JobHunter (data-jh="1")."""
    page = browser.new_page()
    try:
        page.set_content("""<!DOCTYPE html><html lang="fr"><body>
          <form id="autre" action="/contact" onsubmit="document.body.dataset.sent='autre'; return false;">
            <button type="submit" id="btn-autre">Envoyer</button>
          </form>
          <form id="candidature" action="/apply" onsubmit="document.body.dataset.sent='candidature'; return false;">
            <label for="prenom">Prénom</label><input id="prenom" name="prenom" type="text">
            <label for="email">Email</label><input id="email" name="email" type="email">
            <input type="submit" id="btn-candidature" value="Envoyer ma candidature">
          </form>
        </body></html>""")
        adapter = GenericAdapter()
        adapter.fill(page, _data(tmp_path))
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "btn-candidature"
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_other_form_re():
    for val in ("/fr/auto_join", "/login", "/signin", "connexion-form", "newsletter", "search-box", "job-alert"):
        assert OTHER_FORM_RE.search(val), val
    for val in ("/applications", "job-application-form", "/apply", "candidature"):
        assert not OTHER_FORM_RE.search(val), val


def test_generic_submit_button_research_action_apres_fill(browser, tmp_path):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        page.evaluate(
            "() => document.getElementById('job-application-form')"
            ".setAttribute('action', '/jobs/42-research-engineer/applications')"
        )
        adapter = GenericAdapter()
        adapter.open_form(page)
        adapter.fill(page, _data(tmp_path))
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "envoyer"                  # règle 1 : formulaire rempli prioritaire
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_generic_submit_button_research_action_sans_fill(browser):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        page.evaluate(
            "() => document.getElementById('job-application-form')"
            ".setAttribute('action', '/jobs/42-research-engineer/applications')"
        )
        adapter = GenericAdapter()
        adapter.open_form(page)
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.evaluate("el => el.id") == "envoyer"                  # règle 2 : « research » non écarté
        assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    finally:
        page.close()


def test_other_form_re_search_vs_research():
    for val in ("/fr/auto_join", "/search", "/recherche"):
        assert OTHER_FORM_RE.search(val), val
    assert not OTHER_FORM_RE.search("/research-engineer/applications")
