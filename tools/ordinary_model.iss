// The online installer needs a verified model before writing program files.
// Existing program files are read-only inputs, never cleanup targets. A bad
// digest permits a fresh download; inability to read a file is not corruption.
type
  TModelStatus = (msMissing, msDamaged, msBlocked, msReady);

function MoveFileExW(Existing, Destination: String; Flags: LongWord): Boolean;
  external 'MoveFileExW@kernel32.dll stdcall';

function ModelTarget: String;
begin
  Result := ExpandConstant('{#ModelFolder}\{#ModelName}');
end;

function ModelProgramCopy: String;
begin
  Result := ExpandConstant('{app}\runtime\models\{#ModelName}');
end;

function CheckModelFile(const Path: String): TModelStatus;
var
  Stream: TFileStream;
  Attributes, Error: LongWord;
begin
  Result := msBlocked;
  Attributes := GetFileAttributesW(Path);
  if Attributes = $FFFFFFFF then begin
    Error := DLLGetLastError;
    if (Error = 2) or (Error = 3) then Result := msMissing;
    Exit;
  end;
  if (Attributes and $410) <> 0 then Exit; // directory or reparse point
  try
    Stream := TFileStream.Create(Path, fmOpenRead or fmShareDenyWrite);
    try
      if Stream.Size <> {#ModelBytes} then Result := msDamaged
      else if Lowercase(GetSHA256OfStream(Stream)) = '{#ModelSha256}' then Result := msReady
      else Result := msDamaged;
    finally
      Stream.Free;
    end;
  except
    Log('Cannot check model ' + Path + ': ' + GetExceptionMessage);
    Result := msBlocked;
  end;
end;

function StoreModel(const Source: String): Boolean;
var
  Target, Folder, StageDir, Stage: String;
begin
  Result := False;
  Target := ModelTarget;
  Folder := ExtractFileDir(Target);
  // Only clean a staging directory we created exclusively for this invocation.
  StageDir := AddBackslash(Folder) + ExtractFileName(ExpandConstant('{tmp}'));
  Stage := AddBackslash(StageDir) + 'model.tmp';
  try
    if not ForceDirectories(Folder) then Exit;
    if not CreateDir(StageDir) then Exit;
    try
      if not FileCopy(Source, Stage, True) then begin
        Log('Model staging copy failed.');
        Exit;
      end;
      if CheckModelFile(Stage) <> msReady then begin
        Log('Staged model did not verify.');
        Exit;
      end;
      // Same volume, MOVEFILE_REPLACE_EXISTING. Never truncate or unlink the
      // destination first; failure leaves the previous file at its old path.
      if not MoveFileExW(Stage, Target, 1) then begin
        Log('Could not commit the verified model.');
        Exit;
      end;
      Result := CheckModelFile(Target) = msReady;
    finally
      if FileExists(Stage) then DeleteFile(Stage);
      RemoveDir(StageDir);
    end;
  except
    Log('Could not store the model: ' + GetExceptionMessage);
  end;
end;

function ModelReuse: String;
var
  Status: TModelStatus;
begin
  Result := 'blocked';
  Status := CheckModelFile(ModelTarget);
  if Status = msReady then begin
    Log('Reusing the verified model in the data folder.');
    Result := 'ready';
    Exit;
  end;
  if Status = msBlocked then Exit;
  Status := CheckModelFile(ModelProgramCopy);
  if Status = msBlocked then Exit;
  if Status = msReady then begin
    // Failure to copy a healthy source is a storage problem, not a reason
    // to remove that source or to download another copy.
    if StoreModel(ModelProgramCopy) then begin
      Log('Reused the verified model from the program folder.');
      Result := 'ready';
    end;
    Exit;
  end;
  Result := ''; // Both missing or damaged. Leave them alone until replacement.
end;

function ModelDownloadFrom(const Address: String): String;
begin
  Result := 'failed';
  ModelDownload.Clear;
  ModelDownload.Add(Address, '{#ModelName}', '{#ModelSha256}');
  ModelDownload.Show;
  try
    try
      ModelDownload.Download;
      Result := '';
    except
      if not ModelDownload.AbortedByUser then
        Log(Format('Model download from %s failed: %s', [Address, GetExceptionMessage]));
    end;
    if ModelDownload.AbortedByUser then begin
      Log('The user stopped the model download; Setup does not try another address.');
      Result := 'cancel';
    end;
  finally
    ModelDownload.Hide;
  end;
end;

function ModelFetch: String;
var
  Index: Integer;
begin
  Result := 'failed';
  for Index := 0 to ModelSourceCount - 1 do begin
    Result := ModelDownloadFrom(ModelSource(Index));
    if Result = 'cancel' then Exit;
    if Result = '' then begin
      if not StoreModel(ExpandConstant('{tmp}\{#ModelName}')) then Result := 'blocked';
      Exit;
    end;
  end;
end;

function EnsureModel: Boolean;
var
  Round: Integer;
  Outcome: String;
begin
  Result := True;
  ModelBlock := '';
#if ModelBundled
  Exit;
#endif
  // Recheck on every explicit attempt: the user may have gone back, changed
  // the destination, or repaired the model since the previous attempt.
  if not WizardSilent then ModelCheckPage.Show;
  try
    Outcome := ModelReuse;
  finally
    if not WizardSilent then ModelCheckPage.Hide;
  end;
  if Outcome = 'ready' then Exit;
  Result := False;
  for Round := 1 to 3 do begin
    if Outcome = 'blocked' then Break;
    Outcome := ModelFetch;
    if Outcome = 'cancel' then Exit;
    if Outcome = '' then begin
      Result := True;
      Exit;
    end;
    if Outcome = 'blocked' then Break;
    Log(Format('Memory search model attempt %d did not finish.', [Round]));
    if (Round < 3) and not WizardSilent then
      if MsgBox(CustomMessage('ModelRetry'), mbError, MB_RETRYCANCEL) <> IDRETRY then Exit;
  end;
  if Outcome = 'blocked' then ModelBlock := CustomMessage('ModelStorage')
  else ModelBlock := CustomMessage('ModelMissing');
end;

function ModelInstallProblem: String;
var
  Outcome: String;
begin
  Result := '';
#if ModelBundled
  Exit;
#endif
  // Optional voice work can be lengthy. Check the actual files again, not a
  // cached result. Repair from a healthy program copy or stop before [Files].
  Outcome := ModelReuse;
  if Outcome = 'blocked' then Result := CustomMessage('ModelStorage')
  else if Outcome <> 'ready' then Result := CustomMessage('ModelBroken');
end;
