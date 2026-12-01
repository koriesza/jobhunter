"""Avancement de la recherche d'offres, pour le bouton « Lancer le sourcing » (pourcentage en direct).

Trois étapes, pondérées pour que la barre avance de façon régulière :
  collecte (0-35 %) : sources une par une (pages carrières, Jooble, Himalayas…), puis alertes email ;
  complément (35-45 %) : annonces complètes cherchées chez l'employeur pour les extraits ;
  notation (45-100 %) : part des nouvelles offres déjà notées par l'IA (lu dans la base).

L'état vit dans la mémoire du programme (une seule recherche à la fois). Après un redémarrage, le bouton
redevient simplement « Lancer le sourcing » ; les offres en attente sont reprises comme d'habitude.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

_lock = threading.Lock()
_state: dict[str, Any] = {"phase": None}
SPANS = {"collecte": (0, 35), "complement": (35, 45), "notation": (45, 100)}
LABELS = {"collecte": "Collecte", "complement": "Annonces", "notation": "Notation"}
DONE_SHOWN_S = 20          # le résultat reste affiché 20 s sur le bouton


def start() -> bool:
    """Début d'une recherche. False si une recherche est déjà en cours (le bouton ne relance pas tout)."""
    with _lock:
        if busy():
            return False
        _state.clear()
        _state.update(phase="collecte", done=0, total=1, ids=[], started=time.time())
        return True


def running() -> bool:
    """Recherche en cours, notation comprise (affichage)."""
    return _state.get("phase") in SPANS


def busy() -> bool:
    """Collecte en cours : une seconde recherche attend. Pendant la notation, une nouvelle recherche peut partir
    (celle de 7 h 40 n'est jamais bloquée par une notation qui traîne à cause du quota de l'IA)."""
    return _state.get("phase") in ("collecte", "complement")


def collect_total(n: int) -> None:
    with _lock:
        _state["total"] = max(1, n)
        _state["done"] = 0


def step(label: str = "") -> None:
    with _lock:
        _state["done"] = min(_state.get("done", 0) + 1, _state.get("total", 1))
        if label:
            _state["source"] = label


def phase(name: str) -> None:
    with _lock:
        _state["phase"] = name


def notation(ids: list[int]) -> None:
    with _lock:
        _state.update(phase="notation", ids=list(ids))
    if not ids:
        finish()


def finish(error: Optional[str] = None) -> None:
    with _lock:
        _state.update(phase="fini", ended=time.time(), error=error)


def snapshot(scraped_left: Optional[int] = None) -> dict[str, Any]:
    """État pour le dashboard. `scraped_left` : nouvelles offres pas encore notées (calculé par l'appelant)."""
    with _lock:
        s = dict(_state)
    ph = s.get("phase")
    if ph in (None,) or (ph == "fini" and time.time() - s.get("ended", 0) > DONE_SHOWN_S):
        return {"running": False}
    if ph == "fini":
        return {"running": False, "done": True, "percent": 100, "label": "Recherche terminée",
                "detail": s.get("resume") or "", "long": s.get("resume_long") or s.get("resume") or "",
                "error": s.get("error")}
    lo, hi = SPANS[ph]
    if ph == "notation":
        n = len(s.get("ids") or [])
        left = n if scraped_left is None else scraped_left
        frac = 1 - left / n if n else 1
        detail = f"{n - left} / {n} offres notées"
    elif ph == "collecte":
        frac = s.get("done", 0) / max(1, s.get("total", 1))
        detail = s.get("source") or "Démarrage…"
    else:
        frac, detail = 0.5, "Recherche chez les employeurs"
    pct = round(lo + (hi - lo) * max(0.0, min(1.0, frac)))
    return {"running": True, "phase": ph, "percent": min(pct, 99), "label": LABELS[ph], "detail": detail}


def ids() -> list[int]:
    return list(_state.get("ids") or [])


def set_summary(text: str, long: str = "") -> None:
    """`text` : court, sur le bouton ; `long` : en infobulle et pour les lecteurs d'écran."""
    with _lock:
        _state["resume"], _state["resume_long"] = text, long or text
