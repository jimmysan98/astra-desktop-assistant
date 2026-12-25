; Astra Desktop Assistant — Windows Full Setup (Inno Setup 6)
; Compiles a self-contained AstraSetup.exe from dist\streaming\AstraStandalone.

#ifndef AppVersion
  #define AppVersion "1.6.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\streaming\AstraStandalone"
#endif
#ifndef RepoRoot
  #define RepoRoot ".."
#endif
#ifndef OutputDir
  #define OutputDir "..\dist\installer"
#endif

[Setup]
AppId={{9E5A3A61-6A9B-4C7D-9D8C-4A7B2E1F3C80}
AppName=Astra Desktop Assistant
AppVersion={#AppVersion}
AppVerName=Astra Desktop Assistant {#AppVersion}
AppPublisher=Astra Desktop Assistant
AppPublisherURL=https://github.com/jimmysan98/astra-desktop-assistant
AppSupportURL=https://github.com/jimmysan98/astra-desktop-assistant/issues
DefaultDirName={autopf}\Astra Assistant
DefaultGroupName=Astra Assistant
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=AstraSetup
SetupIconFile={#RepoRoot}\resources\icons\astra-v2.ico
UninstallDisplayIcon={app}\AstraStandalone.exe
UninstallDisplayName=Astra Desktop Assistant
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=no
WizardStyle=modern
DisableWelcomePage=no
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=Astra Desktop Assistant
VersionInfoDescription=Astra Desktop Assistant Installer

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Full standalone PyInstaller bundle (Python 3.13, dependencies, astra_core, UI, Kujira 2.5D, NanoDet vision, voices, Silero TTS/VAD, Vosk)
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Bundled 3D VRM avatar (placed into _internal\ui\avatar\assets\models for frozen PROJECT_ROOT)
Source: "{#RepoRoot}\ui\avatar\assets\models\White_Haired_Girl.vrm"; DestDir: "{app}\_internal\ui\avatar\assets\models"; Flags: ignoreversion skipifsourcedoesntexist
; Offline mode launcher and user guides
Source: "{#RepoRoot}\scripts\AstraStandaloneOffline.bat"; DestDir: "{app}"; DestName: "AstraOffline.bat"; Flags: ignoreversion
Source: "{#RepoRoot}\docs\OFFLINE.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "{#RepoRoot}\SOURCE_SETUP.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "{#RepoRoot}\ui\avatar\assets\characters\CREDITS.md"; DestDir: "{app}\docs"; Flags: ignoreversion

[Icons]
Name: "{group}\Astra Assistant"; Filename: "{app}\AstraStandalone.exe"; WorkingDir: "{app}"; IconFilename: "{app}\AstraStandalone.exe"
Name: "{group}\Astra Assistant (Без интернета)"; Filename: "{app}\AstraOffline.bat"; WorkingDir: "{app}"; IconFilename: "{app}\AstraStandalone.exe"
Name: "{group}\{cm:UninstallProgram,Astra Desktop Assistant}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Astra Assistant"; Filename: "{app}\AstraStandalone.exe"; WorkingDir: "{app}"; IconFilename: "{app}\AstraStandalone.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AstraStandalone.exe"; Description: "{cm:LaunchProgram,Astra Desktop Assistant}"; Flags: nowait postinstall skipifsilent

[Code]
function IsWebView2Installed(): Boolean;
var
  Ver: String;
begin
  Result := False;
  if RegQueryStringValue(HKLM64, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
    Result := True
  else if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
    Result := True
  else if RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
    Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  { Gracefully stop any running AstraStandalone.exe before overwriting files }
  Exec('taskkill.exe', '/IM AstraStandalone.exe /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function InitializeUninstall(): Boolean;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/IM AstraStandalone.exe /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  SetupExe: String;
begin
  if CurStep = ssPostInstall then
  begin
    if not IsWebView2Installed() then
    begin
      SetupExe := ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe');
      if Exec('curl.exe', '-L --fail -o "' + SetupExe + '" "https://go.microsoft.com/fwlink/p/?LinkId=2124703"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) and FileExists(SetupExe) then
      begin
        Exec(SetupExe, '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      end
      else
      begin
        if not WizardSilent() then
          MsgBox('Microsoft Edge WebView2 Runtime не обнаружен и не удалось скачать его автоматически. Установите WebView2 с сайта Microsoft, если окна Astra не откроются.', mbInformation, MB_OK);
      end;
    end;
  end;
end;
