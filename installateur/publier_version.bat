@echo off
rem Publie une nouvelle version de JobHunter : numero, notes, Setup, release GitHub.
rem Les JobHunter installes (Setup) la proposent ensuite en un clic.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publier_version.ps1"
pause
