# construire_setup.ps1 - fabrique partage\JobHunter-Setup.exe a partir du dernier commit (git HEAD).
# Installe NSIS (le constructeur d'installateurs) la premiere fois. Appele par publier_version.bat.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$init = Get-Content "$root\app\__init__.py" -Raw -Encoding UTF8
if ($init -notmatch '__version__\s*=\s*"(\d+\.\d+\.\d+)"') { throw "Version introuvable dans app\__init__.py" }
$version = $Matches[1]

# --- NSIS
$nsis = (Get-Command makensis -ErrorAction SilentlyContinue).Source
if (-not $nsis) {
    $nsis = @("${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $nsis) {
    Write-Host "Installation de NSIS (constructeur d'installateurs), une seule fois..."
    winget install --id NSIS.NSIS -e --accept-source-agreements --accept-package-agreements | Out-Host
    $nsis = @("${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $nsis) { throw "NSIS introuvable : installe-le depuis https://nsis.sourceforge.io puis relance." }
}

# --- Copie propre du depot (seulement ce qui est publie sur GitHub : jamais .env, profil, criteres ni data)
$work = Join-Path $env:TEMP "jobhunter_setup_$version"
if (Test-Path $work) { Remove-Item $work -Recurse -Force }
New-Item -ItemType Directory -Force "$work\src" | Out-Null
git -c safe.directory=* archive --format=zip -o "$work\src.zip" HEAD
if ($LASTEXITCODE -ne 0) { throw "git archive a echoue" }
Expand-Archive "$work\src.zip" -DestinationPath "$work\src" -Force
foreach ($perso in @(".env", "config\profil_maitre.json", "config\criteres.yaml")) {
    if (Test-Path "$work\src\$perso") { throw "Fichier personnel dans le depot : $perso (rien n'a ete construit)" }
}

New-Item -ItemType Directory -Force "$root\partage" | Out-Null
$out = "$root\partage\JobHunter-Setup.exe"
& $nsis /V2 "/DVERSION=$version" "/DSOURCE=$work\src" "/DOUTFILE=$out" "$PSScriptRoot\jobhunter.nsi"
if ($LASTEXITCODE -ne 0) { throw "makensis a echoue" }
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Setup $version pret : $out" -ForegroundColor Green
