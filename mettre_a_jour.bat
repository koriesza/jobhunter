@echo off
chcp 65001 >nul
cd /d "%~dp0"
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
git log -1 --format="  %h - %s (%cd)" --date=format:"%d/%m/%Y %H:%M"
echo.
echo Relance de JobHunter avec la nouvelle version (1 a 3 min)...
docker compose up -d --build
if errorlevel 1 (
  echo ECHEC : Docker Desktop est-il ouvert ?
  pause
  exit /b 1
)
echo.
echo TERMINE. Dashboard : http://localhost:8765
pause
