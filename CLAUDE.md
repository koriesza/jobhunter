# JobHunter – consignes pour Claude

## Délégation du code à Mistral (Vibe)
Objectif : économiser les tokens Claude. Claude planifie et supervise, Mistral Vibe écrit le code.

Tu ne codes pas toi-même, sauf pour un correctif de moins de 10 lignes.
Pour chaque tâche :
1. Avant de déléguer, vérifie `git status` : s'il y a des changements non commités, demande-moi de commiter d'abord.
   Puis crée une branche : `git switch -c mistral/<nom-court>`.
2. Écris une spec courte dans `tasks/<nom>.md` : fichiers à toucher, comportement attendu, critères de test.
3. Lance :
   `vibe --prompt "Lis tasks/<nom>.md et implémente-la. Ne touche à aucun autre fichier." --auto-approve --max-turns 30 > logs/vibe.log 2>&1`
4. Ne lis pas tout `logs/vibe.log` : affiche seulement les 20 dernières lignes.
5. Relis `git diff --stat` puis `git diff`, et lance les tests (`pytest`).
6. Si quelque chose ne va pas, ajoute les corrections à la spec et relance Vibe (2 essais maximum, ensuite tu me le signales).
7. Quand c'est bon, résume-moi le changement en 3 lignes et propose de fusionner la branche dans `main`.
