# setup.ps1 - installation complete de JobHunter (lance par installer.bat)
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
Start-Transcript -Path "$PSScriptRoot\setup.log" -Force | Out-Null
$ok = $true
function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ECHEC : $m" -ForegroundColor Red; $script:ok = $false }

# ---------------------------------------------------------------- 1. Docker
Step "1/7 Docker Desktop"
foreach ($d in "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin", "$env:ProgramFiles\Docker\Docker\resources\bin") {
    if ((Test-Path $d) -and ($env:PATH -notlike "*$d*")) { $env:PATH = "$d;$env:PATH" }
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    $exe = @("$env:LOCALAPPDATA\Programs\DockerDesktop\Docker Desktop.exe",
             "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $exe) { Fail "Docker Desktop introuvable"; Stop-Transcript; exit 1 }
    Write-Host "Demarrage de Docker Desktop (jusqu'a 3 min)..."
    Start-Process $exe
    $t = 0
    do { Start-Sleep 5; $t += 5; docker info *> $null } while ($LASTEXITCODE -ne 0 -and $t -lt 180)
    if ($LASTEXITCODE -ne 0) {
        Fail "Docker ne repond pas. Ouvre Docker Desktop, accepte les conditions s'il les affiche, attends 'Engine running', puis relance installer.bat."
        Stop-Transcript; exit 1
    }
}
Write-Host "Docker OK : $(docker version --format '{{.Server.Version}}')"

# ---------------------------------------------------------------- 2. Configuration
Step "2/7 Fichiers de configuration"
if (-not (Test-Path .env)) {
    $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
    $content = (Get-Content .env.example -Raw) -replace 'change-moi', $pw
    [IO.File]::WriteAllText("$PSScriptRoot\.env", $content)   # UTF-8 sans BOM (lisible par Docker et Python)
    Write-Host ".env cree (mot de passe Postgres genere automatiquement)"
} else { Write-Host ".env deja present, conserve" }
if (-not (Test-Path config\profil_maitre.json)) {
    Copy-Item config\profil_maitre.example.json config\profil_maitre.json
    Write-Host "config\profil_maitre.json cree depuis l'exemple : A REMPLIR avec ton vrai parcours"
}
if (-not (Test-Path config\criteres.yaml)) {
    Copy-Item config\criteres.example.yaml config\criteres.yaml
    Write-Host "config\criteres.yaml cree depuis l'exemple : A ADAPTER (postes, villes)"
}

# ---------------------------------------------------------------- 3. Ports
Step "3/7 Ports 5432 et 8765"
foreach ($port in 5432, 8765) {
    $busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($busy) {
        $p = (Get-Process -Id $busy[0].OwningProcess -ErrorAction SilentlyContinue).ProcessName
        if ($p -notmatch 'docker|wslrelay|com.docker|vpnkit') { Fail "le port $port est deja utilise par '$p' : ferme ce programme ou change le port dans docker-compose.yml"; Stop-Transcript; exit 1 }
    }
}

# ---------------------------------------------------------------- 4. Conteneurs
Step "4/7 Construction et demarrage des conteneurs (5 a 10 min la premiere fois)"
docker compose up -d --build 2>&1 | Write-Host
if ($LASTEXITCODE -ne 0) { Fail "docker compose up" } else { docker compose ps }

# ---------------------------------------------------------------- 5. Tests
Step "5/7 Tests automatiques (LLM simule)"
docker compose run --rm api pytest -q -p no:cacheprovider 2>&1 | Write-Host
if ($LASTEXITCODE -ne 0) { Fail "tests" }

# ---------------------------------------------------------------- 6. Agent 4 sur Windows
Step "6/7 Environnement Python Windows pour l'Agent 4"
if (-not (Test-Path .venv\Scripts\python.exe)) {
    $made = $false
    foreach ($v in "3.13", "3.12", "3.11") {
        py -$v -m venv .venv 2>$null
        if ($LASTEXITCODE -eq 0 -and (Test-Path .venv\Scripts\python.exe)) { Write-Host "venv cree avec Python $v"; $made = $true; break }
    }
    if (-not $made) { Fail "aucun Python 3.11 a 3.13 trouve via 'py'" }
}
if (Test-Path .venv\Scripts\python.exe) {
    .venv\Scripts\python.exe -m pip install --upgrade pip -q
    .venv\Scripts\python.exe -m pip install -r requirements-host.txt -q
    if ($LASTEXITCODE -ne 0) { Fail "pip install" }
    .venv\Scripts\python.exe -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { Fail "playwright install" }
}

# ---------------------------------------------------------------- 7. Verification
Step "7/7 Verification du dashboard"
$up = $false
for ($i = 0; $i -lt 30 -and -not $up; $i++) {
    try { $r = Invoke-WebRequest http://localhost:8765 -UseBasicParsing -TimeoutSec 3; $up = ($r.Content -match 'JobHunter') } catch { }
    if (-not $up) { Start-Sleep 2 }
}
if ($up) { Write-Host "Dashboard OK : http://localhost:8765"; Start-Process "http://localhost:8765" } else { Fail "le dashboard ne repond pas" }

Write-Host ""
if ($ok) {
    Write-Host "INSTALLATION TERMINEE" -ForegroundColor Green
} else {
    Write-Host "INSTALLATION INCOMPLETE : voir les lignes ECHEC ci-dessus (copie aussi dans setup.log)" -ForegroundColor Red
}
Write-Host @"

Reste a faire de ton cote (voir README.md) :
  1. Ouvrir .env : coller GEMINI_API_KEY, GMAIL_ADDRESS et GMAIL_APP_PASSWORD
  2. Remplir config\profil_maitre.json avec ton vrai parcours, puis config\criteres.yaml
  3. Double-clic sur redemarrer.bat pour recharger la configuration
Tester l'Agent 4 : double-clic sur demo_agent4.bat
"@
Stop-Transcript | Out-Null
