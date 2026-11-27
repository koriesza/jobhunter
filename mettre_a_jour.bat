@echo off
chcp 65001 >nul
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
git log -1 --format="  %h - %s (%cd)" --date=format:"%d/%m/%Y %H:%M"
echo.
call :ensure_docker
if errorlevel 1 (
  pause
  exit /b 1
)
echo Relance de JobHunter avec la nouvelle version (1 a 3 min)...
docker compose up -d --build
if errorlevel 1 (
  echo ECHEC : la relance de JobHunter a echoue, regarde le message ci-dessus.
  pause
  exit /b 1
)
echo.
echo TERMINE. Dashboard : http://localhost:8765
pause
exit /b 0

:ensure_docker
set "PATH=%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin;%ProgramFiles%\Docker\Docker\resources\bin;%PATH%"
docker info >nul 2>&1
if not errorlevel 1 exit /b 0
echo Docker Desktop est ferme : je le demarre (jusqu'a 3 min)...
set "DD=%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe"
if not exist "%DD%" set "DD=%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
if not exist "%DD%" (
  echo Docker Desktop introuvable : ouvre-le toi-meme puis relance ce fichier.
  exit /b 1
)
start "" "%DD%"
set /a T=0
:wait_docker
timeout /t 5 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 (
  echo Docker est pret.
  exit /b 0
)
set /a T+=5
if %T% lss 180 goto wait_docker
echo Docker ne repond toujours pas : ouvre Docker Desktop, attends "Engine running", puis relance ce fichier.
exit /b 1
