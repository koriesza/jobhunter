# Jooble : trouver le formulaire de l'employeur dès le brouillon, rapprochement des titres plus souple

## Problème
1. La recherche du formulaire de l'employeur (`enrich.direct_apply`) ne tourne qu'au moment de l'envoi
   (`executor.run_for_offer`, `autopilot.use_direct_form`). Tant que l'offre est en brouillon, le tableau de bord
   affiche le lien Jooble, même quand l'employeur publie l'offre sur son ATS (cas réel : AssoConnect, Teamtailor,
   titre identique).
2. Les titres Jooble contiennent du bruit (« Head of Studio | Agence Growth | Paris | 50K ») : le rapprochement
   avec le titre de l'ATS (« Head of Studio ») échoue.

## Fichiers à toucher (et rien d'autre)
- `app/agents/enrich.py`
- `app/worker/tasks.py`
- `app/worker/runtime.py`
- `tests/test_jooble_employeur.py` (nouveau)

Ne pas toucher à `app/matching.py` (`title_similarity` sert aussi au dédoublonnage), ni à `executor.py`, ni à `autopilot.py`.

## Partie A — titres plus souples (`app/agents/enrich.py`)
1. Ajouter une fonction de module `title_variants(title: Optional[str]) -> list[str]` :
   - retire du titre les mentions de salaire : motifs comme `50K`, `50k€`, `45-55K`, `45 – 55 k€`, `45K-55K`, `40 000 €`,
     `40000€` (regex insensible à la casse ; un nombre suivi de `k`/`K` et/ou de `€`, avec éventuellement une
     fourchette `-`, `–` ou `à`). Ne PAS retirer les nombres seuls sans `k` ni `€` (« Web3 », « Level 2 »).
   - variantes renvoyées, sans doublon et sans chaîne vide, dans cet ordre : le titre nettoyé entier ;
     puis, **seulement si le titre nettoyé contient `|`**, le premier segment avant `|` (strip).
     Ne pas couper sur ` - ` ni `—` (trop courant dans les vrais intitulés : « Dev Python - Django »).
   - `title_variants(None)` et `title_variants("")` renvoient `[]`.
2. Ajouter `def _title_sim(offer_title, job_title, noise=frozenset()) -> float` : le maximum de
   `title_similarity(v, job_title, noise)` sur les variantes de `offer_title` (0.0 s'il n'y en a aucune).
3. Dans `best_match`, remplacer l'appel `title_similarity(offer.title, job.get("title"), ...)` par
   `_title_sim(offer.title, job.get("title"), ...)` (mêmes arguments de bruit). Le reste de `best_match` ne change pas.
4. Dans `_employer_job`, le filtre `want=lambda t: title_similarity(title, t) >= MIN_SIMILARITY - 0.25` utilise
   désormais `_title_sim(title, t)`.

## Partie B — recherche dès le brouillon (`app/agents/enrich.py`)
1. Constante de module `AGGREGATOR_HOSTS = ("jooble.", "himalayas.app")`.
2. Fonction `def on_aggregator(offer: Offer) -> bool` : vrai si le lien de candidature
   (`offer.apply_url or offer.url`, en minuscules) contient l'un des `AGGREGATOR_HOSTS`.
3. Constante `EMPLOYER_FOUND_NOTE = "formulaire de l'employeur trouvé"`.
4. Fonction `def link_employer_drafts(db: Session, limit: int = 20, now=None) -> dict` :
   - `now = now or utcnow()`.
   - candidates : offres au statut `DRAFT_READY` ou `APPROVED`, qui ont une `application`, pour lesquelles
     `on_aggregator(offer)` est vrai et `offer.company` non vide, et dont `enrich_tried_at` est `None` ou plus vieux
     que `RETRY_DAYS` jours (comparer avec `_aware(...)` comme dans `enrich_partial_offers`).
     Trier par id décroissant, garder les `limit` premières.
   - pour chacune : `offer.enrich_tried_at = now` ; appeler `direct_apply(offer, cache)` (un seul
     `ats_boards.Cache()` partagé pour la passe) dans un `try/except Exception` (log `info`, compté comme introuvable).
   - **trouvé** (dict avec `apply_url` non vide) : `offer.apply_url = found["apply_url"]`,
     `offer.ats_type = found["ats_type"]`, puis
     `offer.set_status(offer.status, f"{EMPLOYER_FOUND_NOTE} ({found['ats_type']}) : {found['apply_url']}", force=True)`
     (le statut ne change pas, la note va dans l'historique). Log info.
   - renvoie `{"examinees": n, "trouvees": n_trouvees}` ; `db.flush()` à la fin.
   - L'offre ne change jamais de statut, et rien n'est envoyé.

## Partie C — planning (`app/worker/tasks.py`, `app/worker/runtime.py`)
1. Dans `tasks.py`, nouvelle tâche, sur le modèle de `autopilot_tick` :
   ```python
   @task
   def employer_links_tick() -> dict:
       """Brouillons venus d'un agrégateur (Jooble…) : lien vers le formulaire de l'employeur, avant l'envoi."""
       from app.agents.enrich import link_employer_drafts
       with session_scope() as db:
           return link_employer_drafts(db)
   ```
2. Dans `runtime.py`, ajouter dans `jobs()` juste après « pilote automatique » :
   `Job("formulaires employeurs", T.employer_links_tick, {45}),` (chaque heure à la 45e minute).

## Tests (`tests/test_jooble_employeur.py`)
Aucun réseau : remplacer `ats_boards.detect` et `ats_boards.fetch_board` comme la fixture `ats` de
`tests/test_agent4_erreurs.py` (lignes ~175-190), ou `enrich.direct_apply` directement.
Pour les tests en base, s'inspirer de `tests/test_jooble_sans_navigateur.py` (`_seed`, `init_db()`, `SessionLocal`,
offre passée en DRAFT_READY avec une `Application`).
1. `title_variants` :
   - `"Head of Studio | Agence Growth | Paris | 50K"` → `"Head of Studio"` est dans les variantes et aucune variante
     ne contient `50K` (la forme exacte de la première variante n'est pas imposée).
   - `"Growth Marketer 45-55k€"` → aucune variante ne contient `45` ni `55`.
   - `"Web3 Growth Lead"` → `["Web3 Growth Lead"]`.
   - `"Dev Python - Django"` → `["Dev Python - Django"]` (pas de coupe sur ` - `).
   - `None` et `""` → `[]`.
2. `best_match` : `Board("workable", "data-recrutement", "Data Recrutement", [dict(title="Head of Studio", location="Paris", url="https://apply.workable.com/data-recrutement/j/1")])`
   et une `Offer(title="Head of Studio | Agence Growth | Paris | 50K", company="Data Recrutement", location="Paris")` →
   le job est trouvé. Avec un job « Data Engineer » à la place → `None`.
3. `link_employer_drafts`, employeur trouvé : offre DRAFT_READY, `url="https://fr.jooble.org/desc/-1"`, `apply_url=None`,
   `direct_apply` remplacé par `lambda o, cache=None: {"apply_url": "https://assoconnect.teamtailor.com/jobs/1", "ats_type": "teamtailor"}`
   → résultat `{"examinees": 1, "trouvees": 1}`, en base `apply_url` et `ats_type` mis à jour, `enrich_tried_at` renseigné,
   statut toujours DRAFT_READY, dernière entrée de l'historique contenant « formulaire de l'employeur trouvé ».
4. Rien trouvé (`direct_apply` renvoie `None`) puis en panne (lève `RuntimeError`) : `trouvees == 0`, `apply_url` inchangé,
   `enrich_tried_at` renseigné, aucune exception.
5. Pas de nouvel essai trop tôt : `enrich_tried_at` = il y a 1 jour → l'offre n'est pas examinée (`examinees == 0`) ;
   il y a `RETRY_DAYS + 1` jours → examinée.
6. Ignorées : offre dont `apply_url` est déjà sur `jobs.lever.co` ; offre au statut SCORED ; offre sans entreprise.
7. `pytest` complet doit passer (aucune régression), en particulier `tests/test_agent4_erreurs.py`,
   `tests/test_jooble_sans_navigateur.py`, `tests/test_dedup.py`, `tests/test_enrich.py`.
