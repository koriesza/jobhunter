# Recruteur mieux ciblé + email professionnel via Monid

Deux ajouts aux pistes de contact (`app/agents/contacts.py`), avec la clé Monid déjà en place, offres gratuites seulement.
Style du projet : français, commentaires courts, pas de nouvelle dépendance, pas de migration de base (tout est dans le
JSON `Offer.contact_info`). **Toujours réaffecter** `offer.contact_info` avec un nouveau dict (copie des listes et
dicts modifiés) : une modification sur place du JSON n'est pas enregistrée par SQLAlchemy.

Fichiers à toucher : `app/agents/contacts.py`, `app/worker/tasks.py`, `app/api/main.py`, `app/api/templates/offer.html`,
`app/api/templates/wiki.html`, `app/mailer.py`, `app/agents/autopilot.py`, `app/agents/executor.py`,
`docs/TECHNIQUE.md`, `tests/test_contacts.py`. Aucun autre.

## A. Recherche LinkedIn ciblée (`LinkedinFinder._from_sft`)
1. 1er appel : `run("sft", "/free/linkedin/search", body={"company": <entreprise>, "title": "Talent Acquisition", "location": "France"})`.
2. Si ce 1er appel ne donne aucun profil retenu (liste vide, profils d'autres entreprises, ou `monid.MonidError` simple :
   404 = personne), 2e appel comme aujourd'hui : `body={"company": <entreprise>}`.
   `MonidStop` et `MonidRateLimit` ne sont pas rattrapés ici : ils remontent à `profiles()` comme aujourd'hui.
   (Ce sont des sous-classes de `MonidError` : les laisser passer avant le `except MonidError`.)
3. Si le 1er appel donne au moins un profil, pas de 2e appel. Filtrage et tri inchangés (extraire l'analyse des
   personnes dans une petite fonction commune aux deux appels).

## B. Email professionnel d'une personne trouvée sur LinkedIn
Jamais automatique : seulement au clic, une personne à la fois. Ni `run_contacts` ni `search_offer` ne l'appellent.

### contacts.py
- `NATURE_MONID = "monid"`.
- `find_work_email(db, offer, url, client=None, sleep=time.sleep) -> str` : cherche l'email du profil `url`, qui doit
  figurer dans `pistes["linkedin"]` de l'offre (sinon `ValueError`). Appel :
  `MonidClient(clé).run("sft", "/free/people/enrich", body={"url": url})`.
  Réponse réelle : `{"email": "x@aircall.io", "verified": true, "employer": {"name": null, "domain": "aircall.io"}}`.
  `employer.name` est souvent null. 404 (aucun email) arrive en `MonidError`.
  Renvoie et enregistre l'état dans `email_etat` du profil LinkedIn concerné :
  - `"trouvee"` : adresse ajoutée à `pistes["emails"]` (sans doublon, comparaison en minuscules) :
    `{"email", "nature": "monid", "nom", "role": <poste du profil>, "page": <url LinkedIn>, "verifiee": bool, "trouve_le": iso}`.
    Si l'adresse est déjà dans la liste, ne pas l'ajouter ni changer l'entrée existante.
  - `"introuvable"` : réponse sans email valide, ou `MonidError` dont le message contient « HTTP 404 ».
  - `"autre_entreprise"` : adresse écartée, elle n'est pas rattachée à l'entreprise de l'offre (règle ci-dessous).
  - `"opposee"` : `decideurs.is_opposed(adresse, domain=, prenom=, nom=)` est vrai (domaine = `spontaneous.root_domain`
    du domaine de l'adresse ; prénom = 1er mot du nom, nom = le reste) ; adresse non enregistrée.
  - `"quota"` : `MonidRateLimit`. `"erreur"` : `MonidStop`, autre `MonidError`, erreur réseau, ou clé absente.
  Ne lève pas d'exception pour ces cas. `email_etat` est toujours écrit, jamais laissé à `"en_cours"`.
  Relire `offer.contact_info` juste avant d'écrire (`db.refresh(offer)` après l'appel réseau, qui dure jusqu'à 2 min).
  Si le profil a disparu des pistes entre-temps (effacé), ne rien enregistrer.
- Règle « même entreprise » `_same_company(addr, employer_name, offer, site)` : False si `_company_host(addr)` est None
  (messagerie personnelle, plateforme) ; True si `root_domain` de l'adresse == `root_domain` du site vérifié
  (`pistes["site"]`) ; True si la 1re partie de ce domaine, sans tirets, == `company_key(offer.company)` sans espaces ;
  True si `employer_name` est renseigné et `_names_company(employer_name, offer.company)` ; sinon False.
- `mark_email_search(offer, url) -> None` : met `email_etat = "en_cours"` et `email_le` (iso) sur le profil
  (`ValueError` si l'url n'est pas dans les pistes ou si une recherche est déjà `"en_cours"` depuis moins de 5 minutes).
- `search_offer` (« Chercher à nouveau ») garde les adresses `nature == "monid"` déjà trouvées : elles sont ajoutées
  après les nouvelles, sans doublon.
- Conservation : `purge_old_profiles` efface aussi, pour les offres abandonnées, les emails `monid` ; et une nouvelle
  `purge_unused_work_emails(db, days)` retire des `pistes["emails"]` les adresses `monid` dont `trouve_le` a plus de
  `days` jours et qui ne sont pas `offer.contact_email` (toutes offres). Appelée dans `run_contacts` comme l'autre purge,
  avec `conservation_jours`. Elle renvoie le nombre d'offres modifiées, ajouté au retour de `run_contacts`.
- `transparency_ps(offer, lang) -> str` : si `offer.contact_email` correspond (minuscules) à une adresse `monid` des
  pistes, la phrase ci-dessous ; sinon `""`.
  fr : « PS : j'ai trouvé votre adresse professionnelle grâce à un service de recherche de contacts (Monid), à partir de
  votre profil LinkedIn public. Si vous préférez ne pas être contacté(e), répondez simplement « stop » : je ne vous
  réécrirai pas. »
  en : `PS: I found your work email address through a contact search service (Monid), based on your public LinkedIn
  profile. If you would rather not be contacted, simply reply "stop" and I will not write again.`
- Mettre à jour la docstring du module (recherche ciblée, email au clic, purge).

### Envoi de l'email
- `mailer.candidature_body` : `ps` est aujourd'hui ignoré quand `complete=False`. L'ajouter aussi dans ce cas, après la
  signature, comme pour `complete=True`. Docstring à jour.
- `autopilot.send_by_email` et `executor.py` (variable `ps`, vers la ligne 1046) :
  `ps = (letter_json or {}).get("ps") or transparency_ps(offer, langue)`. Calculé à l'envoi, car l'adresse peut être
  choisie après la rédaction. Dans executor.py, le calculer à l'intérieur du `with session_scope()`.

### tasks.py
`work_email_for_contact(offer_id: int, url: str) -> str` (`@task`), sur le modèle de `contacts_for_offer`.

### main.py
- `POST /offers/{offer_id}/email-contact` (champ de formulaire `url`) : `_get`, refuse (`ValueError`, message clair) si la
  clé Monid est absente (`get_settings().monid_api_key`) ou si l'offre n'est pas SCORED / DRAFT_READY / APPROVED ou déjà
  envoyée (même test que `use_found_address`) ; `mark_email_search`, `s.commit()`, puis `.delay(offer_id, url)` ; si le
  lancement lève une exception, journaliser et remettre `email_etat` à `"erreur"` ; retour `_back(offer_id)`.
- `use_found_address` : refuser aussi une adresse opposée (`decideurs.is_opposed(email)`), message
  « Cette personne a demandé à ne plus être contactée. ».
- Fonction globale de template `monid_ready()` -> bool (clé Monid renseignée), sur le modèle de `_linkedin_links`.
- Fonction globale de template `transparency_ps(o)` -> `contacts.transparency_ps(o, o.application.langue if o.application else "fr")`.

### offer.html (section « Contacts »)
- Liste des emails, cas `e.nature == 'monid'` :
  « {{ nom }} ({{ role }}), trouvée via Monid, vérifiée » ou « …, trouvée via Monid, non vérifiée : elle peut revenir en
  erreur », puis le lien « source » existant. Le bouton « Utiliser cette adresse pour postuler » reste le même.
  Le message « Aucune adresse publiée trouvée… » ne dépend que de `pistes.emails` vide : inchangé.
- Pour chaque profil LinkedIn, après le poste, si `monid_ready()` et offre encore modifiable (même condition que le bouton
  « Utiliser cette adresse ») :
  - `email_etat` absent, `quota` ou `erreur` : petit formulaire en ligne (`btn btn-sm btn-quiet`, même style que les
    autres) vers `/offers/{{ o.id }}/email-contact` avec `url` caché, bouton « Chercher son email ».
    Pour `quota`, texte avant le bouton : « limite gratuite atteinte, réessaie demain » ; pour `erreur` : « recherche
    impossible, réessaie ».
  - `en_cours` : « recherche de l'email en cours (jusqu'à 2 minutes) : recharge la page », avec le même bouton libellé
    « Relancer » seulement si `email_le` a plus de 5 minutes (calcul côté serveur : globale `email_search_stale(p)`).
  - `trouvee` : « email trouvé » ; `introuvable` : « aucun email trouvé » ; `autre_entreprise` : « email trouvé chez une
    autre entreprise, écarté » ; `opposee` : « a demandé à ne plus être contacté ».
- Le bouton doit avoir un nom accessible distinct par personne (`aria-label="Chercher l'email de {{ p.nom }}"`).
- Sous le champ « Message court » (DRAFT_READY), la ligne « Ajouté après ta signature » s'affiche aussi pour
  `transparency_ps(o)` quand `letter_json.ps` est vide.

### Documentation
- `wiki.html` (« Pistes de contact ») et `docs/TECHNIQUE.md` : deux ou trois phrases : recruteur en France cherché
  d'abord ; « Chercher son email » au clic, via Monid (gratuit, 30 par jour), jamais automatique ; adresse écartée si elle
  n'est pas celle de l'entreprise ; l'email envoyé dit d'où vient l'adresse et propose « stop » ; effacée au bout de
  30 jours si elle ne sert pas.

## Tests (tests/test_contacts.py), sans réseau, avec `FakeMonid`
Adapter les tests existants au 1er appel ciblé (nombre et corps des appels sft), sans affaiblir ce qu'ils vérifient.
Nouveaux :
1. appel ciblé avec résultat -> un seul appel sft, au corps exact ; ciblé en 404 -> 2e appel par entreprise seule ;
   429 sur le ciblé -> pas de 2e appel sft, étape coupée.
2. email trouvé (domaine du site) -> ajouté avec `verifiee` True puis False selon la réponse ; `contact_email` inchangé.
3. autre domaine -> `autre_entreprise`, rien d'ajouté ; gmail.com -> idem ; domaine `kerlab.io` sans site -> accepté.
4. 404 -> `introuvable` ; 429 -> `quota` ; 402 -> `erreur` ; personne ou adresse opposée -> `opposee`, rien d'ajouté.
5. url absente des pistes -> `ValueError` et aucun appel.
6. `run_contacts` n'appelle jamais `/free/people/enrich`.
7. « Chercher à nouveau » garde une adresse monid ; purge : vieille adresse inutilisée retirée, adresse utilisée gardée.
8. `transparency_ps` : phrase fr / en si l'adresse monid est utilisée, vide pour une adresse générique ;
   `candidature_body(..., complete=False, ps="PS…")` finit par le PS ; `send_by_email` met le PS dans le corps
   (simuler `mailer.send`).
9. Pages : la fiche montre « Chercher son email » avec clé et pas sans clé ; POST avec une url inconnue -> >= 400 ; POST
   valide -> 303 et état `en_cours` ; « Utiliser cette adresse » refuse une adresse opposée.
Les oppositions s'écrivent dans `data_dir/oppositions.json` : utiliser `monkeypatch` pour ne jamais toucher au vrai fichier.
`pytest` complet doit passer (838 tests avant ce changement).
