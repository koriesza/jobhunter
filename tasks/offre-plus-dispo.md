# Fiche offre : « Plus disponible » et « Supprimer »

## Problème
Certaines offres (souvent Jooble) restent dans JobHunter alors que le site répond « offre plus disponible ».
Jooble bloque les robots : on ne peut pas le vérifier automatiquement. L'utilisateur doit pouvoir, depuis la fiche :
- signaler l'offre comme plus disponible (elle sort de la liste mais reste en base, pour ne pas être re-scrapée) ;
- ou la supprimer complètement.

## Fichiers à toucher (et rien d'autre)
- `app/api/main.py` (deux nouvelles routes, à placer juste après la route `reject`)
- `app/api/templates/offer.html` (bloc `<p class="offer-links">` de l'en-tête uniquement)
- `tests/test_offre_plus_dispo.py` (nouveau)

## Comportement attendu
### Route `POST /offers/{offer_id}/plus-dispo`
- `o = _get(s, offer_id)` ; importer `from app.agents.enrich import CLOSED_NOTE`.
- Si `o.status` est `APPLIED`, `INTERVIEW` ou `EMPLOYER_REJECTED` : ne rien changer (candidature déjà partie).
- Sinon, si `o.status != OfferStatus.REJECTED` : `o.set_status(OfferStatus.REJECTED, CLOSED_NOTE + " — signalée par toi", force=True)`.
- Retour : `return _back()` (redirection 303 vers `/`).

### Route `POST /offers/{offer_id}/supprimer`
- `o = _get(s, offer_id)` puis `s.delete(o)` (les cascades du modèle suppriment score, candidature, historique).
- Pas de `s.commit()` : la dépendance `db` commite elle-même (comme pour les autres routes).
- Retour : `return _back()`.

### Fiche (`offer.html`, dans `<p class="offer-links">`, après les liens existants)
- Si le statut n'est pas `APPLIED`, `INTERVIEW` ni `EMPLOYER_REJECTED` et pas déjà `REJECTED` :
  `<form method="post" action="/offers/{{ o.id }}/plus-dispo" style="display:inline"><button class="btn btn-sm btn-quiet"
  title="Le site indique que l'offre n'est plus en ligne">{{ ui.icon('x') }}Plus disponible</button></form>`
- Toujours :
  `<form method="post" action="/offers/{{ o.id }}/supprimer" style="display:inline" onsubmit="return confirm('Supprimer définitivement cette offre ?')"><button class="btn btn-sm btn-danger">Supprimer</button></form>`

## Tests (tests/test_offre_plus_dispo.py)
Utiliser `from tests.test_api import _seed` (offre en `DRAFT_READY`), `TestClient(app)`, `SessionLocal`.
1. `test_plus_dispo` : `POST /offers/{oid}/plus-dispo` (follow_redirects=False) → 303 ; en base l'offre est `REJECTED`
   et la dernière ligne d'historique contient « plus en ligne ».
2. `test_plus_dispo_ignore_si_envoyee` : passer l'offre en `APPLIED` (`set_status(..., force=True)`), poster → statut inchangé.
3. `test_supprimer` : `POST /offers/{oid}/supprimer` → 303 ; `SessionLocal().get(Offer, oid) is None` ;
   `GET /offers/{oid}` → 404.
4. `test_boutons_sur_la_fiche` : `GET /offers/{oid}` contient `/plus-dispo` et `/supprimer`.
5. `pytest` complet passe.
