import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from unittest import mock

import MasterDashboard as md


class LegacyBootstrapCreationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='master-bootstrap-test-')
        self.helper = os.path.join(self.tmp, 'LegacyBootstrap.exe')
        with open(self.helper, 'wb') as f:
            f.write(b'MZ-fake-legacy-helper')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _create(self):
        with mock.patch.object(md, '_legacy_helper_path', return_value=self.helper), \
                mock.patch.object(md, '_master_public_base', return_value='http://192.168.10.5:9091'):
            return md._create_legacy_bootstrap('node-1', '2.5.1', 'https://example.test/version.json')

    def test_manifest_and_zips_are_well_formed(self):
        info = self._create()
        manifest = info['manifest']
        self.assertEqual(manifest['version'], '2.5.1')
        self.assertTrue(manifest['full_required'])
        token = info['key']
        self.assertIn('/api/master/legacy/bootstrap/' + token + '/version.json', info['manifest_url'])
        self.assertEqual(manifest['code']['url'], 'http://192.168.10.5:9091/api/master/legacy/bootstrap/' + token + '/code.zip')
        self.assertEqual(manifest['full']['url'], 'http://192.168.10.5:9091/api/master/legacy/bootstrap/' + token + '/full.zip')
        self.assertEqual(manifest['code']['size'], len(info['code_zip']))
        self.assertEqual(manifest['full']['size'], len(info['full_zip']))
        self.assertEqual(manifest['code']['sha256'], md.hashlib.sha256(info['code_zip']).hexdigest())

        with zipfile.ZipFile(io.BytesIO(info['code_zip'])) as code_zip:
            names = set(code_zip.namelist())
            self.assertEqual(names, {'LegacyBootstrap.exe', 'legacy_bootstrap_token.txt'})
            self.assertTrue(code_zip.read('legacy_bootstrap_token.txt'))
        with zipfile.ZipFile(io.BytesIO(info['full_zip'])) as full_zip:
            self.assertEqual(full_zip.namelist(), ['LegacyBootstrap.exe'])
            self.assertEqual(full_zip.read('LegacyBootstrap.exe'), b'MZ-fake-legacy-helper')

    def test_token_is_unique_per_node_start(self):
        first = self._create()
        second = self._create()
        self.assertNotEqual(first['key'], second['key'])
        self.assertNotEqual(first['code_zip'], second['code_zip'])

    def test_endpoints_serve_manifest_and_zips_without_login(self):
        info = self._create()
        client = md.app.test_client()
        token = info['key']

        resp = client.get('/api/master/legacy/bootstrap/' + token + '/version.json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['version'], '2.5.1')
        self.assertEqual(resp.headers.get('Cache-Control'), 'no-store')

        resp = client.get('/api/master/legacy/bootstrap/' + token + '/code.zip')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, 'application/zip')
        self.assertEqual(resp.data, info['code_zip'])
        self.assertEqual(resp.headers.get('Content-Length'), str(len(info['code_zip'])))

        resp = client.get('/api/master/legacy/bootstrap/' + token + '/full.zip')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, info['full_zip'])

        self.assertEqual(client.get('/api/master/legacy/bootstrap/nope/version.json').status_code, 404)
        self.assertEqual(client.get('/api/master/legacy/bootstrap/' + token + '/other.zip').status_code, 404)

    def test_expired_token_is_rejected(self):
        info = self._create()
        with md._LEGACY_BOOTSTRAP_LOCK:
            info2 = md._LEGACY_BOOTSTRAPS[info['key']]
            info2['created'] -= md._LEGACY_BOOTSTRAP_TTL + 5
        client = md.app.test_client()
        self.assertEqual(client.get('/api/master/legacy/bootstrap/' + info['key'] + '/version.json').status_code, 404)


class LegacyBootstrapStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='master-bootstrap-start-')
        self.helper = os.path.join(self.tmp, 'LegacyBootstrap.exe')
        with open(self.helper, 'wb') as f:
            f.write(b'MZ-fake-legacy-helper')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_start(self, fake_http):
        node = {'node_id': 'node-legacy', 'url': 'http://192.168.10.50:9090'}
        status = {'local': {'version': '2.5.1'}, 'settings': {'manifest_url': 'https://example.test/version.json'}}
        result = {'update_available': True, 'local_version': '2.5.1', 'remote_version': '2.6.9'}
        with mock.patch.object(md, '_legacy_helper_path', return_value=self.helper), \
                mock.patch.object(md, '_master_public_base', return_value='http://192.168.10.5:9091'), \
                mock.patch.object(md, '_http_json', side_effect=fake_http):
            return md._start_legacy_bootstrap(node, 'http://192.168.10.50:9090', 'sync-token', status, result)

    def test_success_installs_helper_then_triggers_full_and_restores_settings(self):
        calls = []

        def fake_http(url, method='GET', data=None, token='', timeout=4.0):
            calls.append((url, method, data, token, timeout))
            if url.endswith('/api/update/settings'):
                return {'success': True}
            if url.endswith('/api/update/apply'):
                if data.get('kind') == 'code':
                    return {'success': True, 'applied': ['LegacyBootstrap.exe', 'legacy_bootstrap_token.txt']}
                return {'success': True, 'message': 'Full update triggered'}
            raise AssertionError(url)

        out = self._run_start(fake_http)
        self.assertTrue(out['success'])
        self.assertTrue(out['restarting'])
        self.assertTrue(out['legacy_bootstrap'])
        self.assertEqual(out['job']['state'], 'restarting')
        self.assertEqual(out['job']['effective_kind'], 'full')

        self.assertEqual(calls[0][0], 'http://192.168.10.50:9090/api/update/settings')
        self.assertIn('/api/master/legacy/bootstrap/', calls[0][2]['manifest_url'])
        self.assertEqual(calls[1][2], {'kind': 'code', 'force': True})
        self.assertEqual(calls[1][3], 'sync-token')
        self.assertEqual(calls[2][2], {'kind': 'full'})
        self.assertEqual(calls[3][2], {'manifest_url': 'https://example.test/version.json'})
        self.assertEqual(calls[3][0], 'http://192.168.10.50:9090/api/update/settings')
        self.assertEqual(calls[3][3], 'sync-token')
        self.assertEqual(calls[3][4], 2.0)

    def test_helper_install_failure_restores_settings_and_returns_error(self):
        calls = []

        def fake_http(url, method='GET', data=None, token='', timeout=4.0):
            calls.append((url, data))
            if url.endswith('/api/update/settings'):
                return {'success': True}
            if url.endswith('/api/update/apply'):
                return {'success': False, 'error': 'code apply failed'}
            raise AssertionError(url)

        out = self._run_start(fake_http)
        self.assertFalse(out['success'])
        self.assertTrue(out['legacy_bootstrap'])
        self.assertIn('Legacy bootstrap failed', out['error'])
        self.assertTrue(out['settings_restored'])
        self.assertEqual(calls[-1][1], {'manifest_url': 'https://example.test/version.json'})

    def test_full_apply_connection_drop_is_treated_as_restarting(self):
        calls = []

        def fake_http(url, method='GET', data=None, token='', timeout=4.0):
            calls.append((url, data))
            if url.endswith('/api/update/settings'):
                return {'success': True}
            if url.endswith('/api/update/apply'):
                if data.get('kind') == 'code':
                    return {'success': True, 'applied': ['LegacyBootstrap.exe']}
                raise TimeoutError('timed out waiting for Node')
            raise AssertionError(url)

        out = self._run_start(fake_http)
        self.assertTrue(out['success'])
        self.assertTrue(out['restarting'])
        self.assertEqual(calls[-1][1], {'manifest_url': 'https://example.test/version.json'})

    def test_full_apply_rejected_restores_settings(self):
        calls = []

        def fake_http(url, method='GET', data=None, token='', timeout=4.0):
            calls.append((url, data))
            if url.endswith('/api/update/settings'):
                return {'success': True}
            if url.endswith('/api/update/apply'):
                if data.get('kind') == 'code':
                    return {'success': True, 'applied': ['LegacyBootstrap.exe']}
                return {'success': False, 'error': 'disk full'}
            raise AssertionError(url)

        out = self._run_start(fake_http)
        self.assertFalse(out['success'])
        self.assertIn('disk full', out['error'])
        self.assertEqual(calls[-1][1], {'manifest_url': 'https://example.test/version.json'})


class EffectiveLegacyKindTests(unittest.TestCase):
    def test_manifest_full_required_selects_full(self):
        result = {
            'full_pending': False,
            'full_required': False,
            'recommended_kind': 'code',
            'manifest': {'full_required': True},
        }
        self.assertEqual(md._effective_legacy_kind(result), 'full')

    def test_top_level_full_required_selects_full(self):
        result = {'full_required': True, 'recommended_kind': 'code'}
        self.assertEqual(md._effective_legacy_kind(result), 'full')

    def test_recommended_kind_is_used_when_not_full_required(self):
        result = {'full_pending': False, 'full_required': False,
                  'recommended_kind': 'code', 'manifest': {}}
        self.assertEqual(md._effective_legacy_kind(result), 'code')


if __name__ == '__main__':
    unittest.main()
