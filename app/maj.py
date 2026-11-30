"""Mises à jour : JobHunter regarde régulièrement s'il existe une version plus récente sur GitHub,
la signale (bandeau dans le dashboard + notification), et l'installe en un clic.

Installer, c'est : télécharger JobHunter-Setup.exe depuis la dernière release, vérifier son empreinte
(SHA-256 publiée par GitHub), puis le lancer en mode silencieux dans le dossier actuel. Le Setup arrête
JobHunter, remplace le programme (sans toucher à .env, config\\ ni data\\), installe les nouvelles
bibliothèques et rouvre JobHunter.

Une installation faite avec git (dossier .git présent : celle du développeur) se met à jour avec
mettre_a_jour.bat ; rien n'est installé automatiquement par-dessus.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import httpx

from app.config import ROOT, get_settings

log = logging.getLogger(__name__)

REPO = "koriesza/jobhunter"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "JobHunter-Setup.exe"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
CHECK_EVERY = timedelta(hours=20)


class MajError(ValueError):
    """Mise à jour impossible : message lisible (affiché tel quel dans le dashboard)."""


# ---------------------------------------------------------------- versions

def current() -> str:
    from app import __version__
    return __version__


def version_tuple(v: str) -> tuple[int, ...]:
    parts = []
    for p in str(v or "").strip().lstrip("vV").split("."):
        m = re.match(r"\d+", p)
        if not m:
            break
        parts.append(int(m.group()))
    return tuple(parts) or (0,)


def newer(candidate: str, than: str) -> bool:
    return version_tuple(candidate) > version_tuple(than)


def is_git_install() -> bool:
    return (ROOT / ".git").exists()


def summary(notes: str, limit: int = 220) -> str:
    """Les premières nouveautés des notes de version, en une ligne."""
    items = []
    for line in (notes or "").splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ")):
            text = re.sub(r"[*_`]", "", line[2:]).strip()
            items.append(re.split(r" : |\. ", text, maxsplit=1)[0].rstrip(" .:"))
        if len(items) == 3:
            break
    if not items:
        items = [re.sub(r"[#*_`]", "", ln).strip() for ln in (notes or "").splitlines()
                 if ln.strip() and not ln.lstrip().startswith("#")][:1]
    text = " · ".join(i for i in items if i)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# ---------------------------------------------------------------- état (data/maj.json)

def _state_path() -> Path:
    return get_settings().data_dir / "maj.json"


def load() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(st: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- GitHub

def _client() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=True,
                        headers={"User-Agent": f"JobHunter/{current()}", "Accept": "application/vnd.github+json"})


def fetch_latest(client: Optional[httpx.Client] = None) -> Optional[dict]:
    """La dernière release publiée (None s'il n'y en a pas encore)."""
    c = client or _client()
    try:
        r = c.get(API)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        d = r.json()
    finally:
        if client is None:
            c.close()
    asset = next((a for a in d.get("assets") or [] if a.get("name") == ASSET), None)
    digest = (asset or {}).get("digest") or ""
    return {
        "version": str(d.get("tag_name") or "").lstrip("vV"),
        "page": d.get("html_url") or f"https://github.com/{REPO}/releases",
        "notes": d.get("body") or "",
        "url": (asset or {}).get("browser_download_url"),
        "sha256": digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None,
        "size": (asset or {}).get("size"),
    }


def check(force: bool = False, now: Optional[datetime] = None, notify: Optional[Callable[[str], None]] = None,
          client: Optional[httpx.Client] = None) -> dict:
    """Interroge GitHub (au plus une fois toutes les 20 h, sauf force=True) et prévient une seule fois par version."""
    now = now or datetime.now(timezone.utc)
    st = load()
    if st.get("en_cours") and not newer(st["en_cours"], current()):
        st.pop("en_cours")                       # la mise à jour lancée est faite
    last = st.get("checked_at")
    if not force and last:
        try:
            if now - datetime.fromisoformat(last) < CHECK_EVERY:
                save(st)
                return st
        except ValueError:
            pass
    st["checked_at"] = now.isoformat()
    try:
        st["latest"] = fetch_latest(client)
        st.pop("erreur", None)
    except (httpx.HTTPError, ValueError) as e:
        st["erreur"] = f"GitHub injoignable ({type(e).__name__})"
        log.info("Vérification des mises à jour impossible : %s", e)
        save(st)
        return st
    latest = st["latest"]
    if latest and newer(latest["version"], current()) and st.get("notifie") != latest["version"]:
        from app.notify import notify as default_notify
        how = "lance mettre_a_jour.bat" if is_git_install() else "clique sur « Mettre à jour » dans JobHunter"
        (notify or default_notify)(
            f"⬆️ JobHunter {latest['version']} est disponible\n{summary(latest['notes'])}\nPour l'installer : {how}.")
        st["notifie"] = latest["version"]
    save(st)
    return st


def info() -> dict:
    """Pour le bandeau du dashboard et l'onglet Réglages."""
    st = load()
    latest = st.get("latest") or {}
    dispo = bool(latest.get("version")) and newer(latest["version"], current())
    return {
        "actuelle": current(),
        "derniere": latest.get("version"),
        "disponible": dispo,
        "page": latest.get("page") or f"https://github.com/{REPO}/releases",
        "resume": summary(latest.get("notes", "")),
        "git": is_git_install(),
        "installable": dispo and not is_git_install() and sys.platform == "win32" and bool(latest.get("url")),
        "en_cours": st.get("en_cours"),
        "checked_at": st.get("checked_at"),
        "erreur": st.get("erreur"),
    }


# ---------------------------------------------------------------- installation

def download(latest: dict, dest_dir: Path, client: Optional[httpx.Client] = None) -> Path:
    url = latest.get("url") or ""
    if not url.startswith(DOWNLOAD_PREFIX):
        raise MajError("adresse de téléchargement inattendue : mise à jour annulée")
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / f"JobHunter-Setup-{latest['version']}.exe"
    tmp = final.with_suffix(".part")
    h = hashlib.sha256()
    c = client or _client()
    try:
        with c.stream("GET", url) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes():
                    h.update(chunk)
                    f.write(chunk)
    except httpx.HTTPError as e:
        tmp.unlink(missing_ok=True)
        raise MajError(f"téléchargement impossible ({type(e).__name__}) : vérifie ta connexion et réessaie")
    finally:
        if client is None:
            c.close()
    data_ok = tmp.stat().st_size > 0 and tmp.read_bytes()[:2] == b"MZ"
    size_ok = not latest.get("size") or tmp.stat().st_size == latest["size"]
    hash_ok = not latest.get("sha256") or h.hexdigest() == latest["sha256"]
    if not (data_ok and size_ok and hash_ok):
        tmp.unlink(missing_ok=True)
        raise MajError("le fichier téléchargé ne correspond pas à la version publiée : mise à jour annulée")
    final.unlink(missing_ok=True)
    tmp.rename(final)
    return final


def install(client: Optional[httpx.Client] = None, spawn: Optional[Callable[[str], None]] = None) -> str:
    """Télécharge et lance le Setup en silencieux. Il ferme JobHunter, le met à jour, puis le rouvre."""
    if is_git_install():
        raise MajError("cette installation suit GitHub avec git : mets-la à jour avec mettre_a_jour.bat")
    if sys.platform != "win32" and spawn is None:
        raise MajError("la mise à jour automatique ne fonctionne que sous Windows")
    st = load()
    latest = st.get("latest") or {}
    if not latest.get("version") or not newer(latest["version"], current()):
        raise MajError(f"JobHunter est déjà à jour ({current()})")
    setup = download(latest, get_settings().data_dir / "mises_a_jour", client)
    # /D= doit être le dernier argument, sans guillemets même avec des espaces (règle de NSIS)
    cmd = f'"{setup}" /S /D={ROOT}'
    log.info("Mise à jour vers %s : lancement de %s", latest["version"], setup.name)
    st["en_cours"] = latest["version"]
    save(st)
    (spawn or _spawn)(cmd)
    return latest["version"]


def _spawn(cmd: str) -> None:
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(cmd, cwd=str(ROOT.parent), creationflags=flags, close_fds=True)
