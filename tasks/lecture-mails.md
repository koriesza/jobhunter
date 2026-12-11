# Tâche : lecture des mails (créneau manqué, plateformes emploi, noms d'entreprise)

Branche : `neon/lecture-mails`. Ne touche à AUCUN autre fichier que ceux listés ici :
`app/worker/runtime.py`, `app/agents/inbox.py`, `tests/test_lecture_mails.py` (nouveau).
Garde le style du fichier (commentaires en français, lignes ≤ 120 caractères). Pas de nouvelle dépendance.

## 1. Rattraper un créneau manqué (`app/worker/runtime.py`)
Aujourd'hui « réponses des recruteurs » ne tourne qu'à h35 (7 h à 21 h, heures impaires). PC éteint ou appli fermée
à 9 h 35 → rien avant 11 h 35. `catch_up` ne convient pas : il ne gère que les tâches quotidiennes.

- `Job` : nouveau champ `catch_up_slot: bool = False` placé APRÈS `catch_up` et AVANT `last`, commentaire :
  « plusieurs fois par jour : rattrapé si le dernier créneau du jour a été manqué ».
- Nouvelle fonction `missed_slot(job: Job, local: datetime, state: dict) -> bool` :
  - False si `not job.catch_up_slot or not job.minutes or not job.hours` ;
  - dernier créneau d'aujourd'hui : le plus grand `(h, m)` de `job.hours × job.minutes` tel que
    `(h, m) <= (local.hour, local.minute)` ; aucun → False ;
  - True si `state.get(job.name, "") < f"{local:%Y-%m-%d} {h:02d}:{m:02d}"`.
- `tick` : condition `(job.due(local) or catch_up_due(job, local, state) or missed_slot(job, local, state)) and job.last != key`.
  Quand une tâche `catch_up_slot` est lancée : `state[job.name] = key` puis `_save_state(state)`
  (`key` vaut déjà « AAAA-MM-JJ HH:MM »). Le comportement des tâches `catch_up` ne change pas (date seule).
- `jobs()` : `Job("réponses des recruteurs", T.inbox_tick, {35}, set(range(7, 22, 2)), catch_up_slot=True)`.

## 2. Reconnaître les réponses passées par une plateforme emploi (`match_offer` dans `app/agents/inbox.py`)
Aujourd'hui tout email d'un expéditeur d'alertes (`alert_senders` : hellowork.com, apec.fr, indeed.com…) est ignoré,
y compris une vraie réponse de recruteur. Nouveau comportement :

- Nouvelles constantes de module, près de `GENERIC_DOMAINS` :
  - `REPLY_RELAYS = ("reply.hellowork.com",)` : adresses relais, l'expéditeur réel est l'employeur ;
  - `PLATFORM_REPLY = re.compile(r"\b(candidatures?|application|applied|applying|entretien|interview)\b")` ;
  - `PLATFORM_NAG = re.compile(r"\bfinalise[rz]?\b|\bcomplete[rz]\b|\bfinish your\b|\bcomplete your\b")` : rappels « finalisez votre
    candidature », ce n'est pas une réponse.
- Dans `match_offer`, après la recherche par fil (inchangée) :
  - `relay = m.domain in REPLY_RELAYS`
  - `platform` = premier `a` (en minuscules) de `alert_senders` non vide et contenu dans `m.sender`, sinon "" ; forcé à ""
    si `relay`.
  - Si `platform` : l'objet normalisé (voir `_words` ci-dessous) doit contenir `PLATFORM_REPLY` et ne pas contenir
    `PLATFORM_NAG`, sinon `return None, ""`.
  - Étape « domaine » : sautée si `platform` ou `relay`.
  - Étape « nom » : voir 3. Pour un email de plateforme, le domaine et l'adresse de l'expéditeur ne comptent pas, et le
    nom de la plateforme (`platform.split(".")[0]`, ex. `hellowork`) est retiré des mots de l'expéditeur ET de l'objet :
    sinon une candidature chez HELLOWORK « répondrait » à tous les mails Hellowork.
    Un email d'apec.fr dont l'objet nomme HELLOWORK doit, lui, être relié à la candidature HELLOWORK.
    Pour un relais, le domaine et l'adresse ne comptent pas non plus, mais rien n'est retiré.

## 3. Mieux reconnaître le nom de l'entreprise (`match_offer` dans `app/agents/inbox.py`)
- `_words(s: str) -> str` : `_norm(s)` puis chaque suite de caractères hors `[a-z0-9]` remplacée par une espace, sans
  espaces au début ni à la fin. (Même découpage que `company_key` : « SANDER & PARTNERS » → « sander partners »,
  « muchbetter.ai » → « muchbetter ai ».)
- `GENERIC_TAIL = {"international", "europe", "emea", "global", "worldwide", "holding"}`
- `_company_names(company) -> set[str]` : `key = company_key(company)`, plus `key` sans ses mots de fin qui sont dans
  `GENERIC_TAIL` (on les retire un à un par la fin, en gardant au moins un mot). On ne garde que les noms d'au moins
  3 caractères. La version raccourcie n'est gardée que si elle fait au moins 4 caractères.
  Ex. « MICHAEL PAGE INTERNATIONAL FRANCE » → {"michael page international", "michael page"}.
- Étape « nom » de `match_offer` :
  - `hay` = `f" {mots} "` où `mots` = `_words` du nom de l'expéditeur + de l'objet + (sauf plateforme / relais) des
    étiquettes du domaine `labels[0]` et `labels[-2]` (`labels = dom.split(".")`, `labels[-2]` seulement s'il y en a 2 ou plus).
  - `tokens` = ensemble des mots de `hay`, plus (sauf plateforme / relais) les mots de l'adresse avant le `@`
    (`_words(m.sender.split("@")[0]).split()`).
  - Une offre correspond si, pour un de ses noms `n` : `f" {n} " in hay`, ou `n` sans espaces fait au moins 5 caractères
    et est dans `tokens` (ex. `recrutement.fnacdarty@talent-soft.com` → Fnac Darty).
  - `by_name` reste groupé par `company_key(o.company)` ; le reste (une seule entreprise sinon None, candidature la plus
    récente, retour `"nom"`) ne change pas.

## 4. Lire correctement les emails HTML (`_text_of` dans `app/agents/inbox.py`)
Le texte d'un email HTML commence aujourd'hui par des milliers de caractères de CSS, donc le classement ne voit pas
la réponse. Avant `html_to_text(content)`, retirer (insensible à la casse, multi-lignes) : les commentaires
`<!-- … -->`, et les blocs `<style …>…</style>`, `<script …>…</script>`, `<head …>…</head>` (attention : `<header>` ne doit
PAS être retiré, utiliser `<head\b(?!er)` ou équivalent). Ne modifie pas `html_to_text` (sourcer.py).

## 5. Ne pas prendre un accusé de réception pour un refus (`classify_keywords`)
Sans IA, « nous avons bien reçu votre candidature… sans contact de notre part sous 15 jours, considérez que votre
profil n'a pas été retenu » est classé « refus » à tort. Ajouter :
- `ACK_CONDITIONNEL = re.compile(r"(sans|pas de|pas eu de|aucune?) (nouvelles?|contact|reponse|retour)|dans l.?hypothese"
  r"|if you (do not|don.?t) hear")`
- Dans `classify_keywords` : `text` = `_norm(...)` avec les suites d'espaces / retours à la ligne réduites à une espace.
  Juste avant la boucle : si le motif « accuse_reception » de `KEYWORDS` ET `ACK_CONDITIONNEL` sont tous les deux trouvés
  dans `text`, renvoyer directement `accuse_reception` (même `resume` que dans la boucle).

## Tests (`tests/test_lecture_mails.py`)
S'inspirer de `tests/test_reponses_relances.py` (fixture `session` de `tests/conftest.py`, helper `_sent` à recopier en
version courte avec `contact_email` paramétrable et None par défaut — dans ce cas ne pas appeler `suivi.record_sent`)
et de `tests/test_runtime.py` (`monkeypatch` de `runtime._state_path`). À couvrir :
1. `missed_slot` / `tick` : état vide, 10 h 01 → lancé une fois, `state` = « … 10:01 » ; 10 h 02 → pas relancé ; 11 h 35 → relancé
   une fois, 11 h 36 → non ; 6 h 00 → rien ; état « … 09:35 » du jour, 10 h 01 → rien. La tâche « réponses des recruteurs » de
   `runtime.jobs()` a `catch_up_slot`.
2. Relais : expéditeur `r-c-1@reply.hellowork.com`, nom « SANDER & PARTNERS », objet « Merci de votre candidature pour être Lead
   IA » → offre SANDER & PARTNERS avec `alert_senders=["hellowork.com"]`.
3. Plateforme : `contact@emails.hellowork.com`, nom « Hellowork Candidature », objet « Votre candidature est arrivée chez
   SANDER & PARTNERS », avec des candidatures chez HELLOWORK et SANDER & PARTNERS → SANDER & PARTNERS. Objet « Votre
   candidature a été vue » → None. Objet « Finalisez votre candidature sur le site de SANDER & PARTNERS » → None. Alerte
   « SANDER & PARTNERS recrute : 3 offres » → None.
4. `no-reply@apec.fr`, objet « Candidature sur offre d'emploi N° 1 - HELLOWORK - Business Apps » → offre HELLOWORK.
5. Noms : « Michael Page France » <noreply@michaelpage.fr> ↔ « MICHAEL PAGE INTERNATIONAL FRANCE » ;
   <recrutement.fnacdarty@talent-soft.com> sans nom ↔ « Fnac Darty » ; « Equipe muchbetter.ai » ↔ « muchbetter.ai ».
   Deux entreprises nommées dans le même objet → None.
6. `_text_of` / `mail_from_message` : email HTML avec `<style>`, commentaire et `<header>` → texte sans CSS, avec le contenu
   du `<header>` et du corps.
7. `classify_keywords` : l'accusé conditionnel ci-dessus → « accuse_reception » ; « Nous avons bien reçu votre candidature.
   Malheureusement, elle n'a pas été retenue. » → « refus ».
