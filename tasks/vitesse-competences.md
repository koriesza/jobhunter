# Page Compétences plus rapide

But : mêmes résultats, **au terme près**, en beaucoup moins de temps. `keyword_in` sert aussi à contrôler les CV
et les lettres : aucune réponse ne doit changer.

Fichiers à toucher (aucun autre) :
- `app/ats.py`
- `app/competences_plafond.py`
- `tests/test_vitesse_competences.py` (nouveau)

Ne lance pas de commit. Ne modifie pas ce fichier. Pas de nouvelle dépendance.

## 1. `app/ats.py` : `keyword_in` sans relire tout le texte

Signature et docstring de `keyword_in(term, text_norm)` inchangées. Remplacer `_racines` par un index du texte :

- `_Index` (petite classe, `__slots__`) : `positions: dict[str, tuple[int, ...]]` (racine -> positions croissantes dans
  `[_stem(w) for w in text_norm.split()]`) et `memo: dict[str, tuple[int, ...]]`.
- `_index(text_norm)` avec `@lru_cache(maxsize=16)`.
- Méthode `trouver(tk) -> tuple[int, ...]` : positions croissantes des mots `x` du texte tels que `same(x, tk)` est vrai
  avec la règle actuelle, gardées dans `memo` :
  - `len(tk) < 5` : `x == tk` (simple lecture de `positions`) ;
  - sinon : `x.startswith(tk) or (tk.startswith(x) and len(x) > 3)`, évalué sur les racines distinctes (clés de
    `positions`), positions réunies puis triées.
- Recherche : pour chaque position `i` de `trouver(toks[0])`, fenêtre `[max(0, i - 4), i + len(toks) + 4[` (fin exclue,
  comme la tranche actuelle) ; vrai si chaque mot de `toks` a au moins une position dans la fenêtre (`bisect_left`).
  Si un des mots n'a aucune position, répondre faux tout de suite.

Remplacer l'expression régulière « tel quel » par `_ecrit_tel_quel(t, text_norm) -> bool` : boucle sur
`text_norm.find(t, debut)` avec `debut = pos + 1` ; vrai si le caractère avant et le caractère après (s'ils existent)
ne sont pas dans `[a-z0-9]` ASCII (comparer à une constante, surtout pas `str.isalnum()`). `t` n'est jamais vide ici.

Les cas limites restent : terme vide après `_norm` -> `True` ; aucun mot utile (`toks` vide) -> `False`.

`is_language_term` : l'ensemble `names` est recalculé à chaque appel ; le calculer une seule fois dans une constante de
module `_NOMS_LANGUES` (frozenset), après `LANG_NAMES_EN`. Même contenu.

## 2. `app/competences_plafond.py`

- `cle` et `hors_competence` ne dépendent que du texte : `@lru_cache(maxsize=50000)` sur les deux.
- `Profil` : nouveau champ `memo: dict[str, bool] = field(default_factory=dict, compare=False, repr=False)`.
  `Profil(corpus=..., competences=..., cles=...)` doit continuer de marcher (memo neuf, propre à cet objet).
- `@lru_cache(maxsize=4) def _memo_du_profil(corpus, competences: frozenset, cles: frozenset) -> dict[str, bool]`
  renvoie un dict vide neuf ; `profil_actuel` l'utilise : deux profils au contenu identique partagent leur mémoire d'une page à
  l'autre, un profil différent (compétence validée en plus) en a une autre.
- `prouve(terme, profil)` : lit `profil.memo`, sinon calcule avec la logique actuelle déplacée telle quelle dans
  `_prouve(terme, profil)`, puis garde le résultat. `_compose` disparaît : appeler directement
  `proven_composite(terme, profil.corpus, profil.competences)`.
- `a_rediger` : `.options(selectinload(Offer.score), selectinload(Offer.application), selectinload(Offer.history))` ;
  rien d'autre ne change.
- Ne pas toucher à `recalculer`, `propositions`, `plafonnees`, `terminer`.

## 3. `tests/test_vitesse_competences.py`

1. **Équivalence de `keyword_in`.** Recopier dans le test l'ancienne version (`_racines` + `keyword_in`, avec l'expression
   régulière) sous le nom `_ancien_keyword_in`. Comparer `bool` à `bool` :
   - sur une liste écrite à la main : mots courts (« SQL » dans « sqlite »), pluriels, « agents IA » / « IA agents »,
     mots collés à la ponctuation (`c++`, `c#`, `node.js`, `ci/cd`, `.net`), terme répété dont seule la 2e occurrence est
     isolée (« api » dans « apis rapi api »), mots écartés juste dans et juste hors de la fenêtre, avant et après, terme en
     début et en fin de texte, terme vide, terme fait seulement de mots de `STOP`, texte vide, texte avec accents non
     normalisé (« éapi api ») ;
   - sur au moins 20 000 couples tirés avec `random.Random(12345)` d'un petit vocabulaire (racines proches, préfixes de 3 à 6
     lettres, mots de `STOP`, ponctuation), textes de 0 à 40 mots, termes de 1 à 4 mots. Vérifier qu'il y a au moins
     1 000 réponses vraies et 1 000 fausses.
2. **`is_language_term`** : quelques vrais et faux (« English », « anglais courant », « néerlandais », « SQL », « »).
3. **Mémoire des profils** : deux `profil_actuel()` identiques partagent le même `memo` ; `profil_actuel(en_plus=["Zorglub"])`
   en a un autre, et `prouve("Zorglub", …)` est faux avec le premier puis vrai avec le second, dans les deux ordres d'appel ;
   deux `Profil(...)` construits à la main ne partagent rien.
4. **Pas de calcul refait** : `monkeypatch` de `competences_plafond.proven_composite` par un compteur qui appelle l'original ;
   le 2e `prouve` du même terme composé ne l'appelle pas.
5. **`a_rediger`** : nombre de requêtes SQL identique avec 3 puis 30 annonces à rédiger (compter avec l'événement
   SQLAlchemy `before_cursor_execute`, voir `tests/test_vitesse.py` ; annonces `REJECTED`, dernier historique
   « score 60 < seuil 70 », `breakdown["competences_stack"]["ajoutees"]` non vide, total au-dessus du seuil ; s'inspirer de
   `tests/test_competences_plafond.py`). Appeler `session.expire_all()` avant chaque mesure et vérifier que 3 puis 30 offres
   sont bien renvoyées.

Aucun test de durée. Les tests ne dépendent pas de l'ordre d'exécution (vider les `lru_cache` touchés si besoin).

## Contrôle
`.venv\Scripts\python.exe -m pytest -q tests/test_vitesse_competences.py tests/test_ats.py tests/test_competences_plafond.py tests/test_competences.py tests/test_tri_offres.py`
