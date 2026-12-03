; homebase Windows installer (built on Linux by installer/build.sh with makensis).
; Per-user install, no admin rights: %LOCALAPPDATA%\Programs\homebase, with its own Python.
Unicode true
!ifndef VERSION
  !define VERSION "0.0.0"
!endif
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\homebase"

Name "homebase"
OutFile "dist\homebase-setup-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\homebase"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "homebase ${VERSION}"

!include "MUI2.nsh"
!define MUI_ICON "build\homebase.ico"
!define MUI_UNICON "build\homebase.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "homebase is a start page for your browser: links, apps, news, weather, Star Citizen trade loops and more.$\r$\n$\r$\nIt runs in the background on this PC only (http://127.0.0.1:8600) and needs no admin rights.$\r$\n$\r$\nClick Next to continue."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Open homebase now"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenHomebase

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "homebase"
VIAddVersionKey "FileDescription" "homebase setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" ""

; Stop any homebase running from this install (its Python is ours, so match on the exe path).
!macro STOP_HOMEBASE
  nsExec::Exec `powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | Where-Object { $$_.ExecutablePath -like '$INSTDIR\python\*' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force }"`
  Pop $0
  Sleep 500
!macroend

Section "homebase" SecMain
  SectionIn RO
  !insertmacro STOP_HOMEBASE
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\python"
  SetOutPath "$INSTDIR"
  File /r "build\stage\*"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  SetOutPath "$INSTDIR\app"   ; working folder for the shortcuts
  CreateShortcut "$SMPROGRAMS\homebase.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\launch.pyw"' "$INSTDIR\homebase.ico"

  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "homebase"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "homebase"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\homebase.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
SectionEnd

Section "Start when I sign in" SecStartup
  ; homebase shows "at login" when this shortcut exists (server.py startup_link)
  SetOutPath "$INSTDIR\app"
  CreateShortcut "$SMSTARTUP\homebase.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\server.py"' "$INSTDIR\homebase.ico"
SectionEnd

Section "Desktop shortcut" SecDesktop
  SetOutPath "$INSTDIR\app"
  CreateShortcut "$DESKTOP\homebase.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\launch.pyw"' "$INSTDIR\homebase.ico"
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} "The start page and the Python it runs on."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecStartup} "Run homebase in the background when you sign in to Windows."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} "Put a homebase shortcut on the desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Function OpenHomebase
  Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\app\launch.pyw"'
FunctionEnd

Section "Uninstall"
  !insertmacro STOP_HOMEBASE
  Delete "$SMPROGRAMS\homebase.lnk"
  Delete "$SMSTARTUP\homebase.lnk"
  Delete "$DESKTOP\homebase.lnk"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\python"
  Delete "$INSTDIR\homebase.ico"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST_KEY}"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete your homebase settings (links, apps, keys)?$\r$\n$\r$\nChoose No to keep them for a later reinstall." /SD IDNO IDNO keep
    RMDir /r "$APPDATA\homebase"
    RMDir /r "$LOCALAPPDATA\homebase"
  keep:
SectionEnd
