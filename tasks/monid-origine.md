# Offre d'origine (Jooble) : recherche web via Monid gratuit, Firecrawl en secours

## Pourquoi
`origine.trouver` utilise Firecrawl (payant) pour 2 étapes. Étape 1 (suivre le lien Jooble `/away/<id>`) : testé,
TinyFish et Keenable sont **bloqués** par Jooble (`bot_blocked` / 403) -> **on garde Firecrawl pour l'étape 1**.
Étape 2 (recherche web + lecture de 3 pages max) : TinyFish la fait gratuitement :
- `tinyfish /free/search` (queryParams `query`, `exclude_domains`, `location`, `language`, `purpose`) ->
  `{"results": [{"url", "title", "snippet", "site_name"}]}`
- `tinyfish /free/fetch` (body `{"urls": [...≤10], "format": "markdown", "per_url_timeout_ms": 60000}`) ->
  `{"results": [{"url", "title"?, "text"}], "errors": [{"url", "error"}]}`

## Fichiers
- `app/agents/origine.py`
- `tests/test_origine.py`

## Comportement attendu (app/agents/origine.py)
1. `trouver(offer, client=None, api_key=None, monid_key=None)` : `api_key` = clé Firecrawl comme aujourd'hui ;
   `monid_key` par défaut `get_settings().monid_api_key` (strip). Si **aucune** des deux clés : `None`.
2. Étape 1 (redirection Jooble) : inchangée, seulement si clé Firecrawl.
3. Étape 2 — d'abord Monid si clé Monid, via `monid.MonidClient(monid_key, client=client)` :
   - même requête qu'aujourd'hui (`"titre"` ou `"titre" "entreprise"`), en `query`, avec
     `exclude_domains` = domaines dérivés de `AGREGATEURS` sous forme de domaines (`"jooble.org,adzuna.fr,talent.com,
     jobijoba.com,optioncarriere.com,careerjet.fr,jobrapido.com,trovit.fr,whatjobs.com,jora.com,neuvoo.fr,indeed.com,linkedin.com,google.com"`
     — constante `EXCLUS_MONID`), `location: "FR"`, `language: "fr"`, `purpose: "Retrouver l'offre d'emploi sur le site de l'employeur"`.
   - Garder les 3 premières URL non vides et non `est_agregateur`, puis **un seul** appel `/free/fetch` pour ces URL.
   - Pour chaque résultat dans l'ordre des URL : `markdown = text`, `html = ""`, titre = `title` du résultat fetch, sinon
     celui du résultat de recherche ; si `meme_offre(offer, titre, "", markdown)` -> `{"url": url, "methode": "recherche",
     "expiree": expiree("", markdown)}`.
   - Toute exception Monid (`monid.MonidError` et sous-classes, réseau, JSON) -> log info et on passe à Firecrawl.
4. Puis, si rien trouvé et clé Firecrawl : l'étape 2 Firecrawl actuelle, inchangée.
5. Vérifier que `alerts.parse_job_page("", markdown)` ne plante pas avec un html vide (sinon le protéger dans `meme_offre`).
6. Docstring du module : étape 1 Firecrawl (Jooble bloque les lecteurs gratuits), recherche web via Monid (gratuit)
   puis Firecrawl en secours. « Ne lève jamais d'exception » reste vrai.

## Tests (tests/test_origine.py) — aucun réseau, MockTransport
- Clé Monid seule, offre Jooble : pas d'appel Firecrawl ; TinyFish search renvoie un agrégateur + la vraie offre ->
  fetch appelé avec la seule bonne URL -> `methode == "recherche"`.
- Monid search en erreur (HTTP 500) + clé Firecrawl -> l'étape Firecrawl de recherche est utilisée.
- Clé Firecrawl seule : comportement actuel inchangé (les tests existants passent sans modification, en forçant
  `monid_key=""` si nécessaire).
- Aucune clé -> `None` (adapter `test_sans_cle`).
- `pytest` complet doit passer.
