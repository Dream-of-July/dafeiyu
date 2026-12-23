"""Exercise the Windows installer and version manager in disposable profiles."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

from windows import distribution, lifecycle, package


ROOT = Path(__file__).resolve().parents[2]


def fixture_package(source, output, version, *, broken_entry=False):
    with zipfile.ZipFile(source) as original:
        manifest = json.loads(original.read(package.MANIFEST))
        manifest['version'] = version
        with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            for name in manifest['files']:
                data = original.read(name)
                if broken_entry and name == 'scripts/ui_preview.py':
                    data = b"raise SystemExit(17)\n"
                manifest['files'][name] = package.record(data)
                archive.writestr(name, data)
            archive.writestr(package.MANIFEST, json.dumps(manifest))
    return package.digest_file(output)


class Package(unittest.TestCase):
    def test_build_extract_and_recheck(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            archive = folder / 'source.zip'
            expected = package.build(ROOT, '1.0.0', archive)
            extracted = folder / 'release'
            extracted.mkdir()
            result = package.extract(archive, expected.upper(), extracted)
            package.verify(extracted, result)
            (extracted / 'luo' / 'json.py').write_bytes(b'')
            with self.assertRaisesRegex(ValueError, 'Unexpected files'):
                package.verify(extracted, result)
            with self.assertRaisesRegex(ValueError, 'checksum'):
                package.extract(archive, '0' * 64, extracted)

    def test_windows_special_paths_are_rejected(self):
        for name in ('web/../escape.js', 'web/cat:stream', 'web/CON.txt', 'web/hello. ',
                     'web/a\\escape.js', 'web//empty', 'web/NUL', 'web/com¹.py'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                package.safe_name(name)

    def test_archive_rejects_link_even_with_a_matching_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            archive = folder / 'link.zip'
            payload = b'fixture'
            files = {name: package.record(payload) for name in package.REQUIRED}
            with zipfile.ZipFile(archive, 'x') as bundle:
                bundle.writestr(package.MANIFEST, json.dumps({'version': '1.0.0', 'files': files}))
                for name in files:
                    member = zipfile.ZipInfo(name)
                    if name == 'web/index.html':
                        member.create_system = 3
                        member.external_attr = (stat.S_IFLNK | 0o777) << 16
                    bundle.writestr(member, payload)
            output = folder / 'output'
            output.mkdir()
            with self.assertRaisesRegex(ValueError, 'archive member'):
                package.extract(archive, package.digest_file(archive), output)


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows DPAPI and file locking')
class NativeInstallation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        root = Path(folder.name)
        cls.bundle = root / 'installer files'
        distribution.build(ROOT, '1.0.0', cls.bundle)
        cls.initial = cls.bundle / 'release.zip'
        cls.checksum = package.digest_file(cls.initial)
        cls.bad = root / 'bad.zip'
        cls.bad_digest = fixture_package(cls.initial, cls.bad, '1.0.1', broken_entry=True)
        cls.upgrade_bundle = root / 'upgrade files'
        distribution.build(ROOT, '1.0.2', cls.upgrade_bundle)
        cls.next = cls.upgrade_bundle / 'release.zip'
        cls.next_digest = package.digest_file(cls.next)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'Dafeiyu test'

    def cli(self, *args, expected=0, stdin=None):
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'windows.lifecycle', '--root', str(self.root), *map(str, args)],
            cwd=ROOT, input=stdin, capture_output=True, encoding='utf-8', errors='replace', timeout=35,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def batch(self, file, *args):
        # cmd.exe needs the initial pair of quotes around the whole command.
        command = f'""{self.root / file}" {subprocess.list2cmdline(args)}"'
        result = subprocess.run(
            f'cmd.exe /d /s /c {command}', executable=str(Path(os.environ['SystemRoot']) / 'System32/cmd.exe'),
            cwd=ROOT, capture_output=True, encoding='utf-8', errors='replace', timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def state(self, active, previous=None):
        self.assertEqual(json.loads(self.cli('status').stdout), {'active': active, 'previous': previous})

    def shortcut(self, name):
        powershell = (Path(os.environ['SystemRoot']) /
                      'System32/WindowsPowerShell/v1.0/powershell.exe')
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             '$shell = New-Object -ComObject WScript.Shell; '
             'exit $shell.Run(([string][char]34 + $env:DAFEIYU_TEST_LINK + [string][char]34), 0, $true)'],
            env={**os.environ, 'DAFEIYU_TEST_LINK': str(self.root / name)},
            capture_output=True, encoding='utf-8', errors='replace', timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_user_install_upgrade_rollback_and_default_uninstall(self):
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.assertEqual(json.loads(self.batch('Manage-Dafeiyu.cmd', 'status'))['active'], '1.0.0')
        self.assertIn('http://127.0.0.1:', self.batch('Manage-Dafeiyu.cmd', 'smoke'))
        token = 'synthetic-qq-access-token'
        output = self.cli('credential-set', 'qq', '--stdin', stdin=token + '\n')
        self.assertNotIn(token, output.stdout + output.stderr)
        self.assertEqual(self.cli('credential-status', 'qq').stdout.strip(), 'configured')
        installation = lifecycle.Installation(self.root)
        self.assertEqual(installation.vault().get('qq'), token)
        (self.root / 'data' / 'kept.txt').write_bytes(b'keep me')

        self.cli('upgrade', self.bad, '--sha256', self.bad_digest, expected=1)
        self.assertFalse((self.root / 'releases' / '1.0.1').exists())
        self.state('1.0.0')
        with installation.running():
            self.cli('upgrade', self.next, '--sha256', self.next_digest, expected=1)
            self.cli('uninstall', expected=1)
        self.state('1.0.0')

        self.batch(self.upgrade_bundle / 'Upgrade-Dafeiyu.cmd', '--root', str(self.root))
        self.state('1.0.2', '1.0.0')
        self.cli('rollback')
        self.state('1.0.0', '1.0.2')
        self.cli('rollback')
        self.state('1.0.2', '1.0.0')
        (self.root / 'releases' / '1.0.2' / 'web' / 'index.html').write_text('tampered', encoding='ascii')
        self.cli('smoke')
        self.state('1.0.0')
        self.assertEqual(installation.vault().get('qq'), token)
        self.shortcut('Uninstall-Dafeiyu.lnk')
        self.assertFalse((self.root / 'bootstrap').exists())
        self.assertFalse((self.root / 'releases').exists())
        self.assertFalse((self.root / 'Dafeiyu.lnk').exists())
        self.assertFalse((self.root / 'Uninstall-Dafeiyu.lnk').exists())
        self.assertEqual((self.root / 'data' / 'kept.txt').read_bytes(), b'keep me')
        self.assertEqual(installation.vault().get('qq'), token)
        self.cli('install', self.initial, '--sha256', self.checksum)
        self.state('1.0.0')

    def test_dpapi_rejects_swapped_and_corrupt_values(self):
        vault = lifecycle.Installation(self.root, create=True).vault(create=True)
        token = 'synthetic-model-key'
        vault.set('qq', token)
        blob = (vault.folder / 'qq.dpapi').read_bytes()
        self.assertNotIn(token.encode('ascii'), blob)
        self.assertEqual(vault.get('qq'), token)
        (vault.folder / 'model.dpapi').write_bytes(blob)
        with self.assertRaises(OSError):
            vault.get('model')
        (vault.folder / 'qq.dpapi').write_bytes(b'invalid')
        with self.assertRaises(OSError):
            vault.get('qq')
        self.cli('credential-delete', 'qq')
        self.assertEqual(self.cli('credential-status', 'qq').stdout.strip(), 'missing')

    def test_retry_after_release_files_were_promoted(self):
        self.cli('install', self.initial, '--sha256', self.checksum)
        staged = self.root / 'releases' / '1.0.2'
        staged.mkdir()
        package.extract(self.next, self.next_digest, staged)
        self.state('1.0.0')
        self.cli('upgrade', self.next, '--sha256', self.next_digest)
        self.state('1.0.2', '1.0.0')

    def test_foreign_directory_keeps_its_contents(self):
        self.root.mkdir()
        file = self.root / 'existing.txt'
        file.write_bytes(b'foreign')
        self.cli('install', self.initial, '--sha256', self.checksum, expected=1)
        self.assertEqual(list(self.root.iterdir()), [file])
        self.assertEqual(file.read_bytes(), b'foreign')
