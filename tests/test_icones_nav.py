"""Barre du haut : « Notifications » et « Réglages » passent en icônes (cloche i-bell, roue i-settings)
en fin de topnav, sans texte visible ; la pastille des non lues reste sur la cloche."""
import re

from fastapi.testclient import TestClient

from app.api.main import app
from app.db import init_db


def _topnav(html: str) -> str:
    debut = html.index('<nav class="topnav"')
    fin = html.index("</nav>", debut)
    return html[debut:fin]


def _lien(nav: str, href: str) -> str:
    """Le bloc <a href="…">…</a> de la topnav dont la balise ouvrante porte cet href."""
    for m in re.finditer(r"<a\b[^>]*>.*?</a>", nav, re.S):
        if f'href="{href}"' in m.group(0).split(">", 1)[0]:
            return m.group(0)
    raise AssertionError(f"aucun lien vers {href} dans la topnav")


def test_icones_cloche_et_roue_en_fin_de_topnav():
    init_db()
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text

    # 1. Le sprite contient la cloche et les deux liens ont leur aria-label
    assert 'id="i-bell"' in html
    assert 'aria-label="Notifications"' in html
    assert 'aria-label="Réglages"' in html

    nav = _topnav(html)

    # 2. Le lien /notifications de la topnav embarque #i-bell, celui vers /reglages embarque #i-settings
    lien_notifs = _lien(nav, "/notifications")
    assert "#i-bell" in lien_notifs
    assert 'class="nav-icon nav-notifs"' in lien_notifs
    lien_reglages = _lien(nav, "/reglages")
    assert 'class="nav-icon"' in lien_reglages
    assert "#i-settings" in lien_reglages

    # Les deux icônes sont bien en fin de topnav, après « Démarrage »
    assert nav.index('href="/bienvenue"') < nav.index('href="/notifications"')
    assert nav.index('href="/bienvenue"') < nav.index('href="/reglages"')

    # 3. Plus de texte visible « Notifications » dans la topnav
    assert ">Notifications<" not in nav

    # 4. La pastille des non lues est toujours là
    assert "data-notif-badge" in nav
