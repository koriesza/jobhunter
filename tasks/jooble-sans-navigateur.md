# Jooble : ne plus ouvrir le navigateur sur une page Jooble

## Problème
Jooble bloque le navigateur automatisé de JobHunter (vérification Cloudflare qui tourne en boucle, même quand
l'utilisateur coche la case), et son lien « Postuler » (`/away/<id>`) répond « offre fermée » à tout visiteur
automatique. Remplir une offre Jooble sans lien employeur (`apply_url` vide, donc `url` = page Jooble) est
donc impossible : le navigateur s'ouvre pour rien.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py` (fonction `run_for_offer` uniquement)
- `tests/test_jooble_sans_navigateur.py` (nouveau)

Ne pas toucher à `JoobleAdapter`, `skip_jooble_popup`, `pick_adapter` ni `fill_and_wait`.

## Comportement attendu dans `run_for_offer` (app/agents/executor.py)
Juste après le bloc `if ats == "email" or (email_to and not url): ... return "email_draft"` et **avant** de créer
`poll`, `on_ready`, etc. :

1. Si `"jooble." in (url or "").lower()` (l'offre n'a pas de lien employeur et pointe vers Jooble) :
   - importer **dans la fonction** : `from app.agents import autopilot` puis appeler `autopilot.find_direct_form(offer)`
     (appel via le module, pour que les tests puissent le remplacer avec `monkeypatch.setattr(autopilot, "find_direct_form", …)`),
     dans un `with session_scope() as db:` en rechargeant `offer = db.get(Offer, offer_id)`.
     Entourer l'appel d'un `try/except Exception` (log `info`, considéré comme « rien trouvé »).
   - **Trouvé** (dict avec `apply_url` non vide) : dans la même session, `offer.apply_url = found["apply_url"]`,
     `offer.ats_type = found.get("ats_type")` ; puis `url, ats = found["apply_url"], found.get("ats_type")`.
     Log info « Offre %s : formulaire de l'employeur trouvé (%s) au lieu de Jooble ». Puis on continue
     normalement (le remplissage s'ouvre sur le site de l'employeur).
   - **Rien trouvé** : ne PAS appeler `fill_and_wait`. Dans une session :
     `offer.application.send_log = JOOBLE_MANUEL` et `offer.application.filled_at = None`, avec la constante de module
     `JOOBLE_MANUEL = ("À envoyer toi-même : Jooble bloque le remplissage automatique (vérification anti-robot). "
     "Ouvre l'offre dans ton navigateur habituel, clique « Postuler » puis « Passer pour l'instant » si une fenêtre "
     "d'abonnement s'affiche, et joins le CV et la lettre.")`.
     Puis `notify(f"🖐️ À envoyer toi-même : {title} — {company}\nJooble bloque le remplissage automatique : ouvre "
     f"l'offre dans ton navigateur.\nPostuler : {url}\nCV et lettre : {offer_link(offer_id)}")`,
     `print(...)` d'une ligne équivalente, et `return "jooble_manuel"`. Le statut de l'offre ne change pas (reste APPROVED).
2. Les offres non Jooble ne changent pas de comportement.

## Tests (tests/test_jooble_sans_navigateur.py)
S'inspirer de `tests/test_executor.py` : `from tests.test_api import _seed`, `init_db()`, `SessionLocal`, offre passée
au statut APPROVED avec `o.set_status(OfferStatus.APPROVED)`. Mettre `o.url = "https://fr.jooble.org/desc/-123?ckey=x"`,
`o.apply_url = None`, `o.ats_type = None`, `o.contact_email = None`.
Remplacer `app.notify.notify` par une fonction qui ajoute le texte à une liste (comme test_executor), et
`app.agents.executor.fill_and_wait` par un faux qui enregistre ses arguments et renvoie
`("cancelled", FillReport(), None)` (`FillReport` vient de app.agents.executor). Aucun navigateur, aucun réseau.
1. `test_jooble_employeur_trouve` : `find_direct_form` remplacé par `lambda offer: {"apply_url": "https://jobs.lever.co/kerlab/1", "ats_type": "lever"}`.
   `run_for_offer(oid)` appelle `fill_and_wait` une fois avec comme premier argument `https://jobs.lever.co/kerlab/1`
   et `ats_type="lever"` ; en base, `apply_url` et `ats_type` de l'offre sont mis à jour.
2. `test_jooble_rien_trouve` : `find_direct_form` renvoie `None`. `run_for_offer(oid) == "jooble_manuel"`,
   `fill_and_wait` n'est jamais appelé, `application.send_log` commence par « À envoyer toi-même : Jooble »,
   une notification contient l'URL Jooble, et l'offre est toujours APPROVED.
3. `test_jooble_recherche_en_panne` : `find_direct_form` lève `RuntimeError` → même résultat que le test 2.
4. `pytest` complet doit passer (aucune régression).
