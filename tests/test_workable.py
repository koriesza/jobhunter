"""Workable (apply.workable.com) : refus des cookies, passage vers /apply/, remplissage des champs
stables, questions/consentement laissés à l'utilisateur, bouton d'envoi distinct de « Import resume from »,
aucun réseau et aucun clic d'envoi (Chromium headless sur fixture locale)."""
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.agents.executor import (  # noqa: E402
    ApplicantData,
    WorkableAdapter,
    pick_adapter,
)

FIXTURE = (Path(__file__).resolve().parent / "fixtures" / "workable_like.html").as_uri()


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
        city="Paris",
        cv_path=cv,
        message="Bonjour, je candidate avec grand intérêt à ce poste.",
    )


class _EmptyLocator:
    def count(self) -> int:
        return 0

    def is_visible(self) -> bool:
        return False

    @property
    def first(self):
        return self

    def nth(self, _index: int):
        return self


class _FakePage:
    def __init__(self, url: str) -> None:
        self.url = url
        self.gotos: list[str] = []

    def goto(self, url: str, **_kwargs) -> None:
        self.gotos.append(url)
        self.url = url

    def locator(self, _selector: str) -> _EmptyLocator:
        return _EmptyLocator()

    def wait_for_selector(self, _selector: str, **_kwargs) -> None:
        raise TimeoutError("introuvable")


def test_pick_adapter_workable():
    for url, ats in (
        ("https://apply.workable.com/j/A330D28635/apply", None),
        ("https://apply.workable.com/acme/j/ABC/", None),
        ("https://careers.acme.fr/jobs/1", "workable"),
    ):
        adapter = pick_adapter(url, ats)
        assert isinstance(adapter, WorkableAdapter) and adapter.name == "workable"


def test_workable_open_form_fixture(browser, monkeypatch):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        assert page.locator("[role=dialog]").is_visible()
        goto_calls = []
        monkeypatch.setattr(type(page), "goto", lambda self, *a, **kw: goto_calls.append((a, kw)))
        adapter = WorkableAdapter()
        adapter.open_form(page)
        assert goto_calls == []
        assert page.locator("[role=dialog]").count() == 0
        assert page.evaluate("() => document.body.dataset.cookieChoice ?? null") == "cookie-consent-decline"
        assert page.evaluate("() => document.body.dataset.submitted ?? null") is None
    finally:
        page.close()


def test_workable_open_form_url_rule():
    adapter = WorkableAdapter()

    p1 = _FakePage("https://apply.workable.com/acme/j/ABC/")
    adapter.open_form(p1)
    assert p1.gotos == ["https://apply.workable.com/acme/j/ABC/apply/"]

    for url in (
        "https://apply.workable.com/j/ABC/apply",
        "https://apply.workable.com/j/ABC/apply/?utm=x",
    ):
        p = _FakePage(url)
        adapter.open_form(p)
        assert p.gotos == [], url


def test_workable_fill(browser, tmp_path):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = WorkableAdapter()
        adapter.open_form(page)
        data = _data(tmp_path)
        report = adapter.fill(page, data)

        assert page.locator("input[name=firstname]").input_value() == "Marie"
        assert page.locator("input[name=lastname]").input_value() == "Dupont"
        assert page.locator("input[name=email]").input_value() == "marie.dupont@example.org"
        assert page.locator("input[name=phone]").input_value() == "0612345678"
        assert page.locator("input[name=city]").input_value() == "Paris"
        assert page.locator("textarea[name=cover_letter]").input_value() == data.message
        assert page.locator("input[type=file][data-ui=resume]").evaluate(
            "el => el.files.length ? el.files[0].name : ''"
        ) == "cv.pdf"
        assert report.uploaded and "cv.pdf" in report.uploaded.values()
        assert {"first_name", "last_name", "email", "phone", "city", "message"} <= set(report.filled.values())

        assert page.locator("input[name=address]").input_value() == ""
        assert page.locator("textarea[name=QA_1]").input_value() == ""
        radios = page.locator("input[type=radio][name=QA_2]")
        assert radios.count() == 2
        assert not radios.nth(0).is_checked()
        assert not radios.nth(1).is_checked()
        assert not page.locator("input[name=gdpr]").is_checked()

        assert any("address" in item.lower() for item in report.left_for_you), report.left_for_you
        assert any("case à cocher" in item for item in report.left_for_you), report.left_for_you
        assert page.evaluate("() => document.body.dataset.submitted ?? null") is None
    finally:
        page.close()


def test_workable_submit_button(browser):
    page = browser.new_page()
    try:
        page.goto(FIXTURE)
        adapter = WorkableAdapter()
        adapter.open_form(page)
        btn = adapter.submit_button(page)
        assert btn is not None
        assert btn.get_attribute("data-ui") == "apply-button"
        assert "Submit application" in btn.inner_text()
        assert "Import resume" not in btn.inner_text()
        assert page.evaluate("() => document.body.dataset.submitted ?? null") is None
    finally:
        page.close()
