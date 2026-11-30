@echo off
rem Ce fichier peut etre remplace par la mise a jour : on l'execute depuis une copie temporaire
if not "%~1"=="--copie" (
  copy /y "%~f0" "%TEMP%\jobhunter_mise_a_jour.bat" >nul
  "%TEMP%\jobhunter_mise_a_jour.bat" --copie "%~dp0"
)
cd /d "%~2"
echo.
echo === Mise a jour de JobHunter depuis GitHub ===
echo Tes fichiers perso (.env, profil, criteres, data) ne sont pas touches.
echo.
where git >nul 2>nul
if errorlevel 1 (
  echo Git n est pas installe. Installe-le depuis https://git-scm.com/download/win puis relance ce fichier.
  pause
  exit /b 1
)
if not exist .git (
  echo Premier branchement de ce dossier sur GitHub...
  git init -q -b main
  git remote add origin https://github.com/koriesza/jobhunter.git
)
git fetch origin main
if errorlevel 1 (
  echo ECHEC : impossible de telecharger la mise a jour. Verifie ta connexion et ton acces au depot GitHub.
  pause
  exit /b 1
)
git reset -q --hard origin/main
echo Code a jour :
git log -1 --format="  %%h - %%s (%%cd)" --date=format:"%%d/%%m/%%Y %%H:%%M"
echo.
echo Installation des nouveautes et relance de JobHunter...
powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1 -MiseAJour
pause
exit /b 0
