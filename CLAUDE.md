# JobHunter – consignes pour Claude

## Délégation du code : Gemini 4 Neon d'abord, Mistral Vibe en secours
Objectif : économiser les tokens Claude. Claude planifie et supervise ; Neon (sous-agent `neon`) écrit le code. Mistral Vibe ne sert que si Neon échoue.

Tu ne codes pas toi-même, sauf pour un correctif de moins de 10 lignes.
Pour chaque tâche :
1. Avant de déléguer, vérifie `git status` : s'il y a des changements non commités, demande-moi de commiter d'abord.
   Puis crée une branche : `git switch -c neon/<nom-court>`.
2. Écris une spec courte dans `tasks/<nom>.md` : fichiers à toucher, comportement attendu, critères de test.
3. Appelle le sous-agent `neon` avec : dossier du projet `C:\jobhunter`, fichier de spec `tasks/<nom>.md`, fichiers concernés et comportement attendu (repris de la spec).
4. Ne te fie pas seulement à son rapport : relis toi-même `git diff --stat` puis `git diff`, et lance les tests (`pytest`).
5. Si quelque chose ne va pas, ajoute les corrections à la spec et rappelle `neon` (2 essais maximum).
6. **Secours Mistral Vibe** : seulement si Neon échoue (déconnexion, quota épuisé, délai dépassé, aucun fichier modifié) ou après 2 essais Neon ratés. Sur la même branche, lance :
   `vibe --prompt "Lis tasks/<nom>.md et implémente-la. Ne touche à aucun autre fichier." --auto-approve --max-turns 30 > logs/vibe.log 2>&1`
   Ne lis pas tout `logs/vibe.log` : affiche seulement les 20 dernières lignes. Puis refais l'étape 4 (2 essais Vibe maximum, ensuite tu me le signales).
   Dans ton résumé, dis-moi que c'est Vibe qui a écrit le code, et pourquoi Neon a été écarté.
7. Quand c'est bon, résume-moi le changement en 3 lignes et propose de fusionner la branche dans `main`.
