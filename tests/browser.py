"""Test setup with an empty volume, then replace the container and unlock again."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from smoke import IMAGE, KEY, output


@contextmanager
def instance(volume, password=None, **env):
    fixture = Path(__file__).with_name('smoke.py').resolve()
    options = [] if password is None else ['-e', f'ADMIN_PASSWORD={password}']
    for name, value in env.items():
        options.extend(['-e', f'{name}={value}'])
    cid = output('docker', 'run', '-d', '-p', '127.0.0.1::8889', '-v', f'{volume}:/data',
                 '-v', f'{fixture}:/smoke.py:ro', *options, IMAGE).decode().strip()
    try:
        address = output('docker', 'port', cid, '8889/tcp').decode().strip()
        url = 'http://' + address + '/printer'
        for _ in range(50):
            try:
                with urlopen(url, timeout=1) as response:
                    assert response.status == 200
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError('Player did not start without environment credentials')

        logs = output('docker', 'logs', cid, stderr=subprocess.STDOUT)
        generated = re.search(rb'Settings admin code: (\S+)', logs)
        if env.get('DISABLE_ADMIN_PASSWORD') == '1':
            assert generated is None, 'Open settings should not generate a code'
            assert b'Admin password disabled' in logs
            code = None
        elif password:
            assert generated is None, 'A configured password must replace the generated admin code'
            assert password.encode() not in logs, 'The configured password appeared in startup logs'
            code = password
        else:
            assert generated, 'Expected a fresh code with no admin password'
            code = generated[1].decode()
        output('docker', 'exec', '-d', '-w', '/', cid, 'python3', '-c', 'import smoke; smoke.fixtures(80)')
        output('docker', 'exec', cid, 'python3', '-c', '''
import socket, time
for _ in range(50):
    with socket.socket() as client:
        if client.connect_ex(('127.0.0.1', 80)) == 0:
            break
    time.sleep(.1)
else:
    raise RuntimeError('Printer fixture did not start')
''')
        yield url, code
        if password:
            output('docker', 'exec', cid, 'python3', '-c', '''
import os
from pathlib import Path
import json
saved = json.loads(Path('/data/settings.json').read_text())
for name in ('ADMIN_PASSWORD', 'CAMERA_URL', 'PRUSALINK_API_KEY', 'PRUSALINK_PASSWORD'):
    if os.environ.get(name):
        assert os.environ[name] not in saved.values(), name
''')
            assert password.encode() not in output('docker', 'logs', cid, stderr=subprocess.STDOUT)
    finally:
        output('docker', 'rm', '-f', cid)


def unlock(page, code):
    page.get_by_role('button', name='Settings', exact=True).click()
    page.get_by_label('Admin code or password', exact=True).fill(code)
    page.get_by_role('button', name='Unlock settings').click()


def browser_test(browser, volume):
    page = browser.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    with instance(volume) as (url, code):
        page.goto(url)
        unlock(page, 'invalid')
        expect(page.get_by_text('Incorrect admin code', exact=False)).to_be_visible()
        page.locator('#code').fill(code)
        page.get_by_role('button', name='Unlock settings').click()
        expect(page.locator('#printer')).to_have_accessible_name('Printer IP')
        expect(page.locator('#camera')).to_have_accessible_name('Camera IP')
        for selector in ('#printer', '#camera'):
            field = page.locator(selector)
            expect(field).to_have_attribute('type', 'text')
            for bad in ('192.168.1.256', 'http://192.168.1.5', '192.168.1.5:554', 'rtsp://192.168.1.5/live'):
                field.fill(bad)
                assert not field.evaluate('input => input.checkValidity()')
            field.fill('')
        page.locator('#printer').fill('127.0.0.1')
        page.locator('#key').fill('invalid')
        page.get_by_role('button', name='Test connection').click()
        expect(page.get_by_text('rejected', exact=False)).to_be_visible()
        page.locator('#key').fill(KEY)
        page.get_by_role('button', name='Test connection').click()
        expect(page.get_by_text('Connected', exact=False)).to_be_visible()
        page.locator('#camera').fill('127.0.0.2')
        page.locator('#profile').select_option('pi')
        page.get_by_role('button', name='Save and apply').click()
        expect(page.get_by_text('Settings saved', exact=False)).to_be_visible()
        expect(page.locator('#key')).to_have_value('')
        expect(page.locator('#camera')).to_have_value('127.0.0.2')

    with instance(volume, password='') as (url, next_code):
        assert code != next_code
        page.goto(url)
        unlock(page, next_code)
        expect(page.locator('#printer')).to_have_value('127.0.0.1')
        expect(page.locator('#camera')).to_have_value('127.0.0.2')
        expect(page.locator('#key')).to_have_value('')
        expect(page.locator('#profile')).to_have_value('pi')
        page.locator('#auth').select_option('digest')
        expect(page.locator('#password')).to_be_visible()
        expect(page.locator('#key')).to_be_hidden()
        for theme in ['light', 'dark']:
            page.emulate_media(color_scheme=theme, reduced_motion='reduce')
            for width in (320, 375, 1280):
                page.set_viewport_size({'width': width, 'height': 880})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                if width == 1280:
                    expect(page.get_by_role('button', name='Save and apply')).to_be_in_viewport(ratio=1)
                if directory := os.getenv('SETTINGS_SCREENSHOTS'):
                    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                    page.screenshot(path=Path(directory) / f'{theme}-{width}.png', full_page=True)
        page.keyboard.press('Escape')
        expect(page.locator('#printer')).to_be_hidden()
        expect(page.get_by_role('button', name='Settings', exact=True)).to_be_focused()

    password = uuid4().hex + ' ää %25+$!'
    for _ in range(2):
        with instance(volume, password=password, PRINTER_IP='127.0.0.1', CAMERA_IP='127.0.0.3',
                      PRUSALINK_PASSWORD='fixture-login', PRUSALINK_USER='maker', VIDEO_PROFILE='standard',
                      FPS='11') as (url, _):
            page.goto(url)
            unlock(page, next_code)
            expect(page.locator('#result')).to_contain_text('Incorrect')
            page.locator('#code').fill(password)
            page.get_by_role('button', name='Unlock settings').click()
            expect(page.locator('#printer')).to_have_value('127.0.0.1')
            expect(page.locator('#camera')).to_have_value('127.0.0.3')
            expect(page.locator('#profile')).to_have_value('standard')
            expect(page.locator('#auth')).to_have_value('digest')
            expect(page.locator('#fps')).to_have_value('11')
            expect(page.locator('#password')).to_have_value('')
            expect(page.locator('#managed')).to_contain_text('Username, Password')
            expect(page.locator('#managed')).not_to_contain_text('API key')
            for field in ('printer', 'camera', 'auth', 'user', 'password', 'profile', 'fps'):
                expect(page.locator('#' + field)).to_be_disabled()
            page.locator('#width').fill('800')
            page.get_by_role('button', name='Save and apply').click()
            expect(page.locator('#result')).to_contain_text('Settings saved')
            expect(page.locator('#profile')).to_be_disabled()
            expect(page.locator('#width')).to_be_enabled()
            expect(page.locator('#code')).to_have_value('')
            if directory := os.getenv('SETTINGS_SCREENSHOTS'):
                for theme, width in [('light', 1280), ('dark', 375)]:
                    page.emulate_media(color_scheme=theme)
                    page.set_viewport_size({'width': width, 'height': 1010})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                    page.screenshot(path=Path(directory) / f'managed-{width}.png', full_page=True)

    with instance(volume, DISABLE_ADMIN_PASSWORD='1', FPS='10') as (url, _):
        page.route('**/api/status', lambda route: route.abort(), times=1)
        page.goto(url + '#settings')
        expect(page.locator('#state')).to_have_text('Offline')
        expect(page.locator('#printer')).to_be_visible(timeout=8000)
        expect(page.locator('#login')).to_be_hidden()
        page.reload()
        expect(page.locator('#printer')).to_be_visible()
        expect(page.locator('#login')).to_be_hidden()
        expect(page.locator('#lock')).to_be_hidden()
        expect(page.locator('#fps')).to_be_disabled()
        expect(page.locator('#key')).to_have_value('')
        page.get_by_role('button', name='Test connection').click()
        expect(page.locator('#testResult')).to_contain_text('Connected')
        page.locator('#height').fill('450')
        page.get_by_role('button', name='Save and apply').click()
        expect(page.locator('#result')).to_contain_text('Settings saved')
        page.keyboard.press('Escape')
        page.get_by_role('button', name='Settings', exact=True).click()
        expect(page.locator('#height')).to_have_value('450')
        expect(page.locator('#lock')).to_be_hidden()

    with instance(volume) as (url, code):
        page.goto(url)
        unlock(page, code)
        expect(page.locator('#lock')).to_be_visible()
        expect(page.locator('#height')).to_have_value('450')
        expect(page.locator('#camera')).to_have_value('127.0.0.2')
        expect(page.locator('#profile')).to_have_value('pi')
        expect(page.locator('#profile')).to_be_enabled()
        expect(page.locator('#auth')).to_have_value('key')
        expect(page.locator('#width')).to_have_value('800')
    assert not errors, errors
    page.close()
    print('Generated code, fixed password, open settings, restored protection, persistence and layout passed')


if __name__ == '__main__':
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        volume = output('docker', 'volume', 'create', 'osd-test-' + uuid4().hex).decode().strip()
        try:
            browser_test(browser, volume)
        finally:
            browser.close()
            output('docker', 'volume', 'rm', volume)
