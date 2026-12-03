# Jooble : passer la pop-up d'abonnement pendant le remplissage

## Problème
Quand une offre Jooble n'a pas de lien employeur (`apply_url` vide), `fill_and_wait` (app/agents/executor.py)
ouvre la page Jooble `https://fr.jooble.org/desc/<id>` (ou `/away/<id>`). Jooble y affiche une pop-up
d'abonnement (« Nos abonnés sont embauchés X fois plus vite… ») qui recouvre la page. Le remplissage bloque.
En bas de la pop-up, un lien permet de la fermer. Ses libellés connus : « Passer pour l'instant »,
« Passer pour le moment », « Continuer sans abonnement ».
Sur la page `desc`, le bouton « Postuler » est un lien `<a data-test-name="_awayButtonTop" href="https://fr.jooble.org/away/…" target="_blank">`
qui mène au site de l'employeur.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py`
- `tests/fixtures/jooble_like.html` (nouveau)
- `tests/fixtures/jooble_employer_form.html` (nouveau)
- `tests/test_jooble_popup.py` (nouveau)

## Comportement attendu (app/agents/executor.py)
1. Nouvelle constante `JOOBLE_SKIP_RE = re.compile(r"passer pour (l['’]instant|le moment)|continuer sans abonnement", re.I)`.
2. Nouvelle fonction `skip_jooble_popup(page, timeout_ms: int = 4000) -> bool` :
   - toutes les 250 ms, jusqu'à `timeout_ms`, cherche un élément **visible** `a`, `button` ou `[role=button]`
     dont le texte (espaces normalisés) correspond à `JOOBLE_SKIP_RE` (utiliser `page.get_by_text(JOOBLE_SKIP_RE)`
     ou un locator équivalent) ;
   - s'il en trouve un : clic, attend 500 ms, renvoie `True` ;
   - sinon renvoie `False` à la fin du délai. Ne lève jamais d'exception (try/except, log en `info`).
3. Nouvelle classe `JoobleAdapter(GenericAdapter)`, `name = "jooble"`, avec `open_form(page)` :
   - appelle `skip_jooble_popup(page)` ;
   - si un lien `a[data-test-name="_awayButtonTop"]` (à défaut `a[href*="/away/"]`) existe : lit son `href`
     **absolu** (`el.href` en JS) et fait `page.goto(href, wait_until="domcontentloaded")` dans le **même onglet**
     (ne pas cliquer : le lien ouvre un nouvel onglet que `fill_and_wait` ne suivrait pas) ;
   - puis rappelle `skip_jooble_popup(page, timeout_ms=2000)` (la pop-up peut réapparaître) ;
   - `page.wait_for_load_state("domcontentloaded")`.
4. `pick_adapter` : renvoie `JoobleAdapter()` si `"jooble." in u` (avant le `return GenericAdapter()`).
5. Dans `fill_and_wait`, juste après `adapter.open_form(page)` et le `wait_for_load_state` :
   si `adapter.name == "jooble"`, re-choisir l'adaptateur selon l'URL atteinte :
   `adapter = pick_adapter(page.url)` puis `adapter.defer_questions = answerer is not None`, puis
   `adapter.open_form(page)` si ce nouvel adaptateur n'est pas Jooble (ex. Jooble → Lever). Si on est
   toujours sur Jooble, garder `JoobleAdapter` (son `fill` est celui de `GenericAdapter`).
6. Ne rien changer d'autre dans le comportement existant (Lever, Greenhouse, Ashby, générique).

## Fixtures de test
- `tests/fixtures/jooble_employer_form.html` : formulaire simple (`<form>`) avec `input#first_name` (label « Prénom »),
  `input#last_name` (« Nom »), `input#email` type email (« Email »), et `button type=submit` « Envoyer ma candidature ».
- `tests/fixtures/jooble_like.html` : page d'offre avec un titre, un lien
  `<a data-test-name="_awayButtonTop" href="jooble_employer_form.html" target="_blank">Postuler</a>`, et un script qui,
  **300 ms après le chargement**, ajoute une pop-up : un fond `position:fixed; inset:0; z-index:1000` qui recouvre
  toute la page (bloque les clics), contenant le texte « Nos abonnés sont embauchés 3 fois plus vite », un bouton
  « Continuer avec Google » (ne fait rien) et un lien `<a href="#" id="skip">LIBELLE</a>` qui supprime la pop-up au clic
  (`preventDefault`). LIBELLE vaut « Passer pour l'instant » par défaut, ou la valeur du paramètre d'URL `?skip=…`
  (ex. `?skip=Passer%20pour%20le%20moment`). Même si la pop-up est supprimée, elle ne doit pas revenir.

## Tests (tests/test_jooble_popup.py, Chromium headless, aucun appel réseau)
`pytest.importorskip("playwright")` en tête. URLs de fixtures en `Path(...).as_uri()`.
1. `test_pick_adapter_jooble` : `pick_adapter("https://fr.jooble.org/desc/-123?x=1").name == "jooble"` et idem pour `/away/`.
2. `test_skip_popup_libelles` (paramétré sur « Passer pour l'instant », « Passer pour le moment », « Continuer sans abonnement ») :
   ouvre `jooble_like.html?skip=…`, `skip_jooble_popup(page)` renvoie `True`, et le texte « Nos abonnés sont embauchés »
   n'est plus visible.
3. `test_skip_popup_absente` : page `jooble_employer_form.html` (pas de pop-up), `skip_jooble_popup(page, timeout_ms=600)`
   renvoie `False` sans exception.
4. `test_open_form_va_chez_employeur` : ouvre `jooble_like.html`, `JoobleAdapter().open_form(page)`, l'URL finit par
   `jooble_employer_form.html`, un seul onglet ouvert, puis `JoobleAdapter().fill(page, ApplicantData(first_name="Camille",
   last_name="Exemple", email="camille@example.org"))` remplit `#first_name`, `#last_name` et `#email` (vérifier `input_value`).
5. `pytest` complet doit passer (aucune régression).
