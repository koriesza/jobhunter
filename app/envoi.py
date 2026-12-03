"""Avancement de l'envoi d'une candidature, pour la fiche de l'offre (étape en direct au lieu d'une page figée).

L'envoi tourne dans le programme lui-même (app/worker/runtime.py) : l'état vit en mémoire, une entrée par offre.
Après un redémarrage il n'y a plus rien à suivre ; la fiche retombe sur « L'envoi n'est pas parti » au bout
de 5 min (send_stalled), comme avant.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

_lock = threading.Lock()
_etats: dict[int, dict[str, Any]] = {}
GARDE_S = 30 * 60          # une entrée oubliée (envoi planté) disparaît au bout de 30 min


def debut(offer_id: int, texte: str = "Envoi lancé") -> None:
    with _lock:
        _purger()
        _etats[offer_id] = {"etapes": [], "debut": time.time()}
    etape(offer_id, texte)


def etape(offer_id: int, texte: str) -> None:
    """Nouvelle étape en cours (la précédente est considérée comme faite)."""
    with _lock:
        e = _etats.setdefault(offer_id, {"etapes": [], "debut": time.time()})
        e["etapes"].append({"texte": texte, "a": time.time()})
        e.pop("fini", None)


def fin(offer_id: int) -> None:
    with _lock:
        if offer_id in _etats:
            _etats[offer_id]["fini"] = time.time()


def etat(offer_id: int) -> Optional[dict]:
    """{'etapes': [textes], 'en_cours': bool, 'secondes': durée} ou None si aucun envoi suivi."""
    with _lock:
        e = _etats.get(offer_id)
        if not e:
            return None
        fini = e.get("fini")
        return {"etapes": [x["texte"] for x in e["etapes"]], "en_cours": fini is None,
                "secondes": int((fini or time.time()) - e["debut"])}


def _purger() -> None:
    limite = time.time() - GARDE_S
    for k in [k for k, v in _etats.items() if v["debut"] < limite]:
        _etats.pop(k, None)
