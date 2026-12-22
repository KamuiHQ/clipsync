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
SetupLogging=yes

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

function IsRunning(): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{cmd}'), '/C tasklist /FI "IMAGENAME eq ClipSync.exe" /NH | find /I "ClipSync.exe"',
    '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

// Закрываем ClipSync: сначала просим его выйти самого (это работает, даже если он запущен от администратора),
// потом закрываем принудительно и проверяем, что процессов не осталось
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code, I: Integer;
  Home: String;
begin
  Result := '';
  Home := ExpandConstant('{%USERPROFILE}\.clipsync');
  if IsRunning() and DirExists(Home) then
  begin
    SaveStringToFile(Home + '\quit.request', '1', False);
    for I := 1 to 10 do
    begin
      Sleep(400);
      if not IsRunning() then Break;
    end;
  end;
  for I := 1 to 10 do
  begin
    if not IsRunning() then Break;
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM ClipSync.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Log('taskkill: ' + IntToStr(Code));
    Sleep(500);
  end;
  DeleteFile(Home + '\quit.request');
  // старая версия на Python и всё, что запущено из папки программы
  ExtractTemporaryFile('stop.ps1');
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\stop.ps1') +
    '" -AppDir "' + ExpandConstant('{app}') + '"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Log('stop.ps1: ' + IntToStr(Code));
  if IsRunning() then
    Result := 'Не получилось закрыть ClipSync. Нажми правой кнопкой на его значок возле часов, выбери «Выход» и запусти установку ещё раз.';
end;
