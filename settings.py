"""Validate environment and browser configuration, keeping credentials server-side."""

from dataclasses import dataclass
from hashlib import sha256
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit

import requests

from status import Printer


def server_ip(env):
    try:
        host = IPv4Address(env.get('SERVER_IP') or '127.0.0.1')
        if host.is_unspecified or host.is_multicast or host.is_reserved:
            raise ValueError
    except ValueError:
        raise ValueError('SERVER_IP must be the host IPv4 address') from None
    return str(host)


@dataclass(frozen=True, repr=False)
class Settings:
    camera: str
    printer: str
    key: str
    user: str
    password: str
    host: str
    width: int
    height: int
    fps: int
    profile: str

    @classmethod
    def from_env(cls, env, *, allow_incomplete=False):
        env = resolve_addresses(env)

        def url(name, schemes):
            value = env.get(name, '')
            if allow_incomplete and not value:
                return ''
            try:
                parts = urlsplit(value)
                if parts.scheme not in schemes or not parts.hostname or parts.port == 0 or parts.fragment:
                    raise ValueError
                if name == 'PRUSALINK_URL' and (parts.username is not None or parts.query):
                    raise ValueError
                if any(c.isspace() for c in value):
                    raise ValueError
            except ValueError:
                raise ValueError(f'Set {name} to a valid {" or ".join(schemes)} URL') from None
            return value

        def integer(name, default, low, high, step=1):
            value = env.get(name) or str(default)
            if not value.isdecimal() or len(value) > 5 or not low <= int(value) <= high or int(value) % step:
                raise ValueError(f'{name} must be {low}–{high} in steps of {step}')
            return int(value)

        key = env.get('PRUSALINK_API_KEY', '')
        password = env.get('PRUSALINK_PASSWORD', '')
        if (key and password) or (not allow_incomplete and not (key or password)):
            raise ValueError('Set exactly one of PRUSALINK_API_KEY or PRUSALINK_PASSWORD')
        if key and (not key.isascii() or not key.isprintable() or key != key.strip()):
            raise ValueError('Enter the API key without spaces around it.')

        profile = env.get('VIDEO_PROFILE') or 'standard'
        if profile not in ('standard', 'pi'):
            raise ValueError('VIDEO_PROFILE must be standard or pi')
        width, height, fps = (960, 540, 10) if profile == 'pi' else (1280, 720, 15)

        settings = cls(
            url('CAMERA_URL', ('rtsp', 'rtsps')), url('PRUSALINK_URL', ('http', 'https')),
            key, env.get('PRUSALINK_USER') or 'maker', password, server_ip(env),
            integer('WIDTH', width, 320, 3840, 2), integer('HEIGHT', height, 180, 2160, 2),
            integer('FPS', fps, 1, 60), profile,
        )
        if not (settings.camera and settings.printer and (key or password)):
            return None
        return settings

    def printer_connection(self):
        return self.printer, self.key, self.user, self.password

    def client(self):
        return Printer(*self.printer_connection())


VISIBLE = {'PRUSALINK_USER', 'VIDEO_PROFILE', 'WIDTH', 'HEIGHT', 'FPS'}
SECRETS = {'PRUSALINK_API_KEY', 'PRUSALINK_PASSWORD'}
ADDRESSES = {'PRUSALINK_URL': 'PRINTER_IP', 'CAMERA_URL': 'CAMERA_IP'}
EDITABLE = VISIBLE | SECRETS | set(ADDRESSES)


def endpoint_ip(url: str) -> str:
    """Expose just the numeric address. Saved hostnames stay server-side."""
    try:
        return str(IPv4Address(urlsplit(url).hostname or ''))
    except ValueError:
        return ''


def device_url(address: str, saved: str, device: str) -> str:
    if not address:
        return saved

    try:
        ip = IPv4Address(address)
        if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            raise ValueError
    except ValueError:
        raise ValueError(f'Enter only the {device} IPv4 address, for example 192.168.1.52.') from None

    # Preserve custom ports, paths and credentials only for the original device.
    if address == endpoint_ip(saved):
        return saved
    return f'http://{ip}' if device == 'printer' else f'rtsp://{ip}/live'


def resolve_addresses(env):
    for url, field in ADDRESSES.items():
        if env.get(field):
            if env.get(url):
                raise ValueError(f'Set only one of {url} or {field}')
            env = {**env, url: device_url(env[field], '', field.split('_')[0].lower()), field: ''}
    return env


class Store:
    def __init__(self, path: Path, env: dict):
        self.path = path
        self.host = server_ip(env)
        self.lock = Lock()
        self.saved = json.loads(path.read_text()) if path.exists() else {}
        env = resolve_addresses(env)
        overrides = {k: env[k] for k in EDITABLE if env.get(k)}
        self.managed = set(overrides)
        self.values = {k: self.saved.get(k, '') for k in EDITABLE} | overrides

        if SECRETS & self.managed:
            # An environment login supersedes either stored auth method. Its destination
            # must be known at startup, so the settings API cannot redirect the login.
            if not self.values['PRUSALINK_URL']:
                raise ValueError('Set PRINTER_IP or PRUSALINK_URL with PrusaLink credentials')
            self.managed.update(SECRETS | {'AUTH', 'PRUSALINK_URL', 'PRUSALINK_USER'})
            for secret in SECRETS:
                self.values[secret] = overrides.get(secret, '')
        elif scope := self._override_scope(self.values):
            login = self.saved.get('override_login', {})
            if login.get('scope') != scope:
                login = {}
            for secret in SECRETS:
                self.values[secret] = login.get(secret, '')
            if 'PRUSALINK_USER' not in self.managed:
                self.values['PRUSALINK_USER'] = login.get('PRUSALINK_USER', '')

        self.current = Settings.from_env(dict(self.values, SERVER_IP=self.host), allow_incomplete=True)

    def _override_scope(self, values):
        # Keep the original login intact when Docker temporarily selects another printer or user.
        url = values['PRUSALINK_URL']
        user = (values['PRUSALINK_USER'] or 'maker') if 'PRUSALINK_USER' in self.managed else None
        changed_host = 'PRUSALINK_URL' in self.managed and url != self.saved.get('PRUSALINK_URL')
        changed_user = user is not None and user != (self.saved.get('PRUSALINK_USER') or 'maker')
        if changed_host or changed_user:
            return sha256(json.dumps([url, user]).encode()).hexdigest()
        return None

    def _browser_settings(self, values):
        changes = {k: v for k, v in values.items() if k not in self.managed}
        saved = self.saved.copy()
        scope = self._override_scope(values)
        if scope and not self.managed & SECRETS:
            login = {k: changes.pop(k) for k in SECRETS | {'PRUSALINK_USER'} if k in changes}
            saved['override_login'] = {'scope': scope, **login}
            if 'PRUSALINK_URL' in changes and changes['PRUSALINK_URL'] != saved.get('PRUSALINK_URL'):
                # A browser address edit while Docker supplies only the username.
                for key in SECRETS:
                    saved.pop(key, None)
        return saved | changes

    def _settings(self, values):
        return Settings.from_env(dict(values, SERVER_IP=self.host))

    def view(self):
        values = self.values
        return {
            **{k: values[k] for k in VISIBLE},
            'managed': sorted(ADDRESSES.get(k, k) for k in self.managed),
            'PRINTER_IP': endpoint_ip(values['PRUSALINK_URL']),
            'CAMERA_IP': endpoint_ip(values['CAMERA_URL']),
            'AUTH': 'digest' if values['PRUSALINK_PASSWORD'] else 'key',
            'hasPrinter': bool(values['PRUSALINK_URL']),
            'hasCamera': bool(values['CAMERA_URL']),
            'hasCredential': bool(values['PRUSALINK_API_KEY'] or values['PRUSALINK_PASSWORD']),
        }

    def _merge(self, fields):
        if not isinstance(fields, dict) or fields.keys() - EDITABLE - {'AUTH', 'PRINTER_IP', 'CAMERA_IP'}:
            raise ValueError('Unknown settings field.')
        if any(not isinstance(v, str) or not v.isprintable() or len(v) > 4096 for v in fields.values()):
            raise ValueError('Enter a single line of text in each field.')
        if self.managed.intersection(fields) or any(
                url in self.managed and field in fields for url, field in ADDRESSES.items()):
            raise ValueError('Change Docker-managed settings in the container environment.')

        old = self.values
        values = old | {k: fields[k] for k in VISIBLE if k in fields}
        for device, url_key in (('printer', 'PRUSALINK_URL'), ('camera', 'CAMERA_URL')):
            ip_key = device.upper() + '_IP'
            if ip_key in fields:
                if url_key in fields:
                    raise ValueError(f'Supply only the {device} IP.')
                values[url_key] = device_url(fields[ip_key].strip(), old[url_key], device)
            elif fields.get(url_key):
                values[url_key] = fields[url_key]

        auth = fields.get('AUTH', 'digest' if old['PRUSALINK_PASSWORD'] else 'key')
        if auth not in ('key', 'digest'):
            raise ValueError('Choose API key or username and password.')

        secret = 'PRUSALINK_API_KEY' if auth == 'key' else 'PRUSALINK_PASSWORD'
        same_printer = values['PRUSALINK_URL'] == old['PRUSALINK_URL']
        same_user = (values['PRUSALINK_USER'] or 'maker') == (old['PRUSALINK_USER'] or 'maker')
        values['PRUSALINK_API_KEY'] = values['PRUSALINK_PASSWORD'] = ''
        values[secret] = fields.get(secret) or (old[secret] if same_printer and same_user else '')
        if not values[secret]:
            raise ValueError('Enter the API key or password for this printer and login.')
        return values

    def test(self, fields):
        with self.lock:
            values = self._merge(fields)
        # Printer checks can run before the camera has been set up.
        values['CAMERA_URL'] = 'rtsp://unused'
        client = self._settings(values).client()
        try:
            return client.read()['printer']['state']
        except requests.HTTPError as error:
            if error.response.status_code in (401, 403):
                raise ValueError('PrusaLink rejected the login. Check the credentials.') from None
            raise ValueError('PrusaLink did not return status. Check the printer IP.') from None
        except (ValueError, requests.RequestException):
            raise ValueError('Could not read PrusaLink status. Check the address and network.') from None
        finally:
            client.session.close()

    def save(self, fields):
        with self.lock:
            values = self._merge(fields)
            settings = self._settings(values)
            saved = self._browser_settings(values)

            with NamedTemporaryFile(dir=self.path.parent, mode='w', delete=False) as file:
                pending = Path(file.name)
                try:
                    json.dump(saved, file)
                    file.flush()
                    os.fsync(file.fileno())
                    pending.replace(self.path)
                finally:
                    pending.unlink(missing_ok=True)

            self.saved = saved
            self.values = values
            self.current = settings
            return self.view()
