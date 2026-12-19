"""Exercise the ordinary source list without needing installer inputs or Inno Setup."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import nohome, paths
from tools import build_ordinary as build


class OrdinaryStartup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = json.loads((build.TOOLS / 'ordinary_files.json').read_text(encoding='utf-8'))['source']

    def test_every_top_level_module_except_home_is_accounted_for(self):
        # Require an explicit decision on new modules, including lazy imports. Never auto-include them.
        expected = {f'memorynet/{p.name}' for p in (build.SOURCE / 'memorynet').glob('*.py')
                    if p.stem not in nohome.PARTS}
        self.assertEqual(expected, {p for p in self.source if p.startswith('memorynet/')
                                    and p.count('/') == 1 and p.endswith('.py')})
        self.assertEqual(len(self.source), len(set(self.source)))
        self.assertFalse(any(p.startswith('memorynet/webui/yard/') for p in self.source))

    def test_only_staged_sources_can_supply_startup_imports(self):
        # -I -S ignores PYTHONPATH and site packages. The source test supplies the shared dependencies only;
        # the real build must pass with its own python.exe, ._pth and runtime instead.
        with tempfile.TemporaryDirectory() as home:
            output = Path(home) / '普通版 导入'
            build.stage_sources(self.source, output, '0.0.0')
            env = dict(os.environ, LOCALAPPDATA=home, APPDATA=home, USERPROFILE=home, HOME=home,
                       MEMORYNET_RUNTIME=str(output / 'runtime'), PYTHONPATH=str(build.SOURCE))
            setup = 'import sys, os\nsys.path[:0] = [os.getcwd(), sys.argv[1]]\n'
            result = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c', setup + build.STARTUP_IMPORTS,
                                     str(paths.runtime_dir() / 'vendor')], cwd=output, env=env, timeout=60,
                                    capture_output=True, encoding='utf-8', errors='replace')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('startup-ok', result.stdout.splitlines())

    def test_failed_import_stops_both_editions_before_receipt_or_compilation(self):
        with tempfile.TemporaryDirectory() as home:
            for edition in build.EDITIONS:
                args = SimpleNamespace(output=Path(home), edition=edition)
                failure = subprocess.CompletedProcess([], 1, '', 'missing module')
                with (self.subTest(edition=edition), patch.object(build, 'stage'),
                      patch.object(build, 'receipt') as receipt, patch.object(subprocess, 'run', return_value=failure) as run):
                    with self.assertRaisesRegex(ValueError, 'missing module'):
                        build.compile_setup(args)
                    receipt.assert_not_called()
                    run.assert_called_once()
                    output = (args.output / '安装目录 Leswi').resolve()
                    self.assertEqual(run.call_args.kwargs['cwd'], output)
                    self.assertEqual(Path(run.call_args.args[0][0]), output / 'python/python.exe')
                    self.assertNotIn('PYTHONPATH', run.call_args.kwargs['env'])
