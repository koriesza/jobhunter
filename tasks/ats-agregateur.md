# Nouvelle source : agrégateur ATS gratuit (job-board-aggregator, GitHub)

## Pourquoi
`ats_boards.py` lit les pages carrières ATS **entreprise par entreprise** : il faut déjà connaître l'entreprise.
Le projet libre [Riley-Dorrington/job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator)
(code MIT, données CC BY-NC, usage perso permis) récupère chaque jour environ 1,2 million d'offres d'environ 20 000 entreprises.
Elles viennent de Greenhouse, Lever, Ashby, Workday, BambooHR, iCIMS, Paylocity et Join. Le projet publie le tout gratuitement,
sans clé, en fichiers JSON compressés. Environ 0,8 % des offres sont en France (≈ 10 000), surtout chez des grands groupes
sur Workday. Cette source sert à **découvrir** des offres d'entreprises qu'on ne cible pas encore.

## Données (relevées le 10/12/2026)
- Manifeste : `GET https://riley-dorrington.github.io/job-board-data/data/chunks/jobs_manifest.json`
  -> `{"chunks": ["jobs_chunk_0.json.gz", …], "last_updated": "…", …}` (48 fichiers, environ 1,3 Mo chacun, 56 Mo en tout).
- Fichier : `GET …/data/chunks/<nom>` -> gzip d'une **liste JSON** d'environ 25 000 offres. Clés d'une offre :
  `title`, `company`, `location` (texte libre : `"Paris, France"`, `"Southlake, TX"`, `"US, Remote"`, `"Not specified"`),
  `url`, `ats` (`"Greenhouse"`, `"Lever"`, `"Ashby"`, `"Workday"`, `"BambooHR"`, `"iCIMS"`, `"Paylocity"`, `"Join"`),
  `salary` (souvent null), `remote` (bool, parfois absent), `coords` ([lat, lon], parfois absent), `first_seen` (ISO),
  `scraped_at`, `updated_at`, `is_recruiter` (bool), `skill_level`, `workplaceType` (Join seulement).
  **Pas de description.**
- Formats d'URL vus :
  - Greenhouse `https://job-boards.greenhouse.io/<slug>/jobs/<id>`
  - Lever `https://jobs.lever.co/<slug>/<uuid>`
  - Ashby `https://jobs.ashbyhq.com/<slug>/<uuid>`
  - Workday `https://<tenant>.wd<N>.myworkdayjobs.com/[<locale>/]<site>/job/<lieu>/<intitulé>_<réf>`
  - Join `https://join.com/companies/<slug>/<id>`
  - BambooHR `https://<sub>.bamboohr.com/careers/<id>`
  - iCIMS `https://careers-<x>.icims.com/jobs/<id>/<titre>/job`
  - Paylocity `https://recruiting.paylocity.com/recruiting/Jobs/Details/<id>`

## Fichiers
- `app/agents/ats_agregateur.py` (nouveau)
- `app/agents/sourcer.py` (branchement dans `run_sourcing`, libellé dans `_batch_label`, docstring du module)
- `app/reglages.py` (`_agregateurs_changes`)
- `app/api/templates/reglages.html` (interrupteur à côté d'Arbeitnow)
- `app/api/templates/wiki.html` (une ligne dans la liste des sources, après Arbeitnow)
- `config/criteres.example.yaml` (section `sourcing.agregateur_ats`)
- `tests/test_ats_agregateur.py` (nouveau)

Ne touche à aucun autre fichier.

## Comportement attendu

### app/agents/ats_agregateur.py
Docstring de module en français : d'où viennent les données (repo + licence CC BY-NC, usage perso), mise à jour quotidienne,
pas de description, d'où l'étape de complément décrite ci-dessous.

Constantes :
`BASE = "https://riley-dorrington.github.io/job-board-data/data/chunks"`, `MANIFEST = f"{BASE}/jobs_manifest.json"`,
`UA = sourcer.UA`, `ETAT = "agregateur_ats.json"` (dans `get_settings().data_dir`), `DIRECT = {"greenhouse", "lever", "ashby"}`.

1. `_get_bytes(url) -> bytes` : `httpx.get(url, timeout=60, headers={"User-Agent": UA}, follow_redirects=True)`,
   `raise_for_status()`, renvoie `.content`. `_get_json(url) -> dict` : idem, renvoie `.json()`.
2. `iter_jobs(manifest: dict, get_bytes=_get_bytes) -> Iterator[dict]` : pour chaque nom de `manifest["chunks"]`,
   télécharge `f"{BASE}/{nom}"`, `json.loads(gzip.decompress(...))`, renvoie les offres une par une. Un fichier en échec
   (`httpx.HTTPError`, `OSError`, `ValueError`) : log warning puis fichier suivant. Ne jamais garder plus d'un fichier en mémoire.
3. `en_france(job) -> bool` : vrai si `location` contient « france » (sans tenir compte de la casse), ou correspond à
   `sourcer._FRANCE`. Sinon, vrai si `coords` est dans le rectangle de la France métropolitaine (lat 42.3–51.1,
   lon -4.8–8.2) **et** que `location` ne nomme aucun autre pays (`sourcer._HORS_UE` ne correspond pas, et aucun mot de
   `sourcer._PAYS_UE` autre que france/paris).
4. `teletravail_europe(job) -> bool` : `job.get("remote")` vrai, ou `location` correspond à `sourcer._REMOTE_LIEU` ;
   **et** `location` correspond à `sourcer._EUROPE` (insensible à la casse) ou ne nomme aucun pays (`"Remote"`,
   `"Anywhere"`). Faux si `sourcer._HORS_UE` correspond à `location` sans `_EUROPE`.
5. `retenir(job, c, cfg, depuis: datetime) -> bool` : intitulé accepté par `sourcer._keep(title, c)` ; `is_recruiter`
   faux ; `first_seen` >= `depuis` (date ISO illisible = rejet) ; entreprise absente de `cfg.get("entreprises_exclues")`
   (comparaison avec `matching.norm`) ; et `en_france(job)`, ou `cfg.get("teletravail_europe", True)` et
   `teletravail_europe(job)`.
6. `external_id(job) -> str` : Greenhouse, Lever et Ashby -> `f"{slug}:{id}"` tiré de l'URL (`ats_boards.parse_ats_url`
   donne le slug ; l'id est le dernier segment du chemin). Ce format est celui de `ats_boards.to_offer_fields`, donc une
   offre déjà lue par `ats_boards` est reconnue comme doublon par `upsert_offer`. Autres ATS -> l'URL sans `?…` ni `#…`.
7. `_workday_api(url) -> Optional[str]` : `https://<tenant>.wdN.myworkdayjobs.com/[<locale>/]<site>/job/<reste>` ->
   `https://<tenant>.wdN.myworkdayjobs.com/wday/cxs/<tenant>/<site>/job/<reste>`. La locale (`en-US`, `fr-FR`…, motif
   `[a-z]{2}-[A-Z]{2}`) est optionnelle. Renvoie `None` si l'URL ne correspond pas.
8. `completer(job, c, boards: dict, get_json=_get_json, fetch_board=ats_boards.fetch_board) -> Optional[dict]` :
   renvoie les champs d'`Offer`, ou `None` pour ignorer l'offre.
   - **Greenhouse / Lever / Ashby** : `(ats, slug) = ats_boards.parse_ats_url(url)` ; la board est mise en cache dans
     `boards[(ats, slug)]` pour toute la passe (`fetch_board(ats, slug, want=lambda t: sourcer._keep(t, c))`, et
     `BoardNotFound` ou `httpx.HTTPError` mettent `None` en cache). Dans `board.jobs`, chercher l'offre dont l'`id` (en
     texte) est le dernier segment de l'URL, ou dont `url` / `apply_url` est égale à l'URL. Trouvée ->
     `ats_boards.to_offer_fields(board, j, company=job["company"])`. Board introuvable ou offre absente (déjà pourvue) -> `None`.
   - **Workday** : `get_json(_workday_api(url))` ; `info = data["jobPostingInfo"]` ; description =
     `sourcer.html_to_text(info["jobDescription"])` ; source `"workday"` ; `ats_type="workday"` ;
     `url` = `info.get("externalUrl") or url` ; `apply_url` = même valeur ; `title` = `info.get("title") or job["title"]` ;
     `company` = `job["company"] or (data.get("hiringOrganization") or {}).get("name")` (vérifié : `hiringOrganization`
     donne l'entité juridique, ex. « FR11 AB InBev France ») ; `external_id` reste celui de `external_id(job)` ; `location` =
     `info.get("location") or job["location"]` ; `contract_type` = `info.get("timeType")`. Erreur HTTP, JSON inattendu
     (`KeyError`, `TypeError`, `ValueError`) ou URL non reconnue -> offre partielle (voir ci-dessous).
   - **Join, BambooHR, iCIMS, Paylocity** (et Workday en échec) : offre **partielle**. `source` = nom de l'ATS en
     minuscules, `ats_type` = idem, `url` = `apply_url` = URL de l'offre, `description` =
     `f"{MARK}\nIntitulé : {title}\nEntreprise : {company}\nLieu : {location}"`, avec
     `MARK = "[ANNONCE COMPLÈTE INACCESSIBLE — l'agrégateur ATS ne donne que l'intitulé]"` (il commence par
     `dedup.PARTIAL_MARK` : `enrich.py` cherchera ensuite l'annonce complète).
   - Pour toutes les offres : `external_id = external_id(job)` ; `title[:300]` ; `company[:200]` ; `remote_policy` =
     `"full_remote"` si `teletravail_europe(job)` et pas `en_france(job)`, sinon la valeur déjà calculée ou `None`.
   - Offre en télétravail hors de France (`not en_france(job)`) avec une description complète : si
     `sourcer.restriction_hors_france(title, location, description)` renvoie un motif -> `None` (log debug du motif).
9. `from_ats_agregateur(c: dict, get_json=_get_json, get_bytes=_get_bytes, fetch_board=ats_boards.fetch_board,
   now=None) -> Iterator[dict]` :
   - `cfg = sourcer._cfg(c, "agregateur_ats")` ; `now = now or datetime.now(timezone.utc)`.
   - État dans `data_dir / ETAT` : `{"last_updated": "…", "vus": {"<external_id>": "<date ISO>"}}` (fichier absent ou
     illisible = état vide). Retirer de `vus` les entrées de plus de 45 jours.
   - `manifest = get_json(MANIFEST)`. Si `manifest.get("last_updated")` est égal à `etat["last_updated"]` : log info
     « Agrégateur ATS : pas de nouvelles données depuis le dernier passage », puis fin (les données changent une fois
     par jour ; le sourcing tourne plus souvent).
   - `depuis = now - timedelta(days=int(cfg.get("jours", 3)))`. Parcourir `iter_jobs` ; garder les offres
     `retenir(...)` dont `external_id` n'est pas dans `vus` ; au plus `int(cfg.get("max_offres", 40))` offres complétées
     par passage (les plus récentes d'abord : trier les offres retenues par `first_seen` décroissant **après** le
     parcours ; ne garder en mémoire que les offres retenues).
   - Pour chacune : `completer(...)`, `vus[external_id] = now.isoformat()` (même quand `completer` renvoie `None`),
     `yield` si non `None`, `sourcer.polite_pause(0.3, 0.8)` entre deux appels réseau.
   - En fin de parcours (y compris si le générateur est arrêté : `try/finally`), enregistrer l'état.
     `last_updated` n'est enregistré que si **toutes** les offres retenues ont été traitées (sinon le passage suivant
     reprend les restantes).
   - Log info final : offres lues, offres en France ou en télétravail Europe retenues, complètes, partielles, ignorées.

### app/agents/sourcer.py
- `run_sourcing` : après Arbeitnow, `if (src.get("agregateur_ats") or {}).get("actif"):` importer
  `from_ats_agregateur` depuis `app.agents.ats_agregateur` et l'ajouter aux `batches`.
- `_batch_label` : `"from_ats_agregateur": "Agrégateur ATS (GitHub)"`.
- Docstring du module : ajouter une ligne pour cette source dans la liste des agrégateurs.

### app/reglages.py
Dans `_agregateurs_changes`, sur le modèle d'Arbeitnow, avec un champ caché `agregateur_ats_form` :
`actif` (case `agregateur_ats_actif`, défaut False) et `teletravail_europe` (case `agregateur_ats_europe`, défaut True).

### app/api/templates/reglages.html
Juste après les interrupteurs Arbeitnow, même style (`ui.switch`) :
- `agregateur_ats_actif` : « Agrégateur ATS : grands groupes et start-up (Workday, Greenhouse, Lever…) ». Aide :
  « Sans clé. Base libre mise à jour chaque jour (job-board-aggregator sur GitHub). Tri sur tes intitulés cibles. »
- `agregateur_ats_europe` : « Agrégateur ATS : garder le télétravail ouvert depuis l'Europe ».

### app/api/templates/wiki.html
Après la ligne Arbeitnow, une ligne `<li>` sur le même modèle (état active ou coupée). Contenu : base libre sur GitHub,
environ 10 000 offres en France, mise à jour chaque jour. JobHunter garde les offres des 3 derniers jours qui
correspondent aux intitulés cibles. Il va chercher l'annonce complète chez l'employeur (Greenhouse, Lever, Ashby,
Workday). Pour les autres ATS, elle est complétée plus tard comme les offres Indeed.

### config/criteres.example.yaml
Après `arbeitnow`, avec un commentaire en français :
```yaml
  agregateur_ats:
    actif: true
    jours: 3                    # offres apparues depuis moins de 3 jours
    max_offres: 40              # annonces complétées par passage
    teletravail_europe: true    # garder le télétravail ouvert depuis l'Europe
    entreprises_exclues: []
```

## Tests (tests/test_ats_agregateur.py, sans réseau)
Faux `get_json`, `get_bytes` (gzip d'une liste JSON construite dans le test) et `fetch_board`. `polite_pause` est
neutralisé (`monkeypatch.setattr(sourcer, "polite_pause", …)`, comme dans `test_arbeitnow.py`). `data_dir` est déjà un dossier
temporaire (`tests/conftest.py`) : supprimer `data_dir / ETAT` au début de chaque test qui lit l'état. Critères `c` minimaux avec
`postes_cibles: ["Chef de projet marketing"]`.
1. `en_france` : « Paris, France » oui ; « Lyon » oui ; « Brussels, Belgium » non ; « Southlake, TX » non ;
   coords (48.85, 2.35) avec « Not specified » oui ; coords (50.85, 4.35) avec « Brussels » non.
2. `teletravail_europe` : « Remote, EMEA » oui ; « US, Remote » non ; « Remote » avec `remote=True` oui.
3. `retenir` : intitulé hors cible rejeté ; `is_recruiter=True` rejeté ; `first_seen` trop ancien rejeté ; entreprise exclue rejetée.
4. `external_id` : Greenhouse `job-boards.greenhouse.io/acme/jobs/123` -> `"acme:123"` ; Lever et Ashby -> `slug:uuid` ;
   Workday -> URL sans query.
5. `_workday_api` : avec et sans locale ; URL non Workday -> `None`.
6. `completer` Greenhouse : le faux `fetch_board` renvoie une board contenant l'offre -> champs de `to_offer_fields` avec
   `company` de l'agrégateur ; deux offres de la même board -> `fetch_board` appelé une seule fois ; offre absente -> `None`.
7. `completer` Workday : faux JSON `{"jobPostingInfo": {"title", "jobDescription": "<p>…</p>", "location", "externalUrl",
   "timeType"}, "hiringOrganization": {"name"}}` -> description en texte, source `workday` ; JSON incomplet -> offre partielle
   dont la description commence par `dedup.PARTIAL_MARK`.
8. `completer` Join -> offre partielle, `source == "join"`.
9. Télétravail hors de France avec une description qui exige de résider aux États-Unis -> `None`.
10. `from_ats_agregateur` : (a) manifeste inchangé -> rien n'est produit et `get_bytes` n'est pas appelé ; (b) une offre
    déjà dans `vus` n'est pas recomplétée au passage suivant (nouveau `last_updated`) ; (c) `max_offres=1` avec 2 offres
    retenues -> 1 seule produite, la plus récente, et `last_updated` **non** enregistré ; (d) un fichier en erreur HTTP
    n'arrête pas les autres.
11. `sourcer._batch_label` d'un générateur `from_ats_agregateur` -> « Agrégateur ATS (GitHub) ».

`pytest` complet vert (pas seulement le nouveau fichier).

## Corrections après essai sur les vraies données (2ᵉ passage Neon)
Ne modifie que `app/agents/ats_agregateur.py`, `tests/test_ats_agregateur.py` et `config/criteres.example.yaml`.
Garde le bloc déjà présent dans `completer` : « `if not est_en_france and partielle: return None` » et son test.

A. **`teletravail_europe` plus strict.** Vrai seulement si (`remote` vrai ou `sourcer._REMOTE_LIEU` trouve un mot dans
   `location`) **et** si `location` contient une zone large ou la France :
   `re.compile(r"\b(europe|european|eu|eea|emea|cet|cest|worldwide|anywhere|global|international|france)\b", re.I)`.
   « Remote » seul, « Remote Germany », « Remote, Spain » et « US, Remote » renvoient Faux. Supprimer `_REMOTE_GENERIQUE`
   s'il ne sert plus. Test 2 mis à jour : « Remote, EMEA » vrai ; « Remote (Global) » vrai ; « Remote - Europe » vrai ;
   « Remote » avec `remote=True` faux ; « Remote Germany » faux ; « US, Remote » faux.
B. **Nom d'entreprise pour Greenhouse / Lever / Ashby** dans `completer` : `board.company_name` s'il existe. Sinon,
   l'entreprise de l'agrégateur, **sauf** si elle n'est que le slug (comparaison en minuscules, sans espaces ni tirets).
   Dans ce cas, passer `company=None` : `to_offer_fields` met le slug en forme de titre. Test 6 mis à jour : board avec
   `company_name="Acme Corp"` -> `"Acme Corp"` ; board sans `company_name`, entreprise de l'agrégateur `"acme"` -> `"Acme"` ;
   board sans `company_name`, entreprise `"Acme France"` -> `"Acme France"`.
C. **Jobgether exclu par défaut** (il republie les annonces d'autres entreprises) : dans `retenir`,
   `cfg.get("entreprises_exclues", ["Jobgether"])` ; dans `config/criteres.example.yaml`,
   `entreprises_exclues: [Jobgether]   # republie les annonces d'autres entreprises`. Test 3 : `cfg={}`, entreprise
   « Jobgether » -> rejetée.

`pytest` complet vert.
