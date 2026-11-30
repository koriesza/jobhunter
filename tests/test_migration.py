"""Transfert de l'ancienne base (Postgres de la version Docker) vers SQLite."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text

from app.migration import retire_old_url, transfer
from app.models import Base


def test_transfert_colonne_par_colonne(tmp_path):
    src = create_engine(f"sqlite:///{tmp_path / 'ancienne.db'}")
    Base.metadata.create_all(src)
    with src.begin() as c:                  # ancienne version : colonnes récentes absentes
        c.execute(text("ALTER TABLE offers DROP COLUMN deadline"))
        c.execute(text("INSERT INTO offers (id, source, external_id, url, title, company, description, content_hash, "
                       "status, scraped_at, updated_at) VALUES (7, 'manual', 'a', 'u', 'Growth', 'Kerlab', 'x', 'h', "
                       "'APPLIED', '2026-11-20 10:00:00', '2026-11-20 10:00:00')"))
        c.execute(text("INSERT INTO applications (id, offer_id, cv_json, letter_json, applied_at, guard_warnings, fill_report, created_at) "
                       "VALUES (1, 7, '{}', '{}', '2026-11-21 09:00:00', '[]', '{}', '2026-11-21 08:00:00')"))
    dest = create_engine(f"sqlite:///{tmp_path / 'nouvelle.db'}")
    copied = transfer(src, dest)
    assert copied["offers"] == 1 and copied["applications"] == 1
    from sqlalchemy.orm import Session
    from app.models import Offer
    with Session(dest) as s:
        o = s.get(Offer, 7)                  # identifiant gardé : les PDF et les liens restent valables
        assert o.company == "Kerlab" and o.deadline is None
        assert o.application.applied_at == datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError, match="déjà"):
        transfer(src, dest)                  # jamais deux fois


def test_ancienne_adresse_mise_en_commentaire(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LLM_PROVIDER=mistral\nHOST_DATABASE_URL=postgresql+psycopg://jobhunter:x@localhost:5432/jobhunter\n",
                   encoding="utf-8")
    assert retire_old_url(env)
    txt = env.read_text(encoding="utf-8")
    assert "\n# HOST_DATABASE_URL=postgresql" in txt and "LLM_PROVIDER=mistral" in txt
    assert not retire_old_url(env)
