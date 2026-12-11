"""Onglet « Statistiques » (app/statistiques.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import statistiques as ST
from app.models import utcnow

router = APIRouter()


def _db():
    from app.api.main import db
    yield from db()


def _templates():
    from app.api.main import templates
    return templates


@router.get("/statistiques")
def page(request: Request, par: str = "jour", s: Session = Depends(_db)):
    if par not in ST.PAR:
        par = "jour"
    aujourdhui = ST.jour_paris(utcnow())
    donnees = ST.collecter(s)
    evol = ST.evolution(donnees, par, aujourdhui)
    return _templates().TemplateResponse(request, "statistiques.html", {
        "par": par,
        "pars": ST.PAR,
        "resume": ST.resume(donnees, aujourdhui),
        "evolution": evol,
        "bilan": ST.bilan(donnees),
        "sources": ST.par_source(donnees),
        "mesures": ST.MESURES,
        "max_envoyees": max((p["envoyees"] for p in evol), default=0) or 1,
        "max_reponses": max((p["entretiens"] + p["refus"] for p in evol), default=0) or 1,
    })
