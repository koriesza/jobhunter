# Tâche : chiffres collés aux mots + protection CSRF de toutes les routes POST

Branche : `neon/chiffres-csrf`. Ne touche à AUCUN autre fichier que ceux listés ici.

## 1. `numbers_in()` ne doit plus lire les chiffres collés derrière une lettre

Fichier : `app/agents/writer.py` (constante `NUM_RE`, ligne ~65 ; `numbers_in()` ligne ~74).

Problème : `NUM_RE = r"\d+(?:[.,]\d+)?"` lit le « 2 » de « B2B », le « 8 » de « n8n », le « 3 » de « Web3 »,
le « 4 » de « GA4 ». La validation anti-hallucination croit alors que le LLM a inventé un chiffre : 75 rejets
dans les logs, pour des CV pourtant corrects.

Comportement attendu : un nombre précédé immédiatement d'une LETTRE (Unicode, accents compris) n'est pas un
chiffre. Exception : un « x » ou « X » isolé (lui-même non précédé d'une lettre) reste un multiplicateur :
« x3 le trafic » → {"3"}. Tout le reste du comportement est inchangé (séparateur de milliers, décimales,
zéros, « 15 k€ », « 10M€ » qui donne toujours {"10"} : on ne filtre PAS sur la lettre qui suit).

Piste de regex (Python `re`, lookbehinds de largeur fixe) :
`NUM_RE = re.compile(r"(?:(?<![^\W\d_])|(?<=(?<![^\W\d_])[xX]))\d+(?:[.,]\d+)?")`
(`[^\W\d_]` = une lettre Unicode). Mets à jour la docstring de `numbers_in` avec un exemple « B2B ».
Les appelants (writer.py, answerer.py, spontaneous.py) ne changent pas.

Tests à ajouter dans `tests/test_writer.py` (fonction `test_numbers_in_ignore_chiffres_dans_les_mots`) :
- `numbers_in("B2B SaaS, B2C, n8n, Web3, GA4") == set()`
- `numbers_in("Été2024") == set()` (lettre accentuée)
- `numbers_in("x3 le trafic") == {"3"}` et `numbers_in("trafic X2") == {"2"}`
- `numbers_in("1 200 €, 1,8 %, 15 k€") == {"1200", "1.8", "15"}`
- `numbers_in("10M€ levés en 2023") == {"10", "2023"}`
- `numbers_in("box3") == set()` (« x » précédé d'une lettre : pas un multiplicateur)

## 2. Middleware anti-CSRF sur toutes les méthodes mutantes

Fichier : `app/api/main.py` (juste après `app = FastAPI(...)` ligne ~45, et `_same_origin` ligne ~498,
`bureau_afficher` ligne ~523).

Problème : seules 2 des 67 routes POST vérifient l'origine. Un site ouvert dans le navigateur peut envoyer un
formulaire vers `http://127.0.0.1:8765/offers/{id}/send` ou `/reglages/connexions`. De plus `_same_origin`
utilise `startswith`, donc `http://127.0.0.1:8765.evil.com` passe, et n'importe quel port local est accepté.

Comportement attendu : une fonction pure `origin_allowed(headers, host: str) -> bool` dans `app/api/main.py`
(host = `request.url.netloc`, ex. `127.0.0.1:8765`), et un middleware HTTP `@app.middleware("http")` qui, pour
POST/PUT/PATCH/DELETE uniquement, renvoie `PlainTextResponse("Demande refusée", status_code=403)` si
`origin_allowed` est faux. Règles, dans cet ordre :
1. En-tête `Sec-Fetch-Site` présent : autorisé seulement s'il vaut `same-origin` ou `none`.
2. Sinon, en-tête `Origin` présent (y compris la valeur `null`) : autorisé seulement si, une fois analysé avec
   `urllib.parse.urlsplit`, le schéma est `http` et le couple (nom d'hôte, port) est égal à celui de `host`,
   en considérant `localhost` et `127.0.0.1` comme le même nom d'hôte. Comparaison EXACTE, pas de `startswith`.
   Une valeur illisible (`urlsplit(...).port` lève `ValueError`, ex. `http://testserver:80.evil.com`) → refusé.
3. Sinon, en-tête `Referer` présent : même règle que `Origin`.
4. Sinon (aucun de ces en-têtes : client hors navigateur comme `app/desktop.py` ou les tests) : autorisé.

Puis :
- `_same_origin(request)` devient : `if not origin_allowed(request.headers, request.url.netloc): raise HTTPException(403, "Demande refusée")`.
  Ses appels actuels restent.
- Dans `bureau_afficher`, remplace le test manuel sur `origin` par l'appel à `_same_origin(request)`
  (le lanceur `app/desktop.py` poste sans en-tête : il reste autorisé par la règle 4).

Tests à ajouter dans un nouveau fichier `tests/test_csrf.py`, avec `TestClient(app)` (sans `with`, pour ne
pas lancer le lifespan) et une route inexistante `POST /__csrf_test` (middleware → 403, sinon 404/405, donc
aucun effet de bord). Ajoute aussi des tests unitaires de `origin_allowed` :
- Origin `https://site-louche.example` → 403
- Origin `http://testserver.evil.com` et `http://testserver:80.evil.com` → 403
- `Sec-Fetch-Site: cross-site` (sans Origin) → 403 ; `same-site` → 403
- Origin `null` → 403
- Origin `http://testserver` → pas 403 ; aucun en-tête → pas 403 ; `Sec-Fetch-Site: same-origin` → pas 403
- Referer `https://site-louche.example/page` seul → 403
- GET `/sante` avec Origin `https://site-louche.example` → 200 (les GET ne sont pas filtrés)
- `origin_allowed({"origin": "http://localhost:8765"}, "127.0.0.1:8765")` → True
- `origin_allowed({"origin": "http://127.0.0.1:9999"}, "127.0.0.1:8765")` → False
- `origin_allowed({"origin": "http://127.0.0.1:8765.evil.com"}, "127.0.0.1:8765")` → False

## Critères de réussite
- `pytest` passe en entier (y compris `tests/test_bureau.py`, qui attend 403 pour `Origin: https://site-louche.example`).
- `git diff --stat` ne montre que : `app/agents/writer.py`, `app/api/main.py`, `tests/test_writer.py`, `tests/test_csrf.py`.
