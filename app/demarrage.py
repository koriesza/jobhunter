"""Lancement de JobHunter au démarrage de Windows (raccourci dans le dossier Startup).

La préférence vit dans data/demarrage.json : {"demarrage_windows": true|false}.
Fichier absent ou illisible : true (comportement d'avant la préférence).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from app.config import get_settings

ROOT = Path(__file__).resolve().parent.parent

_SCRIPT_LNK = (
    "$s = New-Object -ComObject WScript.Shell; "
    "$l = $s.CreateShortcut($env:JH_LNK); "
    "$l.TargetPath = $env:JH_CIBLE; "
    "$l.Arguments = $env:JH_ARGS; "
    "$l.WorkingDirectory = $env:JH_DOSSIER; "
    "if ($env:JH_ICONE) { $l.IconLocation = $env:JH_ICONE }; "
    "$l.WindowStyle = 1; "
    "$l.Description = 'JobHunter'; "
    "$l.Save()"
)


def dossier_startup() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"


def raccourci() -> Path:
    return dossier_startup() / "JobHunter.lnk"


def _prefs_path() -> Path:
    return get_settings().data_dir / "demarrage.json"


def preference() -> bool:
    """True par défaut : fichier absent, illisible ou sans la clé."""
    try:
        data = json.loads(_prefs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    return bool(data.get("demarrage_windows", True))


def est_actif() -> bool:
    return raccourci().exists()


def disponible() -> bool:
    return sys.platform == "win32" and "APPDATA" in os.environ


def _ecrire_preference(valeur: bool) -> None:
    p = _prefs_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"demarrage_windows": valeur}), encoding="utf-8")


def activer() -> None:
    """Crée le raccourci Startup puis écrit la préférence. Sans raccourci, pas de préférence écrite."""
    cible, arguments = _cible()
    try:
        _creer_lnk(raccourci(), cible, arguments, ROOT, _icone())
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"Impossible de créer le raccourci de démarrage : {e}") from e
    _ecrire_preference(True)


def desactiver() -> None:
    raccourci().unlink(missing_ok=True)
    _ecrire_preference(False)


def _cible() -> tuple[str, str]:
    """(cible, arguments) : JobHunter.exe s'il est installé, sinon pythonw directement."""
    exe = ROOT / "JobHunter.exe"
    if exe.exists():
        return str(exe), "--cache"
    return str(ROOT / ".venv/Scripts/pythonw.exe"), "-m app.desktop --cache"


def _icone() -> Optional[Path]:
    for p in (ROOT / "jobhunter.ico", ROOT / "app/api/static/jobhunter.ico"):
        if p.exists():
            return p
    return None


def _creer_lnk(lnk: Path, cible: str, arguments: str, dossier: Path, icone: Optional[Path]) -> None:
    """Seule fonction qui touche au système : crée le .lnk via un PowerShell sans fenêtre.
    Les chemins passent par variables d'environnement (JH_LNK, JH_CIBLE, JH_ARGS, JH_DOSSIER,
    JH_ICONE), jamais en arguments de la commande : après -Command, PowerShell ne remplit pas
    $args et recolle les arguments au texte du script, ce qui coupe les chemins contenant des
    espaces (« Start Menu »). Aucun chemin n'est donc dans la liste de commande."""
    env = {**os.environ,
           "JH_LNK": str(lnk),
           "JH_CIBLE": cible,
           "JH_ARGS": arguments,
           "JH_DOSSIER": str(dossier),
           "JH_ICONE": str(icone) if icone else ""}
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT_LNK]
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run(cmd, env=env, check=True, timeout=30, **kwargs)
