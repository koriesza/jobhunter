# Dashboard : rond de progression sur les files « Scrapée » (notation) et « Scorée » (rédaction des CV)

## But
Dans le pipeline du dashboard, les étapes `SCRAPED` (file du scoring) et `SCORED` (file de rédaction des CV
et lettres) affichent juste un nombre. On veut voir le travail avancer : un petit rond de progression qui se
remplit à mesure que la file se vide, mis à jour en direct sans recharger la page.

## Fichiers à toucher (et rien d'autre)
- `app/api/main.py` (une nouvelle route, à placer juste après `/sourcing/progress`)
- `app/api/templates/dashboard.html` (boucle des `<a class="stage">` + un script en bas de page)
- `app/api/templates/ui.css`
- `tests/test_rond_progression.py` (nouveau)

## Comportement attendu
### Route `GET /pipeline/files`
Renvoie `JSONResponse({"SCRAPED": n1, "SCORED": n2, "DRAFT_READY": n3})` : nombre d'offres dans chaque statut
(requête `select(Offer.status, func.count()).group_by(Offer.status)` ou équivalent ; 0 si aucune).

### dashboard.html
1. Dans la boucle des étapes, pour `v in ('SCRAPED', 'SCORED')` uniquement, ajouter dans le `<a class="stage">`
   l'attribut `data-file="{{ v }}"` et, après `stage-count`, un rond SVG :
   `<svg class="stage-ring" viewBox="0 0 36 36" aria-hidden="true" hidden><circle class="ring-bg" cx="18" cy="18" r="15.9"/><circle class="ring-fg" cx="18" cy="18" r="15.9" pathLength="100" stroke-dasharray="0 100"/></svg>`
   plus `<span class="sr-only" data-ring-label></span>`.
2. Script en bas du bloc `content` (vanilla JS, pas de librairie) :
   - toutes les 5 s, `fetch('/pipeline/files')` ;
   - pour chaque étape `[data-file]` : garder en mémoire `max` = plus grande valeur vue depuis le chargement
     de la page (au départ, le nombre affiché) ;
   - si la valeur courante `n > 0` et `max > 0` : afficher le rond (`hidden = false`), `pct = Math.round((max - n) / max * 100)`,
     `ring-fg.setAttribute('stroke-dasharray', pct + ' 100')`, mettre à jour `.stage-count` avec `n` et
     le texte sr-only : `pct + ' % traité'` ; ajouter la classe `is-working` à l'étape ;
   - si `n == 0` : cacher le rond, enlever `is-working`, remettre `max` à 0 et mettre `.stage-count` à 0 ;
   - si `fetch` échoue : ne rien faire (réessai au tour suivant) ;
   - arrêter de sonder quand `document.hidden` (reprendre au `visibilitychange`).
   Quand le compteur `DRAFT_READY` augmente, mettre aussi à jour `.stage-count` de l'étape `DRAFT_READY`
   (ajouter `data-file-count="DRAFT_READY"` sur ce `<a>`, sans rond).

### ui.css
- `.stage-ring { width: 22px; height: 22px; transform: rotate(-90deg); }`
- `.stage-ring circle { fill: none; stroke-width: 4; }`
- `.stage-ring .ring-bg { stroke: var(--c-sunken); }`
- `.stage-ring .ring-fg { stroke: currentColor; transition: stroke-dasharray .4s ease; }`
- `.stage.is-working .stage-ring { animation: none; }` et un `@media (prefers-reduced-motion: reduce)` qui
  retire la `transition`.
Placer le rond pour qu'il ne casse pas la mise en page de `.stage` (regarder les règles `.stage` existantes ;
par ex. `position: absolute` en haut à droite de l'étape, avec `.stage { position: relative }` si besoin).

## Tests (tests/test_rond_progression.py)
1. `test_route_files` : avec `from tests.test_api import _seed` (une offre `DRAFT_READY`), `GET /pipeline/files` →
   200, JSON avec les 3 clés, entiers, `DRAFT_READY >= 1`.
2. `test_rond_dans_le_dashboard` : `GET /` contient `data-file="SCRAPED"`, `data-file="SCORED"`, `stage-ring`
   et `/pipeline/files`.
3. `pytest` complet passe.
