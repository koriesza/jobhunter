@echo off
rem Ouvre JobHunter (fenetre + icone pres de l'horloge). Meme chose que JobHunter.exe.
rem   demarrer.bat --cache       : demarre sans ouvrir la fenetre (demarrage de Windows)
rem   demarrer.bat --navigateur  : ouvre dans un onglet du navigateur au lieu de la fenetre JobHunter
cd /d "%~dp0"
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYW%" (
  echo JobHunter n'est pas encore installe : double-clic sur installer.bat.
  pause
  exit /b 1
)
set "OPT=%~1"
if /i "%OPT%"=="--silencieux" set "OPT=--cache"
start "" "%PYW%" -m app.desktop %OPT%
exit /b 0
