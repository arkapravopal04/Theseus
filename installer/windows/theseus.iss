; Theseus-Setup.exe: installs theseus for people who'd rather not use a terminal.
;
; What it does, all inside the user's own folder (no admin rights):
;   1. A pinned uv (bundled) downloads Python and theseus-cad from PyPI into
;      %LOCALAPPDATA%\Programs\Theseus, with a progress page.
;   2. Adds a Theseus shortcut (Start menu, optionally the desktop) that opens the drop page in the
;      browser with no terminal window (`theseus-launch`).
;   3. Optionally connects theseus to the AI apps it finds (`theseus setup ai --yes`).
; Uninstalling takes theseus back out of those AI apps and deletes the folder.
;
; Build with build.ps1. Command-line options, for testing:
;   /SOURCE=<wheel or path>   install that instead of theseus-cad from PyPI
;   /NOAI=1                   never touch AI app settings (also untick the task)

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define Launcher "{app}\tools\theseus-cad\Scripts\theseus-launch.exe"
#define Cli "{app}\tools\theseus-cad\Scripts\theseus.exe"

[Setup]
AppId={{7C1D3F52-6B1E-4E1A-9C55-3E0F2A4B8D11}
AppName=Theseus
AppVersion={#AppVersion}
AppVerName=Theseus
AppPublisher=theseus-cad
AppPublisherURL=https://github.com/arkapravopal04/Theseus
AppSupportURL=https://github.com/arkapravopal04/Theseus/issues
DefaultDirName={localappdata}\Programs\Theseus
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=Theseus-Setup
SetupIconFile=theseus.ico
UninstallDisplayIcon={app}\theseus.ico
UninstallDisplayName=Theseus
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
; uv links Python folders (junctions); with RedirectionGuard on, uv (started by Setup) may not create them.
RedirectionGuard=no

[Messages]
WelcomeLabel2=This installs Theseus, which shows what changed between two versions of a CAD file.%n%nIt downloads about 250 MB (Python and the 3D engine), so it takes a few minutes. Nothing needs admin rights, and it can be removed like any other app.

[Tasks]
Name: ai; Description: "Let my AI apps use theseus (Claude, Cursor, VS Code, Codex and others, if installed)"; Check: AiAllowed
Name: desktopicon; Description: "Put a Theseus icon on the desktop"

[Files]
Source: "work\uv.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "theseus.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Theseus"; Filename: "{#Launcher}"; IconFilename: "{app}\theseus.ico"; Comment: "See what changed between two versions of a CAD file"
Name: "{userdesktop}\Theseus"; Filename: "{#Launcher}"; IconFilename: "{app}\theseus.ico"; Comment: "See what changed between two versions of a CAD file"; Tasks: desktopicon

[Run]
Filename: "{#Launcher}"; Description: "Open Theseus now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM theseus-launch.exe"; Flags: runhidden; RunOnceId: "StopTheseus"
Filename: "{#Cli}"; Parameters: "setup ai --remove"; Flags: runhidden; RunOnceId: "RemoveFromAiApps"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
; Only the shortcut app's own files: other theseus installs keep files in this folder too.
Type: files; Name: "{localappdata}\theseus\app.json"
Type: files; Name: "{localappdata}\theseus\app.log"
Type: dirifempty; Name: "{localappdata}\theseus"

[Code]
function SetEnvironmentVariable(lpName, lpValue: String): BOOL;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

var
  Progress: TOutputProgressWizardPage;
  Percent: Integer;
  Recent: TStringList;
  AiResult: String;

function AiAllowed: Boolean;
begin
  Result := ExpandConstant('{param:NOAI|0}') <> '1';
end;

procedure InitializeWizard;
begin
  Progress := CreateOutputProgressPage('Installing Theseus',
    'Downloading Python and the 3D engine. This takes a few minutes the first time.');
  Recent := TStringList.Create;
end;

procedure Advance(AtLeast: Integer);
begin
  if AtLeast > Percent then
    Percent := AtLeast;
  if Percent > 97 then
    Percent := 97;
  Progress.SetProgress(Percent, 100);
end;

// uv's output, a line at a time: show it, and move the bar by what it says.
procedure OnUvLine(const S: String; const Error, FirstLine: Boolean);
var
  Line, Stage: String;
begin
  Line := Trim(S);
  if Line = '' then
    exit;
  Recent.Add(Line);
  if Recent.Count > 12 then
    Recent.Delete(0);
  Stage := 'Downloading Theseus...';
  if (Pos('Python', Line) > 0) and (Pos('Installed', Line) = 0) then begin
    Stage := 'Downloading Python...';
    Advance(5);
  end else if Pos('Installed Python', Line) > 0 then
    Advance(15)
  else if Pos('Resolved', Line) = 1 then
    Advance(20)
  else if (Pos('Downloading', Line) = 1) or (Pos('Downloaded', Line) = 1) then begin
    Stage := 'Downloading the 3D engine and the rest...';
    Advance(Percent + 3);
    if Percent > 80 then
      Percent := 80;
  end else if Pos('Prepared', Line) = 1 then begin
    Stage := 'Unpacking...';
    Advance(82);
  end else if Pos('Installed', Line) = 1 then begin
    Stage := 'Finishing...';
    Advance(Percent + 6);
  end;
  Progress.SetText(Stage, Line);
end;

function Tail: String;
var
  I: Integer;
begin
  Result := '';
  for I := 0 to Recent.Count - 1 do
    Result := Result + Recent[I] + #13#10;
end;

procedure UseUvFolders(App: String);
begin
  // Everything under the app folder, so uninstalling removes it all, and nothing from the
  // user's own Python or uv settings gets mixed in.
  SetEnvironmentVariable('UV_TOOL_DIR', App + '\tools');
  SetEnvironmentVariable('UV_TOOL_BIN_DIR', App + '\bin');
  SetEnvironmentVariable('UV_PYTHON_INSTALL_DIR', App + '\python');
  SetEnvironmentVariable('UV_CACHE_DIR', App + '\cache');
  SetEnvironmentVariable('UV_PYTHON_PREFERENCE', 'only-managed');
  SetEnvironmentVariable('UV_NO_CONFIG', '1');
  SetEnvironmentVariable('UV_COMPILE_BYTECODE', '1');
  SetEnvironmentVariable('NO_COLOR', '1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  App, Uv, Source, Params: String;
  Code: Integer;
  Ok: Boolean;
begin
  Result := '';
  App := ExpandConstant('{app}');
  ForceDirectories(App);
  ExtractTemporaryFile('uv.exe');
  Uv := ExpandConstant('{tmp}\uv.exe');
  UseUvFolders(App);
  Source := ExpandConstant('{param:SOURCE|theseus-cad}');
  Params := 'tool install --python 3.12 --upgrade --force';
  if Source <> 'theseus-cad' then
    Params := Params + ' --reinstall-package theseus-cad';
  Params := Params + ' "' + Source + '"';

  Progress.Show;
  try
    repeat
      Percent := 0;
      Recent.Clear;
      Progress.SetText('Starting...', '');
      Progress.SetProgress(0, 100);
      Ok := ExecAndLogOutput(Uv, Params, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Code, @OnUvLine);
      if Ok and (Code = 0) then
        break;
      Log('uv failed (' + IntToStr(Code) + '):' + #13#10 + Tail);
      if SuppressibleMsgBox('Theseus couldn''t be installed.' + #13#10#13#10 +
          'Check the internet connection. If Theseus is already installed and Claude, Cursor or another ' +
          'AI app is open, quit it fully (also from the tray), since it keeps theseus files in use.' + #13#10#13#10 +
          'Last lines:' + #13#10 + Tail, mbError, MB_RETRYCANCEL, IDCANCEL) = IDCANCEL then begin
        Result := 'Theseus couldn''t be downloaded and installed. Nothing was changed on this computer.';
        exit;
      end;
    until False;
    DelTree(App + '\cache', True, True, True);
  finally
    Progress.Hide;
  end;
end;

// Connect the AI apps after the shortcut exists, and say on the last page which ones it reached.
procedure ConnectAiApps;
var
  Output: TExecOutput;
  Code, I: Integer;
  Line, Done, Failed: String;
begin
  Progress.Show;
  try
    Progress.SetText('Letting your AI apps use theseus...', 'Checking that it works, about 10 seconds');
    Progress.SetProgress(98, 100);
    SetEnvironmentVariable('PYTHONIOENCODING', 'ascii:replace');
    Done := '';
    Failed := '';
    if ExecAndCaptureOutput(ExpandConstant('{#Cli}'), 'setup ai --yes', ExpandConstant('{tmp}'),
                            SW_HIDE, ewWaitUntilTerminated, Code, Output) then begin
      for I := 0 to GetArrayLength(Output.StdOut) - 1 do begin
        Line := Trim(Output.StdOut[I]);
        Log(Line);
        if (Copy(Line, 1, 2) = '+ ') and (Pos('AI tools', Line) <> 3) then
          Done := Done + ', ' + Trim(Copy(Line, 3, 15))
        else if Copy(Line, 1, 2) = 'x ' then
          Failed := Failed + ', ' + Trim(Copy(Line, 3, 15));
      end;
    end else
      Failed := ', (couldn''t run theseus)';
    if Done <> '' then
      AiResult := 'Your AI apps can now use theseus: ' + Copy(Done, 3, 1000) +
                  '. Quit and reopen them so they notice.';
    if Failed <> '' then
      AiResult := AiResult + #13#10#13#10 + 'Couldn''t set up: ' + Copy(Failed, 3, 1000) +
                  '. Later, run "theseus doctor" in a terminal to see why.';
  finally
    Progress.Hide;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('ai') then
    ConnectAiApps;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and (AiResult <> '') then
    WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 + AiResult;
end;
