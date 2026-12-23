; PhoneCam installer (Inno Setup 6). build.bat compiles it after PyInstaller has filled dist\PhoneCam.
; Per-user install: no admin rights needed.

#define AppName "PhoneCam"
#define AppVersion "2.0.0"

[Setup]
AppId={{6B0E2C7A-4F7D-4C5B-9A61-5B1C2E8F3D90}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=PhoneCam-Setup
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\PhoneCam.exe
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
; The app holds this mutex while running, so setup can ask to close it first.
AppMutex=Local\PhoneCamSingleInstance
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"

[CustomMessages]
arabic.AutoStart=شغّل PhoneCam مع الويندوز
english.AutoStart=Start PhoneCam with Windows

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "{cm:AutoStart}"; Flags: unchecked

[Files]
Source: "dist\PhoneCam\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\PhoneCam.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\PhoneCam.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; ValueData: """{app}\PhoneCam.exe"" --minimized"; Tasks: autostart
; Remove the autostart entry on uninstall, whether setup or the app's own setting created it.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "{#AppName}"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\PhoneCam.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/im PhoneCam.exe /f"; Flags: runhidden; RunOnceId: "StopPhoneCam"
