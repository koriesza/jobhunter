"""Étape en cours de chaque offre en notation ou en rédaction (dashboard : rond par offre, interrogé toutes les 3 s).
En mémoire seulement : après un redémarrage, rien n'est en cours."""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_etat: dict[int, dict] = {}
PERIME_S = 15 * 60          # une entrée non mise à jour depuis 15 min est oubliée (tâche plantée)


def etape(offer_id: int, label: str, pct: int) -> None:
    try:
        with _lock:
            _etat[offer_id] = {"etape": label, "pct": max(0, min(100, int(pct))), "maj": time.time()}
    except Exception:
        pass


def fin(offer_id: int) -> None:
    try:
        with _lock:
            _etat.pop(offer_id, None)
    except Exception:
        pass


def en_cours() -> dict[int, dict]:
    """Copie {id: {"etape", "pct", "depuis_s"}} sans les entrées périmées (depuis_s : secondes depuis la maj, entier)."""
    now = time.time()
    with _lock:
        vivants = [(oid, dict(v)) for oid, v in _etat.items() if now - v["maj"] <= PERIME_S]
    return {oid: {"etape": v["etape"], "pct": v["pct"], "depuis_s": int(now - v["maj"])} for oid, v in vivants}
