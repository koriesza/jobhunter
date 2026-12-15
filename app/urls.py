"""Lecture et vérification d'adresses web venues de l'extérieur (emails, pages, saisies), sans jamais planter.

Python 3.13 refuse certaines adresses mal formées (crochets, « Invalid IPv6 URL ») : une seule adresse cassée
dans une page ne doit pas arrêter toute la collecte. Une adresse illisible est traitée comme vide.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import ParseResult, urlparse

_EMPTY = ParseResult("", "", "", "", "", "")
_SUFFIXES_LOCAUX = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_MSG_REFUS = "Adresse refusée : seules les pages web publiques (http ou https) sont lues."


class AdresseLocale(ValueError):
    """Adresse locale, privée ou non web refusée avant toute requête."""


def parse(url: str | None) -> ParseResult:
    try:
        return urlparse(url or "")
    except ValueError:
        return _EMPTY


def host(url: str | None) -> str:
    return parse(url).netloc.lower()


def _parse_ip(hote: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(hote)
    except ValueError:
        pass
    try:
        raw = socket.inet_aton(hote)
    except (OSError, ValueError):
        return None
    return ipaddress.IPv4Address(raw)


def _ip_globale(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_global and not ip.ipv4_mapped.is_multicast
    return ip.is_global and not ip.is_multicast


def web(url: str | None) -> bool:
    """Vrai si `url` est une adresse http(s) publique (vérification syntaxique et IP, sans DNS)."""
    if not isinstance(url, str) or not url:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        p = urlparse(url)
        _ = p.port
    except ValueError:
        return False
    if p.scheme.lower() not in ("http", "https") or "\\" in p.netloc:
        return False
    hote = (p.hostname or "").strip().lower()
    if not hote or any(c.isspace() or c == "%" for c in hote):
        return False
    hote = hote.rstrip(".")
    if not hote:
        return False
    ip = _parse_ip(hote)
    if ip is not None:
        return _ip_globale(ip)
    if hote == "localhost" or any(hote.endswith(s) for s in _SUFFIXES_LOCAUX):
        return False
    if "." not in hote or any(not part for part in hote.split(".")):
        return False
    return True


def resoudre(hote: str) -> list[str]:
    """Adresses IP résolues pour `hote` (remplaçable dans les tests)."""
    infos = socket.getaddrinfo(hote, None)
    return list(dict.fromkeys(str(info[4][0]) for info in infos if info[4]))


def externe(url: str | None) -> bool:
    """Vrai si `url` est une adresse web publique qui ne résout vers aucune adresse non globale."""
    if not web(url):
        return False
    hote = (parse(url).hostname or "").strip().lower().rstrip(".")
    if _parse_ip(hote) is not None:
        return True
    try:
        adresses = resoudre(hote)
    except OSError:
        return True
    for adr in adresses:
        ip = _parse_ip(str(adr).strip())
        if ip is None or not _ip_globale(ip):
            return False
    return True


def exiger_externe(url: str) -> str:
    """Renvoie `url` si elle est publique, sinon lève `AdresseLocale`."""
    if not externe(url):
        raise AdresseLocale(_MSG_REFUS)
    return url


def verifier_requete_httpx(request) -> None:
    """Crochet httpx (`event_hooks={'request': [verifier_requete_httpx]}`) : refuse toute requête ou redirection locale."""
    if not externe(str(request.url)):
        import httpx
        raise httpx.RequestError(_MSG_REFUS, request=request)


def page_interne(vers: str | None, defaut: str = "/") -> str:
    """Chemin interne de JobHunter (un seul « / » en tête, sans « \\ » ni caractère de contrôle), sinon `defaut`."""
    if not isinstance(vers, str) or not vers:
        return defaut
    if not vers.startswith("/") or vers.startswith("//"):
        return defaut
    if "\\" in vers or any(ord(c) < 32 or ord(c) == 127 for c in vers):
        return defaut
    return vers
