"""Boutons tiers (« Postuler via Indeed », « Apply with LinkedIn ») : open_form ne clique jamais dessus,
submit_button ne les retient jamais comme bouton d'envoi (Chromium headless sur fixture locale, aucun réseau)."""
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents.executor import GenericAdapter, THIRD_PARTY_APPLY_RE  # noqa: E402

FIXTURE = (Path(__file__).resolve().parent / "fixtures" / "indeed_button_form.html").as_uri()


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


def test_open_form_ne_clique_jamais_un_bouton_tiers(browser):
    page = browser.new_page()
    page.goto(FIXTURE)
    GenericAdapter().open_form(page)
    assert page.locator("#f").is_visible()                                    # le vrai formulaire est ouvert
    assert page.evaluate("() => document.body.dataset.indeed ?? null") is None
    assert page.evaluate("() => document.body.dataset.linkedin ?? null") is None
    assert page.evaluate("() => document.body.dataset.sent ?? null") is None  # rien n'a été envoyé
    page.close()


def test_submit_button_renvoie_le_vrai_bouton(browser):
    page = browser.new_page()
    page.goto(FIXTURE)
    adapter = GenericAdapter()
    adapter.open_form(page)
    btn = adapter.submit_button(page)
    assert btn is not None
    assert btn.evaluate("el => el.id") == "envoyer"                           # pas #indeed2
    page.close()


def test_submit_button_none_si_seul_un_bouton_tiers(browser):
    page = browser.new_page()
    page.goto(FIXTURE)
    adapter = GenericAdapter()
    adapter.open_form(page)
    page.evaluate("() => document.getElementById('envoyer').remove()")
    assert adapter.submit_button(page) is None                                # « bouton d'envoi introuvable »
    page.close()


def test_third_party_apply_re():
    for txt in ("Postuler via Indeed", "Apply with LinkedIn", "Postuler avec mon profil Indeed"):
        assert THIRD_PARTY_APPLY_RE.search(txt), txt
    for txt in ("Postuler", "Envoyer ma candidature", "Apply now"):
        assert not THIRD_PARTY_APPLY_RE.search(txt), txt
