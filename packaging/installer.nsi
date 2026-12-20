Unicode True
; Preserve the pinned fpgen model dates through installation.
SetDateSave on
!include "MUI2.nsh"
!include "${UNINSTALL_MANIFEST}"
Name "赵露思 上号系统"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Camoufox Profile Manager"
RequestExecutionLevel user
!define MUI_ABORTWARNING
!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\camoufox-pm.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "Russian"
; Validate before any install/uninstall writes. Refuse redirected known paths
; instead of following junctions/symlinks into unrelated data. This is a per-user
; installer, not a boundary against concurrent mutation by the same OS account.
!macro PathGuards PREFIX
Function ${PREFIX}ValidatePath
    Exch $0
    Push $1
    Push $2
    System::Call 'kernel32::GetFileAttributesW(w r0) i.r1 ?e'
    Pop $2
    IntCmp $1 -1 missing
    IntOp $1 $1 & 0x400
    IntCmp $1 0 valid unsafe unsafe
missing:
    IntCmp $2 2 valid
    IntCmp $2 3 valid unsafe unsafe
unsafe:
    MessageBox MB_ICONSTOP|MB_OK "Installation or removal stopped: an application path is redirected or inaccessible. Restore the original application folders and try again. Your data has not been removed." /SD IDOK
    SetErrorLevel 2
    Abort
valid:
    Pop $2
    Pop $1
    Pop $0
FunctionEnd
Function ${PREFIX}ValidateAncestors
    Exch $0
    Push $1
next_parent:
    Push $0
    Call ${PREFIX}ValidatePath
    GetFullPathName $1 "$0\.."
    StrCmp $1 $0 done
    StrCmp $1 "" done
    StrCpy $0 $1
    Goto next_parent
done:
    Pop $1
    Pop $0
FunctionEnd
!macroend
!insertmacro PathGuards ""
!insertmacro PathGuards "un."

!include "webview2.nsh"
!insertmacro WebView2Prerequisite HKLM "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "${WEBVIEW2}"
!macro RemoveOwnedFile PATH
    ClearErrors
    Delete "${PATH}"
    IfErrors 0 +4
    MessageBox MB_ICONSTOP|MB_OK "An application file could not be removed. Close the manager and its browsers, then run the uninstaller again. Your data is preserved." /SD IDOK
    SetErrorLevel 3
    Abort
!macroend
!macro RemoveLegacyFile PATH
    Push "${PATH}"
    Call ValidatePath
    !insertmacro RemoveOwnedFile "${PATH}"
!macroend
!macro RemoveLegacyDir PATH
    Push "${PATH}"
    Call ValidatePath
    RMDir "${PATH}"
!macroend
; Remove legacy camoufox 0.5.9 modules and dist-info left behind by pre-0.8.10
; in-place upgrades. Those on-disk .py files shadowed camoufox 0.5.11's alias
; to camoucore.camoucat and broke browser discovery and setup.
!macro RemoveLegacyCamoufox059Files
    Push "$INSTDIR\_internal\camoufox"
    Call ValidatePath
    Push "$INSTDIR\_internal\camoufox-0.5.9.dist-info"
    Call ValidatePath
    Push "$INSTDIR\_internal\camoufox-0.5.9.dist-info\licenses"
    Call ValidatePath
    Push "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info"
    Call ValidatePath
    Push "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\licenses"
    Call ValidatePath
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\__version__.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\_warnings.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\addons.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\async_api.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\browser-pin.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\browser_pin.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\coherence.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\cpu_affinity.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\display.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\essential-fonts.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\exceptions.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fingerprint-presets-v150.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fingerprint-presets.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fingerprints.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\font-bases.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\font-groups.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fonts.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fpgen-model.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fpgen.yml"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\fpgen_model.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\geolocation.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\gpudisplay.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\host_rendering.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\ip.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\launchServer.js"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\launcher-constants.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\locales.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\media-devices.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\multiversion.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\pkgman.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\py.typed"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\repos.yml"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\server.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\sync_api.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\territoryInfo.xml"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\utils.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\virtdisplay.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\voice-manifests.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\voice-uris.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\warnings.yml"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox\webgl.py"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\licenses\LICENSE"
    !insertmacro RemoveLegacyDir "$INSTDIR\_internal\camoufox-0.5.9.dist-info\licenses"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\INSTALLER"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\METADATA"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\RECORD"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\REQUESTED"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\WHEEL"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox-0.5.9.dist-info\entry_points.txt"
    !insertmacro RemoveLegacyDir "$INSTDIR\_internal\camoufox-0.5.9.dist-info"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\licenses\LICENSE"
    !insertmacro RemoveLegacyDir "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\licenses"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\INSTALLER"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\METADATA"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\RECORD"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\REQUESTED"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\WHEEL"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\direct_url.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\entry_points.txt"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\uv_build.json"
    !insertmacro RemoveLegacyFile "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info\uv_cache.json"
    !insertmacro RemoveLegacyDir "$INSTDIR\_internal\camoufox_profile_manager-0.7.0.dist-info"
!macroend
Section "Install"
    !insertmacro ValidateBundlePaths ""
    Call CheckWebView2
    ; Runtime download/retry can take time: revalidate immediately before copying.
    !insertmacro ValidateBundlePaths ""
    ; Remove owned files of any prior installation first so deleted modules
    ; cannot linger and shadow newer packages while unknown user files survive.
    IfFileExists "$INSTDIR\Uninstall.exe" 0 prev_uninstall_done
    Delete "$TEMP\cpm-prev-uninstall.exe"
    ClearErrors
    CopyFiles /SILENT /FILESONLY "$INSTDIR\Uninstall.exe" "$TEMP\cpm-prev-uninstall.exe"
    IfErrors prev_uninstall_copy_failed
    StrCpy $0 1
    ExecWait '"$TEMP\cpm-prev-uninstall.exe" /S _?=$INSTDIR' $0
    Delete "$TEMP\cpm-prev-uninstall.exe"
    IntCmp $0 0 prev_uninstall_done
    IntCmp $0 2 prev_uninstall_unsafe
    IntCmp $0 3 prev_uninstall_locked
    SetErrorLevel $0
    Abort
prev_uninstall_copy_failed:
    MessageBox MB_ICONSTOP|MB_OK "Could not prepare removal of the previous version. Close the manager and its browsers, then run the installer again. Your data is preserved." /SD IDOK
    SetErrorLevel 3
    Abort
prev_uninstall_unsafe:
    MessageBox MB_ICONSTOP|MB_OK "Installation or removal stopped: an application path is redirected or inaccessible. Restore the original application folders and try again. Your data has not been removed." /SD IDOK
    SetErrorLevel 2
    Abort
prev_uninstall_locked:
    MessageBox MB_ICONSTOP|MB_OK "An application file could not be removed. Close the manager and its browsers, then run the installer again. Your data is preserved." /SD IDOK
    SetErrorLevel 3
    Abort
prev_uninstall_done:
    !insertmacro RemoveLegacyCamoufox059Files
    SetOutPath "$INSTDIR"
    File /r "${BUNDLE}\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\赵露思 上号系统"
    CreateShortcut "$SMPROGRAMS\赵露思 上号系统\赵露思 上号系统.lnk" "$INSTDIR\camoufox-pm.exe"
    CreateShortcut "$SMPROGRAMS\赵露思 上号系统\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
    Delete "$SMPROGRAMS\Camoufox Profile Manager\Camoufox Profile Manager.lnk"
    Delete "$SMPROGRAMS\Camoufox Profile Manager\Uninstall.lnk"
    RMDir "$SMPROGRAMS\Camoufox Profile Manager"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "DisplayName" "赵露思 上号系统"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "DisplayIcon" "$INSTDIR\camoufox-pm.exe,0"
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "NoModify" 1
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM" "NoRepair" 1
SectionEnd
Section "Uninstall"
    !insertmacro ValidateBundlePaths "un."
    !insertmacro RemoveBundleFiles
    Delete "$SMPROGRAMS\赵露思 上号系统\赵露思 上号系统.lnk"
    Delete "$SMPROGRAMS\赵露思 上号系统\Uninstall.lnk"
    RMDir "$SMPROGRAMS\赵露思 上号系统"
    Delete "$SMPROGRAMS\Camoufox Profile Manager\Camoufox Profile Manager.lnk"
    Delete "$SMPROGRAMS\Camoufox Profile Manager\Uninstall.lnk"
    RMDir "$SMPROGRAMS\Camoufox Profile Manager"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\CamoufoxPM"
    ; Keep profiles, encryption key and backups in the separate user data directory.
SectionEnd
