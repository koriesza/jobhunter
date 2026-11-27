"""Configuration centrale : variables d'environnement + fichiers YAML/JSON de config/."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # Base : SQLite par défaut pour tester sans Docker
    database_url: str = f"sqlite:///{ROOT / 'data' / 'jobhunter.db'}"
    host_database_url: str = ""   # Postgres du Docker vu depuis Windows (Agent 4)
    redis_url: str = "redis://localhost:6379/0"
    data_dir: Path = ROOT / "data"
    config_dir: Path = ROOT / "config"

    # LLM
    llm_provider: str = "mistral"
    llm_model_scorer: str = "mistral-small-latest"
    llm_model_writer: str = "mistral-large-latest"
    llm_fallback_model: str = ""   # utilisé si le modèle principal est saturé (503)
    llm_timeout_s: float = 90.0
    llm_max_retries: int = 3
    mistral_api_key: str = ""
    gemini_api_key: str = ""
    anthropic_api_key: str = ""
    ollama_base_url: str = "http://localhost:11434"

    # Notifications
    discord_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    dashboard_url: str = "http://localhost:8765"

    # Sourcer
    # Gmail : lecture des alertes (IMAP) + envoi des candidatures par email (SMTP)
    gmail_address: str = ""
    gmail_app_password: str = ""      # mot de passe d'application (16 lettres), PAS ton mot de passe Google
    imap_host: str = "imap.gmail.com"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    notify_by_email: bool = True      # notifications envoyées à ta propre adresse si Discord/Telegram absents

    france_travail_client_id: str = ""
    france_travail_client_secret: str = ""

    @property
    def output_dir(self) -> Path:
        p = self.data_dir / "output"
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()


def load_criteres() -> dict[str, Any]:
    """Charge criteres.yaml (tes critères, jamais envoyés sur GitHub), ou l'exemple s'il n'existe pas encore."""
    path = get_settings().config_dir / "criteres.yaml"
    if not path.exists():
        path = get_settings().config_dir / "criteres.example.yaml"
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_profil_raw() -> dict[str, Any]:
    """Charge profil_maitre.json, ou l'exemple s'il n'existe pas encore."""
    cfg = get_settings().config_dir
    path = cfg / "profil_maitre.json"
    if not path.exists():
        path = cfg / "profil_maitre.example.json"
    with path.open(encoding="utf-8") as f:
        return json.load(f)
