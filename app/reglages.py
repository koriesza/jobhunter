"""Onglet Réglages : lire et écrire .env, criteres.yaml et profil_maitre.json depuis le dashboard.

Principes :
  * chaque écriture est précédée d'une sauvegarde horodatée (data/sauvegardes_reglages/) ;
  * rien n'est écrit si la nouvelle version est invalide (YAML illisible, poids ≠ 100, profil incomplet…) ;
  * criteres.yaml garde ses commentaires (ruamel.yaml) ;
  * .env garde ses commentaires et l'ordre de ses lignes ; les secrets ne sont jamais renvoyés au navigateur ;
  * get_settings() et get_profile() relisent les fichiers dès qu'ils changent : aucun redémarrage.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from app import config as C
from app.config import get_settings

try:  # garde les commentaires de criteres.yaml
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
except ImportError:  # pragma: no cover — sans ruamel, on écrit quand même (sans les commentaires)
    YAML = None
    CommentedMap = CommentedSeq = None


class ReglageError(ValueError):
    """Valeur refusée : le message est affiché tel quel dans le dashboard."""


# ───────────────────────── Sauvegardes ─────────────────────────

KEEP_BACKUPS = 30
_BACKUP_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?_(\.env|criteres\.yaml|profil_maitre\.json)$")


def backup_dir() -> Path:
    d = get_settings().data_dir / "sauvegardes_reglages"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _backup(path: Path) -> None:
    if not path.exists():
        return
    d = backup_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target, n = d / f"{stamp}_{path.name}", 1
    while target.exists():
        target, n = d / f"{stamp}-{n}_{path.name}", n + 1
    shutil.copy2(path, target)
    old = sorted((p for p in d.iterdir() if p.name.endswith("_" + path.name)), key=lambda p: p.name, reverse=True)
    for p in old[KEEP_BACKUPS:]:
        try:
            p.unlink()
        except OSError:
            pass


def _write(path: Path, text: str, in_place: bool = False) -> None:
    """Écrit après sauvegarde. .env est écrit en place (pas de renommage) : un autre programme peut le tenir ouvert."""
    _backup(path)
    if not in_place:
        tmp = path.with_name(f".{path.name}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8", newline="\n")
            os.replace(tmp, path)
            return
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def list_backups(limit: int = 20) -> list[dict]:
    d = backup_dir()
    out = []
    for p in sorted(d.iterdir(), key=lambda p: p.name, reverse=True):
        if not _BACKUP_RE.match(p.name):
            continue
        stamp, name = p.name.split("_", 1)
        try:
            when = datetime.strptime(stamp[:15], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        out.append({"fichier": p.name, "nom": name, "quand": when})
        if len(out) >= limit:
            break
    return out


def restore_backup(fichier: str) -> str:
    if not _BACKUP_RE.match(fichier or ""):
        raise ReglageError("Sauvegarde introuvable")
    src = backup_dir() / fichier
    if not src.is_file():
        raise ReglageError("Sauvegarde introuvable")
    name = fichier.split("_", 1)[1]
    text = src.read_text(encoding="utf-8")
    if name == ".env":
        _write(C.ENV_PATH, text, in_place=True)
    elif name == "criteres.yaml":
        validate_criteres(_safe_load(text))
        _write(criteres_path(), text)
    else:
        save_profil(_json_load(text))
        return name
    return name


# ───────────────────────── Petits convertisseurs de formulaire ─────────────────────────

def lines(value: Optional[str]) -> list[str]:
    """Textarea « un élément par ligne » -> liste (lignes vides et doublons retirés, ordre gardé)."""
    seen, out = set(), []
    for raw in (value or "").replace("\r", "").split("\n"):
        item = raw.strip().strip(",").strip()
        if len(item) >= 2 and item[0] == item[-1] and item[0] in "\"'":
            item = item[1:-1].strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


def to_int(value: Any, label: str, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    try:
        n = int(str(value).strip().replace(" ", "").replace(" ", ""))
    except (TypeError, ValueError):
        raise ReglageError(f"{label} : nombre entier attendu (reçu « {value} »)") from None
    if lo is not None and n < lo or hi is not None and n > hi:
        bornes = f"entre {lo} et {hi}" if lo is not None and hi is not None else (f"≥ {lo}" if lo is not None else f"≤ {hi}")
        raise ReglageError(f"{label} : doit être {bornes} (reçu {n})")
    return n


def checked(form, name: str) -> bool:
    return str(form.get(name, "")).lower() in ("1", "on", "true", "oui", "yes")


# ───────────────────────── .env ─────────────────────────

LLM_PROVIDERS = ["mistral", "gemini", "openai", "anthropic", "ollama"]

# (clé, libellé, type, aide). type : text | secret | select | bool | int | float
ENV_FIELDS: list[tuple[str, str, str, str]] = [
    ("LLM_PROVIDER", "Fournisseur d'IA", "select", "openai = ChatGPT. Mistral est bon en français ; Ollama tourne sur ton PC, gratuit."),
    ("LLM_MODEL_SCORER", "Modèle de notation", "text", "Modèle léger : il note toutes les offres (beaucoup d'appels)."),
    ("LLM_MODEL_WRITER", "Modèle de rédaction", "text", "Il écrit les CV et lettres. Un modèle rapide suffit si un modèle fort prend le relais."),
    ("LLM_MODEL_WRITER_FORT", "Modèle de rédaction fort", "text", "Prend le relais si toutes les réponses du modèle de rédaction sont refusées. Vide = aucun."),
    ("LLM_FALLBACK_MODEL", "Modèle de secours", "text", "Utilisé si le modèle principal ne répond plus. Chez un autre fournisseur : gemini:gemini-3.8-flash. Vide = aucun."),
    ("MISTRAL_API_KEY", "Clé API Mistral", "secret", ""),
    ("GEMINI_API_KEY", "Clé API Gemini", "secret", ""),
    ("ANTHROPIC_API_KEY", "Clé API Anthropic", "secret", ""),
    ("OPENAI_API_KEY", "Clé API OpenAI (ChatGPT)", "secret", "Créée sur platform.openai.com/api-keys. Payante à l'usage, séparée de l'abonnement ChatGPT."),
    ("OLLAMA_BASE_URL", "Adresse d'Ollama", "text", "Ollama installé sur ce PC : http://localhost:11434"),
    ("LLM_TIMEOUT_S", "Délai max d'une réponse IA (s)", "float", ""),
    ("LLM_MAX_RETRIES", "Essais max si la réponse est invalide", "int", ""),
    ("MAIL_PROVIDER", "Fournisseur", "select",
     "gmail, outlook (Outlook.com, Hotmail, Live : connexion Microsoft) ou autre (serveurs ci-dessous)."),
    ("MAIL_ADDRESS", "Adresse email", "text", "Lit tes alertes emploi et les réponses, envoie tes candidatures."),
    ("MAIL_PASSWORD", "Mot de passe", "secret",
     "Gmail : mot de passe d'application (16 lettres, myaccount.google.com/apppasswords), jamais ton vrai mot de "
     "passe. Outlook : inutile, utilise « Se connecter avec Microsoft ». Autre : celui de ta boîte."),
    ("IMAP_HOST", "Serveur de lecture (IMAP)", "text", "Vide = celui de ton fournisseur."),
    ("IMAP_PORT", "Port IMAP", "port", "993 en général (SSL)."),
    ("SMTP_HOST", "Serveur d'envoi (SMTP)", "text", "Vide = celui de ton fournisseur."),
    ("SMTP_PORT", "Port SMTP", "port", "587 avec STARTTLS, 465 avec SSL. 0 = celui du fournisseur."),
    ("SMTP_SECURITY", "Sécurité de l'envoi", "select", "starttls (port 587) ou ssl (port 465)."),
    ("MS_CLIENT_ID", "Identifiant de l'application Microsoft", "text",
     "Outlook seulement. Vide = celui de JobHunter. Pour ta propre application Microsoft Entra : son "
     "« ID d'application (client) »."),
    ("NOTIFY_BY_EMAIL", "Notifications aussi par email (sur ta boîte mail)", "bool", ""),
    ("DISCORD_WEBHOOK_URL", "Webhook Discord", "secret", "Salon Discord > Modifier > Intégrations > Webhooks."),
    ("TELEGRAM_BOT_TOKEN", "Jeton du bot Telegram", "secret", ""),
    ("TELEGRAM_CHAT_ID", "Identifiant de conversation Telegram", "text", "Rempli tout seul par le bouton « Détecter », ci-dessous."),
    ("DASHBOARD_URL", "Adresse du dashboard dans les notifications", "text", ""),
    ("JOOBLE_API_KEY", "Jooble : clé d'API (France)", "secret",
     "Gratuite sur demande : formulaire sur fr.jooble.org/api/about, clé reçue par email. Une clé du site français "
     "(fr.jooble.org) : celle de jooble.org ne donne que des offres américaines. 100 requêtes par jour."),
    ("ADZUNA_APP_ID", "Adzuna : identifiant d'application", "text",
     "Payant (essai de 25 appels par mois, puis à partir de 8 £/mois) : compte sur developer.adzuna.com, puis « Dashboard » > « API Access Details ». Active la source dans Réglages > Sources."),
    ("ADZUNA_APP_KEY", "Adzuna : clé d'application", "secret", ""),
    ("FIRECRAWL_API_KEY", "Firecrawl : clé d'API (annonces Indeed et Jooble)", "secret",
     "Compte sur firecrawl.dev, puis « API Keys » ; la clé commence par fc-. Gratuit : 1 000 annonces lues par mois. "
     "Active ensuite « Indeed et Jooble : lire l'annonce complète » dans Réglages > Sources."),
    ("MONID_API_KEY", "Monid : clé d'API (annonces Indeed et Jooble)", "secret",
     "Compte sur app.monid.ai, puis « API keys » ; la clé commence par monid_. Seules les offres gratuites sont "
     "utilisées. Active ensuite « … avec Monid » dans Réglages > Sources."),
]
ENV_KEYS = {k for k, *_ in ENV_FIELDS}
SELECTS = {"LLM_PROVIDER": LLM_PROVIDERS, "MAIL_PROVIDER": ["gmail", "outlook", "autre"],
           "SMTP_SECURITY": ["starttls", "ssl"]}
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def read_env() -> dict[str, str]:
    if not C.ENV_PATH.exists():
        return {}
    from dotenv import dotenv_values  # fourni avec pydantic-settings
    return {k: (v or "") for k, v in dotenv_values(C.ENV_PATH).items()}


def _env_quote(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ReglageError("Une valeur du .env ne peut pas contenir de retour à la ligne")
    if value == "" or re.fullmatch(r"[A-Za-z0-9_@%+=:,./\-]*", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def update_env(changes: dict[str, str]) -> None:
    """Remplace les lignes KEY=… existantes (commentaires gardés), ajoute les clés absentes à la fin."""
    text = C.ENV_PATH.read_text(encoding="utf-8") if C.ENV_PATH.exists() else ""
    out, done = [], set()
    for line in text.splitlines():
        m = _ENV_LINE.match(line)
        if m and m.group(1) in changes:
            key = m.group(1)
            if key in done:          # doublon : on garde une seule ligne
                continue
            out.append(f"{key}={_env_quote(changes[key])}")
            done.add(key)
        else:
            out.append(line)
    missing = [k for k in changes if k not in done]
    if missing:
        if out and out[-1].strip():
            out.append("")
        out.append("# --- Ajouté depuis l'onglet Réglages du dashboard ---")
        out += [f"{k}={_env_quote(changes[k])}" for k in missing]
    _write(C.ENV_PATH, "\n".join(out) + "\n", in_place=True)
    get_settings.cache_clear()


# Serveurs de la boîte mail : vides = ceux du fournisseur (affichés en indication, jamais recopiés dans .env)
MAIL_SERVEURS = {"IMAP_HOST": "imap_host", "IMAP_PORT": "imap_port", "SMTP_HOST": "smtp_host",
                 "SMTP_PORT": "smtp_port", "SMTP_SECURITY": "smtp_security"}


def env_context() -> list[dict]:
    from app.config import MAIL_PRESETS
    values = read_env()
    s = get_settings()
    current = {k: str(getattr(s, k.lower(), "") if values.get(k) is None else values[k]) for k in ENV_KEYS}
    preset = MAIL_PRESETS.get(s.mail_provider, MAIL_PRESETS["autre"])
    for k in MAIL_SERVEURS:
        current[k] = values.get(k) or ""
    out = []
    for key, label, kind, hint in ENV_FIELDS:
        v = current.get(key, "")
        if kind == "bool":
            v = str(getattr(s, key.lower())).lower() in ("true", "1", "yes", "on")
        out.append({"key": key, "label": label, "kind": kind, "hint": hint,
                    "value": "" if kind == "secret" else v, "filled": bool(current.get(key)),
                    "options": SELECTS.get(key),
                    "placeholder": str(preset.get(MAIL_SERVEURS[key], "")) if key in MAIL_SERVEURS else ""})
    return out


def save_env_form(form) -> None:
    changes: dict[str, str] = {}
    for key, label, kind, _ in ENV_FIELDS:
        if kind == "secret":
            if checked(form, f"clear_{key}"):
                changes[key] = ""
            elif str(form.get(key, "")).strip():
                v = str(form.get(key)).strip()
                gmail = str(form.get("MAIL_PROVIDER", "")) == "gmail"
                changes[key] = v.replace(" ", "") if key == "MAIL_PASSWORD" and gmail else v
            continue                                  # champ vide = clé inchangée
        if kind == "bool":
            changes[key] = "true" if checked(form, key) else "false"
            continue
        v = str(form.get(key, "")).strip()
        if kind == "select" and v not in SELECTS[key] and not (key == "SMTP_SECURITY" and not v):
            raise ReglageError(f"{label} : choisis parmi {', '.join(SELECTS[key])}")
        if kind == "port":                            # vide = valeur par défaut (jamais « PORT= » dans .env)
            v = str(to_int(v, label, 0, 65535)) if v else str(C.Settings.model_fields[key.lower()].default)
        if kind == "int" and v:
            v = str(to_int(v, label, 1, 10))
        if kind == "float" and v:
            try:
                f = float(v.replace(",", "."))
            except ValueError:
                raise ReglageError(f"{label} : nombre attendu (reçu « {v} »)") from None
            if not 5 <= f <= 600:
                raise ReglageError(f"{label} : entre 5 et 600 secondes")
            v = f"{f:g}"
        if key in ("LLM_MODEL_SCORER", "LLM_MODEL_WRITER") and not v:
            raise ReglageError(f"{label} : ne peut pas être vide")
        if key == "MAIL_ADDRESS" and v and ("@" not in v or " " in v):
            raise ReglageError("Adresse email invalide")
        if key in MAIL_SERVEURS and kind != "port":       # un port vide n'est jamais écrit (voir plus haut)
            from app.config import MAIL_PRESETS
            preset = MAIL_PRESETS.get(str(form.get("MAIL_PROVIDER", "")), {})
            if v and v == str(preset.get(MAIL_SERVEURS[key], "")):
                v = ""                                # = celui du fournisseur : rien à retenir
        changes[key] = v
    # Une clé absente du fichier et laissée à sa valeur par défaut n'est pas ajoutée (fichier plus lisible)
    present = read_env()
    fields = C.Settings.model_fields
    defaults = {k: fields[k.lower()].default for k in changes if k.lower() in fields}
    for k in [k for k in changes if k not in present and k in defaults]:
        d = defaults[k]
        if changes[k] == "" or changes[k].lower() == str(d).lower() or (isinstance(d, float) and _same_float(changes[k], d)):
            del changes[k]
    update_env(changes)


def _same_float(v: str, d: float) -> bool:
    try:
        return float(v) == d
    except ValueError:
        return False


# ───────────────────────── criteres.yaml ─────────────────────────

def criteres_path() -> Path:
    return get_settings().config_dir / "criteres.yaml"


def _rt():
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _safe_load(text: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ReglageError(f"YAML illisible : {e}") from None


def validate_criteres(data: Any, autoriser_postes_vides: bool = False) -> None:
    if not isinstance(data, dict):
        raise ReglageError("criteres.yaml doit contenir des rubriques (postes_cibles:, scoring:, …)")
    poids = ((data.get("scoring") or {}).get("poids")) or {}
    if not isinstance(poids, dict) or not poids:
        raise ReglageError("Rubrique scoring.poids manquante")
    try:
        total = sum(int(v) for v in poids.values())
    except (TypeError, ValueError):
        raise ReglageError("Les poids de notation doivent être des nombres entiers") from None
    if total != 100:
        raise ReglageError(f"Les poids de notation doivent totaliser 100 (actuel : {total})")
    if not autoriser_postes_vides and not (data.get("postes_cibles") or []):
        raise ReglageError("Indique au moins un poste cible")


def _seq_like(old: Any, items: list) -> Any:
    """Nouvelle liste qui garde le style de l'ancienne ([a, b] sur une ligne ou une ligne par tiret)."""
    if CommentedSeq is None:
        return items
    seq = CommentedSeq(items)
    if isinstance(old, CommentedSeq) and old.fa.flow_style():
        seq.fa.set_flow_style()
    return seq


def _map_like(old: Any, items: dict) -> Any:
    """Nouveau dict qui garde le style de l'ancien ({a: 1} sur une ligne ou une clé par ligne)."""
    if CommentedMap is None:
        return items
    m = CommentedMap(items)
    if isinstance(old, CommentedMap) and old.fa.flow_style():
        m.fa.set_flow_style()
    return m


def set_path(doc: Any, path: Iterable[str], value: Any) -> bool:
    *parents, last = list(path)
    node = doc
    for k in parents:
        if not isinstance(node.get(k), dict):
            node[k] = CommentedMap() if CommentedMap is not None else {}
        node = node[k]
    old = node.get(last)
    if isinstance(value, list):
        value = _seq_like(old, value)
    if old == value and isinstance(old, type(value)):
        return False                              # inchangé : on garde l'écriture d'origine (et ses commentaires)
    node[last] = value
    return True


def update_criteres(changes: dict[tuple, Any]) -> None:
    path = criteres_path()
    text = path.read_text(encoding="utf-8")
    if YAML is not None:
        y = _rt()
        doc = y.load(text)
        changed = [set_path(doc, keys, value) for keys, value in changes.items()]
        if not any(changed):
            return                                # rien de modifié : le fichier n'est pas réécrit
        buf = io.StringIO()
        y.dump(doc, buf)
        new = buf.getvalue()
    else:  # pragma: no cover
        doc = yaml.safe_load(text)
        for keys, value in changes.items():
            set_path(doc, keys, value)
        new = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    # Un fichier propre a justement postes_cibles vide : la règle « au moins un poste » ne s'applique
    # qu'à l'enregistrement de la rubrique Recherche (qui porte postes_cibles dans ses changements).
    validate_criteres(_safe_load(new), autoriser_postes_vides=(("postes_cibles",) not in changes))
    _write(path, new)


def save_criteres_raw(text: str) -> None:
    validate_criteres(_safe_load(text), autoriser_postes_vides=True)
    _write(criteres_path(), text.replace("\r\n", "\n"))


def creer_criteres_propre() -> bool:
    """Premier lancement sans criteres.yaml (l'installation ne copie plus l'exemple) : crée un fichier
    propre dérivé de l'exemple — commentaires conservés — mais avec postes_cibles, titres_proches,
    localisation.villes et localisation.rayons_km vides : rien n'est pré-rempli, aucune recherche ne
    part avec. False si le fichier existait déjà."""
    path = criteres_path()
    if path.exists():
        return False
    ex = path.parent / "criteres.example.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ex.read_text(encoding="utf-8") if ex.exists() else ""
    if YAML is not None and text:
        y = _rt()
        doc = y.load(text)
        if isinstance(doc, dict):
            doc["postes_cibles"] = _seq_like(doc.get("postes_cibles"), [])
            doc["titres_proches"] = _seq_like(doc.get("titres_proches"), [])
            loc = doc.get("localisation")
            if isinstance(loc, dict):
                loc["villes"] = _seq_like(loc.get("villes"), [])
                loc["rayons_km"] = _map_like(loc.get("rayons_km"), {})
            buf = io.StringIO()
            y.dump(doc, buf)
            path.write_text(buf.getvalue(), encoding="utf-8")
            return True
    path.write_text("postes_cibles: []\ntitres_proches: []\nlocalisation: {villes: [], rayons_km: {}}\n",
                    encoding="utf-8")   # repli minimal
    return True


def vider_valeurs_exemple() -> None:
    """Choix « supprimer » : postes_cibles et titres_proches remis à zéro dans criteres.yaml
    (avec sauvegarde, comme tout enregistrement des réglages)."""
    path = criteres_path()
    text = path.read_text(encoding="utf-8")
    if YAML is not None:
        y = _rt()
        doc = y.load(text)
        set_path(doc, ("postes_cibles",), _seq_like(doc.get("postes_cibles"), []))
        set_path(doc, ("titres_proches",), _seq_like(doc.get("titres_proches"), []))
        buf = io.StringIO()
        y.dump(doc, buf)
        new = buf.getvalue()
    else:  # pragma: no cover
        doc = yaml.safe_load(text) or {}
        doc["postes_cibles"] = []
        doc["titres_proches"] = []
        new = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    validate_criteres(_safe_load(new), autoriser_postes_vides=True)
    _write(path, new)


CONTRATS = ["CDI", "CDD", "Freelance", "Intérim", "Stage", "Alternance"]
POIDS = [("adequation_poste", "Adéquation au poste"), ("competences_stack", "Compétences et outils"),
         ("seniorite", "Séniorité"), ("localisation_teletravail", "Localisation et télétravail"),
         ("salaire", "Salaire"), ("culture_secteur", "Culture et secteur")]
# Modes de recherche (Réglages → Notation) : règlent d'un coup le seuil et les envois auto par jour
MODES = {"qualite": {"seuil": 80, "max_par_jour": 3}, "quantite": {"seuil": 60, "max_par_jour": 10}}


def _opt(changes: dict, cur: dict, path: tuple, value: Any, default: Any) -> None:
    """Réglage facultatif : écrit seulement s'il existe déjà dans criteres.yaml ou s'il s'écarte du défaut
    (renvoyer le formulaire sans rien toucher ne modifie pas le fichier)."""
    node: Any = cur
    for k in path:
        node = node.get(k) if isinstance(node, dict) else None
    if node is not None or value != default:
        changes[path] = value


def _heure(value: Any) -> str:
    raw = str(value or "").strip().replace("h", ":").replace("H", ":")
    m = re.fullmatch(r"(\d{1,2})(?::(\d{1,2}))?", raw)
    if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
        raise ReglageError(f"Heure du compte rendu : format 7:50 attendu (reçu « {value} »)")
    return f"{int(m.group(1))}:{int(m.group(2) or 0):02d}"


def villes_rayons_form(form, defaut: int = 40) -> tuple[list[str], dict[str, int]]:
    """Lignes « ville » + « rayon » (champs répétés) -> (villes, {ville: rayon en km}). Une ligne sans ville est
    ignorée, un rayon vide prend le rayon par défaut. Ancien formulaire (une ville par ligne dans « villes ») :
    accepté aussi, avec le rayon par défaut."""
    from app import geo
    getlist = getattr(form, "getlist", None)
    villes_in = [str(v) for v in getlist("ville")] if getlist else []
    rayons_in = [str(r) for r in getlist("rayon")] if getlist else []
    if not villes_in and form.get("villes"):
        villes_in = lines(form.get("villes"))
    villes, rayons, vus = [], {}, set()
    for i, v in enumerate(villes_in):
        v = v.strip()
        if not v or geo.norm(v) in vus:
            continue
        vus.add(geo.norm(v))
        brut = rayons_in[i].strip() if i < len(rayons_in) else ""
        villes.append(v)
        rayons[v] = to_int(brut, f"Rayon autour de {v}", 0, 500) if brut else defaut
    return villes, rayons


def criteres_changes(section: str, form) -> dict[tuple, Any]:
    f = form
    if section == "fonctionnalites":
        from app.features import form_changes
        return form_changes(f)
    if section == "recherche":
        from app.config import load_criteres
        if not lines(form.get("postes_cibles")):
            raise ReglageError("Indique au moins un poste cible")
        cur = (load_criteres().get("contrat") or {})
        def keep_order(state: str, before: list) -> list:      # ordre du fichier gardé, nouveaux à la fin
            chosen = [c for c in _contrats(form) if f.get(f"contrat_{c}") == state]
            return [c for c in before if c in chosen] + [c for c in chosen if c not in before]
        acceptes = keep_order("accepte", cur.get("acceptes") or [])
        refuses = keep_order("refuse", cur.get("refuses") or [])
        if not acceptes:
            raise ReglageError("Accepte au moins un type de contrat")
        from app import geo
        loc = load_criteres().get("localisation") or {}
        villes, rayons = villes_rayons_form(f, int(loc.get("rayon_km", geo.RAYON_DEFAUT_KM) or 0))
        probleme = geo.message_introuvables([*villes, *lines(f.get("zones_acceptees"))])
        if probleme:
            raise ReglageError(probleme)
        return {
            ("postes_cibles",): lines(f.get("postes_cibles")),
            ("titres_proches",): lines(f.get("titres_proches")),
            ("exclusions_titre",): lines(f.get("exclusions_titre")),
            ("entreprises_exclues",): lines(f.get("entreprises_exclues")),
            ("localisation", "villes"): villes,
            ("localisation", "rayons_km"): rayons,
            ("localisation", "zones_acceptees"): lines(f.get("zones_acceptees")),
            ("localisation", "full_remote_accepte"): checked(f, "full_remote_accepte"),
            ("teletravail", "minimum_jours_par_semaine"): to_int(f.get("tt_min", 0), "Télétravail minimum", 0, 5),
            ("teletravail", "accepte_presentiel_si_ville_cible"): checked(f, "presentiel_ville_cible"),
            ("salaire", "brut_annuel_min"): to_int(f.get("salaire_min", 0), "Salaire minimum", 0, 500000),
            ("contrat", "acceptes"): acceptes,
            ("contrat", "refuses"): refuses,
        }
    if section == "notation":
        poids = {k: to_int(f.get(f"poids_{k}", 0), label, 0, 100) for k, label in POIDS}
        if sum(poids.values()) != 100:
            raise ReglageError(f"Les poids doivent totaliser 100 (actuel : {sum(poids.values())})")
        mode = (f.get("mode") or "personnalise").strip()
        if mode not in ("qualite", "quantite", "personnalise"):
            raise ReglageError("Mode inconnu")
        from app.config import load_criteres
        out: dict[tuple, Any] = {}
        # mode est écrit dès qu'il s'écarte du défaut (ou existe déjà) : renvoyer le formulaire tel quel
        # ne rajoute pas la clé dans une config qui ne l'a pas
        _opt(out, load_criteres() or {}, ("scoring", "mode"), mode, "personnalise")
        if mode in MODES:                     # seuil et envois auto réglés d'un coup (champ seuil ignoré)
            out[("scoring", "seuil_acceptation")] = MODES[mode]["seuil"]
            out[("envoi_automatique", "max_par_jour")] = MODES[mode]["max_par_jour"]
        else:
            out[("scoring", "seuil_acceptation")] = to_int(f.get("seuil", 70), "Seuil", 0, 100)
        out.update({("scoring", "poids", k): v for k, v in poids.items()})
        return out
    if section == "sources":
        return {
            ("alertes_email", "actif"): checked(f, "alertes_actif"),
            ("alertes_email", "jours"): to_int(f.get("alertes_jours", 3), "Jours d'emails lus", 1, 30),
            ("alertes_email", "expediteurs"): lines(f.get("expediteurs")),
            ("alertes_email", "max_offres_par_passage"): to_int(f.get("alertes_max", 40), "Offres max par passage", 1, 500),
            ("sourcing", "entreprises_cibles"): lines(f.get("entreprises_cibles")),
            ("sourcing", "ats_boards"): lines(f.get("ats_boards")),
            ("sourcing", "greenhouse_boards"): lines(f.get("greenhouse_boards")),
            ("sourcing", "lever_companies"): lines(f.get("lever_companies")),
            ("sourcing", "suivre_entreprises_detectees"): checked(f, "suivre_detectees"),
            ("sourcing", "completer_offres_partielles"): checked(f, "completer_partielles"),
            ("sourcing", "max_offres_par_source"): to_int(f.get("max_par_source", 50), "Offres max par source", 1, 1000),
        } | _agregateurs_changes(f) | _spontanees_changes(f) | _firecrawl_changes(f) | _monid_changes(f) | _contacts_changes(f)
    if section == "envoi":
        debut = to_int(f.get("heure_debut", 9), "Heure de début", 0, 23)
        fin = to_int(f.get("heure_fin", 18), "Heure de fin", 1, 24)
        if fin <= debut:
            raise ReglageError("L'heure de fin doit être après l'heure de début")
        canaux = [c for c in ("email", "formulaire") if checked(f, f"canal_{c}")]
        return {
            ("envoi_automatique", "actif"): checked(f, "auto_actif"),
            ("envoi_automatique", "score_min"): to_int(f.get("auto_score_min", 85), "Note minimum", 0, 100),
            ("envoi_automatique", "max_par_jour"): to_int(f.get("auto_max", 5), "Envois max par jour", 0, 100),
            ("envoi_automatique", "delai_annulation_minutes"): to_int(f.get("auto_delai", 120), "Délai d'annulation", 0, 1440),
            ("envoi_automatique", "heures"): [debut, fin],
            ("envoi_automatique", "jours_ouvres_seulement"): checked(f, "auto_ouvres"),
            ("envoi_automatique", "canaux"): canaux,
            ("envoi_automatique", "refuser_si_red_flags"): checked(f, "auto_red_flags"),
            ("envoi_automatique", "cocher_consentements"): checked(f, "auto_consentements"),
            ("ats", "score_min_envoi_auto"): to_int(f.get("ats_min", 70), "Score ATS minimum", 0, 100),
            ("ats", "tri_ia"): checked(f, "ats_tri_ia"),
        } | _envoi_extra_changes(f)
    raise ReglageError(f"Section inconnue : {section}")


def _envoi_extra_changes(f) -> dict[tuple, Any]:
    """Délivrabilité, relances, compte rendu (champs présents seulement dans les versions récentes du formulaire)."""
    if "ramp_depart" not in f:
        return {}
    from app.agents.autopilot import DEFAULTS as AUTO
    from app.config import load_criteres
    cur = load_criteres() or {}
    out: dict[tuple, Any] = {}
    ramp = AUTO["montee_en_charge"]
    _opt(out, cur, ("envoi_automatique", "montee_en_charge", "actif"), checked(f, "ramp_actif"), ramp["actif"])
    _opt(out, cur, ("envoi_automatique", "montee_en_charge", "depart"),
         to_int(f.get("ramp_depart"), "Emails par jour la 1re semaine", 1, 100), ramp["depart"])
    _opt(out, cur, ("envoi_automatique", "montee_en_charge", "hausse_par_semaine"),
         to_int(f.get("ramp_hausse"), "Hausse par semaine", 0, 100), ramp["hausse_par_semaine"])
    _opt(out, cur, ("envoi_automatique", "espacement_minutes"),
         to_int(f.get("espacement", 15), "Écart entre deux emails", 0, 240), AUTO["espacement_minutes"])
    _opt(out, cur, ("envoi_automatique", "delai_meme_entreprise_jours"),
         to_int(f.get("delai_entreprise", 60), "Délai avant de repostuler chez la même entreprise", 0, 730),
         AUTO["delai_meme_entreprise_jours"])
    _opt(out, cur, ("relances", "delai_jours"), to_int(f.get("relance_delai", 7), "Délai de relance", 3, 60), 7)
    _opt(out, cur, ("compte_rendu", "heure"), _heure(f.get("recap_heure", "7:50")), "7:50")
    return out


def _contacts_changes(f) -> dict[tuple, Any]:
    """Pistes de contact (champ présent seulement dans les versions récentes du formulaire)."""
    if "contacts_form" not in f:
        return {}
    from app.config import load_criteres
    cur = load_criteres() or {}
    out: dict[tuple, Any] = {}
    _opt(out, cur, ("contacts", "actif"), checked(f, "contacts_actif"), True)
    _opt(out, cur, ("contacts", "linkedin_auto"), checked(f, "contacts_linkedin"), False)
    return out


def _firecrawl_changes(f) -> dict[tuple, Any]:
    """Lecture des annonces Indeed avec Firecrawl (champ présent seulement dans les versions récentes du formulaire)."""
    if "firecrawl_form" not in f:
        return {}
    from app.config import load_criteres
    out: dict[tuple, Any] = {}
    _opt(out, load_criteres() or {}, ("alertes_email", "firecrawl"), checked(f, "alertes_firecrawl"), False)
    return out


def _monid_changes(f) -> dict[tuple, Any]:
    """Lecture des annonces Indeed et Jooble avec Monid (champ présent seulement dans les versions récentes du formulaire)."""
    if "monid_form" not in f:
        return {}
    from app.config import load_criteres
    out: dict[tuple, Any] = {}
    _opt(out, load_criteres() or {}, ("alertes_email", "monid"), checked(f, "alertes_monid"), False)
    return out


def _agregateurs_changes(f) -> dict[tuple, Any]:
    """Jooble, Adzuna, Himalayas, Jobicy, Arbeitnow, agrégateur ATS (champs présents seulement dans les versions récentes du formulaire)."""
    if "himalayas_mots" not in f:
        return {}
    names = ("jooble", "adzuna", "himalayas", "jobicy") if "jooble_mots" in f else ("adzuna", "himalayas", "jobicy")
    from app.config import load_criteres
    cur = load_criteres() or {}
    out: dict[tuple, Any] = {}
    for name in names:
        _opt(out, cur, ("sourcing", name, "actif"), checked(f, f"{name}_actif"), False)
        _opt(out, cur, ("sourcing", name, "mots_cles"), lines(f.get(f"{name}_mots")), [])
    if "vie_form" in f:                # VIE : l'interrupteur est dans Fonctionnalités
        _opt(out, cur, ("sourcing", "vie", "pays"), lines(f.get("vie_pays")), [])
        _opt(out, cur, ("sourcing", "vie", "mots_cles"), lines(f.get("vie_mots")), [])
    if "arbeitnow_form" in f:          # Arbeitnow : pas de mots-clés (l'API ne cherche pas), tri sur les intitulés
        _opt(out, cur, ("sourcing", "arbeitnow", "actif"), checked(f, "arbeitnow_actif"), False)
        _opt(out, cur, ("sourcing", "arbeitnow", "teletravail_etranger"), checked(f, "arbeitnow_etranger"), True)
    if "agregateur_ats_form" in f:     # Agrégateur ATS (GitHub) : pas de mots-clés, tri sur les intitulés
        _opt(out, cur, ("sourcing", "agregateur_ats", "actif"), checked(f, "agregateur_ats_actif"), False)
        _opt(out, cur, ("sourcing", "agregateur_ats", "teletravail_europe"), checked(f, "agregateur_ats_europe"), True)
    return out


def _spontanees_changes(f) -> dict[tuple, Any]:
    if "spont_max" not in f:
        return {}
    from app.agents.spontaneous import DEFAULTS as SP
    from app.config import load_criteres
    cur = load_criteres() or {}
    out: dict[tuple, Any] = {}
    for key, field_name, kind in (("entreprises", "spont_entreprises", "list"), ("secteurs", "spont_secteurs", "list"),
                                  ("types_structures", "spont_types", "list"), ("villes", "spont_villes", "list"),
                                  ("poste_vise", "spont_poste", "text"), ("decouverte_ia", "spont_decouverte", "bool"),
                                  ("envoi_automatique", "spont_auto", "bool")):
        value = lines(f.get(field_name)) if kind == "list" else checked(f, field_name) if kind == "bool" \
            else str(f.get(field_name, "")).strip()
        _opt(out, cur, ("spontanees", key), value, SP[key])
    _opt(out, cur, ("spontanees", "max_par_jour"), to_int(f.get("spont_max", 3), "Spontanées par jour", 0, 30), SP["max_par_jour"])
    _opt(out, cur, ("spontanees", "note_min"), to_int(f.get("spont_note", 4), "Note minimum", 1, 5), SP["note_min"])
    if "spont_naf" in f:
        from app.agents.decideurs import DEFAULTS as DEC
        _opt(out, cur, ("spontanees", "decouverte_registre"), checked(f, "spont_registre"), SP["decouverte_registre"])
        _opt(out, cur, ("spontanees", "cv_design"), checked(f, "spont_design"), True)
        naf = lines(f.get("spont_naf"))
        if bad := [x for x in naf if not re.fullmatch(r"\d{2}\.\d{2}[A-Z]", x.strip().upper())]:
            raise ReglageError(f"Codes NAF : format 73.11Z attendu (reçu {', '.join(bad)})")
        _opt(out, cur, ("spontanees", "codes_naf"), [x.strip().upper() for x in naf], SP["codes_naf"])
        _opt(out, cur, ("spontanees", "tranches_effectif"), lines(f.get("spont_tranches")), SP["tranches_effectif"])
        _opt(out, cur, ("spontanees", "departements"), lines(f.get("spont_deps")), SP["departements"])
        _opt(out, cur, ("spontanees", "decideurs", "actif"), checked(f, "dec_actif"), DEC["actif"])
        _opt(out, cur, ("spontanees", "decideurs", "max_par_jour"),
             to_int(f.get("dec_max", 3), "Adresses déduites par jour", 0, 20), DEC["max_par_jour"])
    return out


def _contrats(form=None) -> list[str]:
    out = list(CONTRATS)
    try:
        from app.config import load_criteres
        c = load_criteres().get("contrat") or {}
        for x in [*(c.get("acceptes") or []), *(c.get("refuses") or [])]:
            if x not in out:
                out.append(str(x))
    except Exception:  # noqa: BLE001
        pass
    if form is not None:
        for k in form.keys():
            if k.startswith("contrat_") and k[8:] not in out:
                out.append(k[8:])
    return out


def contrats_context(c: dict) -> list[dict]:
    acc = set((c.get("contrat") or {}).get("acceptes") or [])
    ref = set((c.get("contrat") or {}).get("refuses") or [])
    return [{"nom": n, "etat": "accepte" if n in acc else "refuse" if n in ref else "neutre"} for n in _contrats()]


# ───────────────────────── profil_maitre.json ─────────────────────────

def profil_path() -> Path:
    return get_settings().config_dir / "profil_maitre.json"


def _json_load(text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ReglageError(f"JSON illisible (ligne {e.lineno}, colonne {e.colno}) : {e.msg}") from None
    if not isinstance(data, dict):
        raise ReglageError("Le profil doit être un objet JSON { … }")
    return data


def load_profil_for_edit() -> dict:
    from app.config import load_profil_raw
    return load_profil_raw()


def save_profil(data: dict) -> None:
    from pydantic import ValidationError

    from app.schemas import MasterProfile
    try:
        MasterProfile.model_validate(data)
    except ValidationError as e:
        msgs = []
        for err in e.errors()[:5]:
            where = " > ".join(str(x) for x in err["loc"])
            msgs.append(f"{where} : {err['msg']}")
        raise ReglageError("Profil refusé : " + " ; ".join(msgs)) from None
    ids = [x.get("id") for e in data.get("experiences", []) for x in e.get("realisations", [])]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ReglageError(f"Identifiants de réalisation en double : {', '.join(dup)}")
    _write(profil_path(), json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    from app.profile import get_profile
    get_profile.cache_clear()


def add_competences(terms: list[str], category: str = "hard") -> list[str]:
    """Compétences cochées sur une offre (« je la maîtrise ») : ajoutées au profil, sans doublon. Retourne les ajouts."""
    from app.ats import _norm
    data = load_profil_for_edit()
    comp = data.setdefault("competences", {})
    known = {_norm(x) for k in ("hard", "outils", "soft") for x in (comp.get(k) or [])}
    added = []
    for t in terms:
        t = re.sub(r"\s+", " ", str(t)).strip()[:80]
        if t and _norm(t) not in known:
            known.add(_norm(t))
            added.append(t)
    if added:
        comp[category] = list(comp.get(category) or []) + added
        save_profil(data)
    return added


def _indexed(form, prefix: str) -> dict[str, dict[str, str]]:
    """Champs « exp-3-poste » -> {"3": {"poste": …}} en gardant l'ordre du formulaire."""
    out: dict[str, dict[str, str]] = {}
    pat = re.compile(rf"^{prefix}-([A-Za-z0-9]+)-(.+)$")
    for k, v in form.multi_items():
        m = pat.match(k)
        if m:
            out.setdefault(m.group(1), {})[m.group(2)] = v
    return out


def _next_id(prefix: str, used: set[str]) -> str:
    n = 1
    nums = [int(m.group(1)) for u in used if (m := re.fullmatch(rf"{re.escape(prefix)}(\d+)", u or ""))]
    if nums:
        n = max(nums) + 1
    while f"{prefix}{n}" in used:
        n += 1
    used.add(f"{prefix}{n}")
    return f"{prefix}{n}"


def profil_from_form(form) -> dict:
    data = load_profil_for_edit()
    f = form
    data["valide"] = checked(f, "valide")
    ident = dict(data.get("identite") or {})
    for k in ("prenom", "nom", "email", "telephone", "ville", "linkedin", "portfolio"):
        ident[k] = str(f.get(f"id_{k}", "")).strip()
    if not ident["prenom"] or not ident["nom"] or "@" not in ident["email"]:
        raise ReglageError("Prénom, nom et email valide sont obligatoires")
    if "id_date_naissance" in f:           # champs ajoutés plus tard : rien d'écrit s'ils restent à leur défaut
        naissance = str(f.get("id_date_naissance", "")).strip()
        from app.profile import age
        if naissance and age(naissance) is None:
            raise ReglageError("Date de naissance illisible ou improbable")
        if naissance or "date_naissance" in ident:
            ident["date_naissance"] = naissance
        show = checked(f, "id_afficher_age")
        if not show or "afficher_age" in ident:
            ident["afficher_age"] = show
    data["identite"] = ident
    data["titre"] = str(f.get("titre", "")).strip()
    data["resume"] = str(f.get("resume", "")).strip()
    data["competences"] = {k: lines(f.get(f"comp_{k}")) for k in ("hard", "outils", "soft")}
    data["certifications"] = lines(f.get("certifications"))
    if "centres_interet" in f and (lines(f.get("centres_interet")) or "centres_interet" in data):
        data["centres_interet"] = lines(f.get("centres_interet"))
    pref = dict(data.get("preferences_redaction") or {})
    pref["ton"] = str(f.get("pref_ton", "")).strip()
    pref["longueur_lettre_mots_max"] = to_int(f.get("pref_longueur", 250), "Longueur max de la lettre", 80, 800)
    if "pref_langue" in f:
        langue = str(f.get("pref_langue", "offre")).strip().lower()
        if langue not in ("offre", "fr", "en"):
            raise ReglageError("Langue des candidatures : « offre », « fr » ou « en »")
        if langue != "offre" or "langue_candidature" in pref:   # valeur par défaut : rien d'écrit
            pref["langue_candidature"] = langue
    if "pref_lettre_reference" in f:
        ref = str(f.get("pref_lettre_reference", "")).replace("\r", "").strip()
        if len(ref) > 6000:
            raise ReglageError("Lettre de référence trop longue (6 000 caractères maximum)")
        if ref:
            pref["lettre_reference"] = ref
        else:
            pref.pop("lettre_reference", None)
    data["preferences_redaction"] = pref

    # Expériences et réalisations (les clés inconnues du formulaire sont gardées telles quelles)
    old_exp = {e.get("id"): e for e in data.get("experiences", [])}
    old_real = {r.get("id"): r for e in data.get("experiences", []) for r in e.get("realisations", [])}
    old_ids = set(old_exp)
    used_r = {r.get("id") for e in data.get("experiences", []) for r in e.get("realisations", [])}
    used_e = set(old_ids)
    exps = []
    for idx, e in _indexed(f, "exp").items():
        if checked(e, "supprimer") or not (e.get("poste", "").strip() or e.get("entreprise", "").strip()):
            continue
        reals = []
        for _, r in _indexed(_Form(e), "r").items():
            texte = r.get("texte", "").strip()
            if not texte or checked(r, "supprimer"):
                continue
            rid = r.get("id", "").strip() or _next_id("r", used_r)
            reals.append(dict(old_real.get(rid) or {}) | {
                "id": rid, "texte": texte, "tags": [t.strip() for t in r.get("tags", "").split(",") if t.strip()]})
        poste, entreprise = e.get("poste", "").strip(), e.get("entreprise", "").strip()
        if not poste or not entreprise:
            raise ReglageError(f"Expérience « {poste or entreprise} » : poste et entreprise obligatoires")
        if not e.get("debut", "").strip():
            raise ReglageError(f"Expérience « {poste} » : date de début obligatoire (ex. 2024-09)")
        if not reals:
            raise ReglageError(f"Expérience « {poste} » : ajoute au moins une réalisation")
        eid = e.get("id", "").strip() or _next_id("exp_", used_e)
        exp = dict(old_exp.get(eid) or {}) | {
            "id": eid, "poste": poste, "entreprise": entreprise, "lieu": e.get("lieu", "").strip(),
            "debut": e.get("debut", "").strip(), "fin": e.get("fin", "").strip() or None,
            "contexte": e.get("contexte", "").strip(),
            "realisations": reals, "competences": lines(e.get("competences")),
        }
        if checked(e, "facultative") or "facultative" in exp:
            exp["facultative"] = checked(e, "facultative")
        exps.append(exp)
    if not exps:
        raise ReglageError("Le profil doit garder au moins une expérience")
    data["experiences"] = exps

    old_form = {x.get("id"): x for x in data.get("formations", [])}
    used_f = set(old_form)
    forms = []
    for _, x in _indexed(f, "form").items():
        if checked(x, "supprimer") or not x.get("diplome", "").strip():
            continue
        fid = x.get("id", "").strip() or _next_id("f", used_f)
        forms.append(dict(old_form.get(fid) or {}) | {
            "id": fid, "diplome": x["diplome"].strip(),
            "etablissement": x.get("etablissement", "").strip(), "annee": x.get("annee", "").strip()})
    data["formations"] = forms
    data["langues"] = [{"langue": x["langue"].strip(), "niveau": x.get("niveau", "").strip()}
                       for _, x in _indexed(f, "lang").items()
                       if x.get("langue", "").strip() and not checked(x, "supprimer")]
    return data


class _Form(dict):
    """Adapte un dict simple à l'interface multi_items() d'un formulaire Starlette."""

    def multi_items(self):
        return list(self.items())
