"""Suivi des quotas et heures de collecte (stockage JSON atomique dans data/quotas.json)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from app.config import get_settings, load_criteres

PARIS = ZoneInfo("Europe/Paris")
_lock = threading.Lock()


def _path() -> Path:
    return get_settings().data_dir / "quotas.json"


def _charger(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def lire(nom: str) -> dict[str, Any]:
    """Lit l'entrée `nom` dans quotas.json. Renvoie {} si absent ou illisible."""
    with _lock:
        val = _charger(_path()).get(nom)
        return dict(val) if isinstance(val, dict) else {}


def ecrire(nom: str, valeur: dict[str, Any]) -> None:
    """Enregistre l'entrée `nom` dans quotas.json de façon atomique."""
    with _lock:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _charger(path)
        data[nom] = dict(valeur)
        fd, tmp_name = tempfile.mkstemp(prefix=".quotas_", suffix=".tmp", dir=path.parent)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            tmp.replace(path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


def collecte_heures(c: Optional[dict] = None) -> list[int]:
    """Heures de collecte complète (0-23, heure de Paris) depuis sourcing.collecte_heures ; défaut [7]. Ne lève jamais."""
    try:
        if c is None:
            c = load_criteres()
        if not isinstance(c, dict):
            return [7]
        sourcing = c.get("sourcing")
        if not isinstance(sourcing, dict):
            return [7]
        brut = sourcing.get("collecte_heures")
        if not isinstance(brut, (list, tuple, set)):
            return [7]
        heures = sorted({h for h in brut if isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23})
        return heures or [7]
    except Exception:  # noqa: BLE001 — ne doit jamais bloquer le planning ni la collecte
        return [7]


def passages_restants(heures: list[int], maintenant: Optional[datetime] = None) -> int:
    """Nombre d'heures de `heures` ≥ l'heure locale de Paris de `maintenant` (au minimum 1)."""
    now = maintenant if maintenant is not None else datetime.now(PARIS)
    local = now.replace(tzinfo=PARIS) if now.tzinfo is None else now.astimezone(PARIS)
    return max(1, sum(1 for h in set(heures) if isinstance(h, int) and not isinstance(h, bool) and h >= local.hour))
