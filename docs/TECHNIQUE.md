# JobHunter : documentation technique

Quatre agents qui ne se parlent qu'à travers la base de données. Chaque offre avance d'un statut
à l'autre, et rien n'est envoyé sans deux validations de ta part.

```
             ┌──────── JobHunter (un seul programme, en arrière-plan) ────────────┐
 Sources ──▶ │ Agent 1 Sourcer ─▶ SCRAPED                                          │
 (alertes,   │                      │                                              │
 7 ATS,      │ Agent 2 Scorer   ─▶ SCORED ──(score < seuil / filtre dur)──▶ REJECTED│
 pages       │                      │                                              │
 carrières,  │ Agent 3 Rédacteur ─▶ DRAFT_READY ──▶ notif Discord/Telegram/email   │
 spontanées) │                      │                                              │
             │ Dashboard            ◀─┘  ① tu relis CV/lettre/message, tu APPROUVES│
             │ Planning : alertes, pilote, réponses, relances, compte rendu        │
             └──────────────────────┬──────────────────────────────────────────────┘
                                    │ APPROVED      base : data\jobhunter.db (SQLite)
             ┌──────────────────────▼──────────────────────────────────────────────┐
             │ Email ou formulaire (pilote) / Agent 4 : Chromium visible, tu cliques│
             └──────────────────────────────────────────────────────▶ APPLIED      ┘
```

Pas de Docker : un environnement Python (`.venv`), Chromium et un fichier SQLite. JobHunter est un programme
de bureau : sa propre fenêtre, une icône près de l'horloge et des notifications Windows. Il démarre avec Windows
(icône seulement) et continue de travailler fenêtre fermée.

## Installation (nouvel utilisateur)

Il te faut Windows 10 ou 11, environ 1 Go libre et Internet pendant l'installation. Pas de Docker.

1. Récupère JobHunter, au choix :
   * **`JobHunter-Setup.exe`** (page [Releases](https://github.com/koriesza/jobhunter/releases)) : double-clic, il
     installe tout dans ton dossier utilisateur et crée l'icône du bureau. Windows peut afficher « Windows a protégé
     votre ordinateur » (programme non signé) : « Informations complémentaires » → « Exécuter quand même » ;
   * **GitHub** : bouton « Code » → « Download ZIP » (ou `git clone`), puis dézippe **hors de OneDrive**
     (par exemple `C:\jobhunter`) et double-clique sur **`installer.bat`**.
2. L'installation (3 à 5 min) installe Python dans `.venv` (via [uv](https://docs.astral.sh/uv/), sans toucher au
   reste du PC) et Chromium, crée `.env`, `config\criteres.yaml` et `config\profil_maitre.json` à partir des
   exemples, prépare la base `data\jobhunter.db`, passe les tests, crée l'icône du bureau et le lancement au
   démarrage de Windows, puis ouvre le dashboard. Tout est journalisé dans `setup.log`.
   **Ancienne version avec Docker** : tes offres et candidatures sont transférées automatiquement dans la nouvelle
   base, puis les anciens conteneurs sont supprimés (leur base reste dans Docker, au cas où).
3. Au premier lancement, l'**assistant de démarrage** (http://localhost:8765/bienvenue) te guide :
   fonctionnalités, clé d'IA (facultative : sans elle, JobHunter collecte seulement), ce que tu cherches,
   tes sources d'offres (Gmail, alertes LinkedIn / Indeed / Welcome to the Jungle / HelloWork / APEC à créer en un clic,
   redirection depuis une autre boîte, bouton « Vérifier mes alertes », entreprises visées, notifications), puis ton profil (nom, prénom, date de naissance,
   contact, titre, langues, centres d'intérêt, permis, puis ton parcours à partir de ton CV ou de tes mots).
   Il liste ce qui manque encore pour un CV complet.

Tes données perso (`.env`, `config\criteres.yaml`, `config\profil_maitre.json`, `data\`) restent sur ton PC :
elles ne sont jamais envoyées sur GitHub (`.gitignore`) et ne sont pas touchées par les mises à jour.

**Mettre à jour** : JobHunter vérifie chaque jour s'il existe une nouvelle version. Si oui, un bandeau
« JobHunter X est disponible » et une notification te préviennent : clique sur **« Mettre à jour maintenant »**.
Il télécharge le Setup de la release, vérifie son empreinte, se ferme, s'installe (nouvelles bibliothèques
comprises) et se rouvre, en 1 à 3 minutes, sans toucher à tes données. Réglages → Avancé → « Version » pour
vérifier à la main. Installation faite avec git : `mettre_a_jour.bat`.

**Publier une nouvelle version** (développeur) : publie d'abord le code, puis double-clic sur
`installateur\publier_version.bat`. Il demande le numéro (ex. 2.3.1) et ouvre le Bloc-notes pour les nouveautés,
enregistre la version, construit `JobHunter-Setup.exe` (installe NSIS la première fois) et crée la release
GitHub. Les JobHunter installés la proposent dans la journée.

**Ensuite, tout se règle dans le dashboard.** Le menu en haut à droite (ta photo ou tes initiales) mène à
**Mon profil** (http://localhost:8765/profil : identité, photo, expériences et réalisations) et **Ma recherche**
(http://localhost:8765/recherche : postes, lieux, contrats, salaire). L'onglet **« Réglages »** garde le reste :
fonctionnalités, poids de notation, sources, pilote automatique, clés API, Gmail et notifications, plus un éditeur brut de `criteres.yaml` / `profil_maitre.json` et la restauration
des 30 dernières versions (`data/sauvegardes_reglages`). Les changements sont pris en compte sans redémarrage :
`.env`, `criteres.yaml` et le profil sont relus dès qu'ils changent. Boutons « Tester l'IA / Gmail / notification ».

Raccourcis : `demo_agent4.bat` (démo sur le formulaire local), `agent4_offres_approuvees.bat` (offres validées).

## Choisir ses fonctionnalités

Premier onglet des Réglages : **Fonctionnalités**. Chacun active seulement ce dont il a besoin, sans redémarrer :

| Fonctionnalité | Coupée, ça donne |
|---|---|
| Alertes emploi par email (Gmail) | Gmail n'est plus lu |
| Veille des pages carrières (7 h 40) | seules les alertes et les imports à la main apportent des offres |
| Rédaction du CV et de la lettre | les offres qualifiées attendent ; bouton « Rédiger le CV et la lettre » sur leur fiche |
| Réponses aux questions des formulaires | les questions libres te reviennent |
| Pilote automatique | rien ne part sans ton clic |
| Notifications | tout reste sur le dashboard |

La notation des offres par l'IA reste toujours active. Exemple : pour une simple veille triée, garde les alertes
et/ou les pages carrières et coupe la rédaction et le pilote automatique.

## Lancer, arrêter, dépanner

| Fichier | Rôle |
|---|---|
| `JobHunter.exe` (icône du bureau) | ouvre la fenêtre JobHunter ; lance le moteur s'il ne tourne pas |
| icône près de l'horloge | clic : ouvrir · clic droit : ouvrir dans le navigateur, **Quitter JobHunter** |
| `demarrer.bat` | comme `JobHunter.exe` ; `--navigateur` pour un onglet du navigateur, `--cache` sans fenêtre |
| `arreter.bat` · `redemarrer.bat` | arrête ou relance JobHunter |
| `installer.bat` | installation ou réparation (ne touche pas à tes données) |
| bandeau « Mettre à jour » | nouvelle version en un clic (installation par le Setup) |
| `mettre_a_jour.bat` | installation suivie avec git : dernière version, nouvelles bibliothèques, relance |
| `installateur\publier_version.bat` | développeur : publie une nouvelle version (Setup + release GitHub) |
| `agent4_offres_approuvees.bat` | Agent 4 : Chromium visible, pré-remplit les offres validées, tu cliques Envoyer |

Journaux : `data\jobhunter.log` (programme), `setup.log` (installation).

En ligne de commande (PowerShell, dans le dossier) :

```powershell
.venv\Scripts\python -m app.run                      # JobHunter avec les journaux à l'écran
.venv\Scripts\python scripts\fill_form_demo.py       # démo de l'Agent 4 (rien n'est envoyé)
.venv\Scripts\python -m app.agents.executor --next    # Agent 4 sur les offres approuvées
.venv\Scripts\python scripts\run_pipeline.py --file data\offre.txt --title "Growth Manager" --company "Kerlab" --location "Rennes"
.venv\Scripts\python -m pytest -q                     # tests (IA simulée, aucun appel réseau)
```

## Ce qui garantit des sorties fiables

| Couche | Où | Effet |
|---|---|---|
| Mode JSON natif du fournisseur | `app/llm.py` | Mistral et OpenAI (ChatGPT) `json_object`, Gemini `responseMimeType`, Claude outil forcé, Ollama `format=schema` |
| Schéma Pydantic strict | `app/schemas.py` | `extra="forbid"`, bornes, `Literal` : tout écart = rejet |
| Validateurs métier | `scorer.py`, `writer.py` | Preuves du profil existantes, mots-clés présents dans l'offre, **aucun chiffre absent des sources**, compétences ⊂ profil, toutes les expériences présentes, expressions interdites |
| Boucle de correction | `LLMClient.complete_json` | L'erreur exacte est renvoyée au modèle, 3 essais max, puis `LLMError` (tâche réessaie plus tard) |
| Score calculé en Python | `ScorerAgent.compute_total` | Le LLM donne 6 sous-notes ; les poids et les vetos sont dans `criteres.yaml` |

Vetos : métier inadapté (≤ 3/10), plafonné à 50 ; lieu impossible, plafonné à 40 ; plus de la moitié
des exigences critiques non prouvées, plafonné à 65.

## Fournisseurs LLM

`LLM_PROVIDER` dans `.env` : `mistral` (défaut, bon en français), `gemini`, `openai` (ChatGPT, clé `OPENAI_API_KEY`, payant à l'usage), `anthropic`, `ollama` (local, gratuit).
Deux modèles : un modèle léger pour le scoring (volume), un modèle fort pour la rédaction. Vérifie les noms de
modèles disponibles sur ton compte (ils changent souvent).

## Alertes email et pilote automatique

**Alertes** (`app/agents/alerts.py`) : crée des alertes emploi sur LinkedIn, Welcome to the Jungle, Indeed,
France Travail, HelloWork, APEC. Toutes les 2 heures (7 h - 21 h), JobHunter lit ces emails dans ton Gmail
(lecture seule), extrait les liens d'offres, ouvre chaque fiche publique une fois et en lit la description
structurée (schema.org JobPosting). Les pages Indeed ne sont jamais ouvertes depuis ton PC (blocage de l'adresse IP) :
l'annonce est cherchée chez l'employeur, puis, en option (`alertes_email.firecrawl`, clé `FIRECRAWL_API_KEY`),
lue par Firecrawl (firecrawl.dev, 1 000 pages gratuites par mois) pour les offres qui passent les filtres ;
même chose pour les extraits Jooble (page « desc » de l'offre).
Indeed interdit la lecture automatique de ses pages dans ses conditions d'utilisation : option coupée par défaut.
Réglages : section `alertes_email` de `criteres.yaml`.

**Pistes de contact** (`app/agents/contacts.py`, section `contacts`) : pour chaque offre qualifiée, l'adresse publiée
sur le site de l'entreprise, deux recherches LinkedIn prêtes à ouvrir et, en option (`linkedin_auto`), 1 à 3 profils
publics qui nomment l'entreprise via Monid (gratuit : recruteur en France cherché d'abord, puis entreprise seule),
Firecrawl en secours. Sur chaque profil, « Chercher son email » lance au clic (jamais automatiquement) une recherche
d'email professionnel via Monid (gratuit, 30 par jour), écartée si elle n'est pas celle de l'entreprise ou en cas
d'opposition. Une adresse trouvée ne sert qu'après ton clic « Utiliser cette adresse » : l'email envoyé dit d'où vient
l'adresse et propose « stop », et toute adresse inutilisée est effacée au bout de 30 jours.

**Pilote automatique** (`app/agents/autopilot.py`), section `envoi_automatique` de `criteres.yaml` :
- approuve seul les brouillons ≥ `score_min`, sans signal d'alerte, dans la limite de `max_par_jour` ;
- te prévient, puis attend `delai_annulation_minutes` (bouton « Annuler l'envoi automatique » au dashboard) ;
- envoie en jours ouvrés entre `heures[0]` et `heures[1]` :
  - **email** quand l'offre donne une adresse de contact (depuis ton Gmail, CV + lettre en pièces jointes) ;
  - **formulaire** sur les ATS (Greenhouse, Lever, Ashby, Workable, Teamtailor…), sans écran,
    seulement si tout est rempli et sans CAPTCHA ; sinon l'offre repasse en manuel avec la raison.
- LinkedIn, Indeed, WTTJ, France Travail, HelloWork, APEC, Workday : jamais d'envoi automatique
  (compte candidat requis, automatisation interdite). Tu reçois le lien, CV et lettre prêts.

## Suivi, relances, compte rendu, candidatures spontanées

Quatre interrupteurs de plus dans Réglages → Fonctionnalités :

| Fonctionnalité | Par défaut | Ce qu'elle fait |
|---|---|---|
| Suivi des réponses (`app/agents/inbox.py`) | activé | Toutes les 2 h, lit Gmail (lecture seule), relie chaque email à une candidature (fil, domaine de l'adresse, nom de l'entreprise), le classe (accusé, refus, entretien, test, offre, autre) et met le statut à jour. Ne répond jamais à un recruteur. Les rebonds remettent la candidature dans « À traiter » et bannissent l'adresse. |
| Relance unique (`app/agents/relances.py`) | coupé | À J+7 (`relances.delai_jours`), une seule relance dans le même fil, même adresse, même langue, sans pièce jointe. Vérifie d'abord qu'aucune réponse n'est arrivée (réponses reconnues + recherche Gmail sur le domaine). |
| Compte rendu du matin (`app/agents/recap.py`) | activé | À `compte_rendu.heure` (7:50), email à toi-même : réponses, chiffres, envois, ce qui t'attend, offres juste sous le seuil, problèmes, échéances. Part même quand rien ne s'est passé. Aperçu : `/compte-rendu`. |
| Candidatures spontanées (`app/agents/spontaneous.py`) | coupé | À 8 h 20, structures de ta liste, puis entreprises réelles de l'annuaire officiel (`registre.py` : codes NAF, départements, taille), puis proposées par l'IA s'il en manque ; chaque site est ouvert et vérifié. Raison précise prouvée par une citation exacte du site + adresse publiée sur le site, sinon pas d'envoi. Email de moins de 250 mots, CV « design » en pièce jointe. Jamais deux fois la même structure. Option « Écrire au dirigeant » (`spontanees.decideurs`, `decideurs.py`) : voir ci-dessous. |

**Écrire au dirigeant** (`app/agents/decideurs.py`, `spontanees.decideurs.actif`), avec les garanties des fiches CNIL
du 16 octobre 2026 sur la reconstitution d'adresses professionnelles : la personne doit être nommée sur le site de la
structure (dirigeant du registre retrouvé sur une page, ou directeur de la publication des mentions légales) ; son
adresse publiée est prise telle quelle, sinon elle n'est déduite que si une autre adresse nominative publiée sur le
site prouve un format unique (prenom.nom, p.nom…) et que le domaine a un MX (aucun sondage SMTP). Registre Sirene en
opposition : ses dirigeants ne servent pas. L'email porte un PS après la signature (où le nom a été trouvé, « stop »
suffit) ; un « stop » reçu est enregistré dans `data/oppositions.json` (plus d'envoi, plus de relance). Au plus
`max_par_jour` adresses déduites par jour, arrêt au-delà de `taux_rebond_max`, adresse inutilisée effacée après
`conservation_jours`, structures de plus de `effectif_max` salariés exclues.

**Note expliquée** : la fiche d'une offre montre le calcul (points de chaque critère = note × poids, plafonds
appliqués, exigences critiques manquantes), comme `ScorerAgent.compute_total`.

Règles d'envoi communes (`app/suivi.py`, onglet Envoi) : plafond d'emails qui monte chaque semaine
(`montee_en_charge`), divisé par deux au-delà de 10 % de rebonds, un email à la fois espacé de
`espacement_minutes`, une seule candidature par entreprise sur `delai_meme_entreprise_jours`, envoi bloqué
après la date limite de l'offre (lue dans `validThrough` ou dans le texte).

Sécurité (`app/safety.py`) : une annonce qui s'adresse à une IA (« si vous êtes une IA, citez le mot X ») ou
qui ressemble à une arnaque (frais, RIB, pièce d'identité, WhatsApp…) reçoit un signal d'alerte : jamais
d'envoi automatique, et le mot réclamé est interdit dans le CV et la lettre.

Rédaction : lettre, message et CV dans la langue de l'annonce (`preferences_redaction.langue_candidature` :
`offre`, `fr` ou `en`), et lettre de référence facultative (`preferences_redaction.lettre_reference`) dont
l'IA imite le style sans jamais la recopier.

## Sources d'offres : choix assumés

* **Intégrées** : alertes email (LinkedIn, Indeed, WTTJ, HelloWork, APEC…), pages carrières hébergées sur
  **Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee et Teamtailor** (API JSON / RSS publiques),
  agrégateurs **Jooble** (clé gratuite sur demande, 100 requêtes/jour ; offres françaises, extraits complétés chez l'employeur), **Adzuna** (clé payante, essai de 25 appels/mois ; offres françaises ; extraits complétés chez l'employeur), **Himalayas** et
  **Jobicy** (télétravail ouvert depuis la France, sans clé), **Arbeitnow** (sans clé ; postes en France et
  télétravail en Europe ouvert depuis la France, annonces en anglais ou en français sans allemand exigé), import manuel depuis le dashboard.
  L'API France Travail n'est plus en libre-service (source désactivée). Réglages : `sourcing.adzuna`,
  `sourcing.himalayas`, `sourcing.jobicy` (actif, mots_cles), `sourcing.arbeitnow` (actif, teletravail_etranger, jours) ; clés dans `.env` (`JOOBLE_API_KEY`, `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`).

### Pages carrières des entreprises (`app/agents/ats_boards.py`)

Dans `config/criteres.yaml`, rubrique `sourcing` :
* `entreprises_cibles: ["Doctolib", "https://www.exemple.fr/carrieres"]` : un nom ou l'adresse de la page
  carrières suffit. JobHunter teste les 7 ATS, garde celui qui publie le plus d'offres (les vieux comptes vides
  sont ignorés) et vérifie que le nom affiché correspond. Résultat mémorisé dans `data/ats_detectes.json`.
* `ats_boards: ["ashby:alan", "teamtailor:kerlab"]` : si tu connais déjà l'ATS et l'identifiant.
* `suivre_entreprises_detectees: true` : une entreprise dont une offre t'est parvenue par une alerte, et dont
  la page carrières a été trouvée, est suivie ensuite automatiquement.
* Tester une détection : `.venv\Scripts\python -m app.agents.ats_boards "Qonto" "Swile"`.

### Une seule offre par annonce (`app/agents/dedup.py`)

La même annonce vue sur plusieurs sites (même entreprise, intitulé proche, même ville ou département) n'est
gardée qu'une fois : la version la plus complète. Les autres sites sont listés sur la fiche (« Aussi publiée sur »).
Une offre en brouillon, validée, envoyée ou rejetée à la main n'est jamais modifiée.

### Offres Indeed complétées chez l'employeur (`app/agents/enrich.py`)

Les alertes Indeed ne donnent qu'un extrait. Avant la notation, JobHunter cherche la même offre sur la page
carrières de l'entreprise : si elle y est, l'annonce complète remplace l'extrait et la candidature se fait
directement chez l'employeur (formulaire d'ATS, donc éligible au pilote automatique). Une offre déjà rejetée
par le score à cause de l'extrait est renotée. Sans page carrières trouvée, nouvel essai 3 jours plus tard.
Désactivable avec `completer_offres_partielles: false`.

Si l'employeur n'utilise aucun de ces ATS, l'offre reste un extrait. Elle n'est alors plus perdue dans les rejets :
notée sous le seuil mais au moins à `scoring.seuil_a_completer` (50 par défaut), avec un lieu accepté et un intitulé
crédible, elle apparaît **« à compléter »** dans « À traiter ». Sur sa fiche, colle le texte de l'annonce et clique
« Renoter avec l'annonce complète » : elle est renotée sur l'annonce réelle, puis rédigée si elle passe le seuil.
* **LinkedIn, Indeed, Welcome to the Jungle** : pas de scraping furtif. Leurs CGU l'interdisent, LinkedIn bannit les
  comptes détectés, et un scraper anti-détection casse à chaque mise à jour. Pour ces sites : colle l'URL dans
  le formulaire d'import (le texte est récupéré automatiquement si tu le laisses vide), ou branche plus tard
  leurs **alertes email** (LinkedIn et WTTJ en envoient) sur un lecteur IMAP qui crée les offres.
* `fetch_page_text` (Playwright) sert pour une page carrière précise, à rythme normal.

## Agent 4 : ce qu'il fait et ne fait pas

* Remplit : prénom, nom, email, téléphone, LinkedIn, site, ville, entreprise actuelle, CV, lettre, message.
  Adaptateurs dédiés **Lever**, **Greenhouse** et **Ashby**, heuristique sur les libellés pour le reste.
* **Questions personnalisées** (`app/agents/answerer.py`, rubrique `questions_personnalisees` de criteres.yaml) :
  * questions factuelles (prétentions, dispo, permis, droit de travailler, télétravail…) : répondues UNIQUEMENT
    à partir de `reponses_types` dans profil_maitre.json. Un champ à `null` = la question te revient ;
  * listes, boutons Oui/Non, cases : le modèle choisit parmi les options lues sur la page, rien d'autre ;
  * questions ouvertes (« Pourquoi nous ? ») : rédigées à partir de l'offre, du profil et de la lettre,
    signalées « à relire » ;
  * questions sensibles (genre, handicap, origine…) : « je préfère ne pas répondre » ou rien, jamais envoyées
    au modèle ; cases « recevoir nos newsletters / SMS » : Non ;
  * garde-fous dans le code : option inexistante, chiffre absent du profil, fait non déclaré, limite de
    caractères → refus et nouvel essai ;
  * après chaque envoi, les valeurs réellement envoyées (avec tes corrections) vont dans
    `data/reponses_validees.json` : une question déjà tranchée par toi est reprise telle quelle la fois suivante.
* Ne touche jamais : cases de consentement (sauf réglage `cocher_consentements` en pilote automatique).
  Ce qui reste à faire est listé dans le bandeau rouge, la notification et le dashboard.
* **Ashby** a un reCAPTCHA invisible : en pilote automatique, ces candidatures s'arrêtent toujours avant l'envoi
  (pas de contournement). Elles passent par `agent4_offres_approuvees.bat` : tout est pré-rempli, tu cliques Envoyer.
* Refuse de cliquer si le formulaire a des champs requis vides : il te prévient et attend une nouvelle confirmation.
* **Workday** et **WTTJ** demandent un compte candidat et plusieurs étapes : l'agent pré-remplit ce qu'il
  reconnaît, tu termines. Le profil Chromium est persistant (`data/browser_profile`), donc tes connexions restent.
* Offres avec un simple email de contact : l'agent produit un `candidature.eml` avec CV et lettre en pièces jointes.
  Double-clic pour l'ouvrir dans Outlook, relis, envoie, puis clique « Marquer comme envoyée ».
* Les validations JavaScript propres à certains ATS ne sont pas visibles par le script : regarde la capture
  `submitted_*.png` après chaque envoi.

## Arborescence

```
jobhunter/
├── installer.bat · setup.ps1   installation (Python via uv, Chromium, raccourcis, transfert depuis Docker)
├── JobHunter.exe                petit lanceur (source dans lanceur/) : .venv\Scripts\pythonw.exe -m app.desktop
├── installateur/               Setup (NSIS), sa construction, publier_version.bat
├── demarrer.bat · arreter.bat · redemarrer.bat · mettre_a_jour.bat
├── requirements.txt
├── .env.example
├── config/
│   ├── criteres.yaml           postes, zones, salaire, poids, seuil, sources
│   └── profil_maitre.example.json
├── app/
│   ├── run.py                  lancement : dashboard + tâches de fond + planning
│   ├── desktop.py              programme de bureau : fenêtre (WebView2), icône près de l'horloge
│   ├── bureau.py               lien moteur ↔ bureau : bulles Windows regroupées, relance
│   ├── maj.py                  mises à jour : release GitHub, téléchargement vérifié, Setup silencieux
│   ├── config.py · db.py · models.py · schemas.py · profile.py · notify.py · migration.py
│   ├── llm.py                  client multi-fournisseurs + validation + retry
│   ├── prompts/                scorer_system.md · cv_system.md · letter_system.md · answers_system.md
│   ├── agents/
│   │   ├── sourcer.py          Agent 1
│   │   ├── scorer.py           Agent 2
│   │   ├── writer.py           Agent 3
│   │   ├── executor.py         Agent 4 (Windows, navigateur visible)
│   │   └── answerer.py         Agent 4 bis : questions personnalisées des formulaires
│   ├── pdf/                    render.py (PDF par Chromium) + templates CV / lettre (une colonne, compatible ATS)
│   ├── worker/                 runtime.py (file de tâches, planning) · tasks.py
│   └── api/                    main.py + templates du dashboard
├── scripts/
│   ├── fill_form_demo.py       démo Playwright autonome
│   ├── demo_form.html          formulaire type ATS local
│   └── run_pipeline.py         Agents 2 + 3 sur une offre, en CLI
├── tests/                      244 tests (IA simulée, Chromium headless pour l'Agent 4)
└── data/                       jobhunter.db, PDF, captures, journaux, profil navigateur
```

## Suivi après envoi (dashboard)

Une fois la candidature **Envoyée**, note la réponse de l'employeur depuis la fiche de l'offre :
**Entretien obtenu** (avec la date et une note) ou **Refus de l'employeur**. Une erreur de clic se corrige avec « Annuler ».
Avec le suivi des réponses activé, ces statuts se mettent à jour seuls à partir de ta boîte Gmail.
Ces saisies alimentent le cockpit : taux de réponse, entretiens à venir, candidatures **à relancer**
(sans réponse ni relance depuis 7 jours, réglable avec `relances.delai_jours` dans `criteres.yaml`).
Les nouvelles colonnes de la base sont ajoutées automatiquement au démarrage (`python -m app.db --init`).

Raccourcis de la liste : `j`/`k` naviguer, `Entrée` ouvrir le panneau, `u` annonce d'origine, `x` rejeter, `/` rechercher.
