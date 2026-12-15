"""File de tâches et planning, dans le même programme que le dashboard (plus de Celery, de Redis ni de Docker).

* `@task` : une fonction appelable normalement, ou en arrière-plan avec `.delay(...)`. Une erreur de l'IA
  (quota atteint, modèle saturé) est réessayée plus tard, avec un délai qui double à chaque fois.
* `start()` : lance les threads de travail et le planning (alertes, pilote, relances, compte rendu…).
  Appelé au démarrage du dashboard. Un ordinateur éteint à 7 h 40 rattrape la collecte du jour au démarrage.

Modes (variable d'environnement JOBHUNTER_RUNTIME) :
  * « threads » : l'appli normale (démarré par `start()`) ;
  * « inline » : `.delay` exécute tout de suite dans le même thread (scripts en ligne de commande) ;
  * « off » : `.delay` est ignoré (tests du dashboard : rien ne part en arrière-plan).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
PARIS = ZoneInfo("Europe/Paris")

_executor: Optional[ThreadPoolExecutor] = None
_stop = threading.Event()
_scheduler: Optional[threading.Thread] = None
_timers: list[threading.Timer] = []
_lock = threading.Lock()


def mode() -> str:
    if _executor is not None:
        return "threads"
    return os.environ.get("JOBHUNTER_RUNTIME", "inline")


def submit(fn: Callable, *args: Any, **kwargs: Any) -> None:
    """Exécute `fn` en arrière-plan (ou tout de suite, ou pas du tout, selon le mode)."""
    m = mode()
    if m == "off":
        log.info("Tâche %s non lancée (mode off)", getattr(fn, "__name__", fn))
        return
    if m == "threads" and _executor is not None:
        _executor.submit(_guarded, fn, args, kwargs)
    else:
        _guarded(fn, args, kwargs)


def _guarded(fn: Callable, args: tuple, kwargs: dict) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 — une tâche en échec ne doit jamais arrêter les autres
        log.exception("Tâche %s en échec", getattr(fn, "__name__", fn))
        return None


def later(seconds: float, fn: Callable, *args: Any, **kwargs: Any) -> None:
    """Relance `fn` dans `seconds` secondes (réessais après une erreur de l'IA)."""
    if mode() != "threads":
        return                                   # hors appli (tests, scripts) : pas de réessai différé
    t = threading.Timer(seconds, submit, args=(fn, *args), kwargs=kwargs)
    t.daemon = True
    with _lock:
        _timers[:] = [x for x in _timers if x.is_alive()] + [t]
    t.start()


class Task:
    """Fonction utilisable directement (`f(x)` ou `f.run(x)`) ou en arrière-plan (`f.delay(x)`)."""

    def __init__(self, fn: Callable, retry_on: tuple = (), backoff: int = 60, max_retries: int = 3):
        self.fn, self.retry_on, self.backoff, self.max_retries = fn, retry_on, backoff, max_retries
        self.__name__ = fn.__name__
        self.__doc__ = fn.__doc__

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    run = __call__

    def delay(self, *args: Any, **kwargs: Any) -> None:
        submit(self._attempt, 0, args, kwargs)

    def _attempt(self, attempt: int, args: tuple, kwargs: dict) -> Any:
        try:
            return self.fn(*args, **kwargs)
        except self.retry_on as e:                               # type: ignore[misc]
            if attempt >= self.max_retries:
                log.error("%s : abandon après %d essais (%s)", self.__name__, attempt + 1, e)
                return None
            wait = self.backoff * 2 ** attempt
            log.warning("%s : %s — nouvel essai dans %d s", self.__name__, e, wait)
            later(wait, self._attempt, attempt + 1, args, kwargs)
            return None


def task(fn: Optional[Callable] = None, *, retry_on: tuple = (), backoff: int = 60, max_retries: int = 3):
    def wrap(f: Callable) -> Task:
        return Task(f, retry_on, backoff, max_retries)
    return wrap(fn) if fn is not None else wrap


# ───────────────────────── Planning ─────────────────────────

@dataclass
class Job:
    name: str
    fn: Callable[[], Any]
    minutes: Optional[set[int]] = None      # None = toutes les minutes
    hours: Optional[set[int]] = None        # None = toutes les heures
    catch_up: bool = False                  # quotidien : rattrapé au démarrage si l'heure est passée
    catch_up_slot: bool = False  # plusieurs fois par jour : rattrapé si le dernier créneau du jour a été manqué
    last: Optional[str] = field(default=None, repr=False)

    def due(self, local: datetime) -> bool:
        return (self.minutes is None or local.minute in self.minutes) and (self.hours is None or local.hour in self.hours)


def every(n: int, start: int = 0) -> set[int]:
    return set(range(start, 60, n))


COLLECTE = "collecte quotidienne"


def jobs() -> list[Job]:
    """Le planning (heure de Paris). Les tâches elles-mêmes vérifient leurs interrupteurs dans Réglages."""
    from app import quotas
    from app.worker import tasks as T
    heures = set(quotas.collecte_heures())
    return [
        Job(COLLECTE, T.source_all, {40}, heures,
            catch_up=len(heures) == 1, catch_up_slot=len(heures) > 1),
        Job("rattrapage des offres bloquées", T.process_pending, {15}),
        Job("alertes email", T.source_alerts, {5}, set(range(7, 22, 2))),
        Job("pilote automatique", T.autopilot_tick, every(10)),
        Job("formulaires employeurs", T.employer_links_tick, {45}),
        Job("réponses des recruteurs", T.inbox_tick, {35}, set(range(7, 22, 2)), catch_up_slot=True),
        Job("relances", T.relances_tick, every(30), set(range(8, 20))),
        Job("suivi des VIE", T.vie_tick, {10}, {9}, catch_up=True),
        Job("compte rendu", T.recap_tick, every(10)),
        Job("candidatures spontanées", T.spontaneous_tick, {20}, {8}, catch_up=True),
        Job("pistes de contact", T.contacts_tick, {25}, set(range(7, 23))),
        Job("mises à jour", T.maj_tick, {50}),            # chaque heure ; GitHub n'est interrogé qu'une fois par 20 h
    ]


def _state_path():
    from app.config import get_settings
    return get_settings().data_dir / "planning.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        _state_path().write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def catch_up_due(job: Job, local: datetime, state: dict) -> bool:
    """Tâche quotidienne dont l'heure est passée aujourd'hui sans qu'elle ait tourné (PC éteint à l'heure prévue)."""
    if not job.catch_up or not job.minutes or not job.hours:
        return False
    h, m = min(job.hours), min(job.minutes)
    return (local.hour, local.minute) > (h, m) and state.get(job.name) != local.strftime("%Y-%m-%d")


def missed_slot(job: Job, local: datetime, state: dict) -> bool:
    """Tâche à plusieurs créneaux par jour : rattrapée si le dernier créneau du jour a été manqué."""
    if not job.catch_up_slot or not job.minutes or not job.hours:
        return False
    passed = [(h, m) for h in job.hours for m in job.minutes if (h, m) <= (local.hour, local.minute)]
    if not passed:
        return False
    h, m = max(passed)
    return state.get(job.name, "") < f"{local:%Y-%m-%d} {h:02d}:{m:02d}"


def actualiser_collecte(job_list: Iterable[Job], local: datetime, state: dict) -> None:
    """Relit les heures de collecte pour appliquer un changement de criteres.yaml sans redémarrer."""
    from app import quotas
    job = next((j for j in job_list if j.name == COLLECTE), None)
    if job is None:
        return
    heures = set(quotas.collecte_heures())
    if heures == job.hours:
        return
    job.hours = heures
    job.catch_up = len(heures) == 1
    job.catch_up_slot = len(heures) > 1
    log.info("Planning : heures de collecte mises à jour (%s)", ", ".join(f"{h} h" for h in sorted(heures)))
    # Aligne le format du repère du jour pour éviter une relance immédiate après un changement de réglage
    today = local.strftime("%Y-%m-%d")
    if str(state.get(COLLECTE) or "")[:10] == today:
        state[COLLECTE] = today if job.catch_up else local.strftime("%Y-%m-%d %H:%M")
        _save_state(state)


def tick(job_list: Iterable[Job], local: datetime, state: dict, run: Callable[[Job], None]) -> None:
    """Une vérification du planning (appelée toutes les 20 s) : lance chaque tâche au plus une fois par minute."""
    key = local.strftime("%Y-%m-%d %H:%M")
    for job in job_list:
        if (job.due(local) or catch_up_due(job, local, state) or missed_slot(job, local, state)) and job.last != key:
            job.last = key
            if job.catch_up:
                state[job.name] = local.strftime("%Y-%m-%d")
                _save_state(state)
            elif job.catch_up_slot:
                state[job.name] = key
                _save_state(state)
            run(job)


def _loop(job_list: list[Job]) -> None:
    state = _load_state()
    while not _stop.is_set():
        try:
            local = datetime.now(PARIS)
            actualiser_collecte(job_list, local, state)
            tick(job_list, local, state, lambda j: submit(j.fn))
        except Exception:  # noqa: BLE001
            log.exception("Planning : erreur")
        _stop.wait(20)


def start(workers: int = 3, schedule: bool = True) -> None:
    """Démarre les threads de travail et le planning (une seule fois par programme)."""
    global _executor, _scheduler
    if os.environ.get("JOBHUNTER_RUNTIME") == "off":
        return
    heure = datetime.now(timezone.utc)
    with _lock:
        if _executor is not None:
            return
        _stop.clear()
        _executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jobhunter")
    if schedule:
        from app.worker import tasks
        submit(tasks.reprise_envois, heure)
        _scheduler = threading.Thread(target=_loop, args=(jobs(),), name="planning", daemon=True)
        _scheduler.start()
        try:
            from app import telegram_bot
            telegram_bot.demarrer(_stop)
        except Exception:  # noqa: BLE001 — un souci sur Telegram ne bloque jamais le démarrage
            log.exception("Écoute Telegram non démarrée")
    log.info("JobHunter : %d threads de travail, planning %s", workers, "actif" if schedule else "coupé")


def stop(wait: bool = False) -> None:
    global _executor
    _stop.set()
    with _lock:
        for t in _timers:
            t.cancel()
        _timers.clear()
        ex, _executor = _executor, None
    if ex is not None:
        ex.shutdown(wait=wait, cancel_futures=not wait)


def next_runs(now: Optional[datetime] = None, limit_minutes: int = 24 * 60) -> dict[str, datetime]:
    """Prochain passage de chaque tâche (affiché dans le wiki)."""
    local = (now or datetime.now(PARIS)).astimezone(PARIS).replace(second=0, microsecond=0)
    out: dict[str, datetime] = {}
    for job in jobs():
        t = local
        for _ in range(limit_minutes):
            t += timedelta(minutes=1)
            if job.due(t):
                out[job.name] = t
                break
    return out

