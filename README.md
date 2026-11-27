# JobHunter

Un assistant de recherche d'emploi qui tourne **sur ton PC Windows**. Il fait quatre choses :

1. **Il trouve les offres.** Il lit les alertes emploi que LinkedIn, Indeed, APEC, HelloWork, France Travail ou Welcome to the Jungle t'envoient par email.
2. **Il les note sur 100** selon tes critères (poste, ville, télétravail, salaire, compétences) et écarte celles qui ne collent pas.
3. **Il rédige un CV et une lettre sur mesure en PDF** pour chaque bonne offre. Il n'utilise que ce qui est écrit dans ton profil : aucun chiffre ni outil inventé. Il vérifie aussi que le CV passe les logiciels de tri des recruteurs (ATS).
4. **Il postule** (par email, ou en remplissant le formulaire de candidature), après ta validation dans un tableau de bord. Tu peux aussi activer un mode automatique encadré.

Tout reste chez toi. Seuls les textes des offres et de ton profil passent par l'IA choisie (Gemini par défaut, gratuit).

---

## Ce qu'il te faut

| Quoi | Où | Durée |
|---|---|---|
| Windows 10/11 | — | — |
| **Docker Desktop** | https://www.docker.com/products/docker-desktop/ (installe, redémarre, ouvre-le une fois et accepte les conditions) | 10 min |
| **Python 3.12** (pour l'agent qui remplit les formulaires) | https://www.python.org/downloads/ (coche « Add python.exe to PATH ») | 5 min |
| **Une clé API Gemini** (gratuite) | https://aistudio.google.com/apikey → « Create API key » | 2 min |
| **Git** (pour installer et mettre à jour) | https://git-scm.com/download/win → installe avec les options par défaut | 3 min |
| **Un compte GitHub** invité sur le dépôt | Crée un compte sur https://github.com, donne ton pseudo à la personne qui t'a partagé JobHunter, puis accepte l'invitation reçue par email | 3 min |
| **Une adresse Gmail** + un **mot de passe d'application** | Active la validation en 2 étapes, puis https://myaccount.google.com/apppasswords → crée « JobHunter » → copie les 16 lettres | 5 min |

> Le mot de passe d'application n'est **pas** ton mot de passe Gmail. Il sert seulement à JobHunter et tu peux le supprimer à tout moment depuis la même page.

---

## Installation (≈ 20 min)

### 1. Télécharger JobHunter
Ouvre le menu Démarrer, tape **PowerShell**, ouvre-le, colle cette ligne puis appuie sur Entrée :
```
git clone https://github.com/koriesza/jobhunter C:\jobhunter
```
La première fois, une fenêtre GitHub s'ouvre : connecte-toi avec ton compte (celui qui a été invité).
Ça crée le dossier `C:\jobhunter`. Évite les dossiers synchronisés (OneDrive, Bureau synchronisé) : Docker les gère mal.

> Tu as reçu un zip à la place ? Dézippe-le dans `C:\jobhunter`. Pour profiter ensuite des mises à jour, installe Git et double-clique sur `mettre_a_jour.bat` : il branche le dossier sur GitHub.

### 2. Lancer l'installeur
Double-clic sur **`installer.bat`**. Il :
- démarre Docker et vérifie les ports ;
- crée tes fichiers perso depuis les exemples : `.env` (mot de passe de base de données généré tout seul), `config\profil_maitre.json` et `config\criteres.yaml` ;
- construit et lance les services (5 à 10 min la première fois) ;
- lance les tests automatiques ;
- prépare l'agent formulaire (Python + Chromium) ;
- ouvre le tableau de bord : **http://localhost:8765**

En cas d'erreur, le détail est dans `setup.log`.

### 3. Mettre tes clés dans `.env`
Ouvre `.env` avec le Bloc-notes et remplis ces trois lignes (colle juste après le `=`, sans espace ni guillemets) :
```
GEMINI_API_KEY=ta_clé_gemini
GMAIL_ADDRESS=ton.adresse@gmail.com
GMAIL_APP_PASSWORD=les16lettressansespaces
```
⚠️ Ne partage jamais ce fichier : il contient tes accès.

### 4. Remplir ton profil : `config\profil_maitre.json`
C'est **la seule source** utilisée pour écrire tes CV. Remplace tout le contenu fictif (« Camille Exemple ») par ton vrai parcours :
- `identite` : nom, email, téléphone, ville, LinkedIn ;
- `experiences` : une entrée par poste, avec des `realisations` **chiffrées** quand c'est possible. Le Rédacteur ne reprend que les chiffres présents ici. Mets `"facultative": true` sur les petits jobs qu'il peut retirer d'un CV ;
- `formations`, `competences` (hard, outils, soft), `langues`, `certifications`.

Astuce : donne ton CV et ton profil LinkedIn à une IA (Claude, ChatGPT…) avec ce fichier exemple, et demande-lui de le remplir au même format, sans rien inventer. Relis ensuite chaque ligne.

Le fichier doit rester du JSON valide (guillemets doubles, virgules). Pour vérifier, colle-le sur https://jsonlint.com.

### 5. Régler tes critères : `config\criteres.yaml`
L'installeur l'a créé à partir de `criteres.example.yaml`. Modifie bien `criteres.yaml` (ton fichier perso) :
- `postes_cibles` et `titres_proches` : les intitulés que tu vises ;
- `localisation` : tes villes, et dans `zones_acceptees` les communes autour + ton département (nom **et** numéro, ex. `Loire-Atlantique, "44"`). Garde `remote, télétravail` ;
- `salaire.brut_annuel_min`, `contrat`, `exclusions_titre` ;
- `scoring.seuil_acceptation` : 75 par défaut. Monte-le si tu reçois trop d'offres moyennes.

### 6. Recharger
Double-clic sur **`redemarrer.bat`** après chaque modification de `.env`, du profil ou des critères.

---

## Mettre à jour

Double-clic sur **`mettre_a_jour.bat`**. Il télécharge la dernière version depuis GitHub et relance JobHunter. Si Docker Desktop est fermé, il le démarre tout seul (comme `redemarrer.bat`).

Tes fichiers personnels ne sont **jamais** touchés ni envoyés : `.env`, `config\profil_maitre.json`, `config\criteres.yaml` et le dossier `data` restent uniquement sur ton PC.
⚠️ Si tu as modifié un autre fichier du projet (le code), la mise à jour remplace tes modifications.

## Conseil : démarrage automatique
Dans Docker Desktop → **Settings → General**, coche **« Start Docker Desktop when you sign in to your computer »**. Sinon JobHunter s'arrête à chaque redémarrage du PC.

---

## Brancher les alertes emploi

JobHunter lit ta boîte Gmail toutes les 2 heures (7 h → 21 h) et récupère les offres contenues dans les emails d'alerte.

1. Sur chaque site, **crée des alertes** avec tes mots-clés et ta ville, en réception **par email** (quotidienne) :
   - **LinkedIn** : recherche d'emploi → « Activer l'alerte »
   - **Indeed** : recherche → « Recevoir les nouvelles offres par email »
   - **APEC** : recherche → « Sauvegarder ma recherche » + case « Recevoir par mail »
   - **HelloWork** : recherche → « Créer mon alerte »
   - **France Travail** : recherche → « Créer une alerte »
   - **Welcome to the Jungle** : alertes de recherche ou alertes entreprises
2. Les alertes doivent arriver **dans le Gmail renseigné dans `.env`**. Si tes comptes utilisent une autre adresse (Outlook, Yahoo…), crée une règle de transfert automatique vers ce Gmail, filtrée sur les expéditeurs `linkedin.com, indeed.com, apec.fr, hellowork.com, francetravail.fr, welcometothejungle.com`.

Pour tester sans attendre : tableau de bord → carte **Sourcing** → **« Lancer maintenant »**. Tu peux aussi importer une offre à la main en collant son lien ou son texte.

---

## Utilisation au quotidien

Ouvre **http://localhost:8765** :

| Statut | Signification |
|---|---|
| **SCORED / REJECTED** | Offre notée ; si elle est rejetée, la raison est affichée (ville, salaire, compétences manquantes…) |
| **DRAFT_READY** | CV + lettre prêts : lis-les, vérifie le score ATS, puis **Approuver et envoyer**, **Régénérer** ou **Rejeter** |
| **APPROVED** | Tu as cliqué « Approuver et envoyer » : JobHunter envoie tout de suite (par email si l'annonce donne une adresse, sinon en remplissant le formulaire du site). Si le site demande ton compte (LinkedIn, Indeed, WTTJ…) ou si le formulaire est bloqué (CAPTCHA, question imprévue), un message te dit quoi faire et un bouton « Postuler sur le site » apparaît |
| **APPLIED** | Candidature envoyée (ou marquée comme envoyée à la main) |

Tu reçois un email de notification quand une offre est prête.

Les offres sur des plateformes à compte (LinkedIn, Indeed, WTTJ…) restent **en manuel** : JobHunter prépare le CV et la lettre, et tu postules toi-même sur le site.

### Mode automatique (optionnel, désactivé par défaut)
Il n'envoie seul que les offres très bien notées. Pour l'activer :
1. Teste d'abord quelques candidatures en mode manuel et relis bien les CV produits.
2. Dans `config\profil_maitre.json`, passe `"valide": false` → `"valide": true`. Tant que c'est `false`, ou que le profil d'exemple est encore là, **rien ne part tout seul**.
3. Dans `config\criteres.yaml`, section `envoi_automatique`, mets `actif: true`, puis lance `redemarrer.bat`.

Garde-fous : note ≥ 85, score ATS ≥ 70, 5 envois max par jour, uniquement de 9 h à 18 h en semaine, et un **délai de 2 h pour annuler** depuis la notification. Les offres avec un signal d'alerte restent en manuel.

---

## Dépannage

| Problème | Solution |
|---|---|
| `installer.bat` : « Docker ne répond pas » | Ouvre Docker Desktop, attends « Engine running », relance l'installeur |
| « le port 8765 (ou 5432) est déjà utilisé » | Ferme le programme indiqué, ou change `8765` dans `docker-compose.yml` (et `DASHBOARD_URL` dans `.env`) |
| Aucune offre n'arrive | Vérifie que les emails d'alerte sont bien dans le Gmail de `.env`, que `GMAIL_APP_PASSWORD` est correct, puis clique Sourcing → « Lancer maintenant » |
| Erreur 503 / quota Gemini | L'offre gratuite est limitée. JobHunter réessaie seul et bascule sur le modèle de secours. Si ça persiste, attends le lendemain |
| Tout est rejeté | Tes critères sont trop stricts : élargis `zones_acceptees` et `titres_proches`, ou baisse `seuil_acceptation` |
| Voir ce qui se passe | `docker compose logs -f worker` dans un terminal ouvert dans le dossier |
| Tout arrêter | `docker compose down` (tes données sont conservées) |

---

# Fonctionnement détaillé (pour les curieux)

## Ce qui garantit des sorties fiables

| Couche | Où | Effet |
|---|---|---|
| Mode JSON natif du fournisseur | `app/llm.py` | Mistral `json_object`, Gemini `responseMimeType`, Claude outil forcé, Ollama `format=schema` |
| Schéma Pydantic strict | `app/schemas.py` | `extra="forbid"`, bornes, `Literal` : tout écart = rejet |
| Validateurs métier | `scorer.py`, `writer.py` | Preuves du profil existantes, mots-clés présents dans l'offre, **aucun chiffre absent des sources**, compétences ⊂ profil, toutes les expériences présentes, expressions interdites |
| Boucle de correction | `LLMClient.complete_json` | L'erreur exacte est renvoyée au modèle, 3 essais max, puis `LLMError` (Celery réessaie plus tard) |
| Score calculé en Python | `ScorerAgent.compute_total` | Le LLM donne 6 sous-notes ; les poids et les vetos sont dans `criteres.yaml` |

Vetos : métier inadapté (≤ 3/10), plafonné à 50 ; lieu impossible, plafonné à 40 ; plus de la moitié
des exigences critiques non prouvées, plafonné à 65.

## Fournisseurs LLM

`LLM_PROVIDER` dans `.env` : `mistral` (défaut, bon en français), `gemini`, `anthropic`, `ollama` (local, gratuit).
Deux modèles : un modèle léger pour le scoring (volume), un modèle fort pour la rédaction. Vérifie les noms de
modèles disponibles sur ton compte (ils changent souvent).

## Alertes email et pilote automatique

**Alertes** (`app/agents/alerts.py`) : crée des alertes emploi sur LinkedIn, Welcome to the Jungle, Indeed,
France Travail, HelloWork, APEC. Toutes les 2 heures (7 h - 21 h), JobHunter lit ces emails dans ton Gmail
(lecture seule), extrait les liens d'offres, ouvre chaque fiche publique une fois et en lit la description
structurée (schema.org JobPosting). Réglages : section `alertes_email` de `criteres.yaml`.

**Pilote automatique** (`app/agents/autopilot.py`), section `envoi_automatique` de `criteres.yaml` :
- approuve seul les brouillons ≥ `score_min`, sans signal d'alerte, dans la limite de `max_par_jour` ;
- te prévient, puis attend `delai_annulation_minutes` (bouton « Annuler l'envoi automatique » au dashboard) ;
- envoie en jours ouvrés entre `heures[0]` et `heures[1]` :
  - **email** quand l'offre donne une adresse de contact (depuis ton Gmail, CV + lettre en pièces jointes) ;
  - **formulaire** sur les ATS (Greenhouse, Lever, Ashby, Workable, Teamtailor…), sans écran,
    seulement si tout est rempli et sans CAPTCHA ; sinon l'offre repasse en manuel avec la raison.
- LinkedIn, Indeed, WTTJ, France Travail, HelloWork, APEC, Workday : jamais d'envoi automatique
  (compte candidat requis, automatisation interdite). Tu reçois le lien, CV et lettre prêts.

## Sources d'offres : choix assumés

* **Intégrées** : API France Travail (officielle, gratuite, offres reprises de nombreux sites), pages carrières
  hébergées sur **Greenhouse** et **Lever** (API JSON publiques), import manuel depuis le dashboard.
* **LinkedIn, Indeed, Welcome to the Jungle** : pas de scraping furtif. Leurs CGU l'interdisent, LinkedIn bannit les
  comptes détectés, et un scraper anti-détection casse à chaque mise à jour. Pour ces sites : colle l'URL dans
  le formulaire d'import (le texte est récupéré automatiquement si tu le laisses vide), ou branche plus tard
  leurs **alertes email** (LinkedIn et WTTJ en envoient) sur un lecteur IMAP qui crée les offres.
* `fetch_page_text` (Playwright) sert pour une page carrière précise, à rythme normal.

## Agent 4 : ce qu'il fait et ne fait pas

* Remplit : prénom, nom, email, téléphone, LinkedIn, site, ville, entreprise actuelle, CV, lettre, message.
  Adaptateurs dédiés **Lever** et **Greenhouse**, heuristique sur les libellés pour le reste.
* Ne touche jamais : cases de consentement, listes déroulantes, questions spécifiques. Elles sont listées
  dans le bandeau rouge, la notification et le dashboard.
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
├── docker-compose.yml          api · worker · beat · postgres · redis
├── Dockerfile                  Python 3.11 + libs WeasyPrint + Chromium
├── requirements.txt            conteneurs
├── requirements-host.txt       Windows (Agent 4)
├── .env.example
├── config/
│   ├── criteres.yaml           postes, zones, salaire, poids, seuil, sources
│   └── profil_maitre.example.json
├── app/
│   ├── config.py · db.py · models.py · schemas.py · profile.py · notify.py
│   ├── llm.py                  client multi-fournisseurs + validation + retry
│   ├── prompts/                scorer_system.md · cv_system.md · letter_system.md
│   ├── agents/
│   │   ├── sourcer.py          Agent 1
│   │   ├── scorer.py           Agent 2
│   │   ├── writer.py           Agent 3
│   │   └── executor.py         Agent 4 (Windows, navigateur visible)
│   ├── pdf/                    render.py + templates CV / lettre (une colonne, compatible ATS)
│   ├── worker/                 celery_app.py (planning 7 h 40) · tasks.py
│   └── api/                    main.py + templates du dashboard
├── scripts/
│   ├── fill_form_demo.py       démo Playwright autonome
│   ├── demo_form.html          formulaire type ATS local
│   └── run_pipeline.py         Agents 2 + 3 sur une offre, en CLI
├── tests/                      21 tests (LLM simulé, Chromium headless pour l'Agent 4)
└── data/                       PDF, captures, profil navigateur, SQLite éventuelle
```
