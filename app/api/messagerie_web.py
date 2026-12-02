"""Onglet « Messagerie » : à gauche les fils par entreprise, à droite la conversation (app/messagerie.py).
Répondre : tu écris (ou l'IA propose un brouillon), tu vois l'email exact, puis tu confirmes l'envoi."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import messagerie as M
from app.models import Offer

log = logging.getLogger(__name__)
router = APIRouter()
FILTRES = {"": "Tous", "non_lus": "Non lus", "reponse": "Réponses", "entretien": "Entretiens", "rebond": "Rebonds",
           "refus": "Refus", "attente": "Sans réponse"}


def _db():
    from app.api.main import db
    yield from db()


def _templates():
    from app.api.main import templates
    return templates


def _garde(f: M.Fil, filtre: str) -> bool:
    return {"": True, "non_lus": f.non_lu, "reponse": f.statut == "Réponse reçue", "entretien": f.statut == "Entretien",
            "rebond": f.statut == "Rebond", "refus": f.statut == "Refus",
            "attente": f.statut in ("Envoyée", "Relancée")}.get(filtre, True)


def _page(request: Request, s: Session, offer: Optional[Offer] = None, status_code: int = 200, **extra):
    filtre = request.query_params.get("filtre", "")
    tous = M.fils(s)
    courant = next((f for f in tous if offer is not None and f.offer.id == offer.id), None)
    if offer is not None and courant is None:
        courant = M.fil(s, offer)
    ctx = {"fils": [f for f in tous if _garde(f, filtre)], "nb_tous": len(tous), "filtre": filtre if filtre in FILTRES else "",
           "filtres": FILTRES, "courant": courant, "compose": None, "apercu": None, "erreur": None, "flash": None}
    ctx.update(extra)
    return _templates().TemplateResponse(request, "messagerie.html", ctx, status_code=status_code)


def _offre(s: Session, offer_id: int) -> Offer:
    o = s.get(Offer, offer_id)
    if o is None:
        raise HTTPException(404, "Fil introuvable")
    return o


@router.get("/messagerie")
def liste(request: Request, s: Session = Depends(_db)):
    return _page(request, s)


@router.get("/messagerie/{offer_id}")
def ouvrir(request: Request, offer_id: int, repondre: bool = False, envoye: bool = False, s: Session = Depends(_db)):
    o = _offre(s, offer_id)
    M.marquer_vu(s, o)
    s.commit()
    flash = {"tone": "done", "text": "Réponse envoyée. Elle apparaît dans le fil et dans ton dossier « Envoyés »."} if envoye else None
    return _page(request, s, o, compose={"corps": ""} if repondre else None, flash=flash)


@router.post("/messagerie/{offer_id}/brouillon")
def brouillon(request: Request, offer_id: int, consigne: str = Form(""), s: Session = Depends(_db)):
    """« Proposer un brouillon » : l'IA rédige, tu relis et modifies. Rien n'est envoyé."""
    from app.llm import LLMError, configured
    o = _offre(s, offer_id)
    if not configured():
        return _page(request, s, o, 400, compose={"corps": "", "consigne": consigne},
                     erreur="Pas d'IA branchée : écris ta réponse toi-même, ou branche une IA dans Réglages → Connexions.")
    try:
        corps = M.brouillon(s, o, consigne)
    except (M.EnvoiImpossible, LLMError) as e:
        return _page(request, s, o, 400, compose={"corps": "", "consigne": consigne}, erreur=str(e)[:300])
    return _page(request, s, o, compose={"corps": corps, "consigne": consigne, "ia": True})


@router.post("/messagerie/{offer_id}/apercu")
def apercu(request: Request, offer_id: int, corps: str = Form(""), s: Session = Depends(_db)):
    """Étape de validation : l'email exact qui partira, avec « Envoyer » et « Modifier »."""
    o = _offre(s, offer_id)
    try:
        email = M.preparer(s, o, corps)
    except M.EnvoiImpossible as e:
        return _page(request, s, o, 400, compose={"corps": corps}, erreur=str(e))
    return _page(request, s, o, apercu=email)


@router.post("/messagerie/{offer_id}/modifier")
def modifier(request: Request, offer_id: int, corps: str = Form(""), s: Session = Depends(_db)):
    return _page(request, s, _offre(s, offer_id), compose={"corps": corps})


@router.post("/messagerie/{offer_id}/envoyer")
def envoyer(request: Request, offer_id: int, corps: str = Form(""), confirme: str = Form(""), s: Session = Depends(_db)):
    """Envoi : seulement depuis l'aperçu (case « confirme » de ce formulaire)."""
    from app.mailer import MailError
    o = _offre(s, offer_id)
    if confirme != "1":
        return _page(request, s, o, 400, compose={"corps": corps}, erreur="Vérifie l'aperçu avant d'envoyer.")
    try:
        M.envoyer(s, o, corps)
    except (M.EnvoiImpossible, MailError) as e:
        s.rollback()
        return _page(request, s, o, 400, compose={"corps": corps}, erreur=f"Rien n'est parti : {str(e)[:300]}")
    s.commit()
    return RedirectResponse(f"/messagerie/{offer_id}?envoye=1", status_code=303)
