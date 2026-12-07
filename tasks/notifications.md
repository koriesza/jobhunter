# Lot 4 — notifications : Discord + Telegram + email, tous les canaux branchés

Fichiers à toucher, et seulement eux :
- `app/notify.py`
- `app/api/reglages_web.py`, `app/api/templates/reglages.html`
- `app/api/bienvenue.py`, `app/api/templates/bienvenue.html`
- `app/reglages.py` (seulement le libellé de NOTIFY_BY_EMAIL dans `ENV_FIELDS`)
- `tests/test_notifications_canaux.py` (nouveau)

## Constat (vérifié)
- `notify()` (app/notify.py) envoie Discord puis Telegram dans le MÊME `try` : si Discord échoue, Telegram n'est pas tenté.
- L'email n'est envoyé que si NI Discord NI Telegram ne sont configurés.
- `reglages_web._test_notif` : un seul bouton « Envoyer une notification de test » pour tous les canaux.
- Telegram demande aujourd'hui de saisir à la main TELEGRAM_CHAT_ID (champ générique de Réglages → Connexions).
- Le compte rendu quotidien (`app/agents/recap.py`) n'est PAS concerné : ne le modifie pas.

## 1. app/notify.py : un canal = une fonction, chacun indépendant

```python
TELEGRAM_API = "https://api.telegram.org"
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")

class CanalError(Exception): ...           # message lisible, sans jamais le jeton ni l'URL du webhook

def envoyer_discord(url: str, text: str) -> None          # POST {"content": text[:1900]}, timeout 10, raise_for_status
def envoyer_telegram(token: str, chat_id: str, text: str) -> None
    # POST {TELEGRAM_API}/bot{token}/sendMessage {"chat_id", "text": text[:4000], "disable_web_page_preview": True}
def envoyer_email(text: str) -> None                       # build_message(s.mail_address, f"[JobHunter] {première ligne}", …)
def canaux_branches(s=None) -> list[str]
    # dans cet ordre : "discord" si discord_webhook_url ; "telegram" si telegram_bot_token ET telegram_chat_id ;
    # "email" si notify_by_email ET mailbox.configured(s)
def envoyer(canal: str, text: str, s=None) -> None         # aiguillage vers la bonne fonction ; CanalError si canal non branché
def detecter_chat_id(token: str) -> tuple[str, str]
    # GET {TELEGRAM_API}/bot{token}/getUpdates (timeout 10). Réponse {"ok": true, "result": [...]}.
    # Parcourt les updates du plus récent au plus ancien ; garde le premier `message` (ou `my_chat_member`) dont
    # chat.type == "private" ; renvoie (str(chat.id), prénom ou @username du chat).
    # Erreurs (CanalError) : jeton au mauvais format (TOKEN_RE) -> « Jeton Telegram invalide : il ressemble à 123456789:AA… » ;
    # HTTP 401/404 -> « Telegram refuse ce jeton : recopie-le depuis @BotFather » ;
    # HTTP 409 (webhook actif) -> « Ce bot a déjà un webhook : utilise un bot créé pour JobHunter » ;
    # aucune conversation privée -> « Aucun message reçu : envoie /start à ton bot dans Telegram, puis clique de nouveau sur Détecter ».
def nom_du_bot(token: str) -> str | None                   # GET getMe -> "@username", None en cas d'erreur
```
Toutes les requêtes passent par `httpx` (module importé comme aujourd'hui, pour que les tests puissent monkeypatcher
`app.notify.httpx.post` / `app.notify.httpx.get`). Un message d'erreur ne contient jamais le jeton ni l'URL du webhook
(remplace-les par « ••• » si `str(e)` les contient).

`notify()` : garde l'enregistrement dans l'historique, l'interrupteur `features.enabled("notifications")` et la bulle Windows ;
puis `for canal in canaux_branches(s): try: envoyer(canal, text, s) except (httpx.HTTPError, CanalError, MailError) as e: log.warning(...)`.
Tous les canaux branchés reçoivent chaque notification ; l'échec de l'un n'empêche pas les autres.
L'email n'est plus réservé au cas « ni Discord ni Telegram ».

## 2. Réglages (Connexions)

`app/reglages.py`, `ENV_FIELDS` : libellé de NOTIFY_BY_EMAIL → « Notifications aussi par email (sur ta boîte mail) ».

`reglages.html`, onglet Connexions : à la place du bouton unique « Envoyer une notification de test », un panneau
`<h2>Notifications</h2>` (garde les champs génériques du groupe « Notifications » tels quels) avec, pour chaque canal,
une ligne : nom du canal, état (`<span class="tag tag-ok">branché</span>` ou « pas branché »), bouton
« Envoyer un test » (`POST /reglages/tester/discord`, `/reglages/tester/telegram`, `/reglages/tester/email`, désactivé
si le canal n'est pas branché). Puis un bloc Telegram :
- pas-à-pas (liste `<ol class="wz-next">` comme dans l'assistant) :
  1. Dans Telegram, ouvre <a href="https://t.me/BotFather">@BotFather</a>, envoie /newbot, choisis un nom puis un identifiant qui finit par « bot ».
  2. BotFather te donne un jeton (123456789:AA…) : colle-le ci-dessous.
  3. Ouvre ton bot (le lien t.me/… donné par BotFather) et envoie-lui /start.
  4. Clique « Détecter » : JobHunter retrouve la conversation tout seul.
- formulaire `POST /reglages/notifications/telegram` : champ `telegram_bot_token` (type password, placeholder
  « Laisse vide pour garder le jeton enregistré » s'il y en a un) et bouton « Détecter ».
- si `telegram_chat_id` est déjà enregistré : « Conversation détectée » + le nom du bot (`nom_du_bot`, seulement si un jeton
  est enregistré ; ne bloque pas la page si l'appel échoue : timeout court, None).

`reglages_web.py` :
- `_context` : `canaux` = liste de dicts `{"id", "nom", "branche"}` pour discord, telegram, email ; `telegram_ok`.
- `POST /reglages/notifications/telegram` : jeton = champ du formulaire, sinon celui enregistré ; s'il manque :
  erreur « Colle d'abord le jeton de ton bot ». `chat_id, nom = detecter_chat_id(jeton)` ; puis `R.update_env({"TELEGRAM_BOT_TOKEN": jeton,
  "TELEGRAM_CHAT_ID": chat_id})` ; flash « Telegram branché : conversation avec {nom}. Clique « Envoyer un test » pour vérifier. »
  `CanalError` → flash d'erreur (section connexions). Le jeton est enregistré même si la détection échoue (l'utilisateur
  n'a plus qu'à envoyer /start puis recliquer).
- `TESTS` : ajoute `discord`, `telegram`, `email` (chacun : `envoyer(canal, "Test JobHunter : si tu lis ceci, les notifications <canal> fonctionnent.")`,
  résultat « Notification de test envoyée sur <Canal>. ») ; garde `notif` (tous les canaux branchés, via `canaux_branches`) pour la compatibilité.

## 3. Assistant, étape « Tes sources d'offres », panneau « 4. Comment être prévenu »

Dans `bienvenue.html`, le panneau contient déjà l'interrupteur email et un `<details>` Discord. Ajoute à côté un
`<details class="more wz-more">` Telegram (`<summary>Sur Telegram {% if telegram_ok %}<span class="tag tag-ok">branché</span>{% endif %}</summary>`)
avec le même pas-à-pas en 4 étapes, le champ `telegram_bot_token` (password) et un bouton
`<button class="btn" type="submit" formaction="/bienvenue/telegram/detecter" formnovalidate>Détecter</button>`.
Sous chaque bloc (Discord, Telegram) et sous l'interrupteur email : un bouton « Envoyer un test »
(`formaction="/bienvenue/tester/discord"`, `.../telegram`, `.../email`, `formnovalidate`).
Change le texte d'aide de l'interrupteur email : « Pratique pour être prévenu sur ton téléphone. S'ajoute à Discord et Telegram s'ils sont branchés. »

`bienvenue.py` :
- `_context` : `telegram_ok` = `bool(s.telegram_bot_token and s.telegram_chat_id)`.
- `POST /bienvenue/telegram/detecter` : enregistre d'abord ce que le formulaire contient déjà (même code que `save_sources`
  pour NOTIFY_BY_EMAIL, DISCORD_WEBHOOK_URL, entreprises_cibles et VIE : factorise-le dans une fonction `_enregistrer_sources(form)`
  utilisée par les trois routes), puis détection comme dans Réglages ; ré-affiche l'étape `sources` avec un flash (done ou stop).
  Ne passe PAS à l'étape suivante.
- `POST /bienvenue/tester/{canal}` (canal ∈ discord, telegram, email ; sinon 404) : `_enregistrer_sources(form)`, puis
  `envoyer(canal, …)` ; ré-affiche l'étape `sources` avec un flash « Notification de test envoyée sur … » ou l'erreur.
- `save_sources` : si un jeton Telegram est collé mais qu'aucun chat_id n'est enregistré, enregistre le jeton et tente la
  détection ; si elle échoue, continue quand même vers l'étape suivante (la détection reste possible dans Réglages).

## Tests (tests/test_notifications_canaux.py)

Sans réseau : monkeypatch de `app.notify.httpx.post` et `app.notify.httpx.get` (faux objets réponse avec `status_code`,
`json()`, `raise_for_status()`), et de l'envoi email (`app.mailer.send`).
1. `notify("x")` avec Discord, Telegram et email branchés → trois envois (Discord, Telegram, email).
2. Discord qui renvoie une erreur HTTP → Telegram et email sont quand même envoyés ; pas d'exception.
3. `canaux_branches` : Telegram sans chat_id n'est pas branché ; email sans `notify_by_email` n'est pas branché.
4. `detecter_chat_id` avec une réponse `getUpdates` factice contenant un message de groupe puis un message privé `/start`
   de « Camille » (id 123456789) → ("123456789", "Camille") ; résultat vide → CanalError « envoie /start » ; HTTP 401 →
   CanalError « refuse ce jeton » ; jeton « abc » → CanalError « invalide » sans appel réseau.
5. Route `POST /reglages/notifications/telegram` avec un jeton valide et `detecter_chat_id` mocké → TELEGRAM_BOT_TOKEN et
   TELEGRAM_CHAT_ID écrits dans le .env de test ; la page ne contient pas le jeton en clair.
6. Route `POST /reglages/tester/telegram` avec envoi mocké → flash « envoyée sur Telegram » ; sans chat_id → message d'erreur.
7. Route `POST /bienvenue/tester/discord` avec envoi mocké → reste sur l'étape sources (200, pas de redirection).
8. Aucun message d'erreur renvoyé à l'écran ne contient le jeton ou l'URL du webhook (cas : `httpx.HTTPError` dont le texte les contient).

Utilise le `.env` de test isolé (voir `tests/conftest.py` et la fixture `first_launch` de `tests/test_bienvenue.py`).
Critère final : `.venv\Scripts\python.exe -m pytest -q` passe en entier (605 tests avant ce lot).
