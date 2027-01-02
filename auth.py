# =============================================================================
# auth.py - USERNAME + PASSWORD LOGIN, ROLES, USER MANAGEMENT, AUDIT & SYNC
#
#   Node mode (Mpobot.py):
#       import auth
#       auth.init(app, os.path.join(base_dir, 'auth_data'), node_info=node_info)
#
#   Master mode (MasterDashboard.py):
#       import auth
#       auth.init(app, os.path.join(base_dir, 'master_data'), mode='master')
#
#   What this module does
#   ---------------------
#   * Master: admins sign in with username + password (Werkzeug PBKDF2 hashes,
#     never plaintext). Operators and viewers only need their username. The
#     Master is the only place accounts are created.
#   * Node: username-only login. Accounts are registered on the Master and
#     synced down, so the Node only asks which user is signing in.
#   * Roles: admin / operator / viewer. Only admins need a password.
#   * Only admins can create, disable, delete, re-role, assign nodes or reset users
#     (on a Node the user DB is a read-only cache when it is managed by a Master)
#   * Users can change their own password after login
#   * Every sensitive action is written to audit.log
#   * Master <-> Node user sync using a shared token (X-Master-Token)
#   * Nodes keep a local copy of the users so login still works when the Master
#     is temporarily offline.
#
#   Compatibility
#   -------------
#   The old endpoints (/login, /logout, /api/me, /api/users, /audit, /api/audit)
#   still exist, so the existing index.html keeps working. Master admin sessions
#   require a password; operator/viewer and Node sessions only require a username.
# =============================================================================
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from functools import wraps
from html import escape

from flask import (
    Response, g, has_request_context, jsonify, redirect, request, session,
)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Settings you may want to change
# ---------------------------------------------------------------------------
SESSION_HOURS = 12
MAX_LOGIN_FAILURES = 10
LOGIN_LOCK_MINUTES = 15
MIN_PASSWORD_LENGTH = 8

ROLES = ('admin', 'operator', 'viewer')
ROLE_PERMISSIONS = {
    'admin': {'*'},
    'operator': {'view', 'operate'},
    'viewer': {'view'},
}
DEFAULT_ROLE = 'viewer'

# No login needed. /api/node/info and /api/node/health contain no secrets and
# are used by the Master to discover a Node before the token is configured.
OPEN_PATHS = (
    '/login', '/logout', '/sso', '/api/health',
    '/api/node/info', '/api/node/health',
    '/octopus_logo.png',
    '/flow.png',
    '/macan.png',
    '/markisa.png',
    '/qqdewa.png',
    '/sepuh.png',
    '/markisa/markisa.png',
    '/qqdewa/qqdewa.png',
    '/sepuh/sepuh.png',
    '/setup',
)
# Shared panel CSS/JS contain no secrets. They must load even when the page was
# opened through the Master embed token (no session cookie yet).
OPEN_PREFIXES = (
    '/assets/',
    '/mystic/assets/',
    '/macan/assets/',
    '/markisa/assets/',
    '/qqdewa/assets/',
    '/sepuh/assets/',
    '/api/master/legacy/bootstrap/',
)

# Paths whose request body is never written to the audit log (password/hash).
NO_AUDIT_BODY_PATHS = {
    '/api/users/create',
    '/api/users/update',
    '/api/users/reset-password',
    '/api/users/delete',
    '/api/sync/users',
    '/api/me/password',
    '/setup',
}

SKIP_AUDIT_PREFIXES = ()
SKIP_AUDIT_PATHS = (
    '/login', '/logout', '/api/ui-state', '/api/tickets/exists',
    '/api/node/health',
)
SECRET_WORDS = ('pass', 'pin', 'token', 'secret', 'hash')

COOKIE_NODE = 'mpo_node_session'
COOKIE_MASTER = 'mpo_master_session'

USERNAME_RE = re.compile(r'^[a-zA-Z0-9._-]{3,40}$')

_lock = threading.RLock()
_audit_lock = threading.Lock()
_fail_lock = threading.Lock()
_failures: dict[str, dict] = {}

_ACTIVITY_WINDOW = 180  # seconds a user is considered "active" on this app
_activity_lock = threading.Lock()
_activity: dict[str, float] = {}

# GitHub storage for Master (cloud deployment)
_github_storage = None

_state = {
    'users_file': '',
    'audit_file': '',
    'runtime_dir': '',
    'mode': 'node',
    'node_info': {},
    'node_id': '',
    'master_url': '',
    'sync_token': '',
    'sync_interval': 300,
    'last_sync': '',
    'last_sync_ok': None,
    'last_sync_error': '',
    'on_users_changed': None,
    'nodes_normalizer': None,
    'sync_started': False,
}


# =============================================================================
# Small helpers
# =============================================================================
def _base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _today() -> str:
    return datetime.now().strftime('%Y-%m-%d')


def _client_ip() -> str:
    try:
        ip = (request.remote_addr or '').strip()
    except Exception:
        return ''
    return ip[7:] if ip.startswith('::ffff:') else ip


def _normalize_username(username) -> str:
    return re.sub(r'\s+', '', str(username or '')).strip().lower()


def _record_activity(username: str) -> None:
    if not username:
        return
    with _activity_lock:
        _activity[username] = time.time()


def activity_summary(window_seconds: int | None = None) -> dict:
    """Who is active in this app right now + when the last human request happened.

    Machine callers (master-token / node-token sync) are not recorded, so
    background polling never looks like a human using the app.
    """
    try:
        window = int(window_seconds if window_seconds is not None else _ACTIVITY_WINDOW)
    except Exception:
        window = _ACTIVITY_WINDOW
    now = time.time()
    with _activity_lock:
        items = list(_activity.items())
        cutoff = now - 24 * 3600
        stale = [u for u, ts in items if ts < cutoff]
        for u in stale:
            _activity.pop(u, None)
        if stale:
            items = [(u, ts) for u, ts in items if u not in set(stale)]
    recent = [(u, ts) for u, ts in items if now - ts <= window]
    recent.sort(key=lambda kv: kv[1], reverse=True)
    last_user, last_ts = (recent[0] if recent else ('', None))
    if last_ts is None and items:
        last_user, last_ts = max(items, key=lambda kv: kv[1])
    return {
        'active_user_count': len(recent),
        'active_users': [u for u, _ in recent],
        'last_activity_user': last_user or '',
        'last_activity': datetime.fromtimestamp(last_ts).strftime('%Y-%m-%d %H:%M:%S') if last_ts else '',
        'last_activity_age_seconds': int(now - last_ts) if last_ts else None,
    }


def _valid_username(username: str) -> bool:
    return bool(USERNAME_RE.match(username or ''))


def _valid_password(password: str) -> bool:
    return isinstance(password, str) and MIN_PASSWORD_LENGTH <= len(password) <= 200


def hash_password(password: str) -> str:
    # pbkdf2:sha256 is available in every Werkzeug version shipped with Flask.
    return generate_password_hash(password, method='pbkdf2:sha256')


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return bool(password_hash) and check_password_hash(password_hash, password)
    except Exception:
        return False


def _normalize_nodes(nodes) -> list:
    if nodes is None:
        return ['*']
    if isinstance(nodes, str):
        nodes = [n.strip() for n in nodes.split(',')]
    if not isinstance(nodes, (list, tuple, set)):
        return ['*']
    clean = []
    for n in nodes:
        n = str(n).strip()
        if n and n not in clean:
            clean.append(n)
    cb = _state.get('nodes_normalizer')
    if cb:
        try:
            normalized = cb(list(clean))
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f'Invalid Node assignment: {e}')
        if isinstance(normalized, str):
            normalized = [n.strip() for n in normalized.split(',')]
        if not isinstance(normalized, (list, tuple, set)):
            raise ValueError('Node assignment must be "*" or a list of Node IDs')
        clean = []
        for n in normalized:
            n = str(n).strip()
            if n and n not in clean:
                clean.append(n)
    return clean or ['*']


def _normalize_role(role) -> str:
    role = str(role or DEFAULT_ROLE).strip().lower()
    return role if role in ROLES else DEFAULT_ROLE


def _role_needs_password(role) -> bool:
    """Only admins use a password. Operators and viewers are username-only."""
    return _normalize_role(role) == 'admin'


# =============================================================================
# User database
# =============================================================================
def _empty_db() -> dict:
    return {'version': 2, 'updated_at': _now(), 'users': {}}


def _normalize_db(db: dict) -> dict:
    if not isinstance(db, dict):
        db = _empty_db()
    users = db.get('users')
    if not isinstance(users, dict):
        users = {}
    fixed = {}
    for key, user in list(users.items()):
        if not isinstance(user, dict):
            continue
        username = _normalize_username(user.get('username') or key)
        if not username:
            continue
        user['username'] = username
        user.setdefault('display_name', user.get('name') or username)
        user.setdefault('name', user.get('display_name') or username)
        user['role'] = _normalize_role(user.get('role'))
        user.setdefault('password_hash', '')
        user['enabled'] = bool(user.get('enabled', bool(user.get('password_hash'))))
        user['nodes'] = _normalize_nodes(user.get('nodes'))
        user.setdefault('created', '')
        user.setdefault('updated', '')
        user.setdefault('last_login', '')
        user.setdefault('must_change_password', False)
        fixed[username] = user
    db['users'] = fixed
    db.setdefault('version', 2)
    db.setdefault('updated_at', _now())
    return db


def _read_db() -> dict:
    # Try GitHub storage first (production cloud deployment)
    if _github_storage:
        try:
            raw = _github_storage.read_json('users.json')
            if raw:
                return _normalize_db(raw)
        except Exception as e:
            print(f"⚠️ GitHub read failed: {e}, falling back to local")
    
    # Fall back to local file (development or backup)
    path = _state.get('users_file')
    if not path or not os.path.exists(path):
        return _empty_db()
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
        return _normalize_db(raw)
    except Exception:
        return _empty_db()


def _write_db(db: dict) -> dict:
    db = _normalize_db(db)
    db['updated_at'] = _now()
    
    # Get current user for commit message (GitHub)
    actor = 'system'
    if has_request_context() and hasattr(g, 'user'):
        actor = g.user.get('username', 'system')
    
    # Write to GitHub first (production cloud deployment)
    if _github_storage:
        try:
            commit_msg = f"{actor} updated users database"
            _github_storage.write_json('users.json', db,
                commit_message=commit_msg,
                author_name=actor)
        except Exception as e:
            print(f"⚠️ GitHub write failed: {e}, writing locally only")
    
    # Also write locally (backup + development)
    path = _state.get('users_file')
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with _lock:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(db, f, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
    
    return db


def _read_users() -> dict:
    return _read_db()['users']


def _write_users(users: dict):
    _write_db({'version': 2, 'updated_at': _now(), 'users': users})


def _public_user(user: dict, include_admin_fields: bool = False) -> dict:
    out = {
        'username': user.get('username', ''),
        'name': user.get('display_name') or user.get('name') or user.get('username', ''),
        'role': user.get('role', DEFAULT_ROLE),
        'enabled': bool(user.get('enabled', True)),
        'nodes': list(user.get('nodes') or ['*']),
        'created': user.get('created', ''),
        'last_login': user.get('last_login', ''),
        'must_change_password': bool(user.get('must_change_password')),
    }
    if include_admin_fields:
        out['updated'] = user.get('updated', '')
        out['has_password'] = bool(user.get('password_hash'))
    return out


def _enabled_admins(users: dict | None = None) -> list:
    users = users if users is not None else _read_users()
    return [u for u in users.values()
            if u.get('role') == 'admin' and u.get('enabled') and u.get('password_hash')]


def _notify_users_changed():
    cb = _state.get('on_users_changed')
    if not cb:
        return
    try:
        cb(export_users_for_sync())
    except Exception as e:
        log_action(f'User change push failed: {e}', ok=False)


# =============================================================================
# Bootstrap / setup
# =============================================================================
def _ensure_admin():
    """Create a first admin if the file is empty or has no usable admin.

    The password comes from MPOPLAY_ADMIN_PASSWORD when set, otherwise it
    defaults to 'admin' and must be changed after the first login.
    We never write plaintext passwords to
    disk - only the hash goes into users.json.
    """
    db = _read_db()
    if _enabled_admins(db['users']):
        return
    username = _normalize_username(os.environ.get('MPOPLAY_ADMIN_USER', 'admin')) or 'admin'
    password = os.environ.get('MPOPLAY_ADMIN_PASSWORD', '')
    generated = not password
    if generated:
        password = 'admin'
    display = os.environ.get('MPOPLAY_ADMIN_NAME', 'Administrator').strip() or 'Administrator'

    users = db['users']
    user = users.get(username) or {}
    user.update({
        'username': username,
        'display_name': display,
        'name': display,
        'role': 'admin',
        'password_hash': hash_password(password),
        'enabled': True,
        'nodes': ['*'],
        'created': user.get('created') or _now(),
        'updated': _now(),
        'last_login': user.get('last_login', ''),
        'must_change_password': generated,
    })
    users[username] = user
    _write_db({'version': 2, 'updated_at': _now(), 'users': users})
    _write_audit({'time': _now(), 'user': 'system', 'role': 'admin',
                  'node_id': _state.get('node_id', ''), 'ip': '',
                  'summary': f'Created initial admin account "{username}"',
                  'ok': True, 'action': 'initial admin created'})
    print('\n' + '=' * 68, flush=True)
    print('  MPOPLAY - INITIAL ADMIN ACCOUNT', flush=True)
    print(f'  Username : {username}', flush=True)
    if generated:
        print('  Password : admin (default)', flush=True)
        print('  Change it after the first login.', flush=True)
    else:
        print('  Password : (taken from MPOPLAY_ADMIN_PASSWORD)', flush=True)
    print('  Change it after the first login.', flush=True)
    print('=' * 68 + '\n', flush=True)


def _setup_allowed() -> bool:
    return not _read_users()


# =============================================================================
# Current user / permissions
# =============================================================================
def current_user():
    username = session.get('user')
    if not username:
        return None
    user = _read_users().get(str(username).lower())
    if not user or not user.get('enabled'):
        return None
    return {
        'name': user.get('display_name') or user.get('name') or user.get('username'),
        'username': user.get('username'),
        'role': user.get('role', DEFAULT_ROLE),
        'nodes': list(user.get('nodes') or ['*']),
        'must_change_password': bool(user.get('must_change_password')),
    }


def has_permission(role: str, permission: str) -> bool:
    perms = ROLE_PERMISSIONS.get(role or DEFAULT_ROLE, set())
    return '*' in perms or permission in perms


def required_permission(method: str, path: str) -> str:
    method = (method or 'GET').upper()
    if path.startswith('/api/master/screenshots'):
        return 'operate'                    # bank screenshots: operators and admins only
    if method in ('GET', 'HEAD', 'OPTIONS'):
        return 'view'
    if path == '/api/me/password':
        return 'view'                       # everybody may change their own
    if path.startswith('/api/sync/'):
        return 'users'                      # password hashes, admin/token only
    if path.startswith('/api/users/'):
        return 'users'
    if path.startswith('/api/master/users/'):
        return 'admin'
    if path in ('/api/master/nodes/add', '/api/master/nodes/remove',
                '/api/master/nodes/rename', '/api/master/config',
                '/api/master/discover'):
        return 'admin'
    if path.startswith('/api/master/nodes/test') or path.startswith('/api/master/command'):
        return 'operate'
    if path.startswith('/api/admin/') or path.startswith('/api/updater'):
        return 'admin'
    # Update endpoints: allow operators and viewers to check/apply updates
    if path in ('/api/update/status', '/api/update/check', '/api/update/progress'):
        return 'view'  # Everyone can check for updates and watch progress
    if path in ('/api/update/apply', '/api/update/start', '/api/restart'):
        return 'operate'  # Operators and admins can apply/restart
    if path == '/api/update/settings':
        return 'admin'  # Only admins can change update settings
    if path.startswith('/api/remote-config'):
        return 'admin'
    return 'operate'


def _node_assignment_ok(user: dict) -> bool:
    """Node assignment must never block sign-in.

    Any enabled account may log in on any Node, including when its "nodes"
    list is empty or points at other Nodes. Node assignments stay purely
    informational - the Master remains the source of truth for access.
    """
    return bool(user)


def _master_token_from_request() -> str:
    token = (request.headers.get('X-Master-Token')
             or request.headers.get('X-Node-Token') or '').strip()
    if not token:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.lower().startswith('bearer '):
            token = auth_header[7:].strip()
    if not token:
        token = (request.args.get('master_token') or request.args.get('token') or '').strip()
    return token


def _master_token_ok() -> bool:
    expected = _state.get('sync_token') or ''
    supplied = _master_token_from_request()
    return bool(expected and supplied and secrets.compare_digest(expected, supplied))


# =============================================================================
# Master -> Node single sign-on
#
# A user who is already signed in on the Master opens a Node through the
# Master (/go/node/<id>). The Master signs a short-lived, one-time ticket with
# the shared sync token; the Node checks the signature, finds the same account
# in its synced user list and opens a normal session - no second login.
# The sync token itself never leaves the servers.
# =============================================================================
SSO_TTL_SECONDS = 300
_sso_used: dict = {}
_sso_lock = threading.Lock()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def make_sso_ticket(username: str) -> str:
    """Master side: sign a ticket for an already signed-in user."""
    key = str(_state.get('sync_token') or '')
    if not key or not username:
        return ''
    body = _b64e(json.dumps({'u': str(username), 'e': int(time.time()) + SSO_TTL_SECONDS,
                             'j': secrets.token_hex(8)}, separators=(',', ':')).encode('utf-8'))
    sig = hmac.new(key.encode('utf-8'), body.encode('ascii'), hashlib.sha256).hexdigest()
    return body + '.' + sig


def verify_sso_ticket(ticket: str):
    """Node side: returns (username, error). A ticket works once."""
    key = str(_state.get('sync_token') or '')
    if not key:
        return None, 'This Node has no sync token configured'
    try:
        body, sig = str(ticket or '').split('.', 1)
        good = hmac.new(key.encode('utf-8'), body.encode('ascii'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None, 'Bad signature (sync token differs from the Master)'
        data = json.loads(_b64d(body).decode('utf-8'))
        if int(data.get('e', 0)) < time.time():
            return None, 'Ticket expired - open the Node from the Master again'
        jti = str(data.get('j') or '')
        now = time.time()
        with _sso_lock:
            for k in [k for k, v in _sso_used.items() if v < now]:
                _sso_used.pop(k, None)
            if not jti or jti in _sso_used:
                return None, 'Ticket already used'
            _sso_used[jti] = now + SSO_TTL_SECONDS + 5
        return _normalize_username(data.get('u')), ''
    except Exception:
        return None, 'Invalid ticket'


# =============================================================================
# Audit log (one JSON object per line)
# =============================================================================
def _mask(obj):
    if isinstance(obj, dict):
        return {k: ('***' if any(w in str(k).lower() for w in SECRET_WORDS) else _mask(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask(v) for v in obj[:20]]
    return obj


def _masked_with_counts(raw):
    body = _mask(raw)
    if isinstance(raw, dict) and isinstance(body, dict):
        counts = {k: len(v) for k, v in raw.items() if isinstance(v, list)}
        if counts:
            body['_counts'] = counts
    return body


def _write_audit(entry: dict):
    entry.setdefault('time', _now())
    entry.setdefault('role', '')
    entry.setdefault('node_id', _state.get('node_id', ''))
    entry.setdefault('target_node', '')
    entry.setdefault('ok', True)
    line = json.dumps(entry, ensure_ascii=False)
    
    # Write to GitHub (production cloud deployment)
    if _github_storage:
        try:
            _github_storage.append_log('audit.log', line,
                commit_message=f'audit: {entry.get("summary", "")[:50]}',
                author_name=entry.get('user', 'system'))
        except Exception as e:
            # Don't fail the operation if GitHub is down
            print(f'⚠️ GitHub audit log failed: {e}')
    
    # Also write locally (backup + development)
    path = _state.get('audit_file')
    if not path:
        return
    try:
        with _audit_lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
    except Exception as e:
        print(f'[AUTH] audit write failed: {e}', flush=True)


def log_action(text: str, user: str | None = None, ok: bool = True,
               action: str | None = None, target_node: str | None = None,
               role: str | None = None):
    """Add a custom line to the audit log from anywhere in the code."""
    who, who_role = user, role
    try:
        if has_request_context():
            u = getattr(g, 'user', None)
            if u:
                who = who or u.get('username') or u.get('name')
                who_role = who_role or u.get('role')
            if not who:
                who = session.get('user')
            if not who_role:
                who_role = session.get('role')
    except Exception:
        pass
    entry = {'time': _now(), 'user': who or 'system', 'role': who_role or '',
             'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
             'summary': text, 'ok': bool(ok)}
    if action:
        entry['action'] = action
    if target_node:
        entry['target_node'] = target_node
    _write_audit(entry)


# =============================================================================
# Plain-English audit descriptions
# =============================================================================
def _money(v) -> str:
    try:
        return 'Rp ' + f'{int(float(v)):,}'.replace(',', '.')
    except Exception:
        return str(v)


def _short(v, n=60) -> str:
    s = str(v)
    return s if len(s) <= n else s[:n - 1] + '...'


def _changes(body, skip=()) -> str:
    if not isinstance(body, dict):
        return ''
    out = []
    for k, v in body.items():
        if k in skip or str(k).startswith('_'):
            continue
        name = str(k).replace('_', ' ')
        out.append(f'{name} (hidden)' if v == '***' else f'{name} = {_short(v)}')
    return ', '.join(out[:8]) + (' ...' if len(out) > 8 else '')


def _tickets(b: dict, *keys) -> str:
    for k in keys:
        v = b.get(k)
        if isinstance(v, list):
            n = (b.get('_counts') or {}).get(k, len(v))
            first = ', '.join(_short(x, 24) for x in v[:3])
            return f"{n} ticket{'s' if n != 1 else ''}" + (
                f" ({first}{' ...' if n > 3 else ''})" if first else '')
        if v not in (None, ''):
            return f'ticket {_short(v, 40)}'
    return 'a ticket'


def _count(b: dict, key: str) -> int:
    v = b.get(key)
    if isinstance(v, list):
        return (b.get('_counts') or {}).get(key, len(v))
    return 0


_ROUTES = []


def _route(method: str, pattern: str):
    def deco(fn):
        _ROUTES.append((method, re.compile('^' + pattern + '$'), fn))
        return fn
    return deco


def _simple(method: str, pattern: str, text: str):
    _ROUTES.append((method, re.compile('^' + pattern + '$'), lambda m, b, r: text))


# ---- monitoring / queue ----
_simple('POST', r'/api/monitoring/start', 'Started monitoring')
_simple('POST', r'/api/monitoring/stop', 'Stopped monitoring')
_simple('POST', r'/api/monitoring/scan', 'Started a manual scan')
_simple('POST', r'/api/queue/process-all', 'Started processing the whole queue')
_simple('POST', r'/api/queue/clear', 'CLEARED the queue')


@_route('POST', r'/api/queue/pause')
def _q1(m, b, r):
    p = r.get('paused')
    return 'Paused the queue' if p is True else 'Resumed the queue' if p is False else 'Paused / resumed the queue'


@_route('POST', r'/api/queue/retry-add')
def _q2(m, b, r):
    return f"Put {_tickets(b, 'tickets')} back in the queue"


# ---- tickets ----
@_route('POST', r'/api/ticket/status')
def _t1(m, b, r):
    return f"Set {_tickets(b, 'ticket')} to status '{b.get('status', '?')}'"


@_route('POST', r'/api/ticket/remove')
def _t2(m, b, r):
    return f"Removed {_tickets(b, 'ticket')}"


@_route('POST', r'/api/tickets/remove-bulk')
def _t3(m, b, r):
    return f"Removed {_tickets(b, 'tickets')}"


@_route('POST', r'/api/ticket/mark-sent')
def _t4(m, b, r):
    return f"Marked {_tickets(b, 'tickets', 'ticket')} as SENT"


@_route('POST', r'/api/popups/stop')
def _t5(m, b, r):
    return f"Stopped the running task for {_tickets(b, 'ticket')}"


@_route('POST', r'/api/popups/verification/respond')
def _t6(m, b, r):
    t = _tickets(b, 'ticket')
    return (f'Chose PROCEED ANYWAY on the name-check warning for {t}'
            if b.get('proceed') else
            f'CANCELLED the transfer for {t} after the name-check warning')


@_route('POST', r'/api/manual/add')
def _t7(m, b, r):
    to = ' '.join(str(x) for x in (b.get('bank'), b.get('account')) if x)
    who = f" ({b['name']})" if b.get('name') else ''
    user = f", user {b['username']}" if b.get('username') else ''
    return (f"Added a manual transaction: {_tickets(b, 'ticket')}, "
            f"{_money(b.get('amount', 0))} to {to or 'unknown account'}{who}{user}")


@_route('POST', r'/api/bulk/add')
def _t8(m, b, r):
    return f"Bulk-imported {_count(b, 'rows')} rows"


# ---- Agent R (WD bot) ----
_simple('POST', r'/api/wd/start', 'Started Agent R')
_simple('POST', r'/api/wd/stop', 'Stopped Agent R')
_simple('POST', r'/api/wd/hard-stop', 'HARD-STOPPED Agent R')
_simple('POST', r'/api/wd/clear-pending', 'Cleared the Agent R pending list')
_simple('POST', r'/api/wd/clear-screenshots', 'Cleared the Agent R screenshot checks')
_simple('POST', r'/api/wd/clear-approved', 'Cleared the Agent R approved list')
_simple('POST', r'/api/wd/clear-rejected', 'Cleared the Agent R rejected list')
_simple('POST', r'/api/wd/clear-ss-errors', 'Cleared the Agent R screenshot errors')


@_route('POST', r'/api/wd/approve')
def _w1(m, b, r):
    who = f" for {b['username']}" if b.get('username') else ''
    return f"Approved {_tickets(b, 'ticket_id')}{who} by hand"


@_route('POST', r'/api/wd/remove-pending')
def _w2(m, b, r):
    return f"Removed {_tickets(b, 'ticket_id')} from Agent R pending"


@_route('POST', r'/api/wd/config')
def _w3(m, b, r):
    return f"Changed Agent R settings: {_changes(b) or 'no fields'}"


@_route('POST', r'/api/wd/checker/config')
def _w4(m, b, r):
    return f"Changed the name-checker settings: {_changes(b) or 'no fields'}"


@_route('POST', r'/api/wd/checker/test')
def _w5(m, b, r):
    to = ' '.join(str(x) for x in (b.get('bank'), b.get('account_number')) if x)
    return f"Tested the name checker for {b.get('name', 'a name')}" + (f' ({to})' if to else '')


# ---- banks ----
@_route('POST', r'/api/bank-methods/update')
def _b1(m, b, r):
    return 'Saved the bank method table'


@_route('POST', r'/api/bank-methods/add')
def _b2(m, b, r):
    return f"Added bank method: {b.get('bank', '?')} -> {b.get('method', '?')}"


@_route('POST', r'/api/bank-methods/remove')
def _b3(m, b, r):
    return f"Removed bank method for {b.get('bank', '?')}"


@_route('POST', r'/api/bank-methods/move')
def _b4(m, b, r):
    return f"Moved bank {b.get('bank', '?')} to {b.get('to', '?')}"


@_route('POST', r'/api/bank-aliases/add')
def _b5(m, b, r):
    return f"Added bank alias: '{b.get('find', '?')}' -> '{b.get('replace', '?')}'"


@_route('POST', r'/api/bank-aliases/remove')
def _b6(m, b, r):
    return f"Removed bank alias '{b.get('find', '?')}'"


_simple('POST', r'/api/bank-aliases/reorder', 'Re-ordered the bank alias list')
_simple('POST', r'/api/bank-aliases/reload', 'Reloaded bank aliases from file')
_simple('POST', r'/api/bank-methods/reload', 'Reloaded bank methods from file')
_simple('POST', r'/api/banks/reload', 'Reloaded the bank modules')


# ---- devices / sheet / browser ----
@_route('POST', r'/api/devices/save')
def _d1(m, b, r):
    return f"Saved device / sheet settings: {_changes(b, ('column_map', 'config')) or 'no fields'}"


@_route('POST', r'/api/sheet/config')
def _d2(m, b, r):
    return f"Saved Google Sheet settings: {_changes(b) or 'no fields'}"


_simple('POST', r'/api/sheet/test', 'Tested the Google Sheet connection')
_simple('POST', r'/api/devices/find', 'Searched for connected devices')
_simple('POST', r'/api/browser/open', 'Opened Chrome from the dashboard')


# ---- backups / admin / misc ----
_simple('POST', r'/api/backup_screenshots', 'Backed up the screenshots')
_simple('POST', r'/api/clear_backup', 'EMPTIED the whole backup folder')
_simple('POST', r'/api/clear_cache', 'Cleared the screenshot cache')
_simple('POST', r'/api/test/create_screenshot', 'Created test screenshots')


@_route('POST', r'/api/backup_folder/(?P<f>.+)')
def _x1(m, b, r):
    return f"Backed up folder '{m.group('f')}'"


@_route('POST', r'/api/clear_backup_folder/(?P<f>.+)')
def _x2(m, b, r):
    return f"EMPTIED backup folder '{m.group('f')}'"


@_route('POST', r'/api/admin/authorized-ips')
def _x3(m, b, r):
    ips = b.get('ips')
    return f"Changed the Authorized IPs (full-access list) to: {', '.join(map(str, ips)) if ips else 'nobody'}"


# ---- users / master / sync ----
@_route('POST', r'/api/users/create')
def _u1(m, b, r):
    return f"Created user '{b.get('username', '?')}' with role '{b.get('role', DEFAULT_ROLE)}'"


@_route('POST', r'/api/users/update')
def _u2(m, b, r):
    return f"Updated user '{b.get('username', '?')}': {_changes(b, ('username',)) or 'no fields'}"


@_route('POST', r'/api/users/delete')
def _u3(m, b, r):
    return f"Deleted user '{b.get('username', '?')}'"


@_route('POST', r'/api/users/reset-password')
def _u4(m, b, r):
    return f"Reset the password for '{b.get('username', '?')}'"


@_route('POST', r'/api/me/password')
def _u5(m, b, r):
    return 'Changed their own password'


@_route('POST', r'/api/users/push-nodes')
def _u6(m, b, r):
    return 'Pushed users to all Nodes'


@_route('POST', r'/api/master/command')
def _m1(m, b, r):
    return (f"Sent command '{b.get('command') or b.get('path') or '?'}' "
            f"to Node '{b.get('node_id') or b.get('target_node') or '?'}'")


@_route('POST', r'/api/master/nodes/command')
def _m1b(m, b, r):
    return (f"Sent Master command '{b.get('command') or '?'}' "
            f"to Node '{b.get('node_id') or b.get('target_node') or '?'}'")


@_route('POST', r'/api/master/users/push')
def _m6(m, b, r):
    ids = b.get('node_ids')
    target = ', '.join(map(str, ids)) if ids else 'all Nodes'
    if isinstance(r, dict) and r.get('pushed') is not None:
        return f"Pushed users to {target}: {r.get('pushed', 0)} succeeded, {r.get('failed', 0)} failed"
    return 'Pushed users to ' + target


@_route('POST', r'/api/master/nodes/add')
def _m2(m, b, r):
    return f"Added Node '{b.get('friendly_name') or b.get('name') or b.get('url') or '?'}'"


@_route('POST', r'/api/master/nodes/remove')
def _m3(m, b, r):
    return f"Removed Node '{b.get('node_id') or b.get('url') or '?'}'"


@_route('POST', r'/api/master/config')
def _m4(m, b, r):
    return f"Changed Master settings: {_changes(b) or 'no fields'}"


@_route('POST', r'/api/sync/users')
def _m5(m, b, r):
    users = b.get('users') if isinstance(b, dict) else None
    n = (b.get('_counts') or {}).get('users', len(users) if isinstance(users, dict) else 0)
    return f'Synced {n} users from the Master'


def describe(method: str, path: str, body=None, res=None) -> str:
    body = body if isinstance(body, dict) else {}
    try:
        for meth, rx, fn in _ROUTES:
            if meth == method:
                m = rx.match(path)
                if m:
                    return fn(m, body, res if isinstance(res, dict) else {})
    except Exception:
        pass
    return f'Changed something ({method} {path})'


def _present(e: dict) -> dict:
    if e.get('summary'):
        e.setdefault('ok', True)
    elif 'action' in e:
        e['summary'] = e['action']
        e['ok'] = e.get('ok', True)
    elif e.get('method'):
        e['summary'] = describe(e['method'], e.get('path', ''), e.get('body'), {})
        try:
            e['ok'] = int(e.get('status', 200)) < 400
        except Exception:
            e['ok'] = True
    else:
        e['summary'] = '(unknown)'
        e['ok'] = True
    e.setdefault('role', '')
    e.setdefault('node_id', '')
    e.setdefault('target_node', '')
    return e


def read_audit(limit: int = 300, user: str = '', text: str = '',
               only_problems: bool = False, role: str = '', node: str = '') -> list:
    path = _state.get('audit_file')
    if not path:
        return []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
    except Exception:
        return []
    user, text, role, node = user.lower(), text.lower(), role.lower(), node.lower()
    out = []
    for ln in reversed(lines):
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if user and str(e.get('user', '')).lower() != user:
            continue
        if role and str(e.get('role', '')).lower() != role:
            continue
        if node and node not in (str(e.get('node_id', '')) + ' ' + str(e.get('target_node', ''))).lower():
            continue
        e = _present(e)
        if only_problems and e.get('ok') is not False:
            continue
        if text and text not in (ln + ' ' + e['summary']).lower():
            continue
        out.append(e)
        if len(out) >= limit:
            break
    return out


def _response_json(resp):
    try:
        if (resp.mimetype == 'application/json' and not resp.direct_passthrough
                and not resp.headers.get('Content-Encoding')):
            data = resp.get_data()
            if len(data) <= 20000:
                return json.loads(data.decode('utf-8'))
    except Exception:
        pass
    return None


# =============================================================================
# HTML pages: sign-in, first-admin setup and audit log.
# One shared design system (_STYLE). Light and dark themes follow the
# 'mpoplay-theme' value that the dashboard stores in localStorage.
# =============================================================================
_THEME_JS = """<script>try{var s=localStorage.getItem('mpoplay-theme'),d=s==='dark'||(!s&&matchMedia('(prefers-color-scheme: dark)').matches);
document.documentElement.setAttribute('data-theme',d?'dark':'light')}catch(e){document.documentElement.setAttribute('data-theme','dark')}</script>"""

_FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
          '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
          '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">')

_STYLE = """
<style>
:root{
 --bg:#f4f6fb;--surface:#ffffff;--surface-2:#f6f8fc;--border:#e3e8f1;--border-strong:#cfd7e4;
 --text:#0f172a;--text-2:#44516a;--muted:#64748b;
 --accent:#4338ca;--accent-soft:#eef0ff;--btn:#4f46e5;--btn-hover:#4338ca;
 --danger:#b42318;--danger-bg:#fef3f2;--danger-line:#fda29b;
 --ok:#067647;--ok-bg:#ecfdf3;--ok-line:#a6f4c5;
 --ring:rgba(79,70,229,.22);--shadow:0 1px 2px rgba(15,23,42,.05),0 18px 40px -18px rgba(15,23,42,.18);
 --av-s:68%;--av-l:92%;--av-fg:30%;
 --sans:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,system-ui,sans-serif;
 --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
 color-scheme:light}
[data-theme="dark"]{
 --bg:#0a0e16;--surface:#111826;--surface-2:#151e30;--border:#1f2a3f;--border-strong:#2d3b55;
 --text:#e8edf6;--text-2:#b5c0d3;--muted:#8794aa;
 --accent:#a5b4fc;--accent-soft:rgba(129,140,248,.14);--btn:#6366f1;--btn-hover:#7578f5;
 --danger:#fda29b;--danger-bg:rgba(240,68,56,.12);--danger-line:rgba(240,68,56,.38);
 --ok:#6ce9a6;--ok-bg:rgba(18,183,106,.12);--ok-line:rgba(18,183,106,.35);
 --ring:rgba(129,140,248,.30);--shadow:0 1px 2px rgba(0,0,0,.4),0 22px 50px -22px rgba(0,0,0,.7);
 --av-s:45%;--av-l:24%;--av-fg:80%;
 color-scheme:dark}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;background:var(--bg);color:var(--text);font:400 14.5px/1.55 var(--sans);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline;text-underline-offset:3px}
button{font-family:inherit}
:focus-visible{outline:2px solid var(--btn);outline-offset:2px}
h1,h2{margin:0;letter-spacing:-.02em}
svg{display:block}

/* ---------- logo tile ---------- */
.mark{flex:none;width:40px;height:40px;border-radius:11px;display:grid;place-items:center;
 background:linear-gradient(145deg,#6366f1,#4338ca);box-shadow:inset 0 0 0 1px rgba(255,255,255,.2),0 6px 16px -6px rgba(67,56,202,.7)}
.mark svg{width:24px;height:24px}
.mark.sm{width:30px;height:30px;border-radius:9px}.mark.sm svg{width:18px;height:18px}

/* ---------- sign-in / setup shell ---------- */
.auth{min-height:100vh;display:grid;grid-template-columns:minmax(380px,45%) 1fr}
.aside{position:relative;overflow:hidden;display:flex;flex-direction:column;justify-content:space-between;gap:40px;padding:40px 52px;color:#dfe5ff;
 background:radial-gradient(900px 520px at 0% 0%,rgba(99,102,241,.42),transparent 62%),
            radial-gradient(700px 480px at 100% 100%,rgba(56,189,248,.16),transparent 60%),
            linear-gradient(160deg,#080d1c,#111a3b 58%,#0a1024)}
.aside::before{content:"";position:absolute;inset:0;pointer-events:none;
 background-image:linear-gradient(rgba(255,255,255,.05) 1px,transparent 1px),linear-gradient(90deg,rgba(255,255,255,.05) 1px,transparent 1px);
 background-size:46px 46px;-webkit-mask-image:radial-gradient(circle at 25% 25%,#000,transparent 72%);mask-image:radial-gradient(circle at 25% 25%,#000,transparent 72%)}
.aside>*{position:relative}
.brandrow{display:flex;align-items:center;gap:13px;font-weight:700;font-size:13px;letter-spacing:.14em;text-transform:uppercase;color:#fff}
.aside h2{font-size:34px;line-height:1.15;font-weight:650;color:#fff;max-width:15em}
.aside .lead{margin:14px 0 0;color:#b6c0e6;font-size:15.5px;max-width:28em}
.points{list-style:none;margin:30px 0 0;padding:0;display:grid;gap:14px}
.points li{display:flex;gap:12px;align-items:flex-start;color:#d3daf7;font-size:14.5px}
.points li svg{flex:none;margin-top:2px;padding:2px;border-radius:50%;width:20px;height:20px;color:#a5b4fc;background:rgba(129,140,248,.18)}
.aside-foot{font-size:12.5px;color:#8f9bc9}
.panel{position:relative;display:flex;flex-direction:column;padding:22px 32px 28px;min-width:0}
.panel-top{display:flex;justify-content:flex-end}
.panel-main{flex:1;display:grid;place-items:center;padding:12px 0 28px}
.form{width:100%;max-width:400px}
.form h1{font-size:28px;line-height:1.2;font-weight:700}
.form .sub{margin:8px 0 26px;color:var(--text-2);font-size:14.5px}
.field{margin:0 0 16px}
.field label{display:flex;justify-content:space-between;align-items:baseline;margin:0 0 7px;font-size:13px;font-weight:600;color:var(--text)}
.field label .opt{font-weight:500;font-size:12px;color:var(--muted)}
.field input,.field select{display:block;width:100%;height:46px;padding:0 14px;font:500 15px var(--sans);color:var(--text);
 background:var(--surface);border:1px solid var(--border-strong);border-radius:10px;transition:border-color .15s,box-shadow .15s}
.field input::placeholder{color:var(--muted);font-weight:400}
.field input:hover{border-color:var(--muted)}
.field input:focus{outline:0;border-color:var(--btn);box-shadow:0 0 0 4px var(--ring)}
.field .note{margin:6px 0 0;font-size:12.5px;color:var(--muted)}
.pw{position:relative}.pw input{padding-right:46px}
.eye{position:absolute;top:5px;right:5px;width:36px;height:36px;border:0;border-radius:8px;background:transparent;color:var(--muted);cursor:pointer;display:grid;place-items:center}
.eye:hover{background:var(--surface-2);color:var(--text)}
.eye .off{display:none}.eye.on .off{display:block}.eye.on .on{display:none}
.btn{position:relative;display:flex;align-items:center;justify-content:center;gap:8px;width:100%;height:46px;margin-top:6px;border:0;border-radius:10px;
 font:600 15px var(--sans);color:#fff;background:var(--btn);cursor:pointer;box-shadow:0 1px 2px rgba(15,23,42,.18),inset 0 1px 0 rgba(255,255,255,.18);transition:background .15s,transform .1s}
.btn:hover{background:var(--btn-hover)}.btn:active{transform:translateY(1px)}
.btn:disabled{cursor:progress;opacity:.85}
.btn.busy::after{content:"";width:16px;height:16px;border-radius:50%;border:2px solid rgba(255,255,255,.4);border-top-color:#fff;animation:spin .7s linear infinite}
.alert{display:flex;gap:10px;align-items:flex-start;margin:0 0 18px;padding:12px 14px;border-radius:10px;font-size:13.5px;font-weight:500;color:var(--danger);background:var(--danger-bg);border:1px solid var(--danger-line)}
.alert svg{flex:none;margin-top:1px}
.hint{margin:22px 0 0;padding-top:18px;border-top:1px solid var(--border);color:var(--muted);font-size:13px}
.icon-btn{width:38px;height:38px;border-radius:10px;border:1px solid var(--border);background:var(--surface);color:var(--text-2);cursor:pointer;display:grid;place-items:center;transition:background .15s,color .15s}
.icon-btn:hover{background:var(--surface-2);color:var(--text)}
.icon-btn .i-sun{display:none}[data-theme="dark"] .icon-btn .i-sun{display:block}[data-theme="dark"] .icon-btn .i-moon{display:none}

/* ---------- audit page ---------- */
.top{position:sticky;top:0;z-index:20;background:color-mix(in srgb,var(--bg) 86%,transparent);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);border-bottom:1px solid var(--border)}
.top-in{max-width:1180px;margin:0 auto;height:58px;padding:0 24px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.crumb{display:flex;align-items:center;gap:10px;font-size:14px;color:var(--muted);min-width:0}
.crumb b{color:var(--text);font-weight:600}.crumb .sep{opacity:.5}.crumb a.back{color:var(--text-2);font-weight:500}
.wrap{max-width:1180px;margin:0 auto;padding:30px 24px 80px}
.head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:22px}
.head h1{font-size:28px;line-height:1.2;font-weight:700}
.lede{margin:6px 0 0;color:var(--text-2);font-size:14.5px;min-height:22px}
.btn-o{display:inline-flex;align-items:center;gap:8px;height:38px;padding:0 16px;border-radius:10px;border:1px solid var(--border-strong);background:var(--surface);color:var(--text);font:600 13.5px var(--sans);cursor:pointer;transition:background .15s}
.btn-o:hover{background:var(--surface-2)}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:16px}
.stat{padding:16px 18px;border-radius:12px;background:var(--surface);border:1px solid var(--border);box-shadow:var(--shadow)}
.stat .k{font-size:12.5px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.stat .v{margin-top:4px;font-size:28px;font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.stat.warn .v{color:var(--danger)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:14px;box-shadow:var(--shadow)}
.toolbar{display:flex;flex-wrap:wrap;gap:14px 22px;align-items:center;justify-content:space-between;padding:14px;margin-bottom:16px}
.filters{display:flex;flex-wrap:wrap;gap:10px;flex:1 1 620px;min-width:0}
.toggles{display:flex;flex-wrap:wrap;gap:10px 20px;align-items:center}
.toolbar select,.toolbar input[type=text]{height:40px;padding:0 12px;font:500 14px var(--sans);color:var(--text);background:var(--surface);border:1px solid var(--border-strong);border-radius:9px;min-width:0}
.toolbar #fu{flex:0 1 190px}.toolbar #fr{flex:0 1 130px}.toolbar #fn{flex:0 1 130px}.toolbar #ft{flex:1 1 220px}
.toolbar select:focus,.toolbar input:focus{outline:0;border-color:var(--btn);box-shadow:0 0 0 3px var(--ring)}
.sw{display:inline-flex;align-items:center;gap:9px;font-size:13.5px;font-weight:500;color:var(--text-2);cursor:pointer;user-select:none;white-space:nowrap}
.sw input{appearance:none;-webkit-appearance:none;margin:0;width:36px;height:21px;border-radius:99px;position:relative;cursor:pointer;background:var(--border-strong);transition:background .2s}
.sw input::after{content:"";position:absolute;top:2px;left:2px;width:17px;height:17px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.3);transition:transform .2s}
.sw input:checked{background:var(--btn)}.sw input:checked::after{transform:translateX(15px)}
.table{overflow:clip}
.thead{border-radius:13px 13px 0 0}
.thead,.row{display:grid;grid-template-columns:92px 230px minmax(0,1fr) 92px 124px;gap:4px 18px;align-items:start;padding:0 20px}
.thead{padding-top:11px;padding-bottom:11px;background:var(--surface-2);border-bottom:1px solid var(--border);font-size:11.5px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.day{position:sticky;top:58px;z-index:5;padding:9px 20px;background:var(--surface-2);border-top:1px solid var(--border);border-bottom:1px solid var(--border);font-size:12.5px;font-weight:600;color:var(--text-2)}
.list>.day:first-child{border-top:0}
.row{position:relative;padding-top:13px;padding-bottom:13px;border-bottom:1px solid var(--border);transition:background .12s}
.row:last-child{border-bottom:0}
.row:hover{background:var(--surface-2)}
.row.bad{background:var(--danger-bg)}
.row.bad::before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--danger)}
.tm{padding-top:3px;color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.who{display:flex;align-items:center;gap:11px;min-width:0}
.av{flex:none;width:32px;height:32px;border-radius:50%;display:grid;place-items:center;font-size:11.5px;font-weight:700;
 background:hsl(var(--h) var(--av-s) var(--av-l));color:hsl(var(--h) 55% var(--av-fg))}
.nm{display:flex;flex-direction:column;min-width:0;font-weight:600;font-size:14px;line-height:1.3}
.nm span.t{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.role{display:inline-block;margin-top:2px;width:max-content;padding:0 7px;border-radius:99px;font-size:10.5px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--accent);background:var(--accent-soft)}
.what{padding-top:4px;line-height:1.55;overflow-wrap:anywhere}
.res{margin:3px 0 0;color:var(--muted);font-size:13px}
.fail{margin:3px 0 0;color:var(--danger);font-size:13px;font-weight:600}
.tech{display:none;margin:8px 0 0}.showtech .tech{display:block}
.tech code{display:inline-block;padding:5px 9px;border-radius:7px;background:var(--surface-2);border:1px solid var(--border);color:var(--text-2);font:12px/1.5 var(--mono);word-break:break-all}
.st{padding-top:3px}
.badge{display:inline-flex;align-items:center;gap:6px;padding:2px 9px;border-radius:99px;font-size:12px;font-weight:600;border:1px solid}
.badge::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.ok{color:var(--ok);background:var(--ok-bg);border-color:var(--ok-line)}
.badge.bad{color:var(--danger);background:var(--danger-bg);border-color:var(--danger-line)}
.ip{padding-top:4px;text-align:right;color:var(--muted);font:12.5px var(--mono);font-variant-numeric:tabular-nums}
.empty{display:grid;justify-items:center;gap:6px;padding:72px 20px;text-align:center;color:var(--muted)}
.empty .ic{width:48px;height:48px;border-radius:14px;display:grid;place-items:center;margin-bottom:8px;color:var(--accent);background:var(--accent-soft)}
.empty b{font-size:17px;font-weight:650;color:var(--text)}
.empty.err .ic{color:var(--danger);background:var(--danger-bg)}
.sk{align-items:center}
.sk i{display:block;height:12px;border-radius:6px;background:linear-gradient(90deg,var(--border) 25%,var(--surface-2) 50%,var(--border) 75%);background-size:200% 100%;animation:sh 1.3s linear infinite}
.sk i:nth-child(3){width:70%}
.foot{margin-top:14px;text-align:center;font-size:12.5px;color:var(--muted)}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes sh{to{background-position:-200% 0}}

@media(max-width:960px){
 .auth{grid-template-columns:1fr;grid-template-rows:auto 1fr}
 .aside{padding:22px 24px;gap:0}.aside-body,.aside-foot{display:none}
 .panel{padding:18px 20px 26px}
 .panel-main{place-items:start center;padding-top:24px}
 .stats{grid-template-columns:repeat(3,1fr)}
 .thead{display:none}
 .row{grid-template-columns:1fr auto;grid-template-areas:"who st" "what what" "tm ip";gap:8px 12px;padding:14px 16px}
 .who{grid-area:who}.st{grid-area:st}.what{grid-area:what;padding-top:0}.tm{grid-area:tm;padding:0}.ip{grid-area:ip;padding:0}
 .day{padding:9px 16px}
}
@media(max-width:560px){
 .wrap{padding:22px 14px 60px}.top-in{padding:0 14px}
 .stats{grid-template-columns:1fr 1fr}.stats .stat:first-child{grid-column:1/-1}
 .toolbar #fu,.toolbar #ft{flex:1 1 100%}.toolbar #fr,.toolbar #fn{flex:1 1 calc(50% - 5px)}
 .stat{padding:12px 14px}.stat .v{font-size:24px}.btn-o{height:36px}
 .form h1{font-size:25px}
}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
@media print{.top,.toolbar,.btn-o{display:none!important}body{background:#fff}.card,.stat{box-shadow:none}}
</style>"""

_LOGO = ('<svg viewBox="0 0 64 64" aria-hidden="true"><rect x="10" y="14" width="44" height="38" rx="13" fill="#fff"/>'
         '<rect x="16" y="22" width="32" height="17" rx="8.5" fill="#3730a3"/>'
         '<rect x="22.5" y="26" width="5.5" height="9" rx="2.75" fill="#fff"/>'
         '<rect x="36" y="26" width="5.5" height="9" rx="2.75" fill="#fff"/>'
         '<circle cx="32" cy="7" r="3.4" fill="#fff"/><path d="M32 14V9" stroke="#fff" stroke-width="2.6" stroke-linecap="round"/></svg>')

_ICON_CHECK = ('<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5.2 10.6l3.1 3.1 6.5-6.6" fill="none" stroke="currentColor" '
               'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>')
_ICON_ALERT = ('<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true"><circle cx="10" cy="10" r="8" fill="none" stroke="currentColor" stroke-width="1.6"/>'
               '<path d="M10 6v5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="10" cy="13.8" r="1" fill="currentColor"/></svg>')
_ICON_THEME = ('<svg class="i-moon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M20 14.5A8 8 0 019.5 4 8 8 0 1020 14.5z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>'
               '<svg class="i-sun" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="1.8"/>'
               '<path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>')
_ICON_EYE = ('<svg class="on" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M1.5 12S5.5 5 12 5s10.5 7 10.5 7-4 7-10.5 7S1.5 12 1.5 12z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>'
             '<circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>'
             '<svg class="off" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M3 3l18 18M10.6 5.1A10 10 0 0112 5c6.5 0 10.5 7 10.5 7a17 17 0 01-3.2 4M6.5 6.6C3.3 8.6 1.5 12 1.5 12S5.5 19 12 19a9.9 9.9 0 004.3-1" '
             'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>')

_AUTH_JS = """<script>
function setTheme(t){document.documentElement.setAttribute('data-theme',t);try{localStorage.setItem('mpoplay-theme',t)}catch(e){}}
function toggleTheme(){setTheme(document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark')}
function togglePw(b){var i=b.parentNode.querySelector('input'),show=i.type==='password';i.type=show?'text':'password';
 b.classList.toggle('on',show);b.setAttribute('aria-label',show?'Hide password':'Show password')}
document.addEventListener('input',function(e){var t=e.target,f=t.form;
 if(f&&f.id==='setup'&&(t.name==='password'||t.name==='password2')){var a=f.elements['password'],b=f.elements['password2'];
  b.setCustomValidity(b.value&&a.value!==b.value?'Passwords do not match':'')}});
document.addEventListener('submit',function(e){var b=e.target.querySelector('.btn');if(b){b.classList.add('busy');b.disabled=true}});
addEventListener('pageshow',function(){document.querySelectorAll('.btn.busy').forEach(function(b){b.classList.remove('busy');b.disabled=false})});
</script>"""


# ---------- FUTURISTIC parallax scene (sign-in + first-setup pages) ----------
_PX_FONTS = ('<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@500;600;700&display=swap" rel="stylesheet">')

_PX_STYLE = """
<style>
@property --a{syntax:'<angle>';initial-value:0deg;inherits:false}
:root{
 --px-bg1:#f2f8ff;--px-bg2:#e4edff;--px-bg3:#f1e2ff;
 --px-neon:#0891b2;--px-neon2:#a21caf;--px-line:rgba(8,145,178,.34);
 --px-far:#c3d1f0;--px-near:#a5b8e2;--px-win:#0e7490;--px-win2:#a21caf;--px-star:rgba(8,145,178,.7);
 --px-fg:#0b1b3a;--px-fg2:#3f567a;
 --px-card:rgba(255,255,255,.72);--px-card-line:rgba(8,145,178,.28);
 --px-glow:0 0 40px rgba(8,145,178,.25);
 --px-card-shadow:0 30px 80px -24px rgba(30,58,138,.4)}
[data-theme="dark"]{
 --px-bg1:#02030a;--px-bg2:#080c26;--px-bg3:#1e0a40;
 --px-neon:#22d3ee;--px-neon2:#e879f9;--px-line:rgba(34,211,238,.38);
 --px-far:#0c1236;--px-near:#060a20;--px-win:#22d3ee;--px-win2:#e879f9;--px-star:#9be9ff;
 --px-fg:#e6faff;--px-fg2:#8fb3c9;
 --px-card:rgba(4,10,28,.64);--px-card-line:rgba(34,211,238,.24);
 --px-glow:0 0 60px rgba(34,211,238,.22);
 --px-card-shadow:0 30px 100px -20px rgba(0,0,0,.9)}

html{overflow-x:hidden}
body.px{margin:0;min-height:100vh;overflow-x:hidden;background:var(--px-bg1);color:var(--px-fg)}

/* ---- fixed scene ---- */
.px-scene{position:fixed;inset:0;overflow:hidden;z-index:0;pointer-events:none;
 background:radial-gradient(ellipse 80% 60% at 50% 70%,var(--px-bg3),transparent 70%),linear-gradient(180deg,var(--px-bg1),var(--px-bg2) 65%,var(--px-bg3))}
.px-l{position:absolute;inset:-6% -5%;will-change:transform}
.px-l svg{position:absolute;left:0;bottom:0;width:100%;height:100%;display:block}
.px-dots i{position:absolute;bottom:-10px;width:2px;height:2px;border-radius:50%;background:var(--px-star);box-shadow:0 0 6px var(--px-star);opacity:0;animation:rise linear infinite}
.px-planet{position:absolute;right:11%;top:11%;width:clamp(90px,11vw,170px);aspect-ratio:1;border-radius:50%;
 background:radial-gradient(circle at 32% 30%,#fff 0,var(--px-neon2) 38%,#1b0b3f 78%);box-shadow:0 0 70px 6px color-mix(in srgb,var(--px-neon2) 45%,transparent),inset -14px -10px 30px rgba(0,0,0,.55)}
.px-planet::after{content:"";position:absolute;left:-45%;right:-45%;top:38%;height:24%;border-radius:50%;border:2px solid color-mix(in srgb,var(--px-neon) 80%,transparent);
 transform:rotate(-16deg);box-shadow:0 0 18px var(--px-neon),inset 0 0 14px var(--px-neon)}
.px-rings{position:absolute;left:50%;top:46%;width:min(115vmin,1050px);aspect-ratio:1;transform:translate(-50%,-50%)}
.px-rings svg{position:absolute;inset:0;width:100%;height:100%;fill:none;stroke:var(--px-neon);opacity:.5}
.px-rings .r1{animation:rot 90s linear infinite}.px-rings .r2{animation:rot 60s linear infinite reverse}.px-rings .r3{animation:rot 140s linear infinite}
.px-rings g{transform-origin:50% 50%}
.px-halo{position:absolute;left:0;right:0;bottom:30%;height:38%;background:radial-gradient(ellipse 60% 100% at 50% 100%,color-mix(in srgb,var(--px-neon) 38%,transparent),transparent 70%);filter:blur(10px)}
.px-sky .w{animation:tw 4s ease-in-out infinite}
.px-floor{position:absolute;left:-10%;right:-10%;bottom:-8%;height:44%;perspective:340px;perspective-origin:50% 0;overflow:hidden;
 background:linear-gradient(180deg,color-mix(in srgb,var(--px-neon) 16%,var(--px-bg2)),var(--px-bg1) 88%)}
.px-floor i{position:absolute;left:-90%;right:-90%;top:0;height:320%;transform-origin:50% 0;transform:rotateX(74deg);
 background-image:linear-gradient(var(--px-line) 2px,transparent 2px),linear-gradient(90deg,var(--px-line) 2px,transparent 2px);
 background-size:80px 80px;animation:grid 2.6s linear infinite;
 -webkit-mask-image:linear-gradient(180deg,#000,rgba(0,0,0,.55) 70%);mask-image:linear-gradient(180deg,#000,rgba(0,0,0,.55) 70%)}
.px-hline{position:absolute;left:0;right:0;bottom:calc(44% - 8% - 1px);height:2px;background:linear-gradient(90deg,transparent,var(--px-neon),var(--px-neon2),var(--px-neon),transparent);box-shadow:0 0 22px 2px var(--px-neon);opacity:.9}
.px-scan{position:absolute;inset:0;background:repeating-linear-gradient(0deg,rgba(255,255,255,.022) 0 1px,transparent 1px 3px);mix-blend-mode:overlay}
.px-vig{position:absolute;inset:0;background:radial-gradient(ellipse at 50% 50%,transparent 45%,rgba(0,0,10,.55) 100%)}
[data-theme="light"] .px-vig{background:radial-gradient(ellipse at 50% 50%,transparent 60%,rgba(80,100,170,.2) 100%)}
[data-theme="light"] .px-scan{display:none}

/* HUD corners */
.px-br{position:fixed;z-index:4;width:34px;height:34px;border:2px solid var(--px-neon);opacity:.7;pointer-events:none;filter:drop-shadow(0 0 5px var(--px-neon))}
.px-br.tl{top:66px;left:18px;border-right:0;border-bottom:0}.px-br.tr{top:66px;right:18px;border-left:0;border-bottom:0}
.px-br.bl{bottom:44px;left:18px;border-right:0;border-top:0}.px-br.br{bottom:44px;right:18px;border-left:0;border-top:0}

/* ---- content ---- */
.px-top{position:fixed;z-index:5;top:0;left:0;right:0;display:flex;justify-content:space-between;align-items:center;padding:16px 26px}
.px-brand{display:flex;align-items:center;gap:12px;font:600 13px 'Orbitron',var(--sans);letter-spacing:.2em;text-transform:uppercase;color:var(--px-fg)}
.px-status{display:flex;align-items:center;gap:8px;font:500 11.5px var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--px-fg2)}
.px-status::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--px-neon);box-shadow:0 0 10px var(--px-neon);animation:tw 1.8s ease-in-out infinite}
.px-top .icon-btn{background:var(--px-card);border-color:var(--px-card-line);color:var(--px-neon);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px)}
.px-top .mark{background:linear-gradient(145deg,var(--px-neon),var(--px-neon2));box-shadow:0 0 18px color-mix(in srgb,var(--px-neon) 60%,transparent)}
.px-stage{overflow:clip;position:relative;z-index:2;min-height:100vh;min-height:100svh;display:grid;place-items:center;padding:78px 20px 66px;perspective:1300px}
.px-stack{width:100%;max-width:420px;display:grid;gap:18px;justify-items:center}
.px-stack>*{min-width:0}
.px-hero{text-align:center;animation:up .8s .05s both cubic-bezier(.2,.7,.2,1)}
.px-hero .mark{display:none}
.px-hero h2{font:600 clamp(15px,1.8vw,19px)/1.4 'Orbitron',var(--sans);letter-spacing:.06em;color:var(--px-fg);text-shadow:0 0 22px color-mix(in srgb,var(--px-neon) 55%,transparent)}
.px-hero p{margin:8px auto 0;max-width:30em;color:var(--px-fg2);font-size:13.5px}
.px-card{position:relative;width:100%;padding:30px 28px 24px;border-radius:18px;transform-style:preserve-3d;will-change:transform;
 --text:var(--px-fg);--text-2:var(--px-fg2);--muted:var(--px-fg2);--accent:var(--px-neon);--ring:color-mix(in srgb,var(--px-neon) 32%,transparent);
 --surface:color-mix(in srgb,var(--px-bg1) 70%,transparent);--surface-2:color-mix(in srgb,var(--px-neon) 10%,transparent);
 --border:var(--px-card-line);--border-strong:color-mix(in srgb,var(--px-neon) 40%,transparent);--btn:var(--px-neon);
 background:var(--px-card);border:1px solid var(--px-card-line);box-shadow:var(--px-card-shadow),var(--px-glow);
 -webkit-backdrop-filter:blur(20px) saturate(1.5);backdrop-filter:blur(20px) saturate(1.5);animation:up .8s .15s both cubic-bezier(.2,.7,.2,1)}
.px-card::before{content:"";position:absolute;inset:-1px;border-radius:inherit;padding:1.5px;pointer-events:none;
 background:conic-gradient(from var(--a),transparent 0 55%,var(--px-neon) 75%,var(--px-neon2) 90%,transparent);
 -webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask:linear-gradient(#000 0 0) content-box exclude,linear-gradient(#000 0 0);
 animation:pxa 5s linear infinite}
.px-card::after{content:"";position:absolute;left:24px;right:24px;top:-1px;height:2px;background:linear-gradient(90deg,transparent,var(--px-neon),transparent);box-shadow:0 0 14px var(--px-neon);opacity:.9}
.px-card h1{font:600 22px/1.25 'Orbitron',var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--px-fg)}
.px-card .sub{margin:8px 0 20px;color:var(--px-fg2);font-size:14px}
.px-card .field label{font-size:11.5px;letter-spacing:.12em;text-transform:uppercase;color:var(--px-fg2)}
.px-card .field input{height:46px;border-radius:8px;color:var(--px-fg);background:var(--surface);border-color:var(--border-strong)}
.px-card .field input:focus{border-color:var(--px-neon);box-shadow:0 0 0 3px var(--ring),0 0 22px color-mix(in srgb,var(--px-neon) 35%,transparent)}
.px-card .eye{color:var(--px-fg2)}.px-card .eye:hover{background:var(--surface-2);color:var(--px-neon)}
.px-card .btn{height:48px;border-radius:8px;font:600 13.5px 'Orbitron',var(--sans);letter-spacing:.18em;text-transform:uppercase;color:#03101c;
 background:linear-gradient(90deg,var(--px-neon),var(--px-neon2));box-shadow:0 0 26px color-mix(in srgb,var(--px-neon) 45%,transparent),inset 0 1px 0 rgba(255,255,255,.4);transition:filter .15s,transform .1s,box-shadow .2s}
[data-theme="light"] .px-card .btn{color:#fff}
.px-card .btn:hover{filter:brightness(1.12);box-shadow:0 0 40px color-mix(in srgb,var(--px-neon) 65%,transparent),inset 0 1px 0 rgba(255,255,255,.4)}
.px-card .btn.busy::after{border-color:rgba(0,0,0,.25);border-top-color:#03101c}
.px-card .hint{margin-top:16px;padding-top:14px;color:var(--px-fg2);font-size:12.5px;border-top:1px dashed var(--px-card-line)}
.px-card .alert{border-radius:8px}
.px-chips{display:none;flex-direction:column;align-items:center;flex-wrap:nowrap;width:100%;min-width:0;gap:8px;justify-content:center;animation:up .8s .3s both cubic-bezier(.2,.7,.2,1)}
.px-chips span{white-space:nowrap;display:inline-flex;align-items:center;gap:7px;padding:6px 12px;border-radius:6px;font:500 11.5px var(--mono);letter-spacing:.04em;color:var(--px-fg);
 background:var(--px-card);border:1px solid var(--px-card-line);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px)}
.px-chips svg{width:14px;height:14px;color:var(--px-neon)}
.px-foot{position:fixed;z-index:3;left:0;right:0;bottom:12px;text-align:center;font:500 11px var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--px-fg2);pointer-events:none}

@keyframes up{from{opacity:0;transform:translateY(22px)}to{opacity:1;transform:none}}
@keyframes tw{0%,100%{opacity:.25}50%{opacity:1}}
@keyframes rot{to{transform:rotate(360deg)}}
@keyframes pxa{to{--a:360deg}}
@keyframes grid{from{background-position:0 0}to{background-position:0 80px}}
@keyframes rise{0%{transform:translateY(0);opacity:0}15%{opacity:.9}100%{transform:translateY(-105vh);opacity:0}}
@media(min-height:860px){.px-chips{display:flex}}
@media(max-width:560px){.px-chips{display:none!important}}
@media(max-width:760px){.px-status{display:none}.px-br{display:none}}
@media(max-width:560px){.px-top{padding:14px 16px}.px-brand{font-size:11px}.px-stage{padding:72px 14px 56px}.px-card{padding:24px 20px 20px}.px-card h1{font-size:19px}}
@media(prefers-reduced-motion:reduce){.px-rings g,.px-floor i,.px-dots i,.px-sky .w,.px-card::before,.px-hero,.px-card,.px-chips{animation:none!important}.px-dots i{opacity:.6}}
</style>"""

_PX_SCENE = """<div class="px-scene" aria-hidden="true">
 <div class="px-l px-dots" data-depth="0.15" id="pxDots"></div>
 <div class="px-l" data-depth="0.25"><div class="px-planet"></div></div>
 <div class="px-l" data-depth="0.4"><div class="px-rings">
  <svg viewBox="0 0 400 400"><g class="r1"><circle cx="200" cy="200" r="196" stroke-width="1" stroke-dasharray="2 9"/><circle cx="200" cy="200" r="178" stroke-width="2" stroke-dasharray="90 40 30 60"/></g></svg>
  <svg viewBox="0 0 400 400"><g class="r2"><circle cx="200" cy="200" r="150" stroke-width="1.2" stroke-dasharray="4 6"/><circle cx="200" cy="200" r="132" stroke-width="2.4" stroke-dasharray="40 120 10 80" stroke="var(--px-neon2)"/></g></svg>
  <svg viewBox="0 0 400 400"><g class="r3"><circle cx="200" cy="200" r="100" stroke-width="1" stroke-dasharray="1 5"/></g></svg>
 </div></div>
 <div class="px-l" data-depth="0.5"><div class="px-halo"></div></div>
 <div class="px-l px-sky" data-depth="0.8" id="pxFar"></div>
 <div class="px-l px-sky" data-depth="1.3" id="pxNear"></div>
 <div class="px-l" data-depth="1.9"><div class="px-floor"><i></i></div><div class="px-hline"></div></div>
 <div class="px-scan"></div><div class="px-vig"></div>
</div>
<i class="px-br tl"></i><i class="px-br tr"></i><i class="px-br bl"></i><i class="px-br br"></i>"""

_PX_JS = """<script>
(function(){
 var reduce=matchMedia('(prefers-reduced-motion: reduce)').matches,seed=7;
 function r(){seed=(seed*16807)%2147483647;return seed/2147483647}
 function sky(id,n,wmin,wmax,hmin,hmax,base,fill,winRate,op){
  var el=document.getElementById(id);if(!el)return;
  var x=-20,h='<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMax slice">';
  while(x<1480){var w=wmin+r()*(wmax-wmin),bh=hmin+r()*(hmax-hmin),y=base-bh;
   h+='<rect x="'+x.toFixed(0)+'" y="'+y.toFixed(0)+'" width="'+w.toFixed(0)+'" height="'+(bh+260).toFixed(0)+'" fill="'+fill+'" opacity="'+op+'"/>';
   if(r()>.72)h+='<rect x="'+(x+w/2-1).toFixed(0)+'" y="'+(y-22).toFixed(0)+'" width="2" height="22" fill="'+fill+'" opacity="'+op+'"/>';
   for(var wy=y+10;wy<base-6;wy+=14){for(var wx=x+6;wx<x+w-8;wx+=12){
     if(r()<winRate){var c=r()>.8?'var(--px-win2)':'var(--px-win)';
      h+='<rect class="w" style="animation-delay:'+(-r()*4).toFixed(2)+'s" x="'+wx.toFixed(0)+'" y="'+wy.toFixed(0)+'" width="4" height="6" fill="'+c+'" opacity=".75"/>'}}}
   x+=w+(r()*8);}
  el.innerHTML=h+'</svg>'}
 sky('pxFar',0,40,90,120,300,720,'var(--px-far)',.05,.95);
 sky('pxNear',0,50,120,80,360,760,'var(--px-near)',.1,1);
 var d=document.getElementById('pxDots');
 if(d){var f=document.createDocumentFragment();
  for(var i=0;i<70;i++){var s=document.createElement('i');
   s.style.left=(Math.random()*100)+'%';var z=Math.random()*2+1.5;s.style.width=s.style.height=z+'px';
   s.style.animationDuration=(8+Math.random()*14)+'s';s.style.animationDelay=(-Math.random()*20)+'s';f.appendChild(s)}
  d.appendChild(f)}
 var layers=[].slice.call(document.querySelectorAll('[data-depth]')),card=document.querySelector('.px-card'),hero=document.querySelector('.px-hero');
 var mx=0,my=0,tx=0,ty=0,run=false;
 function clamp(v){return Math.max(-1,Math.min(1,v))}
 function move(x,y){mx=clamp((x/innerWidth-.5)*2);my=clamp((y/innerHeight-.5)*2);kick()}
 addEventListener('mousemove',function(e){move(e.clientX,e.clientY)},{passive:true});
 addEventListener('touchmove',function(e){var t=e.touches[0];if(t)move(t.clientX,t.clientY)},{passive:true});
 addEventListener('deviceorientation',function(e){if(e.gamma==null)return;mx=clamp(e.gamma/30);my=clamp((e.beta-45)/30);kick()});
 addEventListener('scroll',kick,{passive:true});
 addEventListener('mouseleave',function(){mx=0;my=0;kick()});
 function kick(){if(reduce||run)return;run=true;requestAnimationFrame(frame)}
 function frame(){
  tx+=(mx-tx)*.08;ty+=(my-ty)*.08;var sy=window.scrollY||0;
  for(var i=0;i<layers.length;i++){var l=layers[i],k=parseFloat(l.getAttribute('data-depth'));
   l.style.transform='translate3d('+(-tx*k*22).toFixed(2)+'px,'+(-ty*k*10-sy*k*.16).toFixed(2)+'px,0)'}
  if(card)card.style.transform='rotateY('+(tx*6).toFixed(2)+'deg) rotateX('+(-ty*6).toFixed(2)+'deg)';
  if(hero)hero.style.transform='translate3d('+(tx*-8).toFixed(2)+'px,'+(ty*-6).toFixed(2)+'px,0)';
  if(Math.abs(mx-tx)>.001||Math.abs(my-ty)>.001){requestAnimationFrame(frame)}else{run=false}
 }
 kick();
})();
</script>"""


def _auth_page(*, title: str, brand: str, aside_title: str, aside_text: str, points, heading: str,
               sub: str, error: str, form_id: str, action: str, fields: str, button: str, hint: str) -> str:
    err = f'<div class="alert" role="alert">{_ICON_ALERT}<span>{escape(error)}</span></div>' if error else ''
    chips = ''.join(f'<span>{_ICON_CHECK}{escape(p)}</span>' for p in points)
    hint_html = f'<p class="hint">{hint}</p>' if hint else ''
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} - {escape(brand)}</title>{_THEME_JS}{_FONTS}{_PX_FONTS}{_STYLE}{_PX_STYLE}</head><body class="px">
{_PX_SCENE}
<header class="px-top">
 <div class="px-brand"><span class="mark sm">{_LOGO}</span>{escape(brand)}</div>
 <div class="px-status">Secure channel</div>
 <button class="icon-btn" type="button" onclick="toggleTheme()" aria-label="Switch light / dark theme">{_ICON_THEME}</button>
</header>
<main class="px-stage"><div class="px-stack">
 <div class="px-hero"><h2>{escape(aside_title)}</h2><p>{escape(aside_text)}</p></div>
 <form class="px-card form" id="{form_id}" method="post" action="{action}">
  <h1>{escape(heading)}</h1>
  <p class="sub">{escape(sub)}</p>{err}
  {fields}
  <button class="btn" type="submit">{escape(button)}</button>
  {hint_html}
 </form>
 <div class="px-chips">{chips}</div>
</div></main>
<div class="px-foot">Secure sign-in &middot; sessions last {SESSION_HOURS} hours</div>
{_AUTH_JS}{_PX_JS}</body></html>"""


def _login_page(error: str = '', username: str = '') -> str:
    mode = _state.get('mode', 'node')
    user_field = (f'<div class="field"><label for="u">Username</label>'
                  f'<input id="u" name="username" value="{escape(username)}" placeholder="Enter your username" autofocus '
                  f'autocomplete="username" maxlength="40" required></div>')
    if mode == 'master':
        brand = 'MPOPLAY MASTER'
        sub = 'Sign in to the Master Dashboard.'
        fields = user_field + (
            '<div class="field"><label for="p">Password <span class="opt">Admins only</span></label>'
            '<div class="pw"><input id="p" name="password" type="password" placeholder="Enter your password" '
            'autocomplete="current-password" maxlength="200">'
            f'<button class="eye" type="button" onclick="togglePw(this)" aria-label="Show password">{_ICON_EYE}</button></div></div>')
        hint = ('Operators and viewers only need their username. Admins also need their password. '
                'No account? Ask your administrator.')
        aside_title = 'Control every Node from one dashboard.'
        aside_text = 'Manage Nodes, accounts and access for your withdrawal automation from a single place.'
        points = ('Role-based access for admins, operators and viewers',
                  'Every sensitive action is recorded in the audit log',
                  'Push user accounts to your Nodes and keep them in sync')
    else:
        brand = 'MPOPLAY AUTO WD'
        sub = 'Enter your username to open this Node. Accounts are created on the Master.'
        fields = user_field
        hint = 'No account? Ask your admin to register you on the Master Dashboard.'
        aside_title = 'Withdrawal automation, under control.'
        aside_text = 'Monitor and operate withdrawals on this Node with an accountable, role-based workspace.'
        points = ('Role-based access for admins, operators and viewers',
                  'Every sensitive action is recorded in the audit log',
                  'Accounts are managed centrally on the Master')
    return _auth_page(title='Sign in', brand=brand, aside_title=aside_title, aside_text=aside_text, points=points,
                      heading='Welcome back', sub=sub, error=error, form_id='login', action='/login',
                      fields=fields, button='Sign in', hint=hint)


def _setup_page(error: str = '') -> str:
    eye = f'<button class="eye" type="button" onclick="togglePw(this)" aria-label="Show password">{_ICON_EYE}</button>'
    fields = (
        '<div class="field"><label for="u">Admin username</label>'
        '<input id="u" name="username" placeholder="e.g. admin" autocomplete="username" minlength="3" maxlength="40" autofocus required>'
        '<p class="note">3-40 characters: letters, numbers, dot, dash or underscore.</p></div>'
        '<div class="field"><label for="d">Display name <span class="opt">Optional</span></label>'
        '<input id="d" name="display_name" placeholder="e.g. Administrator" maxlength="60"></div>'
        '<div class="field"><label for="p">Password</label><div class="pw">'
        f'<input id="p" name="password" type="password" placeholder="At least {MIN_PASSWORD_LENGTH} characters" '
        f'autocomplete="new-password" minlength="{MIN_PASSWORD_LENGTH}" required>{eye}</div></div>'
        '<div class="field"><label for="p2">Repeat password</label><div class="pw">'
        f'<input id="p2" name="password2" type="password" placeholder="Repeat the password" autocomplete="new-password" required>{eye}</div></div>')
    return _auth_page(title='First setup', brand='MPOPLAY SETUP',
                      aside_title='Let’s create your first admin.',
                      aside_text='This is a one-time step. The page disappears as soon as one account exists.',
                      points=('Passwords are stored as salted hashes, never in plain text',
                              'Add operators and viewers after you sign in',
                              'You can change your password at any time'),
                      heading='Create the first admin', sub='This page disappears as soon as one account exists.',
                      error=error, form_id='setup', action='/setup', fields=fields, button='Create admin', hint='')


_AUDIT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Audit log - MPOPLAY</title>@@HEAD@@</head><body>
<header class="top"><div class="top-in">
 <div class="crumb"><a class="mark sm" href="/" aria-label="Dashboard">@@LOGO@@</a><a class="back" href="/">Dashboard</a><span class="sep">/</span><b>Audit log</b></div>
 <button class="icon-btn" type="button" onclick="toggleTheme()" aria-label="Switch light / dark theme">@@THEME@@</button>
</div></header>
<main class="wrap">
 <div class="head">
  <div><h1>Audit log</h1><p class="lede" id="sum">Loading...</p></div>
  <button class="btn-o" type="button" onclick="logs()"><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M20 12a8 8 0 11-2.4-5.7M20 4v5h-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>Refresh</button>
 </div>
 <section class="stats">
  <div class="stat"><div class="k">Actions shown</div><div class="v" id="s-total">-</div></div>
  <div class="stat"><div class="k">People</div><div class="v" id="s-ppl">-</div></div>
  <div class="stat" id="s-badcard"><div class="k">Did not go through</div><div class="v" id="s-bad">-</div></div>
 </section>
 <section class="card toolbar">
  <div class="filters">
   <select id="fu" aria-label="Person"><option value="">Everyone</option></select>
   <select id="fr" aria-label="Role"><option value="">All roles</option><option>admin</option><option>operator</option><option>viewer</option></select>
   <input type="text" id="fn" placeholder="Node ID" aria-label="Node">
   <input type="text" id="ft" placeholder="Search actions or tickets" aria-label="Search">
  </div>
  <div class="toggles">
   <label class="sw"><input type="checkbox" id="fp">Only problems</label>
   <label class="sw"><input type="checkbox" id="fx">Technical details</label>
  </div>
 </section>
 <section class="card table">
  <div class="thead"><div>Time</div><div>User</div><div>Action</div><div>Status</div><div style="text-align:right">IP address</div></div>
  <div id="list" class="list"></div>
 </section>
 <p class="foot" id="stamp"></p>
</main>
@@AUTHJS@@
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const MONTHS=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const ICON_LIST='<svg viewBox="0 0 24 24" width="24" height="24"><path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
const ICON_WARN='<svg viewBox="0 0 24 24" width="24" height="24"><path d="M12 8v5M12 16.5h.01M10.3 3.9L2.6 17.4A2 2 0 004.3 20.4h15.4a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
function dayLabel(s){const [y,m,d]=s.split('-').map(Number),n=new Date(),
 diff=Math.round((new Date(n.getFullYear(),n.getMonth(),n.getDate())-new Date(y,m-1,d))/864e5);
 return diff===0?'Today':diff===1?'Yesterday':d+' '+MONTHS[m-1]+' '+y}
function hue(s){let h=0;for(const ch of String(s||'?'))h=(h*31+ch.charCodeAt(0))%360;return h}
function ini(u){return String(u||'?').split(' ').filter(Boolean).map(w=>w[0]).join('').slice(0,2).toUpperCase()||'?'}
function empty(title,text,isErr){return '<div class="empty'+(isErr?' err':'')+'"><div class="ic">'+(isErr?ICON_WARN:ICON_LIST)+'</div><b>'+esc(title)+'</b><span>'+esc(text)+'</span></div>'}
function skeleton(){$('list').innerHTML=Array(6).fill('<div class="row sk"><i></i><i></i><i></i></div>').join('')}
function stats(t,p,b){$('s-total').textContent=t;$('s-ppl').textContent=p;$('s-bad').textContent=b;$('s-badcard').classList.toggle('warn',b>0)}
function tech(){$('list').classList.toggle('showtech',$('fx').checked)}
async function names(){
 try{const r=await (await fetch('/api/users')).json();
  $('fu').innerHTML='<option value="">Everyone</option>'+(r.users||[]).map(u=>{
   const id=u.username||u.name,label=u.name&&u.name!==id?u.name+' ('+id+')':id;
   return '<option value="'+esc(id)+'">'+esc(label)+'</option>'}).join('')}catch(e){}}
async function logs(){
 const q=new URLSearchParams({user:$('fu').value,role:$('fr').value,node:$('fn').value,text:$('ft').value,limit:300,problems:$('fp').checked?1:0});
 skeleton();
 let E;
 try{const res=await fetch('/api/audit?'+q);if(!res.ok)throw new Error('HTTP '+res.status);E=(await res.json()).entries||[]}
 catch(err){$('sum').textContent='';stats('-','-','-');$('list').innerHTML=empty('Could not load the audit log','Check your connection and press Refresh.',true);return}
 const bad=E.filter(e=>e.ok===false).length,ppl=new Set(E.map(e=>e.user)).size;
 stats(E.length,ppl,bad);
 $('sum').textContent=E.length?'Showing '+E.length+(E.length==1?' action':' actions')+' by '+ppl+(ppl==1?' person.':' people.')+
  (bad?' '+bad+' did not go through.':' Everything went through.'):'No matching actions.';
 $('stamp').textContent='Updated '+new Date().toLocaleTimeString();
 if(!E.length){$('list').innerHTML=empty('Nothing to show','Actions appear here as soon as someone uses the dashboard.');return}
 let last='',h='';
 for(const e of E){
  const day=(e.time||'').slice(0,10);
  if(day!==last){last=day;h+='<div class="day">'+esc(dayLabel(day))+'</div>'}
  const b=e.ok===false;
  const role=e.role?'<span class="role">'+esc(e.role)+'</span>':'';
  const nodeInfo=(e.node_id||e.target_node)?' · node '+esc(e.node_id||'')+(e.target_node?' → '+esc(e.target_node):''):'';
  const t=e.method?'<div class="tech"><code>'+esc(e.method+' '+e.path+' ['+e.status+']')+nodeInfo+(e.body?' '+esc(JSON.stringify(e.body)):'')+'</code></div>':'';
  const note=b?'<div class="fail">Did not go through'+(e.result?': '+esc(e.result):'')+'</div>':(e.result?'<div class="res">'+esc(e.result)+'</div>':'');
  h+='<div class="row'+(b?' bad':'')+'">'
   +'<div class="tm">'+esc((e.time||'').slice(11))+'</div>'
   +'<div class="who"><span class="av" style="--h:'+hue(e.user)+'">'+esc(ini(e.user))+'</span><span class="nm"><span class="t">'+esc(e.user)+'</span>'+role+'</span></div>'
   +'<div class="what">'+esc(e.summary)+note+t+'</div>'
   +'<div class="st"><span class="badge '+(b?'bad':'ok')+'">'+(b?'Failed':'Success')+'</span></div>'
   +'<div class="ip">'+esc(e.ip||'')+'</div></div>'}
 $('list').innerHTML=h}
let _dt;
$('fu').onchange=logs;$('fr').onchange=logs;$('fp').onchange=logs;$('fx').onchange=tech;
$('fn').oninput=$('ft').oninput=()=>{clearTimeout(_dt);_dt=setTimeout(logs,350)};
$('ft').onkeydown=e=>{if(e.key==='Enter'){clearTimeout(_dt);logs()}};
names();logs();
</script></body></html>"""
_AUDIT_PAGE = (_AUDIT_PAGE.replace('@@HEAD@@', _THEME_JS + _FONTS + _STYLE)
               .replace('@@LOGO@@', _LOGO).replace('@@THEME@@', _ICON_THEME).replace('@@AUTHJS@@', _AUTH_JS))


# =============================================================================
# Login throttling
# =============================================================================
def _rate_key(username: str) -> str:
    return f"{_client_ip()}|{username}"


def _check_rate(username: str):
    key = _rate_key(username)
    now = time.time()
    with _fail_lock:
        rec = _failures.get(key)
        if not rec:
            return True, 0
        if rec.get('lock_until', 0) > now:
            return False, int(rec['lock_until'] - now)
        if now - rec.get('first', now) > LOGIN_LOCK_MINUTES * 60:
            _failures.pop(key, None)
            return True, 0
        return True, 0


def _record_failure(username: str):
    key = _rate_key(username)
    now = time.time()
    with _fail_lock:
        rec = _failures.setdefault(key, {'count': 0, 'first': now, 'lock_until': 0})
        if now - rec['first'] > LOGIN_LOCK_MINUTES * 60:
            rec.update(count=0, first=now, lock_until=0)
        rec['count'] += 1
        if rec['count'] >= MAX_LOGIN_FAILURES:
            rec['lock_until'] = now + LOGIN_LOCK_MINUTES * 60


def _clear_failures(username: str):
    with _fail_lock:
        _failures.pop(_rate_key(username), None)


# =============================================================================
# User operations
# =============================================================================
def get_user(username: str) -> dict | None:
    return _read_users().get(_normalize_username(username))


def create_user(username, password='', role=DEFAULT_ROLE, display_name='', nodes=None,
                enabled=True, must_change_password=True) -> dict:
    username = _normalize_username(username)
    if not _valid_username(username):
        raise ValueError('Username must be 3-40 characters: letters, numbers, dot, dash or underscore')
    role = _normalize_role(role)
    password = str(password or '')
    if password:
        if not _valid_password(password):
            raise ValueError(f'Password must be at least {MIN_PASSWORD_LENGTH} characters')
        password_hash = hash_password(password)
        change_password = bool(must_change_password)
    elif _role_needs_password(role):
        raise ValueError(f'Admins need a password of at least {MIN_PASSWORD_LENGTH} characters')
    else:
        password_hash = ''
        change_password = False
    with _lock:
        db = _read_db()
        if username in db['users']:
            raise ValueError('That username already exists')
        user = {
            'username': username,
            'display_name': (display_name or username).strip()[:60],
            'name': (display_name or username).strip()[:60],
            'role': role,
            'password_hash': password_hash,
            'enabled': bool(enabled),
            'nodes': _normalize_nodes(nodes),
            'created': _now(),
            'updated': _now(),
            'last_login': '',
            'must_change_password': change_password,
        }
        db['users'][username] = user
        _write_db(db)
    _write_audit({'time': _now(), 'user': (getattr(g, 'user', {}) or {}).get('username', 'system') if has_request_context() else 'system',
                  'role': (getattr(g, 'user', {}) or {}).get('role', '') if has_request_context() else 'admin',
                  'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                  'summary': f"Created user '{username}' with role '{role}'", 'ok': True,
                  'target_node': _state.get('node_id', '')})
    _notify_users_changed()
    return _public_user(user, True)


def update_user(username, **fields) -> dict:
    username = _normalize_username(username)
    with _lock:
        db = _read_db()
        user = db['users'].get(username)
        if not user:
            raise ValueError('User not found')
        if 'role' in fields and fields['role'] is not None:
            new_role = _normalize_role(fields['role'])
            if user.get('role') == 'admin' and new_role != 'admin':
                others = [u for k, u in db['users'].items()
                          if k != username and u.get('role') == 'admin' and u.get('enabled')]
                if not others:
                    raise ValueError('Cannot remove the last admin')
            user['role'] = new_role
        if 'enabled' in fields and fields['enabled'] is not None:
            new_enabled = bool(fields['enabled'])
            if user.get('role') == 'admin' and not new_enabled:
                others = [u for k, u in db['users'].items()
                          if k != username and u.get('role') == 'admin' and u.get('enabled')]
                if not others:
                    raise ValueError('Cannot disable the last admin')
            user['enabled'] = new_enabled
        if 'nodes' in fields and fields['nodes'] is not None:
            user['nodes'] = _normalize_nodes(fields['nodes'])
        if 'display_name' in fields and fields['display_name'] is not None:
            name = str(fields['display_name']).strip()[:60] or username
            user['display_name'] = name
            user['name'] = name
        if 'must_change_password' in fields and fields['must_change_password'] is not None:
            user['must_change_password'] = bool(fields['must_change_password'])
        if fields.get('password'):
            if not _valid_password(fields['password']):
                raise ValueError(f'Password must be at least {MIN_PASSWORD_LENGTH} characters')
            user['password_hash'] = hash_password(fields['password'])
            user['must_change_password'] = bool(fields.get('must_change_password', False))
        if user.get('role') == 'admin' and not user.get('password_hash'):
            raise ValueError(f'Admins need a password of at least {MIN_PASSWORD_LENGTH} characters')
        user['updated'] = _now()
        db['users'][username] = user
        _write_db(db)
    _write_audit({'time': _now(), 'user': (getattr(g, 'user', {}) or {}).get('username', 'system') if has_request_context() else 'system',
                  'role': (getattr(g, 'user', {}) or {}).get('role', '') if has_request_context() else 'admin',
                  'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                  'summary': f"Updated user '{username}'", 'ok': True,
                  'target_node': _state.get('node_id', '')})
    _notify_users_changed()
    return _public_user(user, True)


def delete_user(username) -> bool:
    username = _normalize_username(username)
    with _lock:
        db = _read_db()
        user = db['users'].get(username)
        if not user:
            raise ValueError('User not found')
        if user.get('role') == 'admin':
            others = [u for k, u in db['users'].items()
                      if k != username and u.get('role') == 'admin' and u.get('enabled')]
            if not others:
                raise ValueError('Cannot delete the last admin')
        del db['users'][username]
        _write_db(db)
    _write_audit({'time': _now(), 'user': (getattr(g, 'user', {}) or {}).get('username', 'system') if has_request_context() else 'system',
                  'role': (getattr(g, 'user', {}) or {}).get('role', '') if has_request_context() else 'admin',
                  'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                  'summary': f"Deleted user '{username}'", 'ok': True,
                  'target_node': _state.get('node_id', '')})
    _notify_users_changed()
    return True


def reset_password(username, new_password=None):
    username = _normalize_username(username)
    generated = new_password is None or new_password == ''
    if generated:
        new_password = secrets.token_urlsafe(9)
    if not _valid_password(new_password):
        raise ValueError(f'Password must be at least {MIN_PASSWORD_LENGTH} characters')
    update_user(username, password=new_password, must_change_password=generated)
    return new_password if generated else None


def _set_last_login(username: str):
    username = _normalize_username(username)
    with _lock:
        db = _read_db()
        user = db['users'].get(username)
        if user:
            user['last_login'] = _now()
            _write_db(db)


# =============================================================================
# Master <-> Node sync
# =============================================================================
def export_users_for_sync() -> dict:
    db = _read_db()
    return {'version': 2, 'updated_at': db.get('updated_at', _now()),
            'source': _state.get('mode', 'node'), 'users': db.get('users', {})}


def import_users(payload: dict, actor: str = 'master-sync') -> int:
    if not isinstance(payload, dict):
        raise ValueError('Invalid user payload')
    users = payload.get('users', payload)
    if not isinstance(users, dict) or not users:
        raise ValueError('Refusing to replace users with an empty list')
    local = _read_users()
    incoming = {}
    for key, user in users.items():
        if not isinstance(user, dict):
            continue
        username = _normalize_username(user.get('username') or key)
        if not _valid_username(username):
            continue
        if _role_needs_password(user.get('role')) and not user.get('password_hash'):
            continue
        old = local.get(username) or {}
        user = dict(user)
        user['username'] = username
        if not user.get('last_login'):
            user['last_login'] = old.get('last_login', '')
        incoming[username] = user
    if not incoming:
        raise ValueError('No valid users in payload')
    if not any(u.get('role') == 'admin' and u.get('enabled', True) and u.get('password_hash')
               for u in incoming.values()):
        raise ValueError('Payload must contain at least one enabled admin')
    _write_db({'version': 2, 'updated_at': payload.get('updated_at', _now()), 'users': incoming})
    _state['last_sync'] = _now()
    _state['last_sync_ok'] = True
    _state['last_sync_error'] = ''
    _write_audit({'time': _now(), 'user': actor, 'role': 'admin',
                  'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                  'summary': f'Received {len(incoming)} users from the Master', 'ok': True,
                  'action': 'user sync applied'})
    return len(incoming)


def _http_json(url: str, method: str = 'GET', data=None, token: str = '',
               timeout: float = 12.0):
    body = None
    headers = {'Accept': 'application/json', 'User-Agent': 'MpoplayNode/1.0'}
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    if token:
        headers['X-Master-Token'] = token
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if not raw:
            return {}
        return json.loads(raw.decode('utf-8'))


def _pull_users_from_master() -> int:
    if not _state.get('master_url') or not _state.get('sync_token'):
        return 0
    url = _state['master_url'].rstrip('/') + '/api/sync/users'
    data = _http_json(url, token=_state['sync_token'])
    return import_users(data, actor='master-sync')


def _register_with_master():
    if not _state.get('master_url') or not _state.get('sync_token'):
        return
    info = dict(_state.get('node_info') or {})
    port = info.get('port') or 9090
    try:
        ip = _local_ip()
    except Exception:
        ip = ''
    body = {
        'node': {k: v for k, v in info.items() if k != 'sync_token'},
        'url': f'http://{ip}:{port}' if ip else '',
    }
    _http_json(_state['master_url'].rstrip('/') + '/api/master/register',
               method='POST', data=body, token=_state['sync_token'], timeout=8.0)


def _local_ip() -> str:
    import socket as _socket
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        return s.getsockname()[0]
    except Exception:
        return _socket.gethostbyname(_socket.gethostname())
    finally:
        s.close()


def _sync_loop():
    time.sleep(3)
    while True:
        try:
            _pull_users_from_master()
            _register_with_master()
            _state['last_sync'] = _now()
            _state['last_sync_ok'] = True
            _state['last_sync_error'] = ''
        except Exception as e:
            _state['last_sync'] = _now()
            _state['last_sync_ok'] = False
            _state['last_sync_error'] = str(e)
        time.sleep(max(60, int(_state.get('sync_interval') or 300)))


def _start_sync_worker():
    if _state['sync_started']:
        return
    if not _state.get('master_url') or not _state.get('sync_token'):
        return
    _state['sync_started'] = True
    threading.Thread(target=_sync_loop, daemon=True, name='user-sync').start()


def set_users_changed_callback(callback):
    _state['on_users_changed'] = callback


def set_nodes_normalizer(callback):
    _state['nodes_normalizer'] = callback


def set_sync_token(token: str):
    """Update the shared token without restarting (Master settings change)."""
    _state['sync_token'] = str(token or '').strip()


def sync_status() -> dict:
    return {
        'mode': _state.get('mode'),
        'node_id': _state.get('node_id', ''),
        'master_url': _state.get('master_url', ''),
        'configured': bool(_state.get('master_url') and _state.get('sync_token')),
        'interval_sec': _state.get('sync_interval'),
        'last_sync': _state.get('last_sync', ''),
        'last_sync_ok': _state.get('last_sync_ok'),
        'last_sync_error': _state.get('last_sync_error', ''),
        'user_count': len(_read_users()),
    }


# =============================================================================
# Hook-up
# =============================================================================
def _load_node_config(runtime_dir: str) -> dict:
    path = os.path.join(os.path.dirname(os.path.abspath(runtime_dir)), 'node_config.json')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _resolve_sync_settings(runtime_dir: str, node_info: dict | None,
                           master_url: str | None, sync_token: str | None,
                           sync_interval: int | None):
    info = dict(node_info or {})
    cfg = _load_node_config(runtime_dir)
    master_url = (master_url or info.get('master_url') or cfg.get('master_url')
                  or os.environ.get('MPOPLAY_MASTER_URL', '') or '')
    sync_token = (sync_token or info.get('sync_token') or cfg.get('sync_token')
                  or os.environ.get('MPOPLAY_SYNC_TOKEN', '') or '')
    sync_interval = (sync_interval or info.get('sync_interval_sec')
                     or cfg.get('sync_interval_sec') or 300)
    try:
        sync_interval = max(60, int(sync_interval))
    except Exception:
        sync_interval = 300
    return master_url.strip().rstrip('/'), sync_token.strip(), sync_interval


def init(app, runtime_dir: str, node_info: dict | None = None,
         mode: str = 'node', master_url: str | None = None,
         sync_token: str | None = None, sync_interval: int | None = None):
    """Attach the auth system to a Flask app.

    mode='node'   -> node login + local cached users + sync routes
    mode='master' -> master login + authoritative user database
    """
    global _github_storage
    
    mode = 'master' if str(mode).lower() == 'master' else 'node'
    os.makedirs(runtime_dir, exist_ok=True)
    _state.update({
        'runtime_dir': runtime_dir,
        'users_file': os.path.join(runtime_dir, 'users.json'),
        'audit_file': os.path.join(runtime_dir, 'audit.log'),
        'mode': mode,
        'node_info': dict(node_info or {}),
        'node_id': str((node_info or {}).get('node_id') or ''),
    })
    mur, tok, interval = _resolve_sync_settings(runtime_dir, node_info,
                                                master_url, sync_token, sync_interval)
    if mode == 'node':
        _state['master_url'], _state['sync_token'], _state['sync_interval'] = mur, tok, interval
    else:
        # The Master does not sync FROM anywhere, but it keeps the shared token
        # so Nodes can pull /api/sync/users and prove they are allowed.
        _state['master_url'], _state['sync_token'], _state['sync_interval'] = '', tok, interval
        
        # Initialize GitHub storage for Master in production
        if os.environ.get('GITHUB_TOKEN') and os.environ.get('GITHUB_REPO'):
            try:
                from github_storage import GitHubStorage
                _github_storage = GitHubStorage(
                    token=os.environ['GITHUB_TOKEN'],
                    repo=os.environ['GITHUB_REPO'],
                    branch=os.environ.get('GITHUB_BRANCH', 'main')
                )
                print(f"✅ GitHub storage enabled for Master")
            except Exception as e:
                print(f"⚠️ GitHub storage initialization failed: {e}")
                print(f"⚠️ Falling back to local file storage")

    key_file = os.path.join(runtime_dir, 'secret.key')
    if not os.path.exists(key_file):
        with open(key_file, 'w', encoding='utf-8') as f:
            f.write(secrets.token_hex(32))
    with open(key_file, 'r', encoding='utf-8') as f:
        app.secret_key = f.read().strip()
    cookie_name = COOKIE_MASTER if mode == 'master' else COOKIE_NODE
    app.config.update(
        SESSION_COOKIE_NAME=cookie_name,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=SESSION_HOURS),
    )

    _ensure_admin()

    # -- guard every request -------------------------------------------------
    @app.before_request
    def _guard():
        p = request.path
        if request.method == 'OPTIONS' or p in OPEN_PATHS or p.startswith(OPEN_PREFIXES):
            return None
        if mode == 'master' and p == '/api/master/register':
            return None
        if (mode == 'node' and p.startswith('/api/sync/')
                and _master_token_from_request() and not _master_token_ok()):
            return jsonify({'success': False,
                            'error': 'Invalid sync token: this Node node_config.json does not match the Master',
                            'message': 'Invalid sync token'}), 403

        user = None
        if mode == 'node' and _master_token_ok():
            user = {'name': 'master', 'username': 'master', 'role': 'admin',
                    'nodes': ['*'], 'must_change_password': False, 'via': 'master-token'}
        if not user and mode == 'master' and p.startswith('/api/sync/') and _master_token_ok():
            # A Node pulling users from the Master. Auth below then allows the
            # sync endpoints; the endpoint itself still checks GET/POST rules.
            user = {'name': 'node-sync', 'username': 'node-sync', 'role': 'admin',
                    'nodes': ['*'], 'must_change_password': False, 'via': 'node-token'}
        if not user:
            user = current_user()
        if not user:
            if p.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Not logged in',
                                'message': 'Not logged in', 'login': '/login'}), 401
            return redirect('/login')
        g.user = user
        if user.get('via') not in ('master-token', 'node-token'):
            try:
                if request.path == '/api/ui-ping' or request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                    _record_activity(str(user.get('username') or user.get('name') or ''))
            except Exception:
                pass
        if not _node_assignment_ok(user):
            return jsonify({'success': False, 'error': 'This account is not assigned to this Node'}), 403
        if not has_permission(user.get('role'), required_permission(request.method, p)):
            return jsonify({'success': False,
                            'error': f"Your role ({user.get('role')}) is not allowed to do this"}), 403
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            g.body = _masked_with_counts(request.get_json(force=True, silent=True))
        return None

    # -- audit after every change -------------------------------------------
    @app.after_request
    def _audit(resp):
        try:
            p = request.path
            u = getattr(g, 'user', None)
            if (u and request.method in ('POST', 'PUT', 'PATCH', 'DELETE')
                    and not p.startswith(SKIP_AUDIT_PREFIXES) and p not in SKIP_AUDIT_PATHS):
                body = getattr(g, 'body', None)
                res = _response_json(resp)
                ok = resp.status_code < 400 and not (isinstance(res, dict) and res.get('success') is False)
                result = ''
                if isinstance(res, dict):
                    result = str(res.get('message') or res.get('error') or '')[:160]
                summary = describe(request.method, p, body, res)
                target = ''
                if isinstance(body, dict):
                    target = str(body.get('target_node') or body.get('node_id') or '')
                safe_body = None
                if p not in NO_AUDIT_BODY_PATHS and body is not None:
                    s = json.dumps(body, ensure_ascii=False)
                    safe_body = (json.loads(s) if len(s) <= 600 else s[:600] + '...')
                _write_audit({
                    'time': _now(), 'user': u.get('username') or u.get('name', ''),
                    'role': u.get('role', ''), 'node_id': _state.get('node_id', ''),
                    'target_node': target or (body.get('target_node', '') if isinstance(body, dict) else ''),
                    'ip': _client_ip(), 'summary': summary, 'ok': ok, 'result': result,
                    'method': request.method, 'path': p, 'status': resp.status_code,
                    'body': safe_body,
                })
        except Exception as e:
            print(f'[AUTH] audit write failed: {e}', flush=True)
        return resp

    # -- login / logout -------------------------------------------------------
    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'GET':
            return Response(_login_page(), mimetype='text/html')
        data = request.get_json(silent=True) if request.is_json else request.form
        username = _normalize_username((data or {}).get('username'))
        password = str((data or {}).get('password') or '')
        if not username:
            return Response(_login_page('Enter your username.', username), 400, mimetype='text/html')
        user = get_user(username)
        # Only admins use a password on the Master. Operators, viewers and every
        # Node account sign in with just their username.
        password_required = (mode == 'master' and bool(user)
                             and _role_needs_password(user.get('role')))
        if password_required and not password:
            return Response(_login_page('Enter your password.', username), 400, mimetype='text/html')
        allowed, wait = _check_rate(username)
        if not allowed:
            _write_audit({'time': _now(), 'user': username, 'role': '', 'node_id': _state.get('node_id', ''),
                          'ip': _client_ip(), 'summary': f'Login blocked for {username} (too many failures)',
                          'ok': False, 'action': 'login blocked'})
            return Response(_login_page(f'Too many failed attempts. Try again in {wait} seconds.', username),
                            429, mimetype='text/html')
        if not user:
            password_ok = False
        elif password_required:
            password_ok = verify_password(user.get('password_hash'), password)
        else:
            password_ok = True
        if not user or not user.get('enabled') or not password_ok:
            _record_failure(username)
            _write_audit({'time': _now(), 'user': username, 'role': user.get('role', '') if user else '',
                          'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                          'summary': f'Failed login for {username}', 'ok': False,
                          'action': 'login failed'})
            msg = 'Wrong username or password.' if mode == 'master' else 'Unknown or disabled username.'
            return Response(_login_page(msg, username), 401, mimetype='text/html')
        if not _node_assignment_ok(user):
            _write_audit({'time': _now(), 'user': username, 'role': user.get('role', ''),
                          'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                          'summary': f'Login denied for {username}: not assigned to this Node',
                          'ok': False, 'action': 'login denied (node assignment)'})
            return Response(_login_page('This account is not assigned to this Node.', username),
                            403, mimetype='text/html')
        _clear_failures(username)
        _set_last_login(username)
        session.clear()
        session.permanent = True
        session['user'] = username
        session['role'] = user.get('role', DEFAULT_ROLE)
        _write_audit({'time': _now(), 'user': username, 'role': user.get('role', ''),
                      'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                      'summary': (f'Logged in as {user.get("role", DEFAULT_ROLE)}'
                                  + (' (username only)' if not password_required else '')),
                      'ok': True, 'action': 'login'})
        nxt = request.args.get('next', '') or '/'
        if not nxt.startswith('/') or nxt.startswith('//'):
            nxt = '/'
        return redirect(nxt)

    @app.route('/sso')
    def sso_login():
        """Node only: accept a ticket signed by the Master and open a session."""
        if mode != 'node':
            return redirect('/login')
        username, err = verify_sso_ticket(request.args.get('t', ''))
        user = get_user(username) if username else None
        if username and (not user or not user.get('enabled')):
            # Accounts may not have reached this Node yet (sync runs every few minutes).
            # The ticket is already verified, so pulling once is safe.
            try:
                _pull_users_from_master()
                user = get_user(username)
            except Exception:
                pass
        if not user or not user.get('enabled'):
            reason = err or 'This account is not on this Node yet - press Sync to Nodes on the Master'
            _write_audit({'time': _now(), 'user': username or '', 'role': '',
                          'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                          'summary': f'Master sign-in refused: {reason}', 'ok': False,
                          'action': 'sso failed'})
            return Response(_login_page(reason, username or ''), 401, mimetype='text/html')
        _set_last_login(username)
        session.clear()
        session.permanent = True
        session['user'] = username
        session['role'] = user.get('role', DEFAULT_ROLE)
        _write_audit({'time': _now(), 'user': username, 'role': user.get('role', ''),
                      'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                      'summary': 'Signed in through the Master (no second login)', 'ok': True,
                      'action': 'login'})
        nxt = request.args.get('next', '') or '/'
        if not nxt.startswith('/') or nxt.startswith('//'):
            nxt = '/'
        return redirect(nxt)

    @app.route('/logout')
    def logout():
        username = session.get('user')
        if username:
            user = get_user(username) or {}
            _write_audit({'time': _now(), 'user': username, 'role': user.get('role', session.get('role', '')),
                          'node_id': _state.get('node_id', ''), 'ip': _client_ip(),
                          'summary': 'Logged out', 'ok': True, 'action': 'logout'})
        session.clear()
        return redirect('/login')

    @app.route('/api/me')
    def me():
        user = getattr(g, 'user', None) or current_user()
        if not user:
            return jsonify({'user': None}), 401
        return jsonify({
            'user': user,
            'mode': mode,
            'password_login': mode == 'master' and _role_needs_password(user.get('role')),
            'password_required': mode == 'master' and _role_needs_password(user.get('role')),
            'user_management': 'local' if mode == 'master' else 'master',
            'permissions': sorted(ROLE_PERMISSIONS.get(user.get('role'), set())),
            'sync': sync_status(),
        })

    # -- self-service password change ----------------------------------------
    @app.route('/api/me/password', methods=['POST'])
    def change_own_password():
        user = getattr(g, 'user', None) or current_user()
        if not user or user.get('username') == 'master':
            return jsonify({'success': False, 'error': 'Not available for this session'}), 403
        if mode != 'master':
            return jsonify({'success': False,
                            'error': 'Passwords are managed on the Master Dashboard'}), 403
        data = request.get_json(force=True, silent=True) or {}
        current = str(data.get('current_password', ''))
        new = str(data.get('new_password', ''))
        rec = get_user(user.get('username'))
        if not rec or not verify_password(rec.get('password_hash'), current):
            log_action('Failed to change own password (wrong current password)', ok=False)
            return jsonify({'success': False, 'error': 'Current password is wrong'}), 400
        if not _valid_password(new):
            return jsonify({'success': False,
                            'error': f'New password must be at least {MIN_PASSWORD_LENGTH} characters'}), 400
        update_user(user.get('username'), password=new, must_change_password=False)
        log_action('Changed their own password', ok=True)
        return jsonify({'success': True, 'message': 'Password changed'})

    # -- audit page / API -----------------------------------------------------
    @app.route('/audit')
    def audit_page():
        return Response(_AUDIT_PAGE, mimetype='text/html')

    @app.route('/api/audit')
    def audit_api():
        try:
            limit = min(max(int(request.args.get('limit', 300) or 300), 1), 2000)
        except ValueError:
            limit = 300
        return jsonify({'success': True, 'entries': read_audit(
            limit=limit,
            user=request.args.get('user', '').strip(),
            text=request.args.get('text', '').strip(),
            only_problems=request.args.get('problems') == '1',
            role=request.args.get('role', '').strip(),
            node=request.args.get('node', '').strip(),
        )})

    # -- users ---------------------------------------------------------------
    @app.route('/api/users', methods=['GET'])
    def users_api():
        admin = (getattr(g, 'user', None) or {}).get('role') == 'admin'
        users = []
        for key, u in sorted(_read_users().items(), key=lambda kv: kv[1].get('display_name') or kv[0]):
            pub = _public_user(u, admin)
            users.append(pub)
        return jsonify({'success': True, 'users': users,
                        'managed_by': 'local' if mode == 'master' else 'master'})

    @app.route('/api/users/create', methods=['POST'])
    def users_create():
        if mode != 'master':
            return jsonify({'success': False,
                            'error': 'Users are managed by the Master Dashboard'}), 403
        data = request.get_json(force=True, silent=True) or {}
        try:
            user = create_user(
                data.get('username'), data.get('password', ''),
                role=data.get('role', DEFAULT_ROLE),
                display_name=data.get('display_name') or data.get('name') or '',
                nodes=data.get('nodes'),
                enabled=bool(data.get('enabled', True)),
                must_change_password=bool(data.get('must_change_password', True)),
            )
            return jsonify({'success': True, 'user': user})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400

    @app.route('/api/users/update', methods=['POST'])
    def users_update():
        if mode != 'master':
            return jsonify({'success': False,
                            'error': 'Users are managed by the Master Dashboard'}), 403
        data = request.get_json(force=True, silent=True) or {}
        try:
            user = update_user(
                data.get('username'),
                role=data.get('role'),
                enabled=data.get('enabled'),
                nodes=data.get('nodes'),
                display_name=data.get('display_name') or data.get('name'),
                must_change_password=data.get('must_change_password'),
                password=data.get('password'),
            )
            return jsonify({'success': True, 'user': user})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400

    @app.route('/api/users/delete', methods=['POST'])
    def users_delete():
        if mode != 'master':
            return jsonify({'success': False,
                            'error': 'Users are managed by the Master Dashboard'}), 403
        data = request.get_json(force=True, silent=True) or {}
        try:
            delete_user(data.get('username'))
            return jsonify({'success': True, 'message': 'User deleted'})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400

    @app.route('/api/users/reset-password', methods=['POST'])
    def users_reset_password():
        if mode != 'master':
            return jsonify({'success': False,
                            'error': 'Users are managed by the Master Dashboard'}), 403
        data = request.get_json(force=True, silent=True) or {}
        try:
            new_password = reset_password(data.get('username'), data.get('new_password'))
            out = {'success': True, 'message': 'Password reset'}
            if new_password:
                out['new_password'] = new_password
            return jsonify(out)
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400

    @app.route('/api/users/push-nodes', methods=['POST'])
    def users_push_nodes():
        if mode != 'master':
            return jsonify({'success': False, 'error': 'Only the Master can push users'}), 403
        cb = _state.get('on_users_changed')
        if not cb:
            return jsonify({'success': False, 'error': 'No node registry configured'}), 400
        cb(export_users_for_sync())
        return jsonify({'success': True, 'message': 'User push started'})

    # -- sync endpoints (Master token = admin) --------------------------------
    @app.route('/api/sync/users', methods=['GET', 'POST'])
    def sync_users():
        if mode == 'master':
            # The Master serves the authoritative hash list to Nodes. Reading
            # requires the shared token (checked by the guard above).
            if not _master_token_ok():
                return jsonify({'success': False, 'error': 'Invalid sync token'}), 403
            if request.method == 'GET':
                return jsonify({'success': True, **export_users_for_sync()})
            return jsonify({'success': False,
                            'error': 'The Master does not accept user pushes'}), 400
        if request.method == 'GET':
            return jsonify({'success': True, **export_users_for_sync()})
        data = request.get_json(force=True, silent=True) or {}
        try:
            count = import_users(data)
            return jsonify({'success': True, 'message': f'Synced {count} users'})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400

    @app.route('/api/sync/status')
    def sync_status_api():
        return jsonify({'success': True, **sync_status()})

    @app.route('/api/sync/pull', methods=['POST'])
    def sync_pull():
        if mode == 'master':
            return jsonify({'success': False, 'error': 'Not a Node'}), 400
        try:
            count = _pull_users_from_master()
            return jsonify({'success': True, 'message': f'Pulled {count} users',
                            **sync_status()})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 502

    # -- first-run setup (only when the user file is empty) -------------------
    @app.route('/setup', methods=['GET', 'POST'])
    def setup():
        if not _setup_allowed():
            return redirect('/login')
        if request.method == 'GET':
            return Response(_setup_page(), mimetype='text/html')
        data = request.form
        username = _normalize_username(data.get('username'))
        password = data.get('password', '')
        password2 = data.get('password2', '')
        if not _valid_username(username):
            return Response(_setup_page('Username must be 3-40 characters: letters, numbers, dot, dash or underscore'), 400, mimetype='text/html')
        if not _valid_password(password):
            return Response(_setup_page(f'Password must be at least {MIN_PASSWORD_LENGTH} characters'), 400, mimetype='text/html')
        if password != password2:
            return Response(_setup_page('The two passwords do not match'), 400, mimetype='text/html')
        try:
            create_user(username, password, role='admin',
                        display_name=data.get('display_name', ''), nodes=['*'],
                        must_change_password=False)
        except ValueError as e:
            return Response(_setup_page(str(e)), 400, mimetype='text/html')
        session.clear()
        session.permanent = True
        session['user'] = username
        session['role'] = 'admin'
        return redirect('/')

    # Make sure a Master can fetch a Node's user list only with the token or
    # an admin session. (The guard already enforces this.)
    if mode == 'node':
        _start_sync_worker()

    print(f'[AUTH] {mode} auth ready - users: {len(_read_users())} - '
          f'data: {runtime_dir}', flush=True)
    return _state