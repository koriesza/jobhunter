"""Programme de bureau JobHunter : le moteur, sa propre fenêtre et son icône près de l'horloge.

    JobHunter.exe                 ouvre la fenêtre (et lance le moteur s'il ne tourne pas)
    JobHunter.exe --cache         démarre sans fenêtre (démarrage de Windows) : icône + notifications
    JobHunter.exe --navigateur    ouvre le dashboard dans un onglet du navigateur

JobHunter.exe ne fait que lancer `.venv\\Scripts\\pythonw.exe -m app.desktop` avec les mêmes options.

- Fermer la fenêtre ne coupe pas JobHunter : la collecte, le suivi des réponses et les notifications
  continuent. Pour l'arrêter : clic droit sur l'icône près de l'horloge → « Quitter JobHunter ».
- La fenêtre utilise WebView2, le moteur d'affichage intégré à Windows 10 et 11 (pas d'Edge à part).
  S'il manque, JobHunter s'ouvre dans le navigateur, tout le reste fonctionne pareil.
- Relancer JobHunter alors qu'il tourne déjà remet simplement sa fenêtre au premier plan.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

import httpx

from app.run import HOST, PORT

log = logging.getLogger("app.desktop")
ICON = Path(__file__).resolve().parent / "api" / "static" / "jobhunter.ico"


# ---------------------------------------------------------------- petits outils Windows

def message_box(text: str) -> None:
    """Message visible même sans console (pythonw)."""
    log.warning(text)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "JobHunter", 0x40)
    else:
        print(text)


def allow_foreground() -> None:
    """Laisse le JobHunter déjà lancé passer sa fenêtre au premier plan (sinon Windows la fait seulement clignoter)."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)


def sante(port: int = PORT) -> Optional[dict]:
    try:
        d = httpx.get(f"http://{HOST}:{port}/sante", timeout=2).json()
        return d if d.get("app") == "jobhunter" else None
    except Exception:
        return None


def window_size(webview) -> tuple[int, int]:
    try:
        s = webview.screens[0]
        return min(1440, int(s.width * 0.92)), min(920, int(s.height * 0.88))
    except Exception:
        return 1280, 800


def load_webview():
    try:
        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True                   # « Télécharger » ouvre la boîte « Enregistrer sous »
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True    # annonces et sites : dans le navigateur habituel
        return webview
    except Exception as e:
        log.warning("Fenêtre native indisponible (%s) : JobHunter s'ouvrira dans le navigateur", e)
        return None


def browser_comforts(window) -> None:
    """Rend le clic droit (copier / coller) et Ctrl+F, que pywebview coupe par défaut."""
    if getattr(window, "_jh_confort", False):
        return
    window._jh_confort = True
    try:
        from System import Func, Type  # type: ignore  (pythonnet, installé avec pywebview sous Windows)
        form = window.native
        core = form.browser.webview

        def enable():
            st = core.CoreWebView2.Settings
            st.AreDefaultContextMenusEnabled = True
            st.AreBrowserAcceleratorKeysEnabled = True

        form.Invoke(Func[Type](enable))
    except Exception as e:
        log.info("Clic droit non activé dans la fenêtre : %s", e)


# ---------------------------------------------------------------- le programme de bureau

class Bureau:
    """Fenêtre + icône près de l'horloge. Le fil principal ouvre la fenêtre à la demande ;
    quand on la ferme, elle libère sa mémoire et attend la prochaine demande."""

    def __init__(self, port: int = PORT, webview=None, with_tray: bool = True):
        self.url = f"http://localhost:{port}"
        self.webview = webview
        self.with_tray = with_tray
        self.tray = None
        self.window = None
        self.minimized = False
        self.quitting = False
        self.want = threading.Event()

    # --- appelé depuis l'icône, le serveur (relance) ou les notifications
    def request_open(self) -> None:
        w = self.window
        if w is not None:
            try:
                if self.minimized:
                    w.restore()
                w.show()
                return
            except Exception as e:
                log.info("Fenêtre introuvable, on en ouvre une nouvelle : %s", e)
        self.want.set()

    def open_browser(self) -> None:
        webbrowser.open(self.url, new=2)

    def quit(self) -> None:
        self.quitting = True
        w = self.window
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass
        self.want.set()

    def toast(self, title: str, body: str) -> None:
        if self.tray is not None:
            self.tray.notify(body or " ", title)

    # --- icône près de l'horloge
    def start_tray(self) -> None:
        if not self.with_tray:
            return
        try:
            import pystray
            from PIL import Image
            menu = pystray.Menu(
                pystray.MenuItem("Ouvrir JobHunter", lambda *_: self.request_open(), default=True),
                pystray.MenuItem("Ouvrir dans le navigateur", lambda *_: self.open_browser()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quitter JobHunter", lambda *_: self.quit()),
            )
            self.tray = pystray.Icon("JobHunter", Image.open(ICON), "JobHunter", menu)
            threading.Thread(target=self.tray.run, name="icone", daemon=True).start()
        except Exception as e:
            self.tray = None
            log.warning("Icône près de l'horloge indisponible : %s", e)

    # --- fil principal
    def run(self, open_window: bool = True) -> None:
        self.start_tray()
        if open_window:
            self.want.set()
        while not self.quitting:
            self.want.wait()
            self.want.clear()
            if self.quitting:
                break
            if self.webview is None:
                self.open_browser()
            else:
                self.show_native()
            if not self.with_tray:
                break               # simple fenêtre (moteur lancé ailleurs) : la fermer, c'est quitter
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass

    def show_native(self) -> None:
        wv = self.webview
        width, height = window_size(wv)
        try:
            w = wv.create_window("JobHunter", self.url, width=width, height=height, min_size=(960, 600),
                                 text_select=True, zoomable=True)
            w.events.minimized += lambda: setattr(self, "minimized", True)
            w.events.restored += lambda: setattr(self, "minimized", False)
            w.events.maximized += lambda: setattr(self, "minimized", False)
            w.events.loaded += lambda: browser_comforts(w)
            self.window = w
            from app.config import get_settings
            storage = get_settings().data_dir / "fenetre"
            storage.mkdir(parents=True, exist_ok=True)
            wv.start(gui="edgechromium", private_mode=False, storage_path=str(storage),
                     icon=str(ICON) if ICON.exists() else None)
        except Exception:
            log.exception("La fenêtre JobHunter n'a pas pu s'ouvrir : passage au navigateur")
            self.webview = None
            self.open_browser()
        finally:
            self.window = None
            self.minimized = False


# ---------------------------------------------------------------- lancement

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="JobHunter : fenêtre et icône près de l'horloge")
    ap.add_argument("--cache", action="store_true", help="démarre sans ouvrir la fenêtre")
    ap.add_argument("--navigateur", action="store_true", help="ouvre dans un onglet du navigateur")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args(argv)
    url = f"http://localhost:{args.port}"

    # JobHunter tourne déjà : on montre ce qui existe, sans lancer un second moteur
    info = sante(args.port)
    if info:
        return show_existing(info, args, url)

    from app.run import build_server, port_busy, prepare, remove_pid, setup_logging, write_pid
    if port_busy(args.port):
        message_box(f"Le port {args.port} est déjà pris par un autre programme : JobHunter ne peut pas démarrer.\n"
                    "Redémarre l'ordinateur, ou ferme le programme qui l'utilise.")
        return 1
    setup_logging(console=sys.stdout is not None and "pythonw" not in os.path.basename(sys.executable).lower())
    prepare()
    server = build_server(args.port)
    t = threading.Thread(target=server.run, name="serveur", daemon=True)
    t.start()
    deadline = time.monotonic() + 120
    while not server.started and t.is_alive() and time.monotonic() < deadline:
        time.sleep(0.2)
    if not server.started:
        info = sante(args.port)
        if info:                         # lancé deux fois en même temps : l'autre a gagné
            return show_existing(info, args, url)
        message_box("JobHunter n'a pas pu démarrer. Le détail est dans data\\jobhunter.log ; "
                    "relance installer.bat si le problème continue.")
        return 1
    write_pid()
    log.info("Programme de bureau prêt (%s)", url)

    from app import bureau
    b = Bureau(args.port, load_webview())
    bureau.attach(b.request_open, b.toast)
    if args.navigateur:
        b.open_browser()
    try:
        b.run(open_window=not (args.cache or args.navigateur))
    finally:
        bureau.detach()
        server.should_exit = True
        t.join(20)
        remove_pid()
        log.info("JobHunter arrêté")
    return 0


def show_existing(info: dict, args, url: str) -> int:
    if args.cache:
        return 0
    if args.navigateur:
        webbrowser.open(url, new=2)
        return 0
    if info.get("bureau"):
        allow_foreground()
        try:
            httpx.post(f"http://{HOST}:{args.port}/bureau/afficher", timeout=5).raise_for_status()
            return 0
        except Exception as e:
            log.warning("La fenêtre existante ne répond pas : %s", e)
    # Moteur lancé sans programme de bureau (ancienne version encore en route) : simple fenêtre, sans icône
    Bureau(args.port, load_webview(), with_tray=False).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
