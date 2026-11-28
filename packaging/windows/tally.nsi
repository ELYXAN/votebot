; NSIS-Installer für Tally (Windows, 64 Bit). Wird von build.sh aufgerufen:
;   makensis -DVERSION=... -DSTAGE=... -DOUTFILE=... tally.nsi
; Installiert pro Benutzer (keine Admin-Rechte nötig) nach
; %LOCALAPPDATA%\Programs\Tally. Einstellungen liegen getrennt in %APPDATA%\Tally.
;
; Update-Modus für das Ein-Klick-Update aus dem Dashboard: "Setup.exe /S /UPDATE"
; wartet, bis Tally sich beendet hat, installiert still in den bisherigen Ordner
; (aus der Registry), legt keine neuen Verknüpfungen an und startet Tally danach
; wieder (ohne neues Browserfenster, das offene Dashboard verbindet sich neu).

Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!define APP "Tally"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"

Name "${APP} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\${APP}"
InstallDirRegKey HKCU "Software\${APP}" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${APP} ${VERSION}"

VIProductVersion "${VIVERSION}"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "FileDescription" "${APP} - Twitch Vote Tracker (Setup)"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" ""

!define MUI_ICON "tally.ico"
!define MUI_UNICON "tally.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "${APP} jetzt starten"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "German"

Var UpdateMode

Function .onInit
  StrCpy $UpdateMode 0
  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/UPDATE" $R1
  ${IfNot} ${Errors}
    StrCpy $UpdateMode 1
  ${EndIf}
FunctionEnd

; Läuft Tally? Dann ist python.exe (mit Konsole) bzw. pythonw.exe (im
; Hintergrund) gesperrt. Ergebnis in $2: 1 = läuft, 0 = frei.
!macro CheckLocked EXE
  ${If} ${FileExists} "$INSTDIR\python\${EXE}"
    ClearErrors
    FileOpen $0 "$INSTDIR\python\${EXE}" a
    ${If} ${Errors}
      StrCpy $2 1
    ${Else}
      FileClose $0
    ${EndIf}
  ${EndIf}
!macroend

Function IsTallyRunning
  StrCpy $2 0
  !insertmacro CheckLocked "python.exe"
  !insertmacro CheckLocked "pythonw.exe"
FunctionEnd

Function un.IsTallyRunning
  StrCpy $2 0
  !insertmacro CheckLocked "python.exe"
  !insertmacro CheckLocked "pythonw.exe"
FunctionEnd

; Update-Modus: bis zu 60 s warten, bis Tally beendet ist.
Function WaitForTallyExit
  StrCpy $1 0
  ${DoWhile} $1 < 120
    Call IsTallyRunning
    ${If} $2 == 0
      Return
    ${EndIf}
    Sleep 500
    IntOp $1 $1 + 1
  ${Loop}
FunctionEnd

; Bricht ab, wenn Tally noch läuft. Im stillen Update-Modus ohne Rückfrage
; (/SD), Tally läuft dann unverändert weiter.
!macro AbortIfRunning FUNC
  Call ${FUNC}
  ${If} $2 == 1
    MessageBox MB_OK|MB_ICONEXCLAMATION "${APP} läuft noch. Bitte ${APP} beenden (Rechtsklick auf das ${APP}-Symbol neben der Uhr → „${APP} beenden“) und das Setup erneut starten." /SD IDOK
    Abort
  ${EndIf}
!macroend

Function LaunchApp
  ExecShell "" "$SMPROGRAMS\${APP}.lnk"
FunctionEnd

Section "${APP} (erforderlich)" SecMain
  SectionIn RO
  ${If} $UpdateMode == 1
    Call WaitForTallyExit
  ${EndIf}
  !insertmacro AbortIfRunning IsTallyRunning

  ; Update: alte Programmdateien entfernen. Einstellungen liegen in %APPDATA%.
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\app"

  SetOutPath "$INSTDIR"
  File /r "${STAGE}/*"
  File "tally.ico"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; Arbeitsverzeichnis der Verknüpfungen = app-Ordner. pythonw.exe: Tally läuft
  ; ohne Konsolenfenster, bedienbar über das Symbol im Infobereich.
  SetOutPath "$INSTDIR\app"
  CreateShortcut "$SMPROGRAMS\${APP}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\tally_win.py"' "$INSTDIR\tally.ico" 0 SW_SHOWNORMAL "" "${APP} - Twitch Vote Tracker"

  WriteRegStr HKCU "Software\${APP}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\tally.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  SectionGetSize ${SecMain} $0
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" $0
SectionEnd

Section "Desktop-Verknüpfung" SecDesktop
  ; Beim Update nur erneuern, wenn es die Verknüpfung schon gibt.
  ${If} $UpdateMode == 1
  ${AndIfNot} ${FileExists} "$DESKTOP\${APP}.lnk"
    Return
  ${EndIf}
  SetOutPath "$INSTDIR\app"
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\tally_win.py"' "$INSTDIR\tally.ico" 0 SW_SHOWNORMAL "" "${APP} - Twitch Vote Tracker"
SectionEnd

Section /o "Mit Windows starten" SecAutostart
  SetOutPath "$INSTDIR\app"
  CreateShortcut "$SMSTARTUP\${APP}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\tally_win.py" --no-browser' "$INSTDIR\tally.ico" 0 SW_SHOWNORMAL "" "${APP} im Hintergrund starten"
SectionEnd

; Update-Modus: Ist "Mit Windows starten" schon eingerichtet, die Verknüpfung
; erneuern (der Abschnitt oben ist im stillen Update nicht ausgewählt).
Section "-Autostart beim Update erneuern"
  ${If} $UpdateMode == 1
  ${AndIf} ${FileExists} "$SMSTARTUP\${APP}.lnk"
    SetOutPath "$INSTDIR\app"
    CreateShortcut "$SMSTARTUP\${APP}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\tally_win.py" --no-browser' "$INSTDIR\tally.ico" 0 SW_SHOWNORMAL "" "${APP} im Hintergrund starten"
  ${EndIf}
SectionEnd

; Nach einem Update aus dem Dashboard: Tally wieder starten (im Hintergrund,
; ohne neues Browserfenster). Unsichtbarer Abschnitt, läuft immer als letzter.
Section "-Neustart nach Update"
  ${If} $UpdateMode == 1
    SetOutPath "$INSTDIR\app"
    Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\app\tally_win.py" --no-browser'
  ${EndIf}
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} "Programm, mitgeliefertes Python und Startmenü-Eintrag."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} "Legt eine Verknüpfung auf dem Desktop an."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecAutostart} "Startet ${APP} bei jeder Windows-Anmeldung minimiert, ohne den Browser zu öffnen."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  !insertmacro AbortIfRunning un.IsTallyRunning

  Delete "$SMPROGRAMS\${APP}.lnk"
  Delete "$DESKTOP\${APP}.lnk"
  Delete "$SMSTARTUP\${APP}.lnk"

  ; Nur die eigenen Dateien entfernen, nie den ganzen Zielordner rekursiv.
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\app"
  Delete "$INSTDIR\tally.ico"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"

  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\${APP}"

  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Auch Einstellungen und gespeicherte Zugangsdaten löschen?$\r$\n($APPDATA\${APP})" IDNO keep_data
    RMDir /r "$APPDATA\${APP}"
  keep_data:
SectionEnd
