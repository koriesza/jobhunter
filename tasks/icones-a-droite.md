# Barre du haut : cloche et roue crantée à droite, juste avant le menu profil

## Problème
La cloche (Notifications) et la roue crantée (Réglages) sont à la fin de `<nav class="topnav">`, donc collées
aux liens texte au milieu de la barre, et mal centrées verticalement. On les veut **à droite**, juste avant
le menu profil (`<details class="profile-menu">`), après « Lancer le sourcing » / « Importer une offre ».

## Fichiers à toucher (et rien d'autre)
- `app/api/templates/base.html`
- `app/api/templates/ui.css`
- `tests/test_icones_nav.py`

## Comportement attendu
### base.html
1. Retirer les deux liens `nav-icon` (`/notifications` et `/reglages`) de la `topnav`. Garder
   `{% set nl = notif_non_lues() %}` où il est (il doit rester défini avant son usage).
2. Les mettre, sans rien changer à leur contenu (classes, aria-label, title, aria-current, svg, pastille
   `data-notif-badge`), dans un nouveau bloc placé **entre** `{% block topbar %}{% endblock %}` et
   `{% set m = moi() %}` :
   `<nav class="topbar-icons" aria-label="Notifications et réglages"> … </nav>`

### ui.css
Remplacer les trois règles actuelles :
```
.topnav a.nav-icon { padding-inline: 8px; position: relative; }
.topnav a.nav-icon .icon { width: 20px; height: 20px; }
.nav-icon .nav-badge { position: absolute; top: 0; right: -2px; }
```
par :
```
.topbar-icons { display: flex; align-items: center; gap: 2px; margin-inline-start: auto; }
.topbar-actions + .topbar-icons { margin-inline-start: 0; }
.topbar-icons + .profile-menu { margin-inline-start: 0; }
.topbar-icons a.nav-icon {
  position: relative; display: inline-grid; place-items: center;
  width: 36px; height: 36px; border-radius: var(--r-md); color: var(--c-text-muted);
}
.topbar-icons a.nav-icon:hover { background: var(--c-hover); color: var(--c-text); }
.topbar-icons a.nav-icon[aria-current=page] { color: var(--c-text); background: var(--c-sunken); }
.topbar-icons a.nav-icon .icon { width: 20px; height: 20px; }
.nav-icon .nav-badge { position: absolute; top: 2px; right: 0; }
```
Ne pas toucher aux autres règles (`.nav-notifs`, `.nav-badge`, `.profile-menu`, `.topnav`…).
Dans le bloc `@media (max-width: 1100px)` qui passe la `topnav` en `order: 3`, rien à changer : les icônes
restent sur la première ligne avec le profil.

### tests/test_icones_nav.py
Adapter le test existant au nouvel emplacement :
- ajouter un helper `_icones(html)` qui extrait le bloc entre `<nav class="topbar-icons"` et le `</nav>` suivant ;
- les liens `/notifications` (avec `#i-bell`, `class="nav-icon nav-notifs"`, `data-notif-badge`) et `/reglages`
  (avec `class="nav-icon"`, `#i-settings`) sont cherchés dans ce bloc ;
- la `topnav` ne contient plus ni `href="/notifications"` ni `href="/reglages"` ;
- dans la page, `class="topbar-icons"` apparaît **avant** `class="profile-menu"` et **après** `Importer une offre` ;
- renommer le test en `test_icones_cloche_et_roue_a_droite`.
`pytest` complet doit passer.
