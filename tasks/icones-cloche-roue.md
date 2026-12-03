# Barre du haut : Notifications = cloche, Réglages = roue crantée

## Fichiers à toucher (et rien d'autre)
- `app/api/templates/base.html`
- `app/api/templates/ui.css`
- `tests/test_icones_nav.py` (nouveau)

## Comportement attendu
Dans `base.html`, barre `<nav class="topnav">` :
1. Ajouter dans le sprite SVG du haut un symbole `i-bell` (même style que les autres : `viewBox="0 0 24 24" fill="none"
   stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"`), tracé :
   `<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>`.
2. Retirer les liens texte « Notifications » et « Réglages » de leur place actuelle dans la `topnav`.
3. Les remettre **à la fin** de la `topnav` (après « Démarrage »), sous forme d'icônes seules :
   - Notifications : `<a href="/notifications" class="nav-icon nav-notifs" aria-label="Notifications" title="Notifications" …>`
     contenant `<svg class="icon" aria-hidden="true"><use href="#i-bell"/></svg>` puis la pastille `nav-badge`
     existante (garder exactement `data-notif-badge`, la condition `hidden`, le texte sr-only et le `99+`).
     Garder la logique `aria-current` existante.
   - Réglages : `<a href="/reglages" class="nav-icon" aria-label="Réglages" title="Réglages" …>` contenant
     `<svg class="icon" aria-hidden="true"><use href="#i-settings"/></svg>`. Garder la logique `aria-current`.
   Le `{% set nl = notif_non_lues() %}` doit rester avant son utilisation.
4. Ne rien changer au menu profil (le lien « Réglages » avec texte y reste).

Dans `ui.css`, ajouter (près de `.nav-notifs`) :
- `.topnav a.nav-icon { padding-inline: 8px; position: relative; }`
- `.topnav a.nav-icon .icon { width: 20px; height: 20px; }`
- `.nav-icon .nav-badge { position: absolute; top: 0; right: -2px; }` (pastille posée sur la cloche).

## Tests (tests/test_icones_nav.py)
Avec `TestClient(app)` (`from app.api.main import app`, `from app.db import init_db`, appeler `init_db()`) sur `GET /` :
1. la page contient `id="i-bell"`, `aria-label="Notifications"` et `aria-label="Réglages"` ;
2. le lien `href="/notifications"` de la topnav contient `#i-bell` et le lien `class="nav-icon"` vers `/reglages`
   contient `#i-settings` (extraire le bloc entre `<nav class="topnav"` et `</nav>` puis vérifier par chaînes) ;
3. dans ce bloc `topnav`, le mot « >Notifications< » n'apparaît plus comme texte visible ;
4. `data-notif-badge` est toujours présent.
5. `pytest` complet passe (aucune régression).
