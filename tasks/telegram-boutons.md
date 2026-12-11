# Telegram : boutons sous les notifications (annuler, valider, ignorer, postuler dans Chrome)

## Pourquoi
Les notifications Telegram ne contiennent que du texte et un lien `localhost` qui ne s'ouvre pas sur le téléphone.
On ajoute des boutons Telegram (inline keyboard) qui agissent sur JobHunter tant qu'il tourne sur le PC.
Discord et l'email ne changent pas.

## Fichiers à toucher (et aucun autre)
- `app/telegram_bot.py` (nouveau)
- `app/notify.py`
- `app/worker/runtime.py`
- `tests/test_telegram_bot.py` (nouveau)

## Comportement attendu

### 1. `app/telegram_bot.py` (nouveau)
Docstring de module en français : ce que font les boutons, l'écoute par `getUpdates` (pas de serveur public ni de
webhook), la sécurité (seule la conversation enregistrée dans `TELEGRAM_CHAT_ID` est écoutée), et le fait que les
boutons n'agissent que si JobHunter tourne sur le PC.

**Données des boutons** : `callback_data = f"jh:{action}:{offer_id}"` (actions : `annuler`, `valider`, `ok`, `non`,
`ignorer`, `chrome`, `postule`).

**`boutons(text: str, offer_id: Optional[int]) -> Optional[list[list[dict]]]`** : clavier selon l'icône du début du
message (`text.lstrip()`), `None` s'il n'y a ni offre ni bouton. Ne lève JAMAIS (toute exception -> `None`, log debug).
L'offre est lue dans une session à part (`app.db.session_scope`), uniquement ses champs stables (`url`, `apply_url`,
`source`, `application.channel`) : l'état réel est revérifié au moment de l'appui.
- `🤖` (envoi automatique programmé) : `[Annuler l'envoi]`
- `📝`, `🔎`, `🔁` (brouillon prêt / à relire) : `[Valider et envoyer] [Ignorer]`
- `🖐`, `✋` (à envoyer toi-même) : `[J'ai postulé]`
- `🎯` (offre qualifiée) : `[Ignorer]`
- **« Postuler dans Chrome »** (action `chrome`), ajouté sur la première ligne pour `📝 🔎 🔁 🖐 ✋ 🎯` quand c'est utile :
  l'offre a une adresse `apply_url` ou `url` en `http(s)`, `source != "spontanee"` et `application.channel != "email"`
  (une candidature par email ne passe pas par un site).
- Deuxième ligne, pour toute notification liée à une offre : bouton lien `{"text": "Voir l'annonce", "url": …}` vers
  `apply_url` ou `url`, seulement en `https://` ou `http://` et jamais vers `localhost` / `127.0.0.1` (Telegram les refuse).
- Les autres icônes : seulement la ligne « Voir l'annonce » si elle existe, sinon `None`.

**`ouvrir_dans_chrome(url: str, dossier_pdf: Optional[str]) -> None`** : ouvre `url` dans Google Chrome du PC
(`%ProgramFiles%`, `%ProgramFiles(x86)%`, `%LOCALAPPDATA%` → `Google\Chrome\Application\chrome.exe`, via
`subprocess.Popen([chrome, url])`), sinon `webbrowser.open(url, new=2)`. Si `dossier_pdf` est un fichier existant :
`subprocess.Popen(["explorer", "/select,", chemin])` pour montrer le CV dans l'Explorateur. Rien d'autre (pas de
remplissage automatique).

**`traiter(update: dict) -> None`** : un `callback_query`.
- Refus si `callback_query.message.chat.id` ou `callback_query.from.id` diffère de `TELEGRAM_CHAT_ID` (comparés en
  chaîne) : `answerCallbackQuery` « Non autorisé », rien d'autre. Données hors format `jh:<action>:<id>` : ignorées.
- Chaque action dans son propre `session_scope()` (commit à la fin), avec les mêmes règles que les routes de
  `app/api/main.py` :
  - `annuler` : si `application` et `auto_send_at` et statut ≠ APPLIED : `auto_send_at = None`,
    `send_log = "Envoi automatique annulé depuis Telegram"` → « Envoi annulé ». Sinon « Plus rien de programmé ».
  - `valider` : si statut DRAFT_READY et `application` : **ne rien envoyer**, remplacer le clavier
    (`editMessageReplyMarkup`) par `[Oui, envoyer maintenant (ok)] [Non (non)]`. Sinon « Plus à valider ».
  - `ok` : même vérification, puis `app.api.main.approuver(session, offre)` (import local) → « Envoi lancé ».
  - `non` : remettre le clavier d'origine, `boutons(message.text, id)`.
  - `ignorer` : si statut pas dans APPLIED, INTERVIEW, EMPLOYER_REJECTED, REJECTED : `set_status(REJECTED,
    "ignorée depuis Telegram", force=True)` → « Ignorée ». Sinon « Déjà traitée ».
  - `chrome` : `ouvrir_dans_chrome(apply_url or url, application.cv_pdf_path if application else None)` →
    « Ouvert dans Chrome sur ton PC ». Pas d'adresse : « Pas de page de candidature ».
  - `postule` : si `application` et statut ≠ APPLIED : `applied_at = maintenant (UTC)`, `auto_send_at = None`,
    `set_status(APPLIED, "marquée envoyée depuis Telegram")` → « Marquée envoyée ». Sinon « Déjà marquée envoyée ».
  - Offre introuvable : « Offre introuvable ».
- Toujours `answerCallbackQuery` avec le texte du résultat (court). Pour une action terminée (tout sauf `valider` et
  `non`) : `editMessageText` = texte d'origine + `"\n\n→ " + résultat`, sans clavier.
- Toute exception dans une action : log `exception` (sans jeton), réponse « Erreur, réessaie depuis le tableau de bord ».

**Écoute** : `demarrer(stop: threading.Event) -> Optional[threading.Thread]` lance un thread démon `"telegram"` :
boucle tant que `not stop.is_set()` :
- lit `get_settings()` ; si pas de jeton ou pas de `TELEGRAM_CHAT_ID` : `stop.wait(30)` et recommence ;
- `GET {TELEGRAM_API}/bot{token}/getUpdates` avec `offset`, `timeout=25`,
  `allowed_updates=["callback_query","message"]` (JSON encodé), timeout httpx 35 s ;
- pour chaque update : `offset = update_id + 1` ; `callback_query` → `traiter` ; `message` venant d'un chat
  `private` → mémoriser `notify._DERNIER_CHAT[token] = (str(chat.id), prénom ou @username)` ;
- erreurs : `log.warning` une fois par type d'erreur, sans le jeton (`notify.sans_secrets`), puis `stop.wait(30)`
  (409 : `stop.wait(60)`).
Appels Telegram via de petites fonctions `_api(token, methode, payload)` (POST JSON, timeout 10) faciles à remplacer
dans les tests.

### 2. `app/notify.py`
- `envoyer_telegram(token, chat_id, text, boutons=None)` : si `boutons`, ajoute
  `"reply_markup": {"inline_keyboard": boutons}`. Si Telegram répond 400 **avec** boutons, renvoyer une fois le même
  message sans `reply_markup` (un bouton refusé ne doit jamais faire perdre la notification).
- `envoyer(canal, text, s=None, boutons=None)` : `boutons` transmis seulement à Telegram.
- `notify()` : pour le canal telegram, `boutons = telegram_bot.boutons(text, offer_id or notifications.offre_citee(text))`.
  Une erreur à cette étape n'empêche pas l'envoi (boutons = None).
- `detecter_chat_id` : si `getUpdates` ne renvoie aucune conversation privée mais que `_DERNIER_CHAT` contient ce
  jeton, renvoyer cette valeur (l'écoute a déjà consommé les messages).
- Le bouton « Envoyer un test » des Réglages reste sans boutons.

### 3. `app/worker/runtime.py`
Dans `start()`, seulement si `schedule` est vrai (donc jamais quand `JOBHUNTER_RUNTIME=off`, cas des tests) :
`telegram_bot.demarrer(_stop)` dans un `try/except` qui logue sans bloquer le démarrage.

## Tests (`tests/test_telegram_bot.py`, sans réseau)
Faux `_api` et faux `httpx.post`/`httpx.get` ; offres créées avec la fixture `session` de `tests/conftest.py`
(s'inspirer de `tests/test_autopilot.py` pour créer offre + candidature).
- `boutons` : `🤖` → annuler ; `📝` sur une offre formulaire avec URL → valider, ignorer, chrome + ligne « Voir l'annonce » ;
  `📝` sur une offre `channel="email"` → pas de chrome ; spontanée → pas de chrome ; URL `localhost` → pas de bouton lien ;
  offre inexistante ou icône inconnue sans offre → `None` ; ne lève jamais.
- `traiter` : chat différent → « Non autorisé », offre inchangée ; `annuler` vide `auto_send_at` ; `valider` ne change
  pas le statut et envoie `editMessageReplyMarkup` avec `jh:ok:` ; `ok` appelle `approuver` (remplacé par un faux) ;
  `ignorer` passe en REJECTED ; `chrome` appelle `ouvrir_dans_chrome` (remplacé) avec l'URL et le CV ; `postule` passe
  en APPLIED avec `applied_at`.
- `envoyer_telegram` : `reply_markup` présent avec boutons ; réponse 400 → second envoi sans `reply_markup`.
- `notify()` avec Telegram branché : le POST Telegram contient le clavier ; le POST Discord n'en contient pas.
- `detecter_chat_id` retombe sur `_DERNIER_CHAT`.
- Tous les tests existants passent (`pytest`).
