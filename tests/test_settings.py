from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import requests

from server import admin_code
from settings import Store
from test_status import PrusaLinkFixture
from web import serve


class SettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        printer = ThreadingHTTPServer(('127.0.0.1', 0), PrusaLinkFixture)
        cls.addClassCleanup(printer.server_close)
        cls.addClassCleanup(printer.shutdown)
        Thread(target=printer.serve_forever, daemon=True).start()
        cls.base = f'http://127.0.0.1:{printer.server_port}'

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'settings.json'
        self.store = Store(self.path, {})
        server = serve(self.store, 'demo-unlock', port=0, host='127.0.0.1')
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}/api/'
        self.headers = {'X-Admin-Code': 'demo-unlock'}
        self.fields = {'CAMERA_URL': 'rtsp://camera:p%40ss@camera.local/live?token=hidden',
                       'PRUSALINK_URL': self.base, 'AUTH': 'key', 'PRUSALINK_API_KEY': 'test-key'}

    def post(self, fields, endpoint='settings'):
        return requests.post(self.url + endpoint, headers=self.headers, json=fields, timeout=5)

    def test_ip_fields_build_prusalink_and_buddy_camera_endpoints(self):
        fields = {'PRINTER_IP': '192.168.1.52', 'CAMERA_IP': '192.168.1.53', 'PRUSALINK_API_KEY': 'test-key'}
        response = self.post(fields)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.store.current.printer, 'http://192.168.1.52')
        self.assertEqual(self.store.current.camera, 'rtsp://192.168.1.53/live')

        restored = Store(self.path, {}).view()
        self.assertEqual(restored['PRINTER_IP'], '192.168.1.52')
        self.assertEqual(restored['CAMERA_IP'], '192.168.1.53')
        self.assertNotIn('PRUSALINK_URL', restored)
        self.assertNotIn('CAMERA_URL', restored)
        self.assertEqual(self.post({'PRINTER_IP': '192.168.1.54'}).status_code, 400)
        self.assertEqual(self.post({'PRINTER_IP': '192.168.1.54', 'PRUSALINK_API_KEY': 'new'}).status_code, 200)
        self.assertEqual(self.store.current.printer, 'http://192.168.1.54')

    def test_ip_validation_rejects_urls_ports_hostnames_and_bad_octets(self):
        self.store.save(self.fields)
        for field in ['PRINTER_IP', 'CAMERA_IP']:
            for value in ('http://192.168.1.7', 'rtsp://192.168.1.7/live', '192.168.1.7:80', 'printer.local',
                          '192.168.1.345', '1.2.3', '0.0.0.0', '239.0.0.1', '::1'):
                with self.subTest(field=field, value=value):
                    result = self.post({field: value, 'PRUSALINK_API_KEY': 'test-key'})
                    self.assertEqual(result.status_code, 400)
                    self.assertIn('IPv4', result.json()['error'])

    def test_same_ip_preserves_saved_paths_ports_and_credentials(self):
        camera = 'rtsps://viewer:' + 'sample@192.168.1.40:8554/cam?token=private'
        self.store.save(dict(self.fields, CAMERA_URL=camera))
        fields = {'PRINTER_IP': '127.0.0.1', 'CAMERA_IP': '192.168.1.40'}
        self.assertEqual(self.post(fields, 'test').status_code, 200)
        result = self.post(fields)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.store.current.camera, camera)
        self.assertEqual(self.store.current.printer, self.base)
        for hidden in ('private', 'sample', 'viewer', '/cam', ':8554', 'http:'):
            self.assertNotIn(hidden, result.text)

        self.assertEqual(self.post({'CAMERA_IP': '192.168.1.41'}).status_code, 200)
        self.assertEqual(self.store.current.camera, 'rtsp://192.168.1.41/live')

    def test_saved_hostnames_survive_blank_ip_fields(self):
        self.store.save(dict(self.fields, PRUSALINK_URL='https://printer.local'))
        self.assertEqual(self.store.view()['PRINTER_IP'], '')
        self.assertEqual(self.store.view()['CAMERA_IP'], '')
        result = self.post({'PRINTER_IP': '', 'CAMERA_IP': '', 'FPS': '12'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.store.current.printer, 'https://printer.local')
        self.assertEqual(self.store.current.camera, self.fields['CAMERA_URL'])

    def test_unconfigured_and_protected(self):
        status = requests.get(self.url + 'status').json()
        self.assertFalse(status['configured'])
        self.assertTrue(status['adminRequired'])
        self.assertEqual(requests.get(self.url + 'settings').status_code, 401)
        for endpoint in ('settings', 'test'):
            response = requests.post(self.url + endpoint, headers={'X-Admin-Code': 'wrong'}, json=self.fields)
            self.assertEqual(response.status_code, 401)
        self.assertIsNone(self.store.current)
        self.assertFalse(self.path.exists())

    def test_admin_authentication_requires_explicit_opt_out(self):
        for value in ('', '0', 'false'):
            env = {'DISABLE_ADMIN_PASSWORD': value, 'ADMIN_PASSWORD': ''}
            self.assertTrue(admin_code(env))
            self.assertEqual(admin_code(dict(env, ADMIN_PASSWORD='example')), 'example')
        for value in ('1', 'true'):
            self.assertIsNone(admin_code({'DISABLE_ADMIN_PASSWORD': value}))
            with self.assertRaisesRegex(ValueError, 'ADMIN_PASSWORD'):
                admin_code({'DISABLE_ADMIN_PASSWORD': value, 'ADMIN_PASSWORD': 'fixed'})
        with self.assertRaisesRegex(ValueError, 'DISABLE_ADMIN_PASSWORD'):
            admin_code({'DISABLE_ADMIN_PASSWORD': 'typo'})

    def test_open_settings_preserve_redaction_and_docker_locks(self):
        store = Store(self.path, {'FPS': '12'})
        server = serve(store, None, port=0, host='127.0.0.1')
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/api/'

        self.assertFalse(requests.get(url + 'status').json()['adminRequired'])
        self.assertEqual(requests.post(url + 'test', json=self.fields).json()['state'], 'READY')
        self.assertEqual(requests.post(url + 'settings', json=self.fields).status_code, 200)
        read = requests.get(url + 'settings')
        self.assertEqual(read.status_code, 200)
        self.assertNotIn('test-key', read.text)
        self.assertNotIn('token=hidden', read.text)
        for change in ({'FPS': '20'}, {'DISABLE_ADMIN_PASSWORD': '1'}, {'ADMIN_PASSWORD': 'fixed'}):
            self.assertEqual(requests.post(url + 'settings', json=change).status_code, 400)
        self.assertEqual(store.current.fps, 12)
        self.assertNotIn('DISABLE_ADMIN_PASSWORD', self.path.read_text())

    def test_persistence_and_secret_redaction(self):
        saved = self.post(dict(self.fields, VIDEO_PROFILE='pi'))
        self.assertEqual(saved.status_code, 200, saved.text)
        read = requests.get(self.url + 'settings', headers=self.headers)
        self.assertEqual(read.status_code, 200)
        self.assertTrue(read.json()['hasCamera'])
        self.assertTrue(read.json()['hasCredential'])
        for secret in ('test-key', 'demo-unlock', 'p%40ss', 'hidden', 'rtsp://'):
            self.assertNotIn(secret, saved.text + read.text)

        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        loaded = Store(self.path, {'PRUSALINK_URL': '', 'SERVER_IP': '192.168.1.99'})
        self.assertEqual(loaded.current.camera, self.fields['CAMERA_URL'])
        self.assertEqual(loaded.current.key, 'test-key')
        self.assertEqual(loaded.current.host, '192.168.1.99')
        self.assertEqual(loaded.current.profile, 'pi')
        self.assertEqual(loaded.current.printer, self.base)

    def test_preserve_credentials_only_for_same_endpoint_and_method(self):
        self.store.save(self.fields)
        self.store.save({'CAMERA_URL': '', 'PRUSALINK_API_KEY': '', 'FPS': '12'})
        self.assertEqual(self.store.current.fps, 12)
        self.assertEqual(self.store.current.key, 'test-key')
        before = self.path.read_bytes()
        for fields in ({'PRUSALINK_URL': 'http://other'}, {'AUTH': 'digest'}, {'FPS': '0'},
                       {'CAMERA_URL': 'bad'}, {'SERVER_IP': '0.0.0.0'}, {'WIDTH': []}):
            with self.subTest(fields=fields):
                response = self.post(fields)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.path.read_bytes(), before)

        result = self.post({'AUTH': 'digest', 'PRUSALINK_PASSWORD': 'example-password', 'PRUSALINK_USER': 'maker'})
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('example-password', result.text)
        self.assertEqual(self.store.current.key, '')
        self.assertEqual(self.store.current.password, 'example-password')
        self.assertEqual(self.post({'PRUSALINK_USER': 'new-user'}).status_code, 400)

    def test_test_printer_before_camera_setup_and_without_saving(self):
        fields = dict(self.fields, CAMERA_URL='')
        self.assertEqual(self.post(fields, 'test').status_code, 200)
        rejected = self.post(dict(fields, PRUSALINK_API_KEY='invalid-secret'), 'test')
        self.assertEqual(rejected.status_code, 400)
        self.assertNotIn('invalid-secret', rejected.text)
        self.assertEqual(self.post({'PRUSALINK_URL': self.base + '/redirect'}, 'test').status_code, 400)
        self.assertIsNone(self.store.current)
        self.assertFalse(self.path.exists())

    def test_failed_write_leaves_current_untouched(self):
        self.store.save(self.fields)
        previous = self.store.current
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(self.post({'FPS': '9'}).status_code, 500)
        self.assertEqual(self.store.current, previous)

    def test_environment_bootstrap_preserves_original_credentials(self):
        store = Store(self.path, {**self.fields, 'INDX_METRICS': '1', 'SERVER_IP': '127.0.0.1'})
        self.assertEqual(store.current.key, 'test-key')
        self.assertFalse(self.path.exists())
        store.save({'VIDEO_PROFILE': 'pi'})
        self.assertEqual(store.current.fps, 10)
        self.assertEqual(store.current.camera, self.fields['CAMERA_URL'])
        for value in ('INDX_METRICS', 'test-key', 'token=hidden'):
            self.assertNotIn(value, self.path.read_text())

    def test_environment_wins_with_saved_settings_and_is_reversible(self):
        self.store.save(dict(self.fields, FPS='13', WIDTH='800'))
        env = {'PRINTER_IP': '192.168.1.23', 'CAMERA_IP': '192.168.1.24',
               'PRUSALINK_USER': 'local', 'PRUSALINK_PASSWORD': 'docker-login',
               'VIDEO_PROFILE': 'pi', 'FPS': '9', 'HEIGHT': '480', 'WIDTH': ''}
        store = Store(self.path, env)
        self.assertEqual(store.current.printer, 'http://192.168.1.23')
        self.assertEqual(store.current.camera, 'rtsp://192.168.1.24/live')
        self.assertEqual(store.current.key, '')
        self.assertEqual(store.current.password, 'docker-login')
        self.assertEqual(store.view()['AUTH'], 'digest')
        self.assertEqual(store.current.user, 'local')
        self.assertEqual((store.current.profile, store.current.fps, store.current.height, store.current.width),
                         ('pi', 9, 480, 800))
        self.assertTrue({'PRINTER_IP', 'CAMERA_IP', 'VIDEO_PROFILE', 'FPS', 'HEIGHT', 'AUTH',
                         'PRUSALINK_PASSWORD', 'PRUSALINK_USER'} <= set(store.view()['managed']))
        self.assertNotIn('WIDTH', store.view()['managed'])

        store.save({'WIDTH': '768'})
        self.assertEqual(Store(self.path, env).current.width, 768)
        self.assertNotIn('docker-login', self.path.read_text())
        self.assertNotIn('docker-login', str(store.view()))

        restored = Store(self.path, {}).current
        self.assertEqual(restored.printer, self.base)
        self.assertEqual(restored.camera, self.fields['CAMERA_URL'])
        self.assertEqual(restored.key, 'test-key')
        self.assertEqual((restored.width, restored.fps, restored.profile), (768, 13, 'standard'))

    def test_managed_fields_block_edits_including_alternate_names(self):
        store = Store(self.path, {**self.fields, 'VIDEO_PROFILE': 'standard', 'FPS': '10'})
        for change in ({'PRINTER_IP': '127.0.0.2'}, {'PRUSALINK_URL': 'http://other'},
                       {'CAMERA_IP': '127.0.0.3'}, {'CAMERA_URL': 'rtsp://other/live'},
                       {'PRUSALINK_API_KEY': 'replacement'}, {'AUTH': 'digest'},
                       {'PRUSALINK_PASSWORD': 'other'}, {'VIDEO_PROFILE': 'pi'}, {'FPS': '15'}):
            with self.subTest(change=change):
                for method in (store.save, store.test):
                    with self.assertRaisesRegex(ValueError, 'Docker'):
                        method(change)
        self.assertFalse(self.path.exists())
        self.assertEqual(store.test({}), 'READY')

    def test_credentials_cannot_follow_printer_override(self):
        self.store.save(self.fields)
        override = {'PRINTER_IP': '192.168.1.52'}
        store = Store(self.path, override)
        self.assertIsNone(store.current)
        self.assertFalse(store.view()['hasCredential'])
        with self.assertRaises(ValueError):
            store.test({})

        store.save({'PRUSALINK_API_KEY': 'new-printer-key'})
        self.assertEqual(Store(self.path, override).current.key, 'new-printer-key')
        restored = Store(self.path, {}).current
        self.assertIsNotNone(restored)
        self.assertEqual(restored.printer, self.base)
        self.assertEqual(restored.key, 'test-key')
        self.assertIsNone(Store(self.path, {'PRINTER_IP': '192.168.1.53'}).current)

    def test_browser_digest_login_stays_with_overridden_printer(self):
        self.store.save(self.fields)
        env = {'PRINTER_IP': '192.168.1.50'}
        store = Store(self.path, env)
        store.save({'AUTH': 'digest', 'PRUSALINK_USER': 'alternate', 'PRUSALINK_PASSWORD': 'second-login'})
        current = Store(self.path, env).current
        self.assertEqual(current.user, 'alternate')
        self.assertEqual(current.password, 'second-login')
        self.assertEqual(Store(self.path, {}).current.key, 'test-key')
        self.assertEqual(Store(self.path, {}).current.user, 'maker')
        self.assertIsNone(Store(self.path, env | {'PRUSALINK_USER': 'third'}).current)
        self.assertNotIn('192.168.1.50', self.path.read_text())

    def test_browser_login_stays_with_overridden_username(self):
        self.store.save(self.fields)
        env = {'PRUSALINK_USER': 'alternate'}
        store = Store(self.path, env)
        store.save({'AUTH': 'digest', 'PRUSALINK_PASSWORD': 'second-login'})
        self.assertEqual(Store(self.path, env).current.password, 'second-login')
        self.assertEqual(Store(self.path, {}).current.key, 'test-key')
        self.assertNotIn('alternate', self.path.read_text())

    def test_partial_camera_override_is_never_written_to_the_volume(self):
        env = {'CAMERA_URL': 'rtsp://host/live?token=private', 'VIDEO_PROFILE': '', 'FPS': ''}
        store = Store(self.path, env)
        self.assertEqual(store.view()['managed'], ['CAMERA_IP'])
        self.assertIsNone(store.current)
        store.save({'PRINTER_IP': '192.168.1.30', 'PRUSALINK_API_KEY': 'browser-key', 'FPS': '12'})

        self.assertNotIn('private', self.path.read_text())
        self.assertNotIn('private', str(store.view()))
        self.assertEqual(Store(self.path, env).current.fps, 12)
        self.assertFalse(Store(self.path, {}).view()['hasCamera'])

    def test_reject_conflicting_or_invalid_environment_even_before_setup(self):
        for env in ({'PRINTER_IP': '192.168.1.1', 'PRUSALINK_URL': self.base},
                    {'CAMERA_IP': '192.168.1.2', 'CAMERA_URL': 'rtsp://other/live'},
                    {'PRUSALINK_API_KEY': 'sample', 'PRUSALINK_PASSWORD': 'other'},
                    {'CAMERA_IP': 'not-ip'}, {'FPS': '0'}, {'WIDTH': '641'},
                    {'VIDEO_PROFILE': 'invalid'}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                Store(self.path, env)
