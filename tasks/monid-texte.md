# Monid : annonce complète via Keenable puis TinyFish (option)

## Pourquoi
Les alertes Indeed et Jooble ne donnent qu'un extrait. Firecrawl (app/agents/indeed.py) lit la page Indeed/Jooble,
mais échoue souvent : page de connexion Indeed, page Jooble disparue. Un test sur 10 annonces (9 décembre 2026) :
Firecrawl 6/10 ; Keenable (lien de l'offre) 8/10 ; recherche TinyFish puis lecture 8/10 ; les deux enchaînés 10/10.
Ces deux services passent par Monid (api.monid.ai), une seule clé ; on n'utilise que leurs offres gratuites.

## Fichiers
- NOUVEAU `app/agents/monid.py` : client Monid + lecteur `MonidReader`.
- `app/agents/enrich.py` : brancher le lecteur dans `enrich_offer` et `enrich_partial_offers`.
- `app/config.py` : `monid_api_key: str = ""` (à côté de `firecrawl_api_key`).
- `app/reglages.py` : entrée `MONID_API_KEY` dans `ENV_FIELDS` (après FIRECRAWL_API_KEY) ; `_monid_changes(f)` sur le
  modèle de `_firecrawl_changes` (marqueur `monid_form`, case `alertes_monid` -> `alertes_email.monid`, défaut False),
  ajoutée à la ligne qui fusionne `_firecrawl_changes(f)`.
- `app/api/reglages_web.py` : `has_monid` à côté de `has_firecrawl`.
- `app/api/templates/reglages.html` : juste après l'interrupteur Firecrawl (ligne ~240), un champ caché `monid_form`
  et `ui.switch('alertes_monid', …)` sur le même modèle (texte plus bas).
- NOUVEAU `tests/test_monid.py`.
Ne touche à aucun autre fichier.

## app/agents/monid.py

Docstring de module en français, dans le style de `indeed.py` (pourquoi, coût, clé, option).

Constantes :
```python
API = "https://api.monid.ai"
SOURCES = indeed.SOURCES            # {"alerte_indeed", "jooble"}
AGGREGATORS = "indeed.com,fr.indeed.com,jooble.org,fr.jooble.org,linkedin.com"
MIN_TEXT = 800
POLL_S, MAX_WAIT_S = 3.0, 120.0
EXPIRED = ("cette offre est expirée", "offre n'est plus disponible", "this job has expired", "offre expirée")
```

`enabled(c=None) -> bool` : comme `indeed.enabled`, avec `alertes_email.monid` et `get_settings().monid_api_key`.

### Client
`class MonidClient(api_key, client: httpx.Client | None = None, sleep=time.sleep)` :
- `run(provider, endpoint, body=None, query=None) -> dict` :
  POST `{API}/v1/run`, en-têtes `Authorization: Bearer <clé>`, `Content-Type: application/json`,
  `X-Monid-Client: jobhunter`. Corps : `{"provider": p, "endpoint": e, "input": {...}}` où `input` contient
  `"body": body` si body, `"queryParams": query` si query.
  Réponse JSON = un « run » : `runId`, `status`, `output`. Tant que `status` n'est pas dans
  `{"COMPLETED","FAILED","BLOCKED","STOPPED","TIMED_OUT"}` : `sleep(POLL_S)` puis GET `{API}/v1/runs/{runId}`,
  au plus `MAX_WAIT_S` au total (compter les pauses), sinon `MonidError("délai dépassé")`.
  HTTP 401/402/403/429 -> `MonidStop(message)` (sous-classe de `MonidError`) ; autre statut HTTP >= 400 -> `MonidError`.
  Run final `BLOCKED` -> `MonidStop("solde ou budget Monid insuffisant")`. Sinon renvoie `run.get("output") or {}`.
- `self.calls` : nombre de runs lancés.

### Lecteur
`class MonidReader(api_key=None, client=None, sleep=time.sleep)` — même interface que `indeed.FirecrawlReader` :
`stopped: Optional[str]`, `used: int` (runs Monid lancés), `applies(offer)`, `complete(offer) -> str`.
Pré-filtre : comme `FirecrawlReader.__init__` (`ScorerAgent(llm=object()).hard_filters`, repli `lambda o: None`).

`applies(offer)` : False si `stopped`, pas de clé, `offer.source not in SOURCES`, ou filtre dur (non None).

`complete(offer)` : essaie dans l'ordre, s'arrête au premier texte valide, sinon renvoie `"introuvable"`.
HTTP 401/402/403 ou run `BLOCKED` (`MonidStop`) -> `self.stopped = message`, log warning, `"introuvable"`.
HTTP 429 sur une étape (quota gratuit Keenable de 30/jour, limite TinyFish) -> seule cette étape est coupée pour le
reste du passage (`self.skip: set[str]`, "keenable" ou "tinyfish") ; l'autre étape continue. `applies` est False si
`stopped` ou si les deux étapes sont dans `skip`. Test : 429 sur Keenable -> TinyFish appelé quand même, et l'offre
suivante n'appelle plus Keenable. Toute autre exception
(réseau, `MonidError`, JSON) sur une étape -> log info et passage à l'étape suivante.

1. **Keenable sur la page de l'offre** (seulement si `indeed.page_url(offer.url)`) :
   `run("keenable", "/promo/v1/search", body={"query": page, "snippet_max_length": 10000, "max_results": 1})`.
   Texte = `output["results"][0]["snippet"]` (markdown). Si `indeed.JOOBLE_ID.search(offer.url)` :
   `desc = indeed.parse_jooble_page(text)["description"]` ; sinon : à partir de « Description du poste » si présent
   (`text[i:]`), sinon `text`. Salaire : `indeed.parse_salary(text[:3000])`.
2. **Recherche TinyFish puis lecture** (seulement si `not is_unknown_company(offer.company)`) :
   `run("tinyfish", "/free/search", query={"query": f"{titre} {entreprise}", "location": "FR", "language": "fr",
   "exclude_domains": AGGREGATORS, "purpose": "Trouver l'annonce d'emploi complète"})` où `titre` = premier élément
   de `enrich.title_variants(offer.title)` (repli `offer.title`).
   Candidats : résultats (`output["results"]`, champs `title`, `url`, `site_name`, `snippet`) avec
   `enrich._title_sim(offer.title, r["title"]) >= 0.6` ET entreprise citée (`_company_in(offer.company, title, url,
   site_name, snippet)`). Tri par similarité décroissante, 3 au plus. Aucun candidat -> étape finie.
   `run("tinyfish", "/free/fetch", body={"urls": [...], "format": "markdown", "per_url_timeout_ms": 60000})` ;
   textes = `output["results"][i]["text"]` (avec `url`, `title`). Garder le plus long texte valide.
   Salaire : `indeed.parse_salary(text[:3000])`.

Texte valide (`_valid(offer, text) -> bool`) : `len(text.strip()) >= MIN_TEXT`, pas `dedup.is_partial(text)`,
pas `is_blocked_page(text[:20000], text)` (app.agents.alerts), aucun motif de `EXPIRED` dans
`text[:1500].lower()`, et au moins la moitié des mots du titre de plus de 3 lettres (normalisés : minuscules, sans
accents, sans « h/f », « f/h ») présents dans `text[:6000]` normalisé.

`_company_in(company, *texts)` : les mots (> 2 lettres, normalisés) des deux premiers mots significatifs de
l'entreprise tous présents dans les textes concaténés et normalisés. Ignorer les formes juridiques
(sa, sas, sarl, group, groupe) si présentes.

Fusion : comme la fin de `FirecrawlReader.complete` :
```python
fields = {"description": desc[:15000], "salary_min": smin, "salary_max": smax}
fields = {k: v for k, v in fields.items() if v}
fields.update(source=offer.source, external_id=offer.external_id, url=offer.url,
              apply_url=offer.apply_url or offer.url, ats_type=offer.ats_type or "indeed")
return dedup.merge(offer, fields)
```
Log info par offre : étape qui a réussi (« keenable » / « tinyfish : <url> ») ou « introuvable ».

## enrich.py
- `enrich_offer(..., web=None)` : nouveau paramètre (lecteur Monid). Ordre : page publique LinkedIn, employeur,
  **puis Monid** (`if res == "introuvable" and web is not None and web.applies(offer): res = web.complete(offer)`),
  puis Firecrawl comme avant. Monid passe avant Firecrawl : gratuit et meilleur taux sur le test.
  Mettre à jour la docstring du module (étape 4 : Monid, puis Firecrawl).
- `enrich_partial_offers` : `web = monid.MonidReader() if monid.enabled() else None` ; passer
  `web=web if due(o.enrich_tried_at) else None` (même rythme que la recherche employeur : pas de nouvelle colonne).
  Ajouter « Monid : %d appels » au log final (`web.used if web else 0`).

## Interrupteur (reglages.html)
Libellé : `Indeed et Jooble : chercher l’annonce complète avec Monid (Keenable, TinyFish)`.
Aide : `Si l’annonce n’est pas chez l’employeur, sa page est lue par Keenable, sinon l’annonce est cherchée sur
d’autres sites (HelloWork, Glassdoor…) par TinyFish. Passe avant Firecrawl. Seulement les offres gratuites de Monid
(Keenable : 30 lectures par jour pendant sa promotion), et seulement pour les offres qui passent tes filtres.
Clé Monid (app.monid.ai) à coller dans l’onglet Connexions.` + `' Clé Monid absente : rien ne sera lu.'` si pas de clé.
`ENV_FIELDS` : `("MONID_API_KEY", "Monid : clé d'API (annonces Indeed et Jooble)", "secret", "Compte sur app.monid.ai,
puis « API keys » ; la clé commence par monid_. Seules les offres gratuites sont utilisées. Active ensuite « … avec
Monid » dans Réglages > Sources.")`.

## Correction après test réel (essai 2)
Monid renvoie le code HTTP du **fournisseur** quand le corps est un « run » : par exemple HTTP 403 avec
`{"runId": …, "status": "COMPLETED", "output": null, "providerResponse": {"httpStatus": 403, "error": {"code":
"target_blocked", …}}}` quand Jooble refuse Keenable. Ce n'est PAS un refus de la clé.
- `MonidClient._check` : si le corps JSON est un run (dict avec `runId` et `status`), le renvoyer quel que soit le
  code HTTP. Seuls les corps qui ne sont pas des runs déclenchent : 401/402/403 -> `MonidStop`, 429 ->
  `MonidRateLimit`, autre >= 400 -> `MonidError`.
- `MonidClient.run`, une fois le run terminé : `BLOCKED` -> `MonidStop` ; `providerResponse.httpStatus == 429` ou
  run limité (`_is_rate_limited`) -> `MonidRateLimit` ; `providerResponse.httpStatus >= 400` ou statut `FAILED`,
  `STOPPED`, `TIMED_OUT` -> `MonidError` (l'étape échoue, l'étape suivante est tentée, rien n'est coupé).
- Tests à ajouter : HTTP 403 + run (`providerResponse.httpStatus` 403) sur Keenable -> TinyFish tenté, `stopped`
  None, `skip` vide ; HTTP 429 + run (`providerResponse.httpStatus` 429) sur Keenable -> "keenable" dans `skip` ;
  HTTP 403 avec un corps qui n'est pas un run -> `stopped` (test existant conservé).

## Tests (tests/test_monid.py)
Sur le modèle de `tests/test_indeed_firecrawl.py` (fixtures `session`, `sourcer.upsert_offer`, `httpx.MockTransport`,
`ats_boards.detect`/`Cache` neutralisés). Un faux Monid qui répond selon `(provider, endpoint)` du corps POST.
1. Keenable renvoie la page Indeed (markdown avec « Description du poste » + missions longues) -> offre complétée,
   salaire lu, 1 seul run.
2. Keenable vide -> TinyFish search (un résultat bon titre + bonne entreprise, un résultat autre entreprise) ->
   fetch appelé avec la seule bonne URL -> offre complétée.
3. Texte trop court / page anti-robot / « Cette offre est expirée » -> `"introuvable"`.
4. HTTP 402 au premier run -> `stopped` renseigné, `"introuvable"`, plus aucun appel pour l'offre suivante.
5. Run `RUNNING` puis GET `COMPLETED` -> sondage (pause notée), résultat lu.
6. Offre écartée par un filtre dur -> `applies` False, aucun appel.
7. `enrich_offer` : employeur introuvable -> Monid réussit -> Firecrawl jamais appelé ; Monid échoue -> Firecrawl appelé.
8. `enabled()` demande la clé et l'interrupteur ; `_monid_changes` lit la case du formulaire.

Critères : `pytest` passe en entier (les tests existants aussi), aucun appel réseau réel dans les tests.
