"""Configuration centrale : variables d'environnement + fichiers YAML/JSON de config/."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent

# Serveurs des boîtes mail courantes (app/mailbox.py). Outlook.com exige la connexion Microsoft (OAuth2).
MAIL_PRESETS: dict[str, dict[str, Any]] = {
    "gmail": {"imap_host": "imap.gmail.com", "imap_port": 993, "smtp_host": "smtp.gmail.com", "smtp_port": 587,
              "smtp_security": "starttls", "auth": "password"},
    "outlook": {"imap_host": "outlook.office365.com", "imap_port": 993, "smtp_host": "smtp-mail.outlook.com",
                "smtp_port": 587, "smtp_security": "starttls", "auth": "oauth_microsoft"},
    "autre": {"imap_host": "", "imap_port": 993, "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",
              "auth": "password"},
}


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
    llm_model_writer_fort: str = ""  # si toutes les réponses du modèle de rédaction sont refusées ; vide = aucun
    llm_fallback_model: str = ""     # accepte « modele » (même fournisseur) ou « fournisseur:modele » (ex. gemini:gemini-3.8-flash)
    llm_timeout_s: float = 90.0
    llm_max_retries: int = 3
    taches_paralleles: int = 8       # tâches de fond en même temps (notation, rédaction)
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

    # Boîte mail : lecture des alertes et des réponses (IMAP) + envoi des candidatures (SMTP). app/mailbox.py
    mail_provider: str = ""           # gmail, outlook ou autre
    mail_address: str = ""
    mail_password: str = ""           # Gmail : mot de passe d'application ; Outlook : inutile (connexion Microsoft)
    imap_host: str = ""               # vide = celui du fournisseur
    imap_port: int = 993
    smtp_host: str = ""
    smtp_port: int = 0                # 0 = celui du fournisseur
    smtp_security: str = ""           # starttls ou ssl ; vide = celui du fournisseur
    ms_client_id: str = ""            # Outlook : identifiant de l'application Microsoft (vide = celui de JobHunter)
    # Anciens noms (versions 2.5 et avant), renommés par app/migration.py ; encore lus s'ils restent dans .env
    gmail_address: str = ""
    gmail_app_password: str = ""
    notify_by_email: bool = True      # notifications envoyées à ta propre adresse si Discord/Telegram absents

    france_travail_client_id: str = ""
    jooble_api_key: str = ""          # fr.jooble.org/api/about (gratuit sur demande, 100 requêtes/jour)
    adzuna_app_id: str = ""           # developer.adzuna.com (payant) : offres françaises agrégées
    adzuna_app_key: str = ""
    france_travail_client_secret: str = ""
    firecrawl_api_key: str = ""       # firecrawl.dev : lecture des annonces Indeed (option, Réglages → Sources)
    monid_api_key: str = ""           # api.monid.ai : annonces Indeed/Jooble via Keenable et TinyFish (option, Réglages → Sources)

    @model_validator(mode="after")
    def _boite_mail(self) -> "Settings":
        """Anciens réglages GMAIL_* encore présents : repris. Serveurs vides : ceux du fournisseur."""
        if not self.mail_address and self.gmail_address:
            self.mail_address = self.gmail_address
            self.mail_password = self.mail_password or self.gmail_app_password
            self.mail_provider = self.mail_provider or "gmail"
        if not self.mail_provider and self.mail_address:
            domain = self.mail_address.rsplit("@", 1)[-1].lower()
            self.mail_provider = ("gmail" if domain in ("gmail.com", "googlemail.com") else
                                  "outlook" if domain.split(".")[0] in ("outlook", "hotmail", "live", "msn") else "autre")
        preset = MAIL_PRESETS.get(self.mail_provider or "gmail", MAIL_PRESETS["autre"])
        self.imap_host = self.imap_host or preset["imap_host"]
        self.smtp_host = self.smtp_host or preset["smtp_host"]
        self.smtp_port = self.smtp_port or preset["smtp_port"]
        self.smtp_security = self.smtp_security or preset["smtp_security"]
        return self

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


_yaml_cache: dict[str, tuple[tuple[int, int, int], Any]] = {}


def _lire_yaml(path: Path) -> Any:
    """Lit un YAML avec cache par empreinte (mtime, taille, ino) et copie profonde."""
    cle = str(path)
    try:
        st = path.stat()
    except OSError:
        _yaml_cache.pop(cle, None)
        raise
    empreinte = (st.st_mtime_ns, st.st_size, st.st_ino)
    entree = _yaml_cache.get(cle)
    if entree is not None and entree[0] == empreinte:
        return copy.deepcopy(entree[1])
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception:
        _yaml_cache.pop(cle, None)
        raise
    _yaml_cache[cle] = (empreinte, data)
    return copy.deepcopy(data)


def load_criteres() -> dict[str, Any]:
    path = get_settings().config_dir / "criteres.yaml"
    if not path.exists():
        from app import reglages
        reglages.creer_criteres_propre()      # premier lancement : fichier propre, rien de pré-rempli
    return _lire_yaml(path)


def criteres_exemple() -> dict[str, Any]:
    """Le fichier d'exemple (config/criteres.example.yaml) : ses listes = pas encore choisies par l'utilisateur."""
    path = get_settings().config_dir / "criteres.example.yaml"
    try:
        return _lire_yaml(path) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _choix_exemple_path() -> Path:
    return get_settings().data_dir / "choix_exemple.json"


def choix_exemple() -> dict[str, str]:
    """Choix déjà tranchés sur les valeurs du fichier d'exemple : {"postes_cibles": "garde"|"supprime", …}."""
    try:
        data = json.loads(_choix_exemple_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def enregistrer_choix_exemple(cle: str, valeur: str) -> None:
    p = _choix_exemple_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    choix = choix_exemple()
    choix[cle] = valeur
    p.write_text(json.dumps(choix, ensure_ascii=False), encoding="utf-8")


def postes_cibles_non_choisis(c: dict[str, Any]) -> bool:
    """True tant que l'utilisateur n'a validé aucun poste : liste vide, ou encore identique à celle de
    criteres.example.yaml sans choix explicite de la conserver. Aucune recherche ne part avec (sinon
    les annonces de l'exemple — ex. marketing — apparaîtraient dès la création du compte)."""
    vals = list(c.get("postes_cibles") or [])
    if not vals:
        return True
    ex = list(criteres_exemple().get("postes_cibles") or [])
    return vals == ex and choix_exemple().get("postes_cibles") != "garde"


def valeur_ou_exemple(valeurs: list, exemple: list, cle: str | None = None) -> tuple[list, list]:
    """(à afficher, placeholder). Valeurs identiques à l'exemple (non vides) et pas gardées exprès
    (choix_exemple()[cle] != "garde") -> ([], exemple). Sinon (valeurs, [])."""
    vals, ex = list(valeurs or []), list(exemple or [])
    if vals and ex and vals == ex and choix_exemple().get(cle) != "garde":
        return [], ex
    return vals, []


def exemple_en_attente(c: dict[str, Any]) -> bool:
    """postes_cibles encore identique à l'exemple et jamais tranché : proposer à l'utilisateur de
    garder ces valeurs ou de supprimer (repartir d'un fichier propre)."""
    vals = list(c.get("postes_cibles") or [])
    ex = list(criteres_exemple().get("postes_cibles") or [])
    return bool(vals) and vals == ex and "postes_cibles" not in choix_exemple()


def load_profil_raw() -> dict[str, Any]:
    """Charge profil_maitre.json, ou l'exemple s'il n'existe pas encore."""
    cfg = get_settings().config_dir
    path = cfg / "profil_maitre.json"
    if not path.exists():
        path = cfg / "profil_maitre.example.json"
    with path.open(encoding="utf-8") as f:
        return json.load(f)
