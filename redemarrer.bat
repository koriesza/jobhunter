@echo off
rem Relance JobHunter (apres une modification des reglages avances ou du code).
cd /d "%~dp0"
call arreter.bat --silencieux
timeout /t 2 /nobreak >nul
call demarrer.bat
