"""Rendu PDF (WeasyPrint + Jinja2).

Mise en page volontairement ATS-friendly : une colonne, vrai texte sélectionnable,
titres de sections standards, pas de tableau de mise en page, pas d'image de texte.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.schemas import CoverLetter, MasterProfile, TailoredCV

TEMPLATES = Path(__file__).resolve().parent / "templates"
MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
MOIS_LONGS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
              "septembre", "octobre", "novembre", "décembre"]

env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))


def fmt_month(s: str | None) -> str:
    if not s:
        return "aujourd’hui"
    try:
        y, m = s.split("-")[:2]
        return f"{MOIS[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return s


env.filters["mois"] = fmt_month


def _write_pdf(html: str, out: Path) -> Path:
    from weasyprint import HTML  # import tardif : le reste du projet tourne sans libs natives

    out.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=html, base_url=str(TEMPLATES)).write_pdf(out)
    return out


def build_cv_context(profile: MasterProfile, cv: TailoredCV) -> dict:
    experiences = [
        {"exp": profile.experience(item.experience_id), "bullets": [b.texte for b in item.bullets]}
        for item in cv.experiences
    ]
    return {"p": profile, "cv": cv, "experiences": experiences}


def render_cv_html(profile: MasterProfile, cv: TailoredCV) -> str:
    return env.get_template("cv.html.j2").render(**build_cv_context(profile, cv))


def render_cv_pdf(profile: MasterProfile, cv: TailoredCV, out: Path) -> Path:
    return _write_pdf(render_cv_html(profile, cv), out)


def render_letter_html(profile: MasterProfile, letter: CoverLetter, offer) -> str:
    today = date.today()
    return env.get_template("lettre.html.j2").render(
        p=profile, l=letter, offer=offer,
        date_fr=f"{today.day} {MOIS_LONGS[today.month - 1]} {today.year}",
    )


def render_letter_pdf(profile: MasterProfile, letter: CoverLetter, offer, out: Path) -> Path:
    return _write_pdf(render_letter_html(profile, letter, offer), out)
