import logging
import re
from pathlib import Path

from pypdf import PdfReader

from app.ats import extract_pdf_text
from app.pdf import render
from app.pdf.render import CV_NIVEAUX, _write_pdf, render_cv_html, render_cv_pdf
from app.profile import get_profile
from app.schemas import CoverLetter, CVBullet, CVExperience, TailoredCV
from tests.test_writer import GOOD_CV, GOOD_LETTER


def _nb_pages(pdf_path: Path) -> int:
    return len(PdfReader(str(pdf_path)).pages)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _cv_avec_puces(n_extra: int) -> TailoredCV:
    base = TailoredCV.model_validate(GOOD_CV)
    exps = [(exp, list(exp.bullets)) for exp in base.experiences]
    for i in range(n_extra):
        exp, bullets = exps[i % len(exps)]
        bullets.append(
            CVBullet(
                texte=(
                    f"Puce supplementaire {i + 1:02d} : pilotage de campagnes acquisition B2B "
                    f"et suivi des conversions sur plusieurs trimestres."
                ),
                source_ids=list(exp.bullets[0].source_ids),
            )
        )
    new_exps = [
        CVExperience.model_construct(
            experience_id=exp.experience_id,
            bullets=bullets,
            contexte=exp.contexte,
            poste=exp.poste,
        )
        for exp, bullets in exps
    ]
    return TailoredCV.model_construct(
        titre_cv=base.titre_cv,
        accroche=base.accroche,
        experiences=new_exps,
        competences_mises_en_avant=list(base.competences_mises_en_avant),
        mots_cles_injectes=list(base.mots_cles_injectes),
        formations=list(base.formations),
    )


def test_cv_court_reste_au_niveau_0(tmp_path, monkeypatch):
    from playwright.sync_api import Page

    profile = get_profile()
    cv = TailoredCV.model_validate(GOOD_CV)
    out = tmp_path / "cv_court.pdf"

    htmls: list[str] = []
    orig_set_content = Page.set_content

    def spy_set_content(self, *args, **kwargs):
        htmls.append(args[0] if args else kwargs["html"])
        return orig_set_content(self, *args, **kwargs)

    monkeypatch.setattr(Page, "set_content", spy_set_content)

    render_cv_pdf(profile, cv, out)

    assert out.exists()
    assert _nb_pages(out) == 1
    assert len(htmls) == 1
    assert "margin: 14mm 16mm 14mm 16mm" in htmls[0]
    assert all(css not in htmls[0] for css in CV_NIVEAUX[1:])


def test_cv_debordement_leger_tient_sur_une_page_sans_couper_de_texte(tmp_path):
    profile = get_profile()

    def pages_niveau_0(n_extra: int) -> tuple[TailoredCV, int]:
        cv = _cv_avec_puces(n_extra)
        out_n0 = tmp_path / f"n0_{n_extra}.pdf"
        _write_pdf(render_cv_html(profile, cv), out_n0)
        return cv, _nb_pages(out_n0)

    lo, hi = 0, 20
    cv_hi, p_hi = pages_niveau_0(hi)
    while p_hi < 2 and hi < 160:
        lo = hi
        hi *= 2
        cv_hi, p_hi = pages_niveau_0(hi)
    assert p_hi >= 2

    while lo + 1 < hi:
        mid = (lo + hi) // 2
        cv_mid, p_mid = pages_niveau_0(mid)
        if p_mid >= 2:
            hi, cv_hi, p_hi = mid, cv_mid, p_mid
        else:
            lo = mid

    assert p_hi == 2

    out = tmp_path / "cv_resserre.pdf"
    render_cv_pdf(profile, cv_hi, out)

    assert _nb_pages(out) == 1
    texte = _compact(extract_pdf_text(out))
    for exp in cv_hi.experiences:
        for bullet in exp.bullets:
            assert _compact(bullet.texte) in texte


def test_cv_beaucoup_trop_long_garde_mise_en_page_normale(tmp_path, caplog):
    profile = get_profile()
    cv = _cv_avec_puces(80)

    out_n0 = tmp_path / "cv_long_n0.pdf"
    _write_pdf(render_cv_html(profile, cv), out_n0)
    pages_n0 = _nb_pages(out_n0)
    assert pages_n0 > 1

    out = tmp_path / "cv_long.pdf"
    with caplog.at_level(logging.INFO, logger="app.pdf.render"):
        render_cv_pdf(profile, cv, out)

    assert _nb_pages(out) == pages_n0
    assert any(r.levelno == logging.INFO for r in caplog.records)


def test_lettre_sans_niveaux_supplementaires(tmp_path, offer, monkeypatch):
    appels: list[tuple[str, Path, tuple[str, ...]]] = []

    def fake_write_pdf(html: str, out: Path, niveaux: tuple[str, ...] = ("",)) -> Path:
        appels.append((html, out, niveaux))
        return out

    monkeypatch.setattr(render, "_write_pdf", fake_write_pdf)
    profile = get_profile()
    letter = CoverLetter.model_validate(GOOD_LETTER)
    out = tmp_path / "lettre.pdf"

    res = render.render_letter_pdf(profile, letter, offer, out)

    assert res == out
    assert len(appels) == 1
    assert appels[0][1] == out
    assert appels[0][2] == ("",)


def test_cv_design_sans_niveaux_supplementaires(tmp_path, monkeypatch):
    appels: list[tuple[str, Path, tuple[str, ...]]] = []

    def fake_write_pdf(html: str, out: Path, niveaux: tuple[str, ...] = ("",)) -> Path:
        appels.append((html, out, niveaux))
        return out

    monkeypatch.setattr(render, "_write_pdf", fake_write_pdf)
    profile = get_profile()
    cv = TailoredCV.model_validate(GOOD_CV)
    out = tmp_path / "cv_design.pdf"

    res = render.render_cv_design_pdf(profile, cv, out)

    assert res == out
    assert len(appels) == 1
    assert appels[0][1] == out
    assert appels[0][2] == ("",)
