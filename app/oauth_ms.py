"""Connexion Microsoft (OAuth2) pour Outlook.com, Hotmail, Live et Microsoft 365.

Microsoft n'accepte plus le mot de passe pour l'IMAP et le SMTP d'Outlook.com : « Outlook.com requires the use of
Modern Auth / OAuth2 » (support.microsoft.com, page des réglages POP, IMAP et SMTP d'Outlook.com).

Parcours (code d'autorisation + PKCE, sans secret : JobHunter est une application de bureau) :
  1. « Se connecter avec Microsoft » -> /mail/microsoft/connexion : page de connexion de Microsoft ;
  2. Microsoft renvoie sur http://localhost:<port>/mail/microsoft/retour avec un code ;
  3. le code est échangé contre un jeton d'accès (1 h) et un jeton de renouvellement, gardés sur ce PC dans
     data/mail_oauth.json ; le jeton d'accès est renouvelé tout seul.

L'application doit être enregistrée une fois dans Microsoft Entra (portail Azure) : son identifiant (public, ce
n'est pas un secret) va dans CLIENT_ID_JOBHUNTER ci-dessous, ou dans le réglage MS_CLIENT_ID.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import httpx

from app import urls
from app.config import get_settings

log = logging.getLogger(__name__)

# Identifiant de l'application « JobHunter » enregistrée dans Microsoft Entra (vide tant qu'elle ne l'est pas)
CLIENT_ID_JOBHUNTER = "a3a9a1e9-5742-4ac5-adbf-9350510e1431"
AUTORITE = "https://login.microsoftonline.com/common/oauth2/v2.0"   # comptes personnels et professionnels
SCOPES = ("https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send "
          "offline_access openid email")
CHEMIN_RETOUR = "/mail/microsoft/retour"
_EN_COURS: dict[str, dict[str, Any]] = {}       # connexions commencées : state -> vérificateur PKCE, retour
_verrou = threading.RLock()        # un seul renouvellement à la fois
_fichier = threading.Lock()        # Windows refuse de remplacer un fichier en cours de lecture


class OAuthError(RuntimeError):
    pass


def client_id() -> str:
    return (get_settings().ms_client_id or CLIENT_ID_JOBHUNTER).strip()


def disponible() -> bool:
    return bool(client_id())


def _chemin():
    return get_settings().data_dir / "mail_oauth.json"


def jetons() -> dict:
    try:
        with _fichier:
            return json.loads(_chemin().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _enregistrer(data: dict) -> None:
    p = _chemin()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        with _fichier:
            os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def deconnecter() -> None:
    with _verrou, _fichier:
        try:
            _chemin().unlink()
        except OSError:
            pass


def connecte() -> bool:
    return bool(jetons().get("refresh_token"))


def _http_post(url: str, data: dict) -> dict:
    r = httpx.post(url, data=data, timeout=20)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400:
        raise OAuthError(body.get("error_description") or body.get("error") or f"HTTP {r.status_code}")
    return body


# Remplaçable par les tests
post: Callable[[str, dict], dict] = _http_post


def url_connexion(redirect_uri: str, retour: str = "/", login_hint: str = "") -> str:
    """Adresse de la page de connexion Microsoft. `retour` : page de JobHunter où revenir ensuite."""
    if not disponible():
        raise OAuthError("Connexion Microsoft pas encore activée : identifiant d'application manquant "
                         "(Réglages → Connexions → Identifiant de l'application Microsoft)")
    now = time.time()
    for k in [k for k, v in _EN_COURS.items() if now - v["quand"] > 900]:
        del _EN_COURS[k]
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    _EN_COURS[state] = {"verifier": verifier, "retour": urls.page_interne(retour, "/"),
                        "redirect_uri": redirect_uri, "quand": now}
    params = {"client_id": client_id(), "response_type": "code", "redirect_uri": redirect_uri, "scope": SCOPES,
              "response_mode": "query", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
              "prompt": "select_account"}
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTORITE}/authorize?{urlencode(params)}"


def _claims(id_token: str) -> dict:
    """Contenu du jeton d'identité (adresse du compte). Lu sans vérifier la signature : il vient directement de
    Microsoft par HTTPS, et ne sert qu'à afficher l'adresse."""
    try:
        part = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


def _sauver_reponse(body: dict, address: str = "") -> dict:
    if not body.get("access_token"):
        raise OAuthError("Microsoft n'a pas renvoyé de jeton")
    old = jetons()
    claims = _claims(body.get("id_token", ""))
    data = {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token") or old.get("refresh_token", ""),
        "expires_at": time.time() + int(body.get("expires_in", 3600)),
        "address": claims.get("email") or claims.get("preferred_username") or address or old.get("address", ""),
    }
    _enregistrer(data)
    return data


def terminer(state: str, code: str) -> tuple[dict, str]:
    """Retour de Microsoft : échange du code contre les jetons. Renvoie (jetons, page où revenir)."""
    en_cours = _EN_COURS.pop(state or "", None)
    if not en_cours:
        raise OAuthError("Connexion expirée ou déjà utilisée : recommence « Se connecter avec Microsoft »")
    body = post(f"{AUTORITE}/token", {
        "client_id": client_id(), "grant_type": "authorization_code", "code": code, "scope": SCOPES,
        "redirect_uri": en_cours["redirect_uri"], "code_verifier": en_cours["verifier"]})
    with _verrou:
        return _sauver_reponse(body), en_cours["retour"]


def access_token() -> str:
    """Jeton d'accès valable (renouvelé s'il expire dans moins de 2 minutes)."""
    t = jetons()
    if not t.get("refresh_token"):
        raise OAuthError("Boîte Outlook pas encore connectée : clique « Se connecter avec Microsoft »")
    if t.get("access_token") and float(t.get("expires_at", 0)) - 120 > time.time():
        return t["access_token"]
    with _verrou:
        t = jetons()
        if not t.get("refresh_token"):
            raise OAuthError("Boîte Outlook pas encore connectée : clique « Se connecter avec Microsoft »")
        if t.get("access_token") and float(t.get("expires_at", 0)) - 120 > time.time():
            return t["access_token"]
        try:
            body = post(f"{AUTORITE}/token", {"client_id": client_id(), "grant_type": "refresh_token",
                                              "refresh_token": t["refresh_token"], "scope": SCOPES})
        except (OAuthError, httpx.HTTPError) as e:
            raise OAuthError(f"Connexion Microsoft expirée ({e}) : reconnecte-toi dans Réglages → Connexions") from e
        return _sauver_reponse(body, t.get("address", ""))["access_token"]


def xoauth2(address: str, token: str) -> str:
    """Chaîne d'authentification XOAUTH2 (IMAP et SMTP), avant encodage base64."""
    return f"user={address}\x01auth=Bearer {token}\x01\x01"
