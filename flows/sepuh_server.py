"""
sepuh_server.py - SEPUHPLAY AUTO WD | Flask Blueprint.

    from sepuh_server import create_sepuh_blueprint, SepuhWDServer
    srv = SepuhWDServer(base_dir=base_dir)
    srv.startup()
    bp = create_sepuh_blueprint(srv, base_dir)
    app.register_blueprint(bp, url_prefix='/sepuh')

The SEPUHPLAY flow is registered next to Mystic (/), MACAN (/macan),
Markisa (/markisa) and QQDEWA (/qqdewa).

The /api/wd/* routes bind the NNGaming flow to the shared multi-site
wd_agent. The device configuration is READ from the shared root phone_ips.json
(same file Mystic / MACAN / Markisa / QQDEWA use).
"""

import json
import os
import subprocess
import sys

from flask import Blueprint, jsonify, request, send_file

# When run from source this file lives in <project>/flows/, so the project root
# (which owns banks/, config/, data/, ...) is the parent folder.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

try:
    import wd_agent
    wd_agent.init_agent_state()  # Initialize config, load saved settings
    WD_AGENT_AVAILABLE = True
except Exception as _wd_err:
    wd_agent = None
    WD_AGENT_AVAILABLE = False
    print(f'[SEPUHPLAY] WD agent not available ({_wd_err})', flush=True)

# ──────────────────────────────────────────────────────────────────── helpers
def _get_base_path() -> str:
    try:
        from core.config import get_base_path
        return get_base_path()
    except Exception:
        if getattr(sys, 'frozen', False):
            return os.path.dirname(sys.executable)
        return _ROOT_DIR


def _shared_config_path(filename: str) -> str:
    try:
        from core.config import get_shared_config_path
        return get_shared_config_path(filename)
    except Exception:
        return os.path.join(_get_base_path(), 'config', filename)


SEPUH_MAINTENANCE = False
MAINTENANCE_MESSAGE = ("SEPUHPLAY is under maintenance — the withdrawal flow "
                       "is being prepared and will open shortly.")

BANKS = ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']
DEVICE_COUNT = 6


class SepuhWDServer:
    """Minimal, self-contained SEPUHPLAY backend (maintenance mode)."""

    def __init__(self, base_dir: str | None = None):
        self._base_dir = base_dir or _get_base_path()
        self._data_dir = os.path.join(self._base_dir, 'data', 'sepuh_data')
        os.makedirs(self._data_dir, exist_ok=True)
        # The device configuration is SHARED with every other flow.
        self._shared_device_config = _shared_config_path('phone_ips.json')
        self.maintenance = SEPUH_MAINTENANCE
        self.message = MAINTENANCE_MESSAGE if SEPUH_MAINTENANCE else 'SEPUHPLAY is online'
        self.device_config = self._load_device_config()

    # ── device config (shared root phone_ips.json) ───────────────────────────
    def _load_device_config(self) -> dict:
        cfg = {}
        for d in range(1, DEVICE_COUNT + 1):
            dn = f'Device{d}'
            cfg[dn] = {'ip': '', 'name': '', 'banks': {}}
            for b in BANKS:
                cfg[dn]['banks'][b] = {'enabled': False, 'ewallet': False,
                                       'interbank': False, 'name': '',
                                       'password': '', 'pin': ''}
        try:
            if not os.path.exists(self._shared_device_config):
                return cfg
            with open(self._shared_device_config, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            for d in range(1, DEVICE_COUNT + 1):
                dn = f'Device{d}'
                cfg[dn]['ip'] = str(data.get(f'{dn}_IP', '')).strip()
                cfg[dn]['name'] = str(data.get(f'{dn}_Name', '')).strip()
                for b in BANKS:
                    bc = cfg[dn]['banks'][b]
                    bc['enabled'] = bool(data.get(f'{dn}_{b}_Enabled', False))
                    bc['ewallet'] = bool(data.get(f'{dn}_{b}_Ewallet', False))
                    bc['interbank'] = bool(data.get(f'{dn}_{b}_Interbank', False))
                    bc['name'] = str(data.get(f'{dn}_{b}_Name', '')).strip()
                    pw = data.get(f'{dn}_{b}_Password')
                    if pw is None and b == 'BRI':
                        pw = data.get(f'{dn}_BRI_Password')
                    bc['password'] = str(pw or '')
                    bc['pin'] = str(data.get(f'{dn}_{b}_Pin', '') or '')
        except Exception:
            pass
        return cfg

    def _serialise_device_config(self) -> dict:
        out = {}
        for dn, info in self.device_config.items():
            banks = {}
            for b, bc in info['banks'].items():
                banks[b] = {
                    'enabled': bc.get('enabled', False),
                    'ewallet': bc.get('ewallet', False),
                    'interbank': bc.get('interbank', False),
                    'name': bc.get('name', ''),
                    'has_password': bool(bc.get('password')),
                    'has_pin': bool(bc.get('pin')),
                }
            out[dn] = {'ip': info.get('ip', ''), 'name': info.get('name', ''),
                       'banks': banks}
        return out

    def _save_device_config(self, cfg: dict) -> None:
        data = {}
        for dn, info in self.device_config.items():
            data[f'{dn}_IP'] = info.get('ip', '')
            data[f'{dn}_Name'] = info.get('name', '')
            for b, bc in info['banks'].items():
                data[f'{dn}_{b}_Enabled'] = bc.get('enabled', False)
                data[f'{dn}_{b}_Ewallet'] = bc.get('ewallet', False)
                data[f'{dn}_{b}_Interbank'] = bc.get('interbank', False)
                data[f'{dn}_{b}_Name'] = bc.get('name', '')
                data[f'{dn}_{b}_Password'] = bc.get('password') or ''
                data[f'{dn}_{b}_Pin'] = bc.get('pin') or ''
        existing = {}
        try:
            if os.path.exists(self._shared_device_config):
                with open(self._shared_device_config, 'r', encoding='utf-8-sig') as f:
                    existing = json.load(f)
        except Exception:
            existing = {}
        existing.update(data)
        with open(self._shared_device_config, 'w', encoding='utf-8') as f:
            json.dump(existing, f, indent=2)

    # ── adb ──────────────────────────────────────────────────────────────────
    def _adb_path(self) -> str:
        for sub in ('adb', 'platform-tools', os.path.join('tools', 'adb')):
            exe = os.path.join(self._base_dir, sub, 'adb.exe')
            if os.path.isfile(exe):
                return exe
        return 'adb'

    def find_device_ips(self) -> str:
        try:
            si, cf = None, 0
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                cf = subprocess.CREATE_NO_WINDOW
            result = subprocess.run([self._adb_path(), 'devices', '-l'],
                                    capture_output=True, text=True, timeout=15,
                                    startupinfo=si, creationflags=cf)
            return result.stdout or result.stderr
        except Exception as e:
            return f'ADB scan error: {e}'

    # ── lifecycle ───────────────────────────────────────────────────────────
    def startup(self):
        print(f'[SEPUHPLAY] ready ({"maintenance" if self.maintenance else "online"})',
              flush=True)
        return self

    def log_message(self, msg: str, level: str = 'info') -> None:
        print(f'[SEPUHPLAY] {msg}', flush=True)

    # ── routes ──────────────────────────────────────────────────────────────
    def register_web_routes(self, bp, base_dir):
        def _maintenance_stub():
            return jsonify({'success': False, 'maintenance': True,
                            'error': MAINTENANCE_MESSAGE}), 503

        @bp.route('/')
        def index():
            for d in (base_dir, self._base_dir):
                page = os.path.join(d, 'ui', 'sepuh.html')
                if os.path.exists(page):
                    return send_file(page)
            return '<h1>SEPUHPLAY AUTO WD</h1><p>sepuh.html is missing.</p>', 404

        @bp.route('/sepuh.png')
        def logo():
            for d in (self._base_dir, base_dir):
                icon = os.path.join(d, 'ui', 'sepuh.png')
                if os.path.exists(icon):
                    return send_file(icon, mimetype='image/png')
            return '', 404

        @bp.route('/api/health')
        def api_health():
            return jsonify({'success': True, 'maintenance': self.maintenance,
                            'message': self.message, 'status': 'maintenance'
                            if self.maintenance else 'online'})

        @bp.route('/api/maintenance')
        def api_maintenance():
            return jsonify({'success': True, 'maintenance': self.maintenance,
                            'message': self.message})

        @bp.route('/api/status')
        def api_status():
            return jsonify({'success': True, 'maintenance': self.maintenance,
                            'message': self.message, 'is_monitoring': False,
                            'queue_size': 0, 'active_tasks': 0})

        @bp.route('/api/stats')
        def api_stats():
            return jsonify({'success': True, 'total': 0, 'processed': 0,
                            'queued': 0, 'pending': 0, 'failed': 0,
                            'baseline': 0, 'queue_size': 0, 'active_tasks': 0})

        @bp.route('/api/transactions')
        def api_transactions():
            return jsonify({'success': True, 'rows': [], 'count': 0,
                            'maintenance': self.maintenance})

        @bp.route('/api/log')
        def api_log():
            return jsonify({'success': True, 'entries': [], 'latest_id': 0})

        @bp.route('/api/devices/config')
        def api_devices_config():
            return jsonify({'success': True, 'config': self._serialise_device_config()})

        @bp.route('/api/devices/save', methods=['POST', 'OPTIONS'])
        def api_devices_save():
            if request.method == 'OPTIONS':
                return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                cfg = data.get('config', {}) or {}
                for dn, info in cfg.items():
                    if dn not in self.device_config:
                        continue
                    if 'ip' in info:
                        self.device_config[dn]['ip'] = str(info['ip']).strip()[:64]
                    if 'name' in info:
                        self.device_config[dn]['name'] = str(info['name']).strip()[:40]
                    for bank, st in (info.get('banks') or {}).items():
                        if bank not in self.device_config[dn]['banks']:
                            continue
                        bc = self.device_config[dn]['banks'][bank]
                        for key in ('enabled', 'ewallet', 'interbank'):
                            if key in st:
                                bc[key] = bool(st[key])
                        if 'name' in st:
                            bc['name'] = str(st['name']).strip()[:40]
                        if st.get('password'):
                            bc['password'] = str(st['password'])[:128]
                        if st.get('pin'):
                            bc['pin'] = str(st['pin']).strip()[:16]
                self._save_device_config(self.device_config)
                return jsonify({'success': True, 'message': 'Config saved',
                                'config': self._serialise_device_config()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/devices/find', methods=['POST', 'OPTIONS'])
        def api_devices_find():
            if request.method == 'OPTIONS':
                return '', 204
            return jsonify({'success': True, 'output': self.find_device_ips()})

        # ── Shared WD Agent (NNGaming flow) ────────────────────────────────
        @bp.route('/api/wd/stats', methods=['GET'])
        def api_wd_stats():
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                summary = request.args.get('summary', '').lower() in ('1', 'true', 'yes')
                stats = wd_agent.get_bot_stats('nngaming', summary=summary)
                return jsonify({'success': True, **stats})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/start', methods=['POST', 'OPTIONS'])
        def api_wd_start():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.start_site('nngaming')
                return jsonify({'success': True, 'running': True, 'message': 'NNGaming flow started'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/stop', methods=['POST', 'OPTIONS'])
        def api_wd_stop():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.stop_site('nngaming')
                return jsonify({'success': True, 'running': False, 'message': 'NNGaming flow paused'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/hard-stop', methods=['POST', 'OPTIONS'])
        def api_wd_hard_stop():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.hard_stop_bot()
                return jsonify({'success': True, 'running': False, 'message': 'WD Bot hard stopped'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/config', methods=['GET', 'POST', 'OPTIONS'])
        def api_wd_config():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            if request.method == 'GET':
                cfg = wd_agent.get_site_config('nngaming')
                cfg.update({
                    'auto_check_reply_enabled': bool(wd_agent.config.get('auto_check_reply_enabled', True)),
                    'auto_screenshot_enabled': bool(wd_agent.config.get('auto_screenshot_enabled', True)),
                    'auto_reject_enabled': bool(wd_agent.config.get('auto_reject_enabled', True)),
                    'running': bool(wd_agent.config.get('running', False)),
                })
                return jsonify({'success': True, 'config': cfg})
            try:
                data = request.get_json(force=True, silent=True) or {}
                wd_agent.update_bot_config(
                    auto_check_reply_enabled=data.get('auto_check_reply_enabled'),
                    auto_screenshot_enabled=data.get('auto_screenshot_enabled'),
                    auto_reject_enabled=data.get('auto_reject_enabled'),
                )
                wd_agent.update_site_config(
                    'nngaming',
                    min_amount=data.get('min_amount'),
                    auto_approve_enabled=data.get('auto_approve_enabled'),
                    auto_approve_min=data.get('auto_approve_min_amount'),
                    auto_approve_max=data.get('auto_approve_max_amount'),
                    bank_method_map=data.get('bank_method_map'),
                    auto_send_enabled=data.get('auto_send_enabled'),
                    always_send_banks=data.get('always_send_banks'),
                    big_amount=data.get('big_amount'),
                    big_for_new=data.get('big_for_new'),
                    big_for_optional=data.get('big_for_optional'),
                    big_for_manual=data.get('big_for_manual'),
                    manual_note_keywords=data.get('manual_note_keywords'),
                    hold_note_keywords=data.get('hold_note_keywords'),
                    hold_note_mode=data.get('hold_note_mode'),
                    obscure_note_keywords=data.get('obscure_note_keywords'),
                    url=data.get('url'),
                    list_url=data.get('list_url'),
                )
                return jsonify({'success': True, 'message': 'Config updated'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/config', methods=['GET', 'POST', 'OPTIONS'])
        def api_wd_checker_config():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            if request.method == 'GET':
                return jsonify({'success': True, 'config': wd_agent.get_checker_config()})
            try:
                data = request.get_json(force=True, silent=True) or {}
                cfg = {}
                ip = str(data.get('device_ip', '')).strip()
                if ip:
                    cfg['device_ip'] = ip
                    cfg['devices'] = [ip]
                elif data.get('devices') is not None:
                    devices = data.get('devices')
                    if isinstance(devices, str):
                        devices = [x.strip() for x in devices.replace('\n', ',').split(',') if x.strip()]
                    cfg['devices'] = [str(x).strip() for x in (devices or []) if str(x).strip()]
                    cfg['device_ip'] = cfg['devices'][0] if cfg['devices'] else ''
                if isinstance(data.get('banks'), dict):
                    cfg['banks'] = {str(k).lower().strip(): bool(v) for k, v in data['banks'].items()}
                if 'interbank_targets' in data:
                    cfg['interbank_targets'] = data.get('interbank_targets')
                if 'enabled' in data:
                    cfg['enabled'] = bool(data['enabled'])
                wd_agent.update_checker_config(cfg)
                return jsonify({'success': True, 'config': wd_agent.get_checker_config()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/status', methods=['GET'])
        def api_wd_checker_status():
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            return jsonify({'success': True, 'busy': wd_agent.is_checker_busy(),
                            'queue_count': wd_agent.get_checker_queue_count()})

        @bp.route('/api/wd/checker/test', methods=['POST', 'OPTIONS'])
        def api_wd_checker_test():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.get_json(force=True, silent=True) or {}
                name = str(data.get('name', '')).strip()
                account = str(data.get('account_number', '')).strip()
                bank = str(data.get('bank', '')).strip()
                if not (name and account and bank):
                    return jsonify({'success': False, 'error': 'Name, account number and bank are all required'}), 400
                cfg = wd_agent.get_checker_config()
                if not cfg.get('enabled') or not (cfg.get('device_ip') or cfg.get('devices')):
                    return jsonify({'success': False, 'error': 'Checker not configured'}), 400
                manual_id = wd_agent.submit_manual_check(
                    name, account, bank,
                    username=str(data.get('username', '')).strip(),
                    website=str(data.get('website', '')).strip(),
                    site_id='nngaming')
                return jsonify({'success': True, 'manual_id': manual_id})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/test/<manual_id>', methods=['GET'])
        def api_wd_checker_test_result(manual_id):
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                return jsonify({'success': True, 'result': wd_agent.get_manual_check_result(manual_id)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/approve', methods=['POST', 'OPTIONS'])
        def api_wd_approve():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.get_json(force=True, silent=True) or {}
                result = wd_agent.approve_ticket_manual(
                    username=data.get('username', ''),
                    ticket_id=data.get('ticket_id', ''),
                    gc_name=data.get('gc_name', 'Manual UI'))
                if result:
                    return jsonify({'success': True, 'message': 'Approved'})
                return jsonify({'success': False, 'error': 'Approval blocked or ticket not found'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/remove-pending', methods=['POST', 'OPTIONS'])
        def api_wd_remove_pending():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.get_json(force=True, silent=True) or {}
                still = wd_agent.remove_pending_ticket(str(data.get('ticket_id', '')))
                return jsonify({'success': True, 'still_checking': bool(still)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-pending', methods=['POST', 'OPTIONS'])
        def api_wd_clear_pending():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True, 'cleared': wd_agent.clear_all_pending('nngaming')})

        @bp.route('/api/wd/clear-screenshots', methods=['POST', 'OPTIONS'])
        def api_wd_clear_screenshots():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True, 'cleared': wd_agent.clear_all_screenshot_checks('nngaming')})

        @bp.route('/api/wd/clear-approved', methods=['POST', 'OPTIONS'])
        def api_wd_clear_approved():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True, 'cleared': wd_agent.clear_all_approved('nngaming')})

        @bp.route('/api/wd/clear-rejected', methods=['POST', 'OPTIONS'])
        def api_wd_clear_rejected():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True, 'cleared': wd_agent.clear_all_rejected('nngaming')})

        @bp.route('/api/wd/clear-ss-errors', methods=['POST', 'OPTIONS'])
        def api_wd_clear_ss_errors():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True, 'cleared': wd_agent.clear_all_ss_errors('nngaming')})

        @bp.route('/api/screenshots/<path:p>')
        def api_screenshot_file(p):
            rel = str(p or '').replace('\\', '/').lstrip('/')
            for prefix in ('banks/screenshots/', 'screenshots/'):
                if rel.startswith(prefix):
                    rel = rel[len(prefix):]
                    break
            for root_name in ('banks/screenshots', 'screenshots'):
                root = os.path.abspath(os.path.join(base_dir, root_name))
                target = os.path.abspath(os.path.join(root, rel))
                if target.startswith(root + os.sep) and os.path.isfile(target):
                    return send_file(target)
            return '', 404

        @bp.route('/api/wd/verification-pending', methods=['GET'])
        def api_wd_verification_pending():
            return jsonify({'success': True, 'pending': None})

        # Every other API call answers with the maintenance notice.
        @bp.route('/api/<path:p>', methods=['GET', 'POST', 'OPTIONS', 'PUT', 'DELETE'])
        def api_stub(p):
            if request.method == 'OPTIONS':
                return '', 204
            return _maintenance_stub()


# ══════════════════════════════════════════════════════════════════ factory
def create_sepuh_blueprint(server: SepuhWDServer, base_dir: str) -> Blueprint:
    """Build the /sepuh Blueprint around a SepuhWDServer instance."""
    bp = Blueprint('sepuh', __name__)
    server.register_web_routes(bp, base_dir)
    return bp
