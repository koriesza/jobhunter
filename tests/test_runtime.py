"""Planificateur intégré (remplace Celery et Redis)."""
from datetime import datetime

from app.llm import LLMError
from app.worker import runtime
from app.worker.runtime import PARIS, Job, Task, catch_up_due, tick


def test_planning_une_fois_par_minute():
    runs = []
    jobs = [Job("pilote", lambda: None, runtime.every(10)), Job("collecte", lambda: None, {40}, {7})]
    state = {}
    t = datetime(2026, 12, 1, 7, 40, 5, tzinfo=PARIS)
    tick(jobs, t, state, lambda j: runs.append(j.name))
    tick(jobs, t.replace(second=45), state, lambda j: runs.append(j.name))     # même minute : rien de plus
    assert sorted(runs) == ["collecte", "pilote"]
    tick(jobs, datetime(2026, 12, 1, 7, 41, tzinfo=PARIS), state, lambda j: runs.append(j.name))
    assert len(runs) == 2


def test_rattrapage_si_pc_eteint_a_l_heure(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "_state_path", lambda: tmp_path / "planning.json")
    job = Job("collecte", lambda: None, {40}, {7}, catch_up=True)
    state = {}
    midi = datetime(2026, 12, 1, 12, 3, tzinfo=PARIS)
    assert catch_up_due(job, midi, state)
    runs = []
    tick([job], midi, state, lambda j: runs.append(1))
    tick([job], midi.replace(minute=30), state, lambda j: runs.append(1))       # déjà fait aujourd'hui
    assert runs == [1] and state["collecte"] == "2026-12-01"
    assert not catch_up_due(job, datetime(2026, 12, 2, 6, 0, tzinfo=PARIS), state)   # demain, avant l'heure


def test_tache_directe_et_reessai(monkeypatch):
    calls = []

    def f(x):
        calls.append(x)
        if len(calls) == 1:
            raise LLMError("quota")
        return x * 2

    t = Task(f, retry_on=(LLMError,), backoff=1)
    import pytest
    with pytest.raises(LLMError):                       # appel direct : l'erreur remonte normalement
        t.run(3)
    calls.clear()
    later = []
    monkeypatch.setattr(runtime, "later", lambda s, fn, *a, **k: later.append((s, fn, a)))
    monkeypatch.setenv("JOBHUNTER_RUNTIME", "inline")
    t.delay(5)
    assert calls == [5] and later and later[0][0] == 1           # échec : réessai programmé
    s, fn, a = later[0]
    assert fn(*a) == 10                                            # le réessai réussit


def test_mode_off_ne_lance_rien(monkeypatch):
    monkeypatch.setenv("JOBHUNTER_RUNTIME", "off")
    calls = []
    Task(lambda: calls.append(1)).delay()
    assert calls == []


def test_planning_complet():
    jobs = runtime.jobs()
    noms = [j.name for j in jobs]
    assert "collecte quotidienne" in noms and "compte rendu" in noms and "mises à jour" in noms and "suivi des VIE" in noms and len(noms) == 12
    assert "pistes de contact" in noms
    collecte = next(j for j in jobs if j.name == "collecte quotidienne")
    assert collecte.minutes == {40} and collecte.hours == {7}
    assert collecte.catch_up is True and collecte.catch_up_slot is False
    prochains = runtime.next_runs(datetime(2026, 12, 1, 7, 0, tzinfo=PARIS))
    assert prochains["collecte quotidienne"].strftime("%H:%M") == "07:40"


def test_collecte_horaire_plusieurs_heures(monkeypatch):
    from app import quotas
    monkeypatch.setattr(quotas, "collecte_heures", lambda c=None: [7, 8, 9])
    collecte = next(j for j in runtime.jobs() if j.name == "collecte quotidienne")
    assert collecte.minutes == {40}
    assert collecte.hours == {7, 8, 9}
    assert collecte.catch_up_slot is True
    assert collecte.catch_up is False
    prochains = runtime.next_runs(datetime(2026, 12, 1, 8, 0, tzinfo=PARIS))
    assert prochains["collecte quotidienne"].strftime("%H:%M") == "08:40"


def test_delai_depasse_chez_l_ia_devient_reessayable(monkeypatch):
    """Un fournisseur qui ne répond pas (ReadTimeout) donne une LLMError : la tâche est réessayée plus tard."""
    import httpx
    import pytest
    from app import llm as L
    c = L.LLMClient(model="m", provider="mistral")
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise httpx.ReadTimeout("trop long")
    monkeypatch.setattr(c, "_call", boom)
    with pytest.raises(LLMError, match="injoignable"):
        c._call_retrying("s", [], None, 0)
    assert len(calls) == 4


def test_modele_de_secours_si_le_principal_ne_repond_pas(monkeypatch):
    import httpx
    from app import llm as L
    c = L.LLMClient(model="gros", provider="mistral")
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(c.s, "llm_fallback_model", "petit", raising=False)
    used = []

    def call(*a, **k):
        used.append(c.model)
        if c.model == "gros":
            raise httpx.ReadTimeout("trop long")
        return "{}"
    monkeypatch.setattr(c, "_call", call)
    assert c._call_with_backoff("s", [], None, 0) == "{}" and used[-1] == "petit"


def test_actualiser_collecte_sans_redemarrer(monkeypatch, tmp_path):
    from app import quotas

    state_file = tmp_path / "planning.json"
    monkeypatch.setattr(runtime, "_state_path", lambda: state_file)
    heures_cfg = [7]
    monkeypatch.setattr(quotas, "collecte_heures", lambda c=None: list(heures_cfg))

    t_1405 = datetime(2026, 12, 1, 14, 5, tzinfo=PARIS)
    t_1940 = datetime(2026, 12, 1, 19, 40, tzinfo=PARIS)

    # 1. [7] -> [7, 13, 19] à 14 h 05, collecte faite le matin : rien à 14 h 05, part à 19 h 40
    job = Job(runtime.COLLECTE, lambda: None, {40}, {7}, catch_up=True, catch_up_slot=False, last="2026-12-01 07:40")
    state = {runtime.COLLECTE: "2026-12-01"}
    runs: list[str] = []
    heures_cfg[:] = [7, 13, 19]
    runtime.actualiser_collecte([job], t_1405, state)
    assert job.hours == {7, 13, 19} and job.catch_up is False and job.catch_up_slot is True
    assert job.last == "2026-12-01 07:40"
    assert state[runtime.COLLECTE] == "2026-12-01 14:05"
    tick([job], t_1405, state, lambda j: runs.append("14:05"))
    assert runs == []
    tick([job], t_1940, state, lambda j: runs.append("19:40"))
    assert runs == ["19:40"]

    # 2. [7, 13] -> [7] à 14 h 05, collecte faite : rien ne part
    job2 = Job(runtime.COLLECTE, lambda: None, {40}, {7, 13}, catch_up=False, catch_up_slot=True)
    state2 = {runtime.COLLECTE: "2026-12-01 13:40"}
    runs2: list[str] = []
    heures_cfg[:] = [7]
    runtime.actualiser_collecte([job2], t_1405, state2)
    assert job2.hours == {7} and job2.catch_up is True and job2.catch_up_slot is False
    assert state2[runtime.COLLECTE] == "2026-12-01"
    tick([job2], t_1405, state2, lambda j: runs2.append("14:05"))
    assert runs2 == []

    # 3. [18] -> [9] à 14 h 05, pas de collecte aujourd'hui : rattrapage normal
    job3 = Job(runtime.COLLECTE, lambda: None, {40}, {18}, catch_up=True, catch_up_slot=False)
    state3 = {runtime.COLLECTE: "2026-11-30"}
    runs3: list[str] = []
    heures_cfg[:] = [9]
    runtime.actualiser_collecte([job3], t_1405, state3)
    assert state3[runtime.COLLECTE] == "2026-11-30"
    tick([job3], t_1405, state3, lambda j: runs3.append("rattrapage"))
    assert runs3 == ["rattrapage"]

    # 4. Heures inchangées : state et tâche intacts
    job4 = Job(runtime.COLLECTE, lambda: None, {40}, {9}, catch_up=True, catch_up_slot=False, last="2026-12-01 09:40")
    state4 = {runtime.COLLECTE: "2026-12-01"}
    state_file.unlink(missing_ok=True)
    runtime.actualiser_collecte([job4], t_1405, state4)
    assert job4.hours == {9} and job4.catch_up is True and job4.catch_up_slot is False
    assert job4.last == "2026-12-01 09:40" and state4 == {runtime.COLLECTE: "2026-12-01"}
    assert not state_file.exists()
