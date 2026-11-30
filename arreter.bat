@echo off
rem Arrete JobHunter (le dashboard et les taches de fond).
cd /d "%~dp0"
powershell -NoProfile -Command ^
  "$done = $false;" ^
  "if (Test-Path 'data\jobhunter.pid') { $p = Get-Process -Id ([int](Get-Content 'data\jobhunter.pid')) -ErrorAction SilentlyContinue;" ^
  "  if ($p -and $p.ProcessName -like 'python*') { Stop-Process -Id $p.Id -Force; $done = $true }; Remove-Item 'data\jobhunter.pid' -ErrorAction SilentlyContinue };" ^
  "if (-not $done) { $c = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1;" ^
  "  if ($c) { $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -like 'python*') { Stop-Process -Id $p.Id -Force; $done = $true } } };" ^
  "if ($done) { 'JobHunter est arrete.' } else { 'JobHunter ne tournait pas.' }"
if /i not "%~1"=="--silencieux" pause
