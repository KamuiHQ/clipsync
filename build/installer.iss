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
Source: "stop.ps1"; Flags: dontcopy

[Icons]
Name: "{userprograms}\ClipSync"; Filename: "{app}\ClipSync.exe"

[Run]
Filename: "{app}\ClipSync.exe"; Description: "Запустить ClipSync"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill"; Parameters: "/F /IM ClipSync.exe"; Flags: runhidden; RunOnceId: "KillClipSync"

[UninstallDelete]
Type: files; Name: "{userstartup}\ClipSync.lnk"

[Code]
// Автообновление (/UPDATE=1): в конце снова запускаем ClipSync, даже если установка не удалась
procedure DeinitializeSetup();
var
  Code: Integer;
  App: String;
begin
  App := ExpandConstant('{localappdata}\Programs\ClipSync\ClipSync.exe');
  if (ExpandConstant('{param:UPDATE|0}') = '1') and FileExists(App) then
    Exec(App, '', ExtractFileDir(App), SW_SHOWNORMAL, ewNoWait, Code);
end;

// Закрываем все копии ClipSync (значок, окно, старая версия на Python) и убеждаемся, что они закрылись
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  ExtractTemporaryFile('stop.ps1');
  if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\stop.ps1') +
    '" -AppDir "' + ExpandConstant('{app}') + '"', '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := 1;
  if Code <> 0 then
    Result := 'Не получилось закрыть ClipSync. Нажми правой кнопкой на его значок возле часов, выбери «Выход» и запусти установку ещё раз.';
end;
