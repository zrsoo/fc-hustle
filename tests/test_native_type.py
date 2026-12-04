"""native_type.ps1: a P/Invoke helper type is compiled once into a cache and loaded from it
afterwards (2026-12-04: Add-Type compiles into %TEMP% failed intermittently under the bot's
service, loading a compiled DLL did not). Windows only; runs PowerShell with an isolated cache."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT/'fc_access'/'production_v1'/'native_type.ps1'


def run(cache, name, body):
    script = ". '%s'\nImport-FCNativeType -Name '%s' -Source @'\npublic static class %s { public static int X(){return %d;} }\n'@\n[%s]::X()\n" % (
        HELPER, name, name, body, name)
    env = dict(os.environ, LOCALAPPDATA=cache)
    with tempfile.NamedTemporaryFile('w', suffix='.ps1', delete=False, encoding='utf-8') as f: f.write(script)
    try:
        # The bot's service conditions: no console input, no window.
        done = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', f.name],
                              capture_output=True, text=True, timeout=120, env=env, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    finally: os.unlink(f.name)
    return done


@unittest.skipUnless(sys.platform == 'win32', 'PowerShell helper')
class NativeType(unittest.TestCase):
    def test_compiled_once_then_loaded_from_the_cache(self):
        with tempfile.TemporaryDirectory() as cache:
            first = run(cache, 'FCTypeProbeA', 7)
            self.assertEqual(first.stdout.strip().splitlines()[-1], '7', first.stderr)
            files = sorted(p.name for p in (Path(cache)/'fc-hustle'/'native').iterdir())
            self.assertEqual(len(files), 1, files)
            self.assertTrue(files[0].startswith('FCTypeProbeA-') and files[0].endswith('.dll'))
            second = run(cache, 'FCTypeProbeA', 7)
            self.assertEqual(second.stdout.strip().splitlines()[-1], '7', second.stderr)
            self.assertEqual(sorted(p.name for p in (Path(cache)/'fc-hustle'/'native').iterdir()), files, 'loaded, not compiled again')

    def test_a_changed_source_gets_its_own_cache_entry(self):
        with tempfile.TemporaryDirectory() as cache:
            self.assertEqual(run(cache, 'FCTypeProbeB', 1).stdout.strip().splitlines()[-1], '1')
            self.assertEqual(run(cache, 'FCTypeProbeB', 2).stdout.strip().splitlines()[-1], '2', 'the new source, not the cached one')
            self.assertEqual(len(list((Path(cache)/'fc-hustle'/'native').iterdir())), 2)


if __name__ == '__main__': unittest.main(verbosity=2)
