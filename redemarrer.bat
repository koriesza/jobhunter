@echo off
chcp 65001 >nul
cd /d "%~dp0"
call :ensure_docker
if errorlevel 1 (
  pause
  exit /b 1
)
echo Rechargement de la configuration (.env, criteres, profil)...
docker compose up -d --build
docker compose restart api worker beat
echo.
echo Dashboard : http://localhost:8765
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
