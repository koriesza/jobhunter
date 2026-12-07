# Lot 5 — mode-sombre

Fichiers à toucher, et seulement eux :
- `app/theme.py`, `app/api/main.py` (seulement l'enregistrement du global Jinja, ligne ~279)
- `app/api/templates/base.html` (seulement la balise `<html>`), `app/api/templates/ui.css`
- `app/api/reglages_web.py` (route `/reglages/theme` et `_context`), `app/api/templates/reglages.html` (onglet Thème)
- `tests/test_mode_sombre.py` (nouveau)

## Constat (vérifié)
- `_sauvegarde_avant_theme/` est une sauvegarde d'avant le thème « Liquid glass » (verre) : aucune tentative de thème sombre.
- Les couleurs sont déjà des variables : primitives (`--n-*`, `--ink-*`, `--amber-*`…) puis tokens de rôle (`--c-*`, `--st-*`)
  dans `ui.css` (inclus par `base.html`). Aucune couleur en dur dans les templates HTML.
- `app/theme.py` enregistre le style (`classique` | `verre`) dans `data/interface.json`, clé `theme` ; `<html data-theme="…">`.

## 1. Préférence (app/theme.py)

Le style (classique / verre) ne change pas. Nouvelle préférence séparée, même fichier `data/interface.json`, clé `mode` :
```python
MODES = [("systeme", "Système", "Suit le réglage clair ou sombre de Windows."),
         ("clair", "Clair", "Toujours clair."),
         ("sombre", "Sombre", "Toujours sombre, plus reposant le soir.")]
MODE_DEFAUT = "systeme"
def mode_actuel() -> str            # comme actuel() : valeur inconnue ou fichier illisible -> MODE_DEFAUT
def choisir_mode(mode: str) -> str  # comme choisir() : ValueError si inconnu ; garde la clé "theme" existante
```
`app/api/main.py` : `templates.env.globals["mode"] = _theme.mode_actuel` à côté de `theme`.
`base.html` : `<html lang="fr" data-theme="{{ theme() }}" data-mode="{{ mode() }}">`.

## 2. CSS (ui.css) : `light-dark()` sur les tokens de rôle

Principe : les valeurs claires actuelles ne changent PAS ; chaque token de rôle devient `light-dark(<valeur claire actuelle>, <valeur sombre>)`,
et le mode se règle avec `color-scheme` :
```css
html[data-mode=clair]   { color-scheme: light; }
html[data-mode=sombre]  { color-scheme: dark; }
html[data-mode=systeme] { color-scheme: light dark; }   /* suit prefers-color-scheme */
html[data-theme=verre]  { color-scheme: light; }          /* Liquid glass reste clair (fond en dégradé clair) */
```
Retire `color-scheme: light;` du bloc `:root` des tokens de rôle (il est remplacé par ces règles).
Ajoute un bloc de primitives sombres dans la section 1 (`--d-*`), puis utilise-les dans les tokens de rôle :

| token | clair (inchangé) | sombre |
|---|---|---|
| --c-bg | var(--n-25) | #0f141b |
| --c-surface | var(--n-0) | #161c25 |
| --c-sunken | var(--n-50) | #0b0f15 |
| --c-hover | var(--n-50) | #1e2631 |
| --c-selected | var(--ink-100) | #1f2a44 |
| --c-track | var(--n-100) | #263040 |
| --c-border | var(--n-200) | #2a3340 |
| --c-border-strong | var(--n-300) | #3a4554 |
| --c-border-input | var(--n-400) | #5f6a79 |
| --c-text | var(--n-900) | #e8ecf2 |
| --c-text-2 | var(--n-800) | #cdd4de |
| --c-text-muted | var(--n-600) | #9aa4b2 |
| --c-icon | var(--n-500) | #8a94a3 |
| --c-accent | var(--ink-600) | #4a62d0 |
| --c-accent-hover | var(--ink-700) | #5b72dc |
| --c-accent-soft | var(--ink-50) | #1c2540 |
| --c-link | var(--ink-650) | #9db0ff |
| --c-focus | var(--ink-400) | #7f95f0 |
| --c-score-hi | var(--n-900) | #e8ecf2 |
| --c-score-mid | var(--n-500) | #8a94a3 |
| --c-score-lo | var(--n-300) | #4a5462 |

Statuts (fond / texte / pastille / ligne) en sombre :
neutral #232b36 / #d5dbe3 / #7d8794 ; gate #3a2a0c / #ffcf7a / #e8a127 / ligne #7a5a1c ;
flight #0f2a40 / #8fd0ff / #288dd4 ; done #0d2e1d / #7fe0a8 / #0fa05c ; stop #3a1515 / #ff9d97 / #db423c ;
win #0b2e2d / #7fe3dc / #18a7a1 / ligne #1d5f5b.

Nouveaux tokens pour remplacer les couleurs en dur hors des sections 1-2 :
- `--c-on-accent: #fff` (texte sur l'accent, identique en clair et en sombre : 5,3:1 sur #4a62d0) → `.btn-primary`,
  `.wz-steps [data-state=current] .wz-num`, la pastille ligne ~910 (`background: var(--c-accent); color: #fff`).
- `--c-on-danger: light-dark(#fff, var(--n-900))` → ligne ~995 (`color: #fff; background: var(--st-stop-fg)`).
- `--c-on-text: light-dark(#fff, var(--n-900))` → `.chip[aria-pressed=true]` (fond = --c-text).
- `--st-gate-hover: light-dark(#ffe6b3, #4a3510)` → `.stage[data-tone=gate][data-has]:hover`.
- `--c-veil: light-dark(rgb(255 255 255 / 0.94), rgb(22 28 37 / 0.94))` → barre ligne ~545 (`background: rgb(255 255 255 / 0.94)`).
- reflet ligne ~307 (`rgb(255 255 255 / .55)`) → `light-dark(rgb(255 255 255 / .55), rgb(255 255 255 / .08))`.
- Ombres et voiles `rgb(21 27 37 / …)` : garde-les (plus sombres = invisibles en sombre, sans gêne).
- `.preview iframe { background: #fff }` : garde-le (aperçu d'un CV, document blanc par nature).
- Ne touche pas aux règles `html[data-theme=verre]` ni à `.theme-preview` (aperçus des styles), sauf pour y remplacer `#fff`
  si un token ci-dessus convient sans changer le rendu clair.

Vérifie avec `grep -nE "#[0-9a-fA-F]{3,8}\b|rgb\(" ui.css` qu'il ne reste, hors sections 1-2, que : ombres/voiles rgb(21 27 37 …),
`.preview iframe`, le thème verre et `.theme-preview`.

## 3. Réglages → Thème

Dans le formulaire existant (`POST /reglages/theme`), au-dessus des styles : un `<fieldset>` « Clair ou sombre » avec 3 radios
`name="mode"` (valeurs de `MODES`, libellé + description en `.hint`, celle de `mode_actuel()` cochée). Sous la description
de « Liquid glass », ajoute « Toujours clair. ».
`reglages_web.save_theme` : `T.choisir(theme)` si le champ `theme` est présent, `T.choisir_mode(mode)` si `mode` est présent ;
`ValueError` → `_error` comme aujourd'hui. `_context` : ajoute `modes` (= `T.MODES`) et `mode_actuel`.

## Tests (tests/test_mode_sombre.py)

1. `mode_actuel()` vaut "systeme" sans fichier ; `choisir_mode("sombre")` puis `mode_actuel() == "sombre"` et la clé `theme`
   existante est conservée ; `choisir_mode("violet")` → ValueError.
2. `POST /reglages/theme` avec `mode=sombre` → la page d'accueil (`/`) rend `data-mode="sombre"` sur `<html>`.
3. Contrastes (WCAG, calcul de luminance relative en Python dans le test) en lisant `ui.css` : pour chaque token
   `--c-text`, `--c-text-2`, `--c-text-muted`, `--c-link` : la valeur sombre (2e argument de `light-dark(...)`, en hex) a un
   contraste ≥ 4,5 avec la valeur sombre de `--c-bg` ET de `--c-surface` ; `--c-icon` et `--c-border-input` ≥ 3 avec `--c-surface` ;
   pour chaque statut (neutral, gate, flight, done, stop, win) : sombre `--st-X-fg` ≥ 4,5 sur sombre `--st-X-bg` ;
   `#ffffff` sur `--c-accent` sombre ≥ 4,5 ; `--c-on-danger` sombre sur `--st-stop-fg` sombre ≥ 4,5.
   Les valeurs CLAIRES de ces tokens sont inchangées par rapport à aujourd'hui : compare-les à une liste figée dans le test
   (ex. `--c-bg` clair == `var(--n-25)`).
4. Aucune couleur en dur restante hors des exceptions listées en section 2 (même grep que ci-dessus, dans le test).

Critère final : `.venv\Scripts\python.exe -m pytest -q` passe en entier (617 tests avant ce lot).
