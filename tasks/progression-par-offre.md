# Progression en direct : un rond par offre + une ligne en bas des cases « Scrapée » et « Scorée »

## Problème
Le rond actuel (`.stage-ring`, en haut à droite des cases « Scrapée » / « Scorée » du pipeline) mesure seulement
la file : avec une seule offre, il reste à 0 % puis disparaît d'un coup. On ne voit pas qu'une offre est en cours
de traitement, ni si c'est bloqué.

## Ce qu'on veut
1. **Un rond par offre** dans la liste du dashboard, dans la cellule Statut, pour chaque offre en cours de notation
   ou de rédaction : rond qui se remplit selon l'étape réelle + petit arc qui tourne en continu (preuve que ça vit)
   + libellé court de l'étape (« CV », « Lettre »…).
2. **Une ligne de progression en bas des cases « Scrapée » et « Scorée »** (à la place de l'ancien rond), qui
   avance avec la file ET avec l'étape de l'offre en cours, avec un reflet qui glisse en continu.

## Fichiers à toucher (et rien d'autre)
- `app/avancement.py` (nouveau)
- `app/worker/tasks.py` (fonctions `score_offer` et `write_draft` uniquement)
- `app/agents/writer.py` (méthode `WriterAgent.run` uniquement : ajouter des appels, ne rien changer d'autre)
- `app/api/main.py` (route `GET /pipeline/files` uniquement)
- `app/api/templates/dashboard.html`
- `app/api/templates/ui.css`
- `tests/test_rond_progression.py` (à réécrire)
- `tests/test_avancement.py` (nouveau)

## 1. app/avancement.py (nouveau)
Petit registre en mémoire, protégé par un `threading.Lock`, des offres en cours de traitement :
```python
"""Étape en cours de chaque offre en notation ou en rédaction (dashboard : rond par offre, interrogé toutes les 3 s).
En mémoire seulement : après un redémarrage, rien n'est en cours."""
_lock = threading.Lock()
_etat: dict[int, dict] = {}
PERIME_S = 15 * 60          # une entrée non mise à jour depuis 15 min est oubliée (tâche plantée)

def etape(offer_id: int, label: str, pct: int) -> None   # enregistre {"etape": label, "pct": 0..100 borné, "maj": time.time()}
def fin(offer_id: int) -> None                           # retire l'offre (sans erreur si absente)
def en_cours() -> dict[int, dict]                        # copie {id: {"etape", "pct", "depuis_s"}} sans les entrées périmées
                                                         # (depuis_s = secondes écoulées depuis "maj", entier)
```
`etape` et `fin` ne doivent jamais lever d'exception (envelopper dans `try/except Exception: pass`).

## 2. Appels dans le code de traitement
### app/worker/tasks.py
- `score_offer` : juste avant `out = ScorerAgent().score_offer(db, offer)`, appeler
  `avancement.etape(offer_id, "Notation", 30)`. Ajouter un `finally: avancement.fin(offer_id)` qui couvre tout le
  corps (le `try/except LLMInvalidOutput` existant devient `try/except/finally`).
- `write_draft` : dans le `try`, avant `return _write_draft(...)`, rien ; ajouter `finally: avancement.fin(offer_id)`
  (seulement si `offer_id is not None`).
- Import en haut : `from app import avancement`.

### app/agents/writer.py, `WriterAgent.run`
Importer `from app import avancement` en haut du fichier. Ajouter ces appels (et rien d'autre) :
- au début, juste après le contrôle de statut : `avancement.etape(offer.id, "CV", 10)` ;
- juste après `cv_pdf = render_cv_pdf(...)` (le premier) : `avancement.etape(offer.id, "Contrôle ATS", 40)` ;
- dans le `if report.missing_proven or report.parse_issues:`, en première ligne : `avancement.etape(offer.id, "CV, 2e version", 50)` ;
- juste avant le `if not spontaneous and (...tri_ia...)` : `avancement.etape(offer.id, "Tri IA", 65)` ;
- juste avant `if spontaneous:   # email court…` : `avancement.etape(offer.id, "Lettre", 75)` ;
- juste avant `app.cv_json = cv.model_dump()` : `avancement.etape(offer.id, "Finalisation", 95)`.

## 3. Route GET /pipeline/files (app/api/main.py)
Garder les clés actuelles et ajouter `"en_cours"` : `{str(id): {"etape", "pct", "depuis_s"}}` tiré de
`avancement.en_cours()` (clés en texte pour le JSON).

## 4. dashboard.html
### Cases du pipeline
- Supprimer l'ancien rond : le `<svg class="stage-ring">…</svg>` et son `<span class="sr-only" data-ring-label>`.
- Garder `data-file="{{ v }}"` sur les cases SCRAPED et SCORED, et y ajouter, en dernier enfant du `<a class="stage">` :
  `<span class="stage-bar" aria-hidden="true" hidden><span class="stage-bar-fill"></span></span><span class="sr-only" data-bar-label></span>`

### Lignes de la liste
Dans la cellule `<td class="c-status">`, après `{{ ui.status(o.status.value) }}`, pour les offres
`SCRAPED` ou `SCORED` uniquement :
```html
<span class="offer-ring" data-offer-ring="{{ o.id }}" hidden>
  <svg viewBox="0 0 36 36" aria-hidden="true"><circle class="ring-bg" cx="18" cy="18" r="15.9"/><circle class="ring-fg" cx="18" cy="18" r="15.9" pathLength="100" stroke-dasharray="0 100"/><circle class="ring-spin" cx="18" cy="18" r="15.9" pathLength="100" stroke-dasharray="18 82"/></svg>
  <span class="offer-ring-label" data-ring-text></span>
</span>
```

### Script (remplace entièrement l'ancien script du rond, en bas du bloc `content`)
Vanilla JS, toutes les **3 s** (et immédiatement au chargement), `fetch('/pipeline/files')` :
- **Rond par offre** : pour chaque `[data-offer-ring]` :
  - si son id est dans `data.en_cours` : `hidden = false`, `ring-fg` → `stroke-dasharray = pct + ' 100'`,
    texte `etape + ' · ' + pct + ' %'`, `title` = `'Étape « ' + etape + ' », mise à jour il y a ' + depuis_s + ' s'`.
    Si `depuis_s > 120`, ajouter la classe `is-slow` (l'IA met du temps) et le texte devient `etape + ' · lent'`.
    Mémoriser que cette offre a été vue en cours.
  - sinon, si elle avait été vue en cours : rond plein (`100 100`), classe `is-done`, texte `Terminé`, et
    pas de spinner (la classe `is-done` le masque). Ne pas recharger la page.
  - sinon : rester caché.
- **Ligne des cases** : pour chaque `.stage[data-file]` (clé `SCRAPED` ou `SCORED`) :
  - `n` = nombre dans `data[clé]` ; `max[clé]` = plus grand `n` vu depuis le chargement ;
  - `courant` = pct de l'offre en cours dont l'étape correspond à la case (étape `Notation` → SCRAPED, toute autre
    → SCORED), sinon 0 ;
  - si `n > 0` : `pct = Math.min(99, Math.round(((max - n) + courant / 100) / max * 100))`, ligne visible,
    `.stage-bar-fill` `style.width = pct + '%'`, classe `is-working`, `.stage-count` = n,
    sr-only : `pct + ' % de la file traité'` ;
  - si `n == 0` : ligne cachée, `max = 0`, `.stage-count` = 0, retirer `is-working`.
- Compteur `DRAFT_READY` mis à jour comme aujourd'hui.
- `fetch` en échec : ne rien faire. Pause quand `document.hidden`, reprise au `visibilitychange`.

## 5. ui.css
- Supprimer toutes les règles `.stage-ring…` (et le `@media` reduced-motion qui les concerne).
- Ligne en bas de case (la case `.stage` est déjà `position: relative`) :
```css
.stage-bar { position: absolute; inset-inline: var(--s-3); inset-block-end: 6px; height: 4px;
  border-radius: 999px; background: var(--c-sunken); overflow: hidden; }
.stage-bar[hidden] { display: none; }
.stage-bar-fill { position: relative; display: block; height: 100%; width: 0; border-radius: inherit;
  background: var(--c-accent, currentColor); transition: width .6s ease; overflow: hidden; }
.stage.is-working .stage-bar-fill::after { content: ""; position: absolute; inset: 0;
  background: linear-gradient(90deg, transparent, rgb(255 255 255 / .55), transparent);
  animation: jh-reflet 1.4s linear infinite; }
.stage.is-working .stage-bar::before { content: ""; position: absolute; inset-block: 0; width: 30%;
  background: linear-gradient(90deg, transparent, color-mix(in srgb, currentColor 25%, transparent), transparent);
  animation: jh-reflet 1.8s ease-in-out infinite; }   /* visible même quand le remplissage est encore à 0 */
@keyframes jh-reflet { from { transform: translateX(-100%); } to { transform: translateX(400%); } }
```
  (Vérifier le nom réel de la variable de couleur d'accent dans ui.css, `--c-accent` ou équivalent, et l'utiliser.)
- Rond par offre :
```css
.offer-ring { display: inline-flex; align-items: center; gap: 6px; margin-inline-start: 8px;
  font-size: var(--fs-12); color: var(--c-text-muted); vertical-align: middle; white-space: nowrap; }
.offer-ring[hidden] { display: none; }
.offer-ring svg { width: 18px; height: 18px; transform: rotate(-90deg); flex: none; }
.offer-ring circle { fill: none; stroke-width: 4; }
.offer-ring .ring-bg { stroke: var(--c-sunken); }
.offer-ring .ring-fg { stroke: var(--c-accent, currentColor); transition: stroke-dasharray .5s ease; }
.offer-ring .ring-spin { stroke: var(--c-accent, currentColor); opacity: .35; transform-origin: 18px 18px;
  animation: jh-tourne 1s linear infinite; }
.offer-ring.is-slow .ring-spin { animation-duration: 2.2s; }
.offer-ring.is-done .ring-spin { display: none; }
@keyframes jh-tourne { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) {
  .offer-ring .ring-spin, .stage.is-working .stage-bar-fill::after, .stage.is-working .stage-bar::before { animation: none; }
  .offer-ring .ring-spin { opacity: .6; }
}
```

## 6. Tests
### tests/test_avancement.py (nouveau)
1. `etape(1, "CV", 10)` puis `en_cours()[1]` vaut `etape == "CV"`, `pct == 10`, `depuis_s` entier ≥ 0.
2. `pct` borné : `etape(2, "X", 150)` → 100 ; `etape(3, "X", -5)` → 0.
3. `fin(1)` retire l'offre ; `fin(999)` ne lève rien.
4. entrée périmée : forcer `_etat[4]["maj"] = time.time() - avancement.PERIME_S - 1` → absente de `en_cours()`.
5. `WriterAgent.run` enregistre des étapes : remplacer `avancement.etape` par une fonction qui note les libellés
   (monkeypatch), lancer la rédaction comme dans `tests/test_api.py::_seed` (FakeLLM avec `GOOD_CV`, `GOOD_LETTER`,
   s'inspirer de ce fichier) → les libellés contiennent « CV », « Lettre » et « Finalisation » dans cet ordre.
Nettoyer `_etat` entre les tests (fixture autouse).

### tests/test_rond_progression.py (réécrire)
1. `GET /pipeline/files` → 200, clés `SCRAPED`, `SCORED`, `DRAFT_READY` (entiers) et `en_cours` (dict).
2. Après `avancement.etape(oid, "Lettre", 75)`, `en_cours[str(oid)]["pct"] == 75` ; puis `avancement.fin(oid)`.
3. `GET /` contient `stage-bar`, `data-file="SCORED"`, `/pipeline/files` et **ne contient plus** `stage-ring`.
4. Avec une offre en `SCORED` (créer une offre et la noter comme dans `_seed` mais sans rédaction, ou passer une
   offre seedée en `SCORED` avec `set_status(OfferStatus.SCORED, force=True)`), `GET /?status=SCORED` contient
   `data-offer-ring="<id>"`.

`pytest` complet doit passer.
