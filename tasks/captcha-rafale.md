# Tâche : file « CAPTCHA en rafale » (validation humaine groupée)

Branche : `neon/captcha-rafale`. Ne touche à AUCUN autre fichier que ceux listés ici :
`app/agents/executor.py`, `app/agents/answerer.py`, `app/agents/autopilot.py`, `app/api/main.py`,
`app/api/templates/dashboard.html`, `tests/test_captcha_rafale.py` (nouveau).

## Principe (à respecter absolument)
JobHunter ne résout, ne contourne et n'automatise JAMAIS un CAPTCHA. C'est toujours l'utilisateur qui le coche.
On supprime seulement l'attente autour : les réponses du Répondeur sont préparées à l'avance, et les formulaires
s'enchaînent dans une seule session lancée par l'utilisateur. Le mode « captcha seulement » existant
(`captcha_only` / `CAPTCHA_SOLVED_JS` dans `executor.py`) reste tel quel : envoi dès que l'humain a validé le
CAPTCHA, seulement si tout est rempli et que rien n'est « à relire ».

## Aujourd'hui
- Pilote auto (`autopilot.send_by_form` → `fill_and_wait(mode="auto")`) : si la page a un CAPTCHA,
  `fill_and_wait` saute le Répondeur (ligne ~811 : `not (mode == "auto" and page.evaluate(CAPTCHA_JS))`) et
  `_auto_decision` renvoie "blocked". `send_one` met `a.send_log = "Non envoyée : …"` et l'offre reste APPROVED.
- Pour finir, l'utilisateur ouvre chaque fiche, clique « Remplir le formulaire pour moi » (`launch_fill` dans
  `main.py` → sous-processus `python -m app.agents.executor --offer-id N`) et attend 1 à 2 min le Répondeur.

## 1. Marquer les offres bloquées par un CAPTCHA (`executor.py`, `autopilot.py`)
- `FillReport` : nouveau champ `captcha_bloque: bool = False` (commentaire : pilote auto arrêté par un CAPTCHA,
  tout le reste prêt → file « CAPTCHA en rafale »), ajouté à `as_dict()`.
- `_auto_decision` : quand `page.evaluate(CAPTCHA_JS)` est vrai, mettre `report.captcha_bloque = True` (en plus du
  `report.blocked.append(...)` existant).
- `fill_and_wait` : le Répondeur tourne aussi en mode auto quand la page a un CAPTCHA (on pré-calcule ses
  réponses pour la session humaine). Remplacer la condition par `if answerer is not None:` et mettre à jour le
  commentaire (« Pilote auto + CAPTCHA : on prépare quand même les réponses, réutilisées par la file CAPTCHA »).
  Rien d'autre ne change dans le mode auto (le bandeau WAIT_MSG reste réservé aux modes non auto).
- `autopilot.send_one`, branche finale `else` : si `report.get("captcha_bloque")`, garder `a.auto_send_at = None`
  et `a.send_log = "Non envoyée : " + …` comme aujourd'hui, mais notifier à la place du message « ✋ » :
  `f"🧩 En file CAPTCHA : {label}\nTout est prêt, il ne manque que le CAPTCHA. Valide-les toutes d'un coup : "
   f"tableau de bord → « Valider mes CAPTCHA ».\n{offer_link(offer.id)}"`.

## 2. Réutiliser les réponses préparées (`answerer.py`, `executor.py`)
- `Answerer.__init__` : nouveau paramètre nommé `precomputed: Optional[list[dict]] = None` (les `questions`
  d'un `fill_report` précédent : dicts de `Question.as_dict()`), gardé dans `self.precomputed = precomputed or []`.
- Nouvelle méthode `_from_precomputed(self, q: Question) -> bool`, appelée dans `run()` APRÈS `_from_memory` et
  `profile_rule` (donc : `if q.value or pre_classify(q) or self._from_memory(q) or profile_rule(...) or
  self._from_precomputed(q): continue`). Elle cherche une entrée `e` avec `_same(e.get("label") or "", q.label)`,
  `e.get("kind") == q.kind` et `e.get("proposed")` non vide. Pour un type à choix (`CHOICE_KINDS`), chaque partie
  (séparateur `|`) doit correspondre à une option de `q.options` via `_same` (sinon : entrée ignorée), et on recopie
  la casse exacte des options (même logique que `_from_memory`). Si trouvée : `q.categorie = e.get("categorie")`,
  `q.proposed = <réponse>`, `q.source = e.get("source")`, `q.confiance = e.get("confiance")`,
  `q.a_valider = bool(e.get("a_valider"))`, `q.why = "réponse préparée par le pilote automatique"` ; renvoie True.
  Comme la source et la confiance d'origine sont gardées, une réponse incertaine reste « à relire »
  (`_update_report` inchangé), donc le mode « captcha seulement » ne l'enverra pas sans l'utilisateur.
- `executor.make_answerer(offer, profile, mode)` : si `(offer.application.fill_report or {}).get("captcha_bloque")`,
  passer `precomputed=(offer.application.fill_report or {}).get("questions") or []` à `ans.Answerer(...)`.
  `offer.application` peut être None : dans ce cas, pas de `precomputed`.

## 3. Rester dans la file tant que ce n'est pas envoyé (`executor.run_for_offer`)
- Lire, dans le premier `with session_scope()`, `was_captcha = bool((app.fill_report or {}).get("captcha_bloque"))`.
- Dans `on_ready`, avant d'enregistrer `a.fill_report = report.as_dict()` : `report.captcha_bloque = report.captcha_bloque or was_captcha`.
- Après l'envoi (issue "submitted"), le passage en APPLIED la sort de la file : rien à faire de plus.
- Nouveau paramètre `timeout_s: int = 30 * 60` de `run_for_offer`, transmis à `fill_and_wait(..., timeout_s=timeout_s)`.

## 4. La file et la session en rafale (`executor.py`)
- `captcha_queue(db) -> list[int]` (fonction de module, `db` = Session SQLAlchemy) : ids des offres au statut
  APPROVED, avec une candidature dont `applied_at` est vide et `fill_report.get("captcha_bloque")` vrai, triées
  par score décroissant (`offer.score.total`, 0 si pas de score) puis id croissant. Filtrage du JSON en Python.
- `run_captcha_batch(timeout_s: int = 10 * 60) -> dict` : lit la file (`session_scope`), puis pour chaque id appelle
  `run_for_offer(oid, "dashboard", timeout_s=timeout_s)` dans un try/except (une erreur → issue "error", log,
  on passe à la suivante ; `SystemExit` de `run_for_offer` aussi). Compte les issues. À la fin, notification
  `f"🧩 Session CAPTCHA terminée : {envoyees} envoyée(s), {restantes} laissée(s) dans la file.\n{get_settings().dashboard_url}"`
  (`envoyees` = issues "submitted", `restantes` = toutes les autres ; `notify` importé depuis `app.notify`). Renvoie le compteur
  `{"submitted": n, ...}`. File vide → notification `"🧩 Aucune candidature en attente de CAPTCHA."` et `{}`.
- `main()` : ajouter `--captcha-batch` au groupe mutuellement exclusif (`action="store_true"`,
  help « valide à la suite toutes les candidatures arrêtées par un CAPTCHA »), qui appelle `run_captcha_batch()`.
- Passer à l'offre suivante : l'utilisateur ferme la fenêtre Chromium (issue "cancelled", déjà géré) ; sans
  action, l'offre attend `timeout_s` (10 min) puis la session continue.

## 5. Tableau de bord (`main.py`, `dashboard.html`)
- `main.py`, à côté de `launch_fill` :
  - `CAPTCHA_KEY = "captcha"` (clé dans `_FILL_PROCS`, qui accepte déjà n'importe quelle clé ; `filling_other`
    empêche ainsi d'ouvrir une fiche pendant la session, et inversement).
  - Factoriser le lancement du sous-processus de `launch_fill` dans `_launch_agent4(key, args: list[str]) -> None`
    (même exe, même journal `agent4.log`, mêmes options) ; `launch_fill` l'appelle avec
    `["--offer-id", str(offer_id)]`. Comportement de `launch_fill` inchangé.
  - `launch_captcha_batch() -> bool` : False si `filling(CAPTCHA_KEY)` ou si un remplissage est déjà ouvert
    (`any(filling(k) for k in list(_FILL_PROCS))`) ; sinon `_launch_agent4(CAPTCHA_KEY, ["--captcha-batch"])`, True.
  - `stop_captcha_batch() -> bool` : si `filling(CAPTCHA_KEY)`, `terminate()` le processus et renvoie True.
  - `POST /captcha/rafale` → `launch_captcha_batch()` puis `RedirectResponse("/", 303)`.
  - `POST /captcha/rafale/arreter` → `stop_captcha_batch()` puis `RedirectResponse("/", 303)`.
  - `dashboard()` : ajouter au contexte `captcha_n` (= `len(executor.captcha_queue(s))`, dans un try/except qui
    donne 0) et `captcha_en_cours` (= `filling(CAPTCHA_KEY)`).
- `dashboard.html`, juste après le bloc `{% if exemple_en_attente %}…{% endif %}`, même style `callout` :
  - si `captcha_en_cours` : icône, texte « **Session CAPTCHA en cours.** Une fenêtre Chromium s'ouvre pour chaque
    candidature, déjà remplie : coche le CAPTCHA et l'envoi part tout seul. Ferme la fenêtre pour passer à la
    suivante. » + formulaire POST `/captcha/rafale/arreter`, bouton « Arrêter la session ».
  - sinon si `captcha_n` : « **{{ captcha_n }} candidature(s) n'attendent qu'un CAPTCHA.** Tout est déjà rempli :
    tu coches, ça part, puis la suivante s'ouvre. » + formulaire POST `/captcha/rafale`, bouton primaire
    « Valider mes CAPTCHA ».

## Tests `tests/test_captcha_rafale.py`
Utilise les fixtures de `tests/conftest.py` (`session`, `offer`, `tmp_path`) et la fixture existante
`tests/fixtures/captcha_form.html`. Aucun réseau, aucun vrai LLM, Chromium headless avec `pytest.skip` si absent
(modèle : `tests/test_captcha_seulement.py`).
1. `fill_and_wait(<fixture>, data, mode="auto", headless=True, user_data_dir=tmp_path/"p", screenshot_dir=tmp_path,
   answerer=<faux répondeur qui note l'appel de run(page, report)>)` → issue "blocked", `report.captcha_bloque`
   vrai, et le faux répondeur a bien été appelé.
2. `FillReport().as_dict()["captcha_bloque"] is False`.
3. `_from_precomputed` : entrée texte reprise (proposed, source, confiance gardés, `why` = « réponse préparée… ») ;
   type `radio` avec option en casse différente → casse de l'option recopiée ; option absente → False ;
   `kind` différent → False ; `proposed` vide → False. Construire l'`Answerer` avec un faux contexte minimal
   (voir comment `tests/test_answerer.py` le fait) et `memory` sur un fichier de `tmp_path`.
4. `captcha_queue(session)` : 3 offres APPROVED avec candidature (`captcha_bloque` vrai score 80, vrai score 90,
   faux) + 1 APPLIED avec `captcha_bloque` vrai → `[id_90, id_80]`.
5. `run_captcha_batch` avec `run_for_offer` remplacé (monkeypatch) par une fonction qui renvoie "submitted",
   puis "cancelled", puis lève une exception ; `captcha_queue` et `session_scope` remplacés pour renvoyer 3 ids ;
   `notify` remplacé → compteur `{"submitted": 1, "cancelled": 1, "error": 1}`, une seule notification de fin.
6. API (`TestClient(app)` sans `with`) : `launch_captcha_batch` et `stop_captcha_batch` remplacés →
   `POST /captcha/rafale` → 303 vers `/` et lanceur appelé ; idem pour `/captcha/rafale/arreter`.
7. `main.launch_fill` construit toujours la commande `--offer-id N` (remplacer `subprocess.Popen` par un faux qui
   note ses arguments ; `filling`/`filling_other` à False).

## Critères de réussite
- `.venv/Scripts/python -m pytest -q` passe en entier.
- Seuls les 6 fichiers listés sont modifiés ou créés.
