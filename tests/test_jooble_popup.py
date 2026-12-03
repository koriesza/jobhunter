"""Pop-up d'abonnement Jooble : on la passe, puis on atteint le formulaire du site employeur
et on le remplit (Chromium headless, fixtures locales, aucun appel réseau)."""
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents.executor import ApplicantData, JoobleAdapter, pick_adapter, skip_jooble_popup  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
JOOBLE_LIKE = (FIXTURES / "jooble_like.html").as_uri()
EMPLOYER_FORM = (FIXTURES / "jooble_employer_form.html").as_uri()


@pytest.fixture
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


def test_pick_adapter_jooble():
    assert pick_adapter("https://fr.jooble.org/desc/-123?x=1").name == "jooble"
    assert pick_adapter("https://fr.jooble.org/away/-123").name == "jooble"


@pytest.mark.parametrize("libelle", [
    "Passer pour l'instant",
    "Passer pour le moment",
    "Continuer sans abonnement",
])
def test_skip_popup_libelles(browser, libelle):
    page = browser.new_page()
    page.goto(f"{JOOBLE_LIKE}?skip={quote(libelle)}")
    assert skip_jooble_popup(page) is True
    assert page.get_by_text("Nos abonnés sont embauchés").count() == 0
    page.close()


def test_skip_popup_absente(browser):
    page = browser.new_page()
    page.goto(EMPLOYER_FORM)
    assert skip_jooble_popup(page, timeout_ms=600) is False
    page.close()


def test_open_form_va_chez_employeur(browser):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(JOOBLE_LIKE)
    JoobleAdapter().open_form(page)
    assert page.url.endswith("jooble_employer_form.html")
    assert len(ctx.pages) == 1   # navigation dans le même onglet, pas de nouvel onglet
    JoobleAdapter().fill(page, ApplicantData(first_name="Camille", last_name="Exemple", email="camille@example.org"))
    assert page.locator("#first_name").input_value() == "Camille"
    assert page.locator("#last_name").input_value() == "Exemple"
    assert page.locator("#email").input_value() == "camille@example.org"
    ctx.close()
