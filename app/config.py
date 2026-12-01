"""Configuration centrale : variables d'environnement + fichiers YAML/JSON de config/."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # Base : un fichier SQLite dans data/ (plus de serveur Postgres ni de Docker)
    database_url: str = f"sqlite:///{ROOT / 'data' / 'jobhunter.db'}"
    host_database_url: str = ""   # ancienne base Postgres de Docker : lue une seule fois, pour le transfert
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
    openai_api_key: str = ""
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
    jooble_api_key: str = ""          # fr.jooble.org/api/about (gratuit sur demande, 100 requêtes/jour)
    adzuna_app_id: str = ""           # developer.adzuna.com (payant) : offres françaises agrégées
    adzuna_app_key: str = ""
    france_travail_client_secret: str = ""
    firecrawl_api_key: str = ""       # firecrawl.dev : lecture des annonces Indeed (option, Réglages → Sources)

    @property
    def output_dir(self) -> Path:
        p = self.data_dir / "output"
        p.mkdir(parents=True, exist_ok=True)
        return p


ENV_PATH = ROOT / ".env"
_settings_cache: dict[str, Any] = {"stamp": None, "value": None}


def _stamp(path: Path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def get_settings() -> Settings:
    """Relu automatiquement dès que .env change (onglet Réglages du dashboard) : aucun redémarrage."""
    path = ENV_PATH
    stamp = (str(path), _stamp(path))
    if _settings_cache["value"] is None or stamp != _settings_cache["stamp"]:
        _settings_cache["value"], _settings_cache["stamp"] = Settings(_env_file=path), stamp
    return _settings_cache["value"]


def _clear_settings() -> None:
    _settings_cache["value"] = None


get_settings.cache_clear = _clear_settings  # type: ignore[attr-defined]  (compatibilité avec l'ancien lru_cache)


def load_criteres() -> dict[str, Any]:
    path = get_settings().config_dir / "criteres.yaml"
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
