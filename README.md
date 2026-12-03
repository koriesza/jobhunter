# JobHunter

**Ton assistant de recherche d'emploi, qui tourne sur ton PC.**
Il trouve des offres, les note selon ce que tu cherches, prépare un CV et une lettre adaptés à chacune,
puis suit tes candidatures. Par défaut, **rien ne part sans ton accord**.

---

## Ce que ça fait

- 🔎 **Trouve des offres** : il lit tes alertes emploi (LinkedIn, Welcome to the Jungle, Indeed, HelloWork, APEC…)
  et surveille les pages carrières des entreprises qui t'intéressent.
- 🎯 **Les trie pour toi** : chaque offre reçoit une note sur 100, avec le détail du calcul.
  Celles qui ne collent pas (métier, lieu, compétences) sont écartées.
- ✍️ **Prépare ta candidature** : CV et lettre rédigés pour l'offre, dans sa langue, à partir de ton vrai
  parcours (l'IA n'a pas le droit d'inventer un chiffre ou une compétence).
- 📬 **Suit les réponses** : il repère dans ta boîte mail les accusés, refus et entretiens, et met tes
  candidatures à jour.
- ☀️ **Te fait un point chaque matin** : un email récapitulatif de ce qui s'est passé et de ce qui t'attend.

Tout se pilote depuis un tableau de bord, et chacun active seulement ce dont il a besoin
(Réglages → Fonctionnalités).

## Ce qu'il te faut

- Windows 10 ou 11, environ 1 Go libre, Internet.
- Une boîte mail (Gmail, Outlook / Hotmail, ou toute autre boîte IMAP) si tu veux qu'il lise tes
  alertes et suive les réponses.
- Une clé d'IA (Mistral par défaut) pour la notation et la rédaction. Sans clé, JobHunter se contente de
  collecter les offres.

## Installation (5 minutes)

1. Va dans [**Releases**](https://github.com/koriesza/jobhunter/releases) et télécharge
   **`JobHunter-Setup.exe`** (dernière version).
2. Double-clique dessus. Si Windows affiche « Windows a protégé votre ordinateur », clique sur
   **Informations complémentaires → Exécuter quand même** (le programme n'est pas signé, c'est normal).
3. Laisse l'installation tourner (3 à 5 minutes). Une icône **JobHunter** apparaît sur ton bureau.

Au premier lancement, un **assistant** te guide pas à pas : ce que tu cherches, ta clé d'IA, tes sources
d'offres, puis ton profil (tu peux partir de ton CV actuel).

> JobHunter démarre avec Windows et continue de travailler en arrière-plan, fenêtre fermée.
> Pour l'arrêter : clic droit sur son icône près de l'horloge → **Quitter JobHunter**.

## Mises à jour

Rien à faire : quand une nouvelle version sort, un bandeau **« Mettre à jour maintenant »** apparaît.
Un clic, 1 à 3 minutes, et c'est installé. Tes données ne sont pas touchées.

## Tes données restent chez toi

Ton profil, tes critères, tes clés et tes candidatures sont stockés **uniquement sur ton PC**.
Ils ne sont jamais envoyés sur GitHub. Ce qui sort de ton PC : le texte des offres et de ton profil envoyé
à l'IA que tu as choisie (pour noter et rédiger), tes notifications si tu les actives, et les candidatures
que tu valides.

## Les garde-fous

- **Aucun envoi sans ton accord** : tu relis et tu approuves chaque candidature. Le pilote automatique
  existe, mais il est **coupé par défaut** et limité (offres très bien notées, quelques envois par jour,
  délai pour annuler).
- **Jamais d'envoi automatique** sur LinkedIn, Indeed, Welcome to the Jungle, France Travail, HelloWork,
  APEC ou Workday : tu reçois le lien avec le CV et la lettre prêts, et tu postules toi-même.
- **Annonces suspectes signalées** (frais demandés, RIB, pièce d'identité, WhatsApp…) : jamais d'envoi
  automatique dessus.
- **Une seule relance maximum** par candidature, et seulement si tu l'actives.

Utilise-le pour toi, à un rythme raisonnable : c'est un assistant, pas une machine à spammer les recruteurs.

## Un souci ?

| Problème | Solution |
|---|---|
| La fenêtre ne s'ouvre plus | Double-clic sur `redemarrer.bat` dans le dossier de JobHunter |
| Ça ne marche toujours pas | Relance `JobHunter-Setup.exe` : il répare sans toucher à tes données |
| Tu veux comprendre une erreur | Le journal est dans `data\jobhunter.log` |

Sinon, envoie-moi un message avec une capture d'écran.

---

Détails techniques (architecture, réglages avancés, ligne de commande, publication de versions) :
[docs/TECHNIQUE.md](docs/TECHNIQUE.md).
