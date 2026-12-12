"""Client LLM unique, multi-fournisseurs, qui ne renvoie QUE des objets Pydantic validés.

Garantie de sortie JSON valide, en 3 couches :
  1. mode JSON natif du fournisseur (json_object / responseMimeType / tool forcé / format=schema)
     — OpenAI (ChatGPT) et Mistral : json_object
  2. validation Pydantic stricte (extra="forbid", bornes, Literal)
  3. validateur métier optionnel (ex : "ce bullet cite un chiffre absent du profil")
Si 2 ou 3 échoue, l'erreur exacte est renvoyée au modèle et on réessaie (max LLM_MAX_RETRIES).
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Callable, Optional, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
Validator = Callable[[BaseModel], list[str]]


class LLMError(RuntimeError):
    pass


class LLMInvalidOutput(LLMError):
    """Réponse refusée à chaque essai (schéma ou validateur). Contrairement à un quota atteint ou un modèle
    saturé, réessayer quelques minutes plus tard redonne la même réponse : la tâche n'est pas relancée."""


def transient(code: int) -> bool:
    """Panne passagère : quota (429) ou erreur du serveur (500-599, dont les 520-524 de Cloudflare)."""
    return code == 429 or 500 <= code <= 599


def error_detail(body: str) -> str:
    """Texte d'erreur lisible : une page HTML (page d'erreur Cloudflare…) est résumée par son titre."""
    body = (body or "").strip()
    if not re.match(r"(?is)\s*(<!doctype|<html|<!--|<head|<body)", body):
        return body[:300]
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    title = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    return f"page d'erreur du service ({title[:120]})" if title else "page d'erreur du service"


def _text(content) -> str:
    """Contenu d'un message : texte simple, ou liste de morceaux (réflexion + texte, chez Mistral)."""
    if isinstance(content, list):
        return "".join(c.get("text", "") if isinstance(c, dict) and c.get("type", "text") == "text" else
                       (c if isinstance(c, str) else "") for c in content)
    return content or ""


def extract_json(raw: str) -> str:
    """Récupère l'objet JSON même si le modèle l'a entouré de ```json ou de texte."""
    raw = _text(raw).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    if fence:
        return fence.group(1)
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("Aucun objet JSON trouvé dans la réponse")
    return raw[start : end + 1]


def schema_instructions(schema: type[BaseModel]) -> str:
    return (
        "\n\n# FORMAT DE SORTIE (OBLIGATOIRE)\n"
        "Réponds UNIQUEMENT avec un objet JSON valide conforme à ce JSON Schema. "
        "Aucun texte avant ou après, aucun bloc markdown, aucun commentaire, "
        "aucun champ supplémentaire, guillemets doubles uniquement.\n"
        f"{json.dumps(schema.model_json_schema(), ensure_ascii=False)}"
    )


_PROVIDERS = frozenset({"mistral", "gemini", "openai", "anthropic", "ollama"})


def cle_presente(provider: str, s: Settings) -> bool:
    """True si le fournisseur est connu et a sa clé API (« ollama » est local → True)."""
    key = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "openai": s.openai_api_key,
           "anthropic": s.anthropic_api_key, "ollama": "local"}.get((provider or "").lower(), "")
    return bool((key or "").strip())


def configured(s: Optional[Settings] = None) -> bool:
    """Une IA est-elle branchée ? (sinon JobHunter collecte les offres sans les noter ni rédiger)"""
    s = s or get_settings()
    return cle_presente(s.llm_provider, s)


class LLMClient:
    def __init__(self, model: str, provider: Optional[str] = None, settings: Optional[Settings] = None,
                 fort: Optional[str] = None):
        self.s = settings or get_settings()
        self.provider = (provider or self.s.llm_provider).lower()
        self._provider_initial = self.provider
        self.model = model
        self.fort = (fort or "").strip()
        self._fort_utilise = False
        self.http = httpx.Client(timeout=self.s.llm_timeout_s)

    @property
    def label(self) -> str:
        base = f"{self.provider}:{self.model}"
        return f"{base} + {self.fort}" if self._fort_utilise else base

    # ─────────────── API publique ───────────────

    def complete_json(
        self,
        system: str,
        user: str,
        schema: type[T],
        validate: Optional[Validator] = None,
        temperature: float = 0.2,
    ) -> T:
        try:
            return self._completer(system, user, schema, validate, temperature)
        except LLMInvalidOutput:
            if not self.fort or self.fort == self.model or self.provider != self._provider_initial:
                raise
            log.warning("%s refusé après %d essais, nouvel essai avec %s",
                        self.model, self.s.llm_max_retries, self.fort)
            prev_model = self.model
            self.model = self.fort
            try:
                res = self._completer(system, user, schema, validate, temperature)
            finally:
                if self.provider == self._provider_initial:
                    self.model = prev_model
            if self.provider == self._provider_initial:
                self._fort_utilise = True
            return res

    def _completer(
        self,
        system: str,
        user: str,
        schema: type[T],
        validate: Optional[Validator] = None,
        temperature: float = 0.2,
    ) -> T:
        system_full = system + schema_instructions(schema)
        messages: list[dict] = [{"role": "user", "content": user}]
        last_errors: list[str] = []

        for attempt in range(1, self.s.llm_max_retries + 1):
            raw = self._call_with_backoff(system_full, messages, schema, temperature)
            try:
                obj = schema.model_validate_json(extract_json(raw))
                errors = validate(obj) if validate else []
            except (ValidationError, ValueError) as e:
                errors = _format_errors(e)

            if not errors:
                if attempt > 1:
                    log.info("Sortie valide après %d essais (%s)", attempt, self.label)
                return obj

            last_errors = errors
            log.warning("Essai %d/%d invalide : %s", attempt, self.s.llm_max_retries, errors[:3])
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": (
                    "Ta réponse est rejetée pour ces raisons :\n- " + "\n- ".join(errors[:15]) +
                    "\nCorrige UNIQUEMENT ces points et renvoie l'objet JSON complet, rien d'autre."
                )},
            ]
        raise LLMInvalidOutput(f"Sortie invalide après {self.s.llm_max_retries} essais : {last_errors[:5]}")

    # ─────────────── Transport ───────────────

    def _secours(self) -> Optional[tuple[str, str]]:
        raw = (self.s.llm_fallback_model or "").strip()
        if not raw:
            return None
        if ":" in raw:
            head, rest = raw.split(":", 1)
            if head.lower() in _PROVIDERS:
                provider, model = head.lower(), rest.strip()
            else:
                provider, model = self.provider, raw
        else:
            provider, model = self.provider, raw
        if not model or (provider, model) == (self.provider, self.model):
            return None
        if provider != self.provider and not cle_presente(provider, self.s):
            return None
        return provider, model

    def _call_with_backoff(self, system, messages, schema, temperature) -> str:
        try:
            return self._call_retrying(system, messages, schema, temperature)
        except LLMError as e:
            fb = self._secours()
            m = re.search(r"HTTP (\d{3})", str(e))
            if fb and ((m and transient(int(m.group(1)))) or "injoignable" in str(e)):
                log.warning("%s ne répond plus, bascule sur le secours %s:%s", self.label, fb[0], fb[1])
                self.provider, self.model = fb
                return self._call_retrying(system, messages, schema, temperature)
            raise

    def _call_retrying(self, system, messages, schema, temperature) -> str:
        transport_max = 2 if self._secours() is not None else 4
        for i in range(4):
            try:
                return self._call(system, messages, schema, temperature)
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if transient(code) and i < 3:
                    wait = 2 ** (i + 1)
                    log.warning("HTTP %s chez %s, nouvel essai dans %ss", code, self.provider, wait)
                    time.sleep(wait)
                    continue
                raise LLMError(f"{self.provider} HTTP {code} : {error_detail(e.response.text)}") from e
            except httpx.TransportError as e:   # délai dépassé, connexion coupée : le modèle est surchargé
                if i < transport_max - 1:
                    wait = 2 ** (i + 1)
                    log.warning("%s ne répond pas (%s), nouvel essai dans %ss", self.provider, e.__class__.__name__, wait)
                    time.sleep(wait)
                    continue
                raise LLMError(f"{self.provider} injoignable : {e.__class__.__name__}") from e
        raise LLMError("Backoff épuisé")

    def _call(self, system: str, messages: list[dict], schema: type[BaseModel], temperature: float) -> str:
        fn = {
            "mistral": self._mistral,
            "gemini": self._gemini,
            "anthropic": self._anthropic,
            "openai": self._openai,
            "ollama": self._ollama,
        }.get(self.provider)
        if fn is None:
            raise LLMError(f"Fournisseur inconnu : {self.provider}")
        return fn(system, messages, schema, temperature)

    def _mistral(self, system, messages, schema, temperature) -> str:
        r = self.http.post(
            "https://api.mistral.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.s.mistral_api_key}"},
            json={
                "model": self.model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, *messages],
            },
        )
        r.raise_for_status()
        return _text(r.json()["choices"][0]["message"]["content"])

    def _openai(self, system, messages, schema, temperature) -> str:
        # Pas de `temperature` : les modèles GPT-5 et suivants raisonnent et la refusent (seule valeur admise : 1)
        r = self.http.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.s.openai_api_key}"},
            json={
                "model": self.model,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, *messages],
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    def _gemini(self, system, messages, schema, temperature) -> str:
        r = self.http.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self.s.gemini_api_key},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [
                    {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in messages
                ],
                "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
            },
        )
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]

    def _anthropic(self, system, messages, schema, temperature) -> str:
        # Outil forcé : la réponse EST l'input de l'outil, donc toujours du JSON
        r = self.http.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.s.anthropic_api_key, "anthropic-version": "2023-06-01"},
            json={
                "model": self.model,
                "max_tokens": 4096,
                "temperature": temperature,
                "system": system,
                "messages": messages,
                "tools": [{
                    "name": "sortie",
                    "description": "Renvoie le résultat structuré.",
                    "input_schema": schema.model_json_schema(),
                }],
                "tool_choice": {"type": "tool", "name": "sortie"},
            },
        )
        r.raise_for_status()
        block = next(b for b in r.json()["content"] if b["type"] == "tool_use")
        return json.dumps(block["input"], ensure_ascii=False)

    def _ollama(self, system, messages, schema, temperature) -> str:
        r = self.http.post(
            f"{self.s.ollama_base_url.rstrip('/')}/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "format": schema.model_json_schema(),   # sortie contrainte par le schéma
                "options": {"temperature": temperature},
                "messages": [{"role": "system", "content": system}, *messages],
            },
        )
        r.raise_for_status()
        return r.json()["message"]["content"]


def _format_errors(e: Exception) -> list[str]:
    if isinstance(e, ValidationError):
        return [f"{'.'.join(str(p) for p in err['loc'])} : {err['msg']}" for err in e.errors()]
    return [str(e)]
