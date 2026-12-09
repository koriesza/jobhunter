# Profils LinkedIn des pistes de contact : Monid gratuit d'abord, Firecrawl en secours

## Pourquoi
`contacts.linkedin_profiles` paie une recherche Firecrawl (`site:linkedin.com/in …`) par offre. Monid offre gratuitement :
- `sft /free/linkedin/search` : profils LinkedIn par entreprise/poste, données structurées (5 appels/jour par espace).
  Body JSON : `{"company": str, "title"?: str, "location"?: str, "keywords"?: str}` (au moins un champ).
  Sortie : `{"people": [{"name", "headline", "title", "company", "location", "linkedinUrl"}]}` (10 max ;
  `linkedinUrl` peut être null). **Aucun résultat = réponse fournisseur 404**, ce que `MonidClient.run` transforme en
  `MonidError` : à traiter comme « rien trouvé ».
- `tinyfish /free/search` (500/heure) : recherche web ; queryParams `query`, `include_domains`, `location`, `language`,
  `purpose`. Sortie : `{"results": [{"url", "title", "snippet", "site_name"}]}`.

## Fichiers
- `app/agents/contacts.py`
- `app/api/templates/reglages.html` (texte de l'interrupteur `contacts_linkedin`, ligne ~256)
- `app/api/templates/wiki.html` (lignes ~175 et ~347 : mentions « Firecrawl »)
- `tests/test_contacts.py`

## Comportement attendu (app/agents/contacts.py)
1. Nouvelle classe `LinkedinFinder` (un objet par passage) :
   ```python
   class LinkedinFinder:
       def __init__(self, monid_key=None, firecrawl_key=None, client=None, sleep=time.sleep): ...
       def available(self) -> bool   # au moins une des deux clés non vide
       def profiles(self, offer, limit=3) -> list[dict]
   ```
   Clés par défaut : `get_settings().monid_api_key` / `get_settings().firecrawl_api_key` (strip). `client` (httpx) est
   passé à `monid.MonidClient(key, client=client, sleep=sleep)` et à `linkedin_profiles` (Firecrawl).
   Attribut `self.skip: set[str]` : étapes coupées pour le reste du passage.
2. `profiles(offer)` essaie dans l'ordre, et s'arrête à la première étape qui renvoie au moins un profil :
   a. **`sft`** (si clé Monid et `"sft"` pas dans skip) : `run("sft", "/free/linkedin/search", body={"company": offer.company.strip()})`.
      Pour chaque personne : `url = linkedinUrl` ; ignorer si absent ou ne correspond pas à `linkedin\.com/in/[^/?#]+` ;
      `poste = headline or title` ; garder seulement si `_names_company(f"{headline} {company}", offer.company)` ;
      nom non vide et ≤ 5 mots. Type : même règle que `parse_profile` (`RECRUIT_RE` -> "recrutement", sinon un des
      `family_terms(offer.title)` dans le poste -> "équipe", sinon "entreprise"). URL nettoyée comme dans `parse_profile`.
      Factoriser le calcul du type et le nettoyage d'URL dans une petite fonction partagée avec `parse_profile`.
   b. **`tinyfish`** (si clé Monid et pas dans skip) : `run("tinyfish", "/free/search", query={"query": f'"{company}" ({roles})',
      "include_domains": "linkedin.com", "location": "FR", "language": "fr", "purpose": "Trouver les recruteurs et l'équipe d'un poste"})`
      où `roles` est la même liste que dans `linkedin_profiles` ; chaque résultat passe par `parse_profile(url, title, company, terms)`.
   c. **`firecrawl`** (si clé Firecrawl) : `linkedin_profiles(offer, firecrawl_key, client)` actuel, inchangé.
   Erreurs : `monid.MonidStop` -> ajouter "sft" et "tinyfish" à skip ; `monid.MonidRateLimit` -> ajouter l'étape à
   skip ; toute autre exception (dont 404 « aucun profil ») -> log info, étape suivante. Jamais d'exception levée.
   Résultat : dédoublonné par URL, trié recrutement > équipe > entreprise, `[:limit]`. Log info de l'étape qui a servi.
3. `search_offer(..., finder: Optional[LinkedinFinder] = None)` : `finder = finder or LinkedinFinder(client=client)` ;
   condition `c.get("linkedin_auto") and finder.available() and not is_unknown_company(offer.company)` ;
   `pistes["linkedin"] = finder.profiles(offer)`. Supprimer l'usage direct de la clé Firecrawl ici.
4. `run_contacts` crée **un seul** `LinkedinFinder(client=client)` et le passe à chaque `search_offer` (le quota sft de
   5/jour et les coupures valent pour tout le passage).
5. Docstring du module (point 3) : « en option (`contacts.linkedin_auto`), 1 à 3 profils publics : Monid gratuit
   (recherche LinkedIn puis recherche web), Firecrawl en secours (2 crédits) ».
6. Pas de changement à `linkedin_links`, aux emails, ni à la purge.

## Textes de l'interface
- reglages.html, interrupteur `contacts_linkedin` : « Recherche gratuite via Monid (clé Monid), Firecrawl en secours
  (2 crédits par offre). Profils effacés 30 jours après l'abandon de l'offre. » ; le suffixe « Clé … absente » ne
  s'affiche que si **ni** `has_monid` **ni** `has_firecrawl` (les deux variables existent déjà dans le contexte).
- wiki.html : remplacer « trouvés par Firecrawl (2 crédits par offre) » par « trouvés via Monid (gratuit), Firecrawl
  en secours » et « profils LinkedIn via Firecrawl » par « profils LinkedIn via Monid ou Firecrawl ».

## Tests (tests/test_contacts.py) — aucun réseau, httpx.MockTransport
Réutiliser le principe de `FakeMonid` de tests/test_monid.py (POST `/v1/run` avec `{"provider","endpoint","input"}`,
réponse `{"runId","status":"COMPLETED","output":...}`, en-têtes `Authorization: Bearer <clé>` et `X-Monid-Client`).
- sft renvoie 3 personnes (un recruteur de Kerlab, un « Head of Marketing » de Kerlab, une personne d'une autre
  entreprise, une sans linkedinUrl) -> 2 profils, recruteur en premier, aucun appel tinyfish ni Firecrawl.
- sft en 404 fournisseur (`providerResponse: {"httpStatus": 404}`) -> tinyfish appelé avec `include_domains=linkedin.com`,
  résultat parsé par `parse_profile`.
- sft en HTTP 429 sur la 1re offre -> sur la 2e offre du même finder, plus d'appel sft.
- Monid ne donne rien et clé Firecrawl présente -> appel Firecrawl (`/v2/search`) ; sans clé Firecrawl -> `[]`.
- Aucune clé -> `available()` False, `search_offer` ne cherche pas de profils.
- Les tests existants de test_contacts.py doivent passer (adapter seulement s'ils dépendaient de la clé Firecrawl
  dans `search_offer`). `pytest` complet doit passer.
