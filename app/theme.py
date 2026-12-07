"""Thème d'affichage du tableau de bord (Réglages → Thème).

Préférence d'affichage propre à cette installation : enregistrée dans data/interface.json,
pas dans criteres.yaml ni dans .env (elle ne change rien au tri ni aux envois).
"""
from __future__ import annotations

import json
import logging

from app.config import get_settings

log = logging.getLogger(__name__)

# (clé, nom affiché, description)
THEMES = [
    ("classique", "Classique", "Fond clair et uni, panneaux blancs. Le plus sobre et le plus lisible."),
    ("verre", "Liquid glass", "Fond dégradé coloré, panneaux en verre translucide et flouté, contours lumineux, boutons arrondis. Toujours clair."),
]
DEFAUT = "classique"
_CLES = {k for k, _, _ in THEMES}

# Mode clair / sombre, indépendant du style (classique / verre) : même fichier, clé "mode"
MODES = [
    ("systeme", "Système", "Suit le réglage clair ou sombre de Windows."),
    ("clair", "Clair", "Toujours clair."),
    ("sombre", "Sombre", "Toujours sombre, plus reposant le soir."),
]
MODE_DEFAUT = "systeme"
_MODES = {k for k, _, _ in MODES}


def _path():
    return get_settings().data_dir / "interface.json"


def _lire() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def actuel() -> str:
    """Thème choisi, ou le thème par défaut si rien n'est enregistré ou si le fichier est illisible."""
    t = str(_lire().get("theme") or "")
    return t if t in _CLES else DEFAUT


def choisir(theme: str) -> str:
    if theme not in _CLES:
        raise ValueError(f"Thème inconnu : {theme}")
    d = _lire()
    d["theme"] = theme
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    log.info("Thème d'affichage : %s", theme)
    return theme


def mode_actuel() -> str:
    """Mode clair/sombre choisi, ou le mode par défaut si rien n'est enregistré ou si le fichier est illisible."""
    m = str(_lire().get("mode") or "")
    return m if m in _MODES else MODE_DEFAUT


def choisir_mode(mode: str) -> str:
    if mode not in _MODES:
        raise ValueError(f"Mode inconnu : {mode}")
    d = _lire()
    d["mode"] = mode
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    log.info("Mode d'affichage : %s", mode)
    return mode
