# Réglages → Connexions : une seule section « Notifications »

## Problème
L'onglet Connexions de `/reglages` montre deux sections intitulées « Notifications » : le groupe de champs
dans le grand formulaire (`/reglages/connexions`) et, plus bas, le panneau `#notifications` (boutons de test et
branchement de Telegram). Il ne doit en rester qu'une.

## Fichiers à toucher (et aucun autre)
- `app/api/templates/reglages.html`
- `app/api/templates/ui.js`
- `app/reglages.py` (une aide de champ)
- `tests/test_notifications_canaux.py`

## Comportement attendu
1. Tout est regroupé dans le panneau du groupe « Notifications » du grand formulaire Connexions. Ce panneau porte
   `id="notifications"`. L'ancien panneau séparé `<div class="panel panel-after" id="notifications">` est supprimé.
2. Dans ce panneau, dans l'ordre : le titre, la phrase « Chaque canal branché reçoit chaque notification, même si un
   autre échoue. », la liste `ul.notif-canaux` (nom, étiquette branché / pas branché, bouton « Envoyer un test »),
   la grille des champs (`env-grid`), puis le sous-titre Telegram avec ses 4 étapes, l'étiquette « Conversation
   détectée », le champ « Jeton du bot » et le bouton « Détecter ». Textes inchangés.
3. HTML valide : **jamais de `<form>` imbriqué**. Les boutons de test et le champ du jeton utilisent l'attribut
   `form="…"` vers des formulaires vides placés juste après le `</form>` du grand formulaire, avec `hidden` :
   - `<form id="f-test-{{ canal.id }}" method="post" action="/reglages/tester/{{ canal.id }}" hidden></form>` (un par canal)
   - `<form id="f-telegram" method="post" action="/reglages/notifications/telegram" autocomplete="off" hidden></form>`
   Le champ du jeton garde `name="telegram_bot_token"`, `id="wz-telegram-token"`, `type="password"`, et n'est jamais
   prérempli. « Détecter » et « Envoyer un test » restent des `type="submit"` avec leur `form="…"`.
4. `ui.js` : taper le jeton ne doit pas marquer le grand formulaire comme modifié (sinon « Détecter » déclenche
   l'avertissement « quitter la page »). Dans les écouteurs `input` et `change` de `form[data-dirty-form]`, n'appeler
   `markDirty(f)` que si `e.target.form === f`.
5. `app/reglages.py` : l'aide de `TELEGRAM_CHAT_ID` devient « Rempli tout seul par le bouton « Détecter », ci-dessous. »
6. Les autres groupes, le panneau « Tester » et le panneau Outlook ne changent pas. Aucune route ne change.

## Tests (`tests/test_notifications_canaux.py`)
- Une page `/reglages` contient une seule fois `id="notifications"` et une seule fois `<h2>Notifications</h2>`.
- Elle contient un seul `name="telegram_bot_token"`, avec `form="f-telegram"`.
- Aucun `<form>` n'est ouvert dans un autre (parcours avec `html.parser`).
- Les tests existants passent toujours : adapter `test_reglages_affiche_un_bouton_de_test_par_canal` si besoin, sans l'affaiblir.
