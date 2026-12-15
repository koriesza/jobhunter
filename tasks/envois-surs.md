# Envois sûrs : jamais deux fois la même candidature, base jamais bloquée pendant le réseau

Constat reproduit : le pilote n'enregistre ses envois qu'à la fin de son passage. Si JobHunter est coupé après un
email parti, l'envoi est oublié et la candidature repart au passage suivant. De plus, une écriture non validée garde
SQLite verrouillé pendant les appels réseau / IA / Chromium suivants (« database is locked »).

Principe : **réserver (commit) → envoyer → enregistrer (commit) → notifier.** En cas de doute, on ne renvoie jamais.

Fichiers à toucher (aucun autre) : `app/models.py`, `app/agents/autopilot.py`, `app/agents/relances.py`,
`app/agents/enrich.py`, `app/agents/inbox.py`, `app/agents/spontaneous.py`, `app/agents/contacts.py`, `app/agents/vie.py`,
`app/worker/tasks.py`, `app/worker/runtime.py`, `app/api/main.py`, `tests/test_envois_surs.py` (nouveau).

Ne lance pas de commit git. Ne modifie ni ce fichier ni les tests existants. Textes en français, tutoiement. Les messages
et valeurs de retour existants ne changent pas, sauf ceux décrits ici.

## 1. `app/models.py`
`Application.send_started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())` après `send_log`, commentaire :
envoi réservé, pas encore terminé. La colonne est ajoutée aux bases existantes par `add_missing_columns` (rien à faire).

## 2. `app/agents/autopilot.py`

`_reserver(db, offer, programme: bool) -> bool` : `db.flush()`, puis un seul `UPDATE applications SET send_started_at = now`
conditionnel (`sqlalchemy.update`, `synchronize_session=False`) : `id` de la candidature, `send_started_at IS NULL`,
`applied_at IS NULL`, offre au statut `APPROVED` (sous-requête `Offer.id`), et si `programme` : `auto_send_at IS NOT NULL`.
Puis `db.commit()`, `db.refresh(offer)`, `db.refresh(offer.application)`. Vrai si une ligne a été modifiée.

`send_one(db, offer, c, notify=None, programme=False)` :
- date limite dépassée : inchangé, `db.commit()` au lieu de `flush`.
- sinon `if not _reserver(...)` : log info, retourner `"deja_en_cours"` sans rien modifier, sans notifier, sans appeler
  `envoi.etape` ni `envoi.fin`. (Déjà en cours, déjà envoyée, annulée ou rejetée entre-temps.)
- puis l'envoi comme aujourd'hui. Dans **toutes** les issues (succès, erreur, bloquée, contrat refusé) :
  `a.send_started_at = None`, état mis à jour, **`db.commit()`, puis seulement `notify(...)`**. Construire le texte, valider,
  notifier ensuite.
- Le `try` qui attrape les erreurs d'envoi ne doit entourer que l'envoi lui-même (étape, contrôles rebond / opposition,
  `send_by_email` ou `send_by_form`). `suivi.record_sent(...)` et `a.send_log` sont faits après, hors du `try` : une erreur
  d'enregistrement après un email parti ne doit jamais être annoncée comme « Envoi automatique impossible ».
  Elle remonte, et la réservation déjà validée empêche tout renvoi.
- `envoi.fin(offer.id)` dans un `finally`, une fois la réservation obtenue.

`reprendre_interrompus(db, avant: datetime, notify=None) -> int` : candidatures avec `send_started_at` non nul et antérieur à
`avant`. Pour chacune : `send_started_at = None`, `auto_send_at = None` ; si `applied_at` est nul et l'offre encore `APPROVED`,
`send_log = ENVOI_INTERROMPU` et une notification après le commit. Constante :
`ENVOI_INTERROMPU = "Envoi interrompu : JobHunter s'est arrêté pendant l'envoi. La candidature est peut-être partie : vérifie tes emails envoyés ou l'accusé de réception. Si elle est partie, clique « Marquer comme envoyée » ; sinon, relance l'envoi."`
Notification : `f"⚠️ Envoi interrompu : {offer.title} — {offer.company}\nElle est peut-être partie : vérifie avant de la renvoyer.\n{offer_link(offer.id)}"`.
Une offre à la fois : modifier, `db.commit()`, notifier.

`consider` : `db.commit()` juste après `maybe_auto_approve` (donc avant toute notification), et `db.commit()` à la place du
`db.flush()` final ; les `send_log` sont écrits avant la notification correspondante et validés avant elle.

`tick` : avant chaque `consider`, `db.refresh(offer)` et `db.refresh(offer.application)` (la boucle peut durer plusieurs
minutes ; `consider` répond alors « off » si l'offre n'est plus un brouillon). Appeler `send_one(..., programme=True)` ;
`"deja_en_cours"` ne compte ni dans `envoyees` ni dans `bloquees`, et n'utilise pas le tour d'email
(`emails_this_tick`). `db.flush()` → `db.commit()`.

`send_after_approval` : `flush` → `commit` avant les notifications ; `send_one(...)` avec `programme=False`.

## 3. `app/worker/tasks.py`, `app/worker/runtime.py`, `app/api/main.py`
- `autopilot_tick` : avant `tick`, `autopilot.reprendre_interrompus(db, avant=<maintenant - 1 h>)`.
- Nouvelle tâche `reprise_envois(avant: datetime) -> int` (`session_scope`, `reprendre_interrompus`).
- `send_approved` : ne pas appeler `envoi.fin` si le résultat est `"deja_en_cours"` (un autre envoi de la même offre est en cours).
- `_write_draft` : `db.commit()` entre `WriterAgent().run(db, offer)` et `autopilot.consider(db, offer)` (recherche de formulaire sur
  le web).
- `runtime.start` : relever l'heure (UTC) **avant** de créer les threads ; si `schedule`, `submit(tasks.reprise_envois, heure)`
  avant de démarrer le planning. Vérifier que `submit` accepte des arguments ; sinon passer par une fonction sans argument.
- `main.py` : `send_stalled(a)` retourne `False` si `a.send_started_at` est renseigné ; `send_now` ne fait rien (retour à la fiche)
  si `o.application.send_started_at` est renseigné.

## 4. `app/agents/relances.py`
`send_followup` : préparer le message, `a.followup_at = now or …`, `db.commit()`, puis `mailer.send`. Si l'envoi lève :
`a.followup_at = None`, `db.commit()`, relever l'erreur. Ensuite `record_sent` puis `db.commit()`.
`tick` : `db.commit()` après chaque `followup_note` écrite (avant la notification quand il y en a une), et à la fin au lieu de
`flush` ; la boîte mail n'est donc jamais consultée avec une écriture en attente.

## 5. Base libre pendant le réseau (une offre = une validation)
- `enrich.link_employer_drafts` : en début de tour `db.refresh(offer)`, ignorer l'offre si son statut n'est plus `DRAFT_READY` ni
  `APPROVED` ; chercher (`direct_apply`) **avant** d'écrire `enrich_tried_at` ; `db.commit()` en fin de tour. « examinees » compte
  les offres réellement examinées.
- `inbox.run_inbox` : `db.commit()` à la fin du traitement de chaque email (rebond ou réponse, `apply_stop` compris).
- `spontaneous.run_spontaneous` : `db.commit()` après chaque `create_target`.
- `contacts.run_contacts` : `db.refresh(o)` avant et `db.commit()` après chaque `search_offer`.
- `vie.suivre_candidatures` : en début de tour `db.refresh(o)` et ignorer l'offre si elle n'est plus `APPLIED` / `INTERVIEW` ;
  `db.commit()` à la fin de chaque tour (attention au `continue` quand `raison is None`), et avant chaque notification.

## 6. `tests/test_envois_surs.py`
Reprendre les aides de `tests/test_autopilot.py` (`from tests.test_autopilot import CFG, MARDI_10H, _offer`), la levée du verrou
de profil et `SessionLocal`. Aucun réseau. Coupure simulée par `class Coupure(BaseException)`.
1. **Coupure juste après l'envoi** (`notify` lève `Coupure` sur « ✅ ») puis `rollback`, nouvelle session, nouveau `tick` : un
   seul email parti ; offre `APPLIED` ; un seul `SentEmail`.
2. **Coupure pendant l'envoi** (`mailer.send` enregistre l'email puis lève `Coupure`) : `rollback`, nouvelle session ; `tick` ne
   renvoie rien ; `reprendre_interrompus(avant=maintenant + 1 min)` renvoie 1, écrit `ENVOI_INTERROMPU`, vide `auto_send_at` et
   `send_started_at`, notifie une fois ; un autre `tick` ne renvoie toujours rien ; ensuite `send_after_approval` (clic
   volontaire) envoie bien.
3. **Réservation** : deux sessions, la même offre réservée par la première : `send_one` de la seconde retourne `"deja_en_cours"`,
   rien n'est envoyé, rien n'est modifié.
4. **Annulée entre-temps** : deux offres échues ; pendant l'envoi de la première, une autre session met `auto_send_at = None` sur la
   seconde : elle ne part pas. Même chose si elle est passée `REJECTED`.
5. **Enregistré avant de notifier** : au moment où `notify` reçoit « ✅ », une autre session lit déjà `APPLIED` ; même contrôle pour
   l'envoi en erreur (`send_log` « Erreur… », `send_started_at` nul).
6. **Base libre pendant l'envoi** : pendant `mailer.send`, une autre connexion à la base de test (`sqlite3.connect(..., timeout=0)`
   sur le fichier de `app.db.engine.url`) réussit un `BEGIN IMMEDIATE` puis `ROLLBACK`. Même contrôle pendant l'appel réseau du
   **2e** élément pour `link_employer_drafts` (`direct_apply` remplacé), `run_inbox` (`classify` remplacé), `run_contacts`
   (`search_offer` remplacé par une fonction qui écrit `contact_info`) et `suivre_candidatures` (`get` injecté), et pendant
   `has_mail_from` d'une relance après une première relance annulée. Pour `run_spontaneous`, pendant `fetch_site` / `qualify` de
   la 2e cible (s'inspirer de `tests/test_spontanees.py`).
7. **Relance** : `mailer.send` qui coupe (`Coupure`) : pas de 2e relance au passage suivant ; `mailer.send` qui lève
   `RuntimeError` : `followup_at` redevient nul.
8. **Erreur d'enregistrement après envoi** : `suivi.record_sent` lève : aucune notification « ⛔ Envoi automatique impossible »,
   et le passage suivant ne renvoie rien.
9. `send_stalled` faux quand `send_started_at` est renseigné ; `POST /offers/{id}/send` ne lance rien dans ce cas.
10. Démarrage : `reprise_envois` ignore une réservation plus récente que `avant`.

Chaque test nettoie ce qu'il crée ou utilise des offres à lui, pour ne pas dépendre de l'ordre (base de test partagée).

## Contrôle
`.venv\Scripts\python.exe -m pytest -q tests/test_envois_surs.py tests/test_autopilot.py tests/test_envoi_direct.py tests/test_envoi_regles.py tests/test_reponses_relances.py tests/test_spontanees.py tests/test_runtime.py tests/test_captcha_rafale.py tests/test_executor.py tests/test_agent4_erreurs.py`
