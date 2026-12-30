'use strict';

const $ = id => document.getElementById(id);
const video = document.querySelector('video');
let reader;
let adminCode = '';
let adminRequired = null;
let saved;
let pending;
let configured = false;

function notice(state, title, text) {
  $('state').textContent = state;
  $('state').classList.remove('live');
  $('noticeTitle').textContent = title;
  $('noticeText').textContent = text;
  $('notice').hidden = false;
  video.hidden = true;
}

video.addEventListener('playing', () => {
  $('notice').hidden = true;
  video.hidden = false;
  $('state').textContent = 'Live';
  $('state').classList.add('live');
});

function connect() {
  if (reader) return;
  if (typeof MediaMTXWebRTCReader === 'undefined') {
    const script = document.createElement('script');
    script.src = '/printer/reader.js';
    script.onload = connect;
    script.onerror = () => setTimeout(connect, 2500);
    document.head.append(script);
    return;
  }

  reader = new MediaMTXWebRTCReader({
    url: new URL('/printer/whep', location.href).href,
    onTrack(event) {
      video.srcObject = event.streams[0];
      video.hidden = false;
      video.play().catch(() => { $('notice').hidden = true; });
    },
    onError() {
      notice('Reconnecting', 'Waiting for camera', 'Check the camera IP and local RTSP streaming. Retrying automatically.');
    },
  });
}

async function checkSetup() {
  try {
    const response = await fetch('/api/status');
    if (!response.ok) throw new Error('Status unavailable');
    const status = await response.json();
    const required = status.adminRequired !== false;
    if (adminRequired !== required) {
      adminRequired = required;
      if (!$('panel').hidden) openSettings();
    }
    if (configured) return;
    configured = status.configured;
    if (configured) return connect();
    notice('Setup needed', 'Connect your printer', 'Open Settings to add the camera and PrusaLink login.');
  } catch {
    notice('Offline', 'Server unavailable', 'Trying to reconnect…');
  }
  setTimeout(checkSetup, 3000);
}

function message(target, text = '', kind = '') {
  target.textContent = text;
  target.dataset.kind = kind;
  target.hidden = !text;
  if (text) target.scrollIntoView({block: 'nearest'});
}

function lock() {
  pending?.abort();
  adminCode = '';
  saved = undefined;
  $('edit').reset();
  $('edit').hidden = true;
  $('login').hidden = !adminRequired;
  $('code').value = '';
  message($('result'));
  message($('testResult'));
  if (adminRequired && !$('panel').hidden) $('code').focus();
}

function openSettings() {
  lock();
  if (adminRequired === null) message($('result'), 'Waiting for the server…');
  else if (!adminRequired) request('unlock');
}

function togglePanel() {
  const opening = $('panel').hidden;
  $('panel').hidden = !opening;
  $('settings').setAttribute('aria-expanded', String(opening));
  if (opening) return openSettings();
  lock();
  $('settings').focus();
}

$('settings').onclick = $('close').onclick = togglePanel;
$('lock').onclick = lock;
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !$('panel').hidden) togglePanel();
});

function authFields() {
  const digest = $('auth').value === 'digest';
  $('key').parentElement.hidden = digest;
  $('user').parentElement.hidden = $('password').parentElement.hidden = !digest;
  markManaged(saved);
  const same = saved.hasCredential && saved.AUTH === $('auth').value &&
    saved.PRINTER_IP === $('printer').value.trim() &&
    (!digest || (saved.PRUSALINK_USER || 'maker') === ($('user').value.trim() || 'maker'));
  const field = digest ? $('password') : $('key');
  if (field.hasAttribute('data-managed')) {
    field.placeholder = 'Set in Docker';
    return;
  }
  field.placeholder = same ? 'Saved · leave blank to keep' : digest ? 'Enter password' : 'Enter API key';
}

function dimensions() {
  const defaults = $('profile').value === 'pi' ? [960, 540, 10] : [1280, 720, 15];
  ['width', 'height', 'fps'].forEach((id, i) => { $(id).placeholder = defaults[i]; });
}

for (const input of [$('printer'), $('camera')]) {
  input.addEventListener('input', () => {
    const parts = input.value.trim().split('.');
    const valid = parts.length === 4 && parts.every(part => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255);
    input.setCustomValidity(input.value && !valid ? 'Enter an IPv4 address only, for example 192.168.1.52.' : '');
  });
}

function showAddress(input, ip, configured, example) {
  input.value = ip;
  input.setCustomValidity('');
  input.required = !configured || Boolean(ip);
  input.placeholder = input.required ? example : 'Saved host · leave blank to keep';
}

function markManaged(values) {
  const controls = {
    PRINTER_IP: 'printer', CAMERA_IP: 'camera', AUTH: 'auth', PRUSALINK_USER: 'user',
    PRUSALINK_API_KEY: 'key', PRUSALINK_PASSWORD: 'password', VIDEO_PROFILE: 'profile',
    WIDTH: 'width', HEIGHT: 'height', FPS: 'fps',
  };
  const labels = [];
  for (const [name, id] of Object.entries(controls)) {
    const input = $(id);
    const managed = values.managed.includes(name);
    input.toggleAttribute('data-managed', managed);
    if (!managed) continue;
    if (['printer', 'camera'].includes(id) && !input.value) input.placeholder = 'Set in Docker';
    if (!input.parentElement.hidden) labels.push(input.parentElement.firstChild.textContent.trim());
  }
  $('managed').hidden = !labels.length;
  $('managed').textContent = `Managed by Docker: ${labels.join(', ')}.`;
}

function populate(values) {
  saved = values;
  showAddress($('printer'), values.PRINTER_IP, values.hasPrinter, '192.168.1.52');
  showAddress($('camera'), values.CAMERA_IP, values.hasCamera, '192.168.1.53');
  $('auth').value = values.AUTH;
  $('user').value = values.PRUSALINK_USER || 'maker';
  $('key').value = $('password').value = '';
  $('profile').value = values.VIDEO_PROFILE || 'standard';
  $('width').value = values.WIDTH;
  $('height').value = values.HEIGHT;
  $('fps').value = values.FPS;
  document.querySelector('details').open = Boolean(values.WIDTH || values.HEIGHT || values.FPS);
  dimensions();
  authFields();
  $('login').hidden = true;
  $('lock').hidden = !adminRequired;
  $('openAccess').hidden = adminRequired;
  $('edit').hidden = false;
}

function fields() {
  const digest = $('auth').value === 'digest';
  const changes = {
    PRINTER_IP: $('printer').value.trim(), AUTH: $('auth').value,
    PRUSALINK_USER: digest ? $('user').value.trim() : saved.PRUSALINK_USER,
    PRUSALINK_API_KEY: digest ? '' : $('key').value,
    PRUSALINK_PASSWORD: digest ? $('password').value : '',
    CAMERA_IP: $('camera').value.trim(), VIDEO_PROFILE: $('profile').value,
    WIDTH: $('width').value, HEIGHT: $('height').value, FPS: $('fps').value,
  };
  for (const name of saved.managed) delete changes[name];
  return changes;
}

async function request(action) {
  if (pending) return;
  const testing = action === 'test';
  const unlocking = action === 'unlock';
  const target = testing ? $('testResult') : $('result');
  const code = unlocking ? $('code').value : adminCode;
  const changes = unlocking ? undefined : fields();
  if (testing) delete changes.CAMERA_IP;
  const body = JSON.stringify(changes);
  const controls = document.querySelectorAll('form input, form select, form button:not(#lock)');
  controls.forEach(control => { control.disabled = true; });
  message(target, unlocking ? 'Loading settings…' : testing ? 'Checking PrusaLink…' : 'Saving settings…');
  pending = new AbortController();
  try {
    const headers = {'Content-Type': 'application/json'};
    if (code) headers['X-Admin-Code'] = encodeURIComponent(code);
    const response = await fetch(testing ? '/api/test' : '/api/settings', {
      method: unlocking ? 'GET' : 'POST', body, signal: pending.signal,
      headers,
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 401 && (!unlocking || !adminRequired)) {
        adminRequired = true;
        lock();
      }
      message(response.status === 401 ? $('result') : target, result.error, 'error');
      return;
    }
    if (testing) {
      message(target, `Connected · ${result.state}`, 'success');
      return;
    }

    adminCode = code;
    $('code').value = '';
    populate(result);
    if (unlocking) {
      message(target);
    } else {
      message(target, 'Settings saved and applied.', 'success');
      if (!configured) {
        configured = true;
        notice('Connecting', 'Starting camera', 'Waiting for the first video frame…');
        connect();
      }
    }
  } catch (error) {
    if (error.name !== 'AbortError') message(target, 'Cannot reach the server. Try again.', 'error');
  } finally {
    pending = undefined;
    controls.forEach(control => { control.disabled = control.hasAttribute('data-managed'); });
    if (unlocking && saved) $('edit').querySelector('label:not([hidden]) > :enabled, button:enabled')?.focus();
  }
}

$('login').onsubmit = event => { event.preventDefault(); request('unlock'); };
$('edit').onsubmit = event => { event.preventDefault(); request('save'); };
$('edit').oninput = () => {
  message($('result'));
  message($('testResult'));
  authFields();
  dimensions();
};
$('test').onclick = () => { if ($('printer').reportValidity()) request('test'); };
window.addEventListener('pagehide', () => { reader?.close(); lock(); });
checkSetup();
if (location.hash === '#settings') togglePanel();
