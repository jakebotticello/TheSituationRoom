; TSaR Setup.exe, the file at the root of the public clone: one double-click, current-user install, no administrator.
; Built by distro/preview/build.py with the pinned Inno Setup 6.7.4:  ISCC /DStage=<dir> /DVersion=<sha12> /DOutDir=<dir> /DIcon=<ico> /DUninstall=<ps1> installer.iss
; It carries only the envelope (the launcher, its icon, the uninstall script). The clone it sits in IS the product: Setup finds it from its own folder,
; fetches what the machine lacks against distro/preview/release_inputs.ini (Python, Git, WebView2, the wheels; every download is sha256-checked),
; then runs the bootstrap. Program files: %LOCALAPPDATA%\Programs\TSaR ({app}). Data: %LOCALAPPDATA%\TSaR. Uninstall leaves the clone and the data.
; Every step checks its own result and says which one failed; none changes PATH, the registry outside the uninstall entry, or any other install.

#if Ver < EncodeVer(6, 7, 4) || Ver >= EncodeVer(6, 7, 5)
  #error This installer is built only with the pinned Inno Setup 6.7.4.
#endif
#ifndef Stage
  #error build.py passes /DStage, /DVersion, /DOutDir, /DIcon and /DUninstall.
#endif

; the install folder ({app}), named once: InitializeSetup runs before Inno has set {app}, so it expands this instead
#define InstallDir "{localappdata}\Programs\TSaR"

[Setup]
AppId={{17F6A45E-6044-485D-BABF-F11EB4D71539}
AppName=TSaR
AppVersion={#Version}
AppPublisher=TSaR
DefaultDirName={#InstallDir}
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\bin\tsar.ico
OutputDir={#OutDir}
OutputBaseFilename=Setup
CloseApplications=no

[Messages]
WelcomeLabel2=This sets TSaR up for your Windows account only, using the folder you cloned it into. No administrator access is needed.%n%nSetup installs what your computer is missing, then opens TSaR. After the assistant you chose signs in, TSaR opens its own TSaR room and starts one assistant for you there.%n%nYour Windows account's folder name may contain spaces, but for now only plain English letters, digits and punctuation: if it has any other character, Setup stops before changing anything.

[Files]
Source: "{#Stage}\TSaR.exe"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "{#Icon}"; DestDir: "{app}\bin"; DestName: "tsar.ico"; Flags: ignoreversion
Source: "{#Uninstall}"; DestDir: "{app}\bin"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\TSaR"; Filename: "{app}\bin\TSaR.exe"; IconFilename: "{app}\bin\tsar.ico"

[Run]
; opens TSaR once every step passed and the bootstrap did not refuse (exit 0 done or 3 waiting on the person's sign-in). postinstall, because Inno
; checks a plain [Run] entry before ssPostInstall, where those steps run; this one is a ticked box on the last page, and a silent run opens it too
Filename: "{app}\bin\TSaR.exe"; Description: "Open TSaR"; Flags: nowait postinstall; Check: ShouldOpenTSaR

[Code]
const
  WebView2Client = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  PipOffline = '--disable-pip-version-check --no-index';          // every pip call: only the pinned, already downloaded wheels

function SetEnvironmentVariableW(Name, Value: String): Boolean; external 'SetEnvironmentVariableW@kernel32.dll stdcall';

var
  ProviderPage: TInputOptionWizardPage;
  Downloads: TDownloadWizardPage;
  Recorded: String;          // claude, codex or both when this machine was already set up; the person is not asked again
  GitExe: String;            // the usable git.exe, absolute, found or fetched
  OpenAfter: Boolean;
  NeedWheels: Boolean;
  Head: String;              // the clone's HEAD commit, once git has named it
  Stage: String;             // the step Setup is on, for the failure text
  Changed: Boolean;          // true once a step has written anything outside Setup's own program files

function Src(): String;
begin
  Result := RemoveBackslash(ExpandConstant('{src}'));
end;

function Pin(const Section, Key: String): String;
begin
  Result := GetIniString(Section, Key, '', Src() + '\distro\preview\release_inputs.ini');
end;

function Wheel(const Number: Integer; const Key: String): String;
begin
  Result := Pin('w' + IntToStr(Number), Key);
end;

function ProfileIsAscii(): Boolean;
var
  Path: String;
  I: Integer;
begin
  Path := ExpandConstant('{localappdata}');
  Result := True;
  for I := 1 to Length(Path) do
    if Ord(Path[I]) > 127 then Result := False;
end;

// a user-scope Python 3.13 that is not ours would be taken over by the Python installer (they share one registration)
function ForeignUserPython(): Boolean;
var
  Where: String;
begin
  Result := RegQueryStringValue(HKCU, 'Software\Python\PythonCore\3.13\InstallPath', '', Where) and
            (CompareText(RemoveBackslash(Where), ExpandConstant('{#InstallDir}\python')) <> 0);
end;

// runs a program with its output (both streams) in {tmp}, -> its exit code; -1 when it could not start
function RunCapture(const ExeFile, Params, Dir: String; var Text: String): Integer;
var
  Capture: String;
  Back: AnsiString;
begin
  Capture := ExpandConstant('{tmp}\capture.txt');
  DeleteFile(Capture);
  Text := '';
  if not Exec(ExpandConstant('{cmd}'), '/C ""' + ExeFile + '" ' + Params + ' > "' + Capture + '" 2>&1"', Dir, SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1
  else if LoadStringFromFile(Capture, Back) then
    Text := Trim(String(Back));
end;

function JsonString(const Text, Key: String): String;
var
  P: Integer;
  Rest: String;
begin
  Result := '';
  P := Pos('"' + Key + '"', Text);
  if P = 0 then Exit;
  Rest := Copy(Text, P + Length(Key) + 2, Length(Text));
  P := Pos(':', Rest);
  if P = 0 then Exit;
  Rest := TrimLeft(Copy(Rest, P + 1, Length(Rest)));
  if (Rest = '') or (Rest[1] <> '"') then Exit;
  Rest := Copy(Rest, 2, Length(Rest));
  P := Pos('"', Rest);
  if P > 0 then Result := Copy(Rest, 1, P - 1);
end;

// the choice this machine was seeded with (the bootstrap refuses a different one on a re-run), or ''
function RecordedChoice(): String;
var
  Text: AnsiString;
begin
  Result := '';
  if LoadStringFromFile(ExpandConstant('{localappdata}\TSaR\machine\bundled_room.json'), Text) then
  begin
    Result := LowerCase(JsonString(String(Text), 'preference'));
    if (Result <> 'claude') and (Result <> 'codex') and (Result <> 'both') then Result := '';
  end;
end;

// a git that Setup and the launchers can use: it runs, and its Git Bash sits where Git for Windows puts it
function GitUsable(const Exe: String): Boolean;
var
  Text: String;
begin
  Result := (Exe <> '') and FileExists(Exe) and FileExists(ExtractFileDir(ExtractFileDir(Exe)) + '\usr\bin\bash.exe') and
            (RunCapture(Exe, '--version', '', Text) = 0);
end;

function FindGit(): String;
var
  Candidates: array[0..4] of String;
  I: Integer;
begin
  Candidates[0] := FileSearch('git.exe', GetEnv('PATH'));
  Candidates[1] := ExpandConstant('{commonpf}\Git\cmd\git.exe');
  Candidates[2] := ExpandConstant('{commonpf32}\Git\cmd\git.exe');
  Candidates[3] := ExpandConstant('{localappdata}\Programs\Git\cmd\git.exe');
  Candidates[4] := ExpandConstant('{app}\git\cmd\git.exe');
  Result := '';
  for I := 0 to 4 do
    if (Result = '') and GitUsable(Candidates[I]) then Result := Candidates[I];
end;

function WebView2Present(): Boolean;
var
  Version: String;
begin
  Result := (RegQueryStringValue(HKLM32, WebView2Client, 'pv', Version) or RegQueryStringValue(HKCU, WebView2Client, 'pv', Version))
            and (Version <> '') and (Version <> '0.0.0.0');
end;

function InitializeSetup(): Boolean;
begin
  Result := False;
  if not ProfileIsAscii() then
    SuppressibleMsgBox('TSaR cannot be installed for this Windows account yet: its profile folder name has a character outside plain ASCII, ' +
           'which the launchers cannot read. Nothing was changed.', mbError, MB_OK, IDOK)
  else if not FileExists(Src() + '\distro\preview\release_inputs.ini') then
    SuppressibleMsgBox('Setup.exe must stay in the root of the TSaR clone, next to its distro folder. This copy is in ' + Src() +
           ', which is not one. Nothing was changed.', mbError, MB_OK, IDOK)
  else if not (DirExists(Src() + '\.git') or FileExists(Src() + '\.git')) then
    SuppressibleMsgBox('This folder is not a git clone (it has no .git). Setup installs TSaR from the clone it sits in, so get the repository with ' +
           '"git clone", not "Download ZIP". Nothing was changed.', mbError, MB_OK, IDOK)
  else if ForeignUserPython() and not FileExists(ExpandConstant('{#InstallDir}\python\python.exe')) then
    SuppressibleMsgBox('Another Python 3.13 is already installed for this Windows account. TSaR will not replace it. Nothing was changed.',
           mbError, MB_OK, IDOK)
  else
    Result := True;
end;

procedure InitializeWizard();
var
  Preset: String;
begin
  Recorded := RecordedChoice();
  ProviderPage := CreateInputOptionPage(wpWelcome, 'Your assistant',
    'Which assistant do you want TSaR to use?',
    'TSaR opens its TSaR room and starts one assistant there once the one you chose has signed in. With Both, that is Claude, and Codex connects when you are ready.',
    True, False);
  ProviderPage.Add('Claude');
  ProviderPage.Add('Codex');
  ProviderPage.Add('Both');
  Preset := Recorded;
  if Preset = '' then Preset := LowerCase(ExpandConstant('{param:providers|claude}'));
  ProviderPage.Values[0] := Preset = 'claude';
  ProviderPage.Values[1] := Preset = 'codex';
  ProviderPage.Values[2] := Preset = 'both';
  if not (ProviderPage.Values[0] or ProviderPage.Values[1] or ProviderPage.Values[2]) then ProviderPage.Values[0] := True;
  if Recorded <> '' then
    ProviderPage.Description := 'TSaR is already set up with ' + Recorded + '. Keep that, or choose Both to add the other assistant. Other changes are refused by name.';
  Downloads := CreateDownloadPage(SetupMessage(msgWizardPreparing), 'Downloading what this computer is missing. Every file is checked against its pinned digest.', nil);
end;

function ProviderList(): String;
begin
  if ProviderPage.Values[2] then Result := 'claude codex'
  else if ProviderPage.Values[1] then Result := 'codex'
  else Result := 'claude';
end;

procedure Step(const Title, ExeFile, Params, Dir: String);
var
  Code: Integer;
begin
  Stage := Title;
  Changed := True;
  Log(Title);          // Inno stamps each line, so the log says where the time went
  WizardForm.StatusLabel.Caption := Title;
  WizardForm.FileNameLabel.Caption := '';
  if not Exec(ExeFile, Params, Dir, SW_HIDE, ewWaitUntilTerminated, Code) then
    RaiseException(Title + ' failed: ' + SysErrorMessage(Code));
  if Code <> 0 then
    RaiseException(Title + ' failed (exit ' + IntToStr(Code) + ').');
end;

// writes one line, reads it back, and refuses anything else: the launchers refuse an unreadable file, so Setup does first
procedure WriteChecked(const FileName, Line: String);
var
  Back: AnsiString;
begin
  Stage := 'Recording where TSaR is installed';
  Changed := True;
  ForceDirectories(ExtractFileDir(FileName));
  if not SaveStringToFile(FileName, Line + #13#10, False) then RaiseException('Could not write ' + FileName);
  if not LoadStringFromFile(FileName, Back) or (Trim(String(Back)) <> Line) then RaiseException('Could not read back ' + FileName);
end;

procedure RequireFile(const What, FileName: String);
begin
  if not FileExists(FileName) then RaiseException(What + ' is missing after its step: ' + FileName);
end;

// does the room's Python (and the frame's venv) already hold every package the clone's requirements name? Asked of pip itself, offline.
function PackagesPresent(): Boolean;
var
  Py, Venv, Text: String;
begin
  Py := ExpandConstant('{app}\python\python.exe');
  Venv := Src() + '\frame\.venv\Scripts\python.exe';
  Result := FileExists(Py) and FileExists(Venv) and
    (RunCapture(Py, '-m pip install --dry-run ' + PipOffline + ' -r "' + Src() + '\requirements.txt"', '', Text) = 0) and
    (RunCapture(Venv, '-m pip install --dry-run ' + PipOffline + ' -r "' + Src() + '\frame\requirements.txt"', '', Text) = 0);
end;

function QueueDownload(const Section: String): Boolean;
begin
  Result := Pin(Section, 'url') <> '';
  if Result then Downloads.Add(Pin(Section, 'url'), Pin(Section, 'file'), Pin(Section, 'sha256'));
end;

// a wheel that lives in the clone itself (a package that publishes none): copied beside the downloads and held to its pin
procedure CopyLocalWheel(const Section: String);
var
  Target: String;
begin
  Target := ExpandConstant('{tmp}\') + Pin(Section, 'file');
  if not FileCopy(Src() + '\' + Pin(Section, 'path'), Target, False) then RaiseException('Could not read ' + Pin(Section, 'path') + ' from the clone.');
  if CompareText(GetSHA256OfFile(Target), Pin(Section, 'sha256')) <> 0 then
    RaiseException(Pin(Section, 'path') + ' is not the pinned file; pull the clone again.');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Count, I: Integer;
begin
  Result := True;
  if CurPageID <> wpReady then Exit;
  Downloads.Clear;
  try
    if not WebView2Present() then QueueDownload('webview2');
    if not FileExists(ExpandConstant('{app}\python\python.exe')) then QueueDownload('python');
    GitExe := FindGit();
    if GitExe = '' then QueueDownload('git');
    NeedWheels := not PackagesPresent();
    if NeedWheels then
    begin
      Count := StrToIntDef(Pin('wheels', 'count'), -1);
      if Count < 1 then RaiseException('release_inputs.ini has no wheel list; pull the clone again.');
      for I := 1 to Count do
        if not QueueDownload('w' + IntToStr(I)) then CopyLocalWheel('w' + IntToStr(I));
    end;
  except
    SuppressibleMsgBox(GetExceptionMessage, mbCriticalError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;
  Downloads.Show;
  try
    try
      Downloads.Download;
    except
      if not Downloads.AbortedByUser then
        SuppressibleMsgBox('A download failed, so nothing was installed: ' + GetExceptionMessage + #13#10 +
                           'Check the internet connection and run Setup again; it fetches only what is still missing.', mbCriticalError, MB_OK, IDOK);
      Result := False;
    end;
  finally
    Downloads.Hide;
  end;
end;

// the clone Setup sits in is the product: it must be the git top-level, and its HEAD is what gets installed
procedure VerifyClone();
var
  Top, Native: String;
begin
  Stage := 'Checking the clone';
  if RunCapture(GitExe, '-C "' + Src() + '" rev-parse --show-toplevel', '', Top) <> 0 then
    RaiseException('Git could not read this folder as a clone: ' + Top);
  Native := Top;
  StringChangeEx(Native, '/', '\', True);
  if CompareText(RemoveBackslash(Native), Src()) <> 0 then
    RaiseException('Setup.exe is not at the root of its clone: git says the clone starts at ' + Top + '.');
  if (RunCapture(GitExe, '-C "' + Src() + '" rev-parse HEAD', '', Head) <> 0) or (Length(Head) <> 40) then
    RaiseException('Git could not name the clone''s HEAD commit: ' + Head);
end;

procedure InstallEverything();
var
  Py, Git, GitRoot, Tools, Cache, AppData, Tmp, VenvPy, Pyw, Docs, Text: String;
  Code: Integer;
  Report: AnsiString;
begin
  AppData := ExpandConstant('{localappdata}\TSaR');
  Py := ExpandConstant('{app}\python');
  Git := ExpandConstant('{app}\git');
  Cache := AppData + '\cache\codeboard-runtime';
  Tmp := ExpandConstant('{tmp}');
  VenvPy := Src() + '\frame\.venv\Scripts\python.exe';
  Pyw := Src() + '\frame\.venv\Scripts\pythonw.exe';

  if GitExe <> '' then VerifyClone();         // a git already on this machine lets the clone be checked before anything is written

  if not WebView2Present() then
  begin
    Step('Installing the WebView2 runtime', Tmp + '\' + Pin('webview2', 'file'), '/silent /install', '');
    if not WebView2Present() then RaiseException('The WebView2 runtime is still not registered after its installer ran.');
  end;

  if not FileExists(Py + '\python.exe') then
  begin
    Step('Installing Python ' + Pin('python', 'version'), Tmp + '\' + Pin('python', 'file'),
         '/quiet InstallAllUsers=0 TargetDir="' + Py + '" Include_launcher=0 InstallLauncherAllUsers=0 Include_test=0 Include_doc=0 ' +
         'Include_dev=0 Include_tcltk=0 Include_pip=1 PrependPath=0 Shortcuts=0 AssociateFiles=0 CompileAll=0', '');
    // the installer stays: the uninstall runs its own /uninstall (the only way to take back what it registered)
    ForceDirectories(ExpandConstant('{app}\payload'));
    if not FileCopy(Tmp + '\' + Pin('python', 'file'), ExpandConstant('{app}\payload\python-installer.exe'), False) then
      RaiseException('Could not keep the Python installer for the uninstall.');
  end;
  RequireFile('Python', Py + '\python.exe');

  if GitExe = '' then
  begin
    Step('Unpacking Git', Tmp + '\' + Pin('git', 'file'), '-y -o"' + Git + '"', '');
    GitExe := Git + '\cmd\git.exe';
  end;
  RequireFile('Git', GitExe);
  GitRoot := ExtractFileDir(ExtractFileDir(GitExe));
  RequireFile('Git Bash', GitRoot + '\usr\bin\bash.exe');
  Tools := ExtractFileDir(GitExe) + ';' + GitRoot + '\usr\bin;' + Py;       // the private folders path.txt hands every launch, and Setup's own PATH
  if Head = '' then VerifyClone();

  if NeedWheels then
  begin
    Step('Installing the room packages', Py + '\python.exe',
         '-m pip install --quiet ' + PipOffline + ' --find-links "' + Tmp + '" -r "' + Src() + '\requirements.txt"', '');
    if not FileExists(Pyw) then
      Step('Creating the window environment', Py + '\python.exe', '-m venv "' + Src() + '\frame\.venv"', '');
    Step('Installing the window packages', VenvPy,
         '-m pip install --quiet ' + PipOffline + ' --find-links "' + Tmp + '" -r "' + Src() + '\frame\requirements.txt"', '');
  end;
  RequireFile('The TSaR window', Pyw);

  // the Code Map runtime's downloads, pinned by the room's own manifest: 2 = a fetch failed (nothing was judged against a pin; run Setup again)
  Stage := 'Fetching the Code Map runtime';
  Changed := True;
  Log(Stage);
  WizardForm.StatusLabel.Caption := Stage;
  Code := RunCapture(Py + '\python.exe', '-m room.codeboard_runtime_cache prepare --cache "' + Cache + '"', Src(), Text);
  if Code = 2 then RaiseException('The Code Map runtime could not be downloaded (' + Text + '). Check the internet connection and run Setup again.');
  if Code <> 0 then RaiseException('The Code Map runtime download was refused: ' + Text);
  Step('Checking the Code Map runtime', Py + '\python.exe', '-m room.codeboard_runtime_cache verify --cache "' + Cache + '"', Src());

  // the two files every launcher reads: where the product is, and which private folders go in front of the child's PATH
  WriteChecked(AppData + '\app\path.txt', Tools);
  WriteChecked(ExpandConstant('{app}\bin\packaged.txt'), Src());

  Docs := Src() + '\distro\preview\starter_docs';
  OpenAfter := False;
  Stage := 'The TSaR setup step';
  WizardForm.StatusLabel.Caption := 'Setting up TSaR';
  // the bootstrap and the room.install it runs call "git" and the room's tools by name: Setup's own process (and so its children) gets the same
  // folders path.txt hands every later launch. Nothing outside this process changes.
  if not SetEnvironmentVariableW('PATH', Tools + ';' + GetEnv('PATH')) then
    RaiseException('Setup could not put its private Git and Python on its own PATH.');
  if not Exec(Py + '\python.exe',
              '-m distro.preview.bootstrap run --product-root "' + Src() + '" --ref ' + Head + ' --python "' + Py + '\python.exe" --git "' + GitExe +
              '" --runtime-cache "' + Cache + '" --universal "' + Docs + '" --universal-docs Team_Working_Rules.md Stop_And_Ask.md --providers ' + ProviderList(),
              Src(), SW_HIDE, ewWaitUntilTerminated, Code) then
    RaiseException('Setup could not start the TSaR setup step: ' + SysErrorMessage(Code));
  // 0 done, 3 waiting for the sign-in (the install stays done); 1 refused and 2 failed leave a named reason in state.json
  OpenAfter := (Code = 0) or (Code = 3);
  if not OpenAfter then
    RaiseException('The TSaR setup step stopped (code ' + IntToStr(Code) + '; 1 means it refused by name, 2 that it failed part-way). ' +
                   'Its report names the stage and what to do: ' + AppData + '\preview\state.json.');
  if (Code = 0) and LoadStringFromFile(AppData + '\preview\state.json', Report) and (Pos('"result": "done"', String(Report)) = 0) then
    SuppressibleMsgBox('TSaR is already up to date. Opening it.', mbInformation, MB_OK, IDOK);
end;

function ShouldOpenTSaR(): Boolean;
begin
  Result := OpenAfter;
end;

// a stopped step is caught in CurStepChanged, so Inno sees a completed run and would exit 0. Inno asks only then; its own failure codes stand.
function GetCustomSetupExitCode(): Integer;
begin
  if OpenAfter then Result := 0 else Result := 10;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    try
      InstallEverything();
    except
      OpenAfter := False;
      Log('Setup stopped at "' + Stage + '": ' + GetExceptionMessage);
      if Changed then
        SuppressibleMsgBox('Setup stopped at "' + Stage + '": ' + GetExceptionMessage + #13#10#13#10 +
                           'Some steps had already run, so this computer is partly set up: a re-run checks each step and continues from where it stopped, ' +
                           'and says what it finds. Setup''s log has the same lines.', mbCriticalError, MB_OK, IDOK)
      else
        SuppressibleMsgBox('Setup stopped at "' + Stage + '": ' + GetExceptionMessage + #13#10#13#10 +
                           'It stopped before it installed anything TSaR needs. Run Setup again once that is fixed.', mbCriticalError, MB_OK, IDOK);
    end;
  end;
end;

// Uninstall first stops and removes the scheduled tasks that run this install's launcher, and every process running from this install. If that
// is not fully done it refuses here, before one file is removed. It then removes only what Setup put in {app} and the path.txt Setup wrote;
// the data root, the clone, vendor sign-ins and any Python or Git that was not installed by Setup stay.
function InitializeUninstall(): Boolean;
var
  Code: Integer;
  Data: String;
  Line: AnsiString;
  Product: String;
begin
  Data := ExpandConstant('{localappdata}\TSaR');
  Result := False;
  if not LoadStringFromFile(ExpandConstant('{app}\bin\packaged.txt'), Line) then
  begin
    SuppressibleMsgBox('TSaR cannot find which clone it was installed from (bin\packaged.txt). Nothing was uninstalled.', mbError, MB_OK, IDOK);
    Exit;
  end;
  Product := Trim(String(Line));
  Result := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
                 '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\bin\uninstall_tasks.ps1') + '" -Launcher "' +
                 Data + '\app\tsar_launch.exe" -Program "' + ExpandConstant('{app}') + '" -Venv "' + Product + '\frame\.venv" -Product "' + Product + '"',
                 '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  if not Result then
    SuppressibleMsgBox('TSaR could not stop or remove all of its scheduled tasks or running programs. Nothing was uninstalled. ' +
           'Close TSaR and run the uninstall again.', mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
  Py: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    DeleteFile(ExpandConstant('{localappdata}\TSaR\app\path.txt'));
    Py := ExpandConstant('{app}\python');
    if FileExists(Py + '\python.exe') and FileExists(ExpandConstant('{app}\payload\python-installer.exe')) then
      Exec(ExpandConstant('{app}\payload\python-installer.exe'), '/uninstall /quiet', '', SW_HIDE, ewWaitUntilTerminated, Code);
    DelTree(ExpandConstant('{app}\git'), True, True, True);
    DelTree(Py, True, True, True);
  end;
end;
