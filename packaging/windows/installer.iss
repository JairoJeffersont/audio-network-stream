; Instalador Windows (Inno Setup 6) do Audio Network Stream.
;
; Compile com:
;   ISCC.exe /DMyAppVersion=1.0.1 packaging\windows\installer.iss
; ou use packaging\windows\build_windows.ps1.
; Requer o build PyInstaller em dist\AudioNetworkStream\ (rode antes o PyInstaller).
; A instalação é por usuário (PrivilegesRequired=lowest): não exige administrador.

#ifndef MyAppVersion
  #define MyAppVersion "1.0.1"
#endif

#define MyAppName "Audio Network Stream"
#define MyAppPublisher "Audio Network Stream Contributors"
#define MyAppExeName "AudioNetworkStream.exe"
#define MyAppURL "https://github.com/SEU-USUARIO/audio-network-stream"

[Setup]
AppId={{7D4E2C0B-9A51-4F0E-8E6A-3B1D5C9F2A77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
DefaultDirName={autopf}\Audio Network Stream
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist\windows
OutputBaseFilename=AudioNetworkStream-Setup-{#MyAppVersion}-x64
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoDescription=Instalador do Audio Network Stream
VersionInfoCompany={#MyAppPublisher}

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\..\dist\AudioNetworkStream\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
