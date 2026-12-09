# Teamtailor : ne plus prendre « Connexion » pour le bouton d'envoi

## Problème (constaté sur dotworld.teamtailor.com, 7 décembre 2026)
Une page d'offre Teamtailor contient deux formulaires :
1. `<form action="…/fr/auto_join">` (connexion à l'espace candidat) avec `<button type="submit">Connexion</button>` ;
2. `<form id="job-application-form" action="…/applications">`, qui n'apparaît qu'après le clic sur « Postuler »
   (ouvert par `open_form`). Son bouton d'envoi est `<input type="submit" name="commit" value="Envoyer ma candidature">`
   (« Submit application » en anglais). Il contient aussi un bouton « Postuler via LinkedIn ».

Le formulaire de connexion est placé AVANT le formulaire de candidature dans la page. `GenericAdapter.submit_button` essaie
`SUBMIT_SELECTORS` dans l'ordre, et `button[type=submit]` trouve « Connexion » en premier : l'agent marque et clique
le mauvais bouton (et `problems()` vérifie le mauvais formulaire). Ce bug touche tout site où un autre formulaire
(connexion, newsletter, recherche) précède le formulaire de candidature.

Champs Teamtailor relevés sur la vraie page : `#candidate_first_name`, `#candidate_last_name`, `#candidate_email`,
`#candidate_phone`, CV `input[type=file]#candidate_resume_remote_url`, fichier complémentaire
`input[type=file]#candidate_file_remote_url`, lettre (selon l'offre)
`textarea[name="candidate[job_applications_attributes][0][cover_letter]"]`.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py` : `GenericAdapter.submit_button`, nouvelle classe `TeamtailorAdapter`, `pick_adapter`,
  nouvelle constante `OTHER_FORM_RE`
- `tests/fixtures/teamtailor_like.html` (nouveau)
- `tests/test_teamtailor.py` (nouveau)

Ne pas toucher à `fill`, `open_form`, `_auto_decision`, `_wait_for_decision`, `fill_and_wait`, ni aux autres adaptateurs.

## Comportement attendu

### 1. `GenericAdapter.submit_button` (générique, tous les sites)
- Constante de module :
  `OTHER_FORM_RE = re.compile(r"login|log_in|signin|sign_in|sign-in|connexion|auto_join|newsletter|subscribe|abonn|search|recherche|alert", re.I)`
- Collecter, dans l'ordre de `SUBMIT_SELECTORS` puis de la page, les candidats **visibles** et non tiers
  (`not _is_third_party(el)`), comme aujourd'hui, sans doublon (un même élément peut correspondre à deux sélecteurs :
  dédoublonner, par exemple en marquant `el.dataset.jhCand` ou en comparant via `el.evaluate`).
- Pour chaque candidat, lire en une fois via `evaluate` : le formulaire `f = el.form || el.closest('form')`,
  s'il contient un champ rempli par JobHunter (`f.querySelector('[data-jh="1"]')` non nul), et l'attribut `action`
  plus l'`id` du formulaire.
- Choix, par priorité :
  1. le premier candidat dont le formulaire contient un champ `data-jh="1"` ;
  2. sinon le premier candidat qui n'est pas dans un formulaire dont `action` ou `id` correspond à `OTHER_FORM_RE` ;
  3. sinon `None`.
- Ne jamais lever d'exception (un `evaluate` qui échoue : candidat ignoré).

### 2. `TeamtailorAdapter(GenericAdapter)`
- `name = "teamtailor"`
- `explicit = {"#candidate_first_name": "first_name", "#candidate_last_name": "last_name", "#candidate_email": "email",
  "#candidate_phone": "phone", "input[type=file]#candidate_resume_remote_url": "cv_path"}`
  (la lettre en fichier complémentaire n'est pas imposée : l'heuristique de `fill` s'en charge si son libellé le dit).
- `submit_button(page)` : d'abord `#job-application-form input[type=submit], #job-application-form button[type=submit]`,
  premier élément visible et non tiers ; sinon `super().submit_button(page)`.

### 3. `pick_adapter`
Ajouter, après Ashby et avant Jooble : `if ats_type == "teamtailor" or "teamtailor.com" in u: return TeamtailorAdapter()`.

## Tests

### Fixture `tests/fixtures/teamtailor_like.html` (HTML statique, aucun réseau)
Reproduire la vraie page : en haut, `<form action="/fr/auto_join"><input type="email" name="full_email"><button type="submit" id="connexion">Connexion</button></form>`.
Un bouton visible `<button id="postuler" type="button">Postuler</button>` qui, au clic (petit script inline), affiche
(`hidden = false`) un `<form id="job-application-form" action="/applications" hidden>` placé APRÈS le formulaire de
connexion, contenant : `#candidate_first_name`, `#candidate_last_name`, `#candidate_email` (type email, required),
`#candidate_phone` (type tel), `<input type="file" id="candidate_resume_remote_url">`, la textarea cover_letter,
un `<button type="button">Postuler via LinkedIn</button>`, et `<input type="submit" name="commit" id="envoyer" value="Envoyer ma candidature">`.
Chaque soumission de formulaire est interceptée par un script (`preventDefault`, puis `document.body.dataset.sent = <id ou action du form>`).

### `tests/test_teamtailor.py` (Chromium headless, comme `tests/test_bouton_tiers.py`, skip si Chromium absent)
1. `pick_adapter("https://dotworld.teamtailor.com/jobs/1")` et `pick_adapter("https://careers.acme.fr/jobs/1", "teamtailor")`
   sont des `TeamtailorAdapter`.
2. Fixture + `TeamtailorAdapter().open_form(page)` : le formulaire `#job-application-form` est visible ;
   `submit_button` renvoie `#envoyer` (pas `#connexion`).
3. Même fixture avec `GenericAdapter` : après `open_form` puis `fill` avec un `ApplicantData` de test (prénom, nom, email,
   téléphone, CV = un fichier temporaire), `submit_button` renvoie `#envoyer` (règle 1 : formulaire avec `data-jh="1"`).
4. `GenericAdapter` sans `fill` (aucun champ marqué) : `submit_button` renvoie quand même `#envoyer` (règle 2 :
   le formulaire `auto_join` est écarté).
5. Page contenant seulement le formulaire de connexion (retirer le reste via `page.evaluate`) : `GenericAdapter().submit_button` renvoie `None`.
6. `TeamtailorAdapter().fill(...)` remplit prénom, nom, email, téléphone et le CV (`report.filled` / `report.uploaded`).
7. Aucun test ne clique sur un bouton d'envoi : `document.body.dataset.sent` reste absent.
8. `pytest` complet doit passer, en particulier `tests/test_bouton_tiers.py`, `tests/test_formulaire_generique.py`,
   `tests/test_executor.py`, `tests/test_captcha_seulement.py`.

## Correction après relecture (essai 2)
Dans `GenericAdapter.submit_button`, le test `OTHER_FORM_RE` est fait AVANT la règle 1 : un formulaire rempli par
JobHunter (`data-jh="1"`) est écarté si son `action` ou son `id` correspond au motif. Or `search` correspond aussi
à « research » : une candidature dont l'action vaut `/jobs/42-research-engineer/applications` serait ignorée.
- Ordre à respecter : si `info["filled"]` -> ce candidat est choisi (règle 1), sans regarder `OTHER_FORM_RE` ;
  sinon seulement, écarter le candidat si `OTHER_FORM_RE` correspond, et garder le premier restant (règle 2).
- `OTHER_FORM_RE` : remplacer `search` par `(?<!re)search` (et garder `recherche`).
- Tests à ajouter dans `tests/test_teamtailor.py` (même fixture, via `page.evaluate` pour changer l'attribut) :
  a) formulaire de candidature avec `action="/jobs/42-research-engineer/applications"`, après `fill` :
     `GenericAdapter().submit_button` renvoie `#envoyer` ;
  b) même action, sans `fill` : renvoie aussi `#envoyer` (le motif ne doit plus correspondre à « research ») ;
  c) `OTHER_FORM_RE` correspond à `/fr/auto_join`, `/search`, `/recherche` et pas à `/research-engineer/applications`.
