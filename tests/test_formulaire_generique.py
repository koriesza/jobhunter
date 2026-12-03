"""Remplisseur générique : open_form ouvre le formulaire caché derrière « Postuler » (sans jamais cliquer
« Se connecter » ni « Envoyer »), fill ignore les champs cachés et _put échoue vite — le tout en Chromium
headless sur des fixtures locales, aucun appel réseau."""
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents.executor import (  # noqa: E402
    ApplicantData, FillReport, GenericAdapter,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PMEJOB_LIKE = (FIXTURES / "pmejob_like.html").as_uri()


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
        first_name="Marie", last_name="Dupont", email="marie.dupont@example.org",
        phone="0612345678", cv_path=cv, message="Bonjour, je suis très motivée par ce poste.",
    )


def test_ouvre_le_formulaire_sans_compte(browser, tmp_path):
    page = browser.new_page()
    page.goto(PMEJOB_LIKE)
    adapter = GenericAdapter()
    adapter.open_form(page)
    report = adapter.fill(page, _data(tmp_path))

    assert page.locator("#prenom").input_value() == "Marie"
    assert page.locator("#nom").input_value() == "Dupont"
    assert page.locator("#email").input_value() == "marie.dupont@example.org"
    assert page.locator("#tel").input_value() == "0612345678"
    assert page.locator("#message").input_value().startswith("Bonjour")
    assert page.locator("#cv").evaluate("el => el.files.length ? el.files[0].name : ''") == "cv.pdf"
    assert "cv.pdf" in report.uploaded.values()
    # jamais de clic sur « Se connecter » ni sur « Envoyer »
    assert page.evaluate("() => document.body.dataset.login ?? null") is None
    assert page.evaluate("() => document.body.dataset.sent ?? null") is None
    # le bandeau cookies a été refusé (caché)
    assert page.locator("#cookie-banner").is_hidden()
    # le champ caché d'alerte emploi n'a pas été touché
    assert page.locator("#amLEmail").input_value() == ""
    page.close()


def test_champ_cache_ignore(browser, tmp_path):
    page = browser.new_page()
    page.set_content("""<html><body>
      <input type="email" id="amLEmail" style="display:none">
      <label for="mail">Email</label><input type="email" id="mail" name="email">
    </body></html>""")
    data = _data(tmp_path)
    start = time.monotonic()
    GenericAdapter().fill(page, data)
    elapsed = time.monotonic() - start
    assert page.locator("#mail").input_value() == "marie.dupont@example.org"
    assert page.locator("#amLEmail").input_value() == ""   # le champ caché est ignoré, pas de timeout de 30 s
    assert elapsed < 10
    page.close()


def test_put_echoue_vite(browser, tmp_path):
    page = browser.new_page()
    page.set_content("""<html><body>
      <label for="prenom">Prénom</label><input type="text" id="prenom" name="prenom" disabled>
    </body></html>""")
    el = page.locator("#prenom")
    start = time.monotonic()
    ok = GenericAdapter._put(el, "first_name", _data(tmp_path), FillReport(), "Prénom")
    elapsed = time.monotonic() - start
    assert ok is False
    assert elapsed < 5
    assert el.evaluate("el => el.dataset.jh ?? null") is None   # pas marqué « fait » en cas d'échec
    page.close()


@pytest.mark.parametrize("champs", [
    '<input id="n" placeholder="Nom"><input id="e" type="email"><input id="t" type="tel">',   # 3 champs, sans CV
    '<input id="n" placeholder="Nom"><input id="e" type="email">',                           # 2 champs dans un <form>
])
def test_jamais_le_bouton_postuler_d_un_formulaire(browser, champs):
    """Sur un formulaire déjà affiché, « Postuler » est le bouton d'envoi : open_form ne doit jamais le cliquer."""
    page = browser.new_page()
    page.set_content(f'<form onsubmit="document.body.dataset.sent = 1; return false">{champs}'
                     '<button>Postuler</button></form>')
    GenericAdapter().open_form(page)
    assert page.evaluate("() => document.body.dataset.sent ?? null") is None
