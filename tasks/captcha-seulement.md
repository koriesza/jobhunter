# Envoi automatique dès que l'utilisateur a résolu le CAPTCHA (« captcha seulement »)

## Problème (cas réel : offre MJM Conseil)
Le formulaire est entièrement rempli par JobHunter, seul un CAPTCHA bloque l'envoi automatique.
Aujourd'hui, « Remplir le formulaire pour moi » ouvre Chromium, remplit tout, affiche « relis tout. Rien n'est
envoyé sans toi » et attend que l'utilisateur clique lui-même « Envoyer ».
L'utilisateur veut **seulement résoudre le CAPTCHA** : dès qu'il est validé, JobHunter clique « Envoyer » tout seul.
Aucun contournement du CAPTCHA : c'est toujours l'humain qui le résout.

## Fichiers à toucher (et rien d'autre)
- `app/agents/executor.py` : nouvelle constante `CAPTCHA_SOLVED_JS`, `fill_and_wait` (bloc du bandeau + appel à
  `_wait_for_decision`), `_wait_for_decision`, `run_for_offer` (notification `on_ready`).
- `tests/fixtures/captcha_form.html` (nouveau)
- `tests/test_captcha_seulement.py` (nouveau)

## Comportement attendu

### 1. Détection d'un CAPTCHA résolu
Nouvelle constante de module, juste sous `CAPTCHA_JS` :
```python
CAPTCHA_SOLVED_JS = """() => {
  const v = s => [...document.querySelectorAll(s)].some(el => (el.value || '').trim().length > 20);
  return v('textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"],'
         + ' input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
}"""
```
(reCAPTCHA v2, hCaptcha et Turnstile écrivent leur jeton dans ces champs quand la case est validée.)

### 2. Quand activer le mode « captcha seulement »
Dans `fill_and_wait`, après le remplissage et la recherche du bouton, calculer :
```python
captcha_only = (mode == "dashboard" and btn is not None and page.evaluate(CAPTCHA_JS)
                and not report.left_for_you and not report.to_review
                and not adapter.problems(page, btn))
```
Note : `adapter.problems` peut lister le champ caché du CAPTCHA comme invalide (textarea `required`). Ignorer dans
ce calcul tout problème dont le libellé contient `captcha` (insensible à la casse). Créer pour ça une petite
fonction de module `_hors_captcha(problems: list[str]) -> list[str]`, utilisée aussi au point 3.

Ajouter un champ `captcha_only: bool = False` à `FillReport` (et dans `as_dict()` si la méthode liste les champs
explicitement) et le renseigner.

### 3. Bandeau et attente
- Si `captcha_only` : bandeau
  `"JobHunter : tout est rempli. Résous juste le CAPTCHA, l'envoi part tout seul dès qu'il est validé."`
  à la place du bandeau « relis tout… ». Sinon, rien ne change.
- Passer `captcha_only` à `_wait_for_decision` (nouveau paramètre nommé, défaut `False`).
- Dans la boucle `while` de `_wait_for_decision` (mode dashboard), avant `poll_decision` : si `captcha_only` et
  `page.evaluate(CAPTCHA_SOLVED_JS)` :
  - recalculer `_hors_captcha(adapter.problems(page, btn))` ;
  - vide → bandeau `"CAPTCHA validé : envoi en cours…"`, `submitted.setdefault("values", _read_values(page))`,
    `btn.click()`, `return "submitted"` ;
  - non vide → appeler `on_blocked(problems)` **une seule fois** (garder un booléen), mettre le bandeau
    `"CAPTCHA validé, mais complète d'abord : …"` et continuer d'attendre (le clic manuel sur « Envoyer » et la
    décision depuis le dashboard marchent toujours).
- Si le CAPTCHA n'est pas d'un type détectable (jeton jamais rempli), rien ne casse : l'utilisateur clique
  « Envoyer » lui-même comme avant.
- Ne rien changer aux modes `auto`, `terminal`, `manual`.

### 4. Notification
Dans `run_for_offer`, `on_ready` : si `report.captcha_only`, notifier
`f"🧩 CAPTCHA à résoudre : {title} — {company}\nTout est rempli : coche le CAPTCHA dans la fenêtre Chromium, "
f"l'envoi part tout seul.\n{offer_link(offer_id)}"` au lieu du message « 🟠 Formulaire pré-rempli ».

## Tests (`tests/test_captcha_seulement.py`, Playwright Chromium headless, sur la fixture locale)
Fixture `captcha_form.html` : un `<form>` avec prénom, nom, email (required), un
`<div class="g-recaptcha" data-sitekey="x">` contenant `<textarea name="g-recaptcha-response" required
style="display:none"></textarea>`, et un bouton submit ; le submit (JS) écrit `<p>Merci, candidature reçue</p>`.
1. `CAPTCHA_SOLVED_JS` : faux au chargement, vrai après avoir écrit 40 caractères dans le textarea.
2. `_hors_captcha(["g-recaptcha-response", "Email"]) == ["Email"]`.
3. `_wait_for_decision(..., mode="dashboard", captcha_only=True, poll_decision=lambda: None, timeout_s=10)` sur la
   fixture remplie : écrire le jeton après ~1 s (`page.evaluate` dans un `threading.Timer` n'est pas permis avec
   l'API sync : écrire plutôt le jeton via `page.add_init_script`/`setTimeout` côté page) → renvoie `"submitted"`.
4. Même chose avec l'email vide : `on_blocked` appelé une seule fois, renvoie `"timeout"`.
5. `captcha_only=False` : le jeton rempli ne déclenche aucun envoi (renvoie `"timeout"`).

Tous les tests existants (`pytest`) doivent rester verts.
