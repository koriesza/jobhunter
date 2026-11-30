"""Lien entre le moteur de JobHunter et le programme de bureau (fenêtre + icône près de l'horloge).

Le programme de bureau (app.desktop) s'y branche au démarrage. Sans lui (tests, `python -m app.run`),
tout ici est sans effet : show() répond False et toast() ne fait rien.

Les notifications Windows sont regroupées : plusieurs messages qui arrivent ensemble (une collecte
qui qualifie 6 offres d'un coup) donnent une seule bulle « 6 nouveautés » au lieu de 6 bulles.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable, Optional

log = logging.getLogger(__name__)

TITLE_MAX = 63      # limites des bulles Windows
BODY_MAX = 255

_show: Optional[Callable[[], None]] = None
_toaster: Optional["Toaster"] = None


def split(text: str) -> tuple[str, str]:
    """Titre = première ligne ; texte = la suite, sans les liens (inutiles dans une bulle)."""
    lines = [ln.strip() for ln in (text or "").strip().splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("http://", "https://"))]
    if not lines:
        return "JobHunter", ""
    return _cut(lines[0], TITLE_MAX), _cut(" ".join(lines[1:]), BODY_MAX)


def combine(items: list[tuple[str, str]]) -> tuple[str, str]:
    """Plusieurs notifications arrivées ensemble → une seule bulle."""
    if len(items) == 1:
        return items[0]
    body = "\n".join(f"• {t}" for t, _ in items[:5])
    if len(items) > 5:
        body += f"\n… et {len(items) - 5} autre(s) dans JobHunter"
    return f"JobHunter : {len(items)} nouveautés", _cut(body, BODY_MAX)


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


class Toaster:
    """Affiche les bulles une par une : attend `wait` s pour regrouper, et laisse `gap` s entre deux bulles."""

    def __init__(self, send: Callable[[str, str], None], wait: float = 4.0, gap: float = 8.0):
        self.send, self.wait, self.gap = send, wait, gap
        self.q: "queue.Queue[Optional[tuple[str, str]]]" = queue.Queue()
        self._t = threading.Thread(target=self._loop, name="bulles", daemon=True)
        self._t.start()

    def put(self, title: str, body: str) -> None:
        self.q.put((title, body))

    def close(self) -> None:
        self.q.put(None)

    def _loop(self) -> None:
        while True:
            first = self.q.get()
            if first is None:
                return
            items = [first]
            end = time.monotonic() + self.wait
            while (left := end - time.monotonic()) > 0:
                try:
                    nxt = self.q.get(timeout=left)
                except queue.Empty:
                    break
                if nxt is None:
                    return
                items.append(nxt)
            try:
                self.send(*combine(items))
            except Exception as e:  # une bulle ratée ne doit jamais gêner le reste
                log.warning("Notification Windows non affichée : %s", e)
            time.sleep(self.gap)


def attach(show: Callable[[], None], send_toast: Optional[Callable[[str, str], None]] = None, **toaster_opts) -> None:
    global _show, _toaster
    _show = show
    _toaster = Toaster(send_toast, **toaster_opts) if send_toast else None


def detach() -> None:
    global _show, _toaster
    if _toaster:
        _toaster.close()
    _show, _toaster = None, None


def active() -> bool:
    return _show is not None


def show() -> bool:
    """Affiche la fenêtre JobHunter (appelé quand on relance JobHunter alors qu'il tourne déjà)."""
    if _show is None:
        return False
    _show()
    return True


def toast(text: str) -> None:
    if _toaster is not None:
        _toaster.put(*split(text))
