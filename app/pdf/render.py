"""Rendu PDF (Jinja2 + Chromium).

Mise en page volontairement ATS-friendly : une colonne, vrai texte sélectionnable,
titres de sections standards, pas de tableau de mise en page, pas d'image de texte.

Version « design » (cv_design.html.j2) : deux colonnes, photo facultative, pour un email lu par une personne
(candidatures spontanées). Même contenu, toujours du vrai texte ; jamais envoyée à un ATS.
"""
from __future__ import annotations

import io
import logging
import threading
from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.schemas import CoverLetter, MasterProfile, TailoredCV

log = logging.getLogger(__name__)

TEMPLATES = Path(__file__).resolve().parent / "templates"
MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."]
MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]
LABELS = {
    "fr": {"experience": "Expérience professionnelle", "skills": "Compétences", "education": "Formation",
           "languages": "Langues & certifications", "subject": "Objet :", "now": "aujourd’hui",
           "age": "{} ans", "permis": "Permis B", "interests": "Centres d’intérêt", "contact": "Contact"},
    "en": {"experience": "Professional experience", "skills": "Skills", "education": "Education",
           "languages": "Languages & certifications", "subject": "Subject:", "now": "present",
           "age": "{} years old", "permis": "Driving licence", "interests": "Interests", "contact": "Contact"},
}
MOIS_LONGS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
              "septembre", "octobre", "novembre", "décembre"]

env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))


def fmt_month(s: str | None, lang: str = "fr") -> str:
    if not s:
        return LABELS.get(lang, LABELS["fr"])["now"]
    try:
        y, m = s.split("-")[:2]
        return f"{(MONTHS if lang == 'en' else MOIS)[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return s


env.filters["mois"] = fmt_month

from app.ats import language_level_label, language_name  # noqa: E402

env.filters["langue"] = language_name
env.filters["niveau_langue"] = language_level_label


def _inline_css(html: str) -> str:
    """La feuille de style est intégrée au HTML : Chromium n'a aucun fichier à aller chercher."""
    css = (TEMPLATES / "base.css").read_text(encoding="utf-8")
    return html.replace('<link rel="stylesheet" href="base.css">', f"<style>{css}</style>")


def _css_serre(mv, mh, fs, lh, sec, h1, h2t, h2b, exp) -> str:
    return (
        f"@page {{ margin: {mv}mm {mh}mm; }}\n"
        f"html {{ font-size: {fs}pt; line-height: {lh}; }}\n"
        f"h1 {{ font-size: {h1}pt; }} .headline {{ font-size: {fs + 1}pt; margin: 1px 0 3px; }}\n"
        f".contact, .exp-dates, .exp-context {{ font-size: {sec}pt; }}\n"
        f"h2 {{ font-size: 9pt; margin: {h2t}px 0 {h2b}px; padding-bottom: 1px; }}\n"
        f".summary {{ margin-top: 4px; }} .exp {{ margin-bottom: {exp}px; }} ul {{ margin-top: 1px; }} li {{ margin: 0.5px 0; }} .line {{ margin: 1px 0; }}"
    )


# Niveau 0 = mise en page normale ; jamais sous 9 pt pour le texte courant.
CV_NIVEAUX: tuple[str, ...] = (
    "",
    _css_serre(11, 14, 10, 1.3, 9, 19, 9, 4, 5),
    _css_serre(10, 13, 9.5, 1.26, 8.7, 18, 8, 3, 4),
    _css_serre(9, 12, 9, 1.22, 8.5, 17, 7, 3, 3),
)

_RENDUS = threading.Semaphore(3)


def _write_pdf(html: str, out: Path, niveaux: tuple[str, ...] = ("",)) -> Path:
    """PDF rendu par Chromium (le même navigateur que celui qui remplit les formulaires) : rien d'autre à
    installer sur Windows. Le format et les marges viennent de la règle @page de base.css."""
    from playwright.sync_api import sync_playwright

    out.parent.mkdir(parents=True, exist_ok=True)
    base_html = _inline_css(html)
    niveaux = niveaux or ("",)
    count_pages = len(niveaux) > 1
    if count_pages:
        import pypdf

    chosen = b""
    normal = b""
    pages = 0
    with _RENDUS:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                for i, css in enumerate(niveaux):
                    doc = base_html.replace("</head>", f"<style>{css}</style></head>", 1) if css else base_html
                    page.set_content(doc, wait_until="load")
                    page.emulate_media(media="print")
                    pdf = page.pdf(print_background=True, prefer_css_page_size=True)
                    if i == 0:
                        normal = pdf
                    if not count_pages:
                        chosen = pdf
                        break
                    pages = len(pypdf.PdfReader(io.BytesIO(pdf)).pages)
                    if pages <= 1:
                        chosen = pdf
                        if i > 0:
                            log.info("CV resserré au niveau %d pour tenir sur 1 page (%s)", i, out.name)
                        break
                else:
                    chosen = normal
                    log.info(
                        "CV trop long même au niveau %d (%d pages) : mise en page normale conservée (%s)",
                        len(niveaux) - 1, pages, out.name,
                    )
            finally:
                browser.close()
    out.write_bytes(chosen)
    return out


def cv_titles(profile: MasterProfile, cv: TailoredCV, lang: str = "fr") -> dict[str, str]:
    """Intitulé de poste affiché pour chaque expérience du CV : traduit par le Rédacteur (vérifié) pour un CV
    en anglais, sinon celui du profil. Sert au rendu ET au contrôle ATS (qui cherche ce qui est affiché)."""
    out = {}
    for item in cv.experiences:
        exp = profile.experience(item.experience_id)
        if exp:
            out[item.experience_id] = (item.poste.strip() if lang == "en" and item.poste and item.poste.strip()
                                       else exp.poste)
    return out


def cv_formations(profile: MasterProfile, cv: TailoredCV, lang: str = "fr") -> list[dict]:
    """Formations du profil, dans son ordre ; intitulé du diplôme traduit pour un CV en anglais.
    École et année viennent toujours du profil."""
    tr = {f.formation_id: f.diplome.strip() for f in cv.formations if f.diplome.strip()} if lang == "en" else {}
    return [{"diplome": tr.get(f.id, f.diplome), "etablissement": f.etablissement, "annee": f.annee}
            for f in profile.formations]


def build_cv_context(profile: MasterProfile, cv: TailoredCV, lang: str = "fr") -> dict:
    experiences = []
    titles = cv_titles(profile, cv, lang)
    for item in cv.experiences:
        exp = profile.experience(item.experience_id)
        experiences.append({
            "exp": exp, "bullets": [b.texte for b in item.bullets],
            "poste": titles.get(item.experience_id, exp.poste if exp else ""),
            # CV en anglais : contexte traduit par le Rédacteur (vérifié), sinon celui du profil
            "contexte": (item.contexte if lang == "en" and item.contexte else exp.contexte) if exp else "",
        })
    from app.profile import age
    labels = LABELS.get(lang, LABELS["fr"])
    ident = profile.identite
    years = age(ident.date_naissance) if ident.afficher_age else None
    return {"p": profile, "cv": cv, "experiences": experiences, "lang": lang, "L": labels,
            "formations": cv_formations(profile, cv, lang),
            "age_txt": labels["age"].format(years) if years else "",
            "permis": profile.reponses_types.permis_b is True}


def render_cv_html(profile: MasterProfile, cv: TailoredCV, lang: str = "fr") -> str:
    return env.get_template("cv.html.j2").render(**build_cv_context(profile, cv, lang))


def render_cv_pdf(profile: MasterProfile, cv: TailoredCV, out: Path, lang: str = "fr") -> Path:
    return _write_pdf(render_cv_html(profile, cv, lang), out, niveaux=CV_NIVEAUX)


def _photo_uri(photo: Path | None) -> str:
    import base64
    if photo is None or not Path(photo).exists():
        return ""
    return "data:image/png;base64," + base64.b64encode(Path(photo).read_bytes()).decode()


def render_cv_design_html(profile: MasterProfile, cv: TailoredCV, lang: str = "fr", photo: Path | None = None) -> str:
    return env.get_template("cv_design.html.j2").render(**build_cv_context(profile, cv, lang), photo=_photo_uri(photo))


def render_cv_design_pdf(profile: MasterProfile, cv: TailoredCV, out: Path, lang: str = "fr",
                         photo: Path | None = None) -> Path:
    return _write_pdf(render_cv_design_html(profile, cv, lang, photo), out)


def letter_date(lang: str = "fr", today: date | None = None) -> str:
    today = today or date.today()
    if lang == "en":
        return f"{today.day} {MONTHS_LONG[today.month - 1]} {today.year}"
    return f"{today.day} {MOIS_LONGS[today.month - 1]} {today.year}"


def render_letter_html(profile: MasterProfile, letter: CoverLetter, offer, lang: str = "fr") -> str:
    return env.get_template("lettre.html.j2").render(
        p=profile, l=letter, offer=offer, lang=lang, L=LABELS.get(lang, LABELS["fr"]),
        date_fr=letter_date(lang),
    )


def render_letter_pdf(profile: MasterProfile, letter: CoverLetter, offer, out: Path, lang: str = "fr") -> Path:
    return _write_pdf(render_letter_html(profile, letter, offer, lang), out)
