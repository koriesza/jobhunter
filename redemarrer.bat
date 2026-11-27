@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Rechargement de la configuration (.env, criteres, profil)...
docker compose up -d --build
docker compose restart api worker beat
echo.
echo Dashboard : http://localhost:8765
pause
