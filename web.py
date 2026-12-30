"""Serve the local player, its admin API and MediaMTX's WebRTC signaling."""

from functools import partial
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread
from urllib.parse import unquote_to_bytes, urlsplit

import requests


ASSETS = {
    '/': ('index.html', 'text/html'),
    '/printer': ('index.html', 'text/html'),
    '/printer/': ('index.html', 'text/html'),
    '/player.css': ('player.css', 'text/css'),
    '/player.js': ('player.js', 'text/javascript'),
}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, store, code):
        self.store = store
        self.code = code
        super().__init__(*args)

    def log_message(self, *args):
        # Suppress request lines, which may contain user data.
        pass

    def reply(self, status, body, content_type='application/json', headers=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        size = int(self.headers.get('Content-Length', 0))
        if not 0 <= size <= 65536 or 'Transfer-Encoding' in self.headers:
            raise ValueError
        return self.rfile.read(size)

    def media(self, path):
        # Fixed upstream and narrowly scoped routes. Never forward the admin code.
        headers = {k: self.headers[k] for k in ('Content-Type', 'If-Match') if k in self.headers}
        try:
            with requests.Session() as session:
                session.trust_env = False
                result = session.request(self.command, 'http://127.0.0.1:8890' + path,
                                         headers=headers, data=self.body(), timeout=10, allow_redirects=False)
        except (requests.RequestException, ValueError):
            return self.reply(503, {'error': 'Video server unavailable'})

        extra = {k: result.headers[k] for k in ('Link', 'ETag', 'Accept-Post') if k in result.headers}
        if 'Location' in result.headers:
            extra['Location'] = urlsplit(result.headers['Location']).path
        self.reply(result.status_code, result.content, result.headers.get('Content-Type', 'text/plain'), extra)

    def admin(self, path):
        if self.code is not None:
            token = self.headers.get('X-Admin-Code', '')
            # The player percent-encodes UTF-8 passwords for the ASCII header.
            if not token or not token.isascii() or not compare_digest(unquote_to_bytes(token), self.code.encode()):
                return self.reply(401, {'error': 'Incorrect admin code or password. Try again.'})
        if self.command == 'GET' and path == '/api/settings':
            return self.reply(200, self.store.view())
        if self.command != 'POST' or self.headers.get_content_type() != 'application/json':
            return self.reply(400, {'error': 'Expected JSON.'})
        try:
            fields = json.loads(self.body())
        except (ValueError, RecursionError):
            return self.reply(400, {'error': 'Invalid settings request.'})

        try:
            if path == '/api/test':
                result = {'state': self.store.test(fields)}
            else:
                result = self.store.save(fields)
        except ValueError as error:
            return self.reply(400, {'error': str(error)})
        except OSError:
            return self.reply(500, {'error': 'Could not save settings. Check that /data is writable.'})
        self.reply(200, result)

    def route(self):
        self.connection.settimeout(10)
        path = self.path.partition('?')[0]
        if self.command == 'GET' and path in ASSETS:
            filename, kind = ASSETS[path]
            asset = Path(__file__).parent / 'web' / filename
            return self.reply(200, asset.read_bytes(), kind + '; charset=utf-8')
        if self.command == 'GET' and path == '/api/status':
            return self.reply(200, {'configured': self.store.current is not None, 'adminRequired': self.code is not None})
        if path in ('/api/test', '/api/settings'):
            return self.admin(path)
        if (path == '/printer/reader.js' and self.command == 'GET') or re.fullmatch(
                r'/printer/whep(?:/[a-zA-Z0-9_-]+)?', path):
            return self.media(path)
        self.reply(404, {'error': 'Not found'})

    do_GET = do_POST = do_PATCH = do_OPTIONS = do_DELETE = route


def serve(store, code, port=8889, host=''):
    handler = partial(Handler, store=store, code=code)
    http = ThreadingHTTPServer((host, port), handler)
    Thread(target=http.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True).start()
    return http
