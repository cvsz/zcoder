; ZCoder single-file Windows installer. Compile from the build wrapper.
!include "MUI2.nsh"
!include "LogicLib.nsh"
!ifndef PRODUCT_VERSION
  !error "PRODUCT_VERSION is required"
!endif
!ifndef PRODUCT_WIN_VERSION
  !error "PRODUCT_WIN_VERSION is required"
!endif
!ifndef PRODUCT_EXE
  !define PRODUCT_EXE "zcoder.exe"
!endif
!ifndef PRODUCT_NAME
  !define PRODUCT_NAME "ZCoder"
!endif
!ifndef PRODUCT_KEY
  !define PRODUCT_KEY "ZCoder"
!endif
!ifndef ZCODER_EXE
  !error "ZCODER_EXE is required"
!endif
!ifndef LICENSE_FILE
  !error "LICENSE_FILE is required"
!endif
!ifndef INSTALLER_OUT_FILE
  !error "INSTALLER_OUT_FILE is required"
!endif
!define PRODUCT_PUBLISHER "ZEAZDEV COMPANY LIMITED"
!define PRODUCT_REG_KEY "Software\ZEAZDEV\${PRODUCT_KEY}"
!define UNINSTALL_REG_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${PRODUCT_KEY}"
!define APP_REG_KEY "Software\Microsoft\Windows\CurrentVersion\App Paths\${PRODUCT_EXE}"
RequestExecutionLevel admin
Unicode true
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${LICENSE_FILE}"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_WELCOME
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH
!insertmacro MUI_LANGUAGE "English"
Name "${PRODUCT_NAME} ${PRODUCT_VERSION}"
OutFile "${INSTALLER_OUT_FILE}"
InstallDir "$PROGRAMFILES64\${PRODUCT_KEY}"
ShowInstDetails show
ShowUninstDetails show
VIProductVersion "${PRODUCT_WIN_VERSION}"
VIAddVersionKey /LANG=1033 "ProductName" "${PRODUCT_NAME}"
VIAddVersionKey /LANG=1033 "CompanyName" "${PRODUCT_PUBLISHER}"
VIAddVersionKey /LANG=1033 "FileDescription" "${PRODUCT_NAME} Setup"
VIAddVersionKey /LANG=1033 "FileVersion" "${PRODUCT_VERSION}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${PRODUCT_VERSION}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "Copyright (c) ZEAZDEV COMPANY LIMITED. MIT License."
Function .onInit
  SetShellVarContext all
  SetRegView 64
  ReadRegStr $0 HKLM "${PRODUCT_REG_KEY}" "InstallDir"
  ${If} $0 != ""
    StrCpy $INSTDIR $0
  ${EndIf}
FunctionEnd
Function ValidateInstallDirectory
  ReadRegStr $0 HKLM "${PRODUCT_REG_KEY}" "InstallDir"
  ${If} $0 != ""
    ; Do not strand an old installation by silently changing its directory.
    StrCmp $0 $INSTDIR verifyAppPath
    Abort
  ${EndIf}
  ; Refuse to overwrite existing files when no matching product is registered.
  IfFileExists "$INSTDIR\${PRODUCT_EXE}" invalidDirectory
  IfFileExists "$INSTDIR\LICENSE" invalidDirectory
  IfFileExists "$INSTDIR\Uninstall.exe" invalidDirectory
verifyAppPath:
  ReadRegStr $0 HKLM "${APP_REG_KEY}" ""
  ${If} $0 != ""
    StrCmp $0 "$INSTDIR\${PRODUCT_EXE}" validDirectory
    Abort
  ${EndIf}
validDirectory:
  ClearErrors
  Return
invalidDirectory:
  Abort
FunctionEnd
Function .onVerifyInstDir
  Call ValidateInstallDirectory
FunctionEnd
Function un.onInit
  SetShellVarContext all
  SetRegView 64
  ; Only remove files from the installation directory registered by the installer.
  ReadRegStr $0 HKLM "${PRODUCT_REG_KEY}" "InstallDir"
  StrCmp $0 $INSTDIR +3
  MessageBox MB_ICONSTOP "Installation directory does not match the registered product."
  Abort
FunctionEnd
Section "${PRODUCT_NAME}"
  Call ValidateInstallDirectory
  SetOutPath "$INSTDIR"
  File /oname=${PRODUCT_EXE} "${ZCODER_EXE}"
  File /oname=LICENSE "${LICENSE_FILE}"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\${PRODUCT_NAME}"
  CreateShortCut "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk" "$INSTDIR\${PRODUCT_EXE}"
  CreateShortCut "$SMPROGRAMS\${PRODUCT_NAME}\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "${APP_REG_KEY}" "" "$INSTDIR\${PRODUCT_EXE}"
  WriteRegStr HKLM "${APP_REG_KEY}" "Path" "$INSTDIR"
  WriteRegStr HKLM "${UNINSTALL_REG_KEY}" "DisplayName" "${PRODUCT_NAME} ${PRODUCT_VERSION}"
  WriteRegStr HKLM "${UNINSTALL_REG_KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegStr HKLM "${UNINSTALL_REG_KEY}" "DisplayVersion" "${PRODUCT_VERSION}"
  WriteRegStr HKLM "${UNINSTALL_REG_KEY}" "Publisher" "${PRODUCT_PUBLISHER}"
  WriteRegStr HKLM "${UNINSTALL_REG_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKLM "${UNINSTALL_REG_KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${UNINSTALL_REG_KEY}" "NoRepair" 1
  WriteRegStr HKLM "${PRODUCT_REG_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKLM "${PRODUCT_REG_KEY}" "Version" "${PRODUCT_VERSION}"
SectionEnd
Section "Uninstall"
  Delete "$INSTDIR\${PRODUCT_EXE}"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\${PRODUCT_NAME}\Uninstall.lnk"
  RMDir "$SMPROGRAMS\${PRODUCT_NAME}"
  RMDir "$INSTDIR"
  ReadRegStr $0 HKLM "${APP_REG_KEY}" ""
  StrCmp $0 "$INSTDIR\${PRODUCT_EXE}" 0 +2
  DeleteRegKey HKLM "${APP_REG_KEY}"
  DeleteRegKey HKLM "${UNINSTALL_REG_KEY}"
  DeleteRegKey HKLM "${PRODUCT_REG_KEY}"
SectionEnd
