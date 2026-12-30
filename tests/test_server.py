from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from server import Child, Settings, Store, backoff, encoder, media_config, supervise


ENV = {
    'CAMERA_URL': 'rtsp://viewer:p%40ss@camera:554/live?quality=1&foo=$x',
    'PRUSALINK_URL': 'http://printer',
    'PRUSALINK_API_KEY': 'example-key',
}


class ServerTest(unittest.TestCase):
    def test_video_edits_preserve_readings_but_new_printer_clears_them(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root / 'settings.json', {})
            store.save(ENV)
            stop = Event()
            readings = []

            def first_reading(printer, samples, _stop):
                if not readings:
                    samples.put((time.monotonic(), {'printer': {'state': 'PRINTING'}}))

            def next_frame(_timeout):
                readings.append((root / 'status.txt').read_text())
                if len(readings) == 1:
                    store.save({'VIDEO_PROFILE': 'pi'})
                elif len(readings) == 2:
                    store.save({'PRUSALINK_URL': 'http://second', 'PRUSALINK_API_KEY': 'other'})
                else:
                    stop.set()

            # Drive one supervisor iteration per edit, with no external media processes.
            with (patch.object(Child, 'tick', return_value=None), patch.object(stop, 'wait', next_frame),
                  patch('server.poll', first_reading), patch.object(Thread, 'start', Thread.run)):
                supervise(store, root, stop)

            self.assertEqual(readings, ['PRINTING', 'PRINTING', 'Printer status unavailable'])

    def test_standard_video_is_unchanged_without_a_profile(self):
        for extra in ({}, {'VIDEO_PROFILE': ''}, {'VIDEO_PROFILE': 'standard'}):
            with self.subTest(extra=extra):
                settings = Settings.from_env(ENV | extra)
                args = encoder(settings, Path('/tmp/status.txt'))

                self.assertEqual((settings.width, settings.height, settings.fps), (1280, 720, 15))
                self.assertEqual(args[args.index('-preset') + 1], 'veryfast')

    def test_pi_preset_and_keyframes_with_empty_compose_overrides(self):
        settings = Settings.from_env(dict(ENV, VIDEO_PROFILE='pi', WIDTH='', HEIGHT='', FPS=''))
        args = encoder(settings, Path('/dev/shm/status.txt'))

        self.assertEqual((settings.width, settings.height, settings.fps), (960, 540, 10))
        self.assertEqual(args[args.index('-preset') + 1], 'ultrafast')
        self.assertEqual(args[args.index('-g') + 1], '10')

    def test_pi_overrides_only_explicit_dimensions_and_frame_rate(self):
        settings = Settings.from_env(dict(ENV, VIDEO_PROFILE='pi', WIDTH='640', FPS='8'))
        args = encoder(settings, Path('/dev/shm/status.txt'))

        self.assertEqual((settings.width, settings.height, settings.fps), (640, 540, 8))
        self.assertEqual(args[args.index('-g') + 1], '8')
        self.assertEqual(args[args.index('-preset') + 1], 'ultrafast')

    def test_camera_is_one_argument_and_status_is_literal(self):
        settings = Settings.from_env(ENV)
        args = encoder(settings, Path('/tmp/status.txt'))

        self.assertEqual(args[args.index('-i') + 1], ENV['CAMERA_URL'])
        self.assertNotIn('example-key', ' '.join(args))
        self.assertNotIn('p%40ss', repr(settings))
        filters = args[args.index('-vf') + 1]
        self.assertIn('textfile=/tmp/status.txt', filters)
        self.assertIn('expansion=none', filters)
        self.assertIn('reload=1', filters)
        self.assertEqual(args[-1], 'rtsp://127.0.0.1:8554/printer')

    def test_custom_dimensions_and_keyframe_interval(self):
        settings = Settings.from_env(dict(ENV, WIDTH='960', HEIGHT='540', FPS='12'))
        args = encoder(settings, Path('/tmp/status.txt'))

        self.assertEqual(args[args.index('-g') + 1], '12')
        filters = args[args.index('-vf') + 1]
        for value in ('fps=12', '960', '540'):
            self.assertIn(value, filters)

    def test_loopback_default_and_lan_candidates(self):
        self.assertEqual(Settings.from_env(ENV).host, '127.0.0.1')
        host = '192.168.1.21'
        config = media_config(host)

        self.assertFalse(config['webrtcIPsFromInterfaces'])
        self.assertEqual(config['webrtcAdditionalHosts'], [host])
        self.assertEqual(config['rtspTransports'], ['tcp'])
        self.assertEqual(list(config['paths']), ['printer'])
        for user in config['authInternalUsers']:
            for rule in user['permissions']:
                if rule['action'] == 'publish':
                    self.assertEqual(user['ips'], ['127.0.0.1'])

    def test_invalid_settings_fail_without_printing_credentials(self):
        for key, value in [
            ('CAMERA_URL', 'file:///example-key'), ('CAMERA_URL', 'rtsp://host:bad'),
            ('PRUSALINK_URL', 'http://user:example-key@printer'), ('PRUSALINK_API_KEY', ''),
            ('SERVER_IP', '0.0.0.0'), ('SERVER_IP', 'bad ip'), ('FPS', '0'),
            ('HEIGHT', '641'), ('WIDTH', 'large'), ('PRUSALINK_PASSWORD', 'secret'),
            ('VIDEO_PROFILE', 'unknown'),
        ]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as error:
                    Settings.from_env(dict(ENV, **{key: value}))
                self.assertNotIn('example-key', str(error.exception))

    def test_digest_default_username(self):
        settings = Settings.from_env(dict(ENV, PRUSALINK_API_KEY='', PRUSALINK_PASSWORD='sample'))
        self.assertEqual(settings.user, 'maker')

    def test_child_death_delays_restart_and_stop_reaps_it(self):
        child = Child([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(child.stop)
        now = time.monotonic()
        child.tick(now)
        first = child.process
        first.kill()
        first.wait(timeout=3)

        with self.assertLogs(level='WARNING'):
            child.tick(now + 0.1)
        child.tick(now + 0.5)
        self.assertIsNone(child.process)
        child.tick(now + 2)
        second = child.process
        self.assertIsNone(second.poll())

        child.stop()
        self.assertIsNotNone(second.returncode)
        self.assertGreater(backoff(2), backoff(1))
        self.assertLessEqual(backoff(10), 30)
