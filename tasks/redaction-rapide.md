# Rédaction plus rapide : modèle rapide d'abord, modèle fort si refus, secours chez un autre fournisseur, 8 tâches

## But
`mistral-large` met 2 à 3 min par candidature et dépasse souvent 90 s ; `mistral-medium` met 8 à 35 s.
On rédige avec le modèle rapide, on ne passe au modèle fort que si ses essais sont tous refusés, et si le
fournisseur ne répond plus on bascule chez un autre (Gemini).

## Fichiers à toucher (aucun autre)
`app/config.py`, `app/llm.py`, `app/agents/writer.py`, `app/api/main.py`, `app/pdf/render.py`, `app/reglages.py`,
`app/api/templates/reglages.html`, `.env.example`, `tests/test_llm_secours.py` (nouveau).
Ne touche ni à `.env` ni à `config/`.

## 1. `app/config.py` (classe Settings, partie LLM)
- `llm_model_writer_fort: str = ""`  # si toutes les réponses du modèle de rédaction sont refusées ; vide = aucun
- `taches_paralleles: int = 8`       # tâches de fond en même temps (notation, rédaction)
- Commentaire de `llm_fallback_model` : accepte « modele » (même fournisseur) ou « fournisseur:modele » (ex. gemini:gemini-3.8-flash).

## 2. `app/llm.py`
### Secours chez un autre fournisseur
- Fonction `cle_presente(provider: str, s: Settings) -> bool` : extraite de `configured()` (même table de clés),
  et `configured()` l'utilise. Fournisseur inconnu → False. « ollama » → True.
- Méthode `_secours(self) -> Optional[tuple[str, str]]` : lit `self.s.llm_fallback_model` (strip). Vide → None.
  Si le texte avant le premier « : » (minuscules) est un fournisseur connu (mistral, gemini, openai, anthropic,
  ollama) → (ce fournisseur, le reste) ; sinon → (self.provider, texte entier) — un modèle Ollama comme
  « llama3:8b » contient « : » sans être un fournisseur.
  Renvoie None si c'est déjà (self.provider, self.model), si le modèle est vide, ou si le fournisseur est différent
  de self.provider et que sa clé est absente.
- `_call_with_backoff` : mêmes conditions de bascule qu'aujourd'hui (HTTP passager ou « injoignable »), mais avec
  `_secours()` ; met à jour `self.provider` ET `self.model`, et journalise
  `"%s ne répond plus, bascule sur le secours %s:%s"`.
- `_call_retrying` : le nombre d'essais sur `httpx.TransportError` devient 2 au total si `self._secours()` n'est pas
  None (chaque délai dépassé coûte 90 s), et reste 4 sinon. Les erreurs HTTP passagères gardent 4 essais.

### Modèle fort si toutes les réponses sont refusées
- `LLMClient.__init__(..., fort: Optional[str] = None)` (dernier paramètre, nommé) → `self.fort = (fort or "").strip()`
  et `self._fort_utilise = False`.
- Renomme la boucle actuelle de `complete_json` en `_completer(...)` (mêmes paramètres, même comportement).
  `complete_json` appelle `_completer` ; sur `LLMInvalidOutput`, si `self.fort` est rempli et différent de
  `self.model`, et que le fournisseur n'a pas changé depuis la création (`self._provider_initial`) :
  journalise `"%s refusé après %d essais, nouvel essai avec %s"` (warning), met temporairement `self.model = self.fort`,
  relance `_completer` avec la demande d'origine (pas l'historique des refus), puis remet le modèle précédent dans un
  `finally` — sauf si une bascule de secours a changé le fournisseur pendant cet essai : dans ce cas garde la bascule.
  En cas de succès `self._fort_utilise = True`. Si le modèle fort est refusé aussi, son `LLMInvalidOutput` remonte.
- `label` : `"fournisseur:modele"`, suivi de `" + " + self.fort` si `_fort_utilise`.

## 3. `app/agents/writer.py`
Dans `WriterAgent.__init__`, le client créé par défaut (et lui seul) devient
`LLMClient(model=s.llm_model_writer, fort=s.llm_model_writer_fort)`.

## 4. `app/api/main.py`
`runtime.start(workers=max(1, min(16, get_settings().taches_paralleles)))` (import de get_settings si besoin).

## 5. `app/pdf/render.py`
`_RENDUS = threading.Semaphore(3)` au niveau du module ; `_write_pdf` fait son rendu Chromium dans `with _RENDUS:`
(8 navigateurs ouverts en même temps chargeraient trop le PC).

## 6. Réglages
- `app/reglages.py` ENV_FIELDS :
  - `LLM_MODEL_WRITER` : aide « Il écrit les CV et lettres. Un modèle rapide suffit si un modèle fort prend le relais. »
  - ajoute juste après `("LLM_MODEL_WRITER_FORT", "Modèle de rédaction fort", "text", "Prend le relais si toutes les réponses du modèle de rédaction sont refusées. Vide = aucun.")`
  - `LLM_FALLBACK_MODEL` : aide « Utilisé si le modèle principal ne répond plus. Chez un autre fournisseur : gemini:gemini-3.8-flash. Vide = aucun. »
- `app/api/templates/reglages.html` : `'LLM_MODEL_WRITER_FORT'` dans la liste du groupe « Intelligence artificielle », après `'LLM_MODEL_WRITER'`.
- `.env.example` : `LLM_MODEL_WRITER=mistral-medium-latest`, puis `LLM_MODEL_WRITER_FORT=mistral-large-latest`,
  `LLM_FALLBACK_MODEL=` et `TACHES_PARALLELES=8`, avec un commentaire court en français pour chacun.

## Tests (`tests/test_llm_secours.py`, aucun appel réseau, `time.sleep` neutralisé)
Utilise `get_settings().model_copy(update={...})` pour les réglages et remplace `_call` ou la méthode du fournisseur.
1. Secours « gemini:g » avec clé Gemini : après `httpx.ReadTimeout` chez mistral, 2 appels mistral puis l'appel part chez
   gemini avec le modèle « g » ; `label == "gemini:g"`.
2. Même secours sans clé Gemini : pas de bascule, 4 appels, `LLMError`.
3. Secours « petit » (sans fournisseur) : bascule chez le même fournisseur. Et `_secours()` pour « llama3:8b » avec
   provider ollama → ("ollama", "llama3:8b").
4. Modèle fort : le modèle rapide rend 3 réponses refusées, le fort une bonne → résultat correct, le premier appel du
   fort ne contient qu'un message (la demande d'origine), `label` contient les deux modèles, et `model` est revenu au rapide.
5. Sans modèle fort : `LLMInvalidOutput` après 3 essais, comme avant.
6. Modèle fort refusé aussi : `LLMInvalidOutput`, `model` revenu au rapide.
7. La page Réglages → Connexions contient un champ `LLM_MODEL_WRITER_FORT` (regarde comment les tests existants appellent la page).
8. `main` démarre avec le nombre de tâches réglé — seulement si c'est simple à tester ; sinon ne le teste pas.
