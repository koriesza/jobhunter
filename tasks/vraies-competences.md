# Ne plus proposer de fausses compétences (salaires, lieux, contrats, entreprises…)

L'onglet « Compétences », les fiches et le bouton Telegram ont proposé « 40 k € », « Paris », « Alternance », « Coactis
Santé » (l'entreprise de l'annonce) ou « équipe de 6 chefs de projets ». Deux corrections : à la source (consigne donnée à
l'IA) et dans le filtre Python.

## Fichiers
- Modifier `app/prompts/scorer_system.md`, `app/competences_plafond.py`, `app/api/main.py` (seulement `_missing_skills`),
  `tests/test_competences_plafond.py`. Aucun autre fichier. Français, lignes ≤ 120 caractères.

## 1. `scorer_system.md`, rubrique « MOTS-CLÉS ATS »
Ajouter un point, sans toucher au reste : un mot-clé est quelque chose que le candidat peut MAÎTRISER et prouver (savoir-faire,
outil, méthode, certification, langue, connaissance d'un domaine), ou l'intitulé du poste. Test : « Je maîtrise X » doit
avoir un sens. N'extrais JAMAIS : salaire, prime, commission ; lieu, pays ; type de contrat, télétravail, horaires ;
avantage ou congé ; nom de l'entreprise, de ses équipes, de ses produits internes ou de ses clients ; taille d'équipe ou
d'entreprise, chiffre d'affaires ; public visé ou interlocuteur (« CFOs », « traducteurs ») ; slogan ou mission
(« chief storyteller », « bonus records ») ; formule vague (« expérience confirmée », « proven track record »).

## 2. `app/competences_plafond.py`
`hors_competence(terme)` rend aussi vrai pour (nouvelle expression régulière `_HORS_SUJET_RE`, sur le texte normalisé par
`_norm`, plus un contrôle des symboles € / $ / £ sur le texte brut) :
- montants et rémunération : « 40 k € », « 55 k€ », « €100M+ in revenues », « 36000.0 Euros à 45000.0 Euros », « Base
  Salary: … », « salaire », « Bonus / Commissions: … », « bonus », « onboarding commissions », « equity-based », « BSPCE » ;
- contrat et rythme, quand c'est TOUT le terme : CDI, CDD, alternance, stage, intérim, freelance, remote, full remote,
  « Remote (Europe) », télétravail, hybride, hybrid, remote-first, temps plein, full-time ;
- lieux, quand c'est TOUT le terme : ville, pays ou région. Réutiliser `GEO_WORDS` et `REGION_WORDS` de `app.matching`
  (tous les mots du terme, hors mots vides de `app.ats.STOP`, « arrondissement » et nombres comme « 17e », sont des lieux) :
  « Paris », « Paris 17e Arrondissement », « France & EU », « South Europe » ;
- avantages : « Paid paternal and maternal leave », « Annual team retreat », « tickets restaurant », « mutuelle », « congés » ;
- tailles d'équipe : « équipe de 6 chefs de projets », « team of 12 » ;
- formules vagues : « expérience confirmée », « Confirmé / Senior », « Proven Track Record », « track record », « expérience
  significative » ; permis de conduire (« Permis B obligatoire ») ; « terms of service ».
DOIVENT RESTER des compétences : « Décommissionnement », « Ticketsystem », « architecture hybride », « recherche hybride »,
« création de valeur mutuelle », « VP Growth Europe » ne change pas de traitement, « European marketing strategy », « budget
management », « Remote team management », « early-stage startup », « management d'équipe », « Stage management », « SQL »,
« n8n », « B2B », « LTV », « ROI », « Pricing », « Account-Based Marketing », « Google Tag Manager ».

`nom_de_l_entreprise(terme, entreprise) -> bool` : `company_key` (de `app.matching`) non vide et égale pour les deux, et
`entreprise` connue (`is_unknown_company` faux). `propositions` ignore un terme qui est le nom de l'entreprise de CETTE
annonce (« Brevo » reste proposé s'il est demandé par une autre entreprise).
`prouve` et `recalculer` : aucun changement de code.

## 3. `_missing_skills` (`app/api/main.py`)
Hors `tout=True`, ignorer aussi le nom de l'entreprise de l'offre. L'objet peut ne pas avoir d'attribut `company` dans les
tests : `getattr(o, "company", None)`.

## 4. Tests
Tous les exemples cités ci-dessus, dans les deux sens ; `propositions` et `_missing_skills` avec le nom de l'entreprise ;
la consigne du Scorer contient la nouvelle règle. Les tests existants passent toujours.
