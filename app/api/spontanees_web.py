"""Onglet « Candidatures spontanées » (app/candidatures_spontanees.py)."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import candidatures_spontanees as CS
from app.agents import spontaneous as SP
from app.models import Offer, OfferStatus

log = logging.getLogger(__name__)
router = APIRouter()


def _db():
    from app.api.main import db
    yield from db()


def _templates():
    from app.api.main import templates
    return templates


def _cible(s: Session, offer_id: int) -> Offer:
    o = s.get(Offer, offer_id)
    if o is None or not SP.is_spontaneous(o):
        raise HTTPException(404, "Candidature spontanée introuvable")
    return o


def _retour(statut: str = "", ok: str = "", ancre: Optional[int] = None) -> RedirectResponse:
    q = "&".join(x for x in (f"statut={statut}" if statut else "", f"ok={ok}" if ok else "") if x)
    return RedirectResponse(f"/spontanees{'?' + q if q else ''}{f'#c{ancre}' if ancre else ''}", status_code=303)


def _detectees(cibles: list) -> list[dict]:
    """Entreprises dont la page carrières est suivie (ATS détecté) et qui ne sont pas encore une cible."""
    from app.agents.ats_boards import Cache
    from app.suivi import company_key
    try:
        cache = Cache()
    except Exception:  # noqa: BLE001
        return []
    deja = {company_key(c.offer.company) for c in cibles}
    deja |= {company_key(x) for x in SP.config().get("entreprises") or []}
    out = [{"nom": e.get("nom"), "ats": e.get("ats")} for e in cache.data.values()
           if e.get("ats") and e.get("nom") and company_key(e["nom"]) not in deja]
    return sorted(out, key=lambda e: e["nom"].lower())[:60]


MESSAGES = {"envoi": "Validée : l'envoi part en arrière-plan (même plafond et mêmes garde-fous que les autres candidatures).",
            "redaction": "Rédaction lancée : le CV et l'email seront prêts dans une minute.",
            "adresse": "Adresse enregistrée : le CV et l'email sont en cours de rédaction.",
            "ignoree": "Structure ignorée : elle ne sera pas recontactée.",
            "jamais": "Opposition enregistrée : plus aucun email ni relance vers ce contact.",
            "ajoutee": "Ajoutée à ta liste : elle sera étudiée au prochain passage (chaque matin, 8 h 20).",
            "recherche": "Recherche lancée en arrière-plan : de nouvelles structures apparaîtront ici."}


@router.get("/spontanees")
def page(request: Request, statut: str = "", ok: str = "", s: Session = Depends(_db)):
    from app import features
    toutes = CS.cibles(s)
    if statut == "toutes":
        visibles = toutes
    elif statut in CS.STATUTS:
        visibles = [c for c in toutes if c.statut == statut]
    else:
        statut, visibles = "", [c for c in toutes if c.statut in CS.VISIBLES_PAR_DEFAUT]
    return _templates().TemplateResponse(request, "spontanees.html", {
        "cibles": visibles, "comptes": CS.compter(toutes), "total": len(toutes), "statut": statut,
        "statuts": CS.STATUTS, "actif": features.enabled("spontanees"), "detectees": _detectees(toutes),
        "flash": MESSAGES.get(ok), "config": SP.config(),
    })


@router.post("/spontanees/{offer_id}/envoyer")
def envoyer(offer_id: int, message: str = Form(""), statut: str = Form(""), s: Session = Depends(_db)):
    from app.api.main import approuver
    o = _cible(s, offer_id)
    if o.status != OfferStatus.DRAFT_READY or o.application is None:
        raise HTTPException(409, "Cette candidature n'est pas prête à partir")
    approuver(s, o, message)
    return _retour(statut, "envoi", offer_id)


@router.post("/spontanees/{offer_id}/rediger")
def rediger(offer_id: int, statut: str = Form(""), s: Session = Depends(_db)):
    o = _cible(s, offer_id)
    if o.status not in (OfferStatus.SCORED, OfferStatus.SCRAPED):
        raise HTTPException(409, "Rien à rédiger pour cette structure")
    s.commit()
    from app.worker.tasks import write_draft
    write_draft.delay(offer_id, force=True)
    return _retour(statut, "redaction", offer_id)


@router.post("/spontanees/{offer_id}/adresse")
def adresse(offer_id: int, email: str = Form(...), statut: str = Form(""), s: Session = Depends(_db)):
    o = _cible(s, offer_id)
    from app.agents.decideurs import is_opposed
    if is_opposed(email.strip()):
        raise HTTPException(409, "Cette adresse a demandé à ne plus être contactée")
    try:
        SP.set_address(s, o, email)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    s.commit()
    from app.worker.tasks import write_draft
    write_draft.delay(offer_id, force=True)
    return _retour(statut, "adresse", offer_id)


@router.post("/spontanees/{offer_id}/ignorer")
def ignorer(offer_id: int, statut: str = Form(""), s: Session = Depends(_db)):
    try:
        CS.ignorer(s, _cible(s, offer_id))
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    return _retour(statut, "ignoree")


@router.post("/spontanees/{offer_id}/jamais")
def jamais(offer_id: int, confirme: str = Form(""), statut: str = Form(""), s: Session = Depends(_db)):
    if confirme != "1":
        raise HTTPException(400, "Confirmation manquante")
    CS.ne_plus_contacter(s, _cible(s, offer_id))
    return _retour(statut, "jamais")


@router.post("/spontanees/ajouter")
def ajouter(nom: str = Form(...)):
    """Une entreprise repérée (page carrières suivie) rejoint ta liste de candidatures spontanées."""
    from app import reglages as R
    nom = nom.strip()
    liste = [str(x) for x in SP.config().get("entreprises") or []]
    if nom and nom not in liste:
        R.update_criteres({("spontanees", "entreprises"): liste + [nom]})
    return _retour(ok="ajoutee")


@router.post("/spontanees/chercher")
def chercher():
    from app.worker.tasks import spontaneous_tick
    spontaneous_tick.delay()
    return _retour(ok="recherche")
