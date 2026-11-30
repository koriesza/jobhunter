"""Données de la page Wiki : l'état réel de TA configuration, lu à chaque affichage.

Aucun secret n'est affiché : pour les clés et mots de passe du .env, on dit seulement s'ils sont remplis.
"""
from __future__ import annotations

from typing import Any

from app import features
from app.config import get_settings, load_criteres, load_profil_raw


def _check(ok: bool, yes: str, no: str, level: str = "stop") -> dict:
    return {"ok": ok, "text": yes if ok else no, "tone": "done" if ok else level}


def wiki_context() -> dict[str, Any]:
    s = get_settings()
    try:
        c = load_criteres() or {}
    except Exception as e:  # noqa: BLE001  un YAML cassé doit s'afficher, pas faire planter la page
        c, yaml_error = {}, str(e)
    else:
        yaml_error = None
    try:
        raw = load_profil_raw()
    except Exception:  # noqa: BLE001
        raw = {}

    ident = raw.get("identite") or {}
    is_example = ident.get("email", "").endswith("exemple@mail.fr") or ident.get("nom", "") == "Exemple"
    profil_valide = raw.get("valide") is True and not is_example
    auto = c.get("envoi_automatique") or {}
    src = c.get("sourcing") or {}
    alerts = c.get("alertes_email") or {}

    key_by_provider = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "openai": s.openai_api_key,
                       "anthropic": s.anthropic_api_key, "ollama": "local"}
    gmail = bool(s.gmail_address and s.gmail_app_password)
    notif = ("Discord" if s.discord_webhook_url else "") or ("Telegram" if s.telegram_bot_token and s.telegram_chat_id else "") \
        or ("email (ta propre adresse Gmail)" if s.notify_by_email and gmail else "")

    if auto.get("actif") and profil_valide:
        mode = _check(False, "", "Envoi automatique ACTIF : les offres qui remplissent les conditions partent sans clic, "
                      f"après {auto.get('delai_annulation_minutes', 120)} min pour annuler.", "gate")
    elif auto.get("actif"):
        mode = _check(True, "Rien ne part sans ton clic : l'envoi automatique est activé dans criteres.yaml, mais "
                      "bloqué tant que ton profil n'a pas « \"valide\": true ».", "")
    else:
        mode = _check(True, "Rien ne part sans ton clic : envoi automatique désactivé (actif: false).", "")

    status = [
        ("Envoi des candidatures", mode),
        ("Profil", _check(profil_valide, "Profil validé (« \"valide\": true »)",
                          "Profil d'exemple utilisé" if is_example else "Profil pas encore validé (« \"valide\": false »)",
                          "gate")),
        ("IA (LLM)", _check(bool(key_by_provider.get(s.llm_provider)),
                            f"{s.llm_provider} — notation : {s.llm_model_scorer}, rédaction : {s.llm_model_writer}",
                            f"{s.llm_provider} choisi mais clé API vide dans .env")),
        ("Gmail (alertes + envoi par email)", _check(gmail, f"Connecté : {s.gmail_address}",
                                                     "GMAIL_ADDRESS ou GMAIL_APP_PASSWORD vide dans .env")),
        ("Notifications", _check(bool(notif), notif, "Aucun canal : remplis Discord, Telegram ou Gmail dans .env", "gate")),
        ("Lecture des alertes email", _check(bool(alerts.get("actif")), "Activée, toutes les 2 h de 7 h à 21 h",
                                             "Désactivée (alertes_email.actif: false)", "gate")),
        ("Veille des pages carrières", _check(features.enabled("pages_carrieres", c), "Activée, chaque matin à 7 h 40",
                                              "Coupée (Réglages → Fonctionnalités)", "gate")),
        ("Rédaction du CV et de la lettre", _check(features.enabled("redaction", c), "Automatique pour chaque offre qualifiée",
                                                   "À la demande, depuis la fiche de l'offre", "gate")),
    ]
    if not features.enabled("notifications", c):
        status = [(k, v) if k != "Notifications" else (k, _check(False, "", "Coupées (Réglages → Fonctionnalités)", "gate"))
                  for k, v in status]

    try:
        from app.agents.ats_boards import Cache
        cache = Cache()
        followed = sorted(({"nom": e.get("nom"), "ats": e.get("ats"), "slug": e.get("slug"), "le": (e.get("verifie_le") or "")[:10]}
                           for e in cache.data.values() if e.get("ats")), key=lambda e: (e["nom"] or "").lower())
        not_found = sorted(e.get("nom") or "" for e in cache.data.values() if not e.get("ats"))
    except Exception:  # noqa: BLE001
        followed, not_found = [], []

    return {
        "c": c, "yaml_error": yaml_error, "status": status, "auto": auto, "src": src, "alerts": alerts,
        "profil_valide": profil_valide, "followed": followed, "not_found": not_found,
        "poids": (c.get("scoring") or {}).get("poids") or {},
        "env": [
            ("LLM_PROVIDER", s.llm_provider, "mistral, gemini, openai (ChatGPT), anthropic ou ollama"),
            ("LLM_MODEL_SCORER / LLM_MODEL_WRITER", f"{s.llm_model_scorer} / {s.llm_model_writer}",
             "Modèle léger pour noter (beaucoup d'appels), modèle fort pour rédiger"),
            ("MISTRAL_API_KEY · GEMINI_API_KEY · OPENAI_API_KEY · ANTHROPIC_API_KEY",
             ", ".join(n for n, v in (("Mistral", s.mistral_api_key), ("Gemini", s.gemini_api_key),
                                      ("OpenAI", s.openai_api_key), ("Anthropic", s.anthropic_api_key)) if v) or "aucune",
             "Seule la clé du fournisseur choisi est utilisée"),
            ("GMAIL_ADDRESS · GMAIL_APP_PASSWORD", "remplis" if gmail else "vides",
             "Mot de passe d'application Google (16 lettres), jamais ton vrai mot de passe"),
            ("DISCORD_WEBHOOK_URL · TELEGRAM_*", notif or "vides", "Notifications : brouillon prêt, envoi programmé, erreur"),
            ("NOTIFY_BY_EMAIL", "oui" if s.notify_by_email else "non", "Notifications par email si ni Discord ni Telegram"),
            ("DASHBOARD_URL", s.dashboard_url, "Adresse mise dans les liens des notifications"),
            ("FRANCE_TRAVAIL_CLIENT_ID / SECRET", "remplis" if s.france_travail_client_id else "vides",
             "Inutile pour l'instant : l'API n'est plus en libre-service"),
        ],
    }
