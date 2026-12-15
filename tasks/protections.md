# Protections : clés masquées, adresses locales, CV, Outlook, petites bases, désinstallation

Fichiers à toucher (aucun autre) : `app/urls.py`, `app/run.py`, `app/api/main.py`, `app/api/bienvenue.py`,
`app/api/mail_web.py`, `app/oauth_ms.py`, `app/notifications.py`, `app/geo.py`, `app/agents/sourcer.py`,
`app/agents/alerts.py`, `app/agents/spontaneous.py`, `app/agents/executor.py`, `installateur/jobhunter.nsi`,
`installateur/suppression.nsh` (nouveau), `tests/test_protections.py` (nouveau).

Ne lance pas de commit git. Ne modifie ni ce fichier ni les tests existants. Pas de nouvelle dépendance. Textes en français,
tutoiement. Aucun appel réseau dans les tests, DNS compris.

## 1. Clés jamais écrites dans le journal — `app/run.py`
`class FormateurMasque(logging.Formatter)` : `format()` appelle `super().format()` (message **et** trace d'erreur), puis remplace
par « ••• » chaque secret réglé, avec `app.notify.sans_secrets`. Secrets : valeurs non vides des champs de `get_settings()` dont
le nom finit par `_key`, `_token`, `_password`, `_secret`, plus `discord_webhook_url`, et leur forme encodée pour une URL
(`urllib.parse.quote(v, safe="")`) ; les plus longs d'abord. Les valeurs sont relues à chaque ligne (`get_settings()` a son propre
cache), donc une clé changée dans les Réglages est masquée sans redémarrer. Si leur lecture échoue, la ligne est écrite
quand même. `setup_logging` pose ce formateur sur tous ses `handlers` (même format qu'aujourd'hui).

## 2. Adresses venues de l'extérieur — `app/urls.py`
- `web(url) -> bool` (sans DNS) : schéma `http`/`https`, hôte non vide (`hostname`, sans port ni identifiants), pas `localhost`
  ni `*.localhost`, `*.local`, `*.internal`, `*.lan`, `*.home.arpa`, ni un hôte sans point ; si l'hôte est une adresse IP (v4,
  v6, v4 dans v6, formes courtes ou entières comme `127.1` ou `2130706433` via `socket.inet_aton`), elle doit être
  `is_global`. Ne lève jamais (adresse illisible → faux).
- `resoudre(hote) -> list[str]` : `socket.getaddrinfo`, remplaçable dans les tests ; `externe(url) -> bool` : `web(url)` et aucune
  adresse résolue non globale. Échec DNS → vrai (la requête échouera d'elle-même).
- `class AdresseLocale(ValueError)` et `exiger_externe(url) -> str` : renvoie l'url ou lève
  `AdresseLocale("Adresse refusée : seules les pages web publiques (http ou https) sont lues.")`.
- `page_interne(vers, defaut="/") -> str` : `vers` s'il commence par un seul `/`, sans `\` ni caractère de contrôle et sans `//` en
  tête ; sinon `defaut`.

Usages :
- `main.import_offer` : `url = url.strip()` ; si `not urls.web(url)` → `HTTPException(400, "Adresse invalide : colle l'adresse complète de l'annonce (https://…).")`, avant toute lecture.
- `sourcer.fetch_page_text` : `urls.exiger_externe(url)` avant de lancer Chromium, et `page.route("**/*", …)` qui
  abandonne toute requête `http(s)` vers une adresse refusée par `urls.web` ou tout schéma `file:` (les `data:`, `blob:` et `about:` passent).
- `alerts.extract_job_links` : ne suivre que les liens `urls.externe(href)`, et refuser aussi les redirections locales (crochet httpx
  `event_hooks={"request": [...]}` qui lève `httpx.RequestError` si `not urls.externe(str(request.url))` ; l'erreur est déjà attrapée).
- `alerts.fetch_job_page` : `urls.exiger_externe(url)` en tête.
- `spontaneous._http_get` : même crochet httpx que les alertes (fonction commune dans `urls.py`, import de `httpx` dans la fonction).
- `bienvenue.py` (`vers`), `mail_web._retour_sur`, `oauth_ms.url_connexion` (`retour`) : `urls.page_interne`, mêmes valeurs par défaut
  qu'aujourd'hui.
Ne pas toucher à l'ouverture des formulaires de candidature (`executor.fill_and_wait`) : la démonstration utilise une page `file://`.

## 3. CV importé — `app/api/bienvenue.py`
`CV_MAX = 15 * 1024 * 1024` ; lire `CV_MAX + 1` octets ; au-delà : `ValueError("CV trop lourd (15 Mo maximum).")` (déjà affiché
proprement). `cv_import.text_from_upload` et `cv_import.extract` passent par `run_in_threadpool` : les autres pages restent
utilisables pendant la lecture du CV par l'IA.

## 4. Outlook — `app/oauth_ms.py`
- `_enregistrer` : écriture atomique (fichier temporaire unique dans le même dossier, `os.replace`, temporaire effacé en cas
  d'erreur), comme `_ecrire_choix` dans `app/competences_plafond.py`.
- `_verrou = threading.RLock()` : `access_token` garde le chemin rapide sans verrou ; pour renouveler, prendre le verrou, **relire** les
  jetons et ne renouveler que s'ils sont encore périmés. `terminer` (enregistrement seulement) et `deconnecter` prennent le
  même verrou : un renouvellement en cours ne recrée pas un compte déconnecté.

## 5. Petites bases — `app/notifications.py`, `app/geo.py`
`_connect` devient un `@contextmanager` : ouvre, prépare le schéma, `yield conn`, `commit` si tout va bien, `rollback` sinon, et
**ferme toujours** (`finally: conn.close()`), même si la préparation du schéma échoue. Les appels `with _connect() as conn:`
ne changent pas ; les lectures faites après le `with` doivent rester valables.

## 6. Plus d'erreur 500 sans candidature
- `main.py` : `approuver`, `cancel_submit`, `cancel_auto`, `mark_applied` et la confirmation d'envoi juste au-dessus de
  `cancel_submit` ne font rien (retour à la fiche) si `application` est `None`.
- `executor.run_for_offer` : le brouillon `.eml` va dans `cv.parent` si `cv` existe, sinon dans `s.output_dir` (créé au besoin).

## 7. Désinstallation — `installateur/`
Aujourd'hui, « Oui » fait `RMDir /r "$INSTDIR"` : tout le dossier choisi, fichiers étrangers compris.
- `suppression.nsh` : `!macro SupprimerProgramme DOSSIER` (dossiers `app`, `scripts`, `tests`, `docs`, `tasks`, `.venv`, `tools`,
  `lanceur`, `installateur`, `.pytest_cache`, `__pycache__` ; puis les fichiers **un par un**, sans joker : `JobHunter.exe`,
  `agent4_offres_approuvees.bat`, `arreter.bat`, `demarrer.bat`, `demo_agent4.bat`, `installer.bat`, `mettre_a_jour.bat`,
  `redemarrer.bat`, `setup.ps1`, `requirements.txt`, `requirements-host.txt`, `pytest.ini`, `README.md`, `CLAUDE.md`,
  `Dockerfile`, `docker-compose.yml`, `setup.log`, `.env.example`, `.gitignore`, `.gitattributes`, `jobhunter.ico`,
  `Desinstaller.exe`) et `!macro SupprimerDonnees DOSSIER` (`.env`, dossiers `config`, `data`, `logs`).
  Dans le cas « Non », `config` et `data` restent entiers.
- `jobhunter.nsi` : `!include "suppression.nsh"` (chemin relatif au script) ; section `Uninstall` : question (avec `/SD IDNO`), arrêt de
  JobHunter, `SupprimerProgramme`, `SupprimerDonnees` seulement si « Oui », puis `RMDir "$INSTDIR"` **sans `/r`** (le dossier ne part
  que s'il est vide), puis raccourcis et registre comme aujourd'hui. Plus aucun `RMDir /r "$INSTDIR"`.
  `SetOutPath "$TEMP"` avant les suppressions, pour que le dossier d'installation ne reste pas verrouillé.

## 8. `tests/test_protections.py`
1. Journal : secret masqué dans le message, dans la trace d'une exception et sous forme encodée ; clé changée prise en compte ; valeur
   courte (< 6) non masquée ; ligne ordinaire inchangée ; `setup_logging` pose bien le formateur (remettre les handlers d'origine après).
2. `urls.web` : liste de bonnes adresses et de mauvaises (`file:///C:/x`, `javascript:…`, `ftp://`, `http://localhost:8765`,
   `http://127.0.0.1`, `http://127.1`, `http://2130706433`, `http://[::1]`, `http://[::ffff:127.0.0.1]`, `http://192.168.1.1`,
   `http://10.0.0.5`, `http://169.254.169.254`, `http://0.0.0.0`, `http://routeur`, `http://nas.local`,
   `http://exemple.fr@127.0.0.1/`, vide, `None`, `http://[cassé`). `externe` avec `resoudre` remplacé : public, privé, mélange, échec DNS.
   `page_interne` : `/reglages#x`, `//evil.com`, `/\evil.com`, `/\t/evil.com`, `https://evil.com`, vide.
3. `POST /import` avec `file://` et `http://127.0.0.1` : 400, aucune lecture, aucune offre créée. `fetch_page_text` et `fetch_job_page`
   refusent avant d'ouvrir une page. Crochet httpx : redirection vers `http://127.0.0.1` refusée (`httpx.MockTransport`).
4. CV de `CV_MAX + 1` octets (réduire `CV_MAX` par `monkeypatch`) : message « CV trop lourd », IA jamais appelée.
5. Outlook : 8 threads demandent un jeton périmé, un seul renouvellement ; déconnexion pendant un renouvellement : pas de compte
   recréé ; écriture interrompue (`os.replace` qui lève) : ancien fichier intact, pas de temporaire oublié.
6. Petites bases : après chaque fonction, plus aucune connexion ouverte (remplacer `sqlite3.connect` par une fabrique qui retient les
   connexions et vérifier que `execute` lève `ProgrammingError`) ; une erreur dans le bloc annule l'écriture.
7. Les actions de la section 6 sur une offre sans candidature : redirection 303, statut inchangé.
8. Désinstallation : `jobhunter.nsi` et `suppression.nsh` ne contiennent ni `RMDir /r "$INSTDIR"` ni joker `*` dans les suppressions ;
   chaque fichier et dossier racine suivi par git (`git ls-files`, hors `config` et `data`) figure dans `SupprimerProgramme`
   (`pytest.skip` si git est absent).

## Contrôle
`.venv\Scripts\python.exe -m pytest -q tests/test_protections.py tests/test_envois_surs.py tests/test_spontanees.py tests/test_api.py tests/test_bienvenue.py tests/test_notifications.py tests/test_geo.py tests/test_boite_mail.py tests/test_alerts.py tests/test_sourcer.py tests/test_agent4_erreurs.py`
