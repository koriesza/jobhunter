"""Connexion Microsoft pour une boîte Outlook / Hotmail (app/oauth_ms.py) : aller-retour avec la page de Microsoft."""
from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import RedirectResponse
from starlette.requests import Request

from app import oauth_ms
from app import reglages as R
from app.config import get_settings

log = logging.getLogger(__name__)
router = APIRouter()


def _retour_sur(page: str, **params: str) -> RedirectResponse:
    page = page if page.startswith("/") and not page.startswith("//") else "/reglages"
    base, _, ancre = page.partition("#")
    q = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    sep = "&" if "?" in base else "?"
    return RedirectResponse(f"{base}{sep}{q}" + (f"#{ancre}" if ancre else ""), status_code=303)


@router.get("/mail/microsoft/connexion")
def connexion(request: Request, retour: str = "/reglages#connexions"):
    """Vers la page de connexion de Microsoft. Retour toujours sur « localhost » (adresse déclarée chez Microsoft)."""
    port = request.url.port or 8765
    redirect_uri = f"http://localhost:{port}{oauth_ms.CHEMIN_RETOUR}"
    try:
        return RedirectResponse(oauth_ms.url_connexion(redirect_uri, retour, get_settings().mail_address), status_code=303)
    except oauth_ms.OAuthError as e:
        return _retour_sur(retour, mail_erreur=str(e))


@router.get(oauth_ms.CHEMIN_RETOUR)
def retour(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    if error:
        # Annulé sur la page de Microsoft, ou application refusée : on revient avec le message
        en_cours = oauth_ms._EN_COURS.pop(state, None) or {}
        msg = "Connexion Microsoft annulée." if error == "access_denied" else f"Microsoft refuse la connexion : {error_description or error}"
        return _retour_sur(en_cours.get("retour", "/reglages#connexions"), mail_erreur=msg[:300])
    try:
        jetons, page = oauth_ms.terminer(state, code)
    except Exception as e:  # noqa: BLE001 — message lisible plutôt qu'une erreur 500
        log.warning("Connexion Microsoft en échec : %s", e)
        return _retour_sur("/reglages#connexions", mail_erreur=f"Connexion Microsoft impossible : {str(e)[:250]}")
    changes = {"MAIL_PROVIDER": "outlook"}
    if jetons.get("address"):
        changes["MAIL_ADDRESS"] = jetons["address"]
    R.update_env(changes)
    return _retour_sur(page, mail="microsoft")


@router.post("/mail/microsoft/deconnexion")
def deconnexion(retour: str = "/reglages#connexions"):
    oauth_ms.deconnecter()
    return _retour_sur(retour, mail="deconnecte")
