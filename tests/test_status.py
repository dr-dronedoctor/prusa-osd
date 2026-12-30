from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import requests

from status import Overlay, Printer, format_status


class StatusTest(unittest.TestCase):
    def test_printing_with_remaining_time_in_seconds(self):
        data = {
            'printer': {'state': 'PRINTING', 'temp_nozzle': 214.9, 'temp_bed': 60.1},
            'job': {'progress': 42.3, 'time_remaining': 4680},
        }

        self.assertEqual(format_status(data), 'PRINTING  42%  •  1h 18m left    Nozzle 215°C  •  Bed 60°C')

    def test_idle_hides_leftover_job_and_retains_zero(self):
        data = {'printer': {'state': 'IDLE', 'temp_bed': 0}, 'job': {'progress': 90}}

        self.assertEqual(format_status(data), 'IDLE    Bed 0°C')

    def test_expanded_status_prefers_selected_physical_head(self):
        printer = {'state': 'PRINTING', 'temp_nozzle': 105, 'temp_bed': 60,
                   'tools': {'0': {'active': False}, '1': {'active': True, 'nozzle_temp': 215}, '2': None}}

        self.assertEqual(format_status({'printer': printer}, 7), 'PRINTING    T2 215°C  •  Bed 60°C')
        printer['tools']['1']['active'] = False
        self.assertEqual(format_status({'printer': printer}, 7), 'PRINTING    Nozzle 105°C  •  Bed 60°C')

    def test_single_head_and_feeder_slots_keep_nozzle_label(self):
        tools = {'0': {'active': True}, '0.1': {'active': True}, '1': None}
        data = {'printer': {'state': 'READY', 'temp_nozzle': 25, 'tools': tools}}

        self.assertEqual(format_status(data), 'READY    Nozzle 25°C')

    def test_indx_metrics_with_plain_status(self):
        data = {'printer': {'state': 'PRINTING', 'temp_nozzle': 215}}
        self.assertEqual(format_status(data, 2), 'PRINTING    T2 215°C')
        del data['printer']['temp_nozzle']
        self.assertEqual(format_status(data, 8), 'PRINTING    T8')

    def test_tool_changes_do_not_keep_unavailable_printer_data_alive(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.txt'
            overlay = Overlay(path)
            sample = (10, {'printer': {'state': 'PRINTING', 'temp_nozzle': 225}})

            overlay.update(11, sample, 1)
            self.assertEqual(path.read_text(), 'PRINTING    T1 225°C')
            overlay.update(12, sample, 8)
            self.assertEqual(path.read_text(), 'PRINTING    T8 225°C')
            overlay.update(16, sample, 3)
            self.assertEqual(path.read_text(), 'Printer status unavailable')

    def test_partial_and_invalid_readings(self):
        printer = {'state': 'PAUSED', 'temp_nozzle': float('nan'), 'temp_bed': True}

        self.assertEqual(format_status({'printer': printer}), 'PAUSED')
        self.assertEqual(format_status({'printer': printer, 'job': None}), 'PAUSED')
        job = {'progress': 0, 'time_remaining': -1}
        self.assertEqual(format_status({'printer': printer, 'job': job}), 'PAUSED  0%')
        job = {'progress': 101, 'time_remaining': 59}
        self.assertEqual(format_status({'printer': printer, 'job': job}), 'PAUSED  <1m left')

    def test_bad_samples_do_not_count_as_fresh(self):
        for data in (None, [], {}, {'printer': None}, {'printer': {'state': 'bad\nstate'}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                format_status(data)

    def test_expire_without_a_new_response_and_recover(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.txt'
            overlay = Overlay(path)
            overlay.update(0, None)
            self.assertEqual(path.read_text(), 'Printer status unavailable')

            sample = (1, {'printer': {'state': 'PRINTING'}})
            overlay.update(1, sample)
            with path.open() as old:
                overlay.update(6.99, sample)
                self.assertEqual(path.read_text(), 'PRINTING')
                overlay.update(7, sample)
                self.assertEqual(path.read_text(), 'Printer status unavailable')
                self.assertEqual(old.read(), 'PRINTING')  # Open readers see a complete previous file.

            overlay.update(9, (9, {'printer': {'state': 'IDLE'}}))
            self.assertEqual(path.read_text(), 'IDLE')


class PrusaLinkFixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/api/v1/status?expanded=true' and self.headers.get('X-Api-Key') == 'test-key':
            self.send_error(403)
        elif self.path == '/expanded/api/v1/status?expanded=true':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"printer":{"state":"PRINTING","tools":{"0":{},"7":{"active":true}}}}')
        elif self.path == '/redirect/api/v1/status':
            self.send_response(302)
            self.send_header('Location', '/api/v1/status')
            self.end_headers()
        elif self.path != '/api/v1/status':
            self.send_error(404)
        elif self.headers.get('X-Api-Key') == 'test-key' or self.headers.get('Authorization', '').startswith('Digest username="maker"'):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"printer":{"state":"READY"}}')
        else:
            self.send_response(401)
            self.send_header('WWW-Authenticate', 'Digest realm="Printer", nonce="example", qop="auth"')
            self.end_headers()

    def log_message(self, *args):
        pass


class PrinterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        http = ThreadingHTTPServer(('127.0.0.1', 0), PrusaLinkFixture)
        cls.addClassCleanup(http.server_close)
        cls.addClassCleanup(http.shutdown)
        Thread(target=http.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{http.server_port}/'

    def test_expanded_prusalink(self):
        printer = Printer(self.url + 'expanded', 'test-key', '', '')
        self.assertEqual(format_status(printer.read()), 'PRINTING    T8')

    def test_api_key_with_plain_status_fallback(self):
        self.assertEqual(format_status(Printer(self.url, 'test-key', '', '').read()), 'READY')

    def test_digest(self):
        self.assertEqual(format_status(Printer(self.url, '', 'maker', 'sample').read()), 'READY')

    def test_http_errors_and_redirects_are_rejected(self):
        with self.assertRaises(requests.RequestException):
            Printer(self.url, 'invalid', '', '').read()
        with self.assertRaises(requests.RequestException):
            Printer(self.url + 'redirect', 'test-key', '', '').read()
