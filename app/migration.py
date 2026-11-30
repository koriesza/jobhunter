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
