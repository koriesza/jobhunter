"""Barre du haut : « Notifications » (cloche i-bell) et « Réglages » (roue i-settings) sont en icônes
à droite de la barre, juste avant le menu profil ; la pastille des non lues reste sur la cloche."""
import re

from fastapi.testclient import TestClient

from app.api.main import app
from app.db import init_db


def _topnav(html: str) -> str:
    debut = html.index('<nav class="topnav"')
    fin = html.index("</nav>", debut)
    return html[debut:fin]


def _icones(html: str) -> str:
    debut = html.index('<nav class="topbar-icons"')
    fin = html.index("</nav>", debut)
    return html[debut:fin]


def _lien(bloc: str, href: str) -> str:
    """Le bloc <a href="…">…</a> dont la balise ouvrante porte cet href."""
    for m in re.finditer(r"<a\b[^>]*>.*?</a>", bloc, re.S):
        if f'href="{href}"' in m.group(0).split(">", 1)[0]:
            return m.group(0)
    raise AssertionError(f"aucun lien vers {href} dans le bloc")


def test_icones_cloche_et_roue_a_droite():
    init_db()
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text

    # 1. Le sprite contient la cloche et les deux liens ont leur aria-label
    assert 'id="i-bell"' in html
    assert 'aria-label="Notifications"' in html
    assert 'aria-label="Réglages"' in html

    # 2. La topnav ne contient plus ni /notifications ni /reglages
    nav = _topnav(html)
    assert 'href="/notifications"' not in nav
    assert 'href="/reglages"' not in nav

    # 3. Les deux liens sont dans le bloc topbar-icons, inchangés
    icones = _icones(html)
    lien_notifs = _lien(icones, "/notifications")
    assert "#i-bell" in lien_notifs
    assert 'class="nav-icon nav-notifs"' in lien_notifs
    assert "data-notif-badge" in lien_notifs
    lien_reglages = _lien(icones, "/reglages")
    assert 'class="nav-icon"' in lien_reglages
    assert "#i-settings" in lien_reglages

    # 4. Dans la page, topbar-icons est après « Importer une offre » et avant le menu profil
    assert html.index("Importer une offre") < html.index('class="topbar-icons"')
    assert html.index('class="topbar-icons"') < html.index('class="profile-menu"')
