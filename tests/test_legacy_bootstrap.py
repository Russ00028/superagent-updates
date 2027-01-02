import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from unittest import mock

import legacy_bootstrap as lb


class LegacyBootstrapUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='legacy-bootstrap-test-')
        self.base = os.path.join(self.tmp, 'node')
        os.makedirs(self.base)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, rel, data):
        path = os.path.join(self.base, rel.replace('/', os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = 'wb' if isinstance(data, bytes) else 'w'
        with open(path, mode) as f:
            f.write(data)
        return path

    def _make_zip(self, entries):
        path = os.path.join(self.tmp, 'full.zip')
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)
        return path

    def test_full_entry_accepts_dict_and_string(self):
        url, sha, version = lb._full_entry({'version': '2.7.0', 'full': {'url': 'https://x/full.zip', 'sha256': 'ABC'}})
        self.assertEqual((url, sha, version), ('https://x/full.zip', 'ABC', '2.7.0'))
        url, sha, version = lb._full_entry({'version': '2.7.0', 'full': 'https://x/full.zip'})
        self.assertEqual((url, sha, version), ('https://x/full.zip', '', '2.7.0'))
        with self.assertRaises(RuntimeError):
            lb._full_entry({'version': '2.7.0'})

    def test_safe_extract_rejects_traversal(self):
        bad = os.path.join(self.tmp, 'bad.zip')
        with zipfile.ZipFile(bad, 'w') as zf:
            zf.writestr('../evil.txt', 'nope')
        with self.assertRaises(RuntimeError):
            lb._safe_extract(bad, os.path.join(self.tmp, 'out'))

    def test_reset_bootstrap_settings_only_clears_bootstrap_manifest(self):
        self._write('updater_settings.json', json.dumps({'manifest_url': 'https://master/api/master/legacy/bootstrap/abc/version.json', 'enabled': True}))
        lb._reset_bootstrap_settings(self.base)
        with open(os.path.join(self.base, 'updater_settings.json')) as f:
            self.assertEqual(json.load(f)['manifest_url'], '')
        self._write('updater_settings.json', json.dumps({'manifest_url': 'https://example.test/version.json', 'enabled': True}))
        lb._reset_bootstrap_settings(self.base)
        with open(os.path.join(self.base, 'updater_settings.json')) as f:
            self.assertEqual(json.load(f)['manifest_url'], 'https://example.test/version.json')

    def test_install_staging_preserves_protected_and_writes_full_version(self):
        self._write('node_config.json', 'old-node-config')
        self._write('updater_settings.json', json.dumps({'manifest_url': 'keep'}))
        self._write('bot_config.json', 'old-bot-config')
        self._write('users.json', 'old-users')
        self._write('version.json', json.dumps({'version': '2.5.1'}))
        staging = os.path.join(self.tmp, 'staging')
        os.makedirs(os.path.join(staging, 'flows'))
        for rel, data in {
            'SuperAgent.exe': b'new-exe',
            'Mpobot.py': 'new-code',
            'flows/qqdewa_server.py': 'new-flow',
            'node_config.json': 'new-node-config',
            'updater_settings.json': '{"manifest_url":"bootstrap"}',
            'bot_config.json': 'new-bot-config',
            'users.json': 'new-users',
            'version.json': '{"version":"2.7.0"}',
            'LegacyBootstrap.exe': b'new-helper',
            'logs/old.log': 'new-log',
        }.items():
            path = os.path.join(staging, rel.replace('/', os.sep))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            mode = 'wb' if isinstance(data, bytes) else 'w'
            with open(path, mode) as f:
                f.write(data)

        installed = lb._install_staging(self.base, staging, '2.7.0', released='2026-12-29', notes='notes')
        self.assertIn('Mpobot.py', installed)
        self.assertIn('flows/qqdewa_server.py', installed)
        self.assertNotIn('LegacyBootstrap.exe', installed)
        with open(os.path.join(self.base, 'SuperAgent.exe'), 'rb') as f:
            self.assertEqual(f.read(), b'new-exe')
        with open(os.path.join(self.base, 'node_config.json')) as f:
            self.assertEqual(f.read(), 'old-node-config')
        with open(os.path.join(self.base, 'bot_config.json')) as f:
            self.assertEqual(f.read(), 'old-bot-config')
        with open(os.path.join(self.base, 'users.json')) as f:
            self.assertEqual(f.read(), 'old-users')
        with open(os.path.join(self.base, 'updater_settings.json')) as f:
            self.assertEqual(json.load(f)['manifest_url'], 'keep')
        self.assertFalse(os.path.exists(os.path.join(self.base, 'logs', 'old.log')))
        with open(os.path.join(self.base, 'version.json')) as f:
            local = json.load(f)
        self.assertEqual(local['version'], '2.7.0')
        self.assertEqual(local['full_version'], '2.7.0')
        self.assertEqual(local['notes'], 'notes')

    def test_run_downloads_verifies_installs_and_starts_app(self):
        self._write('SuperAgent.exe', b'old-exe')
        self._write('node_config.json', 'should-not-overwrite')
        self._write('updater_settings.json', json.dumps({
            'manifest_url': 'http://192.168.1.10:9091/api/master/legacy/bootstrap/tok/version.json',
        }))
        full_zip = self._make_zip({
            'SuperAgent.exe': b'brand-new-exe',
            'Mpobot.py': 'brand-new-code',
            'node_config.json': 'should-not-overwrite',
            'updater_settings.json': '{"manifest_url":"should-not-overwrite"}',
            'version.json': '{"version":"should-not-overwrite"}',
        })
        with open(full_zip, 'rb') as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        manifest = {
            'version': '2.7.0',
            'released': '2026-12-29',
            'notes': 'release notes',
            'full': {'url': 'https://example.test/full.zip', 'sha256': sha.upper()},
        }
        started = []
        with mock.patch.object(lb, '_fetch_manifest', return_value=manifest), \
                mock.patch.object(lb, '_download_file', side_effect=lambda url, dest, base: shutil.copyfile(full_zip, dest)), \
                mock.patch.object(lb, '_wait_for_app_exit', return_value=True), \
                mock.patch.object(lb, '_start_app', side_effect=lambda base: started.append(base) or True), \
                mock.patch.object(lb, '_schedule_self_delete'):
            rc = lb.run(self.base)

        self.assertEqual(rc, 0)
        self.assertEqual(started, [self.base])
        with open(os.path.join(self.base, 'SuperAgent.exe'), 'rb') as f:
            self.assertEqual(f.read(), b'brand-new-exe')
        with open(os.path.join(self.base, 'node_config.json')) as f:
            self.assertEqual(f.read(), 'should-not-overwrite')
        with open(os.path.join(self.base, 'version.json')) as f:
            local = json.load(f)
        self.assertEqual(local['version'], '2.7.0')
        self.assertEqual(local['full_version'], '2.7.0')
        with open(os.path.join(self.base, 'updater_settings.json')) as f:
            self.assertEqual(json.load(f)['manifest_url'], '')
        with open(os.path.join(self.base, 'updates', 'legacy_bootstrap_status.json')) as f:
            status = json.load(f)
        self.assertEqual(status['state'], 'done')
        self.assertEqual(status['version'], '2.7.0')
        self.assertFalse(os.path.exists(os.path.join(self.base, 'updates', 'legacy-bootstrap', 'staging', 'LegacyBootstrap.exe')))

    def test_run_retries_after_checksum_failure(self):
        self._write('SuperAgent.exe', b'old-exe')
        full_zip = self._make_zip({'SuperAgent.exe': b'brand-new-exe', 'Mpobot.py': 'x'})
        manifest = {
            'version': '2.7.0',
            'full': {'url': 'https://example.test/full.zip', 'sha256': '0' * 64},
        }
        started = []
        with mock.patch.object(lb, '_fetch_manifest', return_value=manifest), \
                mock.patch.object(lb, '_download_file', side_effect=lambda url, dest, base: shutil.copyfile(full_zip, dest)), \
                mock.patch.object(lb, '_wait_for_app_exit', return_value=True), \
                mock.patch.object(lb, '_start_app', side_effect=lambda base: started.append(base) or True), \
                mock.patch.object(lb, '_schedule_self_delete'), \
                mock.patch.object(lb.time, 'sleep'):
            rc = lb.run(self.base)
        self.assertEqual(rc, 1)
        self.assertEqual(started, [self.base])
        with open(os.path.join(self.base, 'SuperAgent.exe'), 'rb') as f:
            self.assertEqual(f.read(), b'old-exe')
        with open(os.path.join(self.base, 'updates', 'legacy_bootstrap_status.json')) as f:
            status = json.load(f)
        self.assertEqual(status['state'], 'error')
        self.assertIn('Checksum mismatch', status['error'])


if __name__ == '__main__':
    unittest.main()
