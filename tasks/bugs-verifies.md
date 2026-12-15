# Six bugs vérifiés (audit de décembre 2026)

Style du projet : français, commentaires courts (le pourquoi, pas le quoi), pas de nouvelle dépendance, pas de refactoring
autour. Un test par correction, qui échoue sans elle.

Fichiers à toucher : `app/agents/decideurs.py`, `app/agents/inbox.py`, `app/agents/spontaneous.py`,
`app/agents/answerer.py`, `app/worker/runtime.py`, `app/api/templates/reglages.html`, et les tests
`tests/test_sources_decideurs.py`, `tests/test_lecture_mails.py`, `tests/test_spontanees.py`, `tests/test_answerer.py`,
`tests/test_runtime.py`, `tests/test_reglages.py`. Aucun autre.

## 1. Liste d'opposition (RGPD) : `app/agents/decideurs.py`
Aujourd'hui un `oppositions.json` abîmé est lu comme une liste vide, puis écrasé au « stop » suivant.
- `class OppositionsIllisibles(RuntimeError)`.
- `_opp_path()` inchangé. `_opp_secours()` : même dossier, même nom avec le suffixe `.bak.json`
  (`_opp_path().with_suffix(".bak.json")`). Toujours passer par `_opp_path()` (les tests le remplacent).
- `_opp_lock = threading.RLock()` : tenu pendant toute la lecture, et pendant tout le cycle lecture + ajout + écriture.
- `load_oppositions()` :
  - fichier principal lisible : son contenu. Lisible = JSON valide, qui est un objet, dont `adresses` et `personnes`
    sont absents, null ou des listes. Sinon illisible ;
  - principal absent ou illisible et copie de secours lisible : contenu de la copie (`log.error` si principal illisible,
    `log.warning` s'il est absent) ;
  - les deux absents : listes vides (installation neuve), sans message ;
  - autres cas (au moins un fichier présent, aucun lisible, y compris `OSError` autre que `FileNotFoundError`) : lever
    `OppositionsIllisibles` avec un message français qui nomme le fichier.
- `record_opposition()` : signature et effets inchangés, mais écriture atomique : `tempfile.mkstemp` dans le même
  dossier, `json.dump`, `flush`, `os.fsync`, puis `os.replace` ; fichier temporaire supprimé en cas d'erreur (comme
  `app/quotas.py`). Principal d'abord, copie de secours ensuite (même contenu). Un échec d'écriture de la copie est
  seulement journalisé ; un échec du principal remonte. Si `load_oppositions()` lève, ne rien écrire et laisser remonter.
- `is_opposed()` : si `opp` n'est pas donné et que la lecture lève `OppositionsIllisibles`, `log.error` et renvoyer `True` :
  dans le doute, on n'écrit à personne. Remplacer `opp = opp or load_oppositions()` par un test `is None`.
- `find_contact()` : `OppositionsIllisibles` -> `log.error`, renvoyer `None`.
- Tests : fichier principal tronqué avec copie -> l'adresse reste opposée, et un nouveau « stop » garde les anciens ;
  principal supprimé avec copie -> toujours opposée ; les deux abîmés -> `is_opposed("x@y.fr")` vrai,
  `record_opposition` lève et les fichiers ne changent pas ; aucun fichier -> `is_opposed` faux ; `os.replace` qui échoue
  -> l'ancien fichier est intact et aucun fichier temporaire ne reste ; 20 `record_opposition` dans des threads
  simultanés -> 20 adresses enregistrées.
  La fixture `oppositions_vides` doit aussi supprimer la copie de secours.

## 2. Email sans Message-ID : `app/agents/inbox.py`, `mail_from_message`
`hash()` change à chaque démarrage de Python : le même email est retraité. Identifiant de secours :
`<sans-id-{les 32 premiers caractères du sha256 hexadécimal}>` calculé sur les en-têtes bruts From, Date et Subject
(`str(msg.get(nom, ""))`), joints par `"\n"`, encodés en UTF-8 avec `errors="replace"`. Jamais le corps : l'email est
d'abord lu en en-têtes seuls et doit garder le même identifiant ensuite. Un vrai Message-ID reste utilisé tel quel.
- Tests : valeur attendue calculée en dur avec hashlib ; même identifiant avec et sans corps (`with_body`) ; même objet
  mais date ou expéditeur différents -> identifiants différents.

## 3. Site donné sans « https:// » : `app/agents/spontaneous.py`, `run_spontaneous`
`re.match(r"^(https?://|www\.)|\.[a-z]{2,}(/|$)", x)` ne reconnaît jamais « kerlab.fr ». Extraire une petite fonction
`_est_un_site(x: str) -> bool` au niveau du module : vrai pour `https://…`, `http://…`, `www.…`, et pour un nom de domaine
nu, avec ou sans chemin (`kerlab.fr`, `jobs.kerlab.co.uk`, `kerlab.fr/equipe`). Faux dès qu'il y a une espace, et pour
« Kerlab », « Dr. Martens », « S.A.S », « Kerlab S.A. ». Insensible à la casse.
- Tests : ces cas ; et `run_spontaneous` avec `"entreprises": ["kerlab.fr"]` crée la cible sans appel supplémentaire à
  l'IA (une seule réponse `analyse()` dans le FakeLLM).

## 4. Case unique pré-cochée : `app/agents/answerer.py`, `Answerer._apply`
Pour `q.kind == "checkbox"` et `value == "Non"` : décocher si elle est cochée (clic, comme pour « Oui », afin que la page
voie l'événement). Déjà décochée : aucun clic. Rien d'autre ne change.
- Test avec Chromium (comme les tests voisins) sur une petite page `set_content` : pré-cochée + « Non » -> décochée ;
  décochée + « Non » -> reste décochée ; décochée + « Oui » -> cochée ; pré-cochée + « Oui » -> reste cochée.

## 5. Heures de collecte prises en compte sans redémarrer : `app/worker/runtime.py`
`jobs()` n'est lu qu'au démarrage. Ajouter `actualiser_collecte(job_list, local, state) -> None`, appelée dans `_loop`
juste avant `tick` (même `local` pour les deux, dans le même `try`).
- Constante `COLLECTE = "collecte quotidienne"`, utilisée aussi dans `jobs()`.
- Relit `quotas.collecte_heures()`. Heures inchangées ou tâche absente de la liste : ne rien faire.
- Sinon met à jour sur la tâche existante `hours`, `catch_up` (une seule heure) et `catch_up_slot` (plusieurs), sans
  toucher à `last`, et journalise les nouvelles heures (`log.info`).
- Le repère de `state` n'a pas le même format dans les deux modes (`AAAA-MM-JJ` ou `AAAA-MM-JJ HH:MM`). Si une collecte a
  déjà tourné aujourd'hui (`state.get(COLLECTE, "")[:10]` == aujourd'hui), réécrire le repère au format du nouveau mode,
  avec la date ou l'heure actuelle, et `_save_state(state)` : changer le réglage ne doit pas relancer une collecte sur-le-
  champ. Si aucune n'a tourné aujourd'hui, ne pas toucher au repère (le rattrapage normal joue).
- Tests (`quotas.collecte_heures` et `_state_path` remplacés) : [7] -> [7, 13, 19] à 14 h 05, collecte faite le matin :
  rien ne part à 14 h 05, la collecte part à 19 h 40 ; [7, 13] -> [7] à 14 h 05, collecte faite : rien ne part ;
  [18] -> [9] à 14 h 05, pas de collecte aujourd'hui : elle part par rattrapage ; heures inchangées : `state` et tâche
  intacts.

## 6. Clé Firecrawl absente de Réglages > Connexions : `app/api/templates/reglages.html`
Ajouter `'FIRECRAWL_API_KEY'` au groupe « Sources d'offres », juste avant `'MONID_API_KEY'`.
- Test dans `tests/test_reglages.py` : toutes les clés de `ENV_FIELDS` ont un champ dans le formulaire
  `/reglages/connexions`, sauf `TELEGRAM_BOT_TOKEN` (réglée dans un autre bloc) ; enregistrer une clé Firecrawl l'écrit
  dans le `.env`.

## Vérification
`.venv\Scripts\python.exe -m pytest -q tests/test_sources_decideurs.py tests/test_lecture_mails.py tests/test_spontanees.py tests/test_answerer.py tests/test_runtime.py tests/test_reglages.py`
Ne pas commiter.
