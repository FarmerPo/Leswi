"""Guard the installer contracts even on machines without Inno Setup.

The compiled, isolated download and upgrade cases are exercised separately by
scratch/preflight-0294/installer-probe.py. This suite never opens a wizard.
"""
import pathlib
import re
import unittest

TOOLS = pathlib.Path(__file__).resolve().parent.parent / 'tools'
MODEL = (TOOLS / 'ordinary_model.iss').read_text(encoding='utf-8')
INSTALLER = (TOOLS / 'ordinary.iss').read_text(encoding='utf-8')


def body(text, header):
    start = text.index(header)
    return re.sub(r'//.*', '', text[start:text.index('\nend;', start)])


DOWNLOAD = body(MODEL, 'function ModelDownloadFrom')
FETCH = body(MODEL, 'function ModelFetch')
ENSURE = body(MODEL, 'function EnsureModel')
REUSE = body(MODEL, 'function ModelReuse')
STORE = body(MODEL, 'function StoreModel')
CHECK = body(MODEL, 'function CheckModelFile')
FINAL = body(MODEL, 'function ModelInstallProblem')
NEXT = body(INSTALLER, 'function NextButtonClick')
PREPARE = body(INSTALLER, 'function PrepareToInstall')
STEP = body(INSTALLER, 'procedure CurStepChanged')


class DesktopShortcut(unittest.TestCase):
    def test_ownership_checked_when_uninstalling_not_during_install(self):
        self.assertNotIn('[UninstallDelete]', INSTALLER)
        step = body(INSTALLER, 'procedure CurUninstallStepChanged')
        self.assertLess(step.index('usUninstall'), step.index('OwnsDesktopLink'))
        self.assertLess(step.index('OwnsDesktopLink'), step.index('DeleteFile(DesktopLink)'))

    def test_python_flags_are_case_sensitive(self):
        owns = body(INSTALLER, 'function OwnsDesktopLink')
        self.assertIn("CompareText(Link.TargetPath, ExpandConstant('{app}\\{#Launcher}')) = 0", owns)
        self.assertIn("""Link.Arguments = ExpandConstant('-B "{app}\\{#Entry}"')""", owns)

    def test_changed_links_are_protected_from_legacy_deletion_records(self):
        step = body(INSTALLER, 'procedure CurUninstallStepChanged')
        self.assertNotIn('UninstallLogMode=overwrite', INSTALLER)
        self.assertLess(step.index('CreateFileW(DesktopLink'), step.index('OwnsDesktopLink'))
        self.assertIn('FILE_SHARE_READ', step)
        self.assertIn('Abort;', step)
        self.assertIn('CloseHandle', body(INSTALLER, 'procedure DeinitializeUninstall'))


class StoppedDownload(unittest.TestCase):
    def test_stop_wins_even_if_download_just_finished(self):
        self.assertLess(DOWNLOAD.index('ModelDownload.Download;'), DOWNLOAD.index('except'))
        stop = DOWNLOAD.index('if ModelDownload.AbortedByUser then')
        self.assertLess(DOWNLOAD.index('except'), stop)
        self.assertIn("Result := 'cancel'", DOWNLOAD[stop:DOWNLOAD.index('ModelDownload.Hide')])

    def test_stop_immediately_exits_both_loops(self):
        self.assertRegex(FETCH, r"Result := ModelDownloadFrom\(ModelSource\(Index\)\);\s*if Result = 'cancel' then Exit;")
        self.assertRegex(ENSURE, r"Outcome := ModelFetch;\s*if Outcome = 'cancel' then Exit;")
        self.assertLess(ENSURE.index('Result := False;'), ENSURE.index('Outcome := ModelFetch;'))
        self.assertNotIn('ModelBlock := CustomMessage', ENSURE[:ENSURE.index('Outcome := ModelFetch;')])

    def test_stop_cannot_start_voice_or_install(self):
        branch = NEXT[NEXT.index('if not EnsureModel then'):NEXT.index('then DownloadVoice;')]
        self.assertIn("if ModelBlock <> '' then begin", branch)
        self.assertRegex(branch, r'Result := False;\s*Exit;')

    def test_retry_is_bounded_and_may_be_declined(self):
        self.assertIn('for Round := 1 to 3 do', ENSURE)
        self.assertIn('MB_RETRYCANCEL) <> IDRETRY then Exit;', ENSURE)
        self.assertIn("Result := 'failed';", DOWNLOAD)


class SilentSetup(unittest.TestCase):
    def test_directory_gate_precedes_access_even_when_silent(self):
        gate = NEXT[NEXT.index('if CurPageID = wpReady'):NEXT.index('if not EnsureModel')]
        self.assertRegex(gate, r'wpReady then begin\s*Error := InstallLocationError\(WizardDirValue\);')
        self.assertRegex(gate, r'Result := False;\s*Exit;')
        self.assertNotIn('ModelReuse', gate)

    def test_model_and_location_dialogs_are_interactive_only(self):
        self.assertEqual(MODEL.count('MsgBox('), 1)
        self.assertRegex(ENSURE, r'not WizardSilent then\s*if MsgBox\(')
        ready = NEXT[:NEXT.index('then DownloadVoice;')]
        self.assertEqual(ready.count('MsgBox('), 2)
        self.assertEqual(ready.count('if not WizardSilent then MsgBox('), 2)
        self.assertIn('if not WizardSilent and VoiceOption', ready)

    def test_silent_setup_does_not_return_a_dialog_reason(self):
        self.assertIn("if WizardSilent then Result := '' else Result := Problem;", PREPARE)
        self.assertNotIn('MsgBox', PREPARE + FINAL)

    def test_late_silent_failure_stops_before_writes(self):
        self.assertIn('ModelStop := Problem;', PREPARE)
        gate = STEP[:STEP.index('if CurStep <> ssPostInstall')]
        self.assertIn('if CurStep = ssInstall then', gate)
        self.assertIn("if ModelStop <> '' then begin", gate)
        self.assertIn('Abort;', gate)


class ExistingCopy(unittest.TestCase):
    def test_read_failure_is_not_corruption(self):
        self.assertIn('msBlocked', CHECK[CHECK.index('except'):])
        self.assertIn('fmShareDenyWrite', CHECK)
        self.assertIn('if Status = msBlocked then Exit;', REUSE)
        self.assertIn("Result := 'blocked';", REUSE)

    def test_size_and_digest_on_the_same_file_handle(self):
        self.assertIn('Stream.Size <> {#ModelBytes}', CHECK)
        self.assertIn("Lowercase(GetSHA256OfStream(Stream)) = '{#ModelSha256}' then Result := msReady", CHECK)
        self.assertEqual(CHECK.count(':= msReady'), 1)

    def test_both_copies_are_checked_before_download(self):
        self.assertLess(REUSE.index('CheckModelFile(ModelTarget)'), REUSE.index('CheckModelFile(ModelProgramCopy)'))
        self.assertLess(ENSURE.index('ModelReuse'), ENSURE.index('ModelFetch'))
        self.assertIn("if Outcome = 'ready' then Exit;", ENSURE)

    def test_no_deletion_or_rename_of_existing_files(self):
        self.assertEqual(re.findall(r'\b(?:DeleteFile|RenameFile|RemoveDir)\(([^)]+)\)', MODEL), ['Stage', 'StageDir'])
        self.assertNotIn('ModelDiscard', MODEL)
        self.assertNotIn('DelTree', MODEL)
        self.assertIn('if not CreateDir(StageDir) then Exit;', STORE)

    def test_copy_failure_is_not_a_network_failure(self):
        self.assertRegex(REUSE, r'if StoreModel\(ModelProgramCopy\) then begin[^;]*;\s*Result := \'ready\';\s*end;\s*Exit;')
        self.assertLess(ENSURE.index("if Outcome = 'blocked' then Break;"), ENSURE.index('ModelFetch'))
        self.assertIn("then Result := 'blocked';", FETCH)
        self.assertIn("CustomMessage('ModelStorage')", ENSURE)

    def test_both_sources_use_the_same_staging_path(self):
        self.assertIn('StoreModel(ModelProgramCopy)', REUSE)
        self.assertIn("StoreModel(ExpandConstant('{tmp}\\{#ModelName}'))", FETCH)
        self.assertEqual(MODEL.count('FileCopy('), 1)
        self.assertIn('if not FileCopy(Source, Stage, True)', STORE)

    def test_verify_before_replace_and_again_after(self):
        commit = STORE.index('MoveFileExW(Stage, Target, 1)')
        self.assertLess(STORE.index('if CheckModelFile(Stage) <> msReady'), commit)
        self.assertGreater(STORE.index('Result := CheckModelFile(Target) = msReady;'), commit)
        self.assertIn('Folder := ExtractFileDir(Target);', STORE)
        self.assertIn('StageDir := AddBackslash(Folder)', STORE)
        self.assertIn('finally', STORE[commit:])


class CheckBeforeInstalling(unittest.TestCase):
    def test_no_stale_success_flag(self):
        self.assertNotIn('ModelReady', MODEL + INSTALLER)
        self.assertIn('Outcome := ModelReuse;', ENSURE)
        self.assertIn('Outcome := ModelReuse;', FINAL)

    def test_recheck_location_then_model_before_install(self):
        self.assertRegex(PREPARE, r"InstallLocationError\(ExpandConstant\('\{app\}'\)\);\s*if Problem = '' then\s*Problem := ModelInstallProblem;")
        self.assertLess(PREPARE.index('ModelInstallProblem;'), PREPARE.index('ModelStop := Problem;'))

    def test_late_damage_is_not_accepted_or_silently_redownloaded(self):
        self.assertIn("if Outcome <> 'ready' then Result := CustomMessage('ModelBroken')", FINAL)
        self.assertIn("CustomMessage('ModelStorage')", FINAL)
        self.assertNotIn('ModelFetch', FINAL)

    def test_offline_skips_both_model_gates(self):
        for gate in (ENSURE, FINAL):
            self.assertRegex(gate[:gate.index('ModelReuse')], r'#if ModelBundled\s+Exit;\s+#endif')

    def test_both_languages_cover_all_messages(self):
        asked = set(re.findall(r"CustomMessage\('(\w+)'\)", MODEL + INSTALLER))
        for name in sorted(asked):
            for language in ('en', 'zh'):
                self.assertRegex(INSTALLER, rf'(?m)^{language}\.{name}=\S.+$')


if __name__ == '__main__':
    unittest.main()
