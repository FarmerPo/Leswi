#define Launcher "python\pythonw.exe"
#define Entry "Leswi.pyw"
#define Icon "memorynet\webui\icon.ico"
#define DataDir "{localappdata}\AIWorkbench\Leswi"
#define VoiceDir DataDir + "\components\qwen-tts-v1"
#include ModelSetup

[Setup]
AppId={{0063DF33-0913-4D73-82B9-39021770DBD2}
AppName={cm:EditionName}
AppVersion={#PackageVersion}
AppPublisher=Leswi
DefaultDirName={localappdata}\Programs\Leswi
DefaultGroupName=Leswi 普通版
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
CloseApplications=no
RestartApplications=no
AppMutex=Leswi.Ordinary.Running
SetupMutex=Leswi.Ordinary.Setup
WizardStyle=modern
SetupIconFile={#Payload}\{#Icon}
UninstallDisplayIcon={app}\{#Icon}
OutputBaseFilename=Leswi-Setup-{#PackageVersion}-x64
Compression=lzma2/fast
SolidCompression=yes
UsePreviousAppDir=yes
DisableStartupPrompt=yes
ShowLanguageDialog=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "{#ChineseMessages}"

[LangOptions]
zh.DialogFontName=Microsoft YaHei UI
zh.WelcomeFontName=Microsoft YaHei UI

[CustomMessages]
en.EditionName=Leswi Standard Edition
zh.EditionName=Leswi 普通版
en.OpenNow=Open Leswi now
zh.OpenNow=立即打开 Leswi
en.EmptyLocation=Choose a new or empty folder for the Leswi program files.
zh.EmptyLocation=请选择新目录或空目录来安装 Leswi。
en.DataLocation=Choose an installation folder outside the Leswi data folder.
zh.DataLocation=请在 Leswi 资料目录以外选择安装位置。
en.UpgradeLocation=Run Setup using the existing Leswi installation folder. To change locations, uninstall Leswi and then install it again.
zh.UpgradeLocation=请在原安装位置升级 Leswi。需要更换位置时，请先卸载程序，再重新安装。
en.LinkedLocation=Leswi's installation path contains a directory link. Check your local program folder.
zh.LinkedLocation=Leswi 的安装路径含有目录链接，请检查本地程序目录。
en.VoiceTitle=Optional voice component
zh.VoiceTitle=可选语音组件
en.VoiceSubtitle=Add local voices to the companion area
zh.VoiceSubtitle=为陪伴添加本地语音
en.VoiceDetails=Requires an internet connection to download about {#VoiceDownloadSize} GB. You can run Setup again later to add voices.
zh.VoiceDetails=需要联网下载约 {#VoiceDownloadSize} GB。取消勾选后可稍后重新运行安装程序补装。
en.VoiceCheck=Install Qwen3-TTS (voice replies)
zh.VoiceCheck=安装 Qwen3-TTS（语音回复）
en.VoiceDownload=Download Qwen3-TTS
zh.VoiceDownload=下载 Qwen3-TTS
en.VoiceVerify=Downloading and verifying the local voice component.
zh.VoiceVerify=正在下载并校验本地语音组件。
en.VoiceSkipped=Qwen3-TTS download skipped. Leswi Setup will continue. You can run Setup again later to add voices.
zh.VoiceSkipped=已跳过 Qwen3-TTS 下载。Leswi 将继续安装。之后可重新运行安装程序补装语音。
en.VoiceFailed=Qwen3-TTS download or verification failed. Leswi Setup will continue. Check your internet connection and disk space before running Setup again to add voices.
zh.VoiceFailed=Qwen3-TTS 下载或校验失败。Leswi 将继续安装。请检查网络和磁盘空间，再重新运行安装程序补装语音。
en.DesktopShortcut=Create a desktop shortcut
zh.DesktopShortcut=创建桌面快捷方式
en.DesktopFailed=The desktop shortcut could not be created. You can open Leswi from the Start menu.
zh.DesktopFailed=桌面快捷方式没有创建成功。可以从开始菜单打开 Leswi。
en.DesktopInUse=Setup could not safely handle the desktop shortcut. Close any program using it, check your desktop permissions, and retry the uninstall.
zh.DesktopInUse=无法安全处理桌面快捷方式，已停止卸载。请关闭占用快捷方式的程序，检查桌面权限后重试。
en.VoiceInstall=Installing Qwen3-TTS…
zh.VoiceInstall=正在安装 Qwen3-TTS…
en.VoiceInstallFailed=Leswi was installed, but Qwen3-TTS could not be installed. You can use text chat and the built-in voice samples, and run Setup again to add voices later.
zh.VoiceInstallFailed=Leswi 已安装，Qwen3-TTS 安装失败。可以先使用文字聊天和内置样音，稍后重新运行安装程序补装语音。
en.ModelTitle=Download memory search model
zh.ModelTitle=下载记忆检索模型
en.ModelVerify=Downloading and verifying the local memory search model, about {#ModelSizeMb} MB. Setup cannot finish without it.
zh.ModelVerify=正在下载并校验本地记忆检索模型，约 {#ModelSizeMb} MB。这一步不能跳过，没有它无法完成安装。
en.ModelRetry=The memory search model could not be downloaded or verified. Check your internet connection and free disk space.%n%nRetry to download again, or cancel to return to the Ready page. No program files have been changed.
zh.ModelRetry=记忆检索模型没有下载成功，或者校验没通过。请检查网络连接和磁盘剩余空间。%n%n点「重试」重新下载，或点「取消」返回安装准备页。尚未改动程序文件。
en.ModelMissing=Setup cannot continue without the memory search model. Press Install to try again, or cancel Setup and use the offline installer, which already contains it.
zh.ModelMissing=没有记忆检索模型，安装无法继续。点「安装」可以重试；也可以取消安装，改用已内置模型的离线安装版。
en.ModelBroken=The memory search model failed its last check. No program files were written. Retry to check the files and download the model if needed.
zh.ModelBroken=安装前最后一次检查发现记忆检索模型已丢失或损坏，未写入程序文件。请重试，安装程序会重新检查，必要时重新下载。
en.ModelStorage=Setup could not read or save the memory search model. Close Leswi and check disk space and file permissions, then retry. No program files were written.
zh.ModelStorage=无法读取或保存记忆检索模型。请关闭 Leswi，检查磁盘剩余空间和文件权限后重试。尚未写入程序文件。
en.ModelCheck=Checking the memory search model already on this computer…
zh.ModelCheck=正在检查这台电脑上已有的记忆检索模型…

[Files]
#include FileList

[Icons]
Name: "{group}\Leswi"; Filename: "{app}\{#Launcher}"; Parameters: "-B ""{app}\{#Entry}"""; WorkingDir: "{app}"; IconFilename: "{app}\{#Icon}"; AppUserModelID: "Leswi.Ordinary"

[Run]
Filename: "{app}\{#Launcher}"; Parameters: "-B ""{app}\{#Entry}"""; WorkingDir: "{app}"; Description: "{cm:OpenNow}"; Flags: postinstall nowait skipifsilent

[Code]
var
  DesktopBox: TNewCheckBox;
  DesktopGuard: THandle;
  VoiceOption: TInputOptionWizardPage;
  VoiceDownload: TDownloadWizardPage;
  VoiceDownloaded: Boolean;
  ModelDownload: TDownloadWizardPage;
  ModelCheckPage: TOutputProgressWizardPage;
  ModelBlock: String;
  ModelStop: String;

function GetFileAttributesW(Filename: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

#include ModelSources
#include ModelCode

function CreateFileW(Name: String; Access, Share: LongWord; Security: THandle;
  Disposition, Flags: LongWord; Template: THandle): THandle;
  external 'CreateFileW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function DesktopLink: String;
begin
  Result := ExpandConstant('{userdesktop}\Leswi 普通版.lnk');
end;

function OwnsDesktopLink: Boolean;
var
  Shell, Link: Variant;
begin
  Result := False;
  if (GetFileAttributesW(DesktopLink) and $400) <> 0 then Exit; // reparse point
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(DesktopLink);
    Result := (CompareText(Link.TargetPath, ExpandConstant('{app}\{#Launcher}')) = 0) and
      (Link.Arguments = ExpandConstant('-B "{app}\{#Entry}"'));
  except
    Log('Could not inspect the desktop shortcut.');
  end;
end;

procedure DeinitializeUninstall;
begin
  if DesktopGuard <> 0 then CloseHandle(DesktopGuard);
end;

const
  GENERIC_READ = $80000000;
  FILE_SHARE_READ = 1;
  OPEN_EXISTING = 3;
  FILE_FLAG_OPEN_REPARSE_POINT = $00200000;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Error: LongWord;
begin
  if CurUninstallStep <> usUninstall then Exit;
  // Older installers may have appended an unconditional delete for this path.
  // Keep unrecognized links open without delete sharing until that log is done.
  DesktopGuard := CreateFileW(DesktopLink, GENERIC_READ, FILE_SHARE_READ, 0,
    OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, 0);
  if DesktopGuard = THandle(-1) then begin
    Error := DLLGetLastError;
    DesktopGuard := 0;
    if (Error = 2) or (Error = 3) then Exit;
  end else begin
    if not OwnsDesktopLink then begin
      Log('Preserving the desktop shortcut.');
      Exit;
    end;
    CloseHandle(DesktopGuard);
    DesktopGuard := 0;
    if DeleteFile(DesktopLink) then begin
      Log('Removed the matching desktop shortcut.');
      Exit;
    end;
    Error := DLLGetLastError;
  end;
  Log(Format('Cannot safely process the desktop shortcut (%d).', [Error]));
  if not UninstallSilent then MsgBox(CustomMessage('DesktopInUse'), mbError, MB_OK);
  Abort;
end;

function InstallLocationError(const Folder: String): String;
var
  Parent, DataFolder: String;
  Entry: TFindRec;
begin
  Result := '';
  DataFolder := AddBackslash(ExpandConstant('{#DataDir}'));
  if CompareText(Copy(AddBackslash(Folder), 1, Length(DataFolder)), DataFolder) = 0 then begin
    Result := CustomMessage('DataLocation');
    Exit;
  end;
  Parent := Folder;
  while Length(Parent) > 3 do begin
    if DirExists(Parent) and (GetFileAttributesW(Parent) and $400 <> 0) then begin
      Result := CustomMessage('LinkedLocation');
      Exit;
    end;
    Parent := ExtractFileDir(Parent);
  end;

  if WizardForm.PrevAppDir <> '' then begin
    if CompareText(AddBackslash(Folder), AddBackslash(WizardForm.PrevAppDir)) <> 0 then
      Result := CustomMessage('UpgradeLocation');
    Exit;
  end;

  if not DirExists(Folder) then Exit;
  Result := CustomMessage('EmptyLocation');
  if FindFirst(AddBackslash(Folder) + '*', Entry) then begin
    try
      repeat
        if (Entry.Name <> '.') and (Entry.Name <> '..') then Exit;
      until not FindNext(Entry);
      Result := '';
    finally
      FindClose(Entry);
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Problem: String;
begin
  Problem := InstallLocationError(ExpandConstant('{app}'));
  if Problem = '' then
    // The last thing looked at before [Files] is written: the model gets its size and SHA-256 checked here.
    Problem := ModelInstallProblem;
  ModelStop := Problem;
  // A reason returned from here is shown in a dialog, and in a silent install that dialog waits for someone
  // who is not there. So a silent install carries the reason to CurStepChanged, which leaves with an error
  // result and no dialog at all.
  if WizardSilent then Result := '' else Result := Problem;
end;

function VoicePresent: Boolean;
var
  Files: TArrayOfString;
  Index: Integer;
begin
  Result := False;
  if not LoadStringsFromFile(ExpandConstant('{#VoiceDir}\ready.txt'), Files) then Exit;
  if GetArrayLength(Files) = 0 then Exit;
  for Index := 0 to GetArrayLength(Files) - 1 do
    if not FileExists(ExpandConstant('{#VoiceDir}\') + Files[Index]) then Exit;
  Result := True;
end;

procedure DownloadVoice;
var
  Notice: String;
begin
  VoiceDownload.Clear;
#include VoiceDownloads
  VoiceDownload.Show;
  try
    try
      VoiceDownload.Download;
      VoiceDownloaded := True;
    except
      Log('Voice download: ' + GetExceptionMessage);
      if VoiceDownload.AbortedByUser then
        Notice := CustomMessage('VoiceSkipped')
      else
        Notice := CustomMessage('VoiceFailed');
    end;
  finally
    VoiceDownload.Hide;
  end;
  if Notice <> '' then MsgBox(Notice, mbInformation, MB_OK);
end;

procedure InitializeWizard;
begin
  VoiceOption := CreateInputOptionPage(wpSelectDir, CustomMessage('VoiceTitle'), CustomMessage('VoiceSubtitle'),
    CustomMessage('VoiceDetails'), False, False);
  VoiceOption.Add(CustomMessage('VoiceCheck'));
  VoiceOption.Values[0] := True;
  VoiceDownload := CreateDownloadPage(CustomMessage('VoiceDownload'), CustomMessage('VoiceVerify'), nil);
  VoiceDownload.ShowBaseNameInsteadOfUrl := True;
  ModelCheckPage := CreateOutputProgressPage(CustomMessage('ModelTitle'), CustomMessage('ModelCheck'));
  ModelDownload := CreateDownloadPage(CustomMessage('ModelTitle'), CustomMessage('ModelVerify'), nil);
  ModelDownload.ShowBaseNameInsteadOfUrl := True;
  DesktopBox := TNewCheckBox.Create(WizardForm);
  DesktopBox.Parent := WizardForm.FinishedPage;
  DesktopBox.Left := WizardForm.RunList.Left + ScaleX(2);
  DesktopBox.Width := WizardForm.RunList.Width;
  DesktopBox.Height := ScaleY(20);
  DesktopBox.Caption := CustomMessage('DesktopShortcut');
  DesktopBox.Checked := True;
  DesktopBox.Visible := False;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then begin
    DesktopBox.Top := WizardForm.RunList.Top + ScaleY(28);
    DesktopBox.Visible := not FileExists(DesktopLink);
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Error: String;
begin
  Result := True;
  if CurPageID = wpReady then begin
    // The same gate applies to interactive and simulated (silent) Next clicks.
    // A rejected directory must not cause any model reads, writes or requests.
    Error := InstallLocationError(WizardDirValue);
    if Error <> '' then begin
      Log('Setup refused the installation folder: ' + Error);
      if not WizardSilent then MsgBox(Error, mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if not EnsureModel then begin
      // Empty reason = explicit stop. Stay on Ready without a failure dialog.
      if ModelBlock <> '' then begin
        Log('Setup stopped before installation: ' + ModelBlock);
        if not WizardSilent then MsgBox(ModelBlock, mbError, MB_OK);
      end;
      Result := False;
      Exit;
    end;
    if not WizardSilent and VoiceOption.Values[0] and not VoicePresent and not VoiceDownloaded then DownloadVoice;
  end;
  if (CurPageID = wpFinished) and DesktopBox.Visible and DesktopBox.Checked and not FileExists(DesktopLink) then begin
    try
      CreateShellLink(DesktopLink, CustomMessage('OpenNow'), ExpandConstant('{app}\{#Launcher}'),
        ExpandConstant('-B "{app}\{#Entry}"'), ExpandConstant('{app}'), ExpandConstant('{app}\{#Icon}'), 0, SW_SHOWNORMAL);
    except
      MsgBox(CustomMessage('DesktopFailed'), mbInformation, MB_OK);
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep = ssInstall then begin
    // Reached only when Setup is silent and PrepareToInstall found a reason: nothing has been written yet,
    // and Abort is a silent exception, so Setup leaves with an error result instead of a dialog.
    if ModelStop <> '' then begin
      Log('Setup stopped before writing any file: ' + ModelStop);
      Abort;
    end;
  end;
  if CurStep <> ssPostInstall then Exit;
  if not FileExists(ExpandConstant('{#DataDir}\install-language')) and ForceDirectories(ExpandConstant('{#DataDir}')) then
    if not SaveStringToFile(ExpandConstant('{#DataDir}\install-language'), ActiveLanguage, False) then
      Log('Could not save the initial application language.');
  if not VoiceDownloaded or not VoiceOption.Values[0] then Exit;
  WizardForm.StatusLabel.Caption := CustomMessage('VoiceInstall');
  if not Exec(ExpandConstant('{app}\python\python.exe'),
    ExpandConstant('-B "{app}\tools\install_ordinary_voice.py" "{tmp}" "{#VoiceDir}"'),
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then begin
    Log(Format('Voice installation result: %d', [Code]));
    SuppressibleMsgBox(CustomMessage('VoiceInstallFailed'), mbInformation, MB_OK, IDOK);
  end;
end;
