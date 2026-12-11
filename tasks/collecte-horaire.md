# Collecte toutes les heures, sans dépasser les quotas

## Pourquoi
La collecte complète (pages carrières, Jooble, Himalayas, Jobicy, Arbeitnow, alertes email) ne tourne qu'une fois par
jour (7 h 40). L'utilisateur veut des offres plus tôt et utiliser tout son quota Jooble (100 requêtes par jour). Une
collecte horaire ferait 12 requêtes Jooble par passage (4 mots-clés × 3 villes) × 15 passages = 180 : il faut un
budget journalier réparti sur les passages restants, avec une rotation des couples (mot-clé, ville).
Firecrawl, Monid et l'IA ne changent pas : ils travaillent par NOUVELLE offre (déjà tentée une seule fois), pas par passage.

## Fichiers à toucher (et aucun autre)
- `app/worker/runtime.py`
- `app/agents/sourcer.py`
- `app/quotas.py` (nouveau)
- `config/criteres.example.yaml`
- `tests/test_runtime.py`
- `tests/test_collecte_horaire.py` (nouveau)
Ne PAS modifier `config/criteres.yaml` (fichier personnel).

## Comportement attendu

### 1. Heures de collecte : `sourcing.collecte_heures`
- Nouvelle clé `sourcing.collecte_heures` : liste d'heures (0-23, heure de Paris), défaut `[7]` (comportement actuel).
- `runtime.jobs()` : la tâche garde son nom `"collecte quotidienne"` (l'état du planning y est rattaché) et sa minute
  `{40}`, avec `hours = set(collecte_heures())`. Une seule heure : `catch_up=True` (comme aujourd'hui) ; plusieurs heures :
  `catch_up_slot=True` (rattrapage du dernier créneau manqué, déjà géré par `missed_slot`).
- `app/quotas.py` expose `collecte_heures(c: Optional[dict] = None) -> list[int]` : lit `load_criteres()` si `c` est
  `None` ; garde les entiers 0-23, triés, sans doublon ; liste vide, valeur invalide ou criteres illisible → `[7]`.
  Ne lève jamais.
- `config/criteres.example.yaml`, dans `sourcing`, juste avant `entreprises_cibles` :
  ```yaml
  # Heures de la collecte complète (heure de Paris, à la minute 40). [7] = une fois par jour ;
  # toutes les heures de 7 h à 21 h : [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21].
  # Les quotas sont respectés quelle que soit la fréquence (Jooble : budget par jour réparti sur les passages).
  # Redémarre JobHunter après un changement.
  collecte_heures: [7]
  ```

### 2. Budget Jooble par jour (`app/quotas.py` + `sourcer.from_jooble`)
- `app/quotas.py` : petit stockage JSON `get_settings().data_dir / "quotas.json"` (lecture tolérante : fichier absent ou
  illisible = `{}` ; écriture atomique via un fichier temporaire puis `replace`). Un verrou `threading.Lock` protège
  lecture + écriture. Fonctions :
  - `lire(nom: str) -> dict` et `ecrire(nom: str, valeur: dict) -> None` ;
  - `passages_restants(heures: list[int], maintenant: datetime) -> int` : nombre d'heures de `heures` ≥ l'heure locale
    de Paris de `maintenant` (`app.suivi` ou `zoneinfo("Europe/Paris")`), au minimum 1.
- `from_jooble(c)` :
  - `max_jour = int(cfg.get("max_requetes_jour", 95))` ; état `quotas.lire("jooble")` = `{"jour": "AAAA-MM-JJ",
    "requetes": n, "curseur": i}` ; nouveau jour (Paris) → `requetes = 0` (le curseur est gardé).
  - `restants = max_jour - requetes` ; si `restants <= 0` : `log.info("Jooble : quota du jour utilisé (%d requêtes)")` et
    fin. Sinon `budget = min(int(cfg.get("max_requetes", 40)), ceil(restants / passages_restants(collecte_heures(c), now)))`.
  - Couples = `[(kw, (ville, rayon)) for kw in _keywords(c, cfg) for (ville, rayon) in jooble_lieux(c, cfg)]` ; on en fait
    `min(budget, len(couples))` en partant de `curseur % len(couples)` et en bouclant (jamais deux fois le même couple
    dans un passage). Après CHAQUE requête tentée (réussie ou non), `requetes += 1`, `curseur += 1` et `ecrire`.
  - Le reste (paramètres de la requête, champs produits, `polite_pause`, `raise_for_status`) est inchangé.
  - Log final : `Jooble : %d requêtes ce passage, %d/%d aujourd'hui`.
  - `config/criteres.example.yaml`, section `jooble` : ajouter
    `max_requetes_jour: 95       # quota Jooble : 100 par jour (marge de 5), réparti sur les passages de la journée`.

### 3. Arbeitnow : seulement les nouveautés depuis le dernier passage
- `from_arbeitnow(c)` : `limite = max(now - 86400 * jours, dernier - 3600)` où `dernier` =
  `quotas.lire("arbeitnow").get("dernier_passage", 0)` (horodatage Unix). La lecture des pages s'arrête dès qu'une page
  contient une offre plus ancienne que `limite` (comme aujourd'hui avec la nouvelle `limite`).
- À la fin d'un parcours sans exception : `quotas.ecrire("arbeitnow", {"dernier_passage": int(time.time())})`.

### 4. Inchangé
Pages carrières, Himalayas, Jobicy, alertes email, compléments Firecrawl / Monid et notation : aucune modification.
`progress.start()` empêche déjà deux collectes en même temps.

## Tests
- `tests/test_runtime.py` : adapter les tests existants sur `"collecte quotidienne"` (toujours présente, 12 tâches ;
  défaut 07:40). Ajouter : avec `collecte_heures` = `[7, 8, 9]` (monkeypatch de `app.quotas.collecte_heures` ou des
  criteres), la tâche a `hours == {7, 8, 9}`, `catch_up_slot` vrai et `catch_up` faux.
- `tests/test_collecte_horaire.py` (sans réseau, `data_dir` temporaire, faux `httpx.post`) :
  - `collecte_heures` : défaut `[7]` ; `[21, 7, 7, "x", 30]` → `[7, 21]` ; vide → `[7]`.
  - `passages_restants([7, 8, 9], 8 h 10 Paris) == 2` ; à 22 h → 1.
  - Jooble, 4 mots-clés × 3 villes, `max_requetes_jour=95`, 15 heures de collecte, à 7 h 40 : `ceil(95/15) = 7` requêtes ;
    curseur et compteur enregistrés ; passage suivant (8 h 40) : reprend au couple n° 8, sans doublon dans un passage.
  - Jooble : compteur à 95 le même jour → aucune requête ; le lendemain → remis à zéro.
  - Jooble : une requête en erreur compte quand même dans le quota.
  - Arbeitnow : avec `dernier_passage` récent, une seule page lue quand la page 1 contient déjà une offre plus ancienne
    que `dernier_passage - 3600` ; `dernier_passage` mis à jour après le parcours.
- Tous les tests existants passent (`pytest`).
