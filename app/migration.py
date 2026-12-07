"""Transfert unique : ancienne base Postgres (version Docker) -> data/jobhunter.db (SQLite).

Lancé par setup.ps1 lors du passage à la version sans Docker :

    .venv\\Scripts\\python -m app.migration

* Source : HOST_DATABASE_URL du .env (le Postgres de Docker, sur localhost:5432), ou --source.
* Toutes les tables connues sont copiées, colonne par colonne (une colonne absente de l'ancienne base reste
  vide). Les identifiants sont gardés : les PDF de data/output et les liens restent valables.
* Rien n'est copié si la nouvelle base contient déjà des offres (transfert déjà fait) ; l'ancienne base
  n'est jamais modifiée. Une fois le transfert réussi, HOST_DATABASE_URL est mis en commentaire dans .env.
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from datetime import datetime
from typing import Optional

from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.engine import Engine

from app.models import Base, Offer

log = logging.getLogger(__name__)


def transfer(source: Engine, dest: Engine, batch: int = 500) -> dict[str, int]:
    """Copie les tables de `source` vers `dest` (tables créées si besoin). Retourne {table: lignes copiées}."""
    Base.metadata.create_all(dest)
    from app.db import add_missing_columns
    add_missing_columns(dest)
    with dest.connect() as c:
        if c.scalar(select(func.count()).select_from(Offer.__table__)):
            raise RuntimeError("La nouvelle base contient déjà des offres : transfert déjà fait, rien n'est copié.")
    insp = inspect(source)
    copied: dict[str, int] = {}
    with source.connect() as src, dest.begin() as dst:
        for table in Base.metadata.sorted_tables:          # parents avant enfants (clés étrangères)
            if not insp.has_table(table.name):
                continue
            existing = {col["name"] for col in insp.get_columns(table.name)}
            cols = [col for col in table.columns if col.name in existing]
            # Lecture typée (JSON, dates, statuts) : chaque valeur arrive déjà au bon format pour la nouvelle base
            rows = src.execute(select(*cols).select_from(table).order_by(cols[0])).mappings()
            n, chunk = 0, []
            for row in rows:
                chunk.append({col.name: row[col.name] for col in cols})
                if len(chunk) >= batch:
                    dst.execute(table.insert(), chunk)
                    n, chunk = n + len(chunk), []
            if chunk:
                dst.execute(table.insert(), chunk)
                n += len(chunk)
            copied[table.name] = n
    return copied


def retire_old_url(env_path, when: Optional[datetime] = None) -> bool:
    """Met HOST_DATABASE_URL en commentaire dans .env (la nouvelle version ne s'en sert plus)."""
    try:
        txt = env_path.read_text(encoding="utf-8")
    except OSError:
        return False
    stamp = (when or datetime.now()).strftime("%d/%m/%Y")
    new = re.sub(r"(?m)^(\s*HOST_DATABASE_URL\s*=.*)$",
                 rf"# Ancienne base Docker, transférée dans data/jobhunter.db le {stamp} :\n# \1", txt)
    if new != txt:
        env_path.write_text(new, encoding="utf-8")
        return True
    return False


# ───────────────────────── criteres.yaml : zones déduites des villes (version 2.6) ─────────────────────────

# Communes de l'ancien criteres.example.yaml (agglomération rennaise), recopiées telles quelles à l'installation
_ANCIEN_EXEMPLE_RENNAIS = {"rennes", "cesson", "saint gregoire", "bruz", "saint jacques", "betton", "pace", "thorigne",
                           "chantepie", "ille et vilaine", "35"}


def zones_nettoyees(criteres: dict) -> Optional[list]:
    """localisation.zones_acceptees devient « lieux acceptés en plus » : la zone se déduit des villes
    (app/geo.py) et le télétravail est toujours accepté. On retire donc les mots du télétravail, les doublons
    des villes et le bloc rennais de l'ancien exemple s'il est resté intact. None : rien à changer."""
    from app import geo

    loc = criteres.get("localisation") or {}
    zones = list(loc.get("zones_acceptees") or [])
    if not zones:
        return None
    villes = {geo.norm(str(v)) for v in loc.get("villes") or []}
    normes = [geo.norm(str(z)) for z in zones]
    exemple_intact = len(_ANCIEN_EXEMPLE_RENNAIS & set(normes)) >= 8
    garde = [z for z, n in zip(zones, normes)
             if not geo.est_teletravail(str(z)) and n not in villes
             and not (exemple_intact and n in _ANCIEN_EXEMPLE_RENNAIS)]
    return garde if garde != zones else None


def rayons_explicites(criteres: dict) -> Optional[dict]:
    """Version 2.6 : chaque ville a son rayon (localisation.rayons_km). Ancien fichier : chaque ville reçoit
    l'ancien rayon commun (rayon_km). None : rien à changer."""
    from app import geo

    loc = criteres.get("localisation") or {}
    if "rayons_km" in loc:
        return None
    return dict(geo.villes_et_rayons(loc))


# ───────────────────────── .env : boîte mail sous des noms neutres (version 2.6) ─────────────────────────

_ANCIENS_NOMS = {"GMAIL_ADDRESS": "MAIL_ADDRESS", "GMAIL_APP_PASSWORD": "MAIL_PASSWORD"}


def migrer_env(env_path, when: Optional[datetime] = None) -> bool:
    """GMAIL_ADDRESS / GMAIL_APP_PASSWORD -> MAIL_ADDRESS / MAIL_PASSWORD, avec MAIL_PROVIDER=gmail. Les anciennes
    lignes sont mises en commentaire, sans leur valeur (le mot de passe ne reste pas en double). Sans effet une fois
    fait, ou si MAIL_ADDRESS existe déjà. Une copie de l'ancien fichier est gardée (data/sauvegardes_reglages)."""
    try:
        txt = env_path.read_text(encoding="utf-8")
    except OSError:
        return False
    line = re.compile(r"(?m)^\s*(?:export\s+)?(GMAIL_ADDRESS|GMAIL_APP_PASSWORD|MAIL_ADDRESS|MAIL_PROVIDER)\s*=\s*(.*)$")
    found = {m.group(1): m.group(2).strip().strip('"').strip("'") for m in line.finditer(txt)}
    if "MAIL_ADDRESS" in found or not any(k in found for k in _ANCIENS_NOMS):
        return False
    stamp = (when or datetime.now()).strftime("%d/%m/%Y")

    def renomme(m: re.Match) -> str:
        new = _ANCIENS_NOMS.get(m.group(1))
        if not new:
            return m.group(0)
        return f"# {m.group(1)} renommé {new} le {stamp} (JobHunter 2.6)\n{new}={m.group(2).strip()}"
    new_txt = line.sub(renomme, txt)
    if "MAIL_PROVIDER" not in found and found.get("GMAIL_ADDRESS"):
        new_txt = new_txt.rstrip("\n") + "\nMAIL_PROVIDER=gmail\n"
    from app import reglages
    reglages._write(env_path, new_txt, in_place=True)
    from app.config import get_settings
    get_settings.cache_clear()
    log.info(".env : réglages Gmail renommés MAIL_* (boîte mail au choix)")
    return True


def migrer_criteres() -> bool:
    """Lancé à chaque démarrage, sans effet une fois le fichier à jour. True si criteres.yaml a été réécrit
    (une copie de l'ancien est gardée, comme pour tout enregistrement des réglages)."""
    from app import reglages
    from app.config import load_criteres

    try:
        c = load_criteres() or {}
        changes = {}
        zones = zones_nettoyees(c)
        if zones is not None:
            changes[("localisation", "zones_acceptees")] = zones
        rayons = rayons_explicites(c)
        if rayons is not None:
            changes[("localisation", "rayons_km")] = rayons
        exclusions = [str(x) for x in c.get("exclusions_titre") or []]
        if any(x.strip().lower() == "werkstudent" for x in exclusions) \
                and not any(x.strip().lower() == "working student" for x in exclusions):
            i = next(i for i, x in enumerate(exclusions) if x.strip().lower() == "werkstudent")
            changes[("exclusions_titre",)] = exclusions[:i + 1] + ["working student"] + exclusions[i + 1:]
        if not changes:
            return False
        reglages.update_criteres(changes)
        log.info("criteres.yaml mis à jour : %s", ", ".join(".".join(keys) for keys in changes))
        return True
    except Exception as e:  # noqa: BLE001 — une migration ratée ne doit jamais empêcher le démarrage
        log.warning("Migration de criteres.yaml non faite : %s", e)
        return False


def main(argv: Optional[list[str]] = None) -> int:
    from app.config import ENV_PATH, get_settings
    from app.db import engine

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", help="adresse de l'ancienne base (défaut : HOST_DATABASE_URL du .env)")
    args = ap.parse_args(argv)
    url = args.source or get_settings().host_database_url
    if not url or not url.startswith("postgresql"):
        print("Pas d'ancienne base Postgres à transférer (HOST_DATABASE_URL vide).")
        return 0
    try:
        src = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        copied = transfer(src, engine)
    except RuntimeError as e:
        print(e)
        retire_old_url(ENV_PATH)
        return 0
    except Exception as e:  # noqa: BLE001 — message lisible dans setup.log
        print(f"ECHEC du transfert : {e}")
        return 1
    print("Transfert terminé : " + ", ".join(f"{t} {n}" for t, n in copied.items() if n))
    retire_old_url(ENV_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
