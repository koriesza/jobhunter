"""Teste les Agents 2 et 3 sur UNE offre, sans Docker ni Celery (SQLite locale, vrai LLM).

    python scripts/run_pipeline.py --file offre.txt --title "Growth Manager" --company "Kerlab" --location "Rennes"

Affiche le score détaillé, puis génère CV + lettre dans data/output/ si le score passe le seuil
(ou toujours, avec --force).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agents.scorer import ScorerAgent  # noqa: E402
from app.agents.writer import WriterAgent  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import init_db, session_scope  # noqa: E402
from app.models import Offer, OfferStatus  # noqa: E402


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="texte brut de l'annonce")
    ap.add_argument("--title", required=True)
    ap.add_argument("--company", required=True)
    ap.add_argument("--location", default=None)
    ap.add_argument("--url", default="https://exemple.invalid/offre")
    ap.add_argument("--force", action="store_true", help="rédige même sous le seuil")
    args = ap.parse_args()

    init_db()
    text = Path(args.file).read_text(encoding="utf-8")
    with session_scope() as db:
        offer = Offer(
            source="cli", external_id=hashlib.sha1((args.company + args.title + text[:200]).encode()).hexdigest()[:16],
            url=args.url, title=args.title, company=args.company, location=args.location, description=text,
            content_hash=Offer.compute_hash(args.company, args.title, args.location),
        )
        db.add(offer)
        db.flush()

        out = ScorerAgent().score_offer(db, offer)
        print(f"\n=== SCORE : {out.total}/100 {'✅' if out.accepted else '❌'} {out.hard_reason or ''}")
        if out.result:
            print(json.dumps(out.result.model_dump(), ensure_ascii=False, indent=2))

        if out.accepted or (args.force and out.result):
            if offer.status == OfferStatus.REJECTED:
                offer.set_status(OfferStatus.SCORED, "forcé en CLI")
            app = WriterAgent().run(db, offer)
            d = get_settings().data_dir
            print(f"\n=== CV : {d / app.cv_pdf_path}\n=== Lettre : {d / app.letter_pdf_path}")
            print(f"\n=== Message court :\n{app.short_message}")
            for w in app.guard_warnings:
                print(f"⚠️  {w}")


if __name__ == "__main__":
    main()
