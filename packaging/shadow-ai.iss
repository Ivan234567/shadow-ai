; Shadow AI desktop installer (Inno Setup 7).
; Build after PyInstaller and packaging\bundle-pg.ps1:
;   "%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe" packaging\shadow-ai.iss

#define MyAppName "Shadow AI"
#ifndef MyAppVersion
#define MyAppVersion "0.4.4"
#endif
#define MyAppPublisher "Shadow AI"
#define MyAppExeName "ShadowAI.exe"

[Setup]
AppId={{D37DCEBB-7407-4EF8-A568-5EBB1A67352A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\Shadow AI
DefaultGroupName=Shadow AI
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
SourceDir=..
OutputDir=dist
OutputBaseFilename=ShadowAI-Setup-{#MyAppVersion}
SetupIconFile=packaging\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
#ifdef FAST
Compression=lzma2/fast
#else
Compression=lzma2/max
#endif
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
VersionInfoVersion=0.4.4.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=Shadow AI desktop installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion=0.4.4

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\ShadowAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Shadow AI"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\Shadow AI"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Запустить Shadow AI"; Flags: nowait postinstall skipifsilent
