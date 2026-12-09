# Candidatures spontanées : La Bonne Boîte (France Travail) comme source de cibles

## Pourquoi
La découverte des candidatures spontanées prend aujourd'hui des structures dans l'annuaire officiel
(`app/agents/registre.py`, toutes les entreprises d'un secteur) ou les fait proposer par l'IA. L'API **La Bonne Boîte v2**
de France Travail renvoie les entreprises **classées par potentiel d'embauche** (celles qui devraient recruter dans les
6 mois) pour un métier (code ROME) et/ou un secteur (code NAF) autour d'un lieu. Elle passe donc AVANT l'annuaire.
Mêmes identifiants que l'API Offres d'emploi (`FRANCE_TRAVAIL_CLIENT_ID` / `_SECRET`), l'utilisateur doit seulement
abonner son application à « La Bonne Boîte v2 » sur francetravail.io.

## API (relevée dans le code d'Immersion Facilitée et d'un autre client public, pas de doc officielle lisible)
- Jeton : `POST https://entreprise.francetravail.fr/connexion/oauth2/access_token`, `params={"realm": "/partenaire"}`,
  form `grant_type=client_credentials`, `client_id`, `client_secret`, **`scope="api_labonneboitev2 search office"`**
  (les trois mots, sinon 403). Même URL de jeton que `sourcer.FranceTravail.TOKEN_URL`.
- Recherche : `GET https://api.francetravail.io/partenaire/labonneboite/v2/recherche`, header `Authorization: Bearer …`,
  `Accept: application/json`. Tri par score décroissant par défaut. Limite : **2 appels / seconde**.
  Paramètres utilisés (les tableaux = paramètre répété dans la query string, httpx le fait avec une liste) :
  `latitude`, `longitude`, `distance` (km, 1 à 199), `rome` (liste, ex. `["M1705"]`), `naf` (liste, **sans point** :
  `7311Z`), `department_number` (liste, pour des départements entiers), `page` (à partir de 1), `page_size` (max 100).
- Réponse 200 : `{"hits": 151, "items": [ {...} ]}`. Champs d'un item : `siret`, `company_name`, `naf`, `naf_label`,
  `rome`, `headcount_min`, `headcount_max`, `city`, `postcode`, `department_number`, `location: {lat, lon}`, `email`
  (souvent vide ; **ne jamais l'utiliser** : la règle « adresse publiée sur son propre site » reste).
  204 ou `items` absent = aucun résultat.

## Fichiers
- `app/agents/labonneboite.py` (nouveau)
- `app/agents/spontaneous.py`
- `config/criteres.example.yaml`
- `.env.example` (commentaire seulement)
- `tests/test_labonneboite.py` (nouveau)

## Comportement attendu

### app/agents/labonneboite.py
Docstring de module en français dans le style de `registre.py` (ce que fait l'API, scope, abonnement à faire sur
francetravail.io, limite 2 appels/s, données de l'annuaire utilisées pour les dirigeants et l'opposition Sirene).
Constantes `TOKEN_URL` (réutiliser `sourcer.FranceTravail.TOKEN_URL`), `SEARCH_URL`, `SCOPE = "api_labonneboitev2 search office"`,
`DISTANCE_MAX_KM = 199`, `PAGE_SIZE = 50`.

1. `configured() -> bool` : identifiants France Travail présents (`get_settings().france_travail_client_id` et `_secret`).
2. `_token(post=httpx.post) -> str` : comme `FranceTravail.token()` mais avec `SCOPE`.
3. `_http_get(params: dict) -> dict` : GET sur `SEARCH_URL` avec le jeton (mis en cache au niveau du module pour la passe),
   timeout 20 ; statut 204 -> `{}` ; sinon `raise_for_status()` puis `.json()` ; `time.sleep(0.6)` après chaque appel
   (limite 2/s).
4. `_naf(code) -> str` : `"73.11Z"` -> `"7311Z"` (retirer le point, majuscules).
5. `_tranche_bornes(tranches: list[str]) -> tuple[int, int]` : à partir de `registre.TRANCHES` (libellés `"10-19"`,
   `"20-49"`…), borne basse min et borne haute max des tranches choisies ; défaut `registre.DEFAULT_TRANCHES`.
   Libellé à une seule valeur (`"0"`) : basse = haute = cette valeur.
6. `parse(item: dict, bornes) -> Optional[registre.Entreprise]` : `None` si pas de `siret` (14 chiffres) ou de
   `company_name`, si `naf == "7820Z"` (intérim), ou si la taille sort des bornes (garder si
   `headcount_max >= basse` et `headcount_min <= haute` ; valeurs absentes = on garde). Sinon `Entreprise` avec
   `siren = siret[:9]`, `nom` = `company_name` (passé par `registre._title` s'il est tout en majuscules),
   `ville` = `registre._title(city)`, `departement` = `department_number` ou les 2 premiers chiffres de `postcode`,
   `naf` = `naf`, `effectif` = `f"{headcount_min}-{headcount_max}"` (ou `"?"`), **`opposition=True`**,
   `dirigeants=[]`, `noms_alternatifs=[]`.
7. `enrichir(e, get=registre._http_get) -> registre.Entreprise` : une requête à l'annuaire
   (`get({"q": e.siren, "per_page": 1})`), premier résultat dont `siren` == `e.siren`, passé à
   `registre.parse(result, [e.departement] if e.departement else [])`. S'il réussit : renvoyer l'entreprise de
   l'annuaire (dirigeants, opposition, noms alternatifs, effectif INSEE réels) en gardant `ville` et `departement`
   de La Bonne Boîte si l'annuaire n'en donne pas. Toute exception ou aucun résultat : renvoyer `e` tel quel
   (prudence : `opposition=True`, pas de dirigeants => jamais d'adresse nominative déduite).
8. `search(cfg, villes, want, get=_http_get, remember=True, loc=None, registry_get=registre._http_get) -> list[Entreprise]` :
   - Rien si `not configured()` et `get is _http_get` (log info « La Bonne Boîte : identifiants France Travail absents »).
   - `rome` = `cfg.get("codes_rome")` (liste de chaînes, peut être vide) ; `naf` = `cfg.get("codes_naf")` ou
     `registre.DEFAULT_NAF`, convertis par `_naf`. **Si `codes_rome` est non vide, ne pas envoyer `naf`** (le métier suffit
     et le filtre NAF éliminerait des recruteurs d'autres secteurs) ; sinon envoyer `naf`.
   - Localisation comme `registre.search` : `loc` chargé depuis `load_criteres()` si `None` ;
     `explicit = cfg.get("departements")` ; sinon `geo.zone_de(...)` (même dict que dans `registre.search`).
     a) pour chaque centre de la zone : `latitude`/`longitude` arrondis à 4 décimales, `distance = max(1, min(c.rayon, 199))` ;
     b) puis, si départements explicites ou aires de la zone et pas assez : `department_number` = liste des départements.
   - Pagination avec curseur mémorisé comme `registre._pages`, fichier `data_dir / "lbb_curseur.json"` (clé = params
     triés en JSON, sans `page`) : `page` suivante à chaque passage, retour à 1 quand `page * PAGE_SIZE >= hits` ;
     au plus 3 pages par jeu de paramètres ; arrêt dès que `want` entreprises distinctes (par siren) sont réunies.
     `remember=False` : ni lecture ni écriture du curseur.
   - Chaque entreprise retenue par `parse` passe par `enrichir(e, registry_get)` ; on enrichit au plus `want` entreprises.
   - Log info final : nombre de structures, codes ROME ou NAF, zone.
   - Les erreurs HTTP remontent (l'appelant les attrape).

### app/agents/spontaneous.py
1. `DEFAULTS` : ajouter `"decouverte_lbb": False, "codes_rome": []`.
2. `registry_targets(...)` : nouveau paramètre mot-clé `source: Optional[Callable] = None` ; si fourni, il remplace
   `registre.search` (même signature `(c, villes, want, **kwargs)`). Le reste est inchangé (`registre.domain_guesses`
   marche sur les `Entreprise` de La Bonne Boîte).
3. `run_spontaneous` : **avant** le bloc `decouverte_registre`, si `c.get("decouverte_lbb")` :
   appeler `registry_targets(c, villes, budget * 2, get or _http_get, names, domains, registry_get, source=lbb_search)`
   où `lbb_search` appelle `labonneboite.search` (en lui passant `registry_get` comme `registry_get` quand il est fourni,
   et un nouveau paramètre `lbb_get: Optional[Callable] = None` de `run_spontaneous` comme `get` + `remember=False`
   quand il est fourni). Ajouter les cibles, fusionner le dict par domaine dans `registry` et les noms sans site dans
   `unresolved`. Exceptions : `log.warning("La Bonne Boîte indisponible : %s", e)` et on continue.
   Le bloc annuaire ensuite : n'ajoute pas une cible dont le domaine ou le nom est déjà dans les cibles La Bonne Boîte ;
   fusionne son dict (sans écraser les entrées existantes) et ses noms sans site.
4. Docstring du module : ajouter La Bonne Boîte dans l'ordre des cibles (« ta liste, puis La Bonne Boîte si
   `decouverte_lbb` est actif — les entreprises qui devraient recruter dans les 6 mois, France Travail —, puis l'annuaire… »).

### config/criteres.example.yaml (section `spontanees`, avant `decouverte_registre`)
```yaml
  # La Bonne Boîte (France Travail, gratuite) : les entreprises qui devraient recruter dans les 6 mois, classées
  # par potentiel d'embauche. Mêmes identifiants que l'API Offres d'emploi (.env) ; abonne ton application à
  # « La Bonne Boîte v2 » sur francetravail.io. Passe avant l'annuaire.
  decouverte_lbb: false
  codes_rome: []              # métiers visés, ex. [M1705] (marketing) ; vide = recherche par codes_naf
```
Ne PAS modifier `config/criteres.yaml` (fichier personnel de l'utilisateur).

### .env.example
Sous la ligne `# --- Sourcer : API officielle France Travail ...`, ajouter un commentaire :
`# Abonne aussi ton application à « La Bonne Boîte v2 » pour les candidatures spontanées (spontanees.decouverte_lbb).`

## Tests (tests/test_labonneboite.py) — aucun réseau
Utiliser `tmp_path` / les fixtures de `tests/conftest.py` pour `data_dir` si besoin, `get` et `registry_get` injectés.
- `_naf("73.11Z") == "7311Z"`.
- `parse` : intérim `7820Z` -> None ; taille 200-499 hors bornes de `["11","12"]` -> None ; item valide -> Entreprise
  avec `siren` 9 chiffres, `opposition is True`, `dirigeants == []`.
- `search` avec `codes_rome=["M1705"]` et `departements=["35"]` : les params reçus par le faux `get` contiennent
  `rome == ["M1705"]`, `department_number == ["35"]`, pas de `naf` ; sans `codes_rome` : `naf` sans point et pas de `rome`.
- `search` avec deux pages (`hits` = 2 * PAGE_SIZE) et `want` élevé : deux appels, page 1 puis 2 ; doublons de siren écartés.
- `enrichir` : le faux `registry_get` renvoie un résultat d'annuaire avec un dirigeant président -> l'entreprise
  enrichie a ce dirigeant et `opposition` de l'annuaire (False) ; `registry_get` qui lève -> entreprise d'origine.
- `spontaneous.registry_targets(..., source=...)` : une source factice renvoyant une Entreprise dont le site
  `https://www.kerlab.fr` nomme la structure -> une cible trouvée (réutiliser l'esprit de `fake_get` de test_spontanees).
- Tous les tests existants passent (`pytest`).
