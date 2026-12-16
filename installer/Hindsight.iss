; Hindsight installer (Inno Setup 7). Made by make_installer.ps1, after build.ps1:
;   ISCC.exe /DAppVersion=1.0.0 "installer\Hindsight.iss"
; Installs per-user by default (no admin prompt) into %LOCALAPPDATA%\Programs\Hindsight; "Install for all users"
; is offered as an option. Clips, recordings and settings stay when it is uninstalled.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "Hindsight"
#define AppExe "Hindsight.exe"
#define SrcDir "..\dist\Hindsight"

[Setup]
AppId={{A80B565D-127A-4FE6-90BD-C43A0639AB57}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=EG
AppComments=Instant replay, screen recording, clips and an exact microphone test
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
DisableReadyPage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
UsePreviousPrivileges=yes
OutputDir=..\releases
OutputBaseFilename=Hindsight-Setup-{#AppVersion}
SetupIconFile=..\assets\hindsight.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern dynamic
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; process loopback (a program's own sound on a track of its own) needs Windows 10 2004
MinVersion=10.0.19041
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startup"; Description: "Start Hindsight when you sign in to Windows, in the notification area, so instant replay is ready"; GroupDescription: "Start:"; Flags: unchecked

[InstallDelete]
; drop the previous version's Python runtime so stale modules never mix with the new ones
Type: filesandordirs; Name: "{app}\_internal"
; over a version from before the new name (EG Recorder): its program and shortcuts (the app moves its settings itself)
Type: files; Name: "{app}\EG Recorder.exe"
Type: files; Name: "{autoprograms}\EG Recorder.lnk"
Type: files; Name: "{autodesktop}\EG Recorder.lnk"
; the C sound library of 1.2.1 and before (the sound is in bin\egcore.dll now)
Type: files; Name: "{app}\bin\egcapture.dll"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Save moments, record the screen and test your microphone"; AppUserModelID: "Hindsight"
; (an update that installs itself leaves the desktop as the person left it: a deleted icon stays deleted)
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Hindsight"; Tasks: desktopicon; Check: not SelfUpdate

[Registry]
; the same value Settings > Startup and messages writes, so the switch there shows it
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; ValueData: """{app}\{#AppExe}"" --startup"; Tasks: startup; Check: not SelfUpdate
; and Windows' own on/off beside it (Task Manager's Startup apps): on, even if it was switched off there before
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"; ValueType: binary; ValueName: "{#AppName}"; ValueData: "02 00 00 00 00 00 00 00 00 00 00 00"; Tasks: startup; Check: not SelfUpdate
; whoever turned it on (here or in Settings), it goes with the app
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "{#AppName}"; Flags: uninsdeletevalue dontcreatekey
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"; ValueType: none; ValueName: "{#AppName}"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; an update Hindsight installed by itself (/relaunch=window, tray or none): Hindsight comes back as it was
Filename: "{app}\{#AppExe}"; Parameters: "--updated"; Flags: nowait; Check: Relaunch('window')
Filename: "{app}\{#AppExe}"; Parameters: "--updated --tray"; Flags: nowait; Check: Relaunch('tray')

[UninstallRun]
; close a running copy first; it finishes and saves a recording that is running
Filename: "{app}\{#AppExe}"; Parameters: "--quit"; Flags: runhidden waituntilterminated; RunOnceId: "QuitApp"

[UninstallDelete]
; the replay buffer, pictures for the clips page, the graphics card check (clips, recordings and settings stay)
Type: filesandordirs; Name: "{localappdata}\Hindsight"

[Code]
// started by Hindsight itself to install an update (egrec/updates.py): /relaunch=window, tray or none
function SelfUpdate: Boolean;
begin
  Result := ExpandConstant('{param:relaunch|}') <> '';
end;

function Relaunch(How: String): Boolean;
begin
  Result := CompareText(ExpandConstant('{param:relaunch|}'), How) = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  // an earlier version that is open closes by itself (finishing a recording), before Windows is asked to close it
  if FileExists(ExpandConstant('{app}\{#AppExe}')) then
    Exec(ExpandConstant('{app}\{#AppExe}'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if FileExists(ExpandConstant('{app}\EG Recorder.exe')) then
    Exec(ExpandConstant('{app}\EG Recorder.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
