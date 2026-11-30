@echo off
rem Ouvre JobHunter : le lance en arriere-plan s'il ne tourne pas, puis ouvre le dashboard.
rem   demarrer.bat --silencieux  : lance sans rien ouvrir (demarrage de Windows)
rem   demarrer.bat --navigateur  : ouvre dans un onglet du navigateur au lieu de la fenetre JobHunter
cd /d "%~dp0"
title JobHunter
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYW%" (
  echo JobHunter n'est pas encore installe : double-clic sur installer.bat.
  pause
  exit /b 1
)
call :up
if not errorlevel 1 goto ready
echo Demarrage de JobHunter...
start "" "%PYW%" -m app.run
set /a T=0
:wait
timeout /t 2 /nobreak >nul
call :up
if not errorlevel 1 goto ready
set /a T+=2
if %T% lss 90 goto wait
echo JobHunter ne repond pas. Le detail est dans data\jobhunter.log ; relance installer.bat si besoin.
pause
exit /b 1
:ready
if /i "%~1"=="--silencieux" exit /b 0
if /i "%~1"=="--navigateur" goto tab
rem Fenetre JobHunter a part (sans barre d'adresse), avec Edge ou Chrome ; sinon un onglet du navigateur
set "APPWIN=--app=http://localhost:8765 --user-data-dir="%LOCALAPPDATA%\JobHunter\fenetre" --no-first-run --no-default-browser-check --window-size=1440,920"
set "B=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%B%" set "B=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not exist "%B%" set "B=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%B%" set "B=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
if not exist "%B%" goto tab
start "" "%B%" %APPWIN%
exit /b 0
:tab
start "" http://localhost:8765
exit /b 0

:up
powershell -NoProfile -Command "try { $r = Invoke-WebRequest http://127.0.0.1:8765/sante -UseBasicParsing -TimeoutSec 2; if ($r.Content -match 'jobhunter') { exit 0 } } catch { }; exit 1"
exit /b %errorlevel%
