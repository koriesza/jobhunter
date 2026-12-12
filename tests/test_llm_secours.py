"""Secours multi-fournisseur, modèle fort en relais et réglages associés (aucun appel réseau)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

import app.llm as llm_mod
from app.config import get_settings
from app.llm import LLMClient, LLMError, LLMInvalidOutput, cle_presente, configured


class _Out(BaseModel):
    ok: bool


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _: None)


def test_secours_autre_fournisseur_apres_deux_timeouts(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_fallback_model": "gemini:g",
        "mistral_api_key": "k-mistral",
        "gemini_api_key": "k-gemini",
    })
    client = LLMClient(model="m-rapide", settings=s)
    calls: list[tuple[str, str]] = []

    def fake_mistral(system, messages, schema, temperature):
        calls.append((client.provider, client.model))
        raise httpx.ReadTimeout("trop lent")

    def fake_gemini(system, messages, schema, temperature):
        calls.append((client.provider, client.model))
        return json.dumps({"ok": True})

    monkeypatch.setattr(client, "_mistral", fake_mistral)
    monkeypatch.setattr(client, "_gemini", fake_gemini)

    res = client.complete_json("sys", "demande", _Out)
    assert res == _Out(ok=True)
    assert calls == [("mistral", "m-rapide"), ("mistral", "m-rapide"), ("gemini", "g")]
    assert client.label == "gemini:g"


def test_secours_sans_cle_pas_de_bascule(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_fallback_model": "gemini:g",
        "mistral_api_key": "k-mistral",
        "gemini_api_key": "",
    })
    client = LLMClient(model="m-rapide", settings=s)
    calls: list[tuple[str, str]] = []

    def fake_mistral(system, messages, schema, temperature):
        calls.append((client.provider, client.model))
        raise httpx.ReadTimeout("trop lent")

    def fake_gemini(system, messages, schema, temperature):
        raise AssertionError("Gemini ne doit pas être appelé sans clé")

    monkeypatch.setattr(client, "_mistral", fake_mistral)
    monkeypatch.setattr(client, "_gemini", fake_gemini)

    with pytest.raises(LLMError):
        client.complete_json("sys", "demande", _Out)

    assert calls == [("mistral", "m-rapide")] * 4
    assert client.label == "mistral:m-rapide"


def test_secours_meme_fournisseur_et_ollama_avec_deux_points(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_fallback_model": "petit",
        "mistral_api_key": "k-mistral",
    })
    client = LLMClient(model="grand", settings=s)
    calls: list[tuple[str, str]] = []

    def fake_call(system, messages, schema, temperature):
        calls.append((client.provider, client.model))
        if client.model == "grand":
            raise httpx.ReadTimeout("saturé")
        return json.dumps({"ok": True})

    monkeypatch.setattr(client, "_call", fake_call)

    res = client.complete_json("sys", "demande", _Out)
    assert res == _Out(ok=True)
    assert calls == [("mistral", "grand"), ("mistral", "grand"), ("mistral", "petit")]
    assert client.label == "mistral:petit"

    s_ollama = get_settings().model_copy(update={
        "llm_provider": "ollama",
        "llm_fallback_model": "llama3:8b",
    })
    c_ollama = LLMClient(model="qwen2.5:14b", provider="ollama", settings=s_ollama)
    assert c_ollama._secours() == ("ollama", "llama3:8b")
    assert cle_presente("ollama", s_ollama) is True
    assert cle_presente("inconnu", s_ollama) is False
    assert configured(s_ollama) is True


def test_modele_fort_prend_le_relais_apres_trois_refus(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_max_retries": 3,
        "llm_fallback_model": "",
        "mistral_api_key": "k-mistral",
    })
    client = LLMClient(model="rapide", settings=s, fort="fort")
    calls: list[tuple[str, list[dict]]] = []

    def fake_call(system, messages, schema, temperature):
        calls.append((client.model, [dict(m) for m in messages]))
        if client.model == "rapide":
            return json.dumps({"ok": False})
        return json.dumps({"ok": True})

    monkeypatch.setattr(client, "_call", fake_call)

    res = client.complete_json("sys", "demande initiale", _Out, validate=lambda o: [] if o.ok else ["refusé"])
    assert res == _Out(ok=True)
    assert [m for m, _ in calls] == ["rapide", "rapide", "rapide", "fort"]
    assert calls[3][1] == [{"role": "user", "content": "demande initiale"}]
    assert client.model == "rapide"
    assert client.label == "mistral:rapide + fort"
    assert "rapide" in client.label and "fort" in client.label


def test_sans_modele_fort_echoue_apres_trois_essais(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_max_retries": 3,
        "llm_fallback_model": "",
        "mistral_api_key": "k-mistral",
    })
    client = LLMClient(model="rapide", settings=s)
    calls: list[str] = []

    def fake_call(system, messages, schema, temperature):
        calls.append(client.model)
        return json.dumps({"ok": False})

    monkeypatch.setattr(client, "_call", fake_call)

    with pytest.raises(LLMInvalidOutput):
        client.complete_json("sys", "demande", _Out, validate=lambda o: [] if o.ok else ["refusé"])

    assert calls == ["rapide", "rapide", "rapide"]
    assert client.label == "mistral:rapide"


def test_modele_fort_refuse_aussi_remet_modele_rapide(monkeypatch):
    s = get_settings().model_copy(update={
        "llm_provider": "mistral",
        "llm_max_retries": 3,
        "llm_fallback_model": "",
        "mistral_api_key": "k-mistral",
    })
    client = LLMClient(model="rapide", settings=s, fort="fort")
    calls: list[str] = []

    def fake_call(system, messages, schema, temperature):
        calls.append(client.model)
        return json.dumps({"ok": False})

    monkeypatch.setattr(client, "_call", fake_call)

    with pytest.raises(LLMInvalidOutput):
        client.complete_json("sys", "demande", _Out, validate=lambda o: [] if o.ok else ["refusé"])

    assert calls == ["rapide", "rapide", "rapide", "fort", "fort", "fort"]
    assert client.model == "rapide"
    assert client.label == "mistral:rapide"


def test_page_reglages_contient_llm_model_writer_fort():
    from app.api.main import app

    r = TestClient(app).get("/reglages")
    assert r.status_code == 200
    assert 'name="LLM_MODEL_WRITER_FORT"' in r.text


def test_lifespan_demarre_avec_taches_paralleles(monkeypatch):
    from app import migration
    from app.api import main as main_mod
    from app.worker import runtime, tasks

    seen: dict = {}
    base = get_settings()
    monkeypatch.setattr(main_mod, "init_db", lambda: None)
    monkeypatch.setattr(migration, "migrer_env", lambda path: False)
    monkeypatch.setattr(migration, "migrer_criteres", lambda: False)
    monkeypatch.setattr(main_mod, "get_settings", lambda: base.model_copy(update={"taches_paralleles": 6}))
    monkeypatch.setattr(runtime, "start", lambda workers=3, schedule=True: seen.update(workers=workers))
    monkeypatch.setattr(runtime, "stop", lambda wait=False: None)
    monkeypatch.setattr(tasks.zone_tick, "delay", lambda *a, **kw: None)

    async def _run():
        async with main_mod.lifespan(main_mod.app):
            pass

    asyncio.run(_run())
    assert seen["workers"] == 6
