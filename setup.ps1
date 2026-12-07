# setup.ps1 - installation, reparation ou mise a jour de JobHunter (lance par installer.bat)
# Un environnement Python (.venv) + Chromium, une base SQLite dans data\.
param([switch]$MiseAJour, [int]$Etape = 0, [switch]$Installateur)
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
# Tout en UTF-8 : sinon la console lit les programmes dans l'ancien format des consoles francaises
# (barres de progression en "OuaOua...", "prUtes" au lieu de "pretes" ; idem dans setup.log)
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
$OutputEncoding = New-Object System.Text.UTF8Encoding $false
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

# Journal : -Etape 0 ou 1 repart a zero, les etapes 2 a 6 s'ajoutent a la suite
if ($Etape -eq 0 -or $Etape -eq 1) { Start-Transcript -Path "$PSScriptRoot\setup.log" -Force | Out-Null }
else { Start-Transcript -Path "$PSScriptRoot\setup.log" -Append | Out-Null }
$ok = $true
$demarrageActif = $true
$py = "$PSScriptRoot\.venv\Scripts\python.exe"

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ECHEC : $m" -ForegroundColor Red; $script:ok = $false }
function Warn($m) { Write-Host "Attention : $m" -ForegroundColor Yellow }

# ---- 1. Arret
if ($Etape -eq 0 -or $Etape -eq 1) {
Step "1/6 Arret de JobHunter s'il tourne"
& "$PSScriptRoot\arreter.bat" --silencieux
}

# ---- 2. Python
if ($Etape -eq 0 -or $Etape -eq 2) {
Step "2/6 Python (environnement .venv)"
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = "$PSScriptRoot\tools\uv.exe" }
if (-not (Test-Path $uv)) {
    Write-Host "Telechargement de uv (installe Python pour JobHunter, sans toucher au reste du PC)..."
    try {
        New-Item -ItemType Directory -Force -Path "$PSScriptRoot\tools" | Out-Null
        $zip = "$env:TEMP\uv-jobhunter.zip"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip -UseBasicParsing
        Expand-Archive $zip -DestinationPath "$PSScriptRoot\tools" -Force
        Remove-Item $zip -ErrorAction SilentlyContinue
    } catch { Warn "uv n'a pas pu etre telecharge ($($_.Exception.Message)) : j'essaie avec le Python du PC." }
}
$venvOk = $false
if (Test-Path $py) {
    & $py -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
    $venvOk = ($LASTEXITCODE -eq 0)
    if (-not $venvOk) { Write-Host "Ancien Python dans .venv : environnement recree."; Remove-Item -Recurse -Force .venv }
}
if (Test-Path $uv) {
    if (-not $venvOk) { & $uv venv .venv --python 3.12 2>&1 | Write-Host }
    & $uv pip install --python $py -r requirements.txt 2>&1 | Write-Host
    if ($LASTEXITCODE -ne 0) { Fail "installation des bibliotheques Python (voir ci-dessus)" }
} else {
    if (-not $venvOk) {
        foreach ($v in "3.13", "3.12", "3.11") { py -$v -m venv .venv 2>$null; if (Test-Path $py) { break } }
    }
    if (Test-Path $py) {
        & $py -m pip install --upgrade pip -q
        & $py -m pip install -r requirements.txt -q
        if ($LASTEXITCODE -ne 0) { Fail "pip install" }
    } else {
        Fail "Python introuvable. Installe Python 3.12 depuis https://www.python.org (coche 'Add to PATH'), puis relance installer.bat."
        Stop-Transcript | Out-Null; exit 1
    }
}
if (Test-Path $py) { Write-Host "Python OK : $(& $py --version)" }
}

# ---- 3. Chromium
if ($Etape -eq 0 -or $Etape -eq 3) {
Step "3/6 Chromium (PDF des CV et formulaires de candidature)"
& $py -m playwright install chromium 2>&1 | Write-Host
if ($LASTEXITCODE -ne 0) { Fail "installation de Chromium" }
}

# ---- 4. Configuration
if ($Etape -eq 0 -or $Etape -eq 4) {
Step "4/6 Fichiers de configuration"
if (-not (Test-Path .env)) {
    [IO.File]::WriteAllText("$PSScriptRoot\.env", (Get-Content .env.example -Raw))   # UTF-8 sans BOM
    Write-Host ".env cree"
} else { Write-Host ".env deja present, conserve" }
# Pas de copie des exemples : au premier lancement, l'application cree elle-meme un config\criteres.yaml
# propre (postes_cibles et titres_proches vides) et le profil d'exemple reste detecte comme tel.
if (-not (Test-Path config\criteres.yaml)) { Write-Host "config\criteres.yaml sera cree propre au premier lancement" }
if (-not (Test-Path config\profil_maitre.json)) { Write-Host "config\profil_maitre.json sera cree au premier lancement" }
New-Item -ItemType Directory -Force -Path data\output | Out-Null
}

# ---- 5. Base et tests
if ($Etape -eq 0 -or $Etape -eq 5) {
Step "5/6 Base de donnees et tests"
& $py -m app.db --init 2>&1 | Write-Host
if ($LASTEXITCODE -ne 0) { Fail "creation de la base" }
if (-not $MiseAJour) {
    $testLog = Join-Path $PSScriptRoot "data\tests.log"
    New-Item -ItemType Directory -Force (Split-Path $testLog) | Out-Null
    & $py -m pytest -q -p no:cacheprovider tests 2>&1 | Out-File -Encoding utf8 $testLog
    $testCode = $LASTEXITCODE
    Get-Content $testLog -Tail 3 | Write-Host
    if ($testCode -ne 0) { Warn "certains tests ont echoue (JobHunter reste utilisable). Detail complet dans data\tests.log" }
}
}

# ---- 6. Raccourcis et demarrage
if ($Etape -eq 0 -or $Etape -eq 6) {
Step "6/6 Raccourcis et demarrage"

$sh = New-Object -ComObject WScript.Shell
$ico = @("$PSScriptRoot\jobhunter.ico", "$PSScriptRoot\app\api\static\jobhunter.ico") | Where-Object { Test-Path $_ } | Select-Object -First 1
# JobHunter.exe lance la fenetre et l'icone pres de l'horloge ; sans lui, on passe directement par pythonw
$exe = "$PSScriptRoot\JobHunter.exe"
$pyw = "$PSScriptRoot\.venv\Scripts\pythonw.exe"

function Link($path, $arguments) {
    $l = $sh.CreateShortcut($path)
    if (Test-Path $exe) { $l.TargetPath = $exe; $l.Arguments = $arguments }
    else { $l.TargetPath = $pyw; $l.Arguments = ("-m app.desktop " + $arguments).Trim() }
    $l.WorkingDirectory = $PSScriptRoot; $l.WindowStyle = 1; $l.Description = "JobHunter"
    if ($ico) { $l.IconLocation = $ico }; $l.Save()
}

$desk = [Environment]::GetFolderPath("Desktop")
Link "$desk\JobHunter.lnk" ""; Write-Host "Raccourci JobHunter sur le bureau (ouvre la fenetre JobHunter)"
# Menu Demarrer (JobHunter-Setup.exe a deja son dossier JobHunter dans le menu : pas de doublon)
$progs = [Environment]::GetFolderPath("Programs")
if (Test-Path "$progs\JobHunter\JobHunter.lnk") { Link "$progs\JobHunter\JobHunter.lnk" "" }
else { Link "$progs\JobHunter.lnk" "" }
Write-Host "JobHunter ajoute au menu Demarrer"
# Demarre avec Windows, sans fenetre, sauf si data\demarrage.json demande l'inverse (Reglages > Avance)
$demarrageActif = $true
if (Test-Path "$PSScriptRoot\data\demarrage.json") {
    try {
        $j = Get-Content "$PSScriptRoot\data\demarrage.json" -Raw | ConvertFrom-Json
        if ($null -ne $j.demarrage_windows) { $demarrageActif = [bool]$j.demarrage_windows }
    } catch { $demarrageActif = $true }
}
$startupLnk = "$([Environment]::GetFolderPath('Startup'))\JobHunter.lnk"
if ($demarrageActif -eq $false) {
    if (Test-Path $startupLnk) { Remove-Item -Force $startupLnk }
    Write-Host "Demarrage avec Windows desactive (Reglages > Avance pour le reactiver)"
} else {
    Link $startupLnk "--cache"
    Write-Host "JobHunter demarrera avec Windows (icone pres de l'horloge)"
}
$busy = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($busy) {
    $p = (Get-Process -Id $busy.OwningProcess -ErrorAction SilentlyContinue).ProcessName
    if ($p -notlike "python*") { Fail "le port 8765 est utilise par '$p' : ferme ce programme puis relance installer.bat" }
}
# En mode installateur, c'est la page de fin du Setup qui ouvre JobHunter
if (-not $Installateur) { & "$PSScriptRoot\demarrer.bat" }
}

Write-Host ""
if ($ok) { Write-Host "INSTALLATION TERMINEE : http://localhost:8765" -ForegroundColor Green }
else { Write-Host "INSTALLATION INCOMPLETE : voir les lignes ECHEC ci-dessus (copie dans setup.log)" -ForegroundColor Red }
if (-not $Installateur) {
Write-Host "JobHunter tourne."
if ($demarrageActif) { Write-Host "Il se relance a chaque demarrage de Windows (icone pres de l'horloge)." }
Write-Host @"
  - Ouvrir : icone JobHunter du bureau ou du menu Demarrer, ou clic sur l'icone pres de l'horloge
  - Fermer la fenetre ne coupe pas JobHunter. Pour l'arreter : clic droit sur l'icone pres de l'horloge > Quitter
  - Relancer : redemarrer.bat
  - Au premier lancement, l'assistant de demarrage te guide (IA, Gmail, recherche, profil).
"@
}
Stop-Transcript | Out-Null
if (-not $ok) { exit 1 }
exit 0
