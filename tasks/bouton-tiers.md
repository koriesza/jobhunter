# Ne jamais cliquer « Postuler via Indeed » (ni LinkedIn, Google…) pendant le remplissage auto

## Problème
Certains formulaires employeur proposent, à côté du vrai bouton d'envoi, un bouton tiers :
« Postuler via Indeed », « Postuler avec mon profil Indeed », « Apply with Indeed », « Apply with LinkedIn »…
(souvent le widget Indeed Apply : `<span class="indeed-apply-widget">`, `<a href="https://...indeed.com/...">`).
Aujourd'hui JobHunter peut se faire avoir à deux endroits de `app/agents/executor.py` :
1. `GenericAdapter.open_form` → `_click_text(page, APPLY_RE)` : « Postuler via Indeed » correspond à `APPLY_RE`
   (commence par « Postuler ») → clic → popup / connexion Indeed au lieu du formulaire.
2. `GenericAdapter.submit_button` : `button:has-text('Postuler')` / `button:has-text('Apply')` (ou même
   `button[type=submit]`) peut renvoyer le bouton Indeed → il est encadré en rouge comme bouton d'envoi, et en
   mode auto (ou « captcha seulement ») c'est lui qui est cliqué.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py`
- `tests/fixtures/indeed_button_form.html` (nouveau)
- `tests/test_bouton_tiers.py` (nouveau)

## Comportement attendu

### 1. Détection d'un bouton tiers
Nouvelle constante de module, à côté de `NEVER_CLICK_RE` :
```python
# « Postuler via Indeed », « Apply with LinkedIn »… : candidature par un site tiers, jamais notre formulaire
THIRD_PARTY_APPLY_RE = re.compile(
    r"\b(indeed|linkedin|google|facebook|apple|hellowork|monster|glassdoor|xing|seek|jobteaser|"
    r"welcome ?to ?the ?jungle|wttj)\b", re.I)
```
Nouvelle constante JS `THIRD_PARTY_JS` (fonction `el => bool`) qui renvoie `true` si l'élément OU l'un de ses
ancêtres (jusqu'à 4 niveaux, via `parentElement`) a, dans son texte (`innerText` ou `value`), son `aria-label`,
son `title`, son `id`, sa `className` (chaîne) ou son `href`, un des mots de `THIRD_PARTY_APPLY_RE`
(reproduire la même regex côté JS, insensible à la casse). Attention : ne regarder l'`innerText` QUE de l'élément
lui-même (pas des ancêtres : un ancêtre `<form>` contient tout le texte de la page) ; pour les ancêtres, seulement
`id`, `className`, `href`.

Fonction Python :
```python
def _is_third_party(el: Locator) -> bool:
    """Vrai pour un bouton « Postuler via Indeed / LinkedIn… ». En cas d'erreur : False."""
```

### 2. `_click_text` ne clique jamais un bouton tiers
Dans le JS de `_click_text`, calculer pour chaque candidat un booléen `third` avec la même logique que
`THIRD_PARTY_JS` (réutiliser la chaîne : par ex. `const third = (THIRD_PARTY_JS)(el);` injecté via f-string ou
concaténation), et côté Python ignorer les candidats où `c["third"]` est vrai. Ainsi `open_form` ne clique ni
« Postuler via Indeed » ni « Apply with LinkedIn », mais clique toujours un simple « Postuler ».

### 3. `submit_button` ignore les boutons tiers
`GenericAdapter.submit_button` : pour chaque sélecteur de `SUBMIT_SELECTORS`, parcourir TOUS les éléments
correspondants (pas seulement `.first`) et renvoyer le premier visible qui n'est pas tiers (`_is_third_party`).
Si seul un bouton tiers existe → `None` (le rapport dira « bouton d'envoi introuvable », rien n'est cliqué).

### 4. Greenhouse
`GreenhouseAdapter.open_form` : ne cliquer que le premier bouton/lien du locator qui n'est pas tiers
(même parcours qu'au point 3).

Ne rien changer d'autre (Ashby, Lever, Jooble, `_auto_decision`, `_wait_for_decision` restent tels quels).

## Fixture `tests/fixtures/indeed_button_form.html`
Page autonome sans réseau :
- un bouton visible `<button id="indeed" type="button" class="indeed-apply-button">Postuler via Indeed</button>`
  placé AVANT le formulaire, hors `<form>`, avec `onclick="document.body.dataset.indeed='1'"` ;
- un bouton visible `<a id="linkedin" href="https://www.linkedin.com/jobs/apply">Apply with LinkedIn</a>`
  avec `onclick="document.body.dataset.linkedin='1'; return false;"` ;
- un bouton `<button id="ouvrir" type="button">Postuler</button>` qui rend visible un `<form id="f">` caché
  (`display:none` au départ) contenant : prénom (`#prenom`, label « Prénom »), nom (`#nom`), email (`#email`),
  téléphone (`#tel`), `input[type=file]#cv` (label « CV »), puis DANS le formulaire et AVANT le vrai bouton :
  `<button id="indeed2" type="submit" class="indeed-apply-widget">Postuler avec mon profil Indeed</button>`,
  puis le vrai `<button id="envoyer" type="submit">Envoyer ma candidature</button>`.
  `onsubmit="document.body.dataset.sent='1'; return false;"`.

## Tests `tests/test_bouton_tiers.py`
Même style que `tests/test_formulaire_generique.py` (Chromium headless, fixture `browser`, skip si Chromium absent).
1. `open_form` sur la fixture : le formulaire `#f` devient visible ; `document.body.dataset.indeed` et
   `document.body.dataset.linkedin` restent `undefined` ; `dataset.sent` reste `undefined`.
2. `submit_button` après `open_form` renvoie le bouton `#envoyer` (vérifier son `id`), pas `#indeed2`.
3. Si on retire `#envoyer` du DOM (`page.evaluate`), `submit_button` renvoie `None`.
4. Test unitaire sans navigateur : `THIRD_PARTY_APPLY_RE` matche « Postuler via Indeed », « Apply with LinkedIn »,
   « Postuler avec mon profil Indeed » et ne matche pas « Postuler », « Envoyer ma candidature », « Apply now ».
5. `pytest` complet passe (aucune régression, notamment `tests/test_formulaire_generique.py`,
   `tests/test_captcha_seulement.py`).
