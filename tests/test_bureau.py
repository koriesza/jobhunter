"""Programme de bureau : bulles Windows regroupées, relance qui montre la fenêtre, démarrage et arrêt du moteur."""
import socket
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import bureau, desktop


@pytest.fixture(autouse=True)
def _propre():
    yield
    bureau.detach()


def test_bulle_titre_et_texte_sans_liens():
    t, b = bureau.split("✅ Candidature envoyée : Growth Manager — Kerlab\nCanal : email\nhttps://localhost:8765/offers/3")
    assert t == "✅ Candidature envoyée : Growth Manager — Kerlab"
    assert b == "Canal : email"
    t, b = bureau.split("x" * 200 + "\n" + "y" * 400)
    assert len(t) == bureau.TITLE_MAX and t.endswith("…") and len(b) == bureau.BODY_MAX
    assert bureau.split("") == ("JobHunter", "")


def test_plusieurs_notifications_une_seule_bulle():
    assert bureau.combine([("A", "a")]) == ("A", "a")
    t, b = bureau.combine([(f"Offre {i}", "") for i in range(7)])
    assert t == "JobHunter : 7 nouveautés"
    assert "• Offre 0" in b and "• Offre 4" in b and "Offre 5" not in b and "2 autre(s)" in b


def test_bulles_regroupees_dans_le_temps():
    got = []
    done = threading.Event()
    bureau.attach(lambda: None, lambda t, b: (got.append((t, b)), done.set()), wait=0.3, gap=0)
    for i in range(3):
        bureau.toast(f"🎯 Offre qualifiée {i}\ndétail")
    assert done.wait(3)
    assert got == [("JobHunter : 3 nouveautés", "• 🎯 Offre qualifiée 0\n• 🎯 Offre qualifiée 1\n• 🎯 Offre qualifiée 2")]


def test_notify_passe_par_la_bulle_windows(monkeypatch):
    from app import features, notify
    seen = []
    monkeypatch.setattr(bureau, "toast", seen.append)
    monkeypatch.setattr(features, "enabled", lambda key, c=None: True)
    notify.notify("📝 Brouillon prêt : Kerlab")
    assert seen == ["📝 Brouillon prêt : Kerlab"]
    monkeypatch.setattr(features, "enabled", lambda key, c=None: False)   # notifications coupées dans Réglages
    notify.notify("rien")
    assert seen == ["📝 Brouillon prêt : Kerlab"]


def test_relance_montre_la_fenetre_existante():
    from app.api.main import app
    c = TestClient(app)
    assert c.get("/sante").json()["bureau"] is False
    assert c.post("/bureau/afficher").status_code == 409          # pas de programme de bureau
    shown = []
    bureau.attach(lambda: shown.append(1))
    assert c.get("/sante").json()["bureau"] is True
    assert c.post("/bureau/afficher").status_code == 204 and shown == [1]
    assert c.post("/bureau/afficher", headers={"Origin": "https://site-louche.example"}).status_code == 403
    assert shown == [1]


class FakeWindow:
    def __init__(self):
        self.calls = []

    def restore(self):
        self.calls.append("restore")

    def show(self):
        self.calls.append("show")

    def destroy(self):
        self.calls.append("destroy")


def test_ouvrir_remet_la_fenetre_au_premier_plan():
    b = desktop.Bureau(webview=None, with_tray=False)
    b.request_open()
    assert b.want.is_set()                      # pas de fenêtre : on en demandera une
    b.want.clear()
    b.window, b.minimized = FakeWindow(), True
    b.request_open()
    assert b.window.calls == ["restore", "show"] and not b.want.is_set()
    b.quit()
    assert b.quitting and "destroy" in b.window.calls and b.want.is_set()


def test_sans_fenetre_native_le_navigateur_prend_le_relais(monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", lambda url, new=0: opened.append(url))
    desktop.Bureau(port=8765, webview=None, with_tray=False).run()
    assert opened == ["http://localhost:8765"]


def test_deuxieme_lancement_ne_relance_pas_le_moteur(monkeypatch):
    posted = []

    class R:
        def raise_for_status(self):
            return None

    monkeypatch.setattr(desktop, "sante", lambda port=8765: {"app": "jobhunter", "bureau": True})
    monkeypatch.setattr(desktop.httpx, "post", lambda url, timeout=0: (posted.append(url), R())[1])
    monkeypatch.setattr(desktop, "allow_foreground", lambda: None)
    assert desktop.main([]) == 0
    assert posted == ["http://127.0.0.1:8765/bureau/afficher"]
    assert desktop.main(["--cache"]) == 0 and len(posted) == 1      # démarrage de Windows : rien à montrer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_demarre_le_moteur_puis_l_arrete_proprement(monkeypatch):
    import app.run as run
    from app.config import get_settings
    monkeypatch.setattr(run, "prepare", lambda: None)               # pas de tâches de fond pendant le test
    monkeypatch.setattr(run, "setup_logging", lambda console: None)
    monkeypatch.setattr(desktop, "load_webview", lambda: None)
    state = {}

    def fake_run(self, open_window=True):
        state["sante"] = desktop.sante(port)
        state["bureau"] = bureau.active()
        state["pid"] = (get_settings().data_dir / "jobhunter.pid").exists()
        state["open_window"] = open_window

    monkeypatch.setattr(desktop.Bureau, "run", fake_run)
    port = _free_port()
    t0 = time.monotonic()
    assert desktop.main(["--cache", "--port", str(port)]) == 0
    assert state["sante"]["bureau"] is True and state["bureau"] and state["pid"] and state["open_window"] is False
    assert not bureau.active() and not (get_settings().data_dir / "jobhunter.pid").exists()
    assert desktop.sante(port) is None and time.monotonic() - t0 < 30
