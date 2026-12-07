"""Mode « captcha seulement » : tout est rempli, seul le CAPTCHA bloque — dès qu'il est validé,
JobHunter clique « Envoyer » tout seul (Chromium headless sur la fixture locale, aucun appel réseau)."""
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

import app.agents.executor as ex  # noqa: E402
from app.agents.executor import ApplicantData, GenericAdapter  # noqa: E402

FIXTURE = (Path(__file__).resolve().parent / "fixtures" / "captcha_form.html").as_uri()

# Le CAPTCHA est « résolu » par l'humain ~1 s après : on écrit le jeton côté page (l'API sync de Playwright
# interdit un threading.Timer qui ferait un page.evaluate depuis un autre thread)
JETON_APRES_1S_JS = """() => setTimeout(() => {
  document.querySelector('textarea[name="g-recaptcha-response"]').value = 'x'.repeat(40);
}, 1000)"""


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


def _page_remplie(browser, email: str = "marie.dupont@example.org"):
    """Fixture chargée et remplie par l'adaptateur générique ; renvoie (page, adapter, bouton d'envoi)."""
    page = browser.new_page()
    page.goto(FIXTURE)
    adapter = GenericAdapter()
    adapter.fill(page, ApplicantData(first_name="Marie", last_name="Dupont", email=email))
    return page, adapter, adapter.submit_button(page)


def test_captcha_solved_js(browser):
    page = browser.new_page()
    page.goto(FIXTURE)
    assert page.evaluate(ex.CAPTCHA_SOLVED_JS) is False          # jeton absent au chargement
    page.evaluate("""() => {
      document.querySelector('textarea[name="g-recaptcha-response"]').value = 'x'.repeat(40);
    }""")
    assert page.evaluate(ex.CAPTCHA_SOLVED_JS) is True           # jeton écrit : CAPTCHA validé
    page.close()


def test_hors_captcha():
    assert ex._hors_captcha(["g-recaptcha-response", "Email"]) == ["Email"]
    assert ex._hors_captcha(["h-captcha-response", "CAPTCHA requis", "Nom"]) == ["Nom"]
    assert ex._hors_captcha([]) == []


def test_captcha_resolu_envoi_automatique(browser):
    page, adapter, btn = _page_remplie(browser)
    page.evaluate(JETON_APRES_1S_JS)
    submitted: dict = {}
    outcome = ex._wait_for_decision(page, btn, submitted, "dashboard", lambda: None, 10, None, adapter,
                                   captcha_only=True)
    assert outcome == "submitted"
    assert page.locator("p", has_text="Merci, candidature reçue").count() == 1   # le vrai submit a eu lieu
    assert "CAPTCHA validé : envoi en cours…" in page.locator("#__jobhunter_banner").inner_text()
    page.close()


def test_captcha_resolu_mais_champ_manquant(browser):
    page, adapter, btn = _page_remplie(browser, email="")        # email requis laissé vide
    page.evaluate(JETON_APRES_1S_JS)
    blocked: list[list[str]] = []
    outcome = ex._wait_for_decision(page, btn, {}, "dashboard", lambda: None, 10, blocked.append, adapter,
                                   captcha_only=True)
    assert outcome == "timeout"                                   # jamais d'envoi sur formulaire incomplet
    assert blocked == [["Email"]]                                 # on_blocked appelé une seule fois
    assert "CAPTCHA validé, mais complète d'abord : Email" in page.locator("#__jobhunter_banner").inner_text()
    assert page.locator("p", has_text="Merci, candidature reçue").count() == 0
    page.close()


def test_sans_captcha_only_pas_d_envoi_automatique(browser):
    page, adapter, btn = _page_remplie(browser)
    page.evaluate(JETON_APRES_1S_JS)
    outcome = ex._wait_for_decision(page, btn, {}, "dashboard", lambda: None, 4, None, adapter,
                                   captcha_only=False)
    assert outcome == "timeout"                                   # jeton rempli, mais mode classique : rien ne part
    assert page.locator("p", has_text="Merci, candidature reçue").count() == 0
    page.close()
