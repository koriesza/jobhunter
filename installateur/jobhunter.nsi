; JobHunter — installateur Windows (NSIS)
; Installe les fichiers dans le dossier de l'utilisateur (sans droits administrateur),
; crée les raccourcis, puis fait la mise en route (Python, Chromium, vérifications) sans ouvrir de console.
; Réinstaller par-dessus met le programme à jour sans toucher à .env, config\ ni data\.
;
; Construit par installateur\construire_setup.ps1 (appelé par publier_version.bat) :
;   makensis /DVERSION=2.3.0 /DSOURCE=<copie du dépôt> /DOUTFILE=<...\JobHunter-Setup.exe> jobhunter.nsi
; En silencieux (/S /D=<dossier>), comme le lance la mise à jour intégrée, il enchaîne sur
; setup.ps1 -MiseAJour (nouvelles bibliothèques) qui rouvre JobHunter.

Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "Sections.nsh"

!define APP "JobHunter"
!ifndef VERSION
  !define VERSION "0.0.0"
!endif
!ifndef SOURCE
  !define SOURCE "JobHunter"
!endif
!ifndef OUTFILE
  !define OUTFILE "JobHunter-Setup.exe"
!endif
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"

Name "${APP}"
OutFile "${OUTFILE}"
InstallDir "$PROFILE\${APP}"
InstallDirRegKey HKCU "Software\${APP}" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${APP} ${VERSION}"
ShowInstDetails show

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1036 "ProductName" "${APP}"
VIAddVersionKey /LANG=1036 "FileDescription" "Installation de ${APP}"
VIAddVersionKey /LANG=1036 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1036 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1036 "LegalCopyright" "${APP}"

!define MUI_ICON "${SOURCE}\app\api\static\jobhunter.ico"
!define MUI_UNICON "${SOURCE}\app\api\static\jobhunter.ico"
!define MUI_ABORTWARNING

!define MUI_COMPONENTSPAGE_SMALLDESC
LangString DESC_SecStartup 1036 "Icône près de l'horloge dès l'ouverture de session, sans ouvrir de fenêtre. Modifiable ensuite dans Réglages > Avancé."

!define MUI_WELCOMEPAGE_TITLE "Installation de ${APP}"
!define MUI_WELCOMEPAGE_TEXT "${APP} cherche des offres d'emploi, les note avec une IA et peut préparer tes candidatures.$\r$\n$\r$\nCe qu'il te faut :$\r$\n  • Windows 10 ou 11, environ 1 Go libre et une connexion Internet pendant l'installation ;$\r$\n  • une clé d'IA gratuite ou payante (Mistral, Gemini ou ChatGPT), à coller ensuite dans l'assistant.$\r$\n$\r$\nJobHunter a sa propre fenêtre et une icône près de l'horloge, peut démarrer avec Windows, continue de travailler fenêtre fermée et se met à jour en un clic.$\r$\n$\r$\nTes réglages et tes candidatures restent sur ton PC."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES

!define MUI_FINISHPAGE_TITLE "JobHunter est prêt"
!define MUI_FINISHPAGE_TEXT "Ouvre ${APP} avec l'icône du bureau : un assistant te présente les fonctionnalités, branche ton IA et remplit ton profil à partir de ton CV."
!define MUI_FINISHPAGE_RUN "$INSTDIR\JobHunter.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Ouvrir JobHunter maintenant"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "French"

!macro StopJobHunter
  nsExec::Exec '"$SYSDIR\cmd.exe" /c cd /d "$INSTDIR" && arreter.bat --silencieux'
  Pop $0
!macroend

; Une étape de setup.ps1 par appel nsExec : la barre de progression avance étape par étape
!macro EtapeSetup N LIBELLE
  DetailPrint "Étape ${N}/6 : ${LIBELLE}…"
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup.ps1" -Etape ${N} -Installateur'
  Pop $0
  ${If} $0 != "0"
    MessageBox MB_ICONSTOP "La mise en route a échoué à l'étape ${N}/6 (${LIBELLE}).$\r$\nLe détail est dans :$\r$\n$INSTDIR\setup.log$\r$\n$\r$\nTu peux réessayer plus tard avec « Installer JobHunter » dans le menu Démarrer."
    DetailPrint "Échec à l'étape ${N}/6 (${LIBELLE}) : voir $INSTDIR\setup.log"
    Abort
  ${EndIf}
!macroend

Section "JobHunter" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  ; une version qui tourne déjà est arrêtée avant de remplacer ses fichiers
  IfFileExists "$INSTDIR\arreter.bat" 0 nostop
    !insertmacro StopJobHunter
  nostop:
  File /r "${SOURCE}\*.*"
  File "${SOURCE}\app\api\static\jobhunter.ico"
  ; restes de la version Docker
  Delete "$INSTDIR\Dockerfile"
  Delete "$INSTDIR\docker-compose.yml"
  Delete "$INSTDIR\requirements-host.txt"
  CreateDirectory "$INSTDIR\data\output"
  ; Installé par le Setup : les mises à jour passent par le bouton « Mettre à jour » de JobHunter.
  ; mettre_a_jour.bat (git) ne sert que dans un dossier suivi avec git.
  IfFileExists "$INSTDIR\.git\HEAD" +2 0
    Delete "$INSTDIR\mettre_a_jour.bat"

  WriteUninstaller "$INSTDIR\Desinstaller.exe"
  WriteRegStr HKCU "Software\${APP}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\${APP}" "Version" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\jobhunter.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Desinstaller.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1

  SetOutPath "$INSTDIR"
  CreateDirectory "$SMPROGRAMS\${APP}"
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\JobHunter.exe" "" "$INSTDIR\jobhunter.ico" 0 SW_SHOWNORMAL "" "Ouvrir JobHunter"
  CreateShortcut "$SMPROGRAMS\${APP}\${APP}.lnk" "$INSTDIR\JobHunter.exe" "" "$INSTDIR\jobhunter.ico" 0 SW_SHOWNORMAL "" "Ouvrir JobHunter"
  CreateShortcut "$SMPROGRAMS\${APP}\Installer JobHunter.lnk" "$INSTDIR\installer.bat" "" "$INSTDIR\jobhunter.ico" 0 SW_SHOWNORMAL "" "Mise en route ou réparation"
  CreateShortcut "$SMPROGRAMS\${APP}\Redémarrer JobHunter.lnk" "$INSTDIR\redemarrer.bat" "" "$INSTDIR\jobhunter.ico" 0 SW_SHOWNORMAL "" "Relancer JobHunter"
  CreateShortcut "$SMPROGRAMS\${APP}\Arrêter JobHunter.lnk" "$INSTDIR\arreter.bat" "" "$INSTDIR\jobhunter.ico" 0 SW_SHOWNORMAL "" "Arrêter JobHunter"
  CreateShortcut "$SMPROGRAMS\${APP}\Dossier JobHunter.lnk" "$INSTDIR"
  CreateShortcut "$SMPROGRAMS\${APP}\Désinstaller JobHunter.lnk" "$INSTDIR\Desinstaller.exe"
SectionEnd

Section "Lancer JobHunter au démarrage de Windows" SecStartup
  SectionIn 1
SectionEnd

Section "-MiseEnRoute" SecSetup
  ${IfNot} ${Silent}
    ; préférence de démarrage (data\demarrage.json), relue par setup.ps1 et par Réglages > Avancé
    CreateDirectory "$INSTDIR\data"
    ${If} ${SectionIsSelected} ${SecStartup}
      FileOpen $4 "$INSTDIR\data\demarrage.json" w
      FileWrite $4 '{"demarrage_windows": true}'
    ${Else}
      FileOpen $4 "$INSTDIR\data\demarrage.json" w
      FileWrite $4 '{"demarrage_windows": false}'
    ${EndIf}
    FileClose $4
    Delete "$SMSTARTUP\JobHunter.lnk"
    !insertmacro EtapeSetup 1 "Arrêt de JobHunter"
    !insertmacro EtapeSetup 2 "Python (peut prendre quelques minutes)"
    !insertmacro EtapeSetup 3 "Chromium"
    !insertmacro EtapeSetup 4 "Fichiers de configuration"
    !insertmacro EtapeSetup 5 "Base de données et vérifications"
    !insertmacro EtapeSetup 6 "Raccourcis"
  ${EndIf}
SectionEnd

; descriptions de la page des composants (après la déclaration des sections)
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecStartup} $(DESC_SecStartup)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

; Mise à jour intégrée (Setup lancé en silencieux par JobHunter) : nouvelles bibliothèques puis réouverture
Function .onInstSuccess
  IfSilent 0 done
    Exec '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File "$INSTDIR\setup.ps1" -MiseAJour'
  done:
FunctionEnd


Section "Uninstall"
  MessageBox MB_YESNO|MB_ICONQUESTION "Supprimer aussi tes réglages (clés, profil, critères) et tes candidatures ?$\r$\n$\r$\nNon = ils restent dans $INSTDIR et seront retrouvés si tu réinstalles." IDYES wipe

  ; Garde .env, config\ et data\ : seul le programme part
  !insertmacro StopJobHunter
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\scripts"
  RMDir /r "$INSTDIR\tests"
  RMDir /r "$INSTDIR\.venv"
  RMDir /r "$INSTDIR\tools"
  RMDir /r "$INSTDIR\lanceur"
  RMDir /r "$INSTDIR\installateur"
  Delete "$INSTDIR\JobHunter.exe"
  Delete "$INSTDIR\*.bat"
  Delete "$INSTDIR\*.ps1"
  Delete "$INSTDIR\*.txt"
  Delete "$INSTDIR\*.md"
  Delete "$INSTDIR\Dockerfile"
  Delete "$INSTDIR\docker-compose.yml"
  Delete "$INSTDIR\setup.log"
  Delete "$INSTDIR\.env.example"
  Delete "$INSTDIR\.gitignore"
  Delete "$INSTDIR\.gitattributes"
  Delete "$INSTDIR\jobhunter.ico"
  Delete "$INSTDIR\setup.log"
  Goto shortcuts

  wipe:
  !insertmacro StopJobHunter
  RMDir /r "$INSTDIR"

  shortcuts:
  Delete "$DESKTOP\${APP}.lnk"
  Delete "$SMSTARTUP\${APP}.lnk"
  Delete "$SMPROGRAMS\${APP}.lnk"
  RMDir /r "$SMPROGRAMS\${APP}"
  Delete "$INSTDIR\Desinstaller.exe"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\${APP}"
SectionEnd
