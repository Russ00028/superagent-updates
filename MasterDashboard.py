# =============================================================================
# MasterDashboard.py - CENTRAL MONITOR / CONTROL FOR MPOPLAY NODES
#
#   Runs ONLY on the office Master PC (port 9091).
#   It never runs transactions, Selenium, Playwright or ADB.
#
#   Master responsibilities:
#     - own the authoritative user list (auth.py, mode='master')
#     - receive Node registrations and user-sync requests
#     - poll Nodes over the LAN / Tailscale and show their status
#     - push password hashes and permissions to Nodes
#     - send safe commands (pause queue, start/stop WD agent)
#
#   Files beside this script / exe:
#     master_config.json   master_name, port, sync_token, poll settings, nodes
#     master_data/         users.json, audit.log, secret.key
#     master_dashboard.html
# =============================================================================
from __future__ import annotations

import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

try:
    if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from flask import Flask, Response, g, jsonify, redirect, request, send_file

APP_NAME = 'MPOPLAY MASTER'
APP_VERSION = '2.5.13'
DEFAULT_PORT = 9091

CONFIG_FILE = os.path.join('config', 'master_config.json')
DATA_DIR_NAME = os.path.join('data', 'master_data')
NODES_FILE = 'nodes.json'
DASHBOARD_FILE = os.path.join('ui', 'master_dashboard.html')

_DEFAULT_CONFIG = {
    'master_name': 'MPOPLAY MASTER',
    'port': DEFAULT_PORT,
    'sync_token': '',
    'poll_interval_sec': 5,
    'request_timeout_sec': 4,
    'auto_register': True,
    'auto_discover': True,
    'discover_interval_sec': 120,
    'nodes': [],
}

_LOCK = threading.RLock()
_POLL_LOCK = threading.RLock()
_CACHE = {'nodes': [], 'summary': {}, 'updated_at': '', 'updated_ts': 0.0, 'payload': None, 'error': ''}
_NODE_FAILURES = {}
_LEGACY_BOOTSTRAP_TTL = 3600
_LEGACY_BOOTSTRAP_LOCK = threading.RLock()
_LEGACY_BOOTSTRAPS = {}
_LEGACY_HELPER_ZIP_CACHE = {}


def base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


BASE_DIR = base_dir()
CONFIG_PATH = os.path.join(BASE_DIR, CONFIG_FILE)
DATA_DIR = os.path.join(BASE_DIR, DATA_DIR_NAME)
NODES_PATH = os.path.join(DATA_DIR, NODES_FILE)
DASHBOARD_PATH = os.path.join(BASE_DIR, DASHBOARD_FILE)


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _read_json(path: str, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            value = json.load(f)
        return value
    except Exception:
        return default if default is not None else {}


def _write_json(path: str, data):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load_config() -> dict:
    raw = _read_json(CONFIG_PATH, {})
    cfg = dict(_DEFAULT_CONFIG)
    if isinstance(raw, dict):
        cfg.update(raw)
    if not cfg.get('sync_token'):
        cfg['sync_token'] = 'mpo-' + uuid.uuid4().hex + uuid.uuid4().hex[:8]
        _write_json(CONFIG_PATH, cfg)
        print('\n' + '=' * 68, flush=True)
        print('  MPOPLAY MASTER - SHARED SYNC TOKEN CREATED', flush=True)
        print(f'  Token : {cfg["sync_token"]}', flush=True)
        print('  Put this in every Node node_config.json as "sync_token".', flush=True)
        print('  Keep it secret. It lets Nodes sync users and lets the Master',
              flush=True)
        print('  send commands. Change it in master_config.json if leaked.',
              flush=True)
        print('=' * 68 + '\n', flush=True)
    try:
        cfg['port'] = int(cfg.get('port') or DEFAULT_PORT)
    except Exception:
        cfg['port'] = DEFAULT_PORT
    try:
        cfg['poll_interval_sec'] = max(2, int(cfg.get('poll_interval_sec') or 5))
    except Exception:
        cfg['poll_interval_sec'] = 5
    try:
        cfg['request_timeout_sec'] = min(30, max(1, int(cfg.get('request_timeout_sec') or 4)))
    except Exception:
        cfg['request_timeout_sec'] = 4
    cfg['auto_register'] = bool(cfg.get('auto_register', True))
    cfg['auto_discover'] = bool(cfg.get('auto_discover', True))
    try:
        cfg['discover_interval_sec'] = min(3600, max(30, int(cfg.get('discover_interval_sec') or 120)))
    except Exception:
        cfg['discover_interval_sec'] = 120
    return cfg


def save_config(cfg: dict):
    _write_json(CONFIG_PATH, cfg)


def _load_nodes() -> list:
    data = _read_json(NODES_PATH, [])
    if isinstance(data, dict):
        data = data.get('nodes', [])
    return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else []


def _save_nodes(nodes: list):
    os.makedirs(DATA_DIR, exist_ok=True)
    _write_json(NODES_PATH, nodes)


def _normalize_url(url: str) -> str:
    url = str(url or '').strip().rstrip('/')
    if not url:
        return ''
    if not url.lower().startswith(('http://', 'https://')):
        url = 'http://' + url
    return url


def _local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return ''
    finally:
        s.close()


def _http_json(url: str, method: str = 'GET', data=None, token: str = '',
               timeout: float = 4.0) -> dict:
    body = None
    headers = {'Accept': 'application/json',
               'User-Agent': f'MpoplayMaster/{APP_VERSION}'}
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    if token:
        headers['X-Master-Token'] = token
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode('utf-8')) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw.decode('utf-8')) if raw else {}
        except Exception:
            payload = {'error': raw.decode('utf-8', errors='replace')[:300]}
        if not isinstance(payload, dict):
            payload = {'error': str(payload)[:300]}
        payload.setdefault('success', False)
        payload['_http_status'] = e.code
        return payload


def _token_ok(token: str) -> bool:
    cfg = load_config()
    expected = str(cfg.get('sync_token') or '')
    return bool(expected and token and hmac.compare_digest(str(token), expected))


def _request_token() -> str:
    return (request.headers.get('X-Master-Token')
            or request.headers.get('X-Node-Token')
            or request.args.get('token', '')
            or '')


def _ver_tuple(value) -> tuple:
    parts = []
    for piece in str(value or '').strip().lstrip('vV').split('.'):
        digits = ''
        for ch in piece:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def _effective_legacy_kind(result: dict) -> str:
    manifest = result.get('manifest') or {}
    if (result.get('full_pending') or result.get('full_required')
            or manifest.get('full_required')):
        return 'full'
    return result.get('recommended_kind') or 'code'


def _legacy_helper_path() -> str:
    for rel in ('LegacyBootstrap.exe', os.path.join('legacy', 'LegacyBootstrap.exe'),
                os.path.join('release', 'LegacyBootstrap.exe')):
        path = os.path.join(BASE_DIR, rel)
        if os.path.isfile(path):
            return path
    return ''


def _make_zip_bytes(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _legacy_helper_zip_bytes() -> bytes:
    path = _legacy_helper_path()
    if not path:
        raise RuntimeError('LegacyBootstrap.exe is missing from the Master package')
    stat = os.stat(path)
    cache = _LEGACY_HELPER_ZIP_CACHE
    if (cache.get('path') == path and cache.get('mtime') == stat.st_mtime
            and cache.get('size') == stat.st_size and cache.get('bytes')):
        return cache['bytes']
    with open(path, 'rb') as f:
        helper = f.read()
    data = _make_zip_bytes([('LegacyBootstrap.exe', helper)])
    cache.update({'path': path, 'mtime': stat.st_mtime, 'size': stat.st_size, 'bytes': data})
    return data


def _master_public_base() -> str:
    configured = str(os.environ.get('MPOPLAY_MASTER_PUBLIC_URL') or '').strip()
    if configured:
        return configured.rstrip('/')
    try:
        ip = _local_ip()
    except Exception:
        ip = ''
    if ip:
        cfg = load_config()
        port = int(cfg.get('port') or DEFAULT_PORT)
        return f'http://{ip}:{port}'
    return request.host_url.rstrip('/')


def _prune_legacy_bootstraps(now=None):
    now = float(now if now is not None else time.time())
    expired = [key for key, info in _LEGACY_BOOTSTRAPS.items()
               if now - float(info.get('created') or 0) > _LEGACY_BOOTSTRAP_TTL]
    for key in expired:
        _LEGACY_BOOTSTRAPS.pop(key, None)


def _create_legacy_bootstrap(node_id: str, node_version: str, original_manifest_url: str):
    helper_path = _legacy_helper_path()
    if not helper_path:
        raise RuntimeError('LegacyBootstrap.exe is missing from the Master package')
    with open(helper_path, 'rb') as f:
        helper = f.read()
    token = secrets.token_urlsafe(18)
    marker = secrets.token_urlsafe(12)
    prep_zip = _make_zip_bytes([
        ('LegacyBootstrap.exe', helper),
        ('legacy_bootstrap_token.txt', marker.encode('utf-8')),
    ])
    full_zip = _legacy_helper_zip_bytes()
    base_url = _master_public_base() + '/api/master/legacy/bootstrap/' + token
    version = str(node_version or '0.0.0')
    manifest = {
        'version': version,
        'released': _now(),
        'notes': 'Legacy Node bootstrap package. This is served locally by the Master.',
        'full_required': True,
        'code': {
            'url': base_url + '/code.zip',
            'sha256': hashlib.sha256(prep_zip).hexdigest(),
            'size': len(prep_zip),
        },
        'full': {
            'url': base_url + '/full.zip',
            'sha256': hashlib.sha256(full_zip).hexdigest(),
            'size': len(full_zip),
        },
    }
    info = {
        'key': token,
        'node_id': str(node_id or ''),
        'node_version': version,
        'original_manifest_url': str(original_manifest_url or ''),
        'created': time.time(),
        'manifest': manifest,
        'manifest_url': base_url + '/version.json',
        'code_zip': prep_zip,
        'full_zip': full_zip,
    }
    with _LEGACY_BOOTSTRAP_LOCK:
        _prune_legacy_bootstraps()
        _LEGACY_BOOTSTRAPS[token] = info
    return info


def _get_legacy_bootstrap(token: str):
    with _LEGACY_BOOTSTRAP_LOCK:
        _prune_legacy_bootstraps()
        info = _LEGACY_BOOTSTRAPS.get(str(token or ''))
    return dict(info) if info else None


def _start_legacy_bootstrap(node: dict, base: str, token: str, status, result) -> dict:
    node_version = str((status or {}).get('local', {}).get('version')
                       or result.get('local_version')
                       or node.get('disk_version') or node.get('version') or '0.0.0')
    original_manifest = ''
    if isinstance(status, dict):
        original_manifest = str((status.get('settings') or {}).get('manifest_url') or '')
    try:
        info = _create_legacy_bootstrap(node.get('node_id', ''), node_version, original_manifest)
    except Exception as e:
        return {'success': False, 'legacy': True, 'legacy_bootstrap': True, 'error': str(e)}

    def restore_settings():
        try:
            res = _http_json(base + '/api/update/settings', method='POST',
                             data={'manifest_url': original_manifest},
                             token=token, timeout=2.0)
            return bool(isinstance(res, dict) and res.get('success'))
        except Exception:
            return False

    try:
        switched = _http_json(base + '/api/update/settings', method='POST',
                              data={'manifest_url': info['manifest_url']},
                              token=token, timeout=15)
        if not isinstance(switched, dict) or not switched.get('success'):
            raise RuntimeError((switched or {}).get('error') or 'Could not switch Node to bootstrap manifest')
        prep = _http_json(base + '/api/update/apply', method='POST',
                          data={'kind': 'code', 'force': True}, token=token, timeout=300)
        if not isinstance(prep, dict) or not prep.get('success'):
            raise RuntimeError((prep or {}).get('error') or 'Could not install the bootstrap helper')
        applied = [str(x) for x in (prep.get('applied') or [])]
        if applied and not any(x.lower().replace('\\', '/').endswith('legacybootstrap.exe') for x in applied):
            raise RuntimeError('The Node did not report that LegacyBootstrap.exe was installed')
        full_started = False
        full_note = ''
        try:
            full = _http_json(base + '/api/update/apply', method='POST',
                              data={'kind': 'full'}, token=token, timeout=300)
            if not isinstance(full, dict) or not full.get('success'):
                raise RuntimeError((full or {}).get('error') or 'Could not trigger the bootstrap package')
            full_started = True
        except Exception as e:
            full_note = str(e)
            if ('timed out' in full_note.lower() or 'connection' in full_note.lower()
                    or 'reset' in full_note.lower() or 'aborted' in full_note.lower()
                    or 'closed' in full_note.lower() or isinstance(e, (TimeoutError, ConnectionError, OSError))):
                full_started = True
            else:
                raise
        if not full_started:
            raise RuntimeError(full_note or 'Bootstrap did not start')
    except Exception as e:
        restored = restore_settings()
        return {'success': False, 'legacy': True, 'legacy_bootstrap': True,
                'error': f'Legacy bootstrap failed: {e}',
                'settings_restored': restored, 'result': result}

    restore_settings()
    job = {
        'job_id': 'legacy-bootstrap-' + uuid.uuid4().hex[:10],
        'state': 'restarting',
        'phase': 'restarting',
        'progress': 100,
        'effective_kind': 'full',
        'message': 'Legacy Node bootstrap started; installing the official full package…',
        'restarting': True,
        'restart_required': False,
        'legacy': True,
        'legacy_bootstrap': True,
        'finished_at': None,
    }
    return {'success': True, 'restarting': True, 'legacy': True, 'legacy_bootstrap': True,
            'job': job, 'job_id': job['job_id'], 'result': result}


def _normalize_node_assignment(values) -> list:
    nodes = _load_nodes()
    aliases = {}
    for n in nodes:
        node_id = str(n.get('node_id') or '').strip()
        if not node_id:
            continue
        for value in (node_id, n.get('url'), _normalize_url(n.get('url')), n.get('hostname'),
                      n.get('alias'), n.get('display_name'), n.get('reported_name'),
                      n.get('friendly_name'), n.get('name')):
            if value:
                aliases[str(value).strip().rstrip('/').lower()] = node_id

    clean = []
    invalid = []
    for raw in values or []:
        value = str(raw or '').strip()
        if not value:
            continue
        if value == '*':
            return ['*']
        candidates = [value.rstrip('/').lower()]
        if ':' in value:
            candidates.append(_normalize_url(value).lower())
        match = next((aliases[c] for c in candidates if c in aliases), '')
        if match:
            if match not in clean:
                clean.append(match)
        else:
            invalid.append(value)
    if invalid:
        valid = ', '.join(str(n.get('node_id') or '') for n in nodes if n.get('node_id')) or 'none registered'
        raise ValueError(f"Unknown Node(s): {', '.join(invalid)}. Use '*' or one of: {valid}")
    return clean or ['*']


def _node_display_name(node: dict) -> str:
    """UI-facing label. Rename sets an alias; the node's real name is left alone."""
    if not isinstance(node, dict):
        return ''
    alias = str(node.get('alias') or '').strip()
    if alias:
        return alias
    for key in ('display_name', 'reported_name', 'friendly_name', 'hostname', 'node_id'):
        value = str(node.get(key) or '').strip()
        if value:
            return value
    return ''


def _find_node(nodes: list, node_id: str = '', url: str = '') -> dict | None:
    node_id = str(node_id or '').strip()
    url = _normalize_url(url)
    for n in nodes:
        if node_id and str(n.get('node_id') or '') == node_id:
            return n
        if url and _normalize_url(n.get('url')) == url:
            return n
    return None


def _poll_node(node: dict, token: str, timeout: float) -> dict:
    base = _normalize_url(node.get('url'))
    out = dict(node)
    out.update({'online': False, 'checked_at': _now(), 'error': ''})
    stored_name = str(node.get('friendly_name') or '').strip()
    stored_alias = str(node.get('alias') or '').strip()
    if stored_name or stored_alias:
        out['alias'] = stored_alias or stored_name
        out['display_name'] = out['alias']
    elif node.get('display_name'):
        out['display_name'] = node.get('display_name')
    else:
        out['display_name'] = str(node.get('hostname') or node.get('reported_name') or node.get('node_id') or '')
    if not base:
        out['error'] = 'No Node URL configured'
        return out
    key = str(out.get('node_id') or out.get('url') or base)
    fails = int(_NODE_FAILURES.get(key, 0))
    effective_timeout = min(timeout, 1.5) if fails >= 2 else timeout
    try:
        health = _http_json(base + '/api/node/health', token=token, timeout=effective_timeout)
        if not isinstance(health, dict) or health.get('success') is False:
            raise RuntimeError(str((health or {}).get('error') or 'Node did not answer'))
        out['online'] = True
        out['health'] = health
        # Keep the registry node_id so commands always find this entry. The
        # identity reported by the Node is shown separately.
        out['reported_node_id'] = health.get('node_id') or ''
        if not out.get('node_id'):
            out['node_id'] = out['reported_node_id']
        reported_name = health.get('friendly_name') or health.get('hostname') or ''
        out['reported_name'] = reported_name
        if stored_alias:
            out['alias'] = stored_alias
        elif stored_name and reported_name and stored_name != reported_name:
            # Existing registries used friendly_name as the rename slot; keep it
            # as an alias rather than overwriting the Node's real name.
            out['alias'] = stored_name
        else:
            out['alias'] = ''
        out['friendly_name'] = reported_name or stored_name or out['node_id']
        out['display_name'] = out['alias'] or out['friendly_name']
        out['hostname'] = health.get('hostname') or out.get('hostname', '')
        out['master_configured'] = bool(health.get('master_configured'))
        out['module'] = health.get('module') or out.get('module', '')
        out['version'] = health.get('version') or out.get('version', '')
        out['module_version'] = health.get('module_version') or out.get('module_version', '')
        out['port'] = health.get('port') or out.get('port', 9090)
        out['uptime_seconds'] = health.get('uptime_seconds', 0)
        out['last_heartbeat'] = health.get('last_heartbeat', '')
        out['queue_size'] = health.get('queue_size', 0)
        out['paused'] = bool(health.get('paused'))
        out['active_tasks'] = health.get('active_tasks', 0)
        out['processing_now'] = health.get('processing_now', 0)
        out['processed_count'] = health.get('processed_count', 0)
        out['queued_count'] = health.get('queued_count', 0)
        out['total_records'] = health.get('total_records', 0)
        out['active_user_count'] = int(health.get('active_user_count') or 0)
        out['active_users'] = list(health.get('active_users') or [])
        out['last_activity_user'] = str(health.get('last_activity_user') or '')
        out['last_activity'] = str(health.get('last_activity') or '')
        age = health.get('last_activity_age_seconds')
        out['last_activity_age_seconds'] = int(age) if isinstance(age, (int, float)) else None
        out['is_monitoring'] = bool(health.get('is_monitoring'))
        out['wd_available'] = bool(health.get('wd_available'))
        out['wd_agent'] = health.get('wd_agent') or {}
        out['health_version'] = str(health.get('version') or out.get('version') or '')
        out['runtime_version'] = out['health_version']
        try:
            ust = _http_json(base + '/api/update/status', token=token,
                             timeout=max(1.0, min(effective_timeout, 2.5)))
            if isinstance(ust, dict) and ust.get('success'):
                ustatus = ust.get('status') or {}
                ulocal = ustatus.get('local') or {}
                out['updater_available'] = True
                out['disk_version'] = str(ulocal.get('version') or '')
                out['update_capabilities'] = ustatus.get('capabilities') or {}
                out['update_job'] = ustatus.get('job')
                out['restart_pending'] = bool(ustatus.get('restart_pending'))
                ulast = ustatus.get('last_check') or {}
                out['update_check'] = {
                    'update_available': bool(ulast.get('update_available')),
                    'full_required': bool(ulast.get('full_required')),
                    'full_pending': bool(ulast.get('full_pending')),
                    'remote_version': str(ulast.get('remote_version') or ''),
                }
            else:
                out['updater_available'] = False
        except Exception:
            out['updater_available'] = False
        out['last_seen'] = _now()
        _NODE_FAILURES[key] = 0
    except Exception as e:
        _NODE_FAILURES[key] = fails + 1
        out['error'] = str(e)
    return out


def poll_all_nodes(force: bool = False) -> dict:
    cfg = load_config()
    token = cfg.get('sync_token', '')
    timeout = cfg.get('request_timeout_sec', 4)
    poll_sec = max(2, int(cfg.get('poll_interval_sec', 5) or 5))
    with _POLL_LOCK:
        now = time.time()
        payload = _CACHE.get('payload')
        updated_ts = float(_CACHE.get('updated_ts') or 0.0)
        if (not force) and payload and (now - updated_ts) < poll_sec:
            cached = dict(payload)
            cached['cached'] = True
            cached['poll_interval_sec'] = poll_sec
            return cached

        nodes = _load_nodes()
        results = []
        if nodes:
            with ThreadPoolExecutor(max_workers=min(16, max(1, len(nodes)))) as ex:
                futures = {ex.submit(_poll_node, n, token, timeout): n for n in nodes}
                for fut in as_completed(futures):
                    try:
                        results.append(fut.result())
                    except Exception as e:
                        n = dict(futures[fut])
                        n['online'] = False
                        n['error'] = str(e)
                        results.append(n)
        results.sort(key=lambda n: _node_display_name(n).lower())
        try:
            stored_nodes = _load_nodes()
            nodes_changed = False
            for res in results:
                if not res.get('online'):
                    continue
                stored = _find_node(stored_nodes, node_id=res.get('node_id'), url=res.get('url'))
                if not stored:
                    continue
                disk = str(res.get('disk_version') or '')
                health_ver = str(res.get('health_version') or res.get('runtime_version') or '')
                preferred = disk or health_ver
                fields = {
                    'version': preferred,
                    'module_version': preferred,
                    'health_version': health_ver,
                    'disk_version': disk,
                    'updater_available': bool(res.get('updater_available')),
                    'last_seen': res.get('last_seen') or _now(),
                }
                for key, value in fields.items():
                    if stored.get(key) != value:
                        stored[key] = value
                        nodes_changed = True
            if nodes_changed:
                _save_nodes(stored_nodes)
        except Exception:
            pass
        online = [n for n in results if n.get('online')]
        summary = {
            'total': len(results),
            'online': len(online),
            'offline': len(results) - len(online),
            'paused': sum(1 for n in results if n.get('paused')),
            'queue_size': sum(int(n.get('queue_size') or 0) for n in results),
            'active_tasks': sum(int(n.get('active_tasks') or 0) for n in results),
            'total_records': sum(int(n.get('total_records') or 0) for n in results),
            'updated_at': _now(),
        }
        payload = {'success': True, 'summary': summary, 'nodes': results,
                   'poll_interval_sec': poll_sec, 'cached': False}
        with _LOCK:
            _CACHE['nodes'] = results
            _CACHE['summary'] = summary
            _CACHE['updated_at'] = summary['updated_at']
            _CACHE['updated_ts'] = time.time()
            _CACHE['payload'] = payload
        return payload


def push_users_to_nodes(payload: dict, node_ids=None) -> dict:
    cfg = load_config()
    token = cfg.get('sync_token', '')
    timeout = max(8, int(cfg.get('request_timeout_sec') or 4) * 2)
    nodes = _load_nodes()
    if node_ids:
        wanted = {str(x) for x in node_ids}
        nodes = [n for n in nodes if str(n.get('node_id') or '') in wanted]

    def _push(node):
        base = _normalize_url(node.get('url'))
        name = _node_display_name(node)
        if not base:
            return {'node_id': node.get('node_id', ''), 'name': name,
                    'ok': False, 'error': 'No URL'}
        try:
            res = _http_json(base + '/api/sync/users', method='POST',
                             data=payload, token=token, timeout=timeout)
            ok = bool(res.get('success')) if isinstance(res, dict) else False
            return {'node_id': node.get('node_id', ''), 'name': name, 'ok': ok,
                    'error': '' if ok else str((res or {}).get('error') or 'Push failed')}
        except Exception as e:
            return {'node_id': node.get('node_id', ''), 'name': name,
                    'ok': False, 'error': str(e)}

    results = []
    if nodes:
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(nodes)))) as ex:
            futures = [ex.submit(_push, n) for n in nodes]
            for fut in as_completed(futures):
                try:
                    results.append(fut.result())
                except Exception as e:
                    results.append({'ok': False, 'error': str(e)})
    pushed = sum(1 for r in results if r.get('ok'))
    return {'pushed': pushed, 'failed': len(results) - pushed, 'results': results}


def discover_nodes() -> dict:
    local_ip = _local_ip()
    if not local_ip or local_ip.startswith('127.'):
        return {'success': False, 'error': 'No LAN IP detected',
                'found': 0, 'added': 0, 'updated': 0, 'nodes': []}
    prefix = local_ip.rsplit('.', 1)[0]
    candidates = [f'{prefix}.{i}' for i in range(1, 255)]

    def probe(ip):
        try:
            with socket.create_connection((ip, 9090), timeout=0.15):
                pass
        except OSError:
            return None
        try:
            info = _http_json(f'http://{ip}:9090/api/node/info', timeout=0.8)
        except Exception:
            return None
        if not isinstance(info, dict) or info.get('success') is False:
            return None
        app = str(info.get('app') or '').upper()
        module = str(info.get('module') or '').upper()
        if 'MPOPLAY' not in app and 'MPOBOT' not in module:
            return None
        return ip, info

    found = []
    with ThreadPoolExecutor(max_workers=16) as ex:
        for result in ex.map(probe, candidates):
            if result:
                found.append(result)

    nodes = _load_nodes()
    added = 0
    updated = 0
    for ip, info in found:
        url = f'http://{ip}:9090'
        node_id = str(info.get('node_id') or '').strip()
        if not node_id:
            node_id = 'url-' + hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]
        old = _find_node(nodes, node_id=node_id, url=url)
        master_configured = bool(info.get('master_configured'))
        if old:
            old['url'] = url
            old['port'] = info.get('port') or old.get('port', 9090)
            old['hostname'] = info.get('hostname') or old.get('hostname', '')
            old['module'] = info.get('module') or old.get('module', '')
            old['module_version'] = info.get('module_version') or old.get('module_version', '')
            old['version'] = info.get('version') or old.get('version', '')
            old['master_configured'] = master_configured
            old['last_discovered'] = _now()
            updated += 1
        else:
            nodes.append({
                'node_id': node_id,
                'friendly_name': info.get('friendly_name') or info.get('hostname') or ip,
                'hostname': info.get('hostname', ''),
                'url': url,
                'port': info.get('port', 9090),
                'module': info.get('module', ''),
                'module_version': info.get('module_version', ''),
                'version': info.get('version', ''),
                'master_configured': master_configured,
                'added_at': _now(),
                'last_registered': _now(),
                'last_discovered': _now(),
                'source': 'discovered',
            })
            added += 1
    if added or updated:
        _save_nodes(nodes)
    return {'success': True, 'found': len(found), 'added': added, 'updated': updated,
            'nodes': [{'node_id': n.get('node_id'),
                       'friendly_name': _node_display_name(n),
                       'alias': n.get('alias', ''),
                       'url': n.get('url')} for n in nodes]}


def _auto_push_users(payload):
    threading.Thread(target=push_users_to_nodes, args=(payload,),
                     daemon=True, name='master-user-push').start()


def _discovery_loop():
    time.sleep(10)
    while True:
        try:
            cfg = load_config()
            # Scheduled LAN scans are only useful before first registration; manual Scan LAN remains available.
            if cfg.get('auto_discover', True) and not _load_nodes():
                result = discover_nodes()
                if result.get('added'):
                    print(f"Auto-discovered {result['added']} new Node(s)", flush=True)
        except Exception as e:
            print(f'Auto-discovery failed: {e}', flush=True)
        try:
            interval = max(30, int(load_config().get('discover_interval_sec') or 120))
        except Exception:
            interval = 120
        time.sleep(interval)


app = Flask(__name__)
app.config['JSON_SORT_KEYS'] = False

# ── SECURITY: Flask Secret Key ──
secret_file = os.path.join(DATA_DIR, 'flask_secret.key')
if os.path.exists(secret_file):
    with open(secret_file, 'rb') as f:
        app.secret_key = f.read()
else:
    import secrets
    app.secret_key = secrets.token_bytes(32)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(secret_file, 'wb') as f:
        f.write(app.secret_key)
    print("🔐 Master Flask secret key generated")

# Session security configuration
from datetime import timedelta
app.config.update(
    SESSION_COOKIE_SECURE=False,  # Set True if using HTTPS
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12)
)

# ── SECURITY: Rate Limiting (disabled) ──
try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    
    limiter = Limiter(
        app=app,
        key_func=get_remote_address,
        default_limits=[],
        storage_uri="memory://",
        enabled=False,
    )
    print("🛡️ Master rate limiting disabled")
except ImportError:
    print("⚠️ Flask-Limiter not installed - run: pip install Flask-Limiter")
    limiter = None

# ── PHASE 2: Health & Performance Monitoring ──
try:
    from core.health_checker import HealthChecker
    from core.performance_monitor import PerformanceMonitor
    from core.memory_optimizer import MemoryOptimizer
    
    # Initialize monitoring systems (no parameters needed)
    health_checker = HealthChecker()
    performance_monitor = PerformanceMonitor()
    memory_optimizer = MemoryOptimizer()
    
    print("📊 Master monitoring systems initialized")
except ImportError as e:
    print(f"⚠️ Monitoring modules not found: {e}")
    health_checker = None
    performance_monitor = None
    memory_optimizer = None

_CFG = load_config()
_MASTER_IDENTITY = {
    'node_id': 'master',
    'hostname': socket.gethostname(),
    'friendly_name': _CFG.get('master_name') or APP_NAME,
    'module': 'MPOMaster',
    'module_version': APP_VERSION,
    'version': APP_VERSION,
    'port': _CFG.get('port', DEFAULT_PORT),
}

import auth  # noqa: E402  (needs the master config above)

auth.init(app, DATA_DIR, node_info=_MASTER_IDENTITY, mode='master',
          sync_token=_CFG.get('sync_token', ''))
auth.set_users_changed_callback(_auto_push_users)
auth.set_nodes_normalizer(_normalize_node_assignment)

# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
# AUTO-UPDATER (same mechanism as the Node �?" reads updater.py from disk)
# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
import importlib  # noqa: E402

UPDATER_AVAILABLE = False
updater = None


def _load_updater_module():
    """Loads updater.py from disk (not frozen) so the updater can update itself."""
    global updater, UPDATER_AVAILABLE
    path = os.path.join(BASE_DIR, 'updater.py')
    if not os.path.exists(path):
        print(f'?? updater.py not found at {path} �?" auto-update disabled', flush=True)
        return
    try:
        spec = importlib.util.spec_from_file_location('updater', path)
        module = importlib.util.module_from_spec(spec)
        existing = sys.modules.get('updater')
        sys.modules['updater'] = module
        try:
            spec.loader.exec_module(module)
        finally:
            if existing is not None:
                sys.modules['updater'] = existing
            else:
                sys.modules.pop('updater', None)
        updater = module
        UPDATER_AVAILABLE = True
        version = module.get_local_version().get('version', '?')
        print(f'�o. Auto-updater loaded from disk (version {version})', flush=True)
    except Exception as e:
        print(f'�s��,? updater.py failed to load: {e}', flush=True)


_load_updater_module()


def _prepare_master_updater_settings():
    if not UPDATER_AVAILABLE or updater is None:
        return
    try:
        # Always switch to the Master settings file first. Checking the node
        # settings before this point could return early and make the Master
        # write its settings into updater_settings.json.
        updater.SETTINGS_FILE = 'master_updater_settings.json'
        updater.DEFAULT_SETTINGS['app_name'] = 'MPOMaster'
        updater.MASTER_MANIFEST_FILE = 'master-v2-version.json'

        current = updater.load_settings()
        changed = False
        if str(current.get('app_name', '') or '').strip() != 'MPOMaster':
            current['app_name'] = 'MPOMaster'
            changed = True
        if not str(current.get('manifest_url', '') or '').strip():
            current['manifest_url'] = (
                'https://raw.githubusercontent.com/Russ00028/superagent-updates/main/master-v2-version.json'
            )
            changed = True
        if not str(current.get('github_repo', '') or '').strip():
            current['github_repo'] = 'Russ00028/superagent-updates'
            changed = True
        if changed:
            updater.save_settings(current)
        print('Master updater using master_updater_settings.json', flush=True)
    except Exception as e:
        print(f'Master updater settings setup failed: {e}', flush=True)


_prepare_master_updater_settings()


# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
# AUTO-UPDATER ROUTES
#   GET  /api/update/status    �+' local version, settings, last check
#   POST /api/update/settings  �+' save update settings
#   POST /api/update/check     �+' check now
#   POST /api/update/apply     �+' install {kind: "code" | "full"}
# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
def _update_unavailable():
    return jsonify({'success': False, 'error': 'updater.py not found next to the app'}), 503


@app.route('/api/update/status', methods=['GET'])
def api_update_status():
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        return jsonify({'success': True, 'status': updater.get_status()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/update/settings', methods=['POST', 'OPTIONS'])
def api_update_settings():
    if request.method == 'OPTIONS':
        return '', 204
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        data = request.get_json(force=True, silent=True) or {}
        current = updater.load_settings()
        for key in (
            'enabled', 'app_name', 'manifest_url', 'github_repo', 'branch', 'github_token',
            'check_on_start', 'check_interval_hours', 'auto_download',
            'auto_apply_code', 'auto_apply_full', 'channel',
        ):
            if key in data:
                current[key] = data[key]
        current['app_name'] = 'MPOMaster'
        updater.save_settings(current)
        print('Update settings saved', flush=True)
        return jsonify({'success': True, 'settings': updater.public_settings()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/update/check', methods=['POST', 'OPTIONS'])
def api_update_check():
    if request.method == 'OPTIONS':
        return '', 204
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        result = updater.check_for_update()
        return jsonify({'success': bool(result.get('success')), 'result': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/update/start', methods=['POST', 'OPTIONS'])
def api_update_start():
    if request.method == 'OPTIONS':
        return '', 204
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        data = request.get_json(force=True, silent=True) or {}
        kind = str(data.get('kind') or 'auto').strip().lower()
        res = updater.start_update_job(kind=kind, force=bool(data.get('force')))
        code = 202 if res.get('success') else (409 if res.get('busy') else 400)
        return jsonify(res), code
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/update/progress', methods=['GET'])
def api_update_progress():
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        job_id = (request.args.get('job_id') or request.args.get('id') or '').strip() or None
        job = updater.get_update_job(job_id)
        if job_id and not job:
            return jsonify({'success': False, 'error': 'Update job not found'}), 404
        return jsonify({'success': True, 'job': job})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/restart', methods=['POST', 'OPTIONS'])
def api_restart():
    if request.method == 'OPTIONS':
        return '', 204
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        res = updater.restart_app()
        return jsonify(res), (200 if res.get('success') else 400)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/update/apply', methods=['POST', 'OPTIONS'])
def api_update_apply():
    if request.method == 'OPTIONS':
        return '', 204
    if not UPDATER_AVAILABLE:
        return _update_unavailable()
    try:
        data = request.get_json(force=True, silent=True) or {}
        kind = (data.get('kind') or 'code').lower()

        check = updater.check_for_update()
        if not check.get('success'):
            return jsonify({'success': False, 'error': check.get('error') or 'Update check failed'}), 400
        if not check.get('update_available') and kind == 'code' and not data.get('force'):
            return jsonify({'success': True, 'result': check, 'message': 'Already up to date'})

        info = updater.download_update(kind, manifest=check.get('manifest'))

        if kind == 'full':
            updater.apply_full_update(info['staging'])
            updater.record_installed_version(check.get('manifest', {}), full_applied=True)
            threading.Timer(2.0, lambda: os._exit(0)).start()
            return jsonify({'success': True, 'result': check,
                            'message': 'Restarting now to finish the full update…'})

        applied = updater.apply_code_update(info['staging'])
        updater.record_installed_version(check.get('manifest', {}))
        if not applied:
            warning = (' A full package is still required for this release.'
                       if check.get('full_required') else '')
            return jsonify({'success': True, 'result': check, 'applied': [],
                            'already_current': True, 'restart_recommended': False,
                            'message': 'Code files were already current.' + warning})
        restart_recommended = any(name in ('updater.py', 'auth.py') for name in applied)
        return jsonify({'success': True, 'result': check, 'applied': applied,
                        'restart_recommended': restart_recommended,
                        'message': 'Update installed. Restart the app if you updated updater.py or auth.py.'})
    except Exception as e:
        print(f'❌ Update failed: {e}', flush=True)
        return jsonify({'success': False, 'error': str(e)}), 500


# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
# DASHBOARD
# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
@app.route('/')
def dashboard():
    if not os.path.exists(DASHBOARD_PATH):
        return (f'<h2 style="font-family:sans-serif">{DASHBOARD_FILE} is missing</h2>'
                f'<p style="font-family:sans-serif">Put it next to MasterDashboard.py / exe.</p>'), 500
    return send_file(DASHBOARD_PATH)


# ── Open a Node already signed in (no second login) ─────────────────────────────
def _node_allowed(node: dict) -> bool:
    user = getattr(g, 'user', None) or {}
    allowed = user.get('nodes') or ['*']
    return (user.get('role') == 'admin' or '*' in allowed
            or str(node.get('node_id') or '') in [str(n) for n in allowed])


def _go_node_notice(title: str, detail: str, base: str = '') -> Response:
    link = ''
    if base:
        link = (f'<p><a href="{html.escape(base)}" target="_blank" rel="noopener">'
                'Open the Node directly</a></p>')
    page = ('<!doctype html><html><head><meta charset="utf-8">'
            f'<title>{html.escape(title)}</title></head>'
            '<body style="font-family:system-ui,Segoe UI,sans-serif;max-width:640px;'
            'margin:48px auto;padding:0 18px;line-height:1.55;color:#1f2937">'
            f'<h2>{html.escape(title)}</h2><p>{html.escape(detail)}</p>{link}</body></html>')
    return Response(page, mimetype='text/html')


def _request_is_lan() -> bool:
    if request.headers.get('Cf-Connecting-Ip') or request.headers.get('Cf-Ray'):
        return False
    host = (request.host or '').split(',', 1)[0].strip().lower()
    if host.startswith('['):
        hostname = host.split(']', 1)[0].strip('[]')
    else:
        hostname = host.rsplit(':', 1)[0] if host.count(':') == 1 else host
    if not hostname or hostname == 'localhost' or hostname.endswith(('.local', '.lan')):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.version == 4 and ip in ipaddress.ip_network('100.64.0.0/10'):
            return True
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        pass
    if '.' not in hostname:
        return True
    try:
        if hostname == socket.gethostname().lower():
            return True
    except Exception:
        pass
    return False


def _public_node_url(url: str, cloudflare_only: bool = False) -> str:
    url = _normalize_url(url)
    if not url.lower().startswith('https://'):
        return ''
    try:
        host = (urllib.parse.urlsplit(url).hostname or '').lower().strip('.')
    except Exception:
        return ''
    if not host:
        return ''
    if cloudflare_only and not host.endswith('.trycloudflare.com'):
        return ''
    return url


def _node_public_base(node: dict) -> str:
    cfg = load_config()
    for key in ('node_public_urls', 'public_urls'):
        overrides = cfg.get(key)
        if not isinstance(overrides, dict):
            continue
        for ident in (node.get('node_id'), node.get('hostname')):
            ident = str(ident or '').strip()
            if ident and overrides.get(ident):
                url = _public_node_url(overrides.get(ident))
                if url:
                    return url
    path = str(cfg.get('address_book_cache') or os.environ.get('MPO_ADDRESS_BOOK_CACHE') or '').strip()
    if not path:
        return ''
    book = _read_json(path, {})
    entries = book.get('nodes') if isinstance(book, dict) else None
    if not isinstance(entries, dict):
        return ''
    hostname = str(node.get('hostname') or '').strip().lower()
    keys = []
    try:
        local_host = socket.gethostname().strip().lower()
    except Exception:
        local_host = ''
    if hostname and hostname == local_host:
        keys.append('local:node')
    if hostname:
        keys.append('remote:' + hostname)
    lowered = {str(k).lower(): v for k, v in entries.items()}
    for key in keys:
        entry = lowered.get(key)
        if isinstance(entry, dict):
            url = _public_node_url(entry.get('url') or '', cloudflare_only=True)
            if url:
                return url
    return ''


@app.route('/go/node/<path:node_id>')
def go_node(node_id):
    node = _find_node(_load_nodes(), node_id=node_id)
    base = _normalize_url(node.get('url')) if node else ''
    if not node or not base:
        return Response('Node not found or has no URL.', 404)
    if not _node_allowed(node):
        return Response('This account is not assigned to that Node.', 403)
    public_base = ''
    if not _request_is_lan():
        public_base = _node_public_base(node)
        if not public_base:
            return _go_node_notice(
                'Remote link not ready',
                f'{_node_display_name(node)} is being opened from the internet, but its '
                'Cloudflare tunnel link is not in the address book yet. Start MPO Node '
                'Tunnel on that PC, wait a few minutes for the link to appear, then try again.')
    browser_base = public_base or base
    user = getattr(g, 'user', None) or {}
    ticket = auth.make_sso_ticket(str(user.get('username') or ''))
    if not ticket:
        return Response('Cannot sign you in on the Node: the Master has no sync token.', 500)
    cfg = load_config()
    token = str(cfg.get('sync_token') or '')
    timeout = max(1.5, min(3.0, float(cfg.get('request_timeout_sec') or 4)))
    try:
        info = _http_json(base + '/api/node/info', timeout=timeout)
    except Exception as e:
        return _go_node_notice('Node is not reachable',
                               f'{base} did not answer ({e}). Check that the Node is running '
                               'and its URL is correct.', browser_base)
    caps = [str(c) for c in (info.get('capabilities') or [])] if isinstance(info, dict) else []
    if not isinstance(info, dict) or info.get('_http_status') or 'sso' not in caps:
        return _go_node_notice('Node needs an update',
                               'This Node is running an older build without one-click Master '
                               'sign-in. Update the Node, then open it from the Master again.', browser_base)
    try:
        st = _http_json(base + '/api/sync/status', token=token, timeout=timeout)
    except Exception as e:
        return _go_node_notice('Node is not reachable',
                               f'{base} did not answer ({e}).', browser_base)
    if not isinstance(st, dict) or st.get('_http_status'):
        if isinstance(st, dict) and st.get('_http_status') == 403:
            return _go_node_notice('Sync token mismatch',
                                   "This Node's sync_token does not match the Master's. Put the "
                                   'same token in node_config.json on the Node and try again.', browser_base)
        return _go_node_notice('Cannot check Node sign-in',
                               'The Node did not accept the single sign-on check. Make sure the '
                               'Node is updated and reachable.', browser_base)
    nxt = request.args.get('next', '/') or '/'
    if not nxt.startswith('/') or nxt.startswith('//'):
        nxt = '/'
    auth.log_action(f'Opened Node {_node_display_name(node)} from the Master',
                    target_node=str(node.get('node_id') or ''))
    return redirect(f"{browser_base}/sso?t={urllib.parse.quote(ticket)}&next={urllib.parse.quote(nxt)}")


# ── Screenshot viewer: search every Node, show the images here ─────────────────
# A Node serves screenshots from its main flow and from each flow blueprint.
_SS_FLOWS = ('', '/markisa', '/qqdewa', '/macan')
_SS_MAX_BYTES = 15 * 1024 * 1024


def _ss_nodes(node_filter: str = ''):
    out = []
    for n in _load_nodes():
        if not _normalize_url(n.get('url')) or not _node_allowed(n):
            continue
        if node_filter and str(n.get('node_id') or '') != node_filter:
            continue
        out.append(n)
    return out


@app.route('/api/master/screenshots/list')
def master_screenshots_list():
    """Folder browser: every Node's screenshot folders in one list."""
    cfg = load_config()
    token = cfg.get('sync_token', '')
    timeout = max(8, int(cfg.get('request_timeout_sec') or 4) * 2)
    nodes = _ss_nodes(str(request.args.get('node') or ''))
    jobs = [(n, flow) for n in nodes for flow in _SS_FLOWS]
    folders, node_status = [], {}

    def work(n, flow):
        try:
            res = _http_json(_normalize_url(n.get('url')) + flow + '/api/screenshots/list',
                             token=token, timeout=timeout)
        except Exception:
            res = {'success': False, 'error': 'offline', '_http_status': 0}
        return n, flow, res

    if jobs:
        with ThreadPoolExecutor(max_workers=min(16, len(jobs))) as pool:
            for fut in as_completed([pool.submit(work, n, f) for n, f in jobs]):
                try:
                    n, flow, res = fut.result()
                except Exception:
                    continue
                nid = str(n.get('node_id') or '')
                st = node_status.setdefault(nid, {'node_id': nid, 'name': _node_display_name(n),
                                                  'ok': False, 'error': ''})
                # a Node answers with a plain list of {site, images, count}
                items = res if isinstance(res, list) else None
                if items is None:
                    if flow == '' and not st['ok']:
                        st['error'] = str(res.get('error') or res.get('_http_status') or '')[:120] if isinstance(res, dict) else ''
                    continue
                st['ok'] = True
                for it in items:
                    imgs = []
                    for im in (it.get('images') or [])[:100]:
                        url = str(im.get('url') or '')
                        if not url.startswith('/api/screenshots'):
                            continue
                        imgs.append({'name': im.get('name', ''), 'size': im.get('size', 0),
                                     'modified': im.get('modified') or 0,
                                     'src': '/api/master/screenshots/image?node=' + urllib.parse.quote(nid)
                                            + '&p=' + urllib.parse.quote(flow + url, safe='')})
                    if imgs:
                        folders.append({'node_id': nid, 'node': _node_display_name(n),
                                        'flow': flow.strip('/') or 'main', 'site': it.get('site', ''),
                                        'count': it.get('count', len(imgs)), 'images': imgs})
    folders.sort(key=lambda f: (f['node'], f['flow'], f['site']))
    return jsonify({'success': True, 'folders': folders, 'nodes': list(node_status.values())})


@app.route('/api/master/screenshots/search')
def master_screenshots_search():
    q = (request.args.get('q') or '').strip()
    if len(q) < 3:
        return jsonify({'success': False, 'error': 'Type at least 3 characters'}), 400
    cfg = load_config()
    token = cfg.get('sync_token', '')
    timeout = max(6, int(cfg.get('request_timeout_sec') or 4) * 2)
    nodes = _ss_nodes(str(request.args.get('node') or ''))
    jobs = [(n, flow) for n in nodes for flow in _SS_FLOWS]
    results, node_status = [], {}

    def work(n, flow):
        base = _normalize_url(n.get('url'))
        try:
            res = _http_json(f"{base}{flow}/api/screenshots/search?q={urllib.parse.quote(q)}",
                             token=token, timeout=timeout)
        except Exception as e:
            res = {'success': False, 'error': 'offline' if flow == '' else '', '_http_status': 0}
        return n, flow, res

    if jobs:
        with ThreadPoolExecutor(max_workers=min(16, len(jobs))) as pool:
            futures = [pool.submit(work, n, f) for n, f in jobs]
            for fut in as_completed(futures):
                try:
                    n, flow, res = fut.result()
                except Exception as e:
                    continue
                nid = str(n.get('node_id') or '')
                st = node_status.setdefault(nid, {'node_id': nid, 'name': _node_display_name(n),
                                                  'ok': False, 'count': 0, 'error': ''})
                if res.get('success') and isinstance(res.get('results'), list):
                    st['ok'] = True
                    for r in res['results']:
                        url = str(r.get('url') or '')
                        if not url.startswith('/api/screenshots'):
                            continue
                        st['count'] += 1
                        results.append({
                            'node_id': nid, 'node': _node_display_name(n),
                            'flow': flow.strip('/') or 'main',
                            'name': r.get('name', ''), 'folder': r.get('folder_label') or r.get('folder') or '',
                            'size': r.get('size', 0), 'mtime': r.get('mtime') or 0,
                            'src': '/api/master/screenshots/image?node=' + urllib.parse.quote(nid)
                                   + '&p=' + urllib.parse.quote(flow + url, safe=''),
                        })
                elif flow == '' and not st['ok']:
                    st['error'] = str(res.get('error') or res.get('_http_status') or '')[:120]
    results.sort(key=lambda r: (r['mtime'] or 0, r['name']), reverse=True)
    auth.log_action(f'Screenshot search "{q[:40]}" across {len(nodes)} node(s): {len(results)} found')
    return jsonify({'success': True, 'query': q, 'count': len(results),
                    'results': results[:300], 'truncated': len(results) > 300,
                    'nodes': list(node_status.values())})


@app.route('/api/master/screenshots/image')
def master_screenshots_image():
    nid = str(request.args.get('node') or '')
    path = urllib.parse.unquote(str(request.args.get('p') or ''))
    node = _find_node(_load_nodes(), node_id=nid)
    parts = (path + '/' + urllib.parse.unquote(path)).replace('\\', '/').split('/')
    ok_prefix = any(path.startswith(f + '/api/screenshots/') or path.startswith(f + '/api/screenshots_thumb/')
                    for f in _SS_FLOWS)
    if (not node or not _node_allowed(node) or not ok_prefix or '..' in parts
            or '://' in path or not path.startswith('/')):
        return Response('Not allowed', 403)
    req = urllib.request.Request(_normalize_url(node.get('url')) + urllib.parse.quote(path, safe="/%:@"),
                                 headers={'X-Master-Token': load_config().get('sync_token', ''),
                                          'User-Agent': f'MpoplayMaster/{APP_VERSION}'})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = resp.read(_SS_MAX_BYTES + 1)
            if len(data) > _SS_MAX_BYTES:
                return Response('Image too large', 413)
            ctype = resp.headers.get('Content-Type', 'image/png')
            if not ctype.lower().startswith('image/'):
                return Response('Not an image', 415)
    except urllib.error.HTTPError as e:
        return Response('Screenshot not found on the Node' if e.code == 404 else 'Node error', e.code)
    except Exception as e:
        return Response(f'Node unreachable: {e}', 502)
    out = Response(data, mimetype=ctype)
    out.headers['Cache-Control'] = 'private, max-age=3600'
    return out


@app.route('/api/master/overview')
def master_overview():
    try:
        force = str(request.args.get('force') or '').lower() in ('1', 'true', 'yes')
        return jsonify(poll_all_nodes(force=force))
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/master/discover', methods=['POST', 'OPTIONS'])
def master_discover():
    if request.method == 'OPTIONS':
        return '', 204
    try:
        return jsonify(discover_nodes())
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/master/nodes/add', methods=['POST', 'OPTIONS'])
def master_nodes_add():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    url = _normalize_url(data.get('url'))
    if not url:
        return jsonify({'success': False, 'error': 'Node URL is required, e.g. http://192.168.1.20:9090'}), 400
    cfg = load_config()
    info = {}
    try:
        info = _http_json(url + '/api/node/info', token=cfg.get('sync_token', ''),
                          timeout=cfg.get('request_timeout_sec', 4))
        if isinstance(info, dict) and info.get('success') is False:
            info = {}
    except Exception:
        info = {}
    node_id = str(info.get('node_id') or '').strip()
    if not node_id:
        node_id = 'url-' + hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]
    entry = {
        'node_id': node_id,
        'friendly_name': info.get('friendly_name') or info.get('hostname') or url,
        'alias': str(data.get('name') or '').strip()[:80],
        'hostname': info.get('hostname', ''),
        'url': url,
        'port': info.get('port', 9090),
        'module': info.get('module', ''),
        'module_version': info.get('module_version', ''),
        'version': info.get('version', ''),
        'added_at': _now(),
        'last_registered': _now(),
        'source': 'manual',
    }
    nodes = _load_nodes()
    old = _find_node(nodes, node_id=node_id, url=url)
    if old:
        updates = {k: v for k, v in entry.items() if v not in ('', None)}
        old.update(updates)
        entry = old
    else:
        nodes.append(entry)
    _save_nodes(nodes)
    return jsonify({'success': True, 'node': entry, 'discovered': bool(info)})


@app.route('/api/master/nodes/remove', methods=['POST', 'OPTIONS'])
def master_nodes_remove():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    node_id = str(data.get('node_id') or '').strip()
    url = _normalize_url(data.get('url'))
    nodes = _load_nodes()
    kept = [n for n in nodes
            if not ((node_id and str(n.get('node_id') or '') == node_id)
                    or (url and _normalize_url(n.get('url')) == url))]
    _save_nodes(kept)
    return jsonify({'success': True, 'removed': len(nodes) - len(kept)})


@app.route('/api/master/nodes/rename', methods=['POST', 'OPTIONS'])
def master_nodes_rename():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    node_id = str(data.get('node_id') or '').strip()
    name = str(data.get('name') or '').strip()
    if not node_id:
        return jsonify({'success': False, 'error': 'Node ID is required'}), 400
    if not name:
        return jsonify({'success': False, 'error': 'Name is required'}), 400
    if len(name) > 80:
        name = name[:80]
    nodes = _load_nodes()
    node = _find_node(nodes, node_id=node_id)
    if not node:
        return jsonify({'success': False, 'error': 'Node not found'}), 404
    # A rename is an alias only; never change the Node's real name.
    if name:
        node['alias'] = name
    else:
        node.pop('alias', None)
    _save_nodes(nodes)
    node = dict(node)
    node['display_name'] = _node_display_name(node)
    return jsonify({'success': True, 'node': node})


@app.route('/api/master/nodes/test', methods=['POST', 'OPTIONS'])
def master_nodes_test():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    url = _normalize_url(data.get('url'))
    node = _find_node(_load_nodes(), node_id=data.get('node_id'), url=url)
    if node:
        url = _normalize_url(node.get('url'))
    if not url:
        return jsonify({'success': False, 'error': 'Node URL is required'}), 400
    probe = _poll_node({'node_id': data.get('node_id', ''),
                        'friendly_name': (node or {}).get('friendly_name', ''),
                        'hostname': (node or {}).get('hostname', ''),
                        'alias': (node or {}).get('alias', '') or data.get('name', ''),
                        'url': url},
                       cfg.get('sync_token', ''), cfg.get('request_timeout_sec', 4))
    return jsonify({'success': bool(probe.get('online')), 'node': probe,
                    'error': probe.get('error', '')})


@app.route('/api/master/nodes/command', methods=['POST', 'OPTIONS'])
def master_nodes_command():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    node = _find_node(_load_nodes(), node_id=data.get('node_id'), url=data.get('url'))
    if not node:
        return jsonify({'success': False, 'error': 'Node not found in the registry'}), 404
    user = getattr(g, 'user', None) or {}
    allowed_nodes = user.get('nodes') or ['*']
    if user.get('role') != 'admin' and '*' not in allowed_nodes and str(node.get('node_id') or '') not in [str(n) for n in allowed_nodes]:
        return jsonify({'success': False, 'error': 'This account is not assigned to that Node'}), 403
    base = _normalize_url(node.get('url'))
    if not base:
        return jsonify({'success': False, 'error': 'Node has no URL'}), 400
    command = str(data.get('command') or '').strip()
    if not command:
        return jsonify({'success': False, 'error': 'command is required'}), 400
    payload = {'command': command}
    if command == 'set_queue_paused':
        payload['paused'] = bool(data.get('paused'))
    cfg = load_config()
    try:
        res = _http_json(base + '/api/node/command', method='POST', data=payload,
                         token=cfg.get('sync_token', ''),
                         timeout=max(8, int(cfg.get('request_timeout_sec') or 4) * 2))
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 502
    auth.log_action(f'Master command {command} -> {_node_display_name(node)}',
                    target_node=str(node.get('node_id') or ''), ok=bool(res.get('success')))
    return jsonify(res)


@app.route('/api/master/legacy/bootstrap/<token>/version.json', methods=['GET'])
def master_legacy_bootstrap_manifest(token):
    info = _get_legacy_bootstrap(token)
    if not info:
        return jsonify({'success': False, 'error': 'Unknown or expired bootstrap token'}), 404
    resp = jsonify(info['manifest'])
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/master/legacy/bootstrap/<token>/<artifact>.zip', methods=['GET'])
def master_legacy_bootstrap_zip(token, artifact):
    if artifact not in ('code', 'full'):
        return jsonify({'success': False, 'error': 'Artifact not found'}), 404
    info = _get_legacy_bootstrap(token)
    if not info:
        return jsonify({'success': False, 'error': 'Unknown or expired bootstrap token'}), 404
    data = info.get(artifact + '_zip') or b''
    return Response(data, mimetype='application/zip', headers={
        'Cache-Control': 'no-store',
        'Content-Disposition': f'attachment; filename="superagent-bootstrap-{artifact}.zip"',
        'Content-Length': str(len(data)),
    })


@app.route('/api/master/nodes/update', methods=['POST', 'OPTIONS'])
def master_nodes_update():
    """Check, start, watch or restart an update on one connected Node.

    Body: {node_id, action: 'check' | 'start' | 'progress' | 'restart',
           kind: 'auto' | 'code' | 'full', job_id}
    Old Nodes without the async job API fall back to the blocking apply route.
    """
    if request.method == 'OPTIONS':
        return '', 204
    user = getattr(g, 'user', None) or {}
    if user.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Admin only'}), 403
    data = request.get_json(force=True, silent=True) or {}
    node = _find_node(_load_nodes(), node_id=data.get('node_id'), url=data.get('url'))
    if not node:
        return jsonify({'success': False, 'error': 'Node not found in the registry'}), 404
    base = _normalize_url(node.get('url'))
    if not base:
        return jsonify({'success': False, 'error': 'Node has no URL'}), 400
    action = str(data.get('action') or 'check').strip().lower()
    kind = str(data.get('kind') or 'auto').strip().lower()
    if kind not in ('auto', 'code', 'full'):
        return jsonify({'success': False, 'error': "kind must be 'auto', 'code' or 'full'"}), 400
    if action == 'apply':
        action = 'start'
    node_label = _node_display_name(node)
    node_key = str(node.get('node_id') or '')
    cfg = load_config()
    token = cfg.get('sync_token', '')

    def _node_status(timeout=3.0):
        try:
            st = _http_json(base + '/api/update/status', token=token, timeout=timeout)
            if isinstance(st, dict) and st.get('success'):
                return st.get('status') or {}
        except Exception:
            pass
        return None

    def _legacy_start(effective_kind):
        info = _http_json(base + '/api/update/apply', method='POST',
                          data={'kind': effective_kind}, token=token,
                          timeout=900 if effective_kind == 'full' else 300)
        if not isinstance(info, dict):
            info = {'success': False, 'error': 'Invalid response from Node'}
        if info.get('success'):
            restarting = bool(info.get('restarting') or ('restarting' in str(info.get('message', '')).lower()))
            if effective_kind == 'full':
                restarting = True
            job = {
                'job_id': 'legacy-' + uuid.uuid4().hex[:10],
                'state': 'restarting' if restarting else 'done',
                'phase': 'restarting' if restarting else 'done',
                'progress': 100,
                'effective_kind': effective_kind,
                'message': info.get('message') or 'Update installed.',
                'applied': info.get('applied') or [],
                'restarting': restarting,
                'restart_required': bool(info.get('restart_recommended')) and not restarting,
                'already_current': bool(info.get('already_current')),
                'legacy': True,
                'finished_at': _now() if not restarting else None,
            }
            return {'success': True, 'legacy': True, 'job': job, 'job_id': job['job_id'],
                    'result': info.get('result')}
        return {'success': False, 'legacy': True, 'error': info.get('error') or 'Update failed',
                'result': info.get('result')}

    if action == 'check':
        try:
            res = _http_json(base + '/api/update/check', method='POST', data={},
                             token=token, timeout=60)
            status = _node_status(timeout=2.0)
            if isinstance(res, dict) and isinstance(status, dict):
                res['node_capabilities'] = status.get('capabilities') or {}
                res['updater_available'] = True
            elif isinstance(res, dict) and status is None:
                res['updater_available'] = False
        except Exception as e:
            auth.log_action(f'Master update check failed -> {node_label}: {e}',
                            target_node=node_key, ok=False)
            return jsonify({'success': False, 'error': str(e)}), 502
        auth.log_action(f'Master update check -> {node_label}',
                        target_node=node_key, ok=bool(res.get('success')))
        return jsonify(res)

    if action == 'start':
        try:
            status = _node_status(timeout=3.0)
            caps = (status or {}).get('capabilities') or {}
            if caps.get('job_api'):
                res = _http_json(base + '/api/update/start', method='POST',
                                 data={'kind': kind, 'force': bool(data.get('force'))},
                                 token=token, timeout=90)
                auth.log_action(f'Master {kind} update start -> {node_label}',
                                target_node=node_key, ok=bool(res.get('success')))
                return jsonify(res), (202 if res.get('success') else 400)
            # Older Node: run the blocking check/apply path and synthesize a job.
            chk = _http_json(base + '/api/update/check', method='POST', data={},
                             token=token, timeout=60)
            if not isinstance(chk, dict) or not chk.get('success'):
                err = (chk or {}).get('error') or 'Update check failed on the Node'
                return jsonify({'success': False, 'error': err, 'legacy': True}), 502
            result = chk.get('result') or {}
            if not result.get('update_available') and not data.get('force'):
                job = {
                    'job_id': 'legacy-' + uuid.uuid4().hex[:10],
                    'state': 'done', 'phase': 'up_to_date', 'progress': 100,
                    'message': 'Already up to date.', 'already_current': True,
                    'restarting': False, 'legacy': True, 'finished_at': _now(),
                }
                return jsonify({'success': True, 'legacy': True, 'job': job,
                                'job_id': job['job_id'], 'result': result}), 200
            node_version = str(((status or {}).get('local') or {}).get('version')
                               or result.get('local_version') or '')
            if node_version and _ver_tuple(node_version) < (2, 6, 1):
                out = _start_legacy_bootstrap(node, base, token, status, result)
                auth.log_action(f'Master legacy bootstrap -> {node_label}',
                                target_node=node_key, ok=bool(out.get('success')))
                return jsonify(out), (200 if out.get('success') else 502)
            if kind == 'auto':
                effective_kind = _effective_legacy_kind(result)
            else:
                effective_kind = kind
            if effective_kind not in ('code', 'full'):
                effective_kind = 'code'
            try:
                out = _legacy_start(effective_kind)
                if (not out.get('success') and kind == 'auto' and effective_kind == 'code'
                        and isinstance(status, dict) and not status.get('capabilities', {}).get('job_api')):
                    fallback = _legacy_start('full')
                    if fallback.get('success'):
                        fallback['fallback_reason'] = out.get('error') or 'Code update failed'
                        out = fallback
            except Exception as e:
                if effective_kind == 'full':
                    job = {'job_id': 'legacy-' + uuid.uuid4().hex[:10],
                           'state': 'restarting', 'phase': 'restarting', 'progress': 100,
                           'effective_kind': 'full', 'restarting': True, 'legacy': True,
                           'message': 'Full update installed; Node is restarting.'}
                    auth.log_action(f'Master full update -> {node_label} (connection dropped)',
                                    target_node=node_key, ok=True)
                    return jsonify({'success': True, 'restarting': True, 'legacy': True,
                                    'job': job, 'job_id': job['job_id']})
                out = {'success': False, 'error': str(e), 'legacy': True}
            auth.log_action(f'Master {kind} update start -> {node_label}',
                            target_node=node_key, ok=bool(out.get('success')))
            if out.get('success'):
                return jsonify(out), 200
            return jsonify(out), 502
        except Exception as e:
            auth.log_action(f'Master update start failed -> {node_label}: {e}',
                            target_node=node_key, ok=False)
            return jsonify({'success': False, 'error': str(e)}), 502

    if action == 'progress':
        job_id = str(data.get('job_id') or '').strip()
        if not job_id:
            return jsonify({'success': False, 'error': 'job_id is required'}), 400
        try:
            res = _http_json(base + '/api/update/progress?job_id=' + urllib.parse.quote(job_id),
                             token=token, timeout=10)
        except Exception as e:
            return jsonify({'success': False, 'error': str(e), 'unreachable': True}), 502
        if res.get('_http_status') == 404:
            return jsonify({'success': False, 'error': 'Node does not support update progress',
                            'legacy_unsupported': True}), 404
        return jsonify(res)

    if action == 'restart':
        try:
            res = _http_json(base + '/api/restart', method='POST', data={},
                             token=token, timeout=15)
        except Exception as e:
            auth.log_action(f'Master restart -> {node_label} (connection dropped)',
                            target_node=node_key, ok=True)
            return jsonify({'success': True, 'restarting': True,
                            'message': f'{node_label} is restarting.'})
        auth.log_action(f'Master restart -> {node_label}',
                        target_node=node_key, ok=bool(res.get('success')))
        return jsonify(res)

    return jsonify({'success': False, 'error': 'action must be check, start, progress or restart'}), 400


@app.route('/api/master/users/push', methods=['POST', 'OPTIONS'])
def master_users_push():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    node_ids = data.get('node_ids')
    if isinstance(node_ids, str):
        node_ids = [x.strip() for x in node_ids.split(',') if x.strip()]
    result = push_users_to_nodes(auth.export_users_for_sync(), node_ids)
    failed = int(result.get('failed') or 0)
    if failed:
        details = []
        for item in result.get('results') or []:
            if item.get('ok'):
                continue
            name = item.get('name') or item.get('node_id') or 'Node'
            details.append(f"{name}: {item.get('error') or 'push failed'}")
        result['success'] = False
        result['error'] = f"User sync failed for {failed} Node(s): " + '; '.join(details)[:600]
        return jsonify(result), 502
    result['success'] = True
    return jsonify(result)


@app.route('/api/master/node-config')
def master_node_config():
    """Download a ready-to-copy node_config.json for a fresh Node.

    It contains no node_id, so every PC creates its own unique identity while
    sharing the Master URL and sync token.
    """
    user = getattr(g, 'user', None) or {}
    if user.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Admin only'}), 403
    cfg = load_config()
    payload = {
        'master_url': f'http://{_local_ip()}:{cfg.get("port", DEFAULT_PORT)}',
        'sync_token': cfg.get('sync_token', ''),
        'bind_to_hostname': True,
        'enabled': True,
        'sync_interval_sec': 300,
    }
    return Response(json.dumps(payload, indent=2), mimetype='application/json',
                    headers={'Content-Disposition': 'attachment; filename=node_config.json'})


@app.route('/api/master/config', methods=['GET', 'POST'])
def master_config_api():
    cfg = load_config()
    user = getattr(g, 'user', None) or {}
    if request.method == 'GET':
        is_admin = user.get('role') == 'admin'
        return jsonify({
            'success': True,
            'master_name': cfg.get('master_name', APP_NAME),
            'port': cfg.get('port', DEFAULT_PORT),
            'poll_interval_sec': cfg.get('poll_interval_sec', 5),
            'request_timeout_sec': cfg.get('request_timeout_sec', 4),
            'auto_register': bool(cfg.get('auto_register', True)),
            'auto_discover': bool(cfg.get('auto_discover', True)),
            'discover_interval_sec': cfg.get('discover_interval_sec', 120),
            'sync_token_set': bool(cfg.get('sync_token')),
            'sync_token': cfg.get('sync_token', '') if is_admin else '',
            'master_url': f'http://{_local_ip()}:{cfg.get("port", DEFAULT_PORT)}',
            'node_count': len(_load_nodes()),
        })
    if user.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Admin only'}), 403
    data = request.get_json(force=True, silent=True) or {}
    if data.get('master_name'):
        cfg['master_name'] = str(data['master_name']).strip()[:60]
    for key, low, high in (('poll_interval_sec', 2, 60),
                           ('request_timeout_sec', 1, 30)):
        if data.get(key) is not None:
            try:
                cfg[key] = min(high, max(low, int(data[key])))
            except Exception:
                pass
    if data.get('auto_register') is not None:
        cfg['auto_register'] = bool(data['auto_register'])
    if data.get('auto_discover') is not None:
        cfg['auto_discover'] = bool(data['auto_discover'])
    if data.get('discover_interval_sec') is not None:
        try:
            cfg['discover_interval_sec'] = min(3600, max(30, int(data['discover_interval_sec'])))
        except Exception:
            pass
    new_token = str(data.get('sync_token') or '').strip()
    if new_token and new_token != cfg.get('sync_token'):
        cfg['sync_token'] = new_token
    save_config(cfg)
    auth.set_sync_token(cfg.get('sync_token', ''))
    return jsonify({'success': True, 'message': 'Master settings saved',
                    'poll_interval_sec': cfg.get('poll_interval_sec'),
                    'request_timeout_sec': cfg.get('request_timeout_sec')})


# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?
# NODE REGISTRATION (Nodes call this every sync interval)
# �?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?�?


# ===============================================================================
# PHASE 2 & 3: MONITORING & PERFORMANCE ENDPOINTS
# ===============================================================================

@app.route('/api/master/health')
def master_health():
    """Master health check with optional detailed diagnostics."""
    try:
        detailed = request.args.get('detailed', '').lower() in ('true', '1', 'yes')
        
        if health_checker and detailed:
            # Full health diagnostics with Master-specific config
            master_config = {
                'database_path': None,  # Master has no main database
                'required_files': [
                    os.path.join(DATA_DIR, 'flask_secret.key'),
                    NODES_PATH
                ],
                'encryption_key_path': os.path.join(DATA_DIR, 'flask_secret.key')
            }
            health_data = health_checker.perform_full_check(master_config)
            return jsonify({
                'success': True,
                'status': 'healthy' if health_data.get('overall_healthy') else 'degraded',
                'timestamp': _now(),
                'master_name': load_config().get('master_name', APP_NAME),
                'diagnostics': health_data
            })
        else:
            # Basic health check
            nodes = _load_nodes()
            return jsonify({
                'success': True,
                'status': 'healthy',
                'timestamp': _now(),
                'master_name': load_config().get('master_name', APP_NAME),
                'nodes_count': len(nodes),
                'uptime_check': 'ok'
            })
    except Exception as e:
        return jsonify({
            'success': False,
            'status': 'error',
            'error': str(e),
            'timestamp': _now()
        }), 500


@app.route('/api/master/performance')
def master_performance():
    """Master performance metrics."""
    if not performance_monitor:
        return jsonify({'success': False, 'error': 'Performance monitoring not available'}), 503
    
    try:
        stats = performance_monitor.get_stats()
        bottlenecks = performance_monitor.get_bottlenecks(threshold_ms=500)
        
        return jsonify({
            'success': True,
            'timestamp': _now(),
            'performance': {
                'timing_stats': stats,
                'bottlenecks': bottlenecks,
                'monitored_operations': performance_monitor.get_operation_count()
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/master/memory')
def master_memory():
    """Master memory usage and optimization status."""
    if not memory_optimizer:
        return jsonify({'success': False, 'error': 'Memory optimizer not available'}), 503
    
    try:
        stats = memory_optimizer.get_stats()
        return jsonify({
            'success': True,
            'timestamp': _now(),
            'memory': stats
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/master/memory/optimize', methods=['POST', 'OPTIONS'])
def master_memory_optimize():
    """Trigger manual memory optimization."""
    if request.method == 'OPTIONS':
        return '', 204
    
    if not memory_optimizer:
        return jsonify({'success': False, 'error': 'Memory optimizer not available'}), 503
    
    try:
        before = memory_optimizer.get_stats()
        memory_optimizer.optimize()
        after = memory_optimizer.get_stats()
        
        return jsonify({
            'success': True,
            'timestamp': _now(),
            'memory_freed_mb': round(before['rss_mb'] - after['rss_mb'], 2),
            'before': before,
            'after': after
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/master/register', methods=['POST', 'OPTIONS'])
def master_register():
    if request.method == 'OPTIONS':
        return '', 204
    data = request.get_json(force=True, silent=True) or {}
    token = (request.headers.get('X-Master-Token')
             or request.headers.get('X-Node-Token')
             or data.get('token') or request.args.get('token', ''))
    if not _token_ok(token):
        return jsonify({'success': False, 'error': 'Invalid sync token'}), 401
    cfg = load_config()
    if not cfg.get('auto_register', True):
        return jsonify({'success': True, 'message': 'Auto-register is off'})
    node = data.get('node') if isinstance(data.get('node'), dict) else {}
    node_id = str(node.get('node_id') or '').strip()
    if not node_id:
        return jsonify({'success': False, 'error': 'node.node_id is required'}), 400
    url = _normalize_url(data.get('url'))
    if not url:
        port = int(node.get('port') or 9090)
        host = str(node.get('hostname') or '').strip()
        if host:
            url = f'http://{host}:{port}'
    entry = dict(node)
    entry.update({
        'node_id': node_id,
        'url': url,
        'last_registered': _now(),
        'last_seen': _now(),
        'source': 'auto',
    })
    entry.pop('sync_token', None)
    for key in ('public_url', 'public_urls', 'node_public_urls'):
        entry.pop(key, None)
    nodes = _load_nodes()
    old = _find_node(nodes, node_id=node_id, url=url)
    if old:
        # Keep the Master-owned alias. A node may update its real identity, but
        # must never overwrite the alias shown by the dashboard.
        reported_name = str(entry.get('friendly_name') or '').strip()
        if reported_name:
            entry['reported_name'] = reported_name
        entry.pop('alias', None)
        old.update(entry)
        entry = old
    else:
        entry.setdefault('added_at', _now())
        nodes.append(entry)
    _save_nodes(nodes)
    return jsonify({'success': True, 'node_id': node_id,
                    'master_name': cfg.get('master_name', APP_NAME)})


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith('/api/'):
        return jsonify({'success': False, 'error': 'Not found'}), 404
    return 'Not found', 404


@app.errorhandler(500)
def internal_error(e):
    """Handle internal server errors."""
    return jsonify({
        'success': False,
        'error': 'Internal server error',
        'message': str(e) if app.debug else 'An unexpected error occurred'
    }), 500


@app.errorhandler(400)
def bad_request(e):
    """Handle bad requests."""
    return jsonify({
        'success': False,
        'error': 'Bad request',
        'message': str(e)
    }), 400


@app.errorhandler(403)
def forbidden(e):
    """Handle forbidden access."""
    return jsonify({
        'success': False,
        'error': 'Forbidden',
        'message': 'You do not have permission to access this resource'
    }), 403


@app.errorhandler(429)
def rate_limit_exceeded(e):
    """Handle rate limit errors."""
    return jsonify({
        'success': False,
        'error': 'Rate limit exceeded',
        'message': 'Too many requests. Please slow down.'
    }), 429


@app.errorhandler(Exception)
def handle_exception(e):
    """Catch-all error handler for unexpected exceptions."""
    # Log the error (you can enhance this with proper logging)
    print(f"Unhandled exception: {type(e).__name__}: {str(e)}", flush=True)
    
    return jsonify({
        'success': False,
        'error': 'Server error',
        'message': str(e) if app.debug else 'An unexpected error occurred'
    }), 500


def main():
    cfg = load_config()
    port = int(os.environ.get('MPOPLAY_MASTER_PORT') or cfg.get('port') or DEFAULT_PORT)
    # Updates are manual only �?" they run when the admin presses a button.
    threading.Thread(target=_discovery_loop, daemon=True, name='master-discovery').start()
    if cfg.get('auto_discover', True):
        print(f"  Auto-discovery: ON (LAN scan every {cfg.get('discover_interval_sec', 120)}s)", flush=True)
    print('=' * 68, flush=True)
    print(f'  {APP_NAME} {APP_VERSION}', flush=True)
    print(f'  Dashboard : http://{_local_ip()}:{port}', flush=True)
    print(f'  Nodes     : {len(_load_nodes())} registered', flush=True)
    print(f'  Data      : {DATA_DIR}', flush=True)
    print('  This PC does NOT run transactions. It only monitors/controls Nodes.', flush=True)
    print('=' * 68 + '\n', flush=True)
    app.run(host='0.0.0.0', port=port, threaded=True, debug=False, use_reloader=False)


if __name__ == '__main__':
    main()