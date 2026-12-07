; ============================================================================
;  Appunti Audio - installer per Windows
;  Richiede Inno Setup 6.3 o piu' recente  (https://jrsoftware.org/isdl.php)
;
;  Come si usa (di solito basta:  python build_installer.py):
;    1. python build.py            -> crea dist\AppuntiAudio\
;    2. compila questo file con Inno Setup (ISCC installer.iss)
;    -> installer\AppuntiAudio-Setup.exe
;
;  Il modello linguistico (1.5B / 3B / 7B) NON e' incluso nell'installer:
;  viene scaricato da Hugging Face durante l'installazione, solo se scelto.
; ============================================================================

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "Appunti Audio"
#define MyAppExe  "AppuntiAudio.exe"
#define BuildDir  "dist\AppuntiAudio"

[Setup]
AppId={{8E1C2B6A-4D5F-4C7B-9A3E-5B2F6D1A7C90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppName}
DefaultDirName={autopf}\{#MyAppName}
DisableProgramGroupPage=yes
; Per default installa solo per l'utente corrente (nessuna richiesta di amministratore);
; nella prima schermata si puo' scegliere "per tutti gli utenti".
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=installer
OutputBaseFilename=AppuntiAudio-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExe}
; SetupIconFile=icona.ico      <- se vuoi un'icona tua, togli il punto e virgola

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon";  Description: "Crea un collegamento sul &Desktop";                  GroupDescription: "Collegamenti:"
Name: "startmenuicon"; Description: "Aggiungi il programma al menu &Start";               GroupDescription: "Collegamenti:"
Name: "notesfolder";  Description: "Crea sul Desktop anche un collegamento alla cartella degli &appunti"; GroupDescription: "Collegamenti:"; Flags: unchecked

[Dirs]
; La cartella dove il programma salva gli appunti (non viene mai cancellata alla disinstallazione)
Name: "{userdocs}\Appunti Audio"; Flags: uninsneveruninstall
Name: "{app}\models\llm"

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Excludes: "models\llm\*.gguf"; Flags: ignoreversion recursesubdirs createallsubdirs
; Il modello scaricato durante l'installazione (se scelto)
Source: "{tmp}\modello.gguf"; DestDir: "{app}\models\llm"; DestName: "{code:ModelFileName}"; Flags: external ignoreversion; Check: ModelWasDownloaded

[Icons]
Name: "{autodesktop}\{#MyAppName}";  Filename: "{app}\{#MyAppExe}";      Tasks: desktopicon
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}";      Tasks: startmenuicon
Name: "{autodesktop}\Appunti (cartella)"; Filename: "{userdocs}\Appunti Audio"; Tasks: notesfolder

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Avvia {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
var
  ModelPage: TInputOptionWizardPage;
  DownloadPage: TDownloadWizardPage;
  ModelDownloaded: Boolean;

{ ---- informazioni sul modello scelto ------------------------------------ }

function ModelUrl: String;
begin
  case ModelPage.SelectedValueIndex of
    0: Result := 'https://huggingface.co/bartowski/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/Qwen2.5-1.5B-Instruct-Q4_K_M.gguf';
    1: Result := 'https://huggingface.co/bartowski/Qwen2.5-3B-Instruct-GGUF/resolve/main/Qwen2.5-3B-Instruct-Q4_K_M.gguf';
    2: Result := 'https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/main/Qwen2.5-7B-Instruct-Q4_K_M.gguf';
  else
    Result := '';
  end;
end;

{ Usata anche come {code:ModelFileName} nella sezione [Files] }
function ModelFileName(Param: String): String;
begin
  case ModelPage.SelectedValueIndex of
    0: Result := 'Qwen2.5-1.5B-Instruct-Q4_K_M.gguf';
    1: Result := 'Qwen2.5-3B-Instruct-Q4_K_M.gguf';
    2: Result := 'Qwen2.5-7B-Instruct-Q4_K_M.gguf';
  else
    Result := 'modello.gguf';
  end;
end;

function ModelLabel: String;
begin
  case ModelPage.SelectedValueIndex of
    0: Result := 'Leggero (1.5B), download di circa 1 GB';
    1: Result := 'Bilanciato (3B), download di circa 1,9 GB';
    2: Result := 'Preciso (7B), download di circa 4,7 GB';
  else
    Result := 'Nessun modello (userai Claude con la tua chiave)';
  end;
end;

function ModelWasDownloaded: Boolean;
begin
  Result := ModelDownloaded;
end;

{ ---- pagine dell'installazione ------------------------------------------ }

function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  Result := True;
end;

procedure InitializeWizard;
begin
  ModelPage := CreateInputOptionPage(wpSelectTasks,
    'Modello per scrivere gli appunti',
    'Scegli il "cervello" che rielabora gli appunti sul tuo computer.',
    'Il modello viene scaricato da internet una volta sola e poi funziona anche offline.' + #13#10 +
    'Piu'' e'' grande, migliori sono gli appunti, ma piu'' serve un computer potente:' + #13#10 + #13#10 +
    '  - Leggero: veloce, ma appunti meno affidabili. Per PC con poca memoria.' + #13#10 +
    '  - Bilanciato: il consigliato per un portatile normale (8 GB di RAM).' + #13#10 +
    '  - Preciso: appunti migliori, ma lento. Serve un PC con 16 GB di RAM.' + #13#10 +
    '  - Nessuno: non scarico nulla e uso Claude (serve una chiave, a pagamento).',
    True, False);
  ModelPage.Add('Leggero (1.5B) - download di circa 1 GB');
  ModelPage.Add('Bilanciato (3B) - download di circa 1,9 GB  (consigliato)');
  ModelPage.Add('Preciso (7B) - download di circa 4,7 GB');
  ModelPage.Add('Nessun modello (uso Claude)');
  ModelPage.SelectedValueIndex := 1;

  DownloadPage := CreateDownloadPage('Scarico il modello',
    'Il download puo'' richiedere diversi minuti, a seconda della connessione. Non chiudere la finestra.',
    @OnDownloadProgress);
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine + MemoTasksInfo + NewLine + NewLine +
            'Modello per gli appunti:' + NewLine + Space + ModelLabel;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpReady then
  begin
    ModelDownloaded := False;
    if ModelUrl <> '' then
    begin
      { se il modello e' gia' installato (aggiornamento) non lo riscarico }
      if FileExists(WizardDirValue + '\models\llm\' + ModelFileName('')) then
        Exit;

      DownloadPage.Clear;
      DownloadPage.Add(ModelUrl, 'modello.gguf', '');
      DownloadPage.Show;
      try
        try
          DownloadPage.Download;
          ModelDownloaded := True;
        except
          Result := False;
          if DownloadPage.AbortedByUser then
            Log('Download annullato dall''utente.')
          else
            SuppressibleMsgBox(
              'Non sono riuscito a scaricare il modello:' + #13#10 + GetExceptionMessage + #13#10 + #13#10 +
              'Controlla la connessione e riprova. Oppure torna indietro e scegli "Nessun modello": ' +
              'potrai aggiungerne uno piu'' tardi da Impostazioni nel programma.',
              mbCriticalError, MB_OK, IDOK);
        end;
      finally
        DownloadPage.Hide;
      end;
    end;
  end;
end;
