# Historique des refus sur le tableau de bord, avec les raisons classées

Sur la page d'accueil (`/`, même page, pas de nouvel onglet) : un bloc repliable « Historique des refus » qui liste tous
les refus d'employeurs et compte leurs raisons. On ne devine jamais une raison : si l'email n'en donne pas, c'est
« Motif non donné ».

## Fichiers
- Créer `app/refus.py`, `tests/test_refus.py`.
- Modifier `app/models.py`, `app/agents/inbox.py`, `app/api/main.py`, `app/api/templates/dashboard.html`,
  `app/api/templates/ui.css` (ajout à la FIN seulement).
- Ne toucher à aucun autre fichier. Commentaires et docstrings en français, lignes ≤ 120 caractères. Pas de nouvelle
  dépendance. Ne pas commiter.

## 1. `app/models.py` — classe `Application`
Après `followup_note`, deux colonnes (ajoutées toutes seules à la base par `add_missing_columns`) :
- `refus_motif: Mapped[Optional[str]] = mapped_column(String(30))` : clé de `app.refus.MOTIFS`
- `refus_detail: Mapped[Optional[str]] = mapped_column(Text)` : phrase de l'email (ou note saisie) qui donne la raison

## 2. `app/refus.py`
N'importe PAS `app.agents.inbox` (inbox importe refus). Redéfinir une petite fonction `_norm` (NFKD, ascii, minuscules,
espaces regroupés).

```python
MOTIFS: dict[str, str] = {            # clé -> libellé, dans l'ordre d'affichage à égalité
    "experience": "Expérience insuffisante",
    "autre_candidat": "Autre candidat retenu",
    "competences": "Profil ou compétences",
    "langue": "Langue",
    "lieu": "Lieu ou mobilité",
    "salaire": "Salaire",
    "poste_ferme": "Poste pourvu ou annulé",
    "autre": "Autre raison",
    "non_precise": "Motif non donné",
}
```
- `motif_par_mots_cles(texte: Optional[str]) -> tuple[str, Optional[str]]` : retire d'abord les restes de CSS
  (`re.sub(r"\{[^{}]*\}", " ", texte)` répété 2 fois), découpe en phrases (fins `.`, `!`, `?` suivies d'un espace, et
  sauts de ligne), et renvoie `(motif, phrase d'origine nettoyée, 300 caractères max)` pour la première règle qui
  correspond. Les règles sont essayées DANS L'ORDRE ci-dessous sur toutes les phrases (règle 1 sur toutes les phrases,
  puis règle 2…), sur le texte passé par `_norm`. Rien trouvé ou texte vide : `("non_precise", None)`.
  Les sauts de ligne simples au milieu d'une phrase existent dans les emails : normaliser `\n` isolé en espace, ne
  couper que sur les lignes vides (`\n\s*\n`) et la ponctuation.
  1. `experience` : more experienced, more senior, plus experimente(e)(s), plus senior, plus d'experience,
     manque d'experience, experience insuffisante, not enough experience, lack of experience,
     experience (que nous recherchons|requise) dans une phrase négative (« pas », « insuffisant »)
  2. `langue` : niveau (d'|de |en )?(anglais|allemand|espagnol|italien|neerlandais|langue), fluent|native speaker,
     langue maternelle
  3. `lieu` : localisation, eloignement, distance geographique, mobilite geographique, based in, relocat,
     trop loin, proximite geographique
  4. `salaire` : pretentions? salariale, remuneration, salary expectation, budget
  5. `poste_ferme` : poste (a ete |est |deja )*(pourvu|annule|suspendu|gele|ferme), recrutement (a ete |est )*(annule|suspendu|gele),
     position has been (filled|closed|cancelled|put on hold), role has been (filled|closed), no longer (open|available),
     offre (n'est )?plus (en ligne|disponible), absente du site
  6. `autre_candidat` : autres? candidat(e|s|ure|ures)?, other candidates?, another candidate, candidates? whose,
     better (match|suited|fit), candidats? (dont|correspondant)
  7. `competences` : competences, qualifications, skills, adequation, (ne correspond|correspond pas|not a (good |strong )?(match|fit))
- `citation_presente(citation, texte) -> bool` : `_norm(citation)` non vide, ≥ 8 caractères et contenue dans `_norm(texte)`.
- `retenir(motif_ia: Optional[str], citation_ia: Optional[str], texte: str) -> tuple[str, Optional[str]]` :
  l'IA a lu l'email, mais sa raison ne compte que si sa citation est VRAIMENT dans l'email. Si `motif_ia` est une clé
  de MOTIFS autre que "non_precise" et que `citation_presente` : `(motif_ia, citation nettoyée[:300])`. Sinon
  `motif_par_mots_cles(texte)`.
- `@dataclass(frozen=True) class Refus` : `offer_id:int, poste:str, entreprise:str, le:datetime|None,
  jours:int|None` (jours entre l'envoi et le refus, jamais négatif), `motif:str, libelle:str, detail:str|None,
  apres_entretien:bool`.
- `historique(s: Session) -> list[Refus]` : toutes les offres au statut `EMPLOYER_REJECTED` ayant une `application`, du
  plus récent au plus ancien (les `le=None` à la fin). Ne modifie jamais la base. Pour chacune :
  - `msg` = son plus récent `InboxMessage` de catégorie "refus" ; `hist` = son dernier `StatusHistory` avec
    `to_status == EMPLOYER_REJECTED` et `from_status != EMPLOYER_REJECTED`.
  - `le` = `msg.received_at`, sinon `hist.at`, sinon `application.response_at`.
  - `motif, detail` = `application.refus_motif, application.refus_detail` si `refus_motif` est une clé de MOTIFS ; sinon
    `motif_par_mots_cles(msg.body)` si `msg` a un texte ; sinon, d'après `hist.note` (sauf « refus de l'employeur »).
  - `apres_entretien` = `application.interview_at` non vide ou un passage à INTERVIEW dans l'historique postérieur au
    dernier passage à APPLIED.
  - Éviter une requête par offre : `selectinload` pour application, messages, history.
- `par_motif(refus: list[Refus]) -> list[tuple[str, str, int]]` : (clé, libellé, nombre), nombre > 0, du plus fréquent
  au moins fréquent, à égalité ordre de MOTIFS, et "non_precise" toujours en dernier.

## 3. `app/agents/inbox.py`
- `ReponseRecruteur` : deux champs FACULTATIFS à la fin, pour ne rien casser :
  `motif_refus: Optional[Literal["experience","autre_candidat","competences","langue","lieu","salaire","poste_ferme","autre","non_precise"]] = None`
  et `citation_motif: Optional[str] = Field(default=None, max_length=500)`.
- `PROMPT` : préciser la définition d'`accuse_reception` et de `refus`, et décrire les deux champs :
  - accusé : y compris quand il annonce un refus FUTUR et conditionnel (« sans retour de notre part sous 3 semaines,
    considérez que votre candidature n'est pas retenue ») : aucune décision n'est prise, ce n'est PAS un refus ;
  - `motif_refus` : seulement pour un refus, la raison ÉCRITE dans l'email (donner le sens de chaque valeur) ;
    "non_precise" si l'email n'en donne pas ; ne jamais deviner ;
  - `citation_motif` : la phrase de l'email qui donne cette raison, recopiée mot pour mot ; null sinon.
- Faux refus : constante `REFUS_CONDITIONNEL` (regex sur texte `_norm` à espaces regroupés) = une absence de réponse
  (`(sans|pas de|aucune?) (nouvelles?|contact|reponse|retour)`), puis dans les 150 caractères un délai
  (`semaines?|jours?|mois`), puis dans les 250 caractères une conclusion (`consider|pas (ete )?retenu|(ne|pas) donn\w+ (pas )?suite`).
  Dans `classify`, si l'IA répond "refus" et que ce motif est présent dans l'objet + corps ET que le texte, une fois ce
  passage retiré, ne correspond plus à la règle "refus" de KEYWORDS hormis le mot « malheureusement » seul (Michael Page
  écrit aussi « il nous est malheureusement impossible de fournir un retour personnalisé ») → renvoyer la réponse avec
  `categorie="accuse_reception"`, `motif_refus=None`, `citation_motif=None`, `action=None` et
  `resume="Accusé de réception : sans nouvelles dans le délai annoncé, considérer la candidature comme non retenue."`
  Un vrai refus qui contient seulement « sans réponse de votre part sous 2 ans, vos données seront supprimées » doit
  rester un refus.
- `apply_reply` : quand `cat == "refus"` et que le statut passe à EMPLOYER_REJECTED, remplir
  `a.refus_motif, a.refus_detail = refus.retenir(r.motif_refus, r.citation_motif, m.body or "")` (si `a` existe).

## 4. `app/api/main.py`
- `employer_reject` : si une note est saisie, `a.refus_motif, a.refus_detail` = motif de `motif_par_mots_cles(note)`
  ("autre" si elle renvoie "non_precise") et la note elle-même. Sans note : ne rien remplir.
- `reopen` : remettre `refus_motif` et `refus_detail` à None dès que le refus est annulé (les deux branches).
- `dashboard` : ajouter au contexte `refus` (liste) et `refus_motifs` (`par_motif`). Comme les bandeaux voisins, une
  erreur ne doit jamais casser la page : try/except → listes vides.

## 5. `dashboard.html` + `ui.css`
Entre la fin de `<nav class="pipeline">` et `{% set err_n … %}`, seulement si `refus` n'est pas vide :
```html
<details class="refus" id="refus" {% if current == 'EMPLOYER_REJECTED' %}open{% endif %}>
  <summary> titre « Historique des refus », nombre, puis une pastille par raison (libellé + nombre) </summary>
  <div class="refus-liste"> tableau </div>
</details>
```
- Tableau `class="refus-table"` (surtout PAS `class="offers"` ni `id="offers"`, réservés au JS de la liste) avec
  colonnes : Reçu le (`ui.when(r.le)`), Entreprise et poste (lien `/offers/{{ r.offer_id }}`), Raison (pastille `.tag`
  + « après entretien » le cas échéant), Ce que dit l'email (`detail` entre guillemets français, ou « — »), Délai
  (« 3 jours », « 1 jour », « le jour même », « — »).
- Pastilles cliquables dans le bloc ouvert pour filtrer par raison : boutons `class="chip"` `data-motif="…"`
  `aria-pressed="false"` + « Toutes » ; petit script à la fin du bloc `content`, sans bibliothèque. Dans le
  `<summary>`, les pastilles sont de simples `<span class="tag">`. La page reste utilisable sans JavaScript.
- Style : réutiliser les variables existantes (`--c-surface`, `--c-border`, `--s-*`, `--fs-*`, `--r-lg`), donc mode clair
  et sombre automatiques ; même aspect que `.table-wrap` ; focus visible ; chevron qui tourne à l'ouverture ; liste
  limitée à ~360 px de haut avec défilement ; sous 720 px, masquer Délai et passer la citation sous la raison ou la
  laisser défiler, sans élargir la page. Le bloc replié tient sur une ligne en bureau.

## 6. Tests (`tests/test_refus.py`, mêmes conventions que `tests/test_suivi.py` et `tests/test_lecture_mails.py`)
Emails inventés (entreprises fictives), jamais de vrais messages.
- `motif_par_mots_cles` : un cas par motif, français et anglais ; « Unfortunately, we will not be moving forward » →
  non_precise ; CSS seul → non_precise ; phrase coupée par un retour à la ligne reconnue ; ordre (candidats plus
  expérimentés → experience, pas autre_candidat).
- `retenir` : citation réelle acceptée ; citation inventée rejetée → repli ; motif inconnu → repli.
- `classify` avec une fausse IA qui répond "refus" : les deux accusés conditionnels (3 semaines / 15 jours avec
  « malheureusement impossible de fournir un retour personnalisé ») → accuse_reception ; vrai refus avec mention RGPD
  « sans réponse de votre part sous 2 ans » → reste refus ; vrai refus simple → refus.
- `apply_reply` remplit motif et détail ; une réponse d'IA sans les nouveaux champs marche toujours.
- `historique` : ordre, délai, repli sur le texte de l'email quand `refus_motif` est vide, note manuelle, offres d'un
  autre statut absentes ; `par_motif` : tri et "non_precise" en dernier.
- Page `/` : bloc absent sans refus ; présent avec raison et lien ; `open` avec `?status=EMPLOYER_REJECTED` ; détail
  échappé (`<script>` dans l'email) ; `reopen` vide les deux colonnes.
Toute la suite `pytest` doit passer.
