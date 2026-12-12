# CV sur une seule page : mise en page resserrée seulement si le CV déborde

## But
29 des 37 CV prêts débordent de quelques lignes sur une 2e page. On resserre la mise en page par niveaux, uniquement
quand le CV déborde. Aucun texte n'est coupé. Mesuré sur les vrais brouillons : le niveau 1 suffit pour 28, le niveau 2 pour 1.

## Fichiers à toucher (aucun autre)
`app/pdf/render.py`, `tests/test_cv_une_page.py` (nouveau).
Ne touche ni à `base.css`, ni aux gabarits, ni à `config/`, ni à `.env`.

## `app/pdf/render.py`
- Fonction `_css_serre(mv, mh, fs, lh, sec, h1, h2t, h2b, exp) -> str` qui renvoie exactement ces règles :
```
@page { margin: {mv}mm {mh}mm; }
html { font-size: {fs}pt; line-height: {lh}; }
h1 { font-size: {h1}pt; } .headline { font-size: {fs+1}pt; margin: 1px 0 3px; }
.contact, .exp-dates, .exp-context { font-size: {sec}pt; }
h2 { font-size: 9pt; margin: {h2t}px 0 {h2b}px; padding-bottom: 1px; }
.summary { margin-top: 4px; } .exp { margin-bottom: {exp}px; } ul { margin-top: 1px; } li { margin: 0.5px 0; } .line { margin: 1px 0; }
```
- `CV_NIVEAUX: tuple[str, ...]` = `("", _css_serre(11, 14, 10, 1.3, 9, 19, 9, 4, 5), _css_serre(10, 13, 9.5, 1.26, 8.7, 18, 8, 3, 4),
  _css_serre(9, 12, 9, 1.22, 8.5, 17, 7, 3, 3))`, commenté : niveau 0 = mise en page normale ; jamais sous 9 pt pour le texte courant.
- `_write_pdf(html, out, niveaux: tuple[str, ...] = ("",))` : un seul navigateur ; pour chaque niveau, charge le HTML
  (règles ajoutées dans un `<style>` juste avant `</head>`, donc après base.css ; rien d'ajouté si le niveau est vide),
  produit le PDF en mémoire (`page.pdf` sans `path` renvoie des bytes), compte les pages avec
  `pypdf.PdfReader(io.BytesIO(...))`, et s'arrête dès qu'il y a une seule page. Avec un seul niveau, pas de comptage.
  Si même le dernier niveau dépasse une page : garde le PDF du niveau 0 (normal, plus lisible) et
  journalise un `log.info`. Écrit le fichier à la fin (`out.write_bytes`). Garde le sémaphore et le `finally: browser.close()`.
  Ajoute `log = logging.getLogger(__name__)` si absent.
- `render_cv_pdf` passe `CV_NIVEAUX`. Le CV « design » et la lettre gardent un seul niveau : comportement inchangé.

## Tests (`tests/test_cv_une_page.py`)
Regarde comment les tests existants (test_writer.py, conftest.py) obtiennent un profil et un `TailoredCV`, et réutilise-les.
Vrai rendu Chromium, dans tmp_path :
1. CV court : 1 page et le fichier utilise le niveau 0 (marges normales).
2. CV qui déborde un peu au niveau 0 (ajoute des puces jusqu'à 2 pages avec `_write_pdf(html, out)`) : `render_cv_pdf` donne
   1 page, et le texte extrait contient toujours toutes les puces (compare sans espaces ni retours à la ligne).
3. CV beaucoup trop long (puces très nombreuses, construis les objets avec `model_construct` si le schéma limite leur nombre) :
   plusieurs pages, sans erreur, et même nombre de pages qu'au niveau 0.
4. La lettre : `render_letter_pdf` appelle `_write_pdf` sans niveaux supplémentaires (monkeypatch).
