# =============================================================================
# node_identity.py - STABLE IDENTITY FOR ONE MPOPLAY LOCAL NODE
#
#   Every PC that runs Mpobot.py is a Node. This module creates and preserves:
#     node_id, hostname, friendly_name, module, version, registered_at
#   in node_config.json next to Mpobot.py / the exe.
#
#   node_config.json also carries the optional Master connection settings:
#     master_url, sync_token, sync_interval_sec
#
#   Important: node_config.json may be shipped with the installer. If the same
#   file is copied to another PC, the hostname check below gives that PC a new
#   unique node_id, while keeping the shared sync token and master_url.
# =============================================================================
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import uuid
from datetime import datetime

LOCK = threading.RLock()
CONFIG_FILE = 'node_config.json'
MODULE_FILE = 'module_config.json'
VERSION_FILE = 'version.json'

_CONFIG: dict = {}
_RUNTIME = {
    'started_at': time.time(),
    'started_iso': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    'last_heartbeat': '',
    'last_heartbeat_ts': 0.0,
}


def base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _read_json(path: str, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _write_json(path: str, data: dict):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _new_node_id() -> str:
    return 'node-' + uuid.uuid4().hex[:12]


def _config_file(root: str, name: str) -> str:
    """Prefer <root>/config/<name> (reorganized layout) over <root>/<name>."""
    candidate = os.path.join(root, 'config', name)
    if os.path.exists(candidate):
        return candidate
    return os.path.join(root, name)


def _version_path(root: str, name: str) -> str:
    """Root version.json is authoritative (updater writes it); config copy is legacy fallback."""
    root_path = os.path.join(root, name)
    if os.path.exists(root_path):
        return root_path
    return _config_file(root, name)


def _module_info(root: str) -> dict:
    cfg = _read_json(_config_file(root, MODULE_FILE), {})
    active = str(cfg.get('active_module') or 'MPOBot')
    modules = cfg.get('modules') if isinstance(cfg.get('modules'), dict) else {}
    mod = modules.get(active) if isinstance(modules.get(active), dict) else {}
    # App version is authoritative; stale module_config versions must not override it.
    version = _app_version(root)
    return {
        'module': active,
        'module_version': version,
        'module_entry': str(mod.get('entry') or 'Mpobot.py'),
        'module_exe': str(mod.get('exe') or ''),
    }


def _app_version(root: str) -> str:
    v = _read_json(_version_path(root, VERSION_FILE), {})
    return str(v.get('version') or '1.0.0')


def init(root: str | None = None, port: int = 9090) -> dict:
    """Load or create node_config.json and return the full config (internal).

    The returned dict contains sync_token. Never send it straight to a browser;
    use info() for that.
    """
    global _CONFIG
    root = root or base_dir()
    path = os.path.join(root, CONFIG_FILE)
    cfg = _read_json(path, {})
    if not isinstance(cfg, dict):
        cfg = {}

    host = socket.gethostname()
    changed = False

    if not cfg.get('node_id'):
        cfg['node_id'] = _new_node_id()
        cfg['registered_at'] = _now()
        changed = True

    # Installers get copied from PC to PC. A cloned node_id would make the
    # Master see 20 PCs as one Node, so bind the identity to the hostname.
    old_host = str(cfg.get('hostname') or '')
    bind = bool(cfg.get('bind_to_hostname', True))
    if bind and old_host and old_host.lower() != host.lower():
        print(f'[NodeIdentity] Hostname changed ({old_host} -> {host}); '
              f'generating a new node_id.', flush=True)
        cfg['node_id'] = _new_node_id()
        cfg['registered_at'] = _now()
        changed = True

    if old_host != host:
        cfg['hostname'] = host
        changed = True

    if not cfg.get('friendly_name'):
        cfg['friendly_name'] = host
        changed = True
    cfg.setdefault('bind_to_hostname', True)
    cfg.setdefault('enabled', True)
    cfg.setdefault('sync_interval_sec', 300)
    cfg.setdefault('master_url', '')
    if not cfg.get('sync_token'):
        # Random on a fresh install. Copy the same value into master_config.json.
        cfg['sync_token'] = 'mpo-' + uuid.uuid4().hex + uuid.uuid4().hex[:8]
        changed = True
    cfg['port'] = int(port or cfg.get('port') or 9090)

    mod = _module_info(root)
    for key, value in mod.items():
        if cfg.get(key) != value:
            cfg[key] = value
            changed = True
    version = _app_version(root)
    if cfg.get('version') != version:
        cfg['version'] = version
        changed = True

    cfg.setdefault('registered_at', _now())
    started = _now()
    if cfg.get('last_started_at') != started:
        cfg['last_started_at'] = started
        changed = True

    if changed or not os.path.exists(path):
        _write_json(path, cfg)
        print(f'[NodeIdentity] Saved {path}', flush=True)

    with LOCK:
        _CONFIG = dict(cfg)
    print(f"[NodeIdentity] {cfg.get('friendly_name')} / {cfg.get('node_id')} "
          f"({cfg.get('module')} {cfg.get('version')})", flush=True)
    return dict(cfg)


def get_config() -> dict:
    """Full config, including the shared sync token (server-side use only)."""
    with LOCK:
        return dict(_CONFIG)


def info() -> dict:
    """Safe identity data for the browser and the Master."""
    with LOCK:
        cfg = dict(_CONFIG)
    cfg.pop('sync_token', None)
    return {
        'node_id': cfg.get('node_id', ''),
        'hostname': cfg.get('hostname', ''),
        'friendly_name': cfg.get('friendly_name', ''),
        'module': cfg.get('module', 'MPOBot'),
        'module_version': cfg.get('module_version', ''),
        'module_entry': cfg.get('module_entry', ''),
        'version': cfg.get('version', ''),
        'registered_at': cfg.get('registered_at', ''),
        'last_started_at': cfg.get('last_started_at', ''),
        'port': cfg.get('port', 9090),
        'enabled': bool(cfg.get('enabled', True)),
        'master_url': cfg.get('master_url', ''),
        'master_configured': bool(cfg.get('master_url') and cfg.get('sync_token')),
        'bind_to_hostname': bool(cfg.get('bind_to_hostname', True)),
    }


def health(extra: dict | None = None) -> dict:
    """Runtime status. Calling this counts as a heartbeat."""
    now = time.time()
    _RUNTIME['last_heartbeat'] = _now()
    _RUNTIME['last_heartbeat_ts'] = now
    data = info()
    data.update({
        'status': 'online',
        'pid': os.getpid(),
        'started_at': _RUNTIME['started_iso'],
        'uptime_seconds': int(max(0, now - _RUNTIME['started_at'])),
        'last_heartbeat': _RUNTIME['last_heartbeat'],
        'server_time': _now(),
    })
    if extra:
        data.update(extra)
    return data


def update(**fields) -> dict:
    """Update editable identity fields and persist them.

    Allowed fields: friendly_name, module, module_version, port, enabled,
    master_url, sync_token, sync_interval_sec.
    """
    allowed = {
        'friendly_name', 'module', 'module_version', 'port', 'enabled',
        'master_url', 'sync_token', 'sync_interval_sec',
    }
    with LOCK:
        cfg = _read_json(os.path.join(base_dir(), CONFIG_FILE), dict(_CONFIG))
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == 'port':
                try:
                    value = int(value)
                except Exception:
                    continue
            if key == 'sync_interval_sec':
                try:
                    value = max(60, int(value))
                except Exception:
                    continue
            if key == 'enabled':
                value = bool(value)
            if key == 'master_url':
                value = str(value).strip().rstrip('/')
            cfg[key] = value
        _write_json(os.path.join(base_dir(), CONFIG_FILE), cfg)
        _CONFIG.clear()
        _CONFIG.update(cfg)
        return dict(cfg)


def set_master(master_url: str, sync_token: str | None = None,
               sync_interval_sec: int | None = None) -> dict:
    fields = {'master_url': master_url}
    if sync_token:
        fields['sync_token'] = sync_token
    if sync_interval_sec:
        fields['sync_interval_sec'] = sync_interval_sec
    return update(**fields)


def uptime_seconds() -> int:
    return int(max(0, time.time() - _RUNTIME['started_at']))
