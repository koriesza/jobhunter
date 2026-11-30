# publier_version.ps1 - publie une nouvelle version de JobHunter (lance par publier_version.bat) :
#   1. numero de version et notes (le Bloc-notes s'ouvre),
#   2. commit "Version X.Y.Z" envoye sur GitHub,
#   3. construction de JobHunter-Setup.exe,
#   4. release GitHub avec le Setup : les JobHunter installes la proposent en un clic.
$ErrorActionPreference = "Continue"   # git et gh ecrivent sur stderr sans que ce soit une erreur
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$repo = "koriesza/jobhunter"
function Stop-With($m) { Write-Host "`n$m" -ForegroundColor Red; exit 1 }
function G { git -c safe.directory=* @args }

# --- outil GitHub
$gh = (Get-Command gh -ErrorAction SilentlyContinue).Source
if (-not $gh -and (Test-Path "$env:ProgramFiles\GitHub CLI\gh.exe")) { $gh = "$env:ProgramFiles\GitHub CLI\gh.exe" }
if (-not $gh) {
    Write-Host "Installation de l'outil GitHub (gh), une seule fois..."
    winget install --id GitHub.cli -e --accept-source-agreements --accept-package-agreements | Out-Host
    $gh = "$env:ProgramFiles\GitHub CLI\gh.exe"
    if (-not (Test-Path $gh)) { Stop-With "L'outil GitHub n'a pas pu etre installe : https://cli.github.com" }
}
& $gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Connexion a GitHub : valide le code dans la page qui s'ouvre."
    & $gh auth login --hostname github.com --git-protocol https --web
    if ($LASTEXITCODE -ne 0) { Stop-With "Connexion a GitHub annulee." }
}

# --- tout doit deja etre publie
if (G status --porcelain) { Stop-With "Des modifications ne sont pas encore sur GitHub : publie-les d'abord, puis relance." }
G fetch -q origin main
if ((G rev-parse HEAD) -ne (G rev-parse origin/main)) { Stop-With "Ton dossier et GitHub ne sont pas identiques : publie (ou mets a jour) d'abord." }

# --- numero de version
$init = Get-Content "$root\app\__init__.py" -Raw -Encoding UTF8
if ($init -notmatch '__version__\s*=\s*"(\d+)\.(\d+)\.(\d+)"') { Stop-With "Version introuvable dans app\__init__.py" }
$cur = "$($Matches[1]).$($Matches[2]).$($Matches[3])"
& $gh release view "v$cur" --repo $repo *> $null
$suggest = if ($LASTEXITCODE -ne 0) { $cur } else { "$($Matches[1]).$($Matches[2]).$([int]$Matches[3] + 1)" }
Write-Host "Version actuelle : $cur"
$v = Read-Host "Numero de la nouvelle version [Entree = $suggest]"
if (-not $v) { $v = $suggest }
$v = $v.Trim().TrimStart("v", "V")
if ($v -notmatch '^\d+\.\d+\.\d+$') { Stop-With "Format attendu : 2.3.1" }
& $gh release view "v$v" --repo $repo *> $null
if ($LASTEXITCODE -eq 0) { Stop-With "La version $v existe deja sur GitHub." }

# --- notes de version
$notes = Join-Path $env:TEMP "jobhunter_notes_$v.md"
if (-not (Test-Path $notes)) {
    $tpl = "## JobHunter $v`r`n`r`n### Nouveautes`r`n- `r`n`r`n### Corrections`r`n- `r`n"
    [IO.File]::WriteAllText($notes, $tpl, (New-Object Text.UTF8Encoding $false))
}
Start-Process notepad.exe -ArgumentList "`"$notes`""
Write-Host "Le Bloc-notes s'est ouvert : ecris les nouveautes (une ligne par point, commencant par - ), enregistre (Ctrl+S)."
Read-Host "Puis appuie sur Entree ici" | Out-Null
$txt = (Get-Content $notes -Raw -Encoding UTF8)
if (-not ($txt -match '-\s*\S')) { Stop-With "Notes vides : rien n'a ete publie." }

# --- commit de la version
if ($v -ne $cur) {
    $init = $init -replace '__version__\s*=\s*"[^"]*"', "__version__ = `"$v`""
    [IO.File]::WriteAllText("$root\app\__init__.py", $init, (New-Object Text.UTF8Encoding $false))
    G add app/__init__.py
    G commit -q -m "Version $v"
    G push -q origin main
    if ($LASTEXITCODE -ne 0) { Stop-With "Envoi sur GitHub impossible (verifie ta connexion)." }
}

# --- Setup puis release
& "$PSScriptRoot\construire_setup.ps1"
if (-not $?) { Stop-With "Le Setup n'a pas pu etre construit (voir le message ci-dessus)." }
& $gh release create "v$v" "$root\partage\JobHunter-Setup.exe" --repo $repo --target main --title "JobHunter $v" --notes-file $notes
if ($LASTEXITCODE -ne 0) { Stop-With "La release n'a pas ete creee (voir le message ci-dessus)." }
Write-Host "`nJobHunter $v est publie : https://github.com/$repo/releases/tag/v$v" -ForegroundColor Green
Write-Host "Les JobHunter installes le proposeront dans la journee (bandeau + notification)."
