; Inno Setup betiği: yönetici izni istemeyen, kullanıcı başına kurulum. Kullanım: packaging/build.ps1
#ifndef Version
  #define Version "0.0.0"
#endif

[Setup]
AppId={{6F1C7F6E-3B0B-4B39-9C35-3B5A5E2E71B4}
AppName=Bilge Kağan
AppVersion={#Version}
AppPublisher=Salih Yeşil
DefaultDirName={localappdata}\Programs\Bilge Kagan
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
LicenseFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=BilgeKagan-Setup-{#Version}
SetupIconFile=bilge-kagan.ico
UninstallDisplayIcon={app}\BilgeKagan.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\BilgeKagan\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Bilge Kağan"; Filename: "{app}\BilgeKagan.exe"
Name: "{autodesktop}\Bilge Kağan"; Filename: "{app}\BilgeKagan.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\BilgeKagan.exe"; Description: "{cm:LaunchProgram,Bilge Kağan}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\BilgeKagan.exe"; Flags: nowait; Check: RestartApp

[Code]
const
  WebView2 = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

{ Uygulama içinden güncellemede (bkz. update.py) kurulum bitince uygulama yeniden açılır. }
function RestartApp: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RESTARTAPP|0}') = '1');
end;

{ Uygulama açıkken dosyaları değiştirilemez. Güncellemede kendisi kapanır; kısa süre beklenir. }
function WaitForApp: Boolean;
var
  I: Integer;
begin
  for I := 1 to 40 do
    if CheckForMutexes('BilgeKaganTekKopya') then
      Sleep(500)
    else
      Break;
  Result := True;
  while Result and CheckForMutexes('BilgeKaganTekKopya') do
    Result := SuppressibleMsgBox('Bilge Kağan açık. Kapatıp yeniden deneyin.', mbError, MB_RETRYCANCEL, IDCANCEL) = IDRETRY;
end;

function InitializeSetup: Boolean;
begin
  Result := WaitForApp;
end;

function InitializeUninstall: Boolean;
begin
  Result := WaitForApp;
end;

function HasWebView2: Boolean;
var
  V: String;
begin
  Result := (RegQueryStringValue(HKLM32, WebView2, 'pv', V) or RegQueryStringValue(HKCU, WebView2, 'pv', V))
    and (V <> '') and (V <> '0.0.0.0');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  if HasWebView2 then
    Exit;
  try
    DownloadTemporaryFile(WebView2Url, 'webview2.exe', '', nil);
    Exec(ExpandConstant('{tmp}\webview2.exe'), '/silent /install', '', SW_SHOW, ewWaitUntilTerminated, Code);
  except
  end;
  if not HasWebView2 then
    Result := 'Pencere için gereken Microsoft WebView2 kurulamadı. İnternet bağlantınızı denetleyip yeniden deneyin.';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  Data := ExpandConstant('{localappdata}\BilgeKagan');
  if (Step = usPostUninstall) and DirExists(Data) then
    if SuppressibleMsgBox('İndirilen modeller, sohbetler ve ayarlar da silinsin mi?' + #13#10#13#10 + Data +
      ''#13#10#13#10'Belge klasörünüze dokunulmaz.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(Data, True, True, True);
end;
