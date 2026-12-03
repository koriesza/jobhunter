# Retrouver l'offre d'origine d'une offre Jooble (sans adaptateur par site)

## Problème
Une offre Jooble n'a que l'adresse Jooble (`url` = `https://fr.jooble.org/desc/<id>?…`, `apply_url` vide). Jooble
bloque notre navigateur, et la recherche actuelle (`enrich.direct_apply`) ne regarde que les pages carrières
d'employeurs (Greenhouse, Lever…). Exemple réel : l'offre « Directeur / Directrice communication et marketing
digital » de « Bras Droit des Dirigeants » est publiée à l'origine sur pmejob.fr, introuvable aujourd'hui.

**Fait vérifié** : l'API Firecrawl `POST https://api.firecrawl.dev/v2/scrape` avec
`{"url": "https://fr.jooble.org/away/<id>", "formats": ["markdown", "rawHtml"], "onlyMainContent": true, "timeout": 60000}`
suit la redirection de Jooble : la réponse `data.metadata.url` vaut l'adresse finale du site d'origine
(ici `https://www.pmejob.fr/emploi/directeur-…-1055589`), `data.metadata.sourceURL` l'adresse Jooble,
`data.metadata.title` le titre de la page, `data.rawHtml` / `data.markdown` son contenu.

## Fichiers à toucher (et rien d'autre)
- `app/agents/origine.py` (nouveau)
- `app/agents/executor.py` (fonction `run_for_offer`, bloc `if "jooble." in (url or "").lower():` uniquement)
- `app/api/main.py` (une nouvelle route, juste après la route `supprimer`)
- `app/api/templates/offer.html` (bloc `<p class="offer-links">` + un petit message juste au-dessus)
- `tests/test_origine.py` (nouveau)

## 1. app/agents/origine.py (nouveau)
```python
"""Offre d'origine d'une offre d'agrégateur (Jooble) : on suit le lien « Postuler » de Jooble avec Firecrawl
(qui passe sa protection anti-robot), puis on vérifie que la page trouvée est bien la même offre.
Recherche web en secours. Une lecture Firecrawl = 1 crédit : appelé seulement pour une offre que tu envoies."""
```
Constantes :
- `SCRAPE_API = "https://api.firecrawl.dev/v2/scrape"` ; `SEARCH_API = "https://api.firecrawl.dev/v2/search"`.
- `AGREGATEURS = ("jooble.", "adzuna.", "talent.com", "jobijoba.", "optioncarriere.", "careerjet.", "jobrapido.",
  "trovit.", "whatjobs.", "jora.", "neuvoo.", "indeed.", "linkedin.", "google.")`
- `EXPIREE_RE = re.compile(r"(?i)offre (?:n['’]est plus (?:disponible|en ligne)|expir[ée]e|pourvue|cl[ôo]tur[ée]e)|no longer (?:available|accepting)|job (?:has )?expired")`

Fonctions :
- `def est_agregateur(url: str) -> bool` : l'hôte (`app.urls.host(url)`, en minuscules) contient un des `AGREGATEURS`.
- `def meme_offre(offer, page_title: str, html: str, markdown: str) -> bool` :
  - champs = `app.agents.alerts.parse_job_page(html, markdown)` (lit le JSON-LD JobPosting) ;
  - titre candidat = `champs["title"]` s'il existe, sinon `page_title` ;
  - vrai si `app.matching.title_similarity(offer.title, titre) >= 0.6` **et** l'entreprise correspond :
    `company_key(offer.company)` (de `app.matching`) est contenu dans `company_key(champs["company"])`, ou dans
    `company_key(page_title)`, ou dans `company_key(markdown[:3000])`. Si `is_unknown_company(offer.company)`,
    la condition entreprise est ignorée.
- `def expiree(html: str, markdown: str) -> bool` : vrai si `EXPIREE_RE` trouve un texte dans `markdown[:4000]`, ou si
  le `deadline` de `parse_job_page` est une date ISO passée (comparer la partie date `AAAA-MM-JJ` à `date.today()` ;
  date illisible = pas expirée).
- `def trouver(offer, client: httpx.Client | None = None, api_key: str | None = None) -> dict | None` :
  - `api_key` par défaut `get_settings().firecrawl_api_key` ; vide → `None`. `client` par défaut `httpx.Client(timeout=90)`.
  - **Étape 1 — redirection Jooble** : si `app.agents.indeed.JOOBLE_ID.search(offer.url or "")` trouve `(hôte, id)`,
    lire `f"{hôte}/away/{id}"` avec `SCRAPE_API` (corps ci-dessus, en-tête `Authorization: Bearer <clé>`).
    Si statut 200 et `metadata.url` existe et n'est pas un agrégateur et que la page n'est pas bloquée
    (`app.agents.alerts.is_blocked_page(html[:20000], markdown)` faux) :
    - si `expiree(...)` → `return {"url": final, "methode": "redirection", "expiree": True}` ;
    - sinon → `return {"url": final, "methode": "redirection", "expiree": False}`
      (la redirection vient de Jooble lui-même : pas besoin de `meme_offre` ici).
  - **Étape 2 — recherche web (secours)** : `POST SEARCH_API` avec
    `{"query": f'"{offer.title}" "{offer.company}"', "limit": 8, "country": "FR"}` (sans l'entreprise si
    `is_unknown_company`). Résultats : `data.web` si `data` est un dict, sinon `data` (comme `contacts.py`).
    Pour chaque résultat non agrégateur, dans l'ordre, au plus 3 : lire la page avec `SCRAPE_API` ; si
    `meme_offre(offer, metadata.title, html, markdown)` → même retour que l'étape 1 avec `"methode": "recherche"`
    (et `expiree` calculé).
  - Rien → `None`. Toute exception réseau/HTTP d'un appel → passer à la suite (log `info`), jamais d'exception
    remontée par `trouver`.
- `def appliquer(offer, trouve: dict) -> None` : si `trouve` et pas `trouve["expiree"]` :
  `offer.apply_url = trouve["url"]`, `offer.ats_type = None`.

## 2. executor.run_for_offer (bloc Jooble)
Après la recherche existante `autopilot.find_direct_form(offer)`, **si rien n'a été trouvé** :
- dans une `session_scope()`, recharger l'offre, `t = origine.trouver(offer)` (import dans la fonction :
  `from app.agents import origine`, appel via le module pour les tests), entouré de `try/except Exception` ;
- si `t` et pas `t["expiree"]` : `origine.appliquer(offer, t)`, log info « Offre %s : offre d'origine trouvée
  (%s, %s) au lieu de Jooble », puis `url, ats = t["url"], None` et on continue normalement (remplissage sur
  le site d'origine) ;
- si `t` et `t["expiree"]` : comme le cas manuel actuel, mais `send_log` = `JOOBLE_EXPIREE` (nouvelle constante :
  `"L'offre semble expirée sur son site d'origine : vérifie le lien avant d'envoyer. Si elle n'est plus en ligne,
  clique « Plus disponible »."`), notification avec `t["url"]`, et `return "origine_expiree"` ;
- sinon : comportement manuel actuel inchangé (`JOOBLE_MANUEL`, `return "jooble_manuel"`).

## 3. Route POST /offers/{offer_id}/origine (app/api/main.py)
Bouton manuel de la fiche. `o = _get(s, offer_id)` ; `from app.agents import origine` ; `t = origine.trouver(o)` ;
- `t` et pas expirée → `origine.appliquer(o, t)` puis redirection 303 vers `/offers/{id}?origine=trouvee` ;
- `t` expirée → 303 vers `/offers/{id}?origine=expiree` (rien changé) ;
- `None` → 303 vers `/offers/{id}?origine=introuvable`.
(Utiliser `RedirectResponse(..., status_code=303)`.)

## 4. offer.html
- Dans `<p class="offer-links">`, si `'jooble.' in (o.url or '')` et (`not o.apply_url` ou `'jooble.' in o.apply_url`) :
  `<form method="post" action="/offers/{{ o.id }}/origine" style="display:inline"><button class="btn btn-sm btn-quiet" onclick="this.disabled=true;this.textContent='Recherche…';this.form.submit()">{{ ui.icon('search') }}Trouver l'offre d'origine</button></form>`
- Juste au-dessus de `<p class="offer-links">`, selon `request.query_params.get('origine')` :
  - `trouvee` : `<p class="hint">Offre d'origine trouvée : « Page de candidature » mène maintenant au site d'origine.</p>`
  - `expiree` : `<p class="hint">L'offre semble expirée sur son site d'origine. Si c'est le cas, clique « Plus disponible ».</p>`
  - `introuvable` : `<p class="hint">Offre d'origine introuvable : postule depuis Jooble dans ton navigateur.</p>`
  (Le lien « Page de candidature » existant s'affiche déjà quand `apply_url` diffère de `url`.)

## 5. Tests (tests/test_origine.py)
Aucun réseau : `httpx.Client(transport=httpx.MockTransport(handler))` passé en `client=`, `api_key="test"`.
Offre construite en mémoire (`Offer(title="Directeur / Directrice communication et marketing digital",
company="Bras Droit des Dirigeants", url="https://fr.jooble.org/desc/5114339595364665741?ckey=x", source="jooble", …)`).
1. `test_redirection_jooble` : le handler répond au scrape de `/away/5114339595364665741` avec
   `metadata.url = "https://www.pmejob.fr/emploi/x-1055589"` → `trouver` renvoie cette url, `methode == "redirection"`,
   `expiree is False` ; la recherche n'est pas appelée.
2. `test_redirection_reste_sur_jooble_puis_recherche` : scrape `/away` → `metadata.url` sur jooble ; recherche →
   2 résultats (un `fr.indeed.com/...`, un `https://www.pmejob.fr/emploi/y`) ; scrape de pmejob → `rawHtml` avec un
   JSON-LD JobPosting (titre identique, `hiringOrganization.name = "Bras Droit des Dirigeants"`) →
   url pmejob, `methode == "recherche"` ; l'url indeed n'est jamais lue.
3. `test_recherche_autre_offre_refusee` : JSON-LD d'une autre offre (titre « Comptable », autre entreprise) → `None`.
4. `test_expiree` : page finale contenant « Cette offre n'est plus disponible » → `expiree is True`.
5. `test_sans_cle` : `api_key=""` → `None`, aucun appel.
6. `test_executor_utilise_origine` : sur le modèle de `tests/test_jooble_sans_navigateur.py` (offre APPROVED, Jooble,
   `find_direct_form` → `None`, `fill_and_wait` remplacé), `origine.trouver` remplacé par une fonction renvoyant
   `{"url": "https://www.pmejob.fr/emploi/x", "methode": "redirection", "expiree": False}` → `fill_and_wait`
   appelé avec cette url en premier argument et `apply_url` enregistré en base.
7. `test_route_origine` : `from tests.test_api import _seed`, passer l'offre seedée en url Jooble, `origine.trouver`
   remplacé (monkeypatch) → `POST /offers/{oid}/origine` → 303 vers `?origine=trouvee`, `apply_url` mis à jour ;
   `GET` de la fiche avec `?origine=trouvee` contient « Offre d'origine trouvée ».
`pytest` complet doit passer (dont `tests/test_jooble_sans_navigateur.py`, à ne pas modifier : dans ses tests,
remplacer `origine.trouver` n'est pas fait, donc `trouver` doit renvoyer `None` sans clé Firecrawl — vérifier que
l'environnement de test n'a pas de clé, sinon ces tests doivent quand même passer sans réseau).
