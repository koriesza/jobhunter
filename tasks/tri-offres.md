# Lot 3 — tri-offres : stages, jobs étudiants et compétences

Fichiers à toucher, et seulement eux :
- `app/type_contrat.py` (nouveau)
- `app/agents/workday.py` (nouveau)
- `app/agents/scorer.py`, `app/agents/enrich.py`, `app/agents/sourcer.py`
- `app/ats.py`, `app/api/main.py` (seulement `_missing_skills`)
- `app/migration.py` (seulement `migrer_criteres`)
- `config/criteres.example.yaml`, `config/criteres.yaml`, `tests/criteres_test.yaml` (seulement la liste `exclusions_titre`)
- `tests/fixtures/workday_stage_bdf.json` (nouveau), `tests/test_tri_offres.py` (nouveau)

## 1. Stages détectés hors du titre

### Constat (vérifié)
L'offre 304 « Automatisation IA de process en Cybersécurité H/F » (Banque de France) vient de Jooble : extrait de
313 caractères, `contract_type` vide, `apply_url` = https://bdf.wd103.myworkdayjobs.com/recrutement-banque-de-france/job/PARIS/Automatisation-IA-de-process-en-Cyberscurit-H-F_JR101806.
L'annonce complète, lisible sans navigateur via l'API publique de Workday
(`https://bdf.wd103.myworkdayjobs.com/wday/cxs/bdf/recrutement-banque-de-france/job/PARIS/Automatisation-IA-de-process-en-Cyberscurit-H-F_JR101806`,
en-tête `Accept: application/json`), contient `jobPostingInfo.jobDescription` (HTML) avec « Type de recrutement : Stage »,
« Durée du stage : 5 à 6 mois », mais aussi « Pas d’alternance possible pour cette mission » ; `timeType` est vide.
JobHunter ne lit jamais Workday : l'annonce complète n'a jamais été récupérée.

### 1a. app/type_contrat.py (nouveau, sans dépendance réseau)

```python
def normaliser(contrat: str | None) -> str | None
    # champ structuré d'un ATS -> "Stage" | "Alternance" | None (inchangé sinon)
    # intern, internship, stage, stagiaire, praktikum, praktikant, trainee -> "Stage"
    # apprentice, apprenticeship, alternance, apprentissage, professionnalisation, dual studies, duales studium -> "Alternance"
def detecter(texte: str | None) -> tuple[str, str] | None
    # ("Stage" | "Alternance", extrait de 80 caractères max autour de l'indice) ou None
def exclu(type_: str, criteres: dict) -> bool
    # True si `type_` est refusé : présent dans contrat.refuses (comparaison normalisée, ex. « Stage de fin d'études »
    # contient « stage »), OU si l'un de ses mots (Stage : stage, stagiaire, internship, intern ;
    # Alternance : alternance, alternant, apprenti, apprentissage) est dans exclusions_titre.
```

`detecter` : texte normalisé (minuscules, sans accents, apostrophes typographiques -> ', espaces insécables et
`‎` supprimés). Indices FORTS seulement : un mot isolé ne suffit jamais (une annonce de CDI parle souvent de
« stage », « maître de stage », « alternants à encadrer »).
- Stage :
  - libellé + valeur : `(type de (contrat|poste|recrutement|emploi)|contrat|nature du contrat|contract type|employment type|job type|type d'emploi)\s*:\s*(stage|internship|intern|stagiaire|praktikum)`
  - `duree du stage`, `objet du stage`, `objectifs? du stage`, `sujet de stage`, `offre de stage`, `stage de fin d'etudes`,
    `stage de \d+( a \d+)? mois`, `convention de stage`, `gratification de stage`, `rapport de stage`, `stage conventionne`
  - anglais : `this internship`, `internship (position|program|programme|offer|duration|period)`, `duration of the internship`,
    `\d+[- ]month internship`
  - allemand : `pflichtpraktikum`, `praktikumsdauer`, `im rahmen (eines|deines|ihres) praktikums`
- Alternance :
  - libellé + valeur avec `(alternance|apprentissage|apprenticeship|contrat de professionnalisation)`
  - `contrat d'apprentissage`, `contrat de professionnalisation`, `rythme (d'alternance|ecole ?/ ?entreprise)`, `en alternance`,
    `apprenticeship (position|program|programme)`
- Négation : un indice est ignoré si les 25 caractères qui le précèdent contiennent `pas d'`, `pas de`, `aucun`, `aucune`,
  `non `, `ni `, `sans `, `not `, `no ` (ex. « Pas d’alternance possible »).
- NE PAS utiliser seuls : « durée : 6 mois », « 6 mois » (c'est aussi un CDD), « intern » seul, « stage » seul.
- Si plusieurs types sont détectés, renvoyer le premier trouvé dans l'ordre Stage, Alternance.

### 1b. Filtre dur du Scorer (app/agents/scorer.py)

Dans `hard_filters`, après la vérification `contrat_refuse(offer.contract_type)` :
- `contrat_refuse` compare désormais aussi `type_contrat.normaliser(contrat)` (« Intern » de Lever = « Stage »).
- puis `d = type_contrat.detecter(f"{offer.contract_type or ''}\n{offer.description or ''}")` ; si `d` et
  `type_contrat.exclu(d[0], self.c)` → `return f"Contrat refusé ({d[0]} d'après l'annonce : « {d[1]} »)"`.
Après l'appel au LLM (là où `offer.contract_type = offer.contract_type or ie.contrat`) : si le contrat ainsi rempli
est refusé (`contrat_refuse` ou `exclu(normaliser(...))`), l'offre est rejetée comme par un filtre dur (même mécanisme
que les autres rejets après LLM dans ce fichier : regarde comment `post_filters` renvoie une raison et réutilise-le).

### 1c. Lecture Workday (app/agents/workday.py, nouveau) et branchement dans enrich.py

```python
def cxs_url(url: str) -> str | None
    # https://{tenant}.wdN.myworkdayjobs.com/[{locale}/]{site}/job/{reste} ->
    # https://{tenant}.wdN.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{reste}
    # locale facultative du type fr-FR / en-US ; requête et fragment retirés ; None si ce n'est pas une URL d'offre Workday
def lire(url: str, client: httpx.Client | None = None) -> dict | None
    # GET cxs_url(url), Accept: application/json, timeout 20 s ; None si erreur HTTP/JSON.
    # Renvoie des champs d'offre : {"description": texte (HTML -> texte, balises de bloc -> retours à la ligne),
    #   "title", "location", "contract_type": normaliser(timeType) ou None si vide, "apply_url": url d'origine}
class WorkdayReader:
    def applies(self, offer) -> bool   # apply_url ou url sur *.myworkdayjobs.com, et dedup.is_partial(offer.description)
    def complete(self, offer) -> str   # lire() puis dedup.merge(offer, champs) ; "introuvable" si rien
```
N'utilise que `httpx` (déjà dans requirements). Pas de navigateur, pas de Firecrawl.

`enrich.enrich_offer` : après la recherche chez l'employeur (`_from_employer`) et AVANT Firecrawl, si le résultat est
« introuvable » et que `workday.WorkdayReader().applies(offer)`, essaie `complete(offer)`. Un `WorkdayReader` est créé une
fois dans `enrich_partial_offers` et passé à `enrich_offer` (nouveau paramètre `workday=None`, comme `public`).
Le résultat « renoter » fait repasser l'offre dans le pipeline (déjà géré), donc par le filtre dur 1b.

### 1d. Fixture
`tests/fixtures/workday_stage_bdf.json` : une réponse CXS réduite inspirée de cette offre (pas une copie intégrale) :
`{"jobPostingInfo": {"title": "Automatisation IA de process en Cybersécurité H/F", "location": "PARIS", "timeType": "",
"jobDescription": "<p>Type de recrutement : ‎ Stage ‎</p><p>L’objet du stage consiste à étudier la faisabilité
d’automatiser des process de cybersécurité à l’aide d’agents IA.</p><p>Durée du stage : 5 à 6 mois à temps plein.
Pas d’alternance possible pour cette mission.</p>", ...}}` (ajoute 2-3 paragraphes neutres de missions pour dépasser 300 caractères).

## 2. Compétences composées (app/ats.py, app/api/main.py)

Dans `app/ats.py` :
- `EQUIVALENCES` : liste de groupes de termes équivalents (normalisés avec `_norm`), facile à compléter :
  `[{"ia", "ai", "intelligence artificielle", "artificial intelligence"}, {"crm", "gestion de la relation client", "customer relationship management"},
    {"tpe/pme", "tpe-pme", "tpe et pme", "pme/tpe"}, {"b2b", "business to business"}, {"saas", "software as a service"}]`.
- `parties(term) -> list[str]` : `_norm` puis découpe sur `/`, `-`, `&`, `+`, `,`, et les mots ` et `, ` and `, ` ou ` ;
  renvoie [] s'il n'y a qu'une partie.
- `proven_in_profile(term, corpus_norm, competences=None)` : vrai si (dans cet ordre)
  1. le test actuel (terme ou traduction mot à mot) réussit ;
  2. un équivalent du terme (même groupe d'`EQUIVALENCES`) réussit le test actuel ;
  3. le terme a ≥ 2 `parties` et CHACUNE est prouvée par 1 ou 2 (ex. « TPE/PME », « TPE-PME » avec « TPE » et « PME » dans le profil) ;
  4. le terme est fait de 2 ou 3 mots séparés par des espaces (« B2B SaaS ») et CHAQUE mot (ou son équivalent) est
     exactement une entrée de `competences` (liste des compétences du profil, normalisées). On exige une entrée de la liste,
     pas un mot n'importe où, sinon « gestion de projet » serait couvert par n'importe quel texte contenant ces mots.
  `competences` = `profile.all_skills()` ; ajoute `profile_skills(profile) -> set[str]` qui les normalise.
- Le Scorer (bloc « Preuve mécanique » vers la ligne 283) : passe `competences` ; et pour un mot-clé que le LLM a marqué
  ABSENT mais que `proven_in_profile` prouve, mets `present_dans_profil = True` et `preuve_profil = "competences"`.

Dans `app/api/main.py`, `_missing_skills` : écarte aussi les termes que `proven_in_profile(t, corpus, competences)` prouve
(corpus et compétences calculés une fois par appel avec `get_profile()` ; en cas d'erreur de profil, comportement actuel).
Ainsi les offres déjà notées n'affichent plus « B2B SaaS » manquant sans être renotées.

## 3. « Working student »

- `exclusions_titre` : ajoute `working student` juste après `werkstudent` dans `config/criteres.example.yaml`,
  `config/criteres.yaml` et `tests/criteres_test.yaml` (sans toucher au reste de ces fichiers ; `config/criteres.yaml` est
  le fichier réel de l'utilisateur : modifie seulement cette ligne, garde ses commentaires et son ordre).
  `matching.norm` transforme déjà `-` et les parenthèses en espaces : « working-student » et « (working student) » sont couverts.
- `app/agents/sourcer.py`, `_LANGUE_TITRE` : remplace `\bwerkstudent` par `\bwerkstudent|\bworking[\s-]?students?\b`.
- `app/migration.py`, `migrer_criteres` : si `werkstudent` est dans `exclusions_titre` et `working student` n'y est pas,
  ajoute `working student` juste après (même mécanisme `changes[...]` que les autres migrations de cette fonction) :
  les installations existantes le reçoivent au prochain démarrage.

## Tests (tests/test_tri_offres.py)

1. `type_contrat.detecter` : la description de la fixture → ("Stage", extrait contenant « stage ») ;
   « CDI. Vous encadrerez nos stagiaires et alternants. » → None ; « Pas d’alternance possible. » → None ;
   « Type de contrat : Alternance (rythme 3 semaines / 1 semaine) » → "Alternance" ; « 6-month internship in Berlin » → "Stage" ;
   « CDD de 6 mois » → None.
2. `normaliser("Intern")` == `normaliser("INTERNSHIP")` == "Stage" ; `normaliser("Full-time")` est None ou inchangé (pas "Stage").
3. Filtre dur : une `Offer` (titre de la 304, `contract_type=None`, description = texte de la fixture, location Paris) passée à
   `ScorerAgent(...).hard_filters` avec les critères de test (exclusions avec « stage ») → raison commençant par « Contrat refusé (Stage ».
   La même offre avec une description de CDI neutre → None (ou une autre raison sans rapport avec le contrat).
4. Workday : `cxs_url` sur l'URL de la 304 → l'URL CXS ci-dessus ; avec locale `/fr-FR/` → même résultat ;
   `lire()` avec un `httpx.Client(transport=httpx.MockTransport(...))` qui sert la fixture → description contenant « Durée du stage ».
5. Compétences : profil (MasterProfile minimal ou celui des tests) avec compétences « B2B », « SaaS », « TPE », « PME », « IA » :
   `proven_in_profile` vrai pour « B2B SaaS », « TPE/PME », « TPE-PME », « AI » ; faux pour « Gestion de projet agile » si le profil
   ne contient pas ces mots en entrée de compétences ; faux pour « B2C SaaS ».
6. Titre : `title_excluded("Working Student Marketing (m/w/d)", criteres_de_test)` est vrai, ainsi que
   « Marketing Intern - Working-Student » et « Growth (Working Student) » ; le Scorer rejette aussi « Working Student Marketing (m/w/d) ».
7. Migration : un criteres.yaml temporaire avec `exclusions_titre: [stage, werkstudent]` → après `migrer_criteres()`,
   `[stage, werkstudent, working student]`.

Critère final : `.venv\Scripts\python.exe -m pytest -q` passe en entier (596 tests avant ce lot).

## Reste à faire (essai 2) — le premier passage s'est arrêté à la limite de tours

DÉJÀ FAIT, ne pas refaire : app/type_contrat.py, app/agents/workday.py, app/agents/enrich.py, app/agents/scorer.py,
app/agents/sourcer.py (_LANGUE_TITRE), app/ats.py (EQUIVALENCES, parties, profile_skills, proven_in_profile).

Corrections à faire dans `app/type_contrat.py` (indices trop larges : ils rejetteraient des CDI) :
- retire `stage de fin d'etudes` et `stage de \d+(?: a \d+)? mois` de `_STAGE_INDICES` (« vous avez réalisé un stage de
  fin d'études / un stage de 6 mois » figure dans les prérequis de CDI juniors) ;
- dans `_ALTERNANCE_INDICES`, remplace `en alternance` par `(?:poste|contrat|formation|recrutement|mission|offre) en alternance`
  (« vous encadrerez deux personnes en alternance » ne doit pas être rejeté).

À FAIRE, dans cet ordre, sans relire tout le dépôt :
1. `app/api/main.py`, `_missing_skills` : écarter aussi les termes prouvés par
   `proven_in_profile(t, corpus, competences)` (corpus = `profile_corpus(get_profile())`, competences = `profile_skills(get_profile())`,
   calculés une fois par appel ; en cas d'exception sur le profil, comportement actuel).
2. `app/migration.py`, `migrer_criteres` : ajout de `working student` après `werkstudent` (voir section 3).
3. `exclusions_titre` : ligne `working student` après `werkstudent` dans `config/criteres.example.yaml`, `config/criteres.yaml`,
   `tests/criteres_test.yaml` (une ligne ajoutée, rien d'autre ; même indentation que la ligne werkstudent).
4. `tests/fixtures/workday_stage_bdf.json` puis `tests/test_tri_offres.py` (les 7 tests de la section Tests, plus :
   « Vous avez réalisé un stage de fin d'études de 6 mois. CDI. » → None, et
   « Vous encadrerez deux personnes en alternance. » → None).
5. Lance `.venv\Scripts\python.exe -m pytest -q tests/test_tri_offres.py`, corrige, puis la suite complète.

## Complément (essai 3, nouvelle demande validée) — garde-fou au remplissage, lecteur Workday retiré

Constat : Workday répond HTTP 429 au User-Agent de JobHunter ; le lecteur `app/agents/workday.py` ne marche donc pas en
réel. On ne contourne pas ce blocage (pas de User-Agent de navigateur). À la place : la page de candidature, déjà ouverte
dans Chromium par l'exécuteur, est lue avant tout remplissage.

Fichiers de ce complément, et seulement eux :
`app/agents/executor.py`, `app/agents/autopilot.py`, `app/agents/enrich.py`, `app/agents/workday.py` (supprimé),
`tests/test_tri_offres.py`, `tests/test_executor.py` (ajout de tests seulement).

1. Retirer le lecteur Workday :
   - supprime `app/agents/workday.py` ;
   - `app/agents/enrich.py` : retire l'import `workday`, le paramètre `workday=None` d'`enrich_offer`, le bloc qui l'utilise,
     le `wd = workday.WorkdayReader()` et `workday=wd` dans `enrich_partial_offers` (retour exact au code d'avant pour ce fichier) ;
   - `tests/test_tri_offres.py` : retire `test_cxs_url`, `test_lire_avec_fixture`, l'import `workday`, `URL_CXS`
     (garde la fixture JSON : elle sert aux tests de `detecter`).

2. `app/agents/executor.py` :
   - `FillReport` : nouveau champ `contrat_detecte: Optional[str] = None` (ex. « Stage : durée du stage : 5 à 6 mois… »),
     ajouté à `as_dict()`.
   - nouvelle fonction `contrat_refuse_sur_page(page, criteres: dict) -> Optional[str]` :
     attend `page.wait_for_load_state("networkidle", timeout=8000)` dans un try/except (les pages Workday se remplissent en
     JavaScript), lit `page.inner_text("body", timeout=5000)` (try/except : texte vide si échec), puis
     `d = type_contrat.detecter(texte)` ; renvoie `f"{d[0]} : {d[1]}"` si `d` et `type_contrat.exclu(d[0], criteres)`, sinon None.
   - `fill_and_wait` : nouveau paramètre `criteres: Optional[dict] = None`. S'il est fourni, appelle
     `contrat_refuse_sur_page` (a) juste après `page.goto(url, ...)`, AVANT `adapter.open_form(page)` (la description est sur la
     page de l'offre, pas forcément sur celle du formulaire), et (b) dans la branche Jooble, après être arrivé chez l'employeur
     (après `adapter = pick_adapter(page.url)`), avant le second `open_form`. Si l'un renvoie un texte :
     `report = FillReport(contrat_detecte=texte, blocked=[f"contrat refusé d'après la page de l'offre ({texte})"])`,
     `ctx.close()`, et `return "contrat_refuse", report, None`. Rien n'est rempli, aucune capture.
     Ajoute « contrat_refuse » à la liste des issues dans la docstring.
3. `executor.run_for_offer` : passe `criteres=load_criteres()` à `fill_and_wait`. Si `outcome == "contrat_refuse"` :
   `offer.application.filled_at = None`, `offer.application.send_log = "Non envoyée : " + report.blocked[0]`,
   `offer.set_status(OfferStatus.REJECTED, f"Contrat refusé d'après la page de candidature ({report.contrat_detecte})", force=True)`,
   et `notify(f"⛔ Candidature arrêtée : {title} — {company}\nLa page de l'offre indique un contrat que tu refuses ({report.contrat_detecte}). "
   f"L'offre est passée en Rejetées.\n{offer_link(offer_id)}")`.
4. `autopilot.send_by_form` : passe `criteres=c_criteres` (= `load_criteres()`) à `fill_and_wait`. `send_one` : si
   `outcome == "contrat_refuse"` → `a.auto_send_at = None`, `a.send_log = "Non envoyée : " + raisons`,
   `offer.set_status(OfferStatus.REJECTED, "Contrat refusé d'après la page de candidature (...)", force=True)`,
   notification « ⛔ Candidature arrêtée … passée en Rejetées » (pas le message « Pour finir : clique Remplir le formulaire »).
   `send_by_form` renvoie `report.as_dict()` : lis `report.get("contrat_detecte")`.
5. Tests :
   - `tests/test_executor.py` (ou `test_tri_offres.py`) : `contrat_refuse_sur_page` avec un faux objet page (méthodes
     `wait_for_load_state` et `inner_text`) servant le texte de la fixture → texte commençant par « Stage » ; avec un texte de CDI → None ;
     avec des critères sans « stage » dans exclusions_titre ni contrat.refuses → None.
   - `fill_and_wait` avec Playwright headless sur une page locale (`file://` d'un HTML temporaire contenant « Type de recrutement : Stage »
     et un formulaire), `criteres` = critères de test, `mode="auto"` → issue "contrat_refuse" et `report.filled` vide. Inspire-toi de
     `tests/test_answerer.py` (qui lance déjà `fill_and_wait` en headless) ; si Chromium manque, `pytest.skip` comme lui.
   - `autopilot.send_one` avec `send_by_form` monkeypatché pour renvoyer `("contrat_refuse", {"blocked": [...], "contrat_detecte": "Stage : ..."}, None)`
     → offre REJECTED, `auto_send_at` None, notification contenant « Candidature arrêtée ».

Lance `.venv\Scripts\python.exe -m pytest -q` en entier à la fin (604 tests avant ce complément, moins les 2 tests Workday retirés).
