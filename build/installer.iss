; Установщик ClipSync для Windows (Inno Setup 6)
; Ставится в папку пользователя — права администратора не нужны.

#define AppVersion GetEnv("CLIPSYNC_VERSION")
#if AppVersion == ""
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6F3C2B9E-7C1A-4E8B-9C55-2A1D0C7B5E31}
AppName=ClipSync
AppVersion={#AppVersion}
AppPublisher=KamuiHQ
DefaultDirName={localappdata}\Programs\ClipSync
DefaultGroupName=ClipSync
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=ClipSync-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\ClipSync.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Files]
Source: "..\dist\ClipSync\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\ClipSync"; Filename: "{app}\ClipSync.exe"

[Run]
Filename: "{app}\ClipSync.exe"; Description: "Запустить ClipSync"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill"; Parameters: "/F /IM ClipSync.exe"; Flags: runhidden; RunOnceId: "KillClipSync"

[UninstallDelete]
Type: files; Name: "{userstartup}\ClipSync.lnk"

[Code]
// ClipSync работает как два процесса (значок и окно) — закрываем оба перед установкой
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM ClipSync.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(800);
  Result := '';
end;
