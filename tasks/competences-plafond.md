# Section « Compétences » : annonces plafonnées à 65, vérification des compétences, notes reprises

Quand plus de la moitié des exigences critiques d'une annonce ne sont pas prouvées par le profil, la note est plafonnée
à 65 (`ScorerAgent.compute_total`, `explain` dans `app/agents/scorer.py`). Nouvelle page `/competences` : elle liste ces
annonces, propose les compétences manquantes à valider (« Je l'ai » / « Je ne l'ai pas »), puis, à la fin, ajoute les
compétences validées au profil et reprend les notes de TOUTES les annonces concernées, quel que soit leur statut.
Le recalcul est fait en Python, SANS appel à l'IA, et ne change JAMAIS le statut d'une annonce.

## Fichiers
- Créer `app/competences_plafond.py`, `app/api/competences_web.py`, `app/api/templates/competences.html`,
  `tests/test_competences_plafond.py`.
- Modifier `app/api/main.py` (2 lignes : inclure le routeur, après celui des statistiques), `app/api/templates/base.html`
  (1 ligne : lien « Compétences » dans `topnav`, juste avant « Statistiques »), `app/api/templates/ui.css` (ajout à la
  FIN seulement), `app/api/templates/wiki.html` (1 court paragraphe après celui qui décrit les plafonds de note).
- Aucun autre fichier. Français, lignes ≤ 120 caractères, même style que `app/statistiques.py` / `statistiques_web.py`.

## 1. `app/competences_plafond.py`

- `cle(terme) -> str` : clé qui regroupe les écritures d'une même compétence. `_norm` de `app.ats` ; premier (tri
  alphabétique) de `_equivalents(...)` ; chaque mot traduit par `EN_FR` (le mot, sinon son `_stem`, sinon inchangé) puis
  passé dans `_stem` ; mots joints par une espace. Exemples : « KPI » = « KPIs », « AI » = « IA »,
  « Partnerships » = « partenariats ».
- `hors_competence(terme) -> bool` : langues (`is_language_term`), diplômes et années d'expérience (bac, bac +5, master en
  tête, mba, bts, diplôme, école, « 5 ans », years, degree), intitulés de poste (mots entiers sur le texte normalisé :
  manager, owner, engineer, ingenieur, responsable, directeur, directrice, director, consultant, consultante, developer,
  developpeur, specialist, specialiste, officer, founder, hacker, marketer, associate, analyst, assistant, alternant,
  stagiaire, « head of », « chef de », « charge de/d'/(e) de ») et termes de plus de 60 caractères. MAIS les outils
  « tag manager », « ad manager », « ads manager », « campaign manager », « business manager » restent des compétences,
  ainsi que « scrum master ».
- `class Profil` (dataclass) : `corpus`, `competences` (`profile_skills`), `cles` (ensemble des `cle` de `all_skills()`).
  `profil_actuel(en_plus: Iterable[str] = ()) -> Profil` lit `get_profile()` ; `en_plus` : termes validés pas encore
  écrits dans le profil (ajoutés au corpus, aux compétences et aux clés).
- `prouve(terme, profil) -> bool` : `not hors_competence(terme)` et (`cle(terme) in profil.cles` ou
  `proven_composite(terme, profil.corpus, profil.competences)`).

### Annonces plafonnées
`@dataclass Plafonnee` : `offer_id, titre, entreprise, statut (OfferStatus), note (explain["en_base"]), sans_plafond
(explain["brut"]), manquants (list[str], termes critiques absents), critiques (int, nombre de critiques)`.
`plafonnees(s) -> list[Plafonnee]` : annonces dont `explain(score, poids)` n'est pas None et où le plafond de 65 est celui
qui décide : la liste `plafonds` n'est pas vide et son plus petit `max` vaut 65. Tri : `sans_plafond` décroissant, puis
`offer_id` décroissant. Requête : seulement les colonnes utiles (Offer.id, title, company, status, Score.total, breakdown,
ats_keywords), pas les objets entiers ; `explain` accepte une ligne de résultat (mêmes noms d'attributs) ; lire les
critères une seule fois et passer `poids` à chaque `explain`.

### Compétences proposées
`@dataclass Proposition` : `cle, terme` (l'écriture la plus fréquente, à égalité la première rencontrée), `annonces` (int,
annonces plafonnées qui la demandent en critique), `exemples` (3 `Plafonnee` au plus), `utilite` (float).
`propositions(liste, profil, decidees: set[str]) -> list[Proposition]` : pour chaque annonce plafonnée, termes critiques
absents, sans `hors_competence`, sans `prouve`, sans clé déjà décidée ; une même clé compte une fois par annonce.
`besoin = max(1, (nombre de critiques absents non prouvés) - critiques // 2)` = nombre de compétences à valider pour lever
le plafond ; `utilite` = somme des `1 / besoin`. Ignorer une annonce dont les absents non prouvés sont déjà ≤ la moitié.
Tri : utilité décroissante, annonces décroissantes, clé.

### Choix enregistrés
Fichier `get_settings().data_dir / "competences_verifiees.json"` :
`{"oui": {cle: terme}, "non": {cle: terme}, "dernier": null | {...}}`. « oui » = validées, en attente de la fin de la
vérification. `lire_choix()` (fichier absent ou illisible → vide) ; `enregistrer(decisions: dict[str, tuple[str, str]])`
(clé → (terme, "oui"|"non"), remplace l'ancien choix) ; `oublier(cle)`. Écriture atomique (fichier temporaire +
`os.replace`), UTF-8.

### Reprise des notes
`recalculer(s, profil, simuler=False) -> list[dict]` : pour TOUTES les annonces notées, tous statuts confondus. Une annonce
est concernée si au moins un mot-clé (toute importance) avec `present_dans_profil` faux est `prouve`. Ignorer celles où
`explain` rend None (filtre dur, candidature spontanée). Pour chaque annonce concernée :
1. ces mots-clés passent à `present_dans_profil=True, preuve_profil="competences"` (NOUVELLE liste affectée à
   `score.ats_keywords` : jamais de modification en place, SQLAlchemy ne la verrait pas) ;
2. si au moins un mot CRITIQUE est concerné : dans `breakdown["competences_stack"]` (nouveau dict `breakdown` affecté), on
   garde la note d'origine de l'IA dans `note_ia` et sa justification dans `justification_ia` (seulement si absentes : un
   second passage ne les écrase pas), on cumule les termes dans `ajoutees` (liste sans doublon), et
   `note = min(10, int(note_ia + 10 * len(ajoutees) / nb_critiques + 0.5))`, jamais inférieure à la note actuelle.
   (Barème du Scorer : cette note est la part des compétences exigées que le profil prouve.)
   `justification = justification_ia + " Note relevée de X à Y : compétences validées (a, b)."` (sans cette phrase si X = Y) ;
3. `score.total = max(note actuelle, explain(score, poids)["calcule"])` : valider une compétence ne fait jamais baisser
   une note, même si les poids ont changé depuis ;
4. ni le statut, ni l'historique, ni `hard_filter_reason`, ni la candidature ne changent.
Retour : `[{"id", "avant", "apres"}]` (note totale avant / après). `simuler=True` : aucun objet modifié, même retour.
Idempotent : un second appel renvoie `[]`.

`terminer(s) -> dict` : 1. `reglages.add_competences(termes des « oui »)` ; 2. `recalculer(s, profil_actuel())` ;
3. `s.commit()` ; 4. puis seulement vider « oui » et écrire `dernier = {"le": iso UTC, "ajoutees": [...], "revues": n,
"montees": nombre avec apres > avant, "seuil": nombre avec avant < seuil <= apres}`. Retourne `dernier`.

`a_rediger(s) -> list[Offer]` : annonces passées au-dessus du seuil grâce au recalcul : `status == REJECTED`,
`application is None`, `dedup.auto_rejected(o)`, pas de `hard_filter_reason`, `total >= seuil_acceptation`,
`breakdown["competences_stack"]` contient `ajoutees`, date limite (`deadline`) absente ou future. Tri par note
décroissante. Une annonce rejetée à la main n'y est jamais.

`rediger(s, ids) -> list[int]` : parmi `ids`, seulement celles de `a_rediger(s)` ; `set_status(SCORED,
"compétences validées : candidature à rédiger", force=True)` ; `s.commit()` ; retourne les ids.

## 2. `app/api/competences_web.py` (APIRouter, `_db` et `_templates` comme `statistiques_web.py`)
Constante `LOT = 20`. Les formulaires sont lus par une dépendance `async def _form(request) -> FormData`, les routes
restent synchrones (`def`).
- `GET /competences?debut=0&message=` : page. `debut` borné (négatif → 0 ; au-delà de la liste → 0). « oui » en attente pris
  en compte via `profil_actuel(en_plus=...)`. `a_reprendre = len(recalculer(s, profil, simuler=True))`.
- `POST /competences/suite` : enregistre les choix du lot, redirige (303) vers
  `/competences?debut=<debut + nombre de propositions du lot restées sans réponse>#verifier`.
- `POST /competences/terminer` : enregistre les choix du lot puis `terminer(s)` ; redirige vers
  `/competences?message=repris#resultat`.
- `POST /competences/revoir` (champ `cle`) : `oublier`, redirige vers `/competences#verifier`.
- `POST /competences/rediger` (champs `offre` répétés) : `rediger`, puis pour chaque id `write_draft.delay(oid, force=True)`
  (import dans la fonction, depuis `app.worker.tasks`) ; redirige vers `/competences?message=redaction&n=<n>#resultat`.
Champs du lot : boutons radio `name="choix:<cle>"`, valeur `oui` ou `non` ; champ caché `lot` répété (la clé de chaque
proposition affichée) ; champ caché `debut`. N'accepter QUE les clés présentes dans les propositions actuelles : le terme
enregistré vient du serveur, jamais du formulaire.

## 3. `competences.html`
Étend `base.html`, importe `macros.html`, reprend les classes existantes (`listbar`, `callout`, `panel`, `table-wrap`,
`stats-table`, `chip`, `btn`, `save-bar`, `hint`, `empty`, `ui.score`, `ui.status`). Marche sans JavaScript. Ordre :
1. `h1` « Compétences » et une phrase : « N annonces sont bloquées à 65 parce que plus de la moitié de leurs exigences
   critiques manquent dans ton profil. »
2. `#resultat` (si `dernier`) : callout `done` « Notes reprises : R annonces revues, M ont monté, S passent le seuil de T. »
   et les compétences ajoutées (30 au plus, puis « et N autres »). Si `a_rediger` n'est pas vide : panneau « Au-dessus du
   seuil maintenant », formulaire vers `/competences/rediger`, une case cochée par défaut par annonce (note, lien vers la
   fiche, entreprise), bouton « Rédiger les candidatures cochées », texte : « Rien ne part tant que tu ne cliques pas.
   Ensuite, elles suivent le circuit habituel. »
3. `#verifier` : panneau « Compétences à vérifier », « Coche seulement ce que tu pourrais défendre en entretien : les
   compétences validées s'ajoutent à ton profil et peuvent apparaître sur tes CV. Sans réponse, la compétence te sera
   reproposée. » Une ligne par proposition dans un `fieldset` (`legend` = terme), « demandée par N annonces bloquées »
   + liens vers les exemples, deux radios « Je l'ai » / « Je ne l'ai pas ». Barre `save-bar` : bouton « Enregistrer et voir
   les suivantes » (`formaction="/competences/suite"`, seulement s'il reste des propositions après ce lot) et bouton
   principal « Terminer et reprendre les notes » (`/competences/terminer`). Compteur « Lot de A à B sur N ».
   S'il n'y a plus de proposition mais des « oui » en attente ou `a_reprendre > 0` : garder le bouton « Terminer et
   reprendre les notes ». Sinon, état vide.
4. Choix déjà faits : « Validées, en attente » (si non vide) et `<details>` « Compétences écartées (N) » ; chaque élément
   est une puce avec un bouton « Revoir ».
5. Tableau « Annonces bloquées à 65 » : note, note sans plafond, annonce (lien `/offers/<id>`) + entreprise, « 8 sur 12 »
   exigences manquantes, statut. 20 premières visibles, le reste dans un `<details>`.
Précision sous les compétences à vérifier : « Les langues, diplômes et intitulés de poste ne sont pas proposés ici. »
Accessibilité : `fieldset`/`legend`, radios natifs cliquables par leur libellé, focus visible, rien de dit par la seule
couleur. CSS : préfixe `.comp-`, uniquement les variables existantes, lisible à 375 px de large.

## 4. Tests (`tests/test_competences_plafond.py`)
Base : fixture `session`, `profil_actuel` sur le profil d'exemple (copier `config/profil_maitre.json` avant et le
restaurer après tout test qui y écrit, puis `get_profile.cache_clear()`), fichier de choix supprimé avant chaque test.
- `cle` et `hors_competence` (exemples ci-dessus, « Google Tag Manager » gardé, « Growth Manager » et « bac +5 » écartés).
- `plafonnees` : plafond 65 effectif seulement (ni brut ≤ 65, ni plafond 50 ou 40, ni filtre dur).
- `propositions` : regroupement des écritures, tri par utilité, choix déjà faits absents.
- `recalculer` : plafond levé, note recalculée exacte, annonces APPLIED / DRAFT_READY / REJECTED / EMPLOYER_REJECTED toutes
  reprises avec statut et historique inchangés ; modification relue depuis la base après `commit` + `expire_all` ;
  `simuler` ne change rien ; second passage vide ; deux passages d'une compétence = un passage de deux compétences ;
  annonce sans la compétence inchangée.
- `terminer`, `a_rediger` (rejet manuel exclu, date limite passée exclue), `rediger` (ids étrangers ignorés).
- Routes via `TestClient` : page 200 (vide et remplie), lot enregistré, clé inconnue ignorée, terme HTML échappé, lien dans
  le menu, redirections 303, `write_draft.delay` remplacé par un faux et appelé seulement par « rediger ».
