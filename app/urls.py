"""Lecture d'adresses web venues de l'extérieur (emails, pages, saisies), sans jamais planter.

Python 3.13 refuse certaines adresses mal formées (crochets, « Invalid IPv6 URL ») : une seule adresse cassée
dans une page ne doit pas arrêter toute la collecte. Une adresse illisible est traitée comme vide.
"""
from __future__ import annotations

from urllib.parse import ParseResult, urlparse

_EMPTY = ParseResult("", "", "", "", "", "")


def parse(url: str | None) -> ParseResult:
    try:
        return urlparse(url or "")
    except ValueError:
        return _EMPTY


def host(url: str | None) -> str:
    return parse(url).netloc.lower()
