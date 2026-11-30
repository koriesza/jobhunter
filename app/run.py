"""Lance JobHunter : dashboard + tâches de fond + planning, en un seul programme (plus de Docker).

    .venv\\Scripts\\python.exe -m app.run          (moteur seul, journaux à l'écran : pour dépanner)

D'habitude on passe par le programme de bureau (JobHunter.exe → app.desktop), qui lance ce même
moteur avec la fenêtre et l'icône près de l'horloge.

Le dashboard écoute sur http://localhost:8765 (ton PC seulement). Les journaux vont dans data/jobhunter.log.
Si JobHunter tourne déjà, le second lancement s'arrête tout de suite.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
from logging.handlers import RotatingFileHandler

HOST = "127.0.0.1"
PORT = 8765


def port_busy(port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((HOST, port)) == 0


def setup_logging(console: bool) -> None:
    from app.config import get_settings
    data = get_settings().data_dir
    data.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [RotatingFileHandler(data / "jobhunter.log", maxBytes=2_000_000, backupCount=3,
                                                           encoding="utf-8")]
    if console and sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True,
                        format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def prepare() -> None:
    """Réglages communs à app.run et au programme de bureau (app.desktop), avant de lancer le serveur."""
    os.environ["JOBHUNTER_RUNTIME"] = "threads"
    if sys.platform == "win32":
        # Chromium (PDF, formulaires) est lancé depuis des threads : il lui faut la boucle « Proactor » de Windows
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())  # type: ignore[attr-defined]


def build_server(port: int = PORT):
    import uvicorn
    return uvicorn.Server(uvicorn.Config("app.api.main:app", host=HOST, port=port, log_config=None, access_log=False))


def write_pid() -> None:
    from app.config import get_settings
    (get_settings().data_dir / "jobhunter.pid").write_text(str(os.getpid()), encoding="utf-8")


def remove_pid() -> None:
    from app.config import get_settings
    try:
        (get_settings().data_dir / "jobhunter.pid").unlink()
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lance JobHunter")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args(argv)
    if port_busy(args.port):
        print(f"JobHunter (ou un autre programme) écoute déjà sur le port {args.port}.")
        return 0
    setup_logging(console=sys.stdout is not None and "pythonw" not in os.path.basename(sys.executable).lower())
    prepare()
    write_pid()
    try:
        build_server(args.port).run()
    finally:
        remove_pid()
    return 0


if __name__ == "__main__":
    sys.exit(main())
