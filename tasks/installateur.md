# Lot 1 — installateur : installation sans terminal

Fichiers à toucher, et seulement eux :
- `setup.ps1`
- `installateur/jobhunter.nsi`
- `app/demarrage.py` (nouveau)
- `app/api/reglages_web.py`
- `app/api/templates/reglages.html`
- `tests/test_demarrage.py` (nouveau)

Ne touche pas à `installer.bat`, `demarrer.bat`, `app/migration.py`, ni au dossier `Claude outputs/`.

## 1. Retirer l'étape Docker de setup.ps1

- Supprime entièrement le bloc « 5. Ancienne version Docker » (de `# ---- 5. Ancienne version Docker` jusqu'à la fin de ce bloc, juste avant `# ---- 6. Base et tests`). Cela retire aussi `$oldUrl` (lecture de `HOST_DATABASE_URL` dans `.env`), qui ne servait qu'au transfert Docker. La création de `.env` à l'étape 4 reste.
- Renumérote les étapes en 1/6 … 6/6 (Arrêt, Python, Chromium, Configuration, Base et tests, Raccourcis et démarrage), commentaires `# ---- N.` compris.
- Ligne 2 (commentaire) : retire « Pas de Docker : ».
- Texte de fin : « JobHunter tourne (plus besoin de Docker) et se relance… » devient « JobHunter tourne. » suivi de la phrase sur le démarrage avec Windows seulement si le démarrage automatique est actif (voir 3).
- setup.ps1 reste en ASCII, sans accents, et garde son BOM UTF-8 en tête (convention actuelle).

Dans `installateur/jobhunter.nsi` :
- commentaire d'en-tête ligne 3 : retire « transfert depuis la version Docker » ;
- `MUI_FINISHPAGE_TEXT` : plus aucune mention de Docker, ni de « fenêtre noire » (voir 2) ;
- garde les `Delete "$INSTDIR\Dockerfile"` et `docker-compose.yml` (nettoyage des restes, sans risque).

## 2. Mise en route pendant la page d'installation (sans console)

### setup.ps1 : nouveaux paramètres

`param([switch]$MiseAJour, [int]$Etape = 0, [switch]$Installateur)`

- `-Etape N` (1 à 6) : n'exécute que l'étape N. `-Etape 0` (défaut) : tout, comme aujourd'hui, pour installer.bat (mode développeur, comportement inchangé).
  Implémentation : chaque étape est entourée de `if ($Etape -eq 0 -or $Etape -eq N) { ... }`. Les variables communes (`$py`, `$ok`, fonctions `Step`/`Fail`/`Warn`) restent définies avant.
- Journal : avec `-Etape 1` ou `-Etape 0`, `Start-Transcript -Path setup.log -Force` (nouveau journal). Avec `-Etape` 2 à 6, `Start-Transcript -Path setup.log -Append`.
- Code de sortie : en fin de script, `Stop-Transcript`, puis `exit 1` si `$ok` est faux, sinon `exit 0`. Les avertissements (`Warn`, par exemple des tests en échec) ne changent pas le code de sortie. Le `exit 1` existant quand Python est introuvable reste.
- `-Installateur` : l'étape 6 ne lance PAS `demarrer.bat` (c'est la page de fin de l'installateur qui ouvre JobHunter), et le texte de fin n'est pas affiché. Sans `-Installateur`, comportement inchangé.

### jobhunter.nsi

- Ajoute `!include "LogicLib.nsh"` et `!include "Sections.nsh"`.
- Pages : WELCOME, DIRECTORY, **COMPONENTS** (nouveau, voir 3), INSTFILES, FINISH.
- `ShowInstDetails show`.
- Sections, dans cet ordre :
  1. `Section "JobHunter" SecMain` (SectionIn RO) : inchangée (fichiers, registre, raccourcis).
  2. `Section "Lancer JobHunter au démarrage de Windows" SecStartup` : optionnelle, cochée par défaut, corps vide (elle ne sert que de case à cocher).
  3. `Section "-MiseEnRoute" SecSetup` (cachée) :
     - si l'installation est silencieuse (`${If} ${Silent}`) : ne fait rien (la mise à jour silencieuse garde son chemin actuel dans `.onInstSuccess`, setup.ps1 -MiseAJour) ;
     - sinon :
       a. écrit la préférence `$INSTDIR\data\demarrage.json` : `{"demarrage_windows": true}` si `${SectionIsSelected} ${SecStartup}`, sinon `{"demarrage_windows": false}`, puis `Delete "$SMSTARTUP\JobHunter.lnk"` (FileOpen/FileWrite/FileClose ; crée `$INSTDIR\data` avant) ;
       b. pour N de 1 à 6 : `DetailPrint "Étape N/6 : <libellé>…"` puis
          `nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup.ps1" -Etape N -Installateur'`, puis `Pop $0`.
          Libellés : 1 Arrêt de JobHunter, 2 Python (peut prendre quelques minutes), 3 Chromium, 4 Fichiers de configuration, 5 Base de données et vérifications, 6 Raccourcis.
          Une instruction `nsExec` par étape fait avancer la barre de progression d'étape en étape. Écris les 6 appels à la main ou avec une macro `!macro EtapeSetup N LIBELLE`.
       c. si `$0` est différent de "0" : `MessageBox MB_ICONSTOP` « La mise en route a échoué à l'étape N/6 (<libellé>).$\r$\nLe détail est dans :$\r$\n$INSTDIR\setup.log$\r$\n$\r$\nTu peux réessayer plus tard avec « Installer JobHunter » dans le menu Démarrer. », puis `DetailPrint` du même chemin, puis `Abort`.
- Page de fin :
  - `MUI_FINISHPAGE_TITLE` « JobHunter est prêt » ;
  - `MUI_FINISHPAGE_TEXT` : « Ouvre ${APP} avec l'icône du bureau : un assistant te présente les fonctionnalités, branche ton IA et remplit ton profil à partir de ton CV. » (plus de fenêtre noire, plus de Docker) ;
  - `MUI_FINISHPAGE_RUN "$INSTDIR\JobHunter.exe"` avec `MUI_FINISHPAGE_RUN_TEXT` « Ouvrir JobHunter maintenant » ; supprime `MUI_FINISHPAGE_RUN_FUNCTION` et la fonction `RunSetup`.
- Texte de bienvenue : « démarre avec Windows » devient « peut démarrer avec Windows ».
- Descriptions de composants (facultatif) : `MUI_COMPONENTSPAGE_SMALLDESC`, avec une description courte pour SecStartup (« Icône près de l'horloge dès l'ouverture de session, sans ouvrir de fenêtre. Modifiable ensuite dans Réglages > Avancé. »).

## 3. Lancement au démarrage en option

### Préférence (source de vérité)

Fichier `data/demarrage.json` : `{"demarrage_windows": true|false}`. Absent = true (comportement actuel).

### setup.ps1, étape 6/6 (Raccourcis)

Remplace la création inconditionnelle de `Startup\JobHunter.lnk` par :
- lire `data\demarrage.json` s'il existe (`Get-Content -Raw | ConvertFrom-Json`, dans un try/catch ; fichier illisible = true) ;
- si `demarrage_windows` vaut `$false` : supprimer `Startup\JobHunter.lnk` s'il existe, et `Write-Host "Demarrage avec Windows desactive (Reglages > Avance pour le reactiver)"` ;
- sinon : créer le raccourci comme aujourd'hui (`Link ... "--cache"`).
Valable dans tous les modes, `-MiseAJour` compris : une mise à jour ne recrée jamais le raccourci si la préférence est false.

### app/demarrage.py (nouveau)

```python
def dossier_startup() -> Path        # Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
def raccourci() -> Path              # dossier_startup() / "JobHunter.lnk"
def preference() -> bool            # lit data/demarrage.json (get_settings().data_dir) ; absent/illisible -> True
def est_actif() -> bool              # raccourci().exists()
def disponible() -> bool             # sys.platform == "win32" and "APPDATA" in os.environ
def activer() -> None                # crée le raccourci via _creer_lnk, puis écrit la préférence true
def desactiver() -> None             # supprime le raccourci s'il existe (missing_ok), puis écrit la préférence false
def _cible() -> tuple[str, str]      # (cible, arguments) : ROOT/"JobHunter.exe" + "--cache" s'il existe,
                                     # sinon ROOT/".venv/Scripts/pythonw.exe" + "-m app.desktop --cache"
def _creer_lnk(lnk: Path, cible: str, arguments: str, dossier: Path, icone: Path | None) -> None
```
- `ROOT` = racine du projet (`Path(__file__).resolve().parent.parent`).
- `_creer_lnk` est la seule fonction qui touche au système : elle lance `powershell -NoProfile -Command` avec `WScript.Shell.CreateShortcut` (TargetPath, Arguments, WorkingDirectory = ROOT, IconLocation = ROOT/"jobhunter.ico" s'il existe sinon app/api/static/jobhunter.ico, WindowStyle 1, Description "JobHunter"), via `subprocess.run([...], check=True, creationflags=CREATE_NO_WINDOW sur Windows, timeout=30)`. Passe les chemins en arguments (`$args[0]`…), pas par interpolation de chaîne.
- En cas d'échec (`subprocess.CalledProcessError`, `OSError`, `TimeoutExpired`), `activer()` lève `RuntimeError("Impossible de créer le raccourci de démarrage : …")` et n'écrit pas la préférence.

### Réglages > Avancé

- Dans `reglages.html`, onglet Avancé, ajoute un panneau en tête (avant « Version ») :
  - `<h2>Démarrage de Windows</h2>`, puis un formulaire `POST /reglages/demarrage` avec `ui.switch('demarrage_windows', 'Lancer JobHunter au démarrage de Windows', <état>, 'Icône près de l’horloge dès l’ouverture de session, sans fenêtre. Les alertes, relances et comptes rendus tournent alors tout seuls.')`, et `save_bar('Enregistrer')` ;
  - si `demarrage_disponible` est faux (hors Windows), affiche à la place `<p class="muted">Disponible seulement sous Windows.</p>`.
- Dans `reglages_web.py` :
  - `_context` ajoute `demarrage_actif` (= `demarrage.est_actif()`) et `demarrage_disponible` ;
  - nouvelle route `POST /reglages/demarrage` : case cochée (`form.get("demarrage_windows")` présent et différent de "false"/"0", même logique que les autres interrupteurs) → `activer()`, sinon `desactiver()` ; `RuntimeError`/`OSError` → `_error(request, "avance", e)` ; succès → `_saved("avance")`.

## Tests (tests/test_demarrage.py)

Tous avec `tmp_path` et `monkeypatch`, sans créer de vrai raccourci :
1. `activer()` appelle `_creer_lnk` (mocké, qui crée un fichier vide) avec `raccourci()` dans le dossier Startup mocké, puis `preference()` est True et `est_actif()` est True.
2. `desactiver()` supprime le fichier .lnk existant ; `preference()` est False ; un second appel ne plante pas (raccourci déjà absent).
3. `_creer_lnk` qui lève `CalledProcessError` → `activer()` lève `RuntimeError` et la préférence n'est pas écrite.
4. `_cible()` : renvoie JobHunter.exe + "--cache" si le fichier existe (ROOT monkeypatché vers tmp_path), sinon pythonw + "-m app.desktop --cache".
5. Route : `POST /reglages/demarrage` avec `demarrage_windows=on` appelle `activer` ; sans le champ, appelle `desactiver` (fonctions mockées), avec une réponse de redirection 303. Utilise le client de test comme dans `tests/test_reglages.py`.
6. Statique : `setup.ps1` ne contient plus « docker » (insensible à la casse) et contient « 6/6 » mais pas « 7/7 » ; dans `installateur/jobhunter.nsi`, la ligne `MUI_FINISHPAGE_TEXT` ne contient ni « Docker » ni « fenêtre noire », et le fichier contient `nsExec::ExecToLog` et `SecStartup`.

Critère final : `.venv\Scripts\python.exe -m pytest -q` passe en entier (583 tests avant ce lot).

## Corrections après relecture (essai 2)

Tout le reste est bon : ne modifie QUE `app/demarrage.py` et `tests/test_demarrage.py`.

1. Bug dans `_creer_lnk` : avec `powershell -Command <script> arg1 arg2`, PowerShell ne remplit PAS `$args` ;
   les arguments suivants sont recollés au texte de la commande (vérifié : `$args.Count` vaut 0 et
   `C:\a b\x.lnk` est coupé à l'espace). Le chemin du dossier Startup contient « Start Menu » : la création échoue toujours.
   Correction : passer les valeurs par variables d'environnement.
   - `_SCRIPT_LNK` utilise `$env:JH_LNK`, `$env:JH_CIBLE`, `$env:JH_ARGS`, `$env:JH_DOSSIER`, `$env:JH_ICONE`
     (au lieu de `$args[0]` … `$args[4]`) ;
   - `subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT_LNK], env={**os.environ, "JH_LNK": ..., ...}, check=True, timeout=30, creationflags=...)` :
     plus aucun chemin dans la liste de commande ;
   - corrige la docstring en conséquence.
2. Ajoute un test : `_creer_lnk` avec `subprocess.run` mocké → la liste de commande ne contient aucun des chemins,
   et `env` contient `JH_LNK` (chemin avec un espace, par ex. `tmp_path / "Start Menu" / "JobHunter.lnk"`), `JH_CIBLE`, `JH_ARGS`, `JH_DOSSIER`, `JH_ICONE`.
