"""Mises à jour intégrées : détection d'une nouvelle release, bandeau, téléchargement vérifié, Setup silencieux."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import maj

SETUP = b"MZ" + b"\x00" * 1000
URL = "https://github.com/koriesza/jobhunter/releases/download/v9.1.0/JobHunter-Setup.exe"


def release(tag="v9.1.0", url=URL, data=SETUP, digest=True):
    return {
        "tag_name": tag, "html_url": f"https://github.com/koriesza/jobhunter/releases/tag/{tag}",
        "body": "## JobHunter\n\n### Nouveautés\n- **Mise à jour en un clic** : bandeau et bouton\n- Tri des offres par date\n"
                "- Export CSV\n- Quatrième point\n",
        "assets": [{"name": "JobHunter-Setup.exe", "browser_download_url": url, "size": len(data),
                    "digest": f"sha256:{hashlib.sha256(data).hexdigest()}" if digest else None}],
    }


def client(rel=None, status=200, data=SETUP, calls=None):
    def handler(req: httpx.Request):
        if calls is not None:
            calls.append(str(req.url))
        if req.url.path.endswith("/releases/latest"):
            return httpx.Response(status, json=rel or {})
        return httpx.Response(200, content=data)
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


@pytest.fixture(autouse=True)
def _etat_vide(monkeypatch):
    maj._state_path().unlink(missing_ok=True)
    monkeypatch.setattr(maj, "is_git_install", lambda: False)
    yield
    maj._state_path().unlink(missing_ok=True)


def test_versions_et_resume():
    assert maj.newer("v2.10.0", "2.9.3") and not maj.newer("2.3.0", "2.3.0") and not maj.newer("bidon", "2.3.0")
    assert maj.version_tuple("v2.3.1-beta") == (2, 3, 1)
    assert maj.summary(release()["body"]) == "Mise à jour en un clic · Tri des offres par date · Export CSV"


def test_nouvelle_version_signalee_une_seule_fois():
    sent, calls = [], []
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    maj.check(now=now, notify=sent.append, client=client(release(), calls=calls))
    assert len(sent) == 1 and "JobHunter 9.1.0 est disponible" in sent[0] and "Mettre à jour" in sent[0]
    maj.check(now=now + timedelta(hours=2), notify=sent.append, client=client(release(), calls=calls))
    assert len(calls) == 1                                          # pas de nouvel appel avant 20 h
    maj.check(force=True, now=now + timedelta(hours=3), notify=sent.append, client=client(release(), calls=calls))
    assert len(calls) == 2 and len(sent) == 1                       # même version : pas de seconde notification
    i = maj.info()
    assert i["disponible"] and i["derniere"] == "9.1.0" and i["actuelle"] == maj.current() and i["resume"]


def test_rien_a_signaler():
    sent = []
    maj.check(notify=sent.append, client=client(release(tag=f"v{maj.current()}")))
    maj.check(force=True, notify=sent.append, client=client(status=404))          # aucune release
    assert sent == [] and not maj.info()["disponible"]


def test_github_injoignable():
    def boom(req):
        raise httpx.ConnectError("hors ligne")
    st = maj.check(client=httpx.Client(transport=httpx.MockTransport(boom)))
    assert "injoignable" in st["erreur"] and not maj.info()["disponible"]


def test_telechargement_verifie(tmp_path):
    latest = maj.fetch_latest(client(release()))
    p = maj.download(latest, tmp_path, client(release()))
    assert p.read_bytes() == SETUP and p.name == "JobHunter-Setup-9.1.0.exe"
    with pytest.raises(maj.MajError, match="ne correspond pas"):
        maj.download(latest, tmp_path, client(release(), data=b"MZ pirate"))
    with pytest.raises(maj.MajError, match="inattendue"):
        maj.download(maj.fetch_latest(client(release(url="https://exemple.org/Setup.exe"))), tmp_path)
    assert not list(tmp_path.glob("*.part"))


def test_installation_lance_le_setup_en_silencieux():
    from app.config import ROOT
    maj.check(notify=lambda t: None, client=client(release()))
    cmds = []
    assert maj.install(client=client(release()), spawn=cmds.append) == "9.1.0"
    assert cmds[0].endswith(f"/S /D={ROOT}") and "JobHunter-Setup-9.1.0.exe" in cmds[0]
    assert maj.load()["en_cours"] == "9.1.0"


def test_installation_git_ou_deja_a_jour(monkeypatch):
    with pytest.raises(maj.MajError, match="déjà à jour"):
        maj.install(spawn=lambda c: None)
    monkeypatch.setattr(maj, "is_git_install", lambda: True)
    with pytest.raises(maj.MajError, match="mettre_a_jour.bat"):
        maj.install(spawn=lambda c: None)


def test_mise_a_jour_terminee_efface_l_etat():
    maj.save({"en_cours": maj.current(), "checked_at": datetime.now(timezone.utc).isoformat()})
    maj.check()
    assert "en_cours" not in maj.load()


def test_bandeau_et_boutons():
    from app.api.main import app
    from app.db import init_db
    init_db()
    c = TestClient(app)
    assert "est disponible" not in c.get("/").text
    maj.check(notify=lambda t: None, client=client(release()))
    page = c.get("/").text
    assert "JobHunter 9.1.0 est disponible" in page and "Mise à jour en un clic" in page
    assert ("/maj/installer" in page) == (maj.info()["installable"])
    r = c.get("/reglages")
    assert "Vérifier maintenant" in r.text and f"JobHunter {maj.current()}" in r.text
    assert c.post("/maj/installer", headers={"Origin": "https://site-louche.example"}).status_code == 403
    assert c.post("/maj/verifier", headers={"Origin": "https://site-louche.example"}).status_code == 403


def test_etat_illisible_ne_casse_rien():
    maj._state_path().write_text("{pas du json", encoding="utf-8")
    assert maj.info()["disponible"] is False
    json.loads(json.dumps(maj.info()))
