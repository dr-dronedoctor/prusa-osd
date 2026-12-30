"""Read PrusaLink status and publish complete, short-lived overlay lines."""

from pathlib import Path
import re

import requests
from requests.auth import HTTPDigestAuth


def number(value, low, high):
    # Closed bounds also reject NaN and infinity. JSON booleans aren't readings.
    return type(value) in (int, float) and low <= value <= high


def remaining(seconds: int) -> str:
    hours, minutes = divmod(seconds // 60, 60)
    if hours:
        return f'{hours}h {minutes:02d}m left'
    if 0 < seconds < 60:
        return '<1m left'
    return f'{minutes}m left'


def printer_state(data: dict) -> str:
    printer = data.get('printer') if isinstance(data, dict) else None
    state = printer.get('state') if isinstance(printer, dict) else None
    if not isinstance(state, str) or not re.fullmatch('[A-Z_]{1,20}', state):
        raise ValueError('Missing or invalid printer state')
    return state


def nozzle_label(printer: dict, tool: int | None) -> str:
    value = printer.get('temp_nozzle')
    tools = printer.get('tools')
    if isinstance(tools, dict) and tools:
        # Expanded PrusaLink uses zero-based string keys, null disabled heads and dotted MMU slots.
        heads = [(int(k), v) for k, v in tools.items()
                 if re.fullmatch(r'[0-9]', k) and isinstance(v, dict)]
        active = [(i, head) for i, head in heads if head.get('active') is True]
        tool = None
        if len(heads) > 1 and len(active) == 1:
            index, head = active[0]
            tool = index + 1
            if number(head.get('nozzle_temp'), -100, 1000):
                value = head['nozzle_temp']

    label = f'T{tool}' if tool else ''
    if number(value, -100, 1000):
        return f'{label or "Nozzle"} {value:.0f}°C'
    return label


def format_status(data: dict, tool: int | None = None) -> str:
    state = printer_state(data)
    printer = data['printer']

    job = data.get('job')
    details = []
    if isinstance(job, dict) and state not in ('IDLE', 'READY'):
        progress = job.get('progress')
        if number(progress, 0, 100):
            details.append(f'{int(progress)}%')

        seconds = job.get('time_remaining')
        if number(seconds, 0, 365 * 86400):
            details.append(remaining(int(seconds)))

    temperatures = []
    if nozzle := nozzle_label(printer, tool):
        temperatures.append(nozzle)
    bed = printer.get('temp_bed')
    if number(bed, -100, 1000):
        temperatures.append(f'Bed {bed:.0f}°C')

    if details:
        state += '  ' + '  •  '.join(details)
    if temperatures:
        state += '    ' + '  •  '.join(temperatures)
    return state


class Printer:
    def __init__(self, url: str, api_key: str, user: str, password: str):
        self.url = url.rstrip('/') + '/api/v1/status'
        self.expanded = True
        self.session = requests.Session()
        self.session.trust_env = False  # Keep printer requests off system proxies.
        if api_key:
            self.session.headers['X-Api-Key'] = api_key
        else:
            self.session.auth = HTTPDigestAuth(user, password)

    def read(self) -> dict:
        while True:
            url = self.url + ('?expanded=true' if self.expanded else '')
            with self.session.get(url, timeout=1.5, allow_redirects=False) as response:
                if self.expanded and response.status_code in (400, 403, 404, 405, 422):
                    self.expanded = False
                    continue
                if response.status_code != 200:
                    raise requests.HTTPError(f'PrusaLink HTTP {response.status_code}', response=response)

                data = response.json()
                printer_state(data)  # Only valid samples reset the expiry timer.
                return data


class Overlay:
    def __init__(self, path: Path):
        self.path = path
        self.current = None

    def update(self, now: float, sample: tuple[float, dict] | None, tool: int | None = None) -> None:
        text = 'Printer status unavailable'
        if sample is not None and now - sample[0] < 6:
            text = format_status(sample[1], tool)
        if text == self.current:
            return

        # FFmpeg may open the file at any point during this update.
        pending = self.path.with_suffix('.tmp')
        pending.write_text(text, encoding='utf-8')
        pending.replace(self.path)
        self.current = text
