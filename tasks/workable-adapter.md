# Tâche : WorkableAdapter (apply.workable.com)

Branche : `neon/workable-adapter`. Ne touche à AUCUN autre fichier que ceux listés ici :
`app/agents/executor.py`, `tests/fixtures/workable_like.html` (nouveau), `tests/test_workable.py` (nouveau).

## Pourquoi
Workable est l'ATS n° 1 des entreprises suivies (51 sur 340 dans `data/ats_detectes.json`), mais
`pick_adapter` le confie à `GenericAdapter`. Les champs Workable ont des attributs stables qu'il faut viser
directement, et sa fenêtre de cookies doit être refusée.

## Structure réelle du formulaire (relevée le 10/12/2026 sur apply.workable.com/…/j/A330D28635/apply)
Page React. URL d'offre : `https://apply.workable.com/<slug>/j/<CODE>/` (présentation) ;
formulaire : `…/j/<CODE>/apply/`. Les liens courts `https://apply.workable.com/j/<CODE>/apply` redirigent.
- `input[name=firstname]`, `input[name=lastname]`, `input[type=email][name=email]` (aussi `data-ui` = même nom)
- `input[type=tel][name=phone]` (id `input_phone`, widget intl-tel-input avec un bouton indicatif `+33`)
- `input[name=address]` (souvent obligatoire), `input[name=city]`, `input[name=postcode]`, `input[name=country]`
- CV : `input[type=file][data-ui=resume]` (id aléatoire, `tabindex=-1`, dans une zone `data-role=dropzone`)
- `textarea[name=cover_letter]` (data-ui `cover_letter`)
- Questions de l'entreprise : `textarea[name^=QA_]`, `fieldset[role=radiogroup]` avec `input[type=radio][name^=QA_]`,
  cases personnalisées `div[role=checkbox][aria-checked]` contenant un `input[type=checkbox]` caché.
- Consentement : `input[type=checkbox][name=gdpr]` dans un `div[role=checkbox]`.
- Bouton « Import resume from » : `button[type=button]` (PAS l'envoi).
- Envoi : `button[type=submit][data-ui=apply-button]` (« Submit application »).
- Bandeau cookies : `[role=dialog]` avec `button[data-ui=cookie-consent-decline]` (« Decline all »),
  `cookie-consent-accept`, `cookie-consent-settings`.

## Comportement attendu (dans `app/agents/executor.py`)
1. Nouvelle classe `WorkableAdapter(GenericAdapter)`, `name = "workable"`, placée après `TeamtailorAdapter`,
   avec une docstring courte (comme les autres adaptateurs).
   `explicit` (ordre important : le CV d'abord, au cas où son import réécrirait des champs) :
   `"input[type=file][data-ui=resume]": "cv_path"`, `"input[name=firstname]": "first_name"`,
   `"input[name=lastname]": "last_name"`, `"input[name=email]": "email"`, `"input[name=phone]": "phone"`,
   `"input[name=city]": "city"`, `"textarea[name=cover_letter]": "message"`.
   `defer_questions = True` n'est PAS à changer (laisser la valeur héritée).
2. `open_form(page)` : ne lève jamais d'exception (try/except + `log.info`, comme les autres).
   - Si l'URL contient `workable.com` et que son chemin (sans `?…`/`#…`) ne finit pas par `/apply` ou `/apply/` :
     `page.goto(<base sans / final> + "/apply/", wait_until="domcontentloaded")`.
   - Clique `button[data-ui=cookie-consent-decline]` s'il est visible (jamais « Accept all »).
   - Attend `input[name=firstname]` (15 s) ; s'il n'arrive pas : `log.warning("Formulaire Workable introuvable sur %s", page.url)`.
3. `submit_button(page)` : le premier `button[data-ui=apply-button]` visible ; sinon repli sur `super().submit_button(page)`.
   Ne lève jamais d'exception.
4. `pick_adapter` : `if ats_type == "workable" or "workable.com" in u: return WorkableAdapter()`, avant le repli générique.
   Mets à jour le commentaire du repli si besoin.
5. Le reste (cases à cocher, consentement gdpr, adresse, questions QA_) est laissé au comportement hérité :
   cases et listes obligatoires → `left_for_you`, jamais cochées par l'adaptateur.

## Fixture `tests/fixtures/workable_like.html`
Page statique sans réseau ni script externe qui reproduit la structure ci-dessus dans un `<main><form>` :
tous les champs listés (avec `required` comme sur la vraie page sur firstname, lastname, email, phone, address,
CV, cover_letter, un `textarea name=QA_1` « What are your current salary expectations? » obligatoire, un
`fieldset role=radiogroup` QA_2 YES/NO obligatoire, la case gdpr), le bouton « Import resume from »
(type=button) AVANT le bouton d'envoi, un `[role=dialog]` cookies avec les 3 boutons. Petit script inline :
le clic sur `cookie-consent-decline` ou `cookie-consent-accept` retire la boîte de dialogue ;
`form.onsubmit = e => { e.preventDefault(); document.body.dataset.submitted = "1"; }`.

## Tests `tests/test_workable.py` (même modèle que `tests/test_teamtailor.py` : fixture `browser` Chromium
headless avec `pytest.skip` si indisponible, `_data(tmp_path)` avec un faux PDF, aucun clic d'envoi)
- `pick_adapter("https://apply.workable.com/j/A330D28635/apply")`, `pick_adapter("https://apply.workable.com/acme/j/ABC/")`
  et `pick_adapter("https://careers.acme.fr/jobs/1", "workable")` → `WorkableAdapter`, `name == "workable"`.
- `open_form` sur la fixture : la boîte cookies a disparu, et `page.goto` n'a PAS été appelé (l'URL `file://`
  ne contient pas `workable.com`).
- Test unitaire de la règle d'URL sans navigateur : une fausse page (classe minimale avec `url` et `goto`
  qui enregistre l'adresse, `locator(...)` renvoyant un objet dont `count()` = 0 / `is_visible()` = False,
  `wait_for_selector` qui lève) : `https://apply.workable.com/acme/j/ABC/` → goto `…/acme/j/ABC/apply/` ;
  `…/j/ABC/apply` et `…/j/ABC/apply/?utm=x` → aucun goto. `open_form` ne lève pas.
- `fill` : firstname/lastname/email/phone/city remplis, CV déposé (`report.uploaded` non vide), `cover_letter`
  rempli avec `data.message` ; `address`, la question QA_2 (radio) et QA_1 ne sont pas inventés (valeurs vides,
  radio non cochée) : `report.left_for_you` contient une entrée pour address (son label ou `[name='address']`)
  et au moins une entrée contenant « case à cocher » (la question radio) ; gdpr n'est PAS coché (`page.locator("input[name=gdpr]").is_checked()` faux).
- `submit_button` renvoie le bouton `data-ui=apply-button` (texte « Submit application »), jamais « Import resume from »,
  et `document.body.dataset.submitted` reste absent.

## Critères de réussite
- `pytest` passe en entier (`.venv/Scripts/python -m pytest -q`).
- `git diff --stat` + fichiers nouveaux : uniquement les 3 fichiers listés.
