"""Démarrage de Windows : préférence data/demarrage.json et raccourci Startup (app/demarrage.py)."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import demarrage
from app.api.main import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def isole(tmp_path, monkeypatch):
    """data_dir et dossier Startup pointent vers tmp_path : aucun vrai fichier système n'est touché."""
    monkeypatch.setattr(demarrage, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(demarrage, "dossier_startup", lambda: tmp_path / "Startup")
    return tmp_path


def test_activer_cree_le_raccourci_puis_ecrit_la_preference(isole, monkeypatch):
    appels = []

    def faux_creer(lnk, cible, arguments, dossier, icone):
        appels.append(lnk)
        lnk.parent.mkdir(parents=True, exist_ok=True)
        lnk.touch()                      # le mock crée un fichier vide à la place du vrai .lnk

    monkeypatch.setattr(demarrage, "_creer_lnk", faux_creer)
    demarrage.activer()
    assert appels == [demarrage.raccourci()]              # le .lnk du dossier Startup mocké
    assert demarrage.est_actif() is True
    assert demarrage.preference() is True
    assert json.loads((isole / "demarrage.json").read_text(encoding="utf-8")) == {"demarrage_windows": True}


def test_desactiver_supprime_le_raccourci_et_ecrit_faux(isole):
    lnk = demarrage.raccourci()
    lnk.parent.mkdir(parents=True, exist_ok=True)
    lnk.touch()
    demarrage.desactiver()
    assert not lnk.exists()
    assert demarrage.est_actif() is False
    assert demarrage.preference() is False
    demarrage.desactiver()                                # raccourci déjà absent : ne plante pas
    assert demarrage.preference() is False


def test_activer_sans_raccourci_leve_et_necrit_pas_la_preference(isole, monkeypatch):
    def faux_creer(*args):
        raise subprocess.CalledProcessError(1, "powershell")

    monkeypatch.setattr(demarrage, "_creer_lnk", faux_creer)
    with pytest.raises(RuntimeError):
        demarrage.activer()
    assert not (isole / "demarrage.json").exists()        # pas de préférence écrite sans raccourci


def test_cible_exe_puis_pythonw(tmp_path, monkeypatch):
    monkeypatch.setattr(demarrage, "ROOT", tmp_path)
    cible, args = demarrage._cible()
    assert cible == str(tmp_path / ".venv" / "Scripts" / "pythonw.exe")
    assert args == "-m app.desktop --cache"
    (tmp_path / "JobHunter.exe").touch()
    cible, args = demarrage._cible()
    assert cible == str(tmp_path / "JobHunter.exe") and args == "--cache"


def test_creer_lnk_passe_par_variables_d_environnement(tmp_path, monkeypatch):
    appels = {}

    def faux_run(cmd, **kwargs):
        appels["cmd"] = cmd
        appels["kwargs"] = kwargs

    monkeypatch.setattr(demarrage.subprocess, "run", faux_run)
    lnk = tmp_path / "Start Menu" / "JobHunter.lnk"       # chemin avec un espace, comme le vrai dossier Startup
    cible = str(tmp_path / "JobHunter.exe")
    args = "-m app.desktop --cache"
    dossier = tmp_path / "projet"
    icone = tmp_path / "jobhunter.ico"
    demarrage._creer_lnk(lnk, cible, args, dossier, icone)
    cmd = appels["cmd"]
    for part in cmd:                                       # aucun chemin dans la liste de commande
        for chemin in (str(lnk), cible, args, str(dossier), str(icone)):
            assert chemin not in part
    env = appels["kwargs"]["env"]
    assert env["JH_LNK"] == str(lnk)
    assert env["JH_CIBLE"] == cible
    assert env["JH_ARGS"] == args
    assert env["JH_DOSSIER"] == str(dossier)
    assert env["JH_ICONE"] == str(icone)


def test_route_reglages_demarrage(client, monkeypatch):
    appels = []
    monkeypatch.setattr(demarrage, "activer", lambda: appels.append("activer"))
    monkeypatch.setattr(demarrage, "desactiver", lambda: appels.append("desactiver"))
    r = client.post("/reglages/demarrage", data={"demarrage_windows": "on"}, follow_redirects=False)
    assert r.status_code == 303 and appels == ["activer"]
    r = client.post("/reglages/demarrage", data={}, follow_redirects=False)
    assert r.status_code == 303 and appels == ["activer", "desactiver"]


def test_installateur_statique_sans_docker():
    racine = Path(__file__).resolve().parent.parent
    ps = (racine / "setup.ps1").read_text(encoding="utf-8-sig")
    assert "docker" not in ps.lower()
    assert "6/6" in ps and "7/7" not in ps
    nsi = (racine / "installateur" / "jobhunter.nsi").read_text(encoding="utf-8")
    ligne = next(l for l in nsi.splitlines() if l.startswith("!define MUI_FINISHPAGE_TEXT"))
    assert "Docker" not in ligne and "fenêtre noire" not in ligne
    assert "nsExec::ExecToLog" in nsi and "SecStartup" in nsi
