# Remplisseur générique : ouvrir le formulaire caché derrière « Postuler », ne jamais planter sans bandeau

## Problème (cas réel : pmejob.fr)
L'offre d'origine d'une offre Jooble est sur `https://www.pmejob.fr/emploi/…-1055589`. C'est la page de
**l'annonce** ; le formulaire s'ouvre dans une fenêtre après deux clics :
1. bouton « Postuler en un clic » → fenêtre « Se connecter / Créer un compte » ;
2. bouton « Postuler sans compte » → formulaire Prénom, Nom, Email, Téléphone, CV (fichier), Message,
   bouton « Envoyer ma candidature ».
Il y a aussi un bandeau de cookies (« Refuser » / « Accepter ») et un champ email **caché** d'alerte emploi
(`<input type="email" id="amLEmail">`).

Aujourd'hui `GenericAdapter.open_form` ne fait rien ; `fill` essaie de remplir le champ caché `#amLEmail`,
`Locator.fill` attend 30 s puis lève `TimeoutError` ; l'exception remonte de `fill_and_wait` : le Chromium reste
ouvert **sans bandeau JobHunter**, l'utilisateur ne sait pas quoi faire.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py` : `GenericAdapter.open_form`, `GenericAdapter.fill`, `GenericAdapter._put`,
  `fill_and_wait` (seulement autour de `adapter.fill(page, data)`) + nouvelles constantes de module.
- `tests/fixtures/pmejob_like.html` (nouveau)
- `tests/test_formulaire_generique.py` (nouveau)

Ne pas modifier les adaptateurs Lever, Greenhouse, Ashby, Jooble (ils redéfinissent `open_form` : rien ne change
pour eux).

## Comportement attendu
### 1. `GenericAdapter._put` : jamais de longue attente
- `el.fill(str(value), timeout=3000)` et `el.set_input_files(str(value), timeout=5000)`.
- Entourer l'écriture d'un `try/except Exception` : en cas d'échec, `return False` (le champ sera listé à compléter
  par la suite normale de `fill` s'il est requis et visible). Ne pas marquer `dataset.jh` en cas d'échec.

### 2. `GenericAdapter.fill` : ignorer les champs invisibles
Dans la boucle heuristique, juste après le test `info["done"] or info["type"] in (...)` : si `not info["visible"]`
et `info["type"] != "file"` → `continue` (les `<input type=file>` sont souvent cachés derrière un bouton stylé :
on les garde).

### 3. `GenericAdapter.open_form` : aller jusqu'au formulaire (générique, aucun nom de site)
Constantes de module :
```python
COOKIE_REFUSE_RE = re.compile(r"^\s*(tout refuser|refuser|continuer sans accepter|reject all|decline)\s*$", re.I)
APPLY_NO_ACCOUNT_RE = re.compile(r"(postuler|candidater|continuer|apply)\s+(sans|without)\s+(compte|inscription|account)", re.I)
APPLY_RE = re.compile(r"^\s*(je\s+)?(postuler|candidater|postule)\b|^\s*apply\b|postuler (en un clic|maintenant|à cette offre)", re.I)
NEVER_CLICK_RE = re.compile(r"connecter|connexion|log ?in|sign ?in|cr[ée]er (un|mon) compte|inscri|sign ?up|envoyer|submit", re.I)
```
Fonction utilitaire `_form_visible(page) -> bool` : vrai s'il y a au moins un `input[type=file]` dans la page
**et** au moins 2 champs `input` visibles de type texte/email/tel (évaluer en JS : `getBoundingClientRect` non nul,
types `text`, `email`, `tel`, ou sans type).

Fonction utilitaire `_click_text(page, regex) -> bool` : parmi les éléments visibles `button, a, [role=button],
input[type=button]`, prend le premier dont le texte (ou `value` / `aria-label`) correspond à `regex` et ne
correspond pas à `NEVER_CLICK_RE` ; clique dessus (`timeout=3000`), puis `page.wait_for_timeout(1200)` ; renvoie
True si un clic a eu lieu. Toute exception → False. Lire les textes d'un seul `page.evaluate` (liste des
candidats avec un index), puis cliquer via `page.locator(...).nth(i)` : ne pas boucler sur des centaines de
locators Playwright.

`GenericAdapter.open_form(page)` :
1. `_click_text(page, COOKIE_REFUSE_RE)` (bandeau de cookies : on refuse, une seule fois).
2. Jusqu'à 3 tours : si `_form_visible(page)` → stop. Sinon essayer `_click_text(page, APPLY_NO_ACCOUNT_RE)`,
   sinon `_click_text(page, APPLY_RE)` ; si aucun clic → stop.
3. Si un clic a ouvert un **nouvel onglet** : ce n'est pas géré ici (laisser comme aujourd'hui).
4. Rien ne doit lever d'exception (tout dans des `try/except`, log `info`).

### 4. `fill_and_wait` : toujours un bandeau
Entourer `report = adapter.fill(page, data)` d'un `try/except Exception as e` : log `warning`, puis
`report = FillReport()` et `report.left_for_you.append("formulaire non reconnu : remplis-le toi-même")`. La suite
(bandeau « JobHunter : relis tout… | À compléter : … », capture, attente de ta décision) continue normalement.

## 5. Tests (tests/test_formulaire_generique.py)
Avec Playwright réel en `headless=True` sur un fichier local (s'inspirer des tests existants qui chargent
`tests/fixtures/*.html`, par ex. `tests/test_jooble_popup.py` ; si Chromium n'est pas installé, `pytest.skip`).

`tests/fixtures/pmejob_like.html` (aucun réseau, tout en JS inline) :
- un bandeau cookies avec boutons « Refuser » et « Accepter » (« Refuser » le cache) ;
- un `<input type="email" id="amLEmail" style="display:none">` hors formulaire ;
- un bouton « Postuler en un clic » qui affiche une fenêtre avec « Se connecter et postuler » (qui, si on le
  clique, met `document.body.dataset.login = "1"`) et un bouton « Postuler sans compte » ;
- « Postuler sans compte » affiche un formulaire : inputs `placeholder="Marie"` (label « Prénom »),
  `placeholder="Dupont"` (label « Nom »), `type=email` (label « Email »), `type=tel` (label « Téléphone »),
  `type=file` (label « CV »), `textarea` (label « Message »), bouton « Envoyer ma candidature »
  (qui met `document.body.dataset.sent = "1"` s'il est cliqué).

Tests :
1. `test_ouvre_le_formulaire_sans_compte` : `GenericAdapter().open_form(page)` puis `fill(page, data)` (un
   `ApplicantData` construit comme dans les tests existants, avec un vrai petit fichier PDF temporaire pour le CV)
   → prénom, nom, email, téléphone remplis ; CV joint ; `body.dataset.login` et `body.dataset.sent` absents ;
   le bandeau cookies est caché.
2. `test_champ_cache_ignore` : sur une page contenant seulement le `#amLEmail` caché et un champ email visible,
   `fill` remplit le visible, ne touche pas au caché, et dure moins de 10 s.
3. `test_put_echoue_vite` : `_put` sur un champ désactivé (`disabled`) renvoie False en moins de 5 s.
4. `pytest` complet passe.
