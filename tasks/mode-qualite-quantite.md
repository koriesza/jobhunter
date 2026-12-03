# Réglages → Notation : mode « Qualité » / « Quantité »

## But
L'utilisateur choisit un mode qui règle d'un coup le seuil de notation et le nombre d'envois automatiques par jour :
- **Qualité** : seuil 80, 3 envois automatiques max par jour (moins d'offres, mieux ciblées) ;
- **Quantité** : seuil 60, 10 envois automatiques max par jour (plus de candidatures) ;
- **Personnalisé** (par défaut, et pour toutes les configs existantes) : les valeurs saisies à la main, comme aujourd'hui.

## Fichiers à toucher (et rien d'autre)
- `app/reglages.py` (fonction `criteres_changes`, branche `section == "notation"`, + une constante `MODES`)
- `app/api/templates/reglages.html` (panneau « Seuil » de l'onglet Notation uniquement)
- `config/criteres.example.yaml` (ajouter `mode: personnalise` sous `scoring:` avec un commentaire)
- `tests/test_mode_recherche.py` (nouveau)

## Comportement attendu
### app/reglages.py
- Constante de module :
  `MODES = {"qualite": {"seuil": 80, "max_par_jour": 3}, "quantite": {"seuil": 60, "max_par_jour": 10}}`.
- Dans la branche `notation`, lire `mode = (f.get("mode") or "personnalise").strip()`. Valeur hors de
  `("qualite", "quantite", "personnalise")` → `raise ReglageError("Mode inconnu")`.
- Toujours écrire `("scoring", "mode"): mode`.
- Si `mode in MODES` : `("scoring", "seuil_acceptation")` = `MODES[mode]["seuil"]` (la valeur saisie dans `seuil`
  est ignorée) et ajouter `("envoi_automatique", "max_par_jour")` = `MODES[mode]["max_par_jour"]`.
- Si `personnalise` : comportement actuel inchangé (seuil saisi, `max_par_jour` non modifié).
- La vérification des poids (total 100) reste faite dans tous les cas.

### reglages.html (panneau « Seuil » de l'onglet Notation)
Au-dessus du champ `seuil`, un groupe de 3 boutons radio `name="mode"` (`fieldset` + `legend` « Mode de recherche ») :
- `qualite` : « Qualité » — hint « Seuil 80, 3 envois auto par jour : moins d'offres, mieux ciblées »
- `quantite` : « Quantité » — hint « Seuil 60, 10 envois auto par jour : plus de candidatures »
- `personnalise` : « Personnalisé » — hint « Tu règles le seuil ici et les envois dans l'onglet Envoi »
Coché : `sc.get('mode', 'personnalise')`. S'inspirer du style des autres radios/fieldsets déjà présents dans le fichier.
Petit script inline (dans ce panneau) : quand on coche Qualité/Quantité, mettre la valeur du champ `seuil`
à 80/60 et le passer en `readonly` ; Personnalisé enlève `readonly`. Appliquer aussi au chargement.

## Tests (tests/test_mode_recherche.py)
Copier les fixtures `client` et `cfg_files` et les helpers `form_of`, `_set`, `_data` de `tests/test_reglages.py`
(les importer depuis `tests.test_reglages` si possible). Relire la config avec `load_criteres()` après chaque POST
(vider son cache s'il en a un, comme le font les tests existants).
1. `test_mode_qualite` : formulaire notation avec `mode=qualite` → 303 ; `scoring.mode == "qualite"`,
   `scoring.seuil_acceptation == 80`, `envoi_automatique.max_par_jour == 3`.
2. `test_mode_quantite` : idem avec 60 et 10.
3. `test_mode_personnalise` : `mode=personnalise`, `seuil=72` → seuil 72, `max_par_jour` inchangé.
4. `test_mode_inconnu` : `mode=nimporte` → 400, fichier inchangé.
5. `test_radios_affichees` : `GET /reglages` contient `name="mode"` et `value="qualite"`.
6. `pytest` complet passe.
