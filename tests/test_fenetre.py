"""JobHunter dans sa propre fenêtre : icône, et liens externes ouverts dans le navigateur habituel."""
import webbrowser

from fastapi.testclient import TestClient

from app.api.main import app


def test_icone():
    r = TestClient(app).get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"] == "image/x-icon" and len(r.content) > 1000
    assert '<link rel="icon" href="/favicon.ico">' in TestClient(app).get("/wiki").text


def test_lien_externe_dans_le_navigateur_habituel(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, new=0: opened.append(url) or True)
    c = TestClient(app, base_url="http://localhost:8765")
    ok = c.post("/ouvrir", json={"url": "https://www.linkedin.com/jobs/view/123"}, headers={"origin": "http://localhost:8765"})
    assert ok.status_code == 204 and opened == ["https://www.linkedin.com/jobs/view/123"]
    # refusé : autre site, autre protocole
    assert c.post("/ouvrir", json={"url": "https://x.fr"}, headers={"origin": "https://pirate.example"}).status_code == 403
    assert c.post("/ouvrir", json={"url": "file:///C:/Windows/notepad.exe"},
                  headers={"origin": "http://localhost:8765"}).status_code == 400
    assert c.post("/ouvrir", json={"url": "javascript:alert(1)"}, headers={"origin": "http://localhost:8765"}).status_code == 400
    assert len(opened) == 1
