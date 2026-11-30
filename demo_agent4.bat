@echo off
chcp 65001 >nul
cd /d "%~dp0"
.venv\Scripts\python.exe scripts\fill_form_demo.py
pause
