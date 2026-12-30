"""Supervise one RTSP camera, one local publisher and a PrusaLink poller."""

import json
import logging
import os
from pathlib import Path
from queue import SimpleQueue
import secrets
import signal
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic

import requests

from metrics import ToolMetrics
from settings import Settings, Store
from status import Overlay, Printer
from web import serve


def media_config(host: str) -> dict:
    return {
        'logLevel': 'warn',
        'rtmp': False, 'hls': False, 'srt': False, 'moq': False,
        'rtspTransports': ['tcp'],
        'webrtcAddress': '127.0.0.1:8890',
        'webrtcIPsFromInterfaces': False,
        'webrtcAdditionalHosts': [host],
        'authInternalUsers': [
            {'user': 'any', 'permissions': [{'action': 'read', 'path': 'printer'}]},
            {'user': 'any', 'ips': ['127.0.0.1'],
             'permissions': [{'action': 'publish', 'path': 'printer'}]},
        ],
        'paths': {'printer': {'source': 'publisher'}},
    }


def encoder(settings: Settings, text: Path) -> list[str]:
    w, h, fps = settings.width, settings.height, settings.fps
    preset = 'ultrafast' if settings.profile == 'pi' else 'veryfast'

    # Use display aspect ratio (including non-square camera pixels). 4:2:0 needs even dimensions.
    filters = (
        f"fps={fps},scale='trunc(min({w},{h}*dar)/2)*2':'trunc(min({h},{w}/dar)/2)*2',setsar=1,"
        'drawbox=x=0:y=ih-iw/20:w=iw:h=iw/20:color=black@0.7:t=fill,'
        'drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:'
        f'textfile={text}:reload=1:expansion=none:fontcolor=white:fontsize=w/42:'
        'x=(w-text_w)/2:y=h-w/40-text_h/2'
    )

    return [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
        '-rtsp_transport', 'tcp', '-timeout', '8000000', '-i', settings.camera,
        '-map', '0:v:0', '-an', '-vf', filters,
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-profile:v', 'baseline',
        '-preset', preset, '-tune', 'zerolatency', '-bf', '0', '-g', str(fps),
        '-sc_threshold', '0', '-f', 'rtsp', '-rtsp_transport', 'tcp', 'rtsp://127.0.0.1:8554/printer',
    ]


def backoff(failures: int) -> int:
    return min(30, 2 ** min(failures, 5))


class Child:
    def __init__(self, args: list[str]):
        self.args = args
        self.process = None
        self.next_start = 0
        self.failures = 0

    def tick(self, now: float) -> None:
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return
            if now - self.started >= 30:
                self.failures = 0

            delay = backoff(self.failures)
            self.failures += 1
            self.next_start = now + delay
            self.process = None
            logging.warning('%s exited (%d); retrying in %ds', self.args[0], code, delay)

        if now >= self.next_start:
            # FFmpeg can include full camera credentials in its diagnostics.
            self.process = subprocess.Popen(
                self.args, env={'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8'},
                stderr=subprocess.DEVNULL if self.args[0] == 'ffmpeg' else None,
            )
            self.started = now

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None


def poll(printer: Printer, samples: SimpleQueue, stop: Event) -> None:
    failed = False
    while not stop.is_set():
        started = monotonic()
        try:
            data = printer.read()
        except (requests.RequestException, ValueError) as error:
            if not failed:
                response = getattr(error, 'response', None)
                reason = f'HTTP {response.status_code}' if response is not None else type(error).__name__
                logging.warning('PrusaLink unavailable (%s); retrying', reason)
            failed = True
        else:
            if failed:
                logging.info('PrusaLink recovered')
            failed = False
            samples.put((monotonic(), data))

        stop.wait(max(0, started + 2 - monotonic()))


def supervise(store: Store, directory: Path, stop: Event) -> None:
    config = directory / 'mediamtx.yml'
    config.write_text(json.dumps(media_config(store.host)))
    overlay = Overlay(directory / 'status.txt')
    media = Child(['mediamtx', str(config)])
    camera = None
    active = None
    poll_stop = Event()
    samples = SimpleQueue()
    latest = None
    metrics = None
    if os.getenv('INDX_METRICS') == '1':
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(('', 8514))
        metrics = ToolMetrics(receiver, os.getenv('INDX_MAC', ''))
        logging.info('Listening for INDX tool metrics on UDP 8514')

    try:
        while not stop.is_set():
            settings = store.current
            if settings != active:
                if active is None or settings.printer_connection() != active.printer_connection():
                    # Ignore late responses from the old printer, but retain readings on video edits.
                    poll_stop.set()
                    poll_stop = Event()
                    samples = SimpleQueue()
                    latest = None
                    Thread(target=poll, args=(settings.client(), samples, poll_stop), daemon=True).start()

                args = encoder(settings, overlay.path)
                if camera is None or camera.args != args:
                    if camera:
                        camera.stop()
                    camera = Child(args)
                    logging.info('Starting printer stream for %s (%s, up to %dx%d at %d fps)',
                                 settings.host, settings.profile, settings.width, settings.height, settings.fps)
                active = settings

            while not samples.empty():
                latest = samples.get()
            now = monotonic()
            overlay.update(now, latest, metrics.current(now) if metrics else None)
            media.tick(now)
            if camera:
                if media.process is None:
                    camera.stop()
                else:
                    camera.tick(now)
            stop.wait(0.2)
    finally:
        poll_stop.set()
        if metrics:
            receiver.close()
        if camera:
            camera.stop()
        media.stop()


def admin_code(env) -> str | None:
    disabled = env.get('DISABLE_ADMIN_PASSWORD', '').strip().lower()
    password = env.get('ADMIN_PASSWORD')
    if disabled in ('1', 'true'):
        if password:
            raise ValueError('Clear ADMIN_PASSWORD before enabling DISABLE_ADMIN_PASSWORD')
        return None
    if disabled not in ('', '0', 'false'):
        raise ValueError('DISABLE_ADMIN_PASSWORD must be 1, 0, true or false')
    return password or secrets.token_hex(8)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    try:
        code = admin_code(os.environ)
        store = Store(Path('/data/settings.json'), os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None

    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    http = serve(store, code)
    if code is None:
        logging.warning('Admin password disabled. Anyone who can reach the player can edit settings.')
    elif not os.environ.get('ADMIN_PASSWORD'):
        logging.info('Settings admin code: %s', code)

    try:
        # Both profiles can be selected at runtime. Keep the overlay on Docker's tmpfs.
        with TemporaryDirectory(dir='/dev/shm' if Path('/dev/shm').is_dir() else None) as directory:
            supervise(store, Path(directory), stop)
    finally:
        http.shutdown()
        http.server_close()


if __name__ == '__main__':
    main()
