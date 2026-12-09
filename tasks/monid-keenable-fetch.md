# Monid : Keenable « fetch » avant Keenable « search » (annonces Indeed/Jooble)

## Pourquoi
`MonidReader._from_keenable` passe l'URL de l'annonce à `/promo/v1/search`, qui ne lit la page que si elle est indexée
et dont le quota gratuit (30/jour) est vite épuisé. Keenable offre aussi `/promo/v1/fetch` (gratuit, quota séparé de
30/jour, 5/min) qui lit directement une URL et renvoie la page Indeed complète en markdown (testé : ~4 300 caractères
pour une annonce Indeed). On l'essaie d'abord, la recherche reste en secours.

## Fichiers
- `app/agents/monid.py` (seul fichier de code)
- `tests/test_monid.py`

## Comportement attendu (app/agents/monid.py)
1. Nouvelle étape `keenable_fetch`, avant l'étape Keenable actuelle (renommée `keenable_search`), puis `tinyfish` :
   ordre dans `complete()` : `("keenable_fetch", self._from_keenable_fetch), ("keenable_search", self._from_keenable),
   ("tinyfish", self._from_tinyfish)`. `_STEPS = frozenset({"keenable_fetch", "keenable_search", "tinyfish"})`.
2. `_from_keenable_fetch(offer)` :
   - `page = indeed.page_url(offer.url)` ; `None` si pas de page.
   - `out = self.monid.run("keenable", "/promo/v1/fetch", query={"url": page, "max_chars": 15000})`
     (paramètres en **queryParams**, pas en body).
   - Texte : `out.get("content") or ""`. Ensuite exactement le même traitement que `_from_keenable` (validation
     `_valid`, Jooble -> `indeed.parse_jooble_page(text)["description"]`, sinon à partir de « Description du poste »,
     `dedup.is_partial`, salaire `indeed.parse_salary(text[:3000])`). Factoriser ce traitement commun dans une fonction
     privée `_keenable_text(offer, text)` utilisée par les deux étapes. Détail renvoyé : `"keenable fetch"`.
   - `_from_keenable` (search) renvoie le détail `"keenable search"`.
3. Le reste ne change pas : `MonidStop` arrête le lecteur, `MonidRateLimit` ajoute le label de l'étape à `self.skip`
   (donc fetch et search ont chacun leur propre coupure), autre erreur -> étape suivante.
4. Mettre à jour la docstring du module (1. Keenable fetch, 2. Keenable search, 3. TinyFish ; quotas 30/jour chacun).

## Tests (tests/test_monid.py)
- Adapter les tests existants à l'ordre nouveau : là où un test attend un premier appel `keenable /promo/v1/search`,
  le fake ne répond rien pour `/promo/v1/fetch` (réponse par défaut `results: []` -> pas de `content` -> étape suivante),
  donc ajuster les comptes d'appels et les index (`fake.calls[...]`) en conséquence. Le test 429 doit rester vrai
  pour l'étape concernée.
- Nouveau : `test_keenable_fetch_complete_offre_indeed` : fetch renvoie `{"url": ..., "title": ..., "content": INDEED_MD}`
  -> offre complétée, salaire (32000, 38000), **un seul** run, et `input` == `{"queryParams": {"url": "https://fr.indeed.com/viewjob?jk=1", "max_chars": 15000}}`.
- Nouveau : fetch en 429 (HTTP 429 sur le POST) sur la 1re offre -> search est essayé pour cette offre ; sur une
  2e offre du même passage, plus aucun appel à `/promo/v1/fetch`.
- `pytest` complet doit passer.
