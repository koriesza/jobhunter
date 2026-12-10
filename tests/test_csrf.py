"""Protection CSRF du middleware HTTP et de origin_allowed()."""
from fastapi.testclient import TestClient

from app.api.main import app, origin_allowed


def test_csrf_refuse_origines_et_en_tetes_hostiles():
    c = TestClient(app)
    r = c.post("/__csrf_test", headers={"Origin": "https://site-louche.example"})
    assert r.status_code == 403 and r.text == "Demande refusée"
    assert c.post("/__csrf_test", headers={"Origin": "http://testserver.evil.com"}).status_code == 403
    assert c.post("/__csrf_test", headers={"Origin": "http://testserver:80.evil.com"}).status_code == 403
    assert c.post("/__csrf_test", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/__csrf_test", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.post("/__csrf_test", headers={"Origin": "null"}).status_code == 403
    assert c.post("/__csrf_test", headers={"Referer": "https://site-louche.example/page"}).status_code == 403
    for method in ("put", "patch", "delete"):
        assert getattr(c, method)("/__csrf_test", headers={"Origin": "https://site-louche.example"}).status_code == 403


def test_csrf_autorise_meme_origine_et_clients_locaux():
    c = TestClient(app)
    assert c.post("/__csrf_test", headers={"Origin": "http://testserver"}).status_code != 403
    assert c.post("/__csrf_test").status_code != 403
    assert c.post("/__csrf_test", headers={"Sec-Fetch-Site": "same-origin"}).status_code != 403
    assert c.post("/__csrf_test", headers={"Sec-Fetch-Site": "none"}).status_code != 403
    assert c.get("/sante", headers={"Origin": "https://site-louche.example"}).status_code == 200


def test_origin_allowed():
    assert origin_allowed({"origin": "http://localhost:8765"}, "127.0.0.1:8765") is True
    assert origin_allowed({"origin": "http://127.0.0.1:8765"}, "localhost:8765") is True
    assert origin_allowed({"origin": "http://127.0.0.1:9999"}, "127.0.0.1:8765") is False
    assert origin_allowed({"origin": "http://127.0.0.1:8765.evil.com"}, "127.0.0.1:8765") is False
    assert origin_allowed({"Origin": "https://127.0.0.1:8765"}, "127.0.0.1:8765") is False
    assert origin_allowed({"origin": "null"}, "127.0.0.1:8765") is False
    assert origin_allowed({"referer": "http://127.0.0.1:8765/offers/1"}, "127.0.0.1:8765") is True
    assert origin_allowed({"referer": "https://site-louche.example/page"}, "127.0.0.1:8765") is False
    assert origin_allowed({"sec-fetch-site": "same-origin"}, "127.0.0.1:8765") is True
    assert origin_allowed({"sec-fetch-site": "none"}, "127.0.0.1:8765") is True
    assert origin_allowed({"sec-fetch-site": "cross-site"}, "127.0.0.1:8765") is False
    assert origin_allowed({"sec-fetch-site": "same-site"}, "127.0.0.1:8765") is False
    assert origin_allowed({}, "127.0.0.1:8765") is True
