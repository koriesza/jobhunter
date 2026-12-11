# Page « Statistiques » : candidatures, refus, entretiens par jour / semaine / mois

Nouvelle page `/statistiques` du tableau de bord. Elle ne fait que LIRE la base : aucune colonne ajoutée, aucun
statut modifié. Tout est calculé en Python et rendu côté serveur (Jinja2) ; la page marche sans JavaScript.

## Fichiers
- Créer `app/statistiques.py` (calculs), `app/api/statistiques_web.py` (route), `app/api/templates/statistiques.html`,
  `tests/test_statistiques.py`.
- Modifier `app/api/main.py` (2 lignes : inclure le routeur), `app/api/templates/base.html` (1 ligne : lien du menu),
  `app/api/templates/ui.css` (ajout à la FIN du fichier uniquement).
- Ne toucher à aucun autre fichier. Style du dépôt : commentaires et docstrings en français, lignes ≤ 120 caractères.

## 1. `app/statistiques.py`

Réutiliser `PARIS` et `SENT_STATUSES` de `app.suivi`. Toutes les dates affichées sont des `date` à l'heure de Paris :
`def jour_paris(d: Optional[datetime]) -> Optional[date]` (None → None ; datetime sans fuseau → considéré UTC).

### Données
```python
@dataclass(frozen=True)
class Candidature:
    offer_id: int
    source: str
    statut: OfferStatus
    envoyee: date
    accuse: Optional[date] = None      # 1er accusé de réception reçu
    entretien: Optional[date] = None   # entretien (ou test, ou proposition) obtenu
    refus: Optional[date] = None       # refus de l'employeur
    relance: Optional[date] = None
    delai_reponse: Optional[int] = None   # jours entre l'envoi et la 1re réponse (refus ou entretien)

@dataclass(frozen=True)
class Donnees:
    candidatures: list[Candidature]
    offres_trouvees: list[date]        # une date par offre (Offer.scraped_at)
```

`collecter(s: Session) -> Donnees`. Ne charge que les colonnes utiles (`select(Offer.id, Offer.source, …)`), pas les
objets `Offer` entiers (descriptions lourdes). Une candidature = une offre dont `status` ∈ `SENT_STATUSES` et dont
`Application.applied_at` n'est pas vide. Pour chacune :
- `envoyee` = `applied_at` ; `relance` = `followup_at`.
- `accuse` = plus ancien `received_at` (à défaut `processed_at`) de ses `InboxMessage` de catégorie `accuse_reception`.
- `refus` : seulement si `status == EMPLOYER_REJECTED`. Premier trouvé parmi : le plus récent `received_at` (à défaut
  `processed_at`) de ses `InboxMessage` de catégorie `refus` ; le plus récent `StatusHistory.at` avec
  `to_status == EMPLOYER_REJECTED` et `from_status != EMPLOYER_REJECTED` ; `response_at` ; `applied_at`.
- `entretien` : seulement si `status` ∈ {INTERVIEW, EMPLOYER_REJECTED}. C'est le PREMIER `StatusHistory.at` avec
  `to_status == INTERVIEW` postérieur au DERNIER passage à `APPLIED` (un entretien annulé par erreur de clic repasse à
  APPLIED et ne compte donc plus). Si rien trouvé et `status == INTERVIEW` : `response_at`, sinon `applied_at`.
  Si rien trouvé et `status == EMPLOYER_REJECTED` : None (refus sans entretien).
- `delai_reponse` : None si ni refus ni entretien. Sinon `(min des dates non vides entre refus et entretien - envoyee).days`,
  jamais négatif (`max(0, …)`).
Lire `StatusHistory` et `InboxMessage` en une requête chacun (filtrés sur les ids des candidatures), pas une par offre.

### Périodes
```python
PAR = {"jour": "Par jour", "semaine": "Par semaine", "mois": "Par mois"}
FENETRE = {"jour": (14, 30), "semaine": (8, 26), "mois": (6, 24)}   # (minimum, maximum) de périodes affichées
```
- `debut_periode(d, par)` : le jour même / le lundi / le 1er du mois.
- `periode_precedente(debut, par)` : début de la période d'avant (attention au passage d'année pour les mois).
- `libelle_court(debut, par)` : jour et semaine → `"10/12"` (jj/mm) ; mois → `"déc. 26"`.
- `libelle_long(debut, par)` : jour → `"jeudi 10 décembre 2026"` ; semaine → `"semaine du 7 au 13 décembre 2026"`, à
  cheval sur deux mois → `"semaine du 30 novembre au 6 décembre 2026"` (année = celle du dernier jour) ;
  mois → `"décembre 2026"`. Le 1er du mois s'écrit « 1er ». Noms français écrits en dur dans le module
  (PAS de `locale` : les noms dépendraient de Windows). Abréviations des mois : janv., févr., mars, avr., mai, juin,
  juil., août, sept., oct., nov., déc.

### Compteurs
Mesures, dans cet ordre : `MESURES = [("envoyees", "Candidatures envoyées"), ("accuses", "Accusés de réception"),
("entretiens", "Entretiens obtenus"), ("refus", "Refus reçus"), ("relances", "Relances envoyées"),
("trouvees", "Offres trouvées")]`.
Chaque mesure compte l'ÉVÉNEMENT à SA date (un refus reçu le 11 pour une candidature envoyée le 7 compte le 11).

- `compter(d: Donnees, debut: Optional[date], fin: Optional[date]) -> dict[str, int]` : nombre d'événements par mesure
  avec `debut <= date <= fin` (bornes incluses ; None = pas de borne).
- `resume(d, aujourdhui: date) -> list[dict]` : une ligne par mesure :
  `{"cle", "libelle", "jour", "jour_avant", "semaine", "semaine_avant", "mois", "mois_avant", "total"}`.
  `jour` = aujourd'hui, `jour_avant` = hier ; `semaine` = depuis lundi, `semaine_avant` = semaine précédente entière ;
  `mois` = depuis le 1er, `mois_avant` = mois précédent entier ; `total` = depuis le début.
- `evolution(d, par, aujourdhui) -> list[dict]` : périodes consécutives, de la plus ancienne à celle d'aujourd'hui
  (comprise), une entrée par période : `{"debut": date, "court": str, "long": str, "en_cours": bool, **compter(…)}`.
  Nombre de périodes = de la période de la 1re candidature jusqu'à aujourd'hui, borné entre `FENETRE[par][0]` et
  `FENETRE[par][1]` (aucune candidature → le minimum). `par` inconnu → ValueError.
- `bilan(d) -> dict` : `{"total", "attente", "entretiens", "refus", "reponses", "taux_reponse", "taux_entretien",
  "delai_median"}`. État ACTUEL : `attente` = statut APPLIED, `entretiens` = statut INTERVIEW, `refus` = statut
  EMPLOYER_REJECTED (leur somme vaut `total`). `reponses` = entretiens + refus. `taux_reponse` =
  `round(100 * reponses / total)`. `taux_entretien` = part des candidatures dont `entretien` n'est pas None (même
  refusées ensuite). `delai_median` = `round(statistics.median(...))` des `delai_reponse` non vides. Les trois derniers
  valent None quand il n'y a pas de quoi les calculer.
- `par_source(d) -> list[dict]` : `{"source", "libelle", "envoyees", "attente", "entretiens", "refus", "taux_reponse"}` par
  `source`, trié par `envoyees` décroissant puis libellé (mêmes définitions que `bilan`, statut actuel).
- `libelle_source(source: str) -> str` : dictionnaire
  {"manual": "Ajoutée à la main", "spontanee": "Candidature spontanée", "vie": "VIE (Business France)",
  "labonneboite": "La Bonne Boîte", "wttj": "Welcome to the Jungle", "france_travail": "France Travail", "apec": "APEC",
  "linkedin": "LinkedIn", "indeed": "Indeed", "hellowork": "HelloWork", "smartrecruiters": "SmartRecruiters"}.
  `alerte_xxx` → `"<libellé de xxx> (alerte email)"`. Inconnu → `source.replace("_", " ").capitalize()`.

## 2. `app/api/statistiques_web.py`
Modèle : `app/api/spontanees_web.py` (mêmes `_db()` et `_templates()`).
`GET /statistiques?par=jour` ; `par` absent ou inconnu → `"jour"`. `aujourdhui = jour_paris(utcnow())`.
Contexte du gabarit `statistiques.html` : `par`, `pars` (= `PAR`), `resume`, `evolution`, `bilan`, `sources`
(= `par_source`), `mesures` (= `MESURES`), `max_envoyees` et `max_reponses` (maximum sur `evolution` de `envoyees`, et
de `entretiens + refus` ; 1 au minimum, pour ne jamais diviser par zéro).
Routeur inclus dans `main.py` juste après celui des candidatures spontanées, même écriture
(`# noqa: E402  (onglet Statistiques)`).

## 3. Menu (`base.html`)
Dans `<nav class="topnav">`, après « Candidatures spontanées », même forme que les autres liens :
`<a href="/statistiques" …aria-current si le chemin commence par /statistiques…>Statistiques</a>`.

## 4. `statistiques.html`
Étend `base.html`, importe `macros.html as ui`, titre « Statistiques — JobHunter », même bloc `topbar` que
`spontanees.html` (« Toutes les offres »). Tutoiement. Contenu dans `<div class="stats">` :

1. `<div class="listbar"><h1>Statistiques</h1></div>`.
   Si `bilan.total == 0` : `<div class="panel empty">` avec `<strong>Aucune candidature envoyée pour l’instant</strong>`
   puis « Les chiffres apparaîtront ici dès ta première candidature. » et rien d'autre, sauf le tableau 2.
2. `<section class="stats-bloc">`, `<h2>En bref</h2>`, `<div class="table-wrap"><table class="stats-table">` :
   en-têtes `(vide, sr-only « Mesure »)`, « Aujourd’hui », « Cette semaine », « Ce mois-ci », « Depuis le début ».
   Une ligne par mesure de `resume` : `<th scope="row">libellé</th>`, puis pour chaque période
   `<td class="num"><b>valeur</b><span class="hint">hier : 24</span></td>` ; le texte gris est « hier : N »,
   « semaine dernière : N », « mois dernier : N ». Pas de texte gris dans « Depuis le début ».
   Une valeur à 0 porte l'attribut `data-zero` sur le `<td>`.
3. `<section class="stats-bloc" id="evolution">` : une ligne `stats-tete` avec `<h2>Évolution</h2>` et
   `<nav class="msg-filtres" aria-label="Choisir la période">` de 3 `<a class="chip" aria-pressed=…
   href="/statistiques?par=jour#evolution">`. Puis deux graphiques l'un sous l'autre puis le tableau :
   - `{% macro graphe(titre, periodes, series, max) %}` : `<figure class="panel graphe">`,
     `<figcaption>` avec `<h3>titre</h3>` et, seulement s'il y a 2 séries, une légende
     `<ul class="graphe-legende">` (`<li><i data-serie="entretiens"></i>Entretiens obtenus</li>`).
     Puis `<div class="graphe-defile"><div class="graphe-cols" role="img" aria-label="titre. Les chiffres sont dans le
     tableau « Détail » plus bas.">` et une colonne par période :
     `<div class="graphe-col" data-titre="{{ p.long }}" data-valeurs="24 candidatures envoyées">` (2 séries : valeurs
     séparées par ` · `, ex. `0 entretien obtenu · 2 refus reçus` ; accords singulier/pluriel corrects) contenant
     `<div class="graphe-pile">` : le total en haut `<span class="graphe-val num">24</span>` (absent si 0), puis un
     `<span class="graphe-barre" data-serie="…" style="--v: 24">` par série non nulle ; puis
     `<span class="graphe-x">10/12</span>`. La colonne de la période en cours porte `data-encours`.
     `graphe-cols` porte `style="--max: {{ max }}; --n: {{ periodes | length }}"`.
   - Graphique 1 : « Candidatures envoyées », série `envoyees`. Graphique 2 : « Réponses reçues », séries `entretiens`
     puis `refus`. Les deux ont exactement les mêmes périodes, donc des colonnes alignées.
   - `<h3>Détail</h3>` puis `<div class="table-wrap"><table class="stats-table">` : 1re colonne « Jour », « Semaine » ou
     « Mois » selon `par`, puis une colonne par mesure. Lignes de la plus RÉCENTE à la plus ancienne ; on saute les
     périodes dont toutes les mesures valent 0 ; première lettre du libellé long en majuscule ; « (en cours) » en gris
     pour la période en cours si `par` n'est pas `jour`. Aucune ligne → une ligne « Rien sur cette période. »
4. `<div class="stats-duo">` (2 colonnes) :
   - `<section class="panel">` `<h2>Où en sont tes candidatures <span class="meta">depuis le début</span></h2>` :
     une barre segmentée `<div class="stats-barre" role="img" aria-label="30 en attente, 0 entretien, 8 refus">` avec un
     `<span data-serie="attente|entretiens|refus" style="flex-grow: N">` par état non nul ; dessous une liste
     `<ul class="stats-etats">` : pastille `<i data-serie=…>`, libellé (« En attente de réponse », « Entretien »,
     « Refus »), nombre en gras, part en %. Puis `<dl class="stats-cles">` : « Taux de réponse » (`21 %`),
     « Taux d’entretien » (`0 %`), « Délai médian de réponse » (`3 jours`, `1 jour`, `le jour même` pour 0) ; « — » si None.
   - `<section class="panel">` `<h2>Par site <span class="meta">depuis le début</span></h2>` : `stats-table` avec
     Site, Envoyées, En attente, Entretiens, Refus, Taux de réponse.
   Cet étage n'est pas affiché si `bilan.total == 0`.
5. `<script>` (≤ 30 lignes, JS simple comme `ui.js`) : une bulle unique `<div class="graphe-bulle" hidden>` ajoutée au
   `body`, remplie par `textContent` (une `<b>` pour `data-valeurs`, un `<span>` pour `data-titre`) quand le pointeur
   survole une `.graphe-col`, en `position: fixed` près du pointeur et gardée dans la fenêtre ; cachée à la sortie.
   Jamais d'`innerHTML`.

## 5. Styles (fin de `ui.css`, sous un titre de commentaire « Statistiques »)
Uniquement les variables de rôle existantes (`--c-*`, `--s-*`, `--fs-*`, `--r-*`, `--st-*`) : le mode sombre et le thème
« verre » suivent tout seuls. Ne JAMAIS écrire `{` immédiatement suivi de `#` (Jinja).
- Couleurs des séries (`i`, barres, segments) : `[data-serie=envoyees]` → `--c-accent` ; `entretiens` → `--st-win-dot` ;
  `refus` → `--st-stop-dot` ; `attente` → `--c-border-strong`. Le texte garde les couleurs de texte.
- `.stats` : largeur max 1100px centrée ; `.stats-bloc` : marge basse `--s-6` ; `h2` en `--fs-16`.
- `.stats-table` : pleine largeur, `border-collapse`, cellules `--s-2 --s-3`, en-têtes de colonne comme `.offers th` (sans
  `sticky`), `th[scope=row]` aligné à gauche en graisse 500, `.num` aligné à droite en `tabular-nums` et sans retour à la
  ligne, `.hint` en dessous (`display:block`, `--fs-12`, `--c-text-muted`), `[data-zero] b` en `--c-text-muted` graisse 400.
  Les en-têtes des colonnes de nombres sont alignés à droite aussi.
- `.graphe + .graphe` : marge `--s-4`. `.graphe-defile` : `overflow-x: auto`. `.graphe-cols` : `display:grid;
  grid-template-columns: repeat(var(--n), minmax(34px, 1fr))`, ligne de base 1px `--c-border` sous les barres.
- `.graphe-pile` : hauteur 150px, colonne flex alignée en bas et centrée, `gap: 2px`. `.graphe-barre` : largeur
  `min(24px, 60%)`, hauteur `calc(var(--v) / var(--max) * 120px)`, `min-height: 3px`, `flex: none` ; seule la barre du
  HAUT de la pile a `border-radius: 4px 4px 0 0`.
- `.graphe-val` en `--fs-12` graisse 600 ; `.graphe-x` centré, `--fs-12`, `--c-text-muted` ; `[data-encours] .graphe-x` en
  `--c-text` graisse 600. Au survol d'une colonne : fond `--c-hover`.
- `.graphe-legende`, `.stats-etats` : listes sans puce ; pastilles `i` de 10px, rayon 3px.
- `.stats-barre` : flex, hauteur 8px, `gap: 2px`, bouts arrondis. `.stats-duo` : grille 2 colonnes, `gap: --s-4`, 1 colonne
  sous 860px, et `.panel + .panel` sans marge dedans. Un tableau trop large y défile (`overflow-x: auto`).
- `.graphe-bulle` : fond `--c-surface`, bordure, `--shadow-pop`, `--r-md`, `--fs-13`, `pointer-events: none`, `z-index: 60`.

## 6. Tests `tests/test_statistiques.py`
Fixtures de `tests/conftest.py` (`session`, base en mémoire) pour les calculs ; `TestClient(app)` + `init_db()` pour la page.
Dates fixes, jamais « maintenant » dans les calculs.
1. `jour_paris` : 2026-12-10 23:30 UTC → 11 décembre ; sans fuseau → UTC ; None → None.
2. `debut_periode` / `periode_precedente` : lundi, 1er du mois, passage janvier → décembre de l'année d'avant.
3. `libelle_long` : les trois formes, la semaine à cheval sur deux mois et le « 1er ».
4. `collecter` : une offre SCORED ou sans `applied_at` n'est pas comptée ; refus daté par l'email reçu et non par
   l'historique ; refus saisi à la main daté par l'historique ; entretien puis refus → les deux dates ; entretien annulé
   (INTERVIEW → APPLIED → EMPLOYER_REJECTED) → `entretien` None ; accusé = le plus ancien.
5. `resume` : aujourd'hui/hier, semaine/semaine d'avant, mois/mois d'avant, total.
6. `evolution` : nombre de périodes borné (min et max), périodes consécutives, la dernière contient aujourd'hui,
   la somme des `envoyees` est juste, `par` inconnu → ValueError.
7. `bilan` : base vide → taux et délai None ; cas normal ; attente + entretiens + refus = total.
8. `par_source` et `libelle_source` (tri, « alerte_apec », source inconnue).
9. Page : `/statistiques`, `?par=semaine`, `?par=mois`, `?par=nimporte` → 200 ; le lien « Statistiques » est dans le menu
   avec `aria-current="page"` ; le bon `chip` a `aria-pressed="true"`.

## Critères de réussite
- `.venv/Scripts/python -m pytest -q` passe en entier.
- Seuls les 7 fichiers listés sont créés ou modifiés.
