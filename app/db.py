"""Connexion base + création des tables.  Usage : python -m app.db --init"""
from __future__ import annotations

import argparse
import os
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models import Base


def _database_url() -> str:
    # Un simple fichier : data/jobhunter.db (SQLite). DATABASE_URL permet d'en choisir un autre (tests).
    return os.environ.get("DATABASE_URL") or get_settings().database_url


_url = _database_url()
engine = create_engine(
    _url,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False, "timeout": 30} if _url.startswith("sqlite") else {},
)

if _url.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        """WAL : le dashboard, les tâches de fond et l'Agent 4 lisent et écrivent en même temps sans se bloquer."""
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    if _url.startswith("sqlite"):
        get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    add_missing_columns()


def add_missing_columns(eng=None) -> list[str]:
    """Migration minimale : ajoute les colonnes apparues dans les modèles depuis la création des tables
    (create_all ne modifie jamais une table existante). Les données existantes sont conservées."""
    from sqlalchemy import inspect, text

    eng = eng or engine
    insp = inspect(eng)
    added = []
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in existing:
                    ddl = col.type.compile(dialect=eng.dialect)
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}'))
                    added.append(f"{table.name}.{col.name}")
    return added


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="Crée les tables si absentes")
    args = parser.parse_args()
    if args.init:
        init_db()
        print(f"Tables prêtes ({_url.split('@')[-1]})")
