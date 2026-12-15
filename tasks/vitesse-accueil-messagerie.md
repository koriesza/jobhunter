# Vitesse : accueil et messagerie

But : même page au caractère près, beaucoup moins de requêtes SQL et de relectures de fichiers. Mesuré aujourd'hui :
accueil 2 855 requêtes et 750 ms, messagerie 922 requêtes et 270 ms.
Style du projet : français, commentaires courts, pas de nouvelle dépendance, pas de migration de base, pas de refactoring autour.

Fichiers à toucher : `app/api/main.py`, `app/messagerie.py`, `app/config.py`, `app/api/bienvenue.py`, `tests/test_vitesse.py` (nouveau). Aucun autre.

## 1. Accueil : `app/api/main.py`
- `_a_completer(s)` charge aujourd'hui toutes les offres rejetées du mois, puis leur candidature et leur historique une par
  une. Ajouter au `where` une condition SQL : il existe un `StatusHistory` de l'offre avec `to_status == REJECTED` et dont
  `note` contient `A_COMPLETER_TAG` (`Offer.history.any(and_(…))`, `note.contains(TAG, autoescape=True)`). Garder ensuite le
  filtre Python `is_a_completer(o)`, qui reste le seul juge (il regarde le DERNIER rejet). Trier explicitement par
  `Offer.id` : c'est l'ordre d'aujourd'hui, et il départage les offres à égalité.
- Chargement groupé par `selectinload` : `Offer.score`, `Offer.application`, `Offer.messages` pour la liste de `dashboard()`
  (tous les filtres : sans filtre, par statut, « à compléter », « à relancer ») et pour `_a_completer`, qui ajoute
  `Offer.history`. Définir ces options une seule fois (tuple au niveau du module).
- Rien d'autre ne change dans `dashboard()` : mêmes offres, même ordre, même gabarit.

## 2. Messagerie : `app/messagerie.py`
- `fils(db)` : charger en une fois les offres (avec `selectinload(Offer.application)`), tous les `SentEmail` et tous les
  `InboxMessage` de ces offres, puis les ranger par `offer_id`. Plus aucune requête par fil.
  Offres et emails triés par `id` croissant (ordre d'aujourd'hui, il départage les dates égales).
- `conversation`, `destinataire` et `fil` gardent leur signature actuelle utilisable telle quelle, avec deux paramètres
  facultatifs nommés (`envois=None`, `recus=None` : listes déjà chargées, triées par `id` croissant). Absents : requêtes
  comme aujourd'hui. Une liste vide fournie veut dire « aucun email », elle ne relance pas de requête.
- `destinataire` avec listes fournies : même choix exactement que les requêtes SQL actuelles. Reçus hors `rebond` et
  `ignore`, par `received_at` décroissant, les dates absentes EN DERNIER, puis `id` décroissant ; à défaut, dernier envoi
  sans `bounced_at` par `sent_at` décroissant puis `id` décroissant. Comparer les dates avec `_aware`.
- Pour ne pas dupliquer la logique : une seule boucle de choix, seule la façon d'obtenir les listes change.
- Ne pas dépasser la limite de variables de SQLite : filtrer les emails par `offer_id IS NOT NULL` plutôt que par une
  longue liste d'identifiants.

## 3. Fichiers YAML relus à chaque appel : `app/config.py`
`load_criteres()` et `criteres_exemple()` réanalysent leur YAML à chaque appel (neuf fois par affichage de l'accueil, et
une fois toutes les 20 s par le planning).
- Petite fonction commune `_lire_yaml(path: Path) -> Any` avec cache en mémoire par chemin. Empreinte du fichier :
  `(st_mtime_ns, st_size, st_ino)`, prise AVANT la lecture. Empreinte identique : pas de relecture.
- Toujours renvoyer une copie profonde (`copy.deepcopy`) : des appelants modifient le dictionnaire reçu.
- Utilisable par plusieurs threads : remplacer l'entrée du cache en une seule affectation, sans état à moitié écrit.
- Erreur de lecture ou YAML invalide : même exception qu'aujourd'hui, rien n'est mis en cache, et l'ancienne valeur n'est
  jamais servie à la place.
- `app/api/bienvenue.py`, `_example_criteres()` : relit le même fichier d'exemple avec son propre `yaml.safe_load` ; passer
  par `_lire_yaml` en gardant son chemin et son résultat en cas d'erreur.
- Comportement inchangé sinon : `load_criteres()` crée le fichier s'il manque et peut renvoyer `None` pour un fichier
  vide ; `criteres_exemple()` renvoie `{}` si le fichier est absent ou invalide. Ne pas toucher à `_stamp` ni à
  `get_settings`.

## 4. Tests : `tests/test_vitesse.py`
Compter les requêtes avec l'événement `before_cursor_execute` sur le moteur réellement utilisé. Créer ses propres données et
les retirer à la fin (la base du TestClient est partagée entre les tests). Ne jamais tester une durée.
- Accueil : le nombre de requêtes de `GET /`, `GET /?status=APPLIED`, `GET /?status=REJECTED` est le même avec 3 et avec
  30 offres supplémentaires (avec note, historique, et candidature et message reçu pour les envoyées).
- `_a_completer` : trouve une offre dont le dernier rejet porte la marque ; écarte celle dont un rejet ANCIEN la porte mais
  pas le dernier, celle qui a une candidature, celle de plus de 30 jours et celle sans marque.
- Messagerie : même nombre de requêtes pour `fils()` avec 3 et avec 30 fils ; et pour chaque offre d'un jeu varié (envoi
  seul, relance, réponse lue et non lue, deux réponses dont une sans `received_at`, rebond, formulaire sans email, message
  `ignore`, refus, entretien), le `Fil` obtenu par `fils()` est égal champ par champ à celui de `fil(db, offre)`, et
  `destinataire` renvoie la même chose avec et sans listes fournies.
- YAML : deux appels ne lisent le fichier qu'une fois (compter les appels à `yaml.safe_load`) ; modifier le dictionnaire
  reçu, y compris une liste imbriquée, ne change pas l'appel suivant ; un fichier modifié est relu, y compris remplacé par
  `os.replace` par un fichier de même taille et de même date ; un YAML invalide lève, puis le fichier réparé est relu.

## Vérification
`.venv\Scripts\python.exe -m pytest -q tests/test_vitesse.py tests/test_messagerie.py tests/test_api.py tests/test_a_completer.py tests/test_reglages.py`
Ne pas commiter.
