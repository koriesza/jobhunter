"""Lot 5 — mode sombre.

Préférence « clair ou sombre » indépendante du style (data/interface.json, clé "mode"), attribut
data-mode sur <html>, tokens de rôle en light-dark() dans ui.css : les contrastes WCAG sont calculés
en Python dans ce fichier, et aucune couleur en dur ne doit rester hors des exceptions prévues
(sections 1-2, ombres/voiles rgb(21 27 37 …), .preview iframe, reflet en light-dark(),
règles html[data-theme=verre] et .theme-preview).
"""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import theme
from app.api.main import app

CSS = Path(__file__).resolve().parent.parent / "app" / "api" / "templates" / "ui.css"
PAT_COULEUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgb\(")


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def fichier(tmp_path, monkeypatch):
    p = tmp_path / "interface.json"
    monkeypatch.setattr(theme, "_path", lambda: p)
    return p


# ───────────── 1. Préférence « mode » (app/theme.py) ─────────────

def test_mode_preference(fichier):
    assert theme.mode_actuel() == "systeme"                # aucun fichier enregistré
    theme.choisir("verre")
    theme.choisir_mode("sombre")
    assert theme.mode_actuel() == "sombre"
    assert theme.actuel() == "verre"                        # la clé "theme" existante est conservée
    assert json.loads(fichier.read_text(encoding="utf-8")) == {"theme": "verre", "mode": "sombre"}
    with pytest.raises(ValueError):
        theme.choisir_mode("violet")
    assert theme.mode_actuel() == "sombre"                 # un mode inconnu ne change rien
    fichier.write_text("{pas du json", encoding="utf-8")    # fichier illisible -> mode par défaut
    assert theme.mode_actuel() == "systeme"


# ───────────── 2. Route POST /reglages/theme et attribut data-mode ─────────────

def test_route_mode_sombre(fichier, client):
    r = client.post("/reglages/theme", data={"mode": "sombre"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("ok=theme#theme")
    assert theme.mode_actuel() == "sombre"
    assert theme.actuel() == "classique"                    # le style (classique/verre) n'a pas bougé
    page = client.get("/wiki").text
    assert re.search(r'<html[^>]*\bdata-mode="sombre"', page) is not None
    reg = client.get("/reglages").text
    assert "Clair ou sombre" in reg
    assert 'name="mode" value="sombre" checked' in reg
    r = client.post("/reglages/theme", data={"mode": "violet"})
    assert r.status_code == 400
    assert theme.mode_actuel() == "sombre"


# ───────────── 3. ui.css : light-dark() et contrastes WCAG ─────────────

def _parse_tokens():
    """Primitives (section 1) et tokens de rôle (section 2) de ui.css, en dictionnaires nom -> valeur."""
    texte = CSS.read_text(encoding="utf-8")
    blocs = re.findall(r":root\s*\{(.*?)\n\}", texte, re.S)
    assert len(blocs) >= 2, "deux blocs :root attendus (primitives, puis tokens de rôle)"
    primitives = {k: v.strip() for k, v in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", blocs[0])}
    roles = {k: v.strip() for k, v in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", blocs[1])}
    return primitives, roles


def _branches(valeur):
    """(clair, sombre) d'un token : light-dark(a, b), ou (valeur, valeur) s'il ne dépend pas du mode."""
    v = valeur.strip()
    if v.startswith("light-dark(") and v.endswith(")"):
        inner = v[len("light-dark("):-1]
        profondeur = 0
        for i, c in enumerate(inner):
            if c == "(":
                profondeur += 1
            elif c == ")":
                profondeur -= 1
            elif c == "," and profondeur == 0:
                return inner[:i].strip(), inner[i + 1:].strip()
        raise AssertionError(f"light-dark mal formé : {v}")
    return v, v


def _hex(valeur, primitives):
    """Valeur hexadécimale d'un token (en résolvant un éventuel var(--primitive))."""
    v = valeur.strip()
    m = re.fullmatch(r"var\((--[\w-]+)\)", v)
    if m:
        v = primitives[m.group(1)].strip()
    assert re.fullmatch(r"#[0-9a-fA-F]{6}\b", v), f"pas un hex 6 chiffres : {v!r}"
    return v.lower()


def _luminance(hex_couleur):
    def canal(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (canal(int(hex_couleur[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


# Valeurs claires figées : le mode sombre ne doit rien changer au rendu clair
CLAIR_ATTENDU = {
    "--c-bg": "var(--n-25)", "--c-surface": "var(--n-0)", "--c-sunken": "var(--n-50)",
    "--c-hover": "var(--n-50)", "--c-selected": "var(--ink-100)", "--c-track": "var(--n-100)",
    "--c-border": "var(--n-200)", "--c-border-strong": "var(--n-300)", "--c-border-input": "var(--n-400)",
    "--c-text": "var(--n-900)", "--c-text-2": "var(--n-800)", "--c-text-muted": "var(--n-600)",
    "--c-icon": "var(--n-500)", "--c-accent": "var(--ink-600)", "--c-accent-hover": "var(--ink-700)",
    "--c-accent-soft": "var(--ink-50)", "--c-link": "var(--ink-650)", "--c-focus": "var(--ink-400)",
    "--c-score-hi": "var(--n-900)", "--c-score-mid": "var(--n-500)", "--c-score-lo": "var(--n-300)",
    "--st-neutral-bg": "var(--n-50)", "--st-neutral-fg": "var(--n-800)", "--st-neutral-dot": "var(--n-400)",
    "--st-gate-bg": "var(--amber-50)", "--st-gate-fg": "var(--amber-800)",
    "--st-gate-dot": "var(--amber-500)", "--st-gate-line": "var(--amber-300)",
    "--st-flight-bg": "var(--blue-50)", "--st-flight-fg": "var(--blue-800)", "--st-flight-dot": "var(--blue-500)",
    "--st-done-bg": "var(--green-50)", "--st-done-fg": "var(--green-800)", "--st-done-dot": "var(--green-500)",
    "--st-stop-bg": "var(--red-50)", "--st-stop-fg": "var(--red-700)", "--st-stop-dot": "var(--red-500)",
    "--st-win-bg": "var(--teal-50)", "--st-win-fg": "var(--teal-800)",
    "--st-win-dot": "var(--teal-500)", "--st-win-line": "var(--teal-300)",
}


def test_valeurs_claires_inchangees():
    primitives, roles = _parse_tokens()
    for nom, attendu in CLAIR_ATTENDU.items():
        clair, _sombre = _branches(roles[nom])
        assert clair == attendu, f"{nom} : clair attendu {attendu}, lu {clair}"


def test_contrastes_mode_sombre():
    primitives, roles = _parse_tokens()

    def sombre(nom):
        _clair, dark = _branches(roles[nom])
        return _hex(dark, primitives)

    bg, surface = sombre("--c-bg"), sombre("--c-surface")
    for nom in ("--c-text", "--c-text-2", "--c-text-muted", "--c-link"):
        c = sombre(nom)
        assert _contraste(c, bg) >= 4.5, f"{nom} sur --c-bg sombre : {_contraste(c, bg):.2f}"
        assert _contraste(c, surface) >= 4.5, f"{nom} sur --c-surface sombre : {_contraste(c, surface):.2f}"
    for nom in ("--c-icon", "--c-border-input"):
        assert _contraste(sombre(nom), surface) >= 3, f"{nom} sur --c-surface sombre : {_contraste(sombre(nom), surface):.2f}"
    for st in ("neutral", "gate", "flight", "done", "stop", "win"):
        fg, bg_st = sombre(f"--st-{st}-fg"), sombre(f"--st-{st}-bg")
        assert _contraste(fg, bg_st) >= 4.5, f"--st-{st}-fg sur --st-{st}-bg sombre : {_contraste(fg, bg_st):.2f}"
    assert _contraste("#ffffff", sombre("--c-accent")) >= 4.5
    assert _contraste(sombre("--c-on-danger"), sombre("--st-stop-fg")) >= 4.5


# ───────────── 4. Aucune couleur en dur hors exceptions ─────────────

def test_pas_de_couleur_en_dur_hors_exceptions():
    lignes = CSS.read_text(encoding="utf-8").splitlines()

    def borne(mot):
        return next(i for i, l in enumerate(lignes) if mot in l)

    zones = [  # sections où les couleurs en dur sont attendues (primitives, tokens, aperçus, verre)
        (borne("1. Primitives"), borne("2. Tokens de rôle")),
        (borne("2. Tokens de rôle"), borne("3. Base")),
        (borne("choix et aperçus"), borne("Thème « Liquid glass »")),
        (borne("Thème « Liquid glass »"), borne("étapes de l'envoi en direct")),
    ]
    autorise = {i for debut, fin in zones for i in range(debut, fin)}
    for i, ligne in enumerate(lignes):
        if not PAT_COULEUR.search(ligne) or i in autorise:
            continue
        # exceptions par ligne : ombres/voiles, aperçu du CV (document blanc par nature), reflet en light-dark()
        if "rgb(21 27 37" in ligne or ".preview iframe" in ligne or "light-dark(rgb(255 255 255" in ligne:
            continue
        raise AssertionError(f"ui.css:{i + 1} — couleur en dur hors exceptions : {ligne.strip()}")
