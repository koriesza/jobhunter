"""Onglet « Notifications » : historique de tout ce que JobHunter t'a signalé (app/notifications.py)."""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from starlette.requests import Request

from app import notifications as N

router = APIRouter()


def _templates():
    from app.api.main import templates
    return templates


def _titres_offres(ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    from app.db import SessionLocal
    from app.models import Offer
    try:
        with SessionLocal() as s:
            rows = s.execute(select(Offer.id, Offer.title, Offer.company).where(Offer.id.in_(ids))).all()
    except Exception:  # noqa: BLE001 — base indisponible : la liste s'affiche sans les titres
        return {}
    return {i: f"{t} — {c}" for i, t, c in rows}


def _url(kind: Optional[str], non_lues: bool) -> str:
    q = {k: v for k, v in (("type", kind or ""), ("non_lues", "1" if non_lues else "")) if v}
    return "/notifications" + (f"?{urlencode(q)}" if q else "")


@router.get("/notifications")
def page(request: Request, type: str = "", non_lues: bool = False):
    kind = type if type in N.TYPES else None
    N.purger()
    items = N.lister(kind, non_lues)
    titres = _titres_offres({n["offre_id"] for n in items if n["offre_id"]})
    for n in items:
        n["offre"] = titres.get(n["offre_id"])            # None : offre supprimée depuis
    comptes = N.compter_non_lues()
    return _templates().TemplateResponse(request, "notifications.html", {
        "items": items, "kind": kind, "non_lues": non_lues, "types": N.TYPES, "comptes": comptes,
        "url": _url,
    })


@router.post("/notifications/tout-lire")
def tout_lire(type: str = Form(""), non_lues: str = Form("")):
    kind = type if type in N.TYPES else None
    N.marquer_lues(kind=kind)
    return RedirectResponse(_url(kind, non_lues == "1"), status_code=303)


@router.get("/notifications/{notif_id}/ouvrir")
def ouvrir(notif_id: int):
    """Clic sur une notification : lue, puis la fiche de l'offre concernée (ou la liste, sans offre)."""
    n = N.obtenir(notif_id)
    N.marquer_lues([notif_id])
    if n and n.get("offre_id") and _titres_offres({n["offre_id"]}):
        return RedirectResponse(f"/offers/{n['offre_id']}", status_code=303)
    return RedirectResponse("/notifications", status_code=303)


@router.get("/notifications/compte")
def compte():
    """Nombre de non lues, pour la pastille de la barre du haut (rafraîchie toutes les minutes)."""
    return JSONResponse({"non_lues": N.non_lues()})
