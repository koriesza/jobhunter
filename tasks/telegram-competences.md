# Telegram : ajouter les compétences manquantes puis renoter / réécrire

## But
Depuis une alerte Telegram sur une offre, l'utilisateur coche les compétences que l'offre demande et que
son profil ne prouve pas encore, puis valide : elles sont ajoutées à son profil et JobHunter refait le
même travail que le bouton de la fiche offre (`POST /offers/{id}/competences`, `app/api/main.py:add_skills`) :
nouvelle analyse si l'offre est notée sans brouillon, CV et lettre réécrits si un brouillon existe.

## Fichiers à toucher
- `app/telegram_bot.py`
- `tests/test_telegram_bot.py`
Ne touche à aucun autre fichier.

## Comportement attendu

### 1. Bouton d'entrée dans `boutons(text, offer_id)`
- Dans la même session de lecture de l'offre, calcule `manquantes = api_main._missing_skills(o)`
  (import paresseux : `from app.api import main as api_main`, dans un try ; en cas d'erreur → liste vide)
  et `envoyee = bool(o.application and o.application.applied_at)`.
- Si le message commence par 📝 🔎 🔁 🎯 🖐 ou ✋, que `manquantes` est non vide et que `not envoyee` :
  ajoute une ligne `[_btn(f"🧩 Compétences manquantes ({n})", "comp", oid)]` (n = len(manquantes)),
  placée APRÈS la ligne d'actions et AVANT la ligne « Voir l'annonce ».
- Rien pour 🤖 ni pour les autres messages.

### 2. Callbacks
- `_CALLBACK_RE` devient : `\Ajh:(annuler|valider|ok|non|ignorer|chrome|postule|comp|sk|skok):([0-9]+)(?::([0-9]+))?\Z`
  (3e groupe optionnel = index, utilisé seulement par `sk`). Un `sk` sans index est ignoré (return).
- Lis `clavier_actuel = (msg.get("reply_markup") or {}).get("inline_keyboard") or []` dans `traiter`.

#### `comp` (ouvrir le sélecteur)
- Relit l'offre ; si introuvable → résultat « Offre introuvable » (chemin habituel editMessageText).
- `manquantes = api_main._missing_skills(o)[:8]`. Si vide → answerCallbackQuery « Plus rien à ajouter » et return.
- Clavier sélecteur : un bouton par compétence, 2 par ligne, texte `"☐ " + terme`, callback `jh:sk:<id>:<i>`
  (i = index dans la liste). Pour une compétence dont `importance == "critique"`, texte `"☐ " + terme + " ⚠"`.
  Dernière ligne : `_btn("Ajouter et mettre à jour", "skok", oid)`, `_btn("Retour", "non", oid)`.
- answerCallbackQuery avec le texte « Coche seulement celles que tu as vraiment », puis editMessageReplyMarkup
  avec ce clavier. Return (pas d'editMessageText).

#### `sk` (cocher / décocher)
- Dans `clavier_actuel`, le bouton dont `callback_data == data` voit son préfixe basculer : `"☐ "` ↔ `"✅ "`.
- editMessageReplyMarkup avec le clavier modifié, answerCallbackQuery sans texte (`{"callback_query_id": cq_id}`). Return.
- Pas d'accès base de données.

#### `skok` (valider)
- `termes` = pour chaque bouton de `clavier_actuel` dont le texte commence par `"✅ "` et dont le callback commence
  par `f"jh:sk:{offer_id}:"` : le texte sans le préfixe `"✅ "` et sans le suffixe `" ⚠"`.
- Si `termes` est vide → answerCallbackQuery « Coche au moins une compétence » et return.
- Sinon, dans `db.session_scope()` : offre introuvable → « Offre introuvable ». Sinon note le statut AVANT,
  puis appelle `api_main.add_skills(offer_id, termes, sess)` (la fonction filtre elle-même les termes autorisés).
  Résultat affiché :
  - statut avant `SCORED` (ou offre auto-rejetée) sans candidature → `"Ajouté à ton profil : a, b. Nouvelle analyse en cours"`
  - statut avant `DRAFT_READY` ou `APPROVED` et pas encore envoyée → `"Ajouté à ton profil : a, b. CV et lettre en cours de réécriture"`
  - sinon → `"Ajouté à ton profil : a, b"`
  (Simplification acceptée : choisir le message d'après le statut avant l'appel : SCORED → analyse ; DRAFT_READY/APPROVED → réécriture ; autre → simple.)
- Puis chemin habituel : answerCallbackQuery(résultat) + editMessageText (texte d'origine + « → résultat », sans clavier).

## Tests (tests/test_telegram_bot.py)
Mets en place les compétences manquantes en monkeypatchant `app.api.main._missing_skills`
(ex. renvoie `[{"terme": "SQL", "importance": "critique"}, {"terme": "HubSpot", "importance": "secondaire"}]`).
1. `boutons` d'un 📝 avec manquantes → contient `jh:comp:<id>` juste avant la ligne lien ; sans manquantes → absent ;
   🤖 → absent ; offre avec `application.applied_at` → absent.
2. `traiter` `comp` → editMessageReplyMarkup avec `☐ SQL ⚠` (`jh:sk:<id>:0`), `☐ HubSpot` (`jh:sk:<id>:1`), puis la ligne skok / non.
3. `traiter` `sk` avec un reply_markup dans le message → le bouton basculé devient `✅ SQL ⚠` ; un second clic le remet à `☐`.
4. `traiter` `skok` avec `✅ SQL ⚠` coché et `☐ HubSpot` non coché → `add_skills` (monkeypatché) reçoit `["SQL"]` ;
   editMessageText contient « Ajouté à ton profil : SQL ». Sans case cochée → answerCallbackQuery « Coche au moins une compétence » et add_skills non appelé.
5. `sk` sans index (`jh:sk:<id>`) → aucun appel API.
Le helper `_update` des tests devra pouvoir passer un `reply_markup` dans le message (paramètre optionnel).
Les tests existants doivent continuer de passer.
