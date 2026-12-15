# Outil de mesure : vitesse avant/après, par section

Un seul fichier à créer : `scripts/mesure_perf.py`, et son test `tests/test_mesure_perf.py`. Ne rien modifier d'autre.
Style du projet : français, commentaires courts, aucune nouvelle dépendance.

## Usage
`.venv\Scripts\python.exe scripts\mesure_perf.py --avant main [--passages 5] [--tours 2] [--json sortie.json]`
Compare le code de la référence git `--avant` (défaut `main`) avec le dossier de travail actuel (« après »), sur la même
copie des vraies données, et affiche un tableau. Ne modifie jamais `data/`, `config/`, `.env` ni l'état de git.

## Fonctionnement
1. Dossier temporaire (`tempfile.mkdtemp`), effacé à la fin même en cas d'erreur (il contient des données personnelles).
2. Code « avant » : `git archive --format=tar <ref> app` extrait dans le dossier temporaire (module `tarfile`, filtre
   `data`). Pas de worktree, pas de checkout. Code « après » : copie du dossier `app/` actuel, sans `__pycache__`.
3. Données de référence, copiées une fois : base `data/jobhunter.db` par l'API `backup` de sqlite3 ouverte en
   `mode=ro` ; de même `notifications.sqlite` et `geo_cache.sqlite` s'ils existent ; `data/*.json` sauf `mail_oauth.json` ;
   `data/photo_profil.png` ; dossier `config/`. Ne pas copier `output/`, les journaux, le `.env` ni `browser_profile`.
4. Mesures dans un sous-processus par version et par tour (même fichier relancé avec l'option interne `--enfant`),
   en alternant avant, après, avant, après… Chaque sous-processus reçoit sa propre copie neuve des données.
   L'enfant met le dossier de SA version en tête de `sys.path` et vérifie que `app.__file__` en vient bien, sinon il échoue.
   Variables d'environnement de l'enfant : `DATA_DIR`, `CONFIG_DIR`, `DATABASE_URL` vers la copie, `JOBHUNTER_RUNTIME=off`,
   `PYTHONDONTWRITEBYTECODE=1`, `PYTHONIOENCODING=utf-8` ; retirer toute variable dont le nom contient KEY, TOKEN,
   PASSWORD, WEBHOOK ou SECRET ; `app.config.ENV_PATH` pointe vers un `.env` vide du dossier temporaire (avant tout autre
   import de `app`). Refuser de mesurer si `get_settings().data_dir` ou l'URL de la base n'est pas dans le dossier temporaire.
   L'enfant interdit le réseau : `socket.socket.connect` et `connect_ex` remplacés pour lever `OSError` hors de
   127.0.0.1 / ::1 / localhost (asyncio en a besoin sous Windows), et `socket.getaddrinfo` pour les autres hôtes.
   Résultat rendu en JSON dans un fichier (pas sur la sortie standard, où l'application peut écrire).

## Ce qui est mesuré
Chaque section : un premier passage non compté, puis `--passages` passages chronométrés avec `time.perf_counter`.
Garder toutes les durées ; la valeur affichée est la médiane de tous les tours. Une section en erreur est affichée
« erreur : <type> » et n'arrête pas les autres.
- **Pages** (TestClient sans cycle de vie, donc sans `with`, `base_url="http://127.0.0.1:8765"`, sans suivre les
  redirections) : temps, nombre de requêtes SQL (événement `before_cursor_execute` sur `app.db.engine`), taille en Ko, code
  HTTP. Accueil `/`, Fiche d'une offre, Messagerie, Un fil de messagerie, Notifications, Spontanées, Compétences,
  Statistiques, Profil, Recherche, Réglages, Wiki, Progression `/sourcing/progress`, Files `/pipeline/files`.
  Offre et fil : le plus grand `offer_id` de `applications` et de `inbox_messages` dans la copie ; section absente s'il
  n'y en a pas. Les codes HTTP autres que 200 sont signalés dans le tableau.
- **Traitements**, temps par appel (assez d'appels par passage pour dépasser 50 ms quand c'est rapide) :
  - « Opposition : vérifier une adresse » : `decideurs.is_opposed("personne@exemple.fr")` ;
  - « Opposition : enregistrer un stop » : `decideurs.record_opposition` d'une adresse neuve `mesure-N@exemple.fr` ;
  - « Planning : une vérification » : ce que fait `_loop` à chaque tour : `runtime.actualiser_collecte(jobs, local, state)`
    si la fonction existe, puis `runtime.tick(jobs, local, state, lambda j: None)` avec un `local` fixe à 3 h 01 ;
  - « Email : lecture des en-têtes » : `inbox.mail_from_message` sur un message sans Message-ID, `with_body=False` ;
  - « PDF : un CV » : `pdf.render._write_pdf` d'une petite page HTML fixe, 2 passages seulement ; erreur tolérée si
    Chromium manque.

## Tableau
Deux tableaux en texte aligné (Pages ; Traitements). Colonnes : section, avant (ms), après (ms), écart (ms et %),
et pour les pages requêtes SQL avant -> après, Ko avant -> après. Verdict par ligne : « stable » si l'écart de temps est
inférieur à 15 % ou à 5 ms pour une page (15 % ou 0,5 ms pour un traitement), sinon « plus rapide » ou « plus lent ».
Que des nombres et des noms de section : aucun nom d'entreprise, adresse ou identifiant d'offre, dans le tableau ni le JSON.
`--json` enregistre toutes les durées brutes, la référence git et la date. Code de sortie 0 même si c'est plus lent.

## Test `tests/test_mesure_perf.py`
Sans lancer de mesure complète ni Chromium : verdict (stable / plus rapide / plus lent, seuils, division par zéro),
assemblage des médianes sur plusieurs tours, mise en forme du tableau avec une section en erreur, copie des données
(petit dossier factice : `.env`, `mail_oauth.json` et `output/` ne sont pas copiés, la source est inchangée), variables
d'environnement de l'enfant sans clé ni mot de passe. Charger le script avec `importlib` (le dossier n'est pas un paquet).

Ne pas commiter.
