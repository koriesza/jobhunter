# Lot 2 — assistant-demarrage : parcours /bienvenue et valeurs d'exemple

Fichiers à toucher, et seulement eux :
- `app/api/bienvenue.py`, `app/api/templates/bienvenue.html`
- `app/api/reglages_web.py`, `app/api/templates/reglages.html`
- `app/api/templates/ui.js` (seulement le petit script VIE décrit au point 1)
- `app/config.py`, `app/reglages.py`
- `app/agents/sourcer.py` (seulement France Travail, point 4)
- `config/criteres.example.yaml`
- `tests/test_assistant_demarrage.py` (nouveau)

Contexte : l'assistant a 7 étapes (`STEPS` dans bienvenue.py) : accueil, boite, connexions, recherche, sources, profil, fin.
Depuis le commit fb6410b, `load_criteres()` crée un `config/criteres.yaml` « propre » (via `reglages.creer_criteres_propre()`)
quand il n'existe pas, et `app/config.py` a `criteres_exemple()`, `choix_exemple()`, `enregistrer_choix_exemple()`,
`postes_cibles_non_choisis()` ; `source_all` et `source_alerts` (app/worker/tasks.py) ne font rien tant que
`postes_cibles_non_choisis()` est vrai. Ne modifie pas app/worker/tasks.py.

## 1. VIE à l'étape « Tes sources d'offres » (step == 'sources')

Dans `bienvenue.html`, étape `sources`, ajoute un panneau après « 2. Les entreprises que tu vises » et avant
« 3. Comment être prévenu » (renumérote : 3 = VIE, 4 = Comment être prévenu) :
- `<h2>3. Offres VIE <span class="meta">facultatif</span></h2>`
- `ui.switch('vie_actif', 'Offres VIE (Volontariat International en Entreprise)', vie_actif, 'Missions de 6 à 24 mois dans une entreprise française à l’étranger, publiées par Business France. Chaque matin, JobHunter lit celles qui sont proches de tes postes.')`
- un bloc `<div data-vie-pays>` contenant le champ « Pays acceptés » : `<textarea name="vie_pays" class="list-input" rows="3" placeholder="Allemagne&#10;Canada">` (valeurs = `vie_pays` jointes par `\n`), et le même texte d'aide que dans reglages.html : « En français ou en anglais (« Allemagne », « Canada »). Vide = tous les pays. »
- un rappel discret sous le champ : `<p class="hint">Le VIE est ouvert de 18 à 28 ans, aux ressortissants de l’Espace économique européen.</p>`

`ui.js` : ajoute un petit script (même style IIFE que celui de `[data-mail-form]`) qui masque `[data-vie-pays]`
(`el.hidden = true`) quand la case `input[name=vie_actif]` n'est pas cochée, et le montre quand elle l'est
(au chargement et sur `change`). Sans JavaScript, le bloc reste visible.

`bienvenue.py` :
- `_context` ajoute `vie_actif` (= `F.enabled("vie", c)`) et `vie_pays` (= `c["sourcing"]["vie"]["pays"]`, liste, vide par défaut).
- `save_sources` ajoute aux changements de critères :
  `("sourcing", "vie", "actif"): R.checked(form, "vie_actif")` et `("sourcing", "vie", "pays"): R.lines(form.get("vie_pays"))`
  (le même `R.update_criteres` que `entreprises_cibles`, un seul appel).
  C'est la même clé que l'interrupteur de l'onglet Fonctionnalités (`Feature("vie", ("sourcing", "vie", "actif"))`).

## 2. Mot de passe d'application Gmail (step == 'boite')

Vérifié : sur une installation neuve, Gmail est coché et le bloc `data-pour="gmail autre"` est visible ; il n'est
masqué que si Outlook est choisi. Ne change pas cette logique. Seulement :
- libellé du champ `wz-mpwd` : « Mot de passe d’application » quand `boite.choix == 'gmail'`, sinon « Mot de passe »
  (rendu serveur ; en plus, dans le script `[data-mail-form]` de ui.js, mets à jour le texte du `<label for="wz-mpwd">`
  selon le fournisseur choisi, en gardant la pastille « enregistré » qu'il contient : mets le libellé dans un
  `<span data-mpwd-label>` et ne change que ce span).
- test (voir plus bas).

## 3. Valeurs d'exemple : toujours en placeholder, jamais en value

Règle : une valeur personnelle venant d'un fichier `*.example.*` s'affiche en texte grisé (`placeholder`) dans un champ
vide. Elle disparaît dès qu'on tape et n'est jamais enregistrée par erreur.
Restent de VRAIES valeurs (réglages protecteurs ou génériques, pas personnels) : `exclusions_titre`, `entreprises_exclues`,
`contrat`, `salaire`, `teletravail`, `scoring`, les interrupteurs, et les préférences de rédaction sauf `lettre_reference`.

### 3a. Helper (app/config.py)

```python
def valeur_ou_exemple(valeurs: list, exemple: list, cle: str | None = None) -> tuple[list, list]:
    """(à afficher, placeholder). Valeurs identiques à l'exemple (non vides) et pas gardées exprès
    (choix_exemple()[cle] != "garde") -> ([], exemple). Sinon (valeurs, [])."""
```

### 3b. Réglages > Recherche et Sources (reglages.html + reglages_web.py)

- Macro `list_field` : nouveau paramètre `placeholder_items=None` ; s'il est non vide, ajoute
  `placeholder="{{ placeholder_items | join('&#10;') }}"` au textarea (le `&#10;` doit donner un retour à la ligne :
  utilise `placeholder_items | join('\n')` avec l'échappement automatique de Jinja, qui produit bien un placeholder multi-ligne).
- `_context` calcule, avec `criteres_exemple()` :
  `postes_aff, postes_ph = valeur_ou_exemple(c.postes_cibles, ex.postes_cibles, "postes_cibles")`, idem `titres_proches`
  (clé "titres_proches"), `localisation.villes` (sans clé), et pour chaque source qui a `mots_cles` dans l'onglet Sources.
  Passe-les au template et utilise-les dans les `list_field` correspondants (`postes_cibles`, `titres_proches`, `vie_mots`, et les
  champs de mots-clés/villes s'ils existent dans reglages.html ; cherche `mots_cles` et `villes` dans le template).
- Enregistrer la rubrique Recherche alors que `postes_cibles` est affiché vide : l'erreur existante « Indique au moins un
  poste cible » s'applique, c'est voulu.

### 3c. Réglages > Profil et page /profil quand le profil est celui d'exemple

Aujourd'hui, sans `config/profil_maitre.json`, le formulaire affiche tout le profil d'exemple en valeurs
(`profil_is_example` vrai, callout « Tu vois le profil d’exemple »). À la place :
- `reglages_web._context` : si `profil_is_example`, `p` = un profil vide de même forme (identite = {}, titre = "", resume = "",
  experiences = [], formations = [], langues = [], competences = {hard: [], outils: [], soft: []}, certifications = [],
  centres_interet = [], `preferences_redaction` = celles de l'exemple SANS `lettre_reference`, reponses_types = {})
  et `p_ex` = le profil d'exemple ; sinon `p_ex` = {}.
- Template : `placeholder="{{ p_ex.identite[k] }}"` (via `.get`) sur les champs d'identité, titre, résumé ;
  `placeholder_items` = compétences, outils, savoir-être, certifications, centres d'intérêt de `p_ex`, et placeholder de
  `pref_lettre_reference`. Aucune expérience, formation ou langue d'exemple n'est affichée en carte.
- Callout remplacé par : « Ton profil est encore vide : les textes grisés sont des exemples. Le plus simple est
  d’importer ton CV dans l’assistant de démarrage. » avec un lien `/bienvenue?etape=profil`.
- Ne touche pas à la validation ni à l'enregistrement du profil (`/reglages/profil`).

### 3d. Assistant

`_own()` et `ident`/`rt`/`langues_txt` vides quand le profil est d'exemple : déjà bon. Remplace l'usage de `_own` par
`valeur_ou_exemple` (mêmes champs : postes, villes) et donne l'exemple en placeholder : textarea `postes_cibles` de l'étape
recherche (`placeholder` = postes de l'exemple joints par retour à la ligne, au lieu de « Chef de projet digital… » en dur),
et le champ des villes s'il est un champ texte libre. Garde `_own` seulement s'il est encore utilisé ailleurs.

## 4. Aucune recherche avant l'étape « Ce que tu cherches »

Vérifié : depuis fb6410b, `source_all`/`source_alerts` sont bloqués tant que `postes_cibles` est vide ou identique à
l'exemple. À compléter :
- `config/criteres.example.yaml` : `mots_cles: []` pour `france_travail`, `jooble`, `adzuna`, `himalayas`, `jobicy`
  (commentaire `# vide = postes_cibles` sur chacun). Mets à jour le commentaire d'en-tête (ligne 1) : le fichier n'est
  plus copié à l'installation ; JobHunter crée au premier lancement un criteres.yaml dérivé de cet exemple, sans postes
  ni villes.
- `app/agents/sourcer.py`, classe France Travail (`for kw in cfg["mots_cles"]`) : utilise `_keywords(c, cfg)` comme les
  autres sources.
- `reglages.creer_criteres_propre()` : vide aussi `localisation.villes` ([]) et `localisation.rayons_km` ({}), avec
  `_seq_like` / l'équivalent mapping ruamel (garde les commentaires), et le repli minimal écrit aussi
  `localisation: {villes: [], rayons_km: {}}`.
- `bienvenue.save_recherche` : après un `R.update_criteres` réussi, `enregistrer_choix_exemple("postes_cibles", "garde")`
  et `enregistrer_choix_exemple("titres_proches", "garde")` : valider l'étape vaut choix explicite, même si
  l'utilisateur a retapé exactement les postes de l'exemple.
- `reglages_web.save_criteres` : même chose quand `section == "recherche"` et que l'enregistrement a réussi.

## Tests (tests/test_assistant_demarrage.py)

Inspire-toi de `tests/test_bienvenue.py` et `tests/test_reglages.py` pour le client et les dossiers temporaires
(config_dir / data_dir isolés ; `config_dir` ne contient au départ que `criteres.example.yaml` et
`profil_maitre.example.json`, copiés depuis `config/`).
1. Installation neuve : `load_criteres()` crée criteres.yaml avec `postes_cibles == []`, `titres_proches == []`,
   `localisation.villes == []`, et tous les `sourcing.*.mots_cles` vides ; puis `tasks.source_all()` renvoie 0 sans appeler
   aucune source (monkeypatch de `app.agents.sourcer` / des fonctions de collecte pour lever une erreur si appelées).
2. Aucune valeur d'exemple en value : GET `/bienvenue?etape=recherche`, `/bienvenue?etape=sources`, `/bienvenue?etape=profil`,
   `/reglages`, `/profil`. Avec `html.parser`, récupère tous les attributs `value` des `<input>` et le contenu des
   `<textarea>`. Aucun ne contient « Growth Manager », « Head of Growth », « Traffic Manager », « Rennes »,
   « marketing digital », ni le nom, l'email ou le titre de profil_maitre.example.json. En revanche « Growth Manager »
   apparaît dans un attribut `placeholder`, et « stage » est bien la valeur du textarea `exclusions_titre`.
3. VIE depuis l'assistant : POST `/bienvenue/sources` avec `vie_actif=on` et `vie_pays="Allemagne\nCanada"` →
   `features.enabled("vie")` est vrai et `sourcing.vie.pays == ["Allemagne", "Canada"]` ; un second POST sans `vie_actif`
   → coupé.
4. Gmail : GET `/bienvenue?etape=boite` sans adresse ni mot de passe → la radio `gmail` est `checked`, le champ
   `mail_password` existe, aucun de ses ancêtres n'a l'attribut `hidden`, et le libellé contient « Mot de passe d’application ».
5. `valeur_ou_exemple` : identique à l'exemple → ([], exemple) ; identique mais choix « garde » → (valeurs, []) ; différent → (valeurs, []).
6. `save_recherche` avec exactement les postes de l'exemple → `postes_cibles_non_choisis()` devient faux.

Critère final : `.venv\Scripts\python.exe -m pytest -q` passe en entier (590 tests avant ce lot). Si un ancien test
attend une valeur d'exemple affichée en value, adapte ce test (et dis-le dans ton résumé), ne contourne pas la règle.

## Reste à faire (essai 2) — le premier passage s'est arrêté à la limite de tours

DÉJÀ FAIT, ne pas refaire : app/config.py (`valeur_ou_exemple`), app/reglages.py, app/agents/sourcer.py,
config/criteres.example.yaml, app/api/bienvenue.py, app/api/templates/bienvenue.html, app/api/reglages_web.py
(le contexte expose déjà `p` vide + `p_ex`, `postes_aff/postes_ph`, `titres_aff/titres_ph`, `villes_aff/villes_ph`,
`mots_aff[nom]/mots_ph[nom]` pour jooble, adzuna, himalayas, jobicy, vie, et `spont_villes_aff/spont_villes_ph`),
et le script VIE de ui.js.

À FAIRE, dans cet ordre, sans relire tout le dépôt :
1. `app/api/templates/ui.js`, script `[data-mail-form]` : dans `maj()`, mets à jour le texte de
   `form.querySelector("[data-mpwd-label]")` : « Mot de passe d’application » si `v === "gmail"`, sinon « Mot de passe ».
2. `app/api/templates/reglages.html` :
   - macro `list_field(name, label, items, hint='', rows=5, placeholder_items=None)` : si `placeholder_items`, ajoute
     `placeholder="{{ placeholder_items | join('\n') }}"` au textarea ;
   - onglet Recherche : `postes_cibles` → items `postes_aff`, placeholder `postes_ph` ; `titres_proches` → `titres_aff` / `titres_ph` ;
     le champ des villes (cherche `villes` dans l'onglet Recherche) → `villes_aff` / `villes_ph` si c'est un `list_field`
     ou un champ texte ; sinon laisse-le ;
   - onglet Sources : chaque champ de mots-clés (`vie_mots`, et ceux de jooble, adzuna, himalayas, jobicy s'ils existent)
     → `mots_aff[nom]` / `mots_ph[nom]` ; les villes des spontanées → `spont_villes_aff` / `spont_villes_ph` si le champ existe ;
   - onglet Profil, quand `profil_is_example` : champs d'identité, titre et résumé avec
     `placeholder="{{ (p_ex.get('identite') or {}).get(k, '') }}"` (titre : `p_ex.get('titre', '')`, résumé : `p_ex.get('resume', '')`) ;
     `list_field` compétences/outils/savoir-être/certifications/centres d'intérêt avec `placeholder_items` venant de `p_ex` ;
     placeholder de `pref_lettre_reference` = `(p_ex.get('preferences_redaction') or {}).get('lettre_reference', '')` ;
     callout remplacé par « Ton profil est encore vide : les textes grisés sont des exemples. Le plus simple est
     d’importer ton CV dans l’<a href="/bienvenue?etape=profil">assistant de démarrage</a>. »
3. `tests/test_assistant_demarrage.py` : les 6 tests décrits plus haut.
4. Lance `.venv\Scripts\python.exe -m pytest -q` et corrige ce qui casse (en adaptant un ancien test seulement s'il
   attendait une valeur d'exemple en value ; dis-le dans ton résumé).
