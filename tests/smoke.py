"""Run the real container on loopback against a disposable camera and printer."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.request import urlopen


IMAGE = 'prusa-osd:local'
PLAYER = 'http://127.0.0.1:8889/printer'
STREAM = 'rtsp://127.0.0.1:8554/printer'
KEY = 'fixture-api-key'
PASSWORD = 'fixture-camera-password'


class Printer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/api/v1/status' or self.headers.get('X-Api-Key') != KEY:
            self.send_error(403)
            return
        if Path('/tmp/offline').exists():
            self.send_error(503)
            return

        data = {'printer': {'state': 'PRINTING', 'temp_nozzle': 215, 'temp_bed': 60},
                'job': {'progress': 42, 'time_remaining': 4680}}
        if Path('/tmp/idle').exists():
            data = {'printer': {'state': 'IDLE'}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())


def fixtures(printer_port=18080):
    # These test-only processes live inside the disposable container. No LAN access needed.
    config = Path('/tmp/camera.yml')
    config.write_text(json.dumps({
        'rtspAddress': '127.0.0.1:18554', 'rtspTransports': ['tcp'], 'paths': {'cam': {}},
        'rtmp': False, 'hls': False, 'srt': False, 'moq': False, 'webrtc': False,
    }))
    subprocess.Popen(['mediamtx', str(config)])
    time.sleep(0.5)
    ThreadingHTTPServer(('127.0.0.1', printer_port), Printer).serve_forever()


def camera():
    Path('/tmp/camera.pid').write_text(str(os.getpid()))
    os.execvp('ffmpeg', [
        'ffmpeg', '-nostdin', '-re', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=15',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-g', '15',
        '-f', 'rtsp', '-rtsp_transport', 'tcp', 'rtsp://127.0.0.1:18554/cam',
    ])


def output(*args, **kwargs):
    return subprocess.check_output(args, timeout=15, **kwargs)


def frame_with(expected, filename):
    deadline = time.monotonic() + 40
    actual = ''
    while time.monotonic() < deadline:
        try:
            frame = output('ffmpeg', '-v', 'error', '-rtsp_transport', 'tcp', '-timeout', '3000000',
                           '-analyzeduration', '100000', '-i', STREAM, '-frames:v', '1',
                           '-f', 'image2pipe', '-vcodec', 'png', '-', stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as error:
            actual = error.stderr.decode()
            time.sleep(0.5)
            continue

        if directory := os.getenv('SMOKE_FRAMES'):
            (Path(directory) / filename).write_bytes(frame)
        # Normalize the bottom strip for OCR, separating white letters from the moving pattern.
        filters = "crop=iw:iw/20:0:ih-oh,scale=1920:96,format=gray,lut=y='if(gt(val,150),0,255)'"
        strip = output('ffmpeg', '-v', 'error', '-i', '-', '-vf', filters,
                       '-f', 'image2pipe', '-vcodec', 'png', '-', input=frame)
        actual = output('tesseract', 'stdin', 'stdout', '--psm', '7', input=strip).decode().strip()
        if all(word in actual for word in expected):
            print('Decoded RTSP:', actual, flush=True)
            return
    raise AssertionError(f'Expected {expected}, last RTSP result: {actual}')


def check_browser(width, height, container):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page()
        page.goto(PLAYER)
        video = page.locator('video')
        expect(video).to_have_js_property('videoWidth', width, timeout=20000)
        assert video.evaluate('v => [v.videoWidth, v.videoHeight]') == [width, height]
        start = video.evaluate('v => v.currentTime')
        expect(page.locator('#state')).to_have_text('Live')
        for _ in range(50):
            if video.evaluate('v => v.currentTime') > start + 1:
                break
            time.sleep(0.1)
        else:
            raise AssertionError('WebRTC video stalled')
        print('WebRTC playing:', video.evaluate('v => [v.videoWidth, v.videoHeight, v.currentTime]'), flush=True)
        logs = output('docker', 'logs', container, stderr=subprocess.STDOUT)
        code = re.search(rb'Settings admin code: (\S+)', logs)[1].decode()
        page.get_by_role('button', name='Settings', exact=True).click()
        page.locator('#code').fill(code)
        page.get_by_role('button', name='Unlock settings').click()
        page.locator('#profile').wait_for()
        expect(page.locator('#printer')).to_be_disabled()
        expect(page.locator('#camera')).to_be_disabled()
        profile = page.locator('#profile')
        if width == 960:
            expect(profile).to_be_disabled()
            page.locator('summary').click()
            control = page.locator('#width')
            edits = [('640', 640), ('', width)]
        else:
            expect(profile).to_be_enabled()
            control = profile
            edits = [('pi', 960), ('standard', width)]
        for value, target in edits:
            if control is profile:
                control.select_option(value)
            else:
                control.fill(value)
            page.get_by_role('button', name='Save and apply').click()
            expect(video).to_have_js_property('videoWidth', target, timeout=30000)
            expect(page.locator('#state')).to_have_text('Live')
        print('WebRTC reconnected after both video edits', flush=True)
        browser.close()


def check_tool(index, expected):
    done = Event()

    def announce():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            while not done.is_set():
                packet = f'<14>1 - 01:23:45:67:89:ab buddy - - - msg=1,tm=200,v=4 active_extruder v={index}i 0\n'
                udp.sendto(packet.encode(), ('127.0.0.1', 8514))
                done.wait(1)

    thread = Thread(target=announce)
    thread.start()
    try:
        frame_with([expected, '215'], f'indx-{index}.png')
    finally:
        done.set()
        thread.join()


def smoke(pi):
    output('docker', 'image', 'inspect', IMAGE)
    profile_args = ['-e', 'VIDEO_PROFILE=pi'] if pi else []
    width, height, rate = (960, 540, '10/1') if pi else (1280, 720, '15/1')
    container = output(
        'docker', 'run', '-d', '-p', '127.0.0.1:8554:8554', '-p', '127.0.0.1:8889:8889',
        '-p', '127.0.0.1:8189:8189/udp', '-v', f'{Path(__file__).resolve()}:/smoke.py:ro',
        '-p', '127.0.0.1:8514:8514/udp', '-e', 'INDX_METRICS=1',
        '-e', f'CAMERA_URL=rtsp://test:{PASSWORD}@127.0.0.1:18554/cam',
        '-e', 'PRUSALINK_URL=http://127.0.0.1:18080', '-e', f'PRUSALINK_API_KEY={KEY}', *profile_args, IMAGE,
    ).decode().strip()

    try:
        output('docker', 'exec', '-d', container, 'python3', '/smoke.py', '--fixtures')
        time.sleep(1)
        output('docker', 'exec', '-d', container, 'python3', '/smoke.py', '--camera')
        frame_with(['PRINTING', '42%', '18m', '215', '60'], 'printing.png')
        info = output('ffprobe', '-v', 'error', '-rtsp_transport', 'tcp', '-show_streams', '-of', 'json', STREAM)
        stream, = json.loads(info)['streams']
        assert stream['codec_name'] == 'h264' and stream['has_b_frames'] == 0
        actual = stream['width'], stream['height'], stream['r_frame_rate']
        assert actual == (width, height, rate), actual
        if pi:
            output('docker', 'exec', container, 'python3', '-c',
                   'from pathlib import Path; p, = Path("/dev/shm").glob("*/status.txt"); '
                   'assert "PRINTING" in p.read_text()')
        check_browser(width, height, container)
        check_tool(0, 'T1')
        check_tool(7, 'T8')
        check_tool(8, 'Nozzle')

        output('docker', 'exec', container, 'touch', '/tmp/offline')
        frame_with(['Printer status unavailable'], 'offline.png')
        output('docker', 'exec', container, 'touch', '/tmp/idle')
        output('docker', 'exec', container, 'rm', '/tmp/offline')
        frame_with(['IDLE'], 'idle.png')

        output('docker', 'exec', container, 'python3', '-c',
               'import os; os.kill(int(open("/tmp/camera.pid").read()), 15)')
        time.sleep(4)
        probe = subprocess.run(['ffprobe', '-v', 'error', '-rtsp_transport', 'tcp', STREAM],
                               capture_output=True, timeout=12)
        assert probe.returncode != 0, 'Expected the simulated camera to be offline'
        with urlopen(PLAYER, timeout=5) as response:
            assert response.status == 200 and b'<video' in response.read()
            print('WebRTC player page available during camera outage', flush=True)

        output('docker', 'exec', '-d', container, 'python3', '/smoke.py', '--camera')
        frame_with(['IDLE'], 'after-camera.png')

        for name in ['ffmpeg', 'mediamtx']:
            # Only interrupt the supervised child; keep the fixtures alive.
            output('docker', 'exec', container, 'python3', '-c',
                   'from pathlib import Path; import os,sys; '
                   'pid, = [p for p in Path("/proc/1/task/1/children").read_text().split() '
                   'if Path(f"/proc/{p}/comm").read_text().strip() == sys.argv[1]]; os.kill(int(pid), 9)', name)
            frame_with(['IDLE'], f'after-{name}.png')

        output('docker', 'stop', container)
        assert output('docker', 'inspect', '-f', '{{.State.ExitCode}}', container).strip() == b'0'
        logs = output('docker', 'logs', container, stderr=subprocess.STDOUT).decode()
        assert KEY not in logs and PASSWORD not in logs
        assert 'PrusaLink recovered' in logs
        print('Recovery, clean shutdown and log checks passed')
    finally:
        output('docker', 'rm', '-f', container)


if __name__ == '__main__':
    if '--fixtures' in sys.argv:
        fixtures()
    elif '--camera' in sys.argv:
        camera()
    else:
        smoke('--pi' in sys.argv)
