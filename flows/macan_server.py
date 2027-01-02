#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
macan_server.py — MACAN AUTO WD backend as a Flask Blueprint.

Registered by Mpobot.py on the shared Flask app under the /macan prefix.
All endpoints are protected by Mpobot's auth.py before_request hook
(no duplicate auth needed here).

Usage in Mpobot.py start_web_server():
    from macan_server import create_macan_blueprint, MacanWDServer
    macan_srv = MacanWDServer()
    macan_srv.start_processors()
    bp = create_macan_blueprint(macan_srv, base_dir)
    app.register_blueprint(bp, url_prefix='/macan')
"""

import csv
import datetime
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import atexit
from collections import deque
from threading import Event, Lock, Semaphore

try:
    import pandas as pd
    _PD_AVAILABLE = True
except ImportError:
    _PD_AVAILABLE = False

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    _SELENIUM_AVAILABLE = True
except ImportError:
    _SELENIUM_AVAILABLE = False

from flask import Blueprint, jsonify, request, send_file as flask_send_file, g

# When run from source this file lives in <project>/flows/, so the project root
# (which owns banks/, config/, data/, ...) is the parent folder.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

try:
    from core.config import find_banks_dir as _find_banks_dir, get_base_path as _get_base_path
except Exception:
    def _get_base_path() -> str:
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return _ROOT_DIR

    def _find_banks_dir(base_path: str = None) -> str:
        for _cand in ([os.path.join(base_path, "banks")] if base_path else []) + [
            os.path.join(_get_base_path(), "banks"),
            os.path.join(_ROOT_DIR, "banks"),
        ]:
            if os.path.isfile(os.path.join(_cand, "BCABank.py")):
                return _cand
        return os.path.join(_get_base_path(), "banks")

def _shared_config_path(filename: str) -> str:
    try:
        from core.config import get_shared_config_path
        return get_shared_config_path(filename)
    except Exception:
        return os.path.join(_get_base_path(), "config", filename)

try:
    from core.agent_log import start_agent_log_tailer
except Exception:
    start_agent_log_tailer = None

# ── Shared Mystic bank classes (banks/ is the single source of truth) ─────────
def _get_banks_dir() -> str:
    return _find_banks_dir()

_BANKS_DIR = _get_banks_dir()
if _BANKS_DIR not in sys.path:
    sys.path.insert(0, _BANKS_DIR)

try:
    from core.bank_loader import get_bank_loader
    _macan_bank_loader = get_bank_loader(_get_base_path())
    _BANKS_AVAILABLE = True
except Exception as _e:
    _macan_bank_loader = None
    _BANKS_AVAILABLE = False
    try:
        print(f"⚠️  macan_server: bank loader init failed ({_e}). Bank automation disabled.", flush=True)
    except Exception:
        pass

try:
    import wd_agent
    _WD_AGENT_AVAILABLE = True
except Exception as _agent_err:
    wd_agent = None
    _WD_AGENT_AVAILABLE = False
    try:
        print(f"⚠️  macan_server: WD agent not available ({_agent_err}). Agent tab disabled.", flush=True)
    except Exception:
        pass

# ══════════════════════════════════════════════════════════════════════════════
# MODULE-LEVEL GLOBALS  (each is scoped to the MACAN flow only)
# These are intentionally separate from Mpobot's globals so the two flows
# never share queues, ticket sets, or device state.
# ══════════════════════════════════════════════════════════════════════════════
_macan_processing_queue   = queue.PriorityQueue()
_macan_priority_counter   = 0
_macan_priority_lock      = threading.Lock()
_macan_processing_lock    = threading.Lock()
_macan_data_lock          = threading.RLock()
_macan_active_processes   = {}
_macan_active_popups      = {}
_macan_processing_tickets = set()
_macan_removed_tickets    = set()

_macan_queue_pause_event  = Event()
_macan_queue_pause_event.set()
_macan_queue_paused       = False

_macan_log_buffer: deque  = deque(maxlen=500)
_macan_log_lock           = threading.Lock()
_macan_log_seq            = 0

_macan_available_devices = {
    f'Device{i}': {
        'ip': None,
        'name': '',
        'banks': {
            'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'name': ''},
            'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'name': ''},
            'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'name': '', 'password': 'Bb789789'},
            'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'name': ''},
            'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'name': ''},
        }
    }
    for i in range(1, 7)
}

_macan_bank_locks      = {f'Device{i}': {b: threading.Lock() for b in ['BCA','BNI','BRI','MDR','DNM']} for i in range(1, 7)}
_macan_bank_semaphores = {f'Device{i}': threading.Semaphore(1) for i in range(1, 7)}


# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
def _macan_add_log(msg: str, level: str = "info") -> None:
    global _macan_log_seq
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    with _macan_log_lock:
        _macan_log_seq += 1
        _macan_log_buffer.append({"id": _macan_log_seq, "time": ts, "msg": msg, "level": level})
    icons = {"success": "✅", "error": "❌", "warning": "⚠️", "info": "ℹ️"}
    try:
        print(f"[MACAN][{ts}] {icons.get(level,'•')} {msg}", flush=True)
    except UnicodeEncodeError:
        try:
            print(f"[MACAN][{ts}] {msg}", flush=True)
        except Exception:
            pass
    except Exception:
        pass


# Show Agent activity (wd_agent.log) in the MACAN Activity Log.
try:
    if start_agent_log_tailer:
        start_agent_log_tailer(_macan_add_log, name="macan")
except Exception:
    pass


# ══════════════════════════════════════════════════════════════════════════════
# FAKE WINDOW  (duck-typing for bank classes that expect a Tkinter window)
# ══════════════════════════════════════════════════════════════════════════════
class _HeadlessWindow:
    def winfo_exists(self):         return True
    def winfo_x(self):              return 0
    def winfo_y(self):              return 0
    def winfo_width(self):          return 800
    def winfo_height(self):         return 600
    def after(self, ms, fn=None):
        if fn: threading.Timer(ms / 1000, fn).start()
    def update(self):               pass
    def lift(self):                 pass
    def attributes(self, *a, **kw): return False
    def iconify(self):              pass
    def destroy(self):              pass
    def protocol(self, *a, **kw):  pass
    def bind(self, *a, **kw):      pass
    def configure(self, **kw):     pass
    def geometry(self, *a):        pass
    def transient(self, *a):       pass
    def resizable(self, *a):       pass
    def update_idletasks(self):    pass


# ══════════════════════════════════════════════════════════════════════════════
# BANK AUTOMATION TASK
# ══════════════════════════════════════════════════════════════════════════════
class MacanBankTask:
    """Mirrors macan.py BankAutomationTask — headless, no Tkinter."""

    def __init__(self, parent, bank_name, ticket_number, account_number, amount,
                 player_name, is_ewallet=False, is_interbank=False,
                 target_bank=None, password=None):
        self.parent               = parent
        self.bank_name            = bank_name
        self.ticket_number        = ticket_number
        self.account_number       = account_number
        self.amount               = amount
        self.player_name          = player_name
        self.is_ewallet           = is_ewallet
        self.is_interbank         = is_interbank
        self.target_bank          = target_bank
        self.password             = password
        self.is_running           = True
        self.stopped_by_user      = False
        self.processing_completed = False
        self.cleanup_done         = False
        self.auto_close_enabled         = True
        self.auto_close_delay           = 1
        self.auto_close_delay_failure   = 2
        self.adb_manager  = None
        self.status_log: list = []
        self.popup = _HeadlessWindow()

    def log_message(self, msg, level="info"):    self.update_status(msg, level)
    def set_adb_manager(self, mgr):              self.adb_manager = mgr
    def run_adb(self, args, wait=2):
        if self.adb_manager: return self.adb_manager.run_adb(args, wait)
        self.update_status(f"❌ ADB Manager not set for: {args}", "error"); return None
    def on_popup_close(self):                    self.stop_automation()
    def on_focus_in(self, e=None):               pass
    def on_focus_out(self, e=None):              pass
    def toggle_always_on_top(self):              pass
    def minimize_popup(self):                    pass

    def update_status(self, message, status_type="info"):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.status_log.append({"time": ts, "msg": message, "type": status_type})
        _macan_add_log(f"[{self.ticket_number}] {message}", status_type)

    def ask_verification(self, message):
        self.update_status(f"⚠️ Auto-confirm: {message}", "warning"); return True

    def ask_password_confirmation(self):
        self.update_status("🔐 Auto-confirm password", "warning"); return True

    def request_name_verification(self, expected, extracted, transfer_type):
        self.update_status(
            f"⚠️ Auto-confirm name check [{transfer_type}]: expected={expected!r} extracted={extracted!r}",
            "warning",
        )
        return True

    def stop_automation(self):
        if self.cleanup_done: return
        self.cleanup_done    = True
        self.stopped_by_user = True
        self.is_running      = False
        try:
            if hasattr(self.parent, 'remove_ticket_from_processing'):
                self.parent.remove_ticket_from_processing(self.ticket_number)
        except Exception: pass
        _macan_processing_tickets.discard(self.ticket_number)
        _macan_removed_tickets.add(self.ticket_number)
        _macan_active_popups.pop(self.ticket_number, None)
        self.update_status("🛑 Task stopped", "warning")

    def close_popup(self):              self.stop_automation()
    def auto_close_popup(self):
        if not self.cleanup_done:
            self.cleanup_done = True
            self.is_running   = False
            _macan_active_popups.pop(self.ticket_number, None)

    def complete_automation(self):
        self.processing_completed = True
        self.update_status("✅ Automation completed!", "success")
        _macan_processing_tickets.discard(self.ticket_number)

    def failed_automation(self, error_message):
        self.processing_completed = True
        self.update_status(f"❌ Failed: {error_message}", "error")
        _macan_processing_tickets.discard(self.ticket_number)


# ══════════════════════════════════════════════════════════════════════════════
# ADB MANAGER
# ══════════════════════════════════════════════════════════════════════════════
class MacanADBManager:
    def __init__(self, server, device_ip=None):
        self.server    = server
        self.device_ip = device_ip

    def run_adb(self, args, wait=2):
        try:
            full = (["adb", "-s", self.device_ip] if self.device_ip else ["adb"]) + args
            si, cf = None, 0
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(full, capture_output=True, text=True,
                                    timeout=wait+5, startupinfo=si, creationflags=cf)
            time.sleep(wait)
            return result
        except Exception as e:
            _macan_add_log(f"❌ ADB Error: {e}", "error")
            return None

    def log_message(self, msg, msg_type="info"):
        _macan_add_log(msg, msg_type)


# ══════════════════════════════════════════════════════════════════════════════
# DEVICE PROCESSOR
# ══════════════════════════════════════════════════════════════════════════════
class MacanDeviceProcessor:
    def __init__(self, server, device_name):
        self.server      = server
        self.device_name = device_name
        self.is_running  = True

    def process_queue_for_device(self):
        global _macan_queue_paused, _macan_queue_pause_event, _macan_priority_counter
        while self.is_running and not self.server.stop_queue_processing:
            try:
                if _macan_queue_paused:
                    _macan_queue_pause_event.wait(); continue
                if not self.is_running or self.server.stop_queue_processing: break
                if not self._any_device_available(): time.sleep(0.5); continue
                try:
                    priority, _, tx = _macan_processing_queue.get_nowait()
                except queue.Empty:
                    time.sleep(0.5); continue

                ticket = tx.get('ticket_number')
                if ticket in _macan_removed_tickets or ticket in _macan_processing_tickets:
                    _macan_processing_queue.task_done(); continue
                with _macan_processing_lock:
                    if ticket in self.server.processed_tickets:
                        _macan_processing_queue.task_done(); continue

                _macan_processing_tickets.add(ticket)
                requeued = False
                try:
                    dev = self.server.find_available_device(tx, self.device_name)
                    if dev:
                        dname, bank_class, ip, pw, pin, btype = (dev['device_name'], dev['bank_class'],
                                                                 dev['ip'], dev.get('password'),
                                                                 dev.get('pin'), dev['bank_type'])
                        bl = _macan_bank_locks[dname][btype]
                        if bl.acquire(timeout=2):
                            try:
                                with _macan_processing_lock:
                                    if ticket in self.server.processed_tickets:
                                        _macan_processing_tickets.discard(ticket); requeued = True
                                if not requeued:
                                    if _macan_bank_semaphores[dname].acquire(timeout=10):
                                        try:
                                            with _macan_processing_lock:
                                                _macan_available_devices[dname]['banks'][btype]['busy'] = True
                                            ok = self.server.process_with_device(tx, dname, bank_class, ip, pw, btype, pin)
                                            if ok:
                                                with _macan_processing_lock:
                                                    self.server.processed_tickets.add(ticket)
                                        except Exception as e:
                                            _macan_add_log(f"❌ {dname} error {ticket}: {e}", "error")
                                        finally:
                                            _macan_bank_semaphores[dname].release()
                                            with _macan_processing_lock:
                                                _macan_available_devices[dname]['banks'][btype]['busy'] = False
                                    else:
                                        _macan_processing_tickets.discard(ticket); requeued = True
                                        with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                                        _macan_processing_queue.put((priority+2.0, cnt, tx))
                            finally:
                                bl.release()
                        else:
                            _macan_processing_tickets.discard(ticket); requeued = True
                            with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                            _macan_processing_queue.put((priority+2.0, cnt, tx))
                    else:
                        _macan_processing_tickets.discard(ticket); requeued = True
                        with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                        _macan_processing_queue.put((priority+5.0, cnt, tx))
                        time.sleep(1)
                finally:
                    _macan_processing_tickets.discard(ticket)
                    _macan_processing_queue.task_done()
            except Exception as e:
                _macan_add_log(f"❌ {self.device_name} crash: {e}", "error"); time.sleep(2)

    def _any_device_available(self):
        with _macan_processing_lock:
            for dname, dev in _macan_available_devices.items():
                if not dev['ip']: continue
                for bk, bc in dev['banks'].items():
                    if bc['enabled'] and not bc['busy']: return True
        return False


# ── MACAN scrape table config (editable in Macan Settings, saved in macan_config.json) ──
# Column numbers are 1-based (left to right) in the #contentWithdrawApproved table.
MACAN_TABLE_DEFAULTS = {
    "table_id": "contentWithdrawApproved",
    "min_cells": 8,
    "tanggal": 2,
    "username": 3,
    "bank_tujuan": 4,
    "bank_asal": 5,
    "jumlah": 6,
    "note": 7,
    "admin": 8,
}
MACAN_TABLE_COLUMN_KEYS = ("tanggal", "username", "bank_tujuan", "bank_asal", "jumlah", "note", "admin")


def _clean_macan_table(raw):
    cfg = dict(MACAN_TABLE_DEFAULTS)
    if not isinstance(raw, dict):
        return cfg
    tid = str(raw.get("table_id", "") or "").strip().lstrip("#").strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,80}", tid or ""):
        cfg["table_id"] = tid
    if "min_cells" in raw:
        try:
            n = int(raw.get("min_cells"))
            if 0 <= n <= 80:
                cfg["min_cells"] = n
        except (TypeError, ValueError):
            pass
    for key in MACAN_TABLE_COLUMN_KEYS:
        try:
            n = int(raw.get(key))
            if 1 <= n <= 80:
                cfg[key] = n
        except (TypeError, ValueError):
            pass
    return cfg


# ══════════════════════════════════════════════════════════════════════════════
# MAIN MACAN SERVER CLASS
# ══════════════════════════════════════════════════════════════════════════════
class MacanWDServer:
    """
    Self-contained MACAN logic.  Does NOT create a Flask app — instead the
    caller passes ``base_dir`` to ``create_macan_blueprint()`` which builds a
    Blueprint from this server's methods and returns it ready to be registered
    on Mpobot's existing Flask app under ``url_prefix='/macan'``.
    """

    def __init__(self, base_dir: str | None = None):
        self._base_dir = base_dir or self._detect_base_dir()
        self.transaction_status   = {}
        self.is_monitoring        = False
        self.driver               = None
        self.screenshots          = {}
        self.all_data             = []
        self.processed_tickets    = set()
        self.removed_tickets      = set()
        self.queued_tickets       = set()
        self.existing_tickets     = set()
        self.stop_queue_processing = False
        self.device_processors    = []
        self.device_threads       = []
        self.target_url           = "https://macantogelkantor.com/mimin/adminarea"
        self.admin_username       = ""
        self.macan_table          = dict(MACAN_TABLE_DEFAULTS)
        self.device_config        = {
            f'Device{i}': {
                'ip': '',
                'name': '',
                'banks': {
                    'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': ''},
                    'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': ''},
                    'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': 'Bb789789'},
                    'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': ''},
                    'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': ''},
                }
            }
            for i in range(1, 7)
        }
        self.interbank_supported_banks = {
            "bca":"BCA","bni":"BNI","bri":"BRI","mandiri":"Bank Mandiri",
            "cimb":"CIMB Niaga","danamon":"Bank Danamon","permata":"Bank Permata",
            "maybank":"Maybank Indonesia","panin":"Bank Panin","ocbc":"OCBC NISP",
            "bsi":"BSI","seabank":"SeaBank","sumut":"Bank Sumut",
            "btn":"BTN","btpn":"BTPN","jago":"Bank Jago","allo":"Allo Bank",
        }

        # Data dirs — isolated under data/macan_data/ so MACAN never touches
        # Mpobot's CSV, screenshots, or config files.
        self._data_dir = os.path.join(self._base_dir, 'data', 'macan_data')
        os.makedirs(self._data_dir, exist_ok=True)
        self._shared_device_config = _shared_config_path('phone_ips.json')

        self._screenshots_dir = os.path.join(self._data_dir, 'screenshots')
        os.makedirs(self._screenshots_dir, exist_ok=True)

        self._migrate_legacy_data()
        self._load_macan_config()
        self._load_screenshots_map()
        if _WD_AGENT_AVAILABLE:
            try:
                wd_agent.init_agent_state()
            except Exception as _agent_init_err:
                print(f"⚠️  macan_server: WD agent init failed ({_agent_init_err})", flush=True)

    # ── Helpers ───────────────────────────────────────────────────────────────
    @staticmethod
    def _detect_base_dir() -> str:
        return _get_base_path()

    def get_data_path(self, filename: str) -> str:
        if filename == 'phone_ips.json':
            return self._shared_device_config
        return os.path.join(self._data_dir, filename)

    def log_message(self, msg: str, level: str = "info") -> None:
        _macan_add_log(msg, level)

    # ── Legacy data migration ─────────────────────────────────────────────────
    def _migrate_legacy_data(self):
        """Seed macan_data/ from the old standalone MACANWD folder once.

        The old app wrote its files to the working directory (MACANWD/) or to
        %APPDATA%/MACAN_AUTO_WD when frozen. Existing files are never
        overwritten, so this is safe to run on every startup.
        """
        candidates = [os.path.join(self._base_dir, 'MACANWD')]
        if getattr(sys, 'frozen', False):
            appdata = os.environ.get('APPDATA', os.path.expanduser('~'))
            candidates.append(os.path.join(appdata, 'MACAN_AUTO_WD'))
        files = ['macan_config.json', 'phone_ips.json', 'screenshots_map.json',
                 'withdrawal_monitoring.csv', 'processed_tickets.txt']
        copied = 0
        for src_dir in candidates:
            if not os.path.isdir(src_dir):
                continue
            for name in files:
                src = os.path.join(src_dir, name)
                dst = self.get_data_path(name)
                if os.path.isfile(src) and not os.path.exists(dst):
                    try:
                        shutil.copy2(src, dst); copied += 1
                    except Exception as e:
                        self.log_message(f"⚠️ MACAN migrate {name}: {e}", "warning")
            src_ss = os.path.join(src_dir, 'screenshots')
            if os.path.isdir(src_ss):
                for entry in os.listdir(src_ss):
                    src = os.path.join(src_ss, entry)
                    dst = os.path.join(self._screenshots_dir, entry)
                    if os.path.isfile(src) and not os.path.exists(dst):
                        try:
                            shutil.copy2(src, dst); copied += 1
                        except Exception as e:
                            self.log_message(f"⚠️ MACAN migrate screenshot {entry}: {e}", "warning")
            src_mt = os.path.join(src_dir, 'manual_transactions')
            if os.path.isdir(src_mt):
                dst_mt = os.path.join(self._data_dir, 'manual_transactions')
                os.makedirs(dst_mt, exist_ok=True)
                for entry in os.listdir(src_mt):
                    src = os.path.join(src_mt, entry)
                    dst = os.path.join(dst_mt, entry)
                    if os.path.isfile(src) and not os.path.exists(dst):
                        try:
                            shutil.copy2(src, dst); copied += 1
                        except Exception as e:
                            self.log_message(f"⚠️ MACAN migrate {entry}: {e}", "warning")
        if copied:
            self.log_message(f"📦 MACAN migrated {copied} legacy file(s) into macan_data/", "success")

    def _relocate_screenshot(self, ticket, path):
        """Move a bank screenshot into MACAN's own screenshots folder."""
        try:
            if not path or not os.path.isfile(path):
                return path or ''
            name = os.path.basename(path)
            dst = os.path.join(self._screenshots_dir, name)
            if os.path.abspath(path) != os.path.abspath(dst):
                shutil.move(path, dst)
            return f"screenshots/{name}"
        except Exception as e:
            self.log_message(f"⚠️ MACAN screenshot move failed: {e}", "warning")
            return path

    # ── Config persistence ────────────────────────────────────────────────────
    def _load_macan_config(self):
        try:
            path = self.get_data_path("macan_config.json")
            # Also try old location for backwards compat
            if not os.path.exists(path):
                old = os.path.join(self._base_dir, 'MACANWD', 'macan_config.json')
                if os.path.exists(old):
                    path = old
            if os.path.exists(path):
                with open(path, "r") as f:
                    data = json.load(f)
                self.target_url     = data.get("target_url",     self.target_url)
                self.admin_username = data.get("admin_username", "")
                self.macan_table    = _clean_macan_table(data.get("macan_table"))
        except Exception as e:
            self.log_message(f"⚠️ MACAN load config: {e}", "warning")

    def _save_macan_config(self):
        try:
            path = self.get_data_path("macan_config.json")
            with open(path, "w") as f:
                json.dump({"target_url": self.target_url, "admin_username": self.admin_username,
                           "macan_table": self.macan_table}, f, indent=2)
        except Exception as e:
            self.log_message(f"❌ MACAN save config: {e}", "error")

    def _get_site_id_from_url(self):
        """Determine which site_id to use based on the current target_url.
        Returns 'macantogel' or 'nekatwin' based on URL hostname."""
        try:
            url_lower = self.target_url.lower()
            if "nekatwin" in url_lower:
                return "nekatwin"
            elif "macan" in url_lower:
                return "macantogel"
            else:
                # Default to macantogel if URL doesn't match either
                return "macantogel"
        except Exception:
            return "macantogel"

    # ── Screenshots ───────────────────────────────────────────────────────────
    def _load_screenshots_map(self):
        try:
            path = self.get_data_path("screenshots_map.json")
            if os.path.exists(path):
                with open(path, "r") as f:
                    self.screenshots.update(json.load(f))
        except Exception: pass

    def _save_screenshots_map(self):
        try:
            with open(self.get_data_path("screenshots_map.json"), "w") as f:
                json.dump(self.screenshots, f, indent=2)
        except Exception: pass

    # ── Device processors ─────────────────────────────────────────────────────
    def start_processors(self):
        self.stop_queue_processing = False
        for i in range(1, 7):
            proc = MacanDeviceProcessor(self, f'Device{i}')
            self.device_processors.append(proc)
            t = threading.Thread(target=proc.process_queue_for_device, daemon=True)
            t.start()
            self.device_threads.append(t)
        self.log_message("🚀 MACAN: 6 device processors started", "success")

    def stop_processors(self):
        self.stop_queue_processing = True
        for proc in self.device_processors:
            proc.is_running = False
        for task in list(_macan_active_popups.values()):
            try: task.stop_automation()
            except Exception: pass

    # ── Device config ─────────────────────────────────────────────────────────
    def save_phone_ips(self):
        data = {}
        for d in range(1, 7):
            dn = f'Device{d}'
            data[f'{dn}_IP'] = self.device_config[dn]['ip']
            data[f'{dn}_Name'] = self.device_config[dn].get('name', '')
            for b in ['BCA','BNI','BRI','MDR','DNM']:
                bank_cfg = self.device_config[dn]['banks'][b]
                data[f'{dn}_{b}_Enabled']   = bank_cfg['enabled']
                data[f'{dn}_{b}_Ewallet']   = bank_cfg['ewallet']
                data[f'{dn}_{b}_Interbank'] = bank_cfg['interbank']
                data[f'{dn}_{b}_Name']      = bank_cfg.get('name', '')
                data[f'{dn}_{b}_Password']  = bank_cfg.get('password') or ''
                data[f'{dn}_{b}_Pin']       = bank_cfg.get('pin') or ''
        try:
            path = self.get_data_path('phone_ips.json')
            existing = {}
            if os.path.exists(path):
                try:
                    with open(path, 'r', encoding='utf-8-sig') as f:
                        existing = json.load(f)
                except Exception:
                    existing = {}
            existing.update(data)
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(existing, f, indent=2)
        except Exception as e:
            self.log_message(f"❌ MACAN save IPs: {e}", "error")

    def load_saved_ips(self):
        try:
            path = self.get_data_path('phone_ips.json')
            if not os.path.exists(path): return
            with open(path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            for d in range(1, 7):
                dn = f'Device{d}'
                self.device_config[dn]['ip'] = str(data.get(f'{dn}_IP', '')).strip()
                self.device_config[dn]['name'] = str(data.get(f'{dn}_Name', '')).strip()
                for b in ['BCA','BNI','BRI','MDR','DNM']:
                    self.device_config[dn]['banks'][b]['enabled']   = bool(data.get(f'{dn}_{b}_Enabled',   False))
                    self.device_config[dn]['banks'][b]['ewallet']   = bool(data.get(f'{dn}_{b}_Ewallet',   False))
                    self.device_config[dn]['banks'][b]['interbank'] = bool(data.get(f'{dn}_{b}_Interbank', False))
                    self.device_config[dn]['banks'][b]['name']      = str(data.get(f'{dn}_{b}_Name', '')).strip()
                    pw = data.get(f'{dn}_{b}_Password')
                    if pw is None and b == 'BRI':
                        pw = data.get(f'{dn}_BRI_Password')
                    if pw is None:
                        pw = 'Bb789789' if b == 'BRI' else ''
                    self.device_config[dn]['banks'][b]['password'] = str(pw)
                    self.device_config[dn]['banks'][b]['pin'] = str(data.get(f'{dn}_{b}_Pin', '') or '')
            self.update_available_devices()
        except Exception as e:
            self.log_message(f"⚠️ MACAN load IPs: {e}", "warning")

    def update_available_devices(self):
        with _macan_processing_lock:
            for d in range(1, 7):
                dn = f'Device{d}'
                ip = self.device_config[dn]['ip']
                _macan_available_devices[dn]['ip'] = ip if ip else None
                _macan_available_devices[dn]['name'] = self.device_config[dn].get('name', '')
                for b in ['BCA','BNI','BRI','MDR','DNM']:
                    cfg = self.device_config[dn]['banks'][b]
                    _macan_available_devices[dn]['banks'][b].update({
                        'enabled': cfg['enabled'], 'ewallet': cfg['ewallet'], 'interbank': cfg['interbank'],
                        'name': cfg.get('name', ''),
                    })
                    if cfg.get('password'):
                        _macan_available_devices[dn]['banks'][b]['password'] = cfg.get('password', '')
                    if cfg.get('pin'):
                        _macan_available_devices[dn]['banks'][b]['pin'] = cfg.get('pin', '')

    def get_device_label(self, device_name: str, bank_type: str = None) -> str:
        """Same rule as the Mystic flow: the bank name wins, then the device
        name, then the raw slot (Device1?). Used for the sheet column map."""
        info = self.device_config.get(device_name, {}) or {}
        if bank_type:
            bank_name = str((info.get('banks', {}).get(bank_type, {}) or {}).get('name') or '').strip()
            if bank_name:
                return bank_name
        custom = str(info.get('name') or '').strip()
        return custom if custom else device_name

    # ── SHARED device config (one phone_ips.json for every flow) ───────────
    def _shared_phone_ips_path(self) -> str:
        return _shared_config_path('phone_ips.json')

    def _shared_device_data(self) -> dict:
        """Read the shared phone_ips.json FRESH (names + IPs are never stale)."""
        out = {}
        try:
            path = self._shared_phone_ips_path()
            if not os.path.exists(path):
                return out
            with open(path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
        except Exception:
            return out
        for i in range(1, 7):
            dn = f'Device{i}'
            info = {'ip': str(data.get(f'{dn}_IP', '')).strip(),
                    'name': str(data.get(f'{dn}_Name', '')).strip(),
                    'banks': {}}
            for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                info['banks'][b] = {
                    'name': str(data.get(f'{dn}_{b}_Name', '')).strip(),
                    'enabled': bool(data.get(f'{dn}_{b}_Enabled', False)),
                }
            out[dn] = info
        return out

    def _reload_shared_ips_if_changed(self) -> None:
        """Reload the in-memory config when another flow changed the shared file."""
        try:
            path = self._shared_phone_ips_path()
            mtime = os.path.getmtime(path)
        except Exception:
            return
        if getattr(self, '_phone_ips_mtime', 0) == mtime:
            return
        self._phone_ips_mtime = mtime
        try:
            _reload = (getattr(self, 'load_saved_ips', None)
                       or getattr(self, '_load_saved_ips', None))
            if _reload:
                _reload()
        except Exception:
            pass

    # ── ADB devices ─────────────────────────────────────────────────────────
    def _match_device_slot(self, serial: str) -> str:
        """Find the slot whose IP matches this ADB serial (shared file, fresh)."""
        s = str(serial or '').strip().lower()
        if not s:
            return ''
        for dn, info in self._shared_device_data().items():
            ip = str(info.get('ip') or '').strip().lower()
            if not ip:
                continue
            if s == ip or s.split(':')[0] == ip.split(':')[0] or s.startswith(ip) or ip.startswith(s):
                return dn
        return ''

    def _device_display_name(self, slot: str) -> str:
        """The name the operator gave this phone (device name, else its bank names)."""
        info = self._shared_device_data().get(slot, {}) or {}
        name = str(info.get('name') or '').strip()
        if name:
            return name
        banks = []
        for b, st in (info.get('banks') or {}).items():
            if isinstance(st, dict) and st.get('enabled') and str(st.get('name') or '').strip():
                banks.append(str(st['name']).strip())
        if banks:
            return ' / '.join(banks)
        return slot

    def _parse_adb_devices(self, output: str) -> list:
        """Parse `adb devices -l` and attach the configured name of each phone."""
        devices = []
        for line in str(output or '').splitlines():
            line = line.strip()
            if not line or line.lower().startswith('list of devices'):
                continue
            parts = line.split()
            if len(parts) < 2 or parts[1] != 'device' or parts[0].startswith('*'):
                continue
            devices.append({'id': parts[0], 'name': '', 'slot': '', 'matched': False})
        for d in devices:
            slot = self._match_device_slot(d['id'])
            if slot:
                d['slot'] = slot
                d['matched'] = True
                d['name'] = self._device_display_name(slot)
        return devices

    def find_device_ips(self) -> str:
        try:
            si, cf = None, 0
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            r = subprocess.run(["adb","devices","-l"], capture_output=True, text=True,
                               timeout=10, startupinfo=si, creationflags=cf)
            return r.stdout if r.returncode == 0 else r.stderr
        except Exception as e:
            return f"ADB scan error: {e}"

    def remove_ticket(self, ticket_number):
        _macan_removed_tickets.add(ticket_number)
        _macan_processing_tickets.discard(ticket_number)
        self.processed_tickets.discard(ticket_number)
        self.queued_tickets.discard(ticket_number)
        self.removed_tickets.add(ticket_number)
        t = _macan_active_popups.pop(ticket_number, None)
        if t:
            try: t.stop_automation()
            except Exception: pass

    # ── Bank / ewallet detection ──────────────────────────────────────────────
    def is_ewallet(self, payment_method, payment_type, bank_name):
        ewallets = ["ovo","dana","gopay","linkaja","shopeepay","sakuku"]
        if payment_method.lower() == "e-wallet" and payment_type.lower() == "mobile": return True
        for ew in ewallets:
            if ew in (bank_name or '').lower() or ew in (payment_method or '').lower(): return True
        return False

    def is_interbank(self, payment_method, payment_type, bank_name):
        for ind in ["antar bank","interbank","bank lain","other bank"]:
            if ind in (payment_type or '').lower() or ind in (payment_method or '').lower(): return True
        if bank_name:
            if not any(b in bank_name.lower() for b in ["bca","bni","bri","mandiri","mdr"]): return True
        return False

    def get_bank_code(self, bank_name):
        bl = (bank_name or '').lower()
        for k, v in {"dana":"dana","ovo":"ovo","gopay":"gopay","linkaja":"linkaja","shopeepay":"shopeepay","sakuku":"sakuku"}.items():
            if k in bl: return v
        for k, v in {"bca":"bca","bni":"bni","bri":"bri","mandiri":"mandiri","cimb":"cimb","danamon":"danamon",
                     "permata":"permata","maybank":"maybank","panin":"panin","ocbc":"ocbc","bsi":"bsi",
                     "seabank":"seabank","sumut":"sumut","btn":"btn","btpn":"btpn","jago":"jago","allo":"allo"}.items():
            if k in bl: return v
        return "bni"

    def determine_ewallet_type(self, bank_name, account_number):
        bl = (bank_name or '').lower()
        for ew in ["ovo","dana","gopay","linkaja","shopeepay","sakuku"]:
            if ew in bl: return ew
        return "dana"

    def clean_amount(self, amount_str):
        try:
            return str(int(float(str(amount_str).strip().replace(',', ''))))
        except Exception:
            return re.sub(r'[^\d]', '', str(amount_str)) or "0"

    def format_amount(self, amount_str):
        try:
            return f"{int(float(str(amount_str).strip().replace(',', ''))):,}"
        except Exception:
            return str(amount_str)

    # ── Device routing ────────────────────────────────────────────────────────
    def find_available_device(self, tx, preferred_device=None):
        payment_method = tx.get('payment_method', '').lower()
        payment_type   = tx.get('payment_type', '').lower()
        bank_name      = tx.get('bank_name', '').lower()
        is_ew          = self.is_ewallet(payment_method, payment_type, bank_name)
        is_ib          = self.is_interbank(payment_method, payment_type, bank_name)

        with _macan_processing_lock:
            target_bank = None
            if   'bca'     in bank_name: target_bank = 'BCA'
            elif 'bni'     in bank_name: target_bank = 'BNI'
            elif 'bri'     in bank_name: target_bank = 'BRI'
            elif 'mandiri' in bank_name or 'mdr' in bank_name: target_bank = 'MDR'
            elif 'danamon' in bank_name or 'dnm' in bank_name: target_bank = 'DNM'

            order = ([preferred_device] if preferred_device and preferred_device in _macan_available_devices else [])
            for d in [f'Device{i}' for i in range(1, 7)]:
                if d not in order: order.append(d)

            if is_ew or is_ib:
                cap = 'ewallet' if is_ew else 'interbank'
                for dname in order:
                    dev = _macan_available_devices[dname]
                    if not dev['ip']: continue
                    for bk in ['BCA','BNI','BRI','MDR','DNM']:
                        bc = dev['banks'].get(bk)
                        if bc and bc['enabled'] and not bc['busy'] and bc.get(cap):
                            return self._prep_device(dname, bk, dev)
                return None
            else:
                if not target_bank: return None
                for dname in order:
                    dev = _macan_available_devices[dname]
                    if not dev['ip']: continue
                    bc = dev['banks'].get(target_bank)
                    if bc and bc['enabled'] and not bc['busy']:
                        return self._prep_device(dname, target_bank, dev)
                return None

    def _prep_device(self, dname, target_bank, device):
        if not _BANKS_AVAILABLE or _macan_bank_loader is None:
            self.log_message("❌ MACAN bank classes not loaded", "error")
            return None
        bank_class_name_map = {
            ('Device1','BCA'): 'BCABank',
            **{(f'Device{i}','BCA'): 'BCABank2'    for i in range(2, 7)},
            **{(f'Device{i}','BNI'): 'BNIBank'     for i in range(1, 7)},
            **{(f'Device{i}','BRI'): 'BRIBank'     for i in range(1, 7)},
            **{(f'Device{i}','MDR'): 'MandiriBank' for i in range(1, 7)},
            **{(f'Device{i}','DNM'): 'DNMbank'     for i in range(1, 7)},
        }
        bank_class_name = bank_class_name_map.get((dname, target_bank))
        if not bank_class_name:
            self.log_message(f"❌ No bank class for {dname}/{target_bank}", "error")
            return None
        try:
            bank_class = _macan_bank_loader.get_bank_class(bank_class_name)
        except Exception as e:
            self.log_message(f"❌ MACAN bank class {bank_class_name} failed to load: {e}", "error")
            return None
        pw = device['banks'][target_bank].get('password') if target_bank in ('BRI', 'DNM') else None
        pin = device['banks'][target_bank].get('pin') if target_bank == 'DNM' else None
        return {'device_name': dname, 'bank_class': bank_class, 'ip': device['ip'],
                'password': pw, 'pin': pin, 'bank_type': target_bank}

    def process_with_device(self, tx, dname, bank_class, ip, pw, btype, pin=None):
        try:
            ticket   = str(tx['ticket_number'])
            account  = str(tx['account_number'])
            amount   = str(tx['amount'])
            player   = str(tx['player_name'])
            is_ew    = tx['is_ewallet']
            is_ib    = tx['is_interbank']
            target   = tx.get('target_bank')

            with _macan_processing_lock:
                if ticket in self.processed_tickets:
                    return False

            task = MacanBankTask(self, f"{dname} ({btype})", ticket, account, amount,
                                 player, is_ew, is_ib, target, pw)
            _macan_active_popups[ticket] = task

            adb = MacanADBManager(self, ip)
            task.set_adb_manager(adb)

            try:
                if btype == 'DNM':
                    try:
                        bank = bank_class(task, ip, pw, pin=pin)
                    except TypeError:
                        bank = bank_class(task, ip, pw)
                        if pin and hasattr(bank, 'default_pin'):
                            bank.default_pin = pin
                elif btype == 'BRI':
                    bank = bank_class(task, ip, pw)
                else:
                    bank = bank_class(task, ip)
            except Exception as e:
                task.failed_automation(f"Init failed: {e}"); return False

            clean_amt = self.clean_amount(amount)
            try:
                success = False
                if is_ew:
                    etype = self.determine_ewallet_type(tx.get('bank_name', ''), account)
                    if not hasattr(bank, 'ewallet_transfer_flow'):
                        task.failed_automation("E-wallet not supported"); return False
                    try: bank.login_sequence()
                    except Exception: pass
                    success = bank.ewallet_transfer_flow(account, clean_amt, etype, ticket_number=ticket)
                elif is_ib:
                    if not hasattr(bank, 'interbank_transfer_flow'):
                        task.failed_automation("Interbank not supported"); return False
                    try: bank.login_sequence()
                    except Exception: pass
                    bcode = self.get_bank_code(tx.get('bank_name', ''))
                    success = bank.interbank_transfer_flow(account, clean_amt, bcode, player_name=player, ticket_number=ticket)
                else:
                    try: bank.login_sequence()
                    except Exception: pass
                    success = bank.bank_transfer_flow(account, clean_amt, player_name=player, ticket_number=ticket)

                if success:
                    with _macan_processing_lock:
                        self.processed_tickets.add(ticket)
                        self.queued_tickets.discard(ticket)
                    task.complete_automation()
                    remark = f"✅ SUCCESS - {dname} ({btype})"
                else:
                    task.failed_automation("Transaction failed")
                    remark = f"❌ FAILED {dname} ({btype})"

                if hasattr(bank, 'last_screenshot') and bank.last_screenshot:
                    self.screenshots[ticket] = self._relocate_screenshot(ticket, bank.last_screenshot)
                    threading.Thread(target=self._save_screenshots_map, daemon=True).start()

                self._push_to_sheet(tx, dname, btype, ticket, amount, success, remark)
                self._update_remark(ticket, remark, success)
                _macan_active_popups.pop(ticket, None)
                return success

            except Exception as e:
                if getattr(task, 'stopped_by_user', False):
                    self._update_remark(ticket, f"CANCELLED {dname} ({btype})", False, "cancelled")
                else:
                    task.failed_automation(str(e))
                    self._push_to_sheet(tx, dname, btype, ticket, amount, False, str(e)[:80])
                    self._update_remark(ticket, f"❌ {dname} ({btype}) ERROR: {str(e)[:50]}", False)
                _macan_active_popups.pop(ticket, None)
                return False
        except Exception as e:
            self.log_message(f"❌ MACAN device error: {e}", "error")
            _macan_active_popups.pop(tx.get('ticket_number',''), None)
            return False

    def _push_to_sheet(self, tx, device_name, bank_type, ticket, amount, success, message=""):
        """Google Sheet logging (same sheet_logger.py used by the Mystic flow)."""
        try:
            import sheet_logger
            label = self.get_device_label(device_name, bank_type)
            sheet_logger.log_withdrawal(
                _shared_config_path('sheet_config.json'),
                ticket=ticket,
                status='success' if success else 'failed',
                user=str(tx.get('username', '') or tx.get('player_name', '')),
                name=str(tx.get('player_name', '') or ''),
                amount=self.clean_amount(str(amount)),
                device_label=label, device_name=device_name, bank_type=bank_type,
                message=message, log=lambda m: self.log_message(m, "info"),
                is_interbank=bool(tx.get('is_interbank', False)),
                is_ewallet=bool(tx.get('is_ewallet', False)),
                bank_name=str(tx.get('bank_name', '') or ''))
        except Exception as e:
            try: self.log_message(f"⚠️ Sheet push skipped: {e}", "warning")
            except Exception: pass

    def _update_remark(self, ticket_number, info, success=True, status_override=None):
        with _macan_data_lock:
            for row in self.all_data:
                if len(row) > 1 and str(row[1]) == str(ticket_number):
                    while len(row) < 16: row.append("")
                    if status_override == "cancelled": status = "cancelled"; remark = f"⏸️ {info}"
                    elif success:                      status = "success";   remark = f"✅ {info}"
                    else:                              status = "failure";   remark = f"❌ {info}"
                    row[15] = remark
                    self.transaction_status[ticket_number] = status
                    break

    # ── Queue controls ────────────────────────────────────────────────────────
    def toggle_pause(self):
        global _macan_queue_paused, _macan_queue_pause_event
        if not _macan_queue_paused:
            _macan_queue_pause_event.clear(); _macan_queue_paused = True
            self.log_message("⏸ MACAN Queue paused", "warning")
        else:
            _macan_queue_pause_event.set(); _macan_queue_paused = False
            self.log_message("▶ MACAN Queue resumed", "success")

    def queue_all_pending(self) -> int:
        global _macan_priority_counter
        added = 0
        with _macan_data_lock:
            snapshot = list(self.all_data)
        for row in snapshot:
            if len(row) < 2: continue
            t = str(row[1])
            if (t not in self.processed_tickets and t not in self.removed_tickets
                    and t not in _macan_removed_tickets and t not in _macan_processing_tickets
                    and t not in self.queued_tickets):
                tx = self._prep_tx(row)
                with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                _macan_processing_queue.put((time.time(), cnt, tx))
                self.queued_tickets.add(t); added += 1
        self.log_message(f"🚀 MACAN queued {added} pending", "success")
        return added

    def clear_queue(self):
        for t in list(_macan_active_popups.keys()):
            try: _macan_active_popups[t].stop_automation()
            except Exception: pass
        with _macan_data_lock:
            snapshot = list(self.all_data)
        for row in snapshot:
            if len(row) < 2: continue
            t = str(row[1])
            if t not in self.processed_tickets:
                self.removed_tickets.add(t); _macan_removed_tickets.add(t)
                self.queued_tickets.discard(t); _macan_processing_tickets.discard(t)
        try:
            while True: _macan_processing_queue.get_nowait(); _macan_processing_queue.task_done()
        except queue.Empty: pass
        with _macan_data_lock: self.queued_tickets.clear()
        self.log_message("🗑️ MACAN queue cleared", "success")

    def _remove_from_queue(self, ticket):
        temp = []
        while True:
            try:
                item = _macan_processing_queue.get_nowait()
                if item[2].get('ticket_number') != ticket: temp.append(item)
                else: self.removed_tickets.add(ticket); _macan_removed_tickets.add(ticket)
            except queue.Empty: break
        for it in temp: _macan_processing_queue.put(it)

    def _prep_tx(self, row):
        ticket   = row[1] if len(row) > 1 else "Unknown"
        bank     = row[4] if len(row) > 4 else ""
        account  = row[5] if len(row) > 5 else ""
        name     = row[6] if len(row) > 6 else ""
        amount   = row[9] if len(row) > 9 else ""
        is_ew    = self.is_ewallet("","",bank)
        is_ib    = False
        if not is_ew:
            is_ib = not any(b in (bank or '').lower() for b in ["bca","bni","bri","mandiri","mdr"]) if bank else False
        return {
            'ticket_number': ticket, 'payment_method': 'bank_transfer',
            'payment_type': 'interbank' if is_ib else ('e-wallet' if is_ew else 'bank_transfer'),
            'amount': amount, 'account_number': account, 'bank_name': bank,
            'player_name': name, 'is_ewallet': is_ew, 'retry_count': 0,
            'is_interbank': is_ib, 'target_bank': self.get_bank_code(bank) if is_ib else None,
        }

    def _add_manual_core(self, ticket, amount, account, name, bank, trans_type, username='MANUAL'):
        global _macan_priority_counter
        try:
            is_ew = (trans_type == 'ewallet')
            is_ib = (trans_type == 'interbank')
            tx = {
                'ticket_number': ticket, 'payment_method': 'bank_transfer',
                'payment_type': 'interbank' if is_ib else ('e-wallet' if is_ew else 'bank_transfer'),
                'amount': amount, 'account_number': account,
                'bank_name': bank.upper() if bank else '',
                'player_name': name, 'username': username,
                'is_ewallet': is_ew, 'is_interbank': is_ib,
                'target_bank': bank if (is_ib or is_ew) else None,
            }
            with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
            _macan_processing_queue.put((time.time(), cnt, tx))
            self.queued_tickets.add(ticket); self.existing_tickets.add(ticket)
            row = [len(self.all_data)+1, ticket, 'MANUAL', username, bank.upper() if bank else '',
                   account, name, 'IDR', 'MANUAL', amount,
                   datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                   'PENDING','','','', f'Queued via manual',
                   datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')]
            with _macan_data_lock: self.all_data.append(row)
            self.log_message(f"✅ MACAN manual tx {ticket} queued", "success")
            return {'success': True, 'ticket': ticket}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    # ── Monitoring ────────────────────────────────────────────────────────────
    def open_browser(self):
        # ✅ UNIFIED: Use shared Chrome instance on port 9222 (started by Mpobot.py)
        # Navigate to macan tab in existing Chrome instead of launching separate instance
        import subprocess, sys
        profile_dir = os.path.join(
            os.environ.get('APPDATA', os.path.expanduser('~')),
            'MPOPLAY_AUTO_WD', 'ChromeProfile'
        )
        chrome_port = 9222
        
        # Try to open /macan URL in existing Chrome via remote debugging
        try:
            import urllib.request
            # Check if Chrome is running on port 9222
            urllib.request.urlopen(f"http://127.0.0.1:{chrome_port}/json/version", timeout=2)
            self.log_message(f"ℹ️ Chrome already running on port {chrome_port} — use 'Switch Flow' button to navigate", "info")
            return True
        except:
            # Chrome not running, launch shared instance
            self.log_message(f"🌐 Launching shared Chrome on port {chrome_port}...", "info")
            chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
            if not os.path.exists(chrome_path):
                chrome_path = "chrome"
            
            os.makedirs(profile_dir, exist_ok=True)
            
            URLS = [
                "http://127.0.0.1:9090/macan",
            ]
            cmd = [chrome_path, f"--remote-debugging-port={chrome_port}", f"--user-data-dir={profile_dir}"] + URLS
            
            try:
                creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
                subprocess.Popen(cmd, creationflags=creation_flag)
                return True
            except Exception as e:
                self.log_message(f"❌ Failed to launch Chrome: {e}", "error")
                return False

    def connect_to_browser(self):
        if not _SELENIUM_AVAILABLE:
            self.log_message("❌ Selenium not installed", "error"); return False
        try:
            opts = Options()
            opts.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
            self.driver = webdriver.Chrome(options=opts)
            self.driver.get(self.target_url)
            time.sleep(3)
            self._dismiss_announcement_popup()  # ← Dismiss any announcement popups
            self.log_message("✅ MACAN connected to Chrome!", "success"); return True
        except Exception as e:
            self.log_message(f"❌ MACAN browser: {e}", "error"); return False

    def _dismiss_announcement_popup(self):
        """Dismiss announcement/maintenance popups that block the UI."""
        try:
            # Look for the announcement popup button: id="announcementPopupAckBtn"
            btn = self.driver.find_elements("id", "announcementPopupAckBtn")
            if btn:
                self.log_message("🔔 Found announcement popup, dismissing...", "info")
                btn[0].click()
                time.sleep(0.5)  # Wait for popup to close
                self.log_message("✅ Announcement popup dismissed", "success")
        except Exception:
            pass  # Popup not found is fine, continue normally

    def start_monitoring(self):
        if not self.connect_to_browser(): return
        self.is_monitoring = True
        # Health check Google Sheet connection on startup
        try:
            import sheet_logger
            sheet_logger.validate_connection(_shared_config_path('sheet_config.json'), 
                                            log=lambda m: self.log_message(m, "info"))
        except Exception as e:
            self.log_message(f"⚠️  Sheet health check skipped: {e}", "warning")
        self.log_message("🚀 MACAN monitoring started", "success")
        threading.Thread(target=self._monitoring_loop, daemon=True).start()

    def stop_monitoring(self):
        self.is_monitoring = False
        self.log_message("⏹ MACAN monitoring stopped", "info")
        try:
            if self.driver: self.driver.execute_script("window.stop();")
        except Exception: pass

    def _monitoring_loop(self):
        count = 0
        while self.is_monitoring:
            count += 1
            self._run_collection(count)

    def _run_collection(self, count=1):
        global _macan_priority_counter
        if not self.is_monitoring: return
        try:
            if not self.driver:
                if not self.connect_to_browser(): return
            cur = self.driver.current_url or ""
            if self.target_url and self.target_url not in cur:
                self.driver.get(self.target_url); time.sleep(5)
            time.sleep(2)
            ct = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            txs = self._scrape_table()
            if txs:
                queued = 0
                with _macan_data_lock:
                    self.all_data.extend(txs)
                    for row in txs:
                        t = str(row[1]).strip()
                        if (t not in self.processed_tickets and t not in self.queued_tickets
                                and t not in _macan_removed_tickets and t not in _macan_processing_tickets):
                            tx2 = self._prep_tx(row)
                            with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                            _macan_processing_queue.put((time.time(), cnt, tx2))
                            self.queued_tickets.add(t); queued += 1
                self.log_message(f"✅ MACAN collection {count}: {len(txs)} scraped, {queued} queued", "success")
        except Exception as e:
            self.log_message(f"❌ MACAN collection error: {e}", "error")

    def single_scan(self):
        threading.Thread(target=lambda: self._run_collection(0), daemon=True).start()

    def _scrape_table(self):
        txs = []
        try:
            cfg = _clean_macan_table(self.macan_table)
            c = {k: cfg[k] - 1 for k in MACAN_TABLE_COLUMN_KEYS}   # config is 1-based, JS cells[] is 0-based
            need = max([cfg["min_cells"]] + [c[k] + 1 for k in MACAN_TABLE_COLUMN_KEYS])
            js = """
const table = document.getElementById(%s);
if (!table) return [];
const rows = table.querySelectorAll('tbody tr');
const data = [];
rows.forEach(row => {
    const cells = row.querySelectorAll('td');
    if (cells.length < %d) return;
    const tanggal = cells[%d].innerText.trim();
    const usernameEl = cells[%d].querySelector('strong');
    const username = usernameEl ? usernameEl.innerText.trim() : cells[%d].innerText.trim();
    const bankTujuanInput = cells[%d].querySelector('input');
    const bankTujuan = bankTujuanInput ? bankTujuanInput.value : cells[%d].innerText.trim();
    const bankAsalInput = cells[%d].querySelector('input');
    const bankAsal = bankAsalInput ? bankAsalInput.value : cells[%d].innerText.trim();
    const jumlahEl = cells[%d].querySelector('strong');
    const jumlah = jumlahEl ? jumlahEl.innerText.trim() : cells[%d].innerText.trim();
    const noteInput = cells[%d].querySelector('input');
    const note = noteInput ? noteInput.value : cells[%d].innerText.trim();
    const adminEl = cells[%d].querySelector('strong');
    const admin = adminEl ? adminEl.innerText.trim() : cells[%d].innerText.trim();
    data.push({tanggal,username,bank_tujuan:bankTujuan,bank_asal:bankAsal,jumlah,note,admin});
});
return data;
""" % (json.dumps(cfg["table_id"]), need,
       c["tanggal"],
       c["username"], c["username"],
       c["bank_tujuan"], c["bank_tujuan"],
       c["bank_asal"], c["bank_asal"],
       c["jumlah"], c["jumlah"],
       c["note"], c["note"],
       c["admin"], c["admin"])
            rows_data = self.driver.execute_script(js)
            processed = set(self.processed_tickets) | set(self.existing_tickets) | set(self.queued_tickets) | _macan_removed_tickets | _macan_processing_tickets
            for i, rd in enumerate(rows_data or []):
                try:
                    tanggal = rd.get('tanggal','').strip()
                    if not tanggal or tanggal in processed: continue
                    note  = rd.get('note','')
                    admin = rd.get('admin','')
                    if "manual bot" not in note.lower(): continue
                    if self.admin_username and admin.lower() != self.admin_username.lower(): continue
                    bank_tujuan = rd.get('bank_tujuan','')
                    parts = bank_tujuan.split(' - ')
                    bank = (parts[0].strip()) if parts else ''
                    account = (parts[1].strip()) if len(parts) > 1 else ''
                    acct_name = (parts[2].strip()) if len(parts) > 2 else rd.get('username','')
                    amount = self.format_amount(rd.get('jumlah',''))
                    tx = [str(i+1), tanggal, "macantogel", rd.get('username',''), bank.upper(),
                          account, acct_name, "IDR", "", amount, tanggal, "APPROVED", "",
                          admin, note, f"Note: {note}",
                          datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')]
                    txs.append(tx)
                    processed.add(tanggal)
                    self.existing_tickets.add(tanggal)
                except Exception: pass
        except Exception as e:
            self.log_message(f"❌ MACAN scrape: {e}", "error")
        return txs

    def load_existing_data(self):
        try:
            csv_path = self.get_data_path("withdrawal_monitoring.csv")
            if not os.path.exists(csv_path): return
            if not _PD_AVAILABLE: return
            df = __import__('pandas').read_csv(csv_path, dtype=str, keep_default_na=False)
            if df.empty: return
            expected = ["No","Ticket ID","Website","Username","Bank","Account Number",
                        "Account Name","Currency","Wallet","Amount","Created Time","Status",
                        "Processed Time","Admin","Notes","Remark","Collection Time"]
            for col in expected:
                if col not in df.columns: df[col] = ''
            df = df[expected]
            with _macan_data_lock:
                self.all_data = []
                for _, row in df.iterrows():
                    r = [str(v).strip() if str(v).strip() != 'nan' else '' for v in row.values]
                    while len(r) < 17: r.append('')
                    self.all_data.append(r[:17])
                for row in self.all_data:
                    if len(row) < 2: continue
                    t = str(row[1]).strip()
                    if not t or t == 'nan': continue
                    self.existing_tickets.add(t)
                    s = str(row[11]).strip().upper() if len(row) > 11 else ''
                    if s in ('SUCCESS','PROCESSED','APPROVED','COMPLETED'):
                        self.processed_tickets.add(t)
                    elif s in ('REMOVED','CANCELLED','CANCELED'):
                        self.removed_tickets.add(t); _macan_removed_tickets.add(t)
        except Exception as e:
            self.log_message(f"❌ MACAN load data: {e}", "error")

    def save_csv(self):
        if not _PD_AVAILABLE: return
        try:
            pd = __import__('pandas')
            headers = ["No","Ticket ID","Website","Username","Bank","Account Number",
                       "Account Name","Currency","Wallet","Amount","Created Time","Status",
                       "Processed Time","Admin","Notes","Remark","Collection Time"]
            with _macan_data_lock:
                df = pd.DataFrame(list(self.all_data), columns=headers)
            df.to_csv(self.get_data_path("withdrawal_monitoring.csv"), index=False, encoding='utf-8')
        except Exception as e:
            self.log_message(f"❌ MACAN save CSV: {e}", "error")

    def parse_date(self, s):
        if not s: return datetime.datetime.min
        s = str(s).strip()
        for fmt in ["%d %b %Y %H:%M:%S","%d %b %Y %H:%M","%Y-%m-%d %H:%M:%S","%Y-%m-%d %H:%M"]:
            try: return datetime.datetime.strptime(s, fmt)
            except ValueError: continue
        return datetime.datetime.min

    # ── Full startup ───────────────────────────────────────────────────────────
    def startup(self):
        self.log_message("🐯 MACAN Server starting…", "success")
        self.load_existing_data()
        self.load_saved_ips()
        self._load_screenshots_map()
        self.start_processors()
        self.log_message("🐯 MACAN Server ready", "success")
        return self


# ══════════════════════════════════════════════════════════════════════════════
# BLUEPRINT FACTORY
# ══════════════════════════════════════════════════════════════════════════════
def create_macan_blueprint(macan_srv: MacanWDServer, base_dir: str) -> Blueprint:
    """
    Returns a Flask Blueprint with all MACAN API routes.
    Register it on the main Mpobot Flask app with:
        app.register_blueprint(bp, url_prefix='/macan')
    
    The Blueprint routes are protected automatically by Mpobot's
    auth.py before_request hook that runs on every route.
    """
    bp = Blueprint('macan', __name__)

    # Resolve the macan.html that serves the MACAN frontend
    macan_html_path = os.path.join(base_dir, 'ui', 'macan.html')

    # ── Static files ──────────────────────────────────────────────────────────
    @bp.route('/', methods=['GET'])
    @bp.route('', methods=['GET'])
    def macan_index():
        if os.path.exists(macan_html_path):
            return flask_send_file(macan_html_path)
        return '<h1>macan.html not found</h1>', 404

    @bp.route('/macan.png', methods=['GET'])
    def macan_logo():
        for d in (macan_srv._base_dir, base_dir):
            icon = os.path.join(d, 'ui', 'macan.png')
            if os.path.exists(icon):
                return flask_send_file(icon, mimetype='image/png')
        return '', 404

    @bp.route('/screenshots/<path:filename>', methods=['GET'])
    @bp.route('/api/screenshots/<path:filename>', methods=['GET'])
    def macan_screenshots(filename):
        if ".." in filename or filename.startswith("/"):
            return jsonify({"error": "Invalid path"}), 400
        clean = filename.replace("screenshots/","").replace("screenshots\\","")
        path  = os.path.join(macan_srv._screenshots_dir, clean)
        if os.path.exists(path) and os.path.isfile(path):
            return flask_send_file(path, mimetype="image/png")
        return jsonify({"error": "Screenshot not found"}), 404

    # ── Health ────────────────────────────────────────────────────────────────
    @bp.route('/api/health', methods=['GET','OPTIONS'])
    def api_health():
        return jsonify({'status':'ok','app':'MACAN AUTO WD','time':datetime.datetime.now().isoformat()})

    # ── Logs ──────────────────────────────────────────────────────────────────
    @bp.route('/api/log', methods=['GET'])
    def api_log():
        since = int(request.args.get('since', 0))
        with _macan_log_lock:
            entries = [e for e in _macan_log_buffer if e['id'] > since]
            latest  = _macan_log_seq
        return jsonify({'success': True, 'entries': entries, 'latest_id': latest})

    # ── Monitoring status ─────────────────────────────────────────────────────
    @bp.route('/api/monitoring/status', methods=['GET'])
    def api_monitoring_status():
        return jsonify({
            'success': True, 'is_monitoring': macan_srv.is_monitoring,
            'paused': _macan_queue_paused,
            'queue_size': _macan_processing_queue.qsize(),
            'active_tasks': len(_macan_active_popups),
            'total_records': len(macan_srv.all_data),
            'processed': len(macan_srv.processed_tickets),
            'queued': len(macan_srv.queued_tickets),
        })

    @bp.route('/api/monitoring/start', methods=['POST','OPTIONS'])
    def api_monitoring_start():
        if request.method == 'OPTIONS': return '', 204
        if macan_srv.is_monitoring: return jsonify({'success': False, 'error': 'Already monitoring'})
        threading.Thread(target=macan_srv.start_monitoring, daemon=True).start()
        return jsonify({'success': True, 'message': 'Monitoring started'})

    @bp.route('/api/monitoring/stop', methods=['POST','OPTIONS'])
    def api_monitoring_stop():
        if request.method == 'OPTIONS': return '', 204
        macan_srv.stop_monitoring()
        return jsonify({'success': True, 'message': 'Monitoring stopped'})

    @bp.route('/api/monitoring/scan', methods=['POST','OPTIONS'])
    def api_monitoring_scan():
        if request.method == 'OPTIONS': return '', 204
        macan_srv.single_scan()
        return jsonify({'success': True, 'message': 'Single scan started'})

    # ── MACAN config ──────────────────────────────────────────────────────────
    @bp.route('/api/macan/config', methods=['GET'])
    def api_macan_config_get():
        return jsonify({'success': True, 'target_url': macan_srv.target_url,
                        'admin_username': macan_srv.admin_username,
                        'macan_table': _clean_macan_table(macan_srv.macan_table),
                        'macan_table_defaults': dict(MACAN_TABLE_DEFAULTS)})

    @bp.route('/api/macan/config/save', methods=['POST','OPTIONS'])
    def api_macan_config_save():
        if request.method == 'OPTIONS': return '', 204
        try:
            data = request.get_json(force=True, silent=True) or {}
            if 'target_url'     in data: macan_srv.target_url     = data['target_url'].strip()
            if 'admin_username' in data: macan_srv.admin_username = data['admin_username'].strip()
            if 'macan_table'    in data: macan_srv.macan_table    = _clean_macan_table(data.get('macan_table'))
            macan_srv._save_macan_config()
            return jsonify({'success': True,
                            'macan_table': _clean_macan_table(macan_srv.macan_table),
                            'macan_table_defaults': dict(MACAN_TABLE_DEFAULTS)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    # ── Transactions ──────────────────────────────────────────────────────────
    @bp.route('/api/transactions', methods=['GET'])
    def api_transactions():
        try:
            data = []
            with _macan_data_lock:
                snapshot = [list(r) for r in macan_srv.all_data]
            for row in snapshot:
                while len(row) < 17: row.append("")
                ticket = str(row[1]).strip()
                status = macan_srv.transaction_status.get(ticket,'')
                if not status:
                    if ticket in macan_srv.processed_tickets: status = 'success'
                    elif ticket in macan_srv.queued_tickets:  status = 'queued'
                    elif ticket in macan_srv.removed_tickets or ticket in _macan_removed_tickets: status = 'removed'
                    elif ticket in _macan_processing_tickets: status = 'queued'
                    else:                                     status = 'pending'
                data.append({
                    'no':str(row[0]),'ticket_id':str(row[1]),'website':str(row[2]),'username':str(row[3]),
                    'bank':str(row[4]),'account_number':str(row[5]),'account_name':str(row[6]),
                    'currency':str(row[7]),'wallet':str(row[8]),'amount':str(row[9]),
                    'created_time':str(row[10]),'status':str(row[11]),'processed_time':str(row[12]),
                    'admin':str(row[13]),'notes':str(row[14]),'remark':str(row[15]),
                    'collection_time':str(row[16]),'bot_status':status,
                    'screenshot':macan_srv.screenshots.get(ticket,''),
                })
            return jsonify({'success': True, 'data': data, 'count': len(data)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e), 'data': []}), 500

    @bp.route('/api/stats', methods=['GET'])
    def api_stats():
        return jsonify({
            'success': True,
            'queue_size':      _macan_processing_queue.qsize(),
            'paused':          _macan_queue_paused,
            'processed_count': len(macan_srv.processed_tickets),
            'queued_count':    len(macan_srv.queued_tickets),
            'removed_count':   len(macan_srv.removed_tickets),
            'active_tasks':    len(_macan_active_popups),
            'total_records':   len(macan_srv.all_data),
            'processing_now':  len(_macan_processing_tickets),
        })

    @bp.route('/api/ticket/status', methods=['POST','OPTIONS'])
    def api_ticket_status():
        if request.method == 'OPTIONS': return '', 204
        try:
            data = request.get_json(force=True, silent=True) or {}
            ticket = str(data.get('ticket','')).strip()
            new_status = str(data.get('status','')).strip().lower()
            if not ticket or new_status not in ['pending','queued','success','failure','cancelled','removed']:
                return jsonify({'success': False, 'error': 'Missing ticket or invalid status'}), 400
            found = False
            with _macan_data_lock:
                for row in macan_srv.all_data:
                    if len(row) > 1 and str(row[1]) == ticket:
                        while len(row) < 17: row.append("")
                        old = row[11]; row[11] = new_status.upper()
                        row[15] = f"{row[15]} | 🔄 {old}→{new_status}".strip(" |")
                        macan_srv.transaction_status[ticket] = new_status
                        if new_status == 'success':
                            macan_srv.processed_tickets.add(ticket); macan_srv.queued_tickets.discard(ticket)
                            _macan_processing_tickets.discard(ticket)
                        elif new_status == 'removed':
                            macan_srv.removed_tickets.add(ticket); _macan_removed_tickets.add(ticket)
                            macan_srv.queued_tickets.discard(ticket); _macan_processing_tickets.discard(ticket)
                        found = True; break
            if not found: return jsonify({'success': False, 'error': 'Ticket not found'}), 404
            macan_srv.save_csv()
            return jsonify({'success': True, 'ticket': ticket, 'status': new_status})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/ticket/remove', methods=['POST','OPTIONS'])
    def api_ticket_remove():
        if request.method == 'OPTIONS': return '', 204
        data   = request.get_json(force=True, silent=True) or {}
        ticket = str(data.get('ticket','')).strip()
        if not ticket: return jsonify({'success': False, 'error': 'Missing ticket'}), 400
        with _macan_data_lock:
            orig = len(macan_srv.all_data)
            macan_srv.all_data = [r for r in macan_srv.all_data if len(r) <= 1 or str(r[1]).strip() != ticket]
            deleted = (len(macan_srv.all_data) < orig)
        macan_srv.remove_ticket(ticket)
        macan_srv._remove_from_queue(ticket)
        if deleted: macan_srv.save_csv()
        return jsonify({'success': True, 'deleted': deleted})

    @bp.route('/api/tickets/remove-bulk', methods=['POST','OPTIONS'])
    def api_tickets_remove_bulk():
        if request.method == 'OPTIONS': return '', 204
        try:
            data = request.get_json(force=True, silent=True) or {}
            tickets = [str(t).strip() for t in data.get('tickets',[]) if str(t).strip()]
            if not tickets: return jsonify({'success': False, 'error': 'No tickets'}), 400
            deleted = 0
            with _macan_data_lock:
                orig = len(macan_srv.all_data)
                macan_srv.all_data = [r for r in macan_srv.all_data if len(r) <= 1 or str(r[1]).strip() not in tickets]
                deleted = orig - len(macan_srv.all_data)
                for t in tickets: macan_srv.remove_ticket(t)
            macan_srv.save_csv()
            return jsonify({'success': True, 'deleted': deleted, 'requested': len(tickets)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/queue/pause', methods=['POST','OPTIONS'])
    def api_queue_pause():
        if request.method == 'OPTIONS': return '', 204
        macan_srv.toggle_pause()
        return jsonify({'success': True, 'paused': _macan_queue_paused})

    @bp.route('/api/queue/process-all', methods=['POST','OPTIONS'])
    def api_queue_process_all():
        if request.method == 'OPTIONS': return '', 204
        added = macan_srv.queue_all_pending()
        return jsonify({'success': True, 'added': added})

    @bp.route('/api/queue/clear', methods=['POST','OPTIONS'])
    def api_queue_clear():
        if request.method == 'OPTIONS': return '', 204
        macan_srv.clear_queue()
        return jsonify({'success': True})

    @bp.route('/api/queue/retry-add', methods=['POST','OPTIONS'])
    def api_queue_retry_add():
        if request.method == 'OPTIONS': return '', 204
        global _macan_priority_counter
        try:
            data = request.get_json(force=True, silent=True) or {}
            tickets = data.get('tickets', [])
            added, results = 0, []
            with _macan_data_lock:
                for ticket in tickets:
                    orig = str(ticket).strip()
                    if not orig: continue
                    orig_row = next((list(r) for r in macan_srv.all_data if len(r)>1 and str(r[1])==orig), None)
                    if not orig_row: results.append({'ticket':orig,'success':False,'error':'Not found'}); continue
                    macan_srv.all_data = [r for r in macan_srv.all_data if not (len(r)>1 and str(r[1])==orig)]
                    for s in [macan_srv.processed_tickets, macan_srv.queued_tickets,
                               macan_srv.removed_tickets, macan_srv.existing_tickets]:
                        s.discard(orig)
                    _macan_processing_tickets.discard(orig); _macan_removed_tickets.discard(orig)
                    macan_srv.transaction_status.pop(orig, None)
                    new_t = f"{orig}-retry-{int(time.time())}"; new_row = orig_row[:]
                    new_row[1] = new_t
                    while len(new_row) < 17: new_row.append("")
                    new_row[15] = f"🔄 RETRY from {orig}"; new_row[12] = ""
                    tx = macan_srv._prep_tx(new_row)
                    with _macan_priority_lock: _macan_priority_counter += 1; cnt = _macan_priority_counter
                    _macan_processing_queue.put((time.time(), cnt, tx))
                    macan_srv.queued_tickets.add(new_t); macan_srv.existing_tickets.add(new_t)
                    macan_srv.all_data.append(new_row)
                    added += 1; results.append({'original':orig,'new':new_t,'success':True})
            return jsonify({'success': True, 'added': added, 'results': results})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/manual/add', methods=['POST','OPTIONS'])
    def api_manual_add():
        if request.method == 'OPTIONS': return '', 204
        try:
            d = request.get_json(force=True, silent=True) or {}
            ticket = str(d.get('ticket','')).strip()
            username = str(d.get('username','MANUAL')).strip() or 'MANUAL'
            amount   = macan_srv.clean_amount(str(d.get('amount','')))
            account  = str(d.get('account','')).strip()
            name     = str(d.get('name','')).strip()
            bank     = str(d.get('bank','')).strip()
            ttype    = str(d.get('type','regular')).strip()
            if not all([ticket, amount, account, name, bank]):
                return jsonify({'success': False, 'error': 'Missing required fields'})
            if ticket in macan_srv.processed_tickets:
                return jsonify({'success': False, 'error': 'Already processed'})
            if ticket in macan_srv.queued_tickets:
                return jsonify({'success': False, 'error': 'Already queued'})
            return jsonify(macan_srv._add_manual_core(ticket, amount, account, name, bank, ttype, username))
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/bulk/add', methods=['POST','OPTIONS'])
    def api_bulk_add():
        if request.method == 'OPTIONS': return '', 204
        try:
            d = request.get_json(force=True, silent=True) or {}
            rows = d.get('rows', [])
            added = skipped = 0
            for row in rows:
                try:
                    t = str(row.get('ticket','')).strip()
                    if not t or t in macan_srv.processed_tickets or t in macan_srv.queued_tickets:
                        skipped += 1; continue
                    r = macan_srv._add_manual_core(
                        t, macan_srv.clean_amount(str(row.get('amount',''))),
                        str(row.get('account','')).strip(),
                        str(row.get('account_name',row.get('name',''))).strip(),
                        str(row.get('bank','')).strip(),
                        str(row.get('type','regular')).strip(),
                        str(row.get('username','BULK')).strip() or 'BULK',
                    )
                    if r.get('success'): added += 1
                    else: skipped += 1
                except Exception: skipped += 1
            return jsonify({'success': True, 'added': added, 'skipped': skipped, 'total': len(rows)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    # ── Popups / active tasks ─────────────────────────────────────────────────
    @bp.route('/api/popups', methods=['GET'])
    def api_popups():
        tasks = []
        for ticket, task in list(_macan_active_popups.items()):
            if isinstance(task, MacanBankTask):
                tasks.append({
                    'ticket': task.ticket_number, 'bank': task.bank_name,
                    'player': task.player_name, 'amount': task.amount,
                    'is_running': task.is_running, 'completed': task.processing_completed,
                    'log': task.status_log[-15:],
                })
        return jsonify({'success': True, 'tasks': tasks})

    @bp.route('/api/popups/stop', methods=['POST','OPTIONS'])
    def api_popups_stop():
        if request.method == 'OPTIONS': return '', 204
        d      = request.get_json(force=True, silent=True) or {}
        ticket = str(d.get('ticket',''))
        if ticket in _macan_active_popups:
            _macan_active_popups[ticket].stop_automation()
            return jsonify({'success': True})
        return jsonify({'success': False, 'error': 'Task not found'}), 404

    # ── PENDING LIST (the Settings tab "live list" of this site) ─────────────
    @bp.route('/api/settings/pending', methods=['GET'])
    def api_settings_pending():
        pending = []
        try:
            with _macan_data_lock:
                snapshot = [list(r) for r in macan_srv.all_data]
            for row in snapshot:
                while len(row) < 17:
                    row.append('')
                ticket = str(row[1]).strip()
                if not ticket:
                    continue
                status = macan_srv.transaction_status.get(ticket, '')
                if not status:
                    if ticket in macan_srv.processed_tickets:
                        status = 'success'
                    elif ticket in macan_srv.queued_tickets:
                        status = 'queued'
                    elif ticket in macan_srv.removed_tickets or ticket in _macan_removed_tickets:
                        status = 'removed'
                    else:
                        status = 'pending'
                if status not in ('pending', 'queued'):
                    continue
                pending.append({
                    'ticket_id': ticket,
                    'website':   str(row[2]),
                    'username':  str(row[3]),
                    'amount':    str(row[9]),
                    'bank':      str(row[4]),
                    'ss_result': '',
                    'reply':     status,
                })
            return jsonify({'success': True, 'pending': pending[:200], 'count': len(pending)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e), 'pending': []}), 500

    # ── Devices ───────────────────────────────────────────────────────────────
    @bp.route('/api/devices/config', methods=['GET'])
    def api_devices_config():
        macan_srv._reload_shared_ips_if_changed()
        cfg = {}
        for dn, info in macan_srv.device_config.items():
            cfg[dn] = {'ip': info['ip'], 'name': info.get('name', ''), 'banks': {}}
            for bank, settings in info['banks'].items():
                cfg[dn]['banks'][bank] = {k: v for k, v in settings.items() if k not in ('password', 'pin')}
                cfg[dn]['banks'][bank]['has_password'] = bool(settings.get('password'))
                cfg[dn]['banks'][bank]['has_pin'] = bool(settings.get('pin'))
        return jsonify({'success': True, 'config': cfg})

    @bp.route('/api/devices/save', methods=['POST','OPTIONS'])
    def api_devices_save():
        if request.method == 'OPTIONS': return '', 204
        # pick up changes made by another flow before writing
        macan_srv._reload_shared_ips_if_changed()
        try:
            data = request.get_json(force=True, silent=True) or {}
            cfg  = data.get('config', {})
            for dn, info in cfg.items():
                if dn not in macan_srv.device_config: continue
                if 'ip' in info: macan_srv.device_config[dn]['ip'] = str(info['ip']).strip()
                if 'name' in info: macan_srv.device_config[dn]['name'] = str(info['name']).strip()[:40]
                for bank, settings in info.get('banks', {}).items():
                    if bank not in macan_srv.device_config[dn]['banks']: continue
                    for key in ['enabled','ewallet','interbank']:
                        if key in settings: macan_srv.device_config[dn]['banks'][bank][key] = bool(settings[key])
                    if 'name' in settings:
                        macan_srv.device_config[dn]['banks'][bank]['name'] = str(settings['name']).strip()[:40]
                    if settings.get('password'):
                        macan_srv.device_config[dn]['banks'][bank]['password'] = str(settings['password'])
                    if settings.get('pin'):
                        macan_srv.device_config[dn]['banks'][bank]['pin'] = str(settings['pin'])
            macan_srv.save_phone_ips()
            macan_srv.update_available_devices()
            return jsonify({'success': True, 'message': 'Config saved'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/devices/find', methods=['POST','OPTIONS'])
    def api_devices_find():
        if request.method == 'OPTIONS': return '', 204
        output = macan_srv.find_device_ips()
        return jsonify({'success': True, 'output': output,
                        'devices': macan_srv._parse_adb_devices(output)})

    # ── Google Sheet ─────────────────────────────────────────────────────────
    def _sheet_path():
        # ONE sheet_config.json for every flow (Mystic / MACAN / Markisa / QQDEWA)
        return _shared_config_path('sheet_config.json')

    def _sheet_device_rows(cfg):
        rows, seen, warnings = [], set(), []
        for dn, info in macan_srv.device_config.items():
            for bank, st in info['banks'].items():
                if not st.get('enabled'):
                    continue
                label = macan_srv.get_device_label(dn, bank)
                key = f"{label}|{bank}"
                if key in seen:
                    warnings.append(f"Two phones share the name '{label}' for {bank}. Give each one a different name in the Devices tab.")
                    continue
                seen.add(key)
                rows.append({'key': key, 'device': dn, 'label': label, 'bank': bank,
                             'column': cfg.get('column_map', {}).get(key, ''), 'known': True})
        for key, col in (cfg.get('column_map') or {}).items():
            if key not in seen:
                rows.append({'key': key, 'device': '', 'label': key.split('|')[0],
                             'bank': key.split('|')[-1], 'column': col, 'known': False})
        return rows, warnings

    def _sheet_merge(cfg, data):
        if 'enabled' in data: cfg['enabled'] = bool(data['enabled'])
        if 'web_app_url' in data:
            url = str(data['web_app_url']).strip()
            if url and not url.startswith('https://script.google.com/'):
                raise ValueError('Web App URL must start with https://script.google.com/')
            cfg['web_app_url'] = url
        if str(data.get('token', '')).strip(): cfg['token'] = str(data['token']).strip()
        if 'sheet_name' in data: cfg['sheet_name'] = str(data['sheet_name']).strip()[:60] or 'WD'
        if 'start_row' in data:
            try: cfg['start_row'] = max(1, int(data['start_row']))
            except Exception: raise ValueError('Start row must be a number')
        if 'default_staff' in data: cfg['default_staff'] = str(data['default_staff']).strip()[:30] or 'BOT'
        if 'success_negative' in data: cfg['success_negative'] = bool(data['success_negative'])
        if 'failed_note' in data: cfg['failed_note'] = str(data['failed_note']).strip()[:40] or '-{amount}-'
        for fk in ('fee_interbank', 'fee_device1', 'fee_ewallet'):
            if fk in data:
                try: cfg[fk] = max(0, int(float(str(data[fk]).replace(',', '').strip() or '0')))
                except Exception: raise ValueError('Fee must be a number')
        if isinstance(data.get('column_map'), dict):
            cm = {}
            for k, v in data['column_map'].items():
                v = str(v).strip().upper()
                if re.fullmatch(r'[A-Z]{1,3}', v):
                    cm[str(k)] = v
            cfg['column_map'] = cm
        return cfg

    @bp.route('/api/sheet/config', methods=['GET', 'POST', 'OPTIONS'])
    def api_sheet_config():
        if request.method == 'OPTIONS': return '', 204
        try:
            import sheet_logger as _sl
        except Exception:
            return jsonify({'success': False, 'error': 'sheet_logger.py not found'}), 500
        try:
            cfg = _sl.read_config(_sheet_path())
            if request.method == 'POST':
                data = request.get_json(force=True, silent=True) or {}
                cfg = _sheet_merge(cfg, data)
                _sl.write_config(_sheet_path(), cfg)
                macan_srv.log_message("✅ Google Sheet settings saved", "success")
            rows, warnings = _sheet_device_rows(cfg)
            return jsonify({'success': True, 'config': {
                'enabled': cfg['enabled'], 'web_app_url': cfg.get('web_app_url', ''),
                'has_token': bool(cfg.get('token')), 'sheet_name': cfg['sheet_name'],
                'start_row': cfg['start_row'], 'default_staff': cfg['default_staff'],
                'success_negative': cfg.get('success_negative', True),
                'failed_note': cfg.get('failed_note', '-{amount}-'),
                'fee_interbank': cfg.get('fee_interbank', 2500),
                'fee_device1': cfg.get('fee_device1', 6500),
                'fee_ewallet': cfg.get('fee_ewallet', 1000),
                'column_map': cfg.get('column_map', {})},
                'devices': rows, 'warnings': warnings})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/sheet/test', methods=['POST', 'OPTIONS'])
    def api_sheet_test():
        if request.method == 'OPTIONS': return '', 204
        try:
            import sheet_logger as _sl
            cfg = _sl.read_config(_sheet_path())
            data = request.get_json(force=True, silent=True) or {}
            data.pop('column_map', None)
            cfg = _sheet_merge(cfg, data)
            res = _sl.check_connection(cfg)
            return jsonify({'success': bool(res.get('ok')), 'result': res, 'error': res.get('error', '')})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/sheet/status', methods=['GET', 'OPTIONS'])
    def api_sheet_status():
        """Return Google Sheet logging health and pending queue status."""
        if request.method == 'OPTIONS': return '', 204
        try:
            import sheet_logger as _sl
            pending, max_pending, total_sent, total_failed = _sl.get_pending_status(_sheet_path())
            return jsonify({
                'success': True,
                'pending_count': pending,
                'max_pending_ever': max_pending,
                'total_sent': total_sent,
                'total_failed': total_failed,
                'enabled': _sl.read_config(_sheet_path()).get('enabled', False)
            })
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    # ── Browser ───────────────────────────────────────────────────────────────
    @bp.route('/api/browser/open', methods=['POST','OPTIONS'])
    def api_browser_open():
        if request.method == 'OPTIONS': return '', 204
        try:
            macan_srv.open_browser()
            return jsonify({'success': True, 'message': 'Chrome launched'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    # ═══════════════════════════════════════════════════════════════════════
    # WD AGENT (wd_agent.py)
    # ═══════════════════════════════════════════════════════════════════════
    def _agent_ok():
        return _WD_AGENT_AVAILABLE and wd_agent is not None

    @bp.route('/api/wd/stats', methods=['GET'])
    def api_wd_stats():
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            summary = request.args.get('summary', '').lower() in ('1', 'true', 'yes')
            site_id = macan_srv._get_site_id_from_url()
            stats = wd_agent.get_bot_stats(site_id, summary=summary)
            stats['checker_devices'] = wd_agent.get_checker_device_states()
            stats['checker_queue'] = wd_agent.get_checker_queue_count()
            stats['sites'] = [s for s in wd_agent.list_sites() if s.get('id') == site_id]
            stats['site_id'] = site_id
            return jsonify({'success': True, 'stats': stats})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/start', methods=['POST', 'OPTIONS'])
    def api_wd_start():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            site_id = macan_srv._get_site_id_from_url()
            wd_agent.start_agent(macan_srv)
            wd_agent.start_site(site_id)
            return jsonify({'success': True, 'running': True, 'message': f'{site_id} flow started', 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/stop', methods=['POST', 'OPTIONS'])
    def api_wd_stop():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            site_id = macan_srv._get_site_id_from_url()
            wd_agent.stop_site(site_id)
            return jsonify({'success': True, 'running': False, 'message': f'{site_id} flow paused', 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/hard-stop', methods=['POST', 'OPTIONS'])
    def api_wd_hard_stop():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            wd_agent.hard_stop_bot()
            return jsonify({'success': True, 'running': False, 'message': 'WD agent hard-stopped'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/config', methods=['GET'])
    def api_wd_config_get():
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True,
                            'config': wd_agent.get_site_config(site_id),
                            'settings': wd_agent.agent_settings(),
                            'site_id': site_id,
                            'global': {'auto_check_reply_enabled': bool(wd_agent.config.get('auto_check_reply_enabled', True)),
                                       'auto_screenshot_enabled': bool(wd_agent.config.get('auto_screenshot_enabled', True)),
                                       'auto_reject_enabled': bool(wd_agent.config.get('auto_reject_enabled', True))}})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/config', methods=['POST', 'OPTIONS'])
    def api_wd_config_save():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            data = request.get_json(force=True, silent=True) or {}
            def _int(key):
                if data.get(key) in (None, ''): return None
                return max(0, int(float(str(data[key]).replace(',', '').strip())))
            kwargs = {}
            for key in ('enabled', 'auto_approve_enabled', 'auto_send_enabled',
                        'skip_non_new_auto_approve', 'big_for_new', 'big_for_optional',
                        'big_for_manual', 'agent_paused', 'team_paused'):
                if key in data: kwargs[key] = bool(data[key])
            for key in ('url', 'list_url'):
                if data.get(key): kwargs[key] = str(data[key]).strip()
            for key in ('min_amount', 'auto_approve_min_amount', 'auto_approve_max_amount', 'big_amount'):
                val = _int(key)
                if val is None: continue
                if key == 'auto_approve_min_amount':
                    kwargs['auto_approve_min'] = val
                elif key == 'auto_approve_max_amount':
                    kwargs['auto_approve_max'] = val
                else:
                    kwargs[key] = val
            if 'always_send_banks' in data:
                raw = data['always_send_banks']
                if isinstance(raw, str): raw = [x for x in re.split(r'[,\n]+', raw) if x.strip()]
                kwargs['always_send_banks'] = [str(x).lower().strip() for x in (raw or []) if str(x).strip()]
            for key in ('manual_note_keywords', 'hold_note_keywords', 'obscure_note_keywords'):
                if key in data: kwargs[key] = data[key]
            if 'hold_note_mode' in data: kwargs['hold_note_mode'] = data['hold_note_mode']
            if isinstance(data.get('bank_method_map'), dict):
                kwargs['bank_method_map'] = {str(k).lower().strip(): v for k, v in data['bank_method_map'].items() if str(k).strip()}
            if isinstance(data.get('channel_amount_ranges'), dict):
                clean = {}
                for ch, rg in data['channel_amount_ranges'].items():
                    if not isinstance(rg, dict): continue
                    try: clean[str(ch).strip().upper()] = {'min': max(0, int(rg.get('min', 0) or 0)), 'max': max(0, int(rg.get('max', 0) or 0))}
                    except Exception: pass
                kwargs['channel_amount_ranges'] = clean
            if isinstance(data.get('teams_gc_map'), dict):
                kwargs['teams_gc_map'] = {str(k).lower().strip(): str(v).strip() for k, v in data['teams_gc_map'].items() if str(k).strip()}
            elif data.get('teams_gc_name') is not None:
                site_id = macan_srv._get_site_id_from_url()
                kwargs['teams_gc_map'] = {site_id: str(data['teams_gc_name']).strip()}
            site_id = macan_srv._get_site_id_from_url()
            wd_agent.update_site_config(site_id, **kwargs)
            if ('auto_check_reply_enabled' in data or 'auto_screenshot_enabled' in data
                    or 'auto_reject_enabled' in data):
                wd_agent.update_bot_config(
                    auto_check_reply_enabled=data.get('auto_check_reply_enabled'),
                    auto_screenshot_enabled=data.get('auto_screenshot_enabled'),
                    auto_reject_enabled=data.get('auto_reject_enabled'))
            if data.get('macan_url') or data.get('teams_url') or data.get('teams_gc_name') is not None:
                wd_agent.update_agent_settings(
                    macan_url=data.get('macan_url'),
                    teams_url=data.get('teams_url'),
                    teams_gc_name=data.get('teams_gc_name'))
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'config': wd_agent.get_site_config(site_id),
                            'site_id': site_id,
                            'settings': wd_agent.agent_settings()})
        except ValueError as e:
            return jsonify({'success': False, 'error': str(e)}), 400
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/approve', methods=['POST', 'OPTIONS'])
    def api_wd_approve():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            data = request.get_json(force=True, silent=True) or {}
            ticket = str(data.get('ticket_id', '')).strip()
            if not ticket:
                return jsonify({'success': False, 'error': 'ticket_id required'}), 400
            ok = wd_agent.approve_ticket_manual('MACAN UI', ticket, 'Manual UI')
            if not ok:
                return jsonify({'success': False, 'error': 'Ticket not found or approve failed'}), 400
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/remove-pending', methods=['POST', 'OPTIONS'])
    def api_wd_remove_pending():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            data = request.get_json(force=True, silent=True) or {}
            ticket = str(data.get('ticket_id', '')).strip()
            if not ticket:
                return jsonify({'success': False, 'error': 'ticket_id required'}), 400
            return jsonify({'success': bool(wd_agent.remove_pending_ticket(ticket))})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/clear-pending', methods=['POST', 'OPTIONS'])
    def api_wd_clear_pending():
        if request.method == 'OPTIONS': return '', 204
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'removed': wd_agent.clear_all_pending(site_id), 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/clear-screenshots', methods=['POST', 'OPTIONS'])
    def api_wd_clear_screenshots():
        if request.method == 'OPTIONS': return '', 204
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'removed': wd_agent.clear_all_screenshot_checks(site_id), 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/clear-approved', methods=['POST', 'OPTIONS'])
    def api_wd_clear_approved():
        if request.method == 'OPTIONS': return '', 204
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'removed': wd_agent.clear_all_approved(site_id), 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/clear-rejected', methods=['POST', 'OPTIONS'])
    def api_wd_clear_rejected():
        if request.method == 'OPTIONS': return '', 204
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'removed': wd_agent.clear_all_rejected(site_id), 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/clear-ss-errors', methods=['POST', 'OPTIONS'])
    def api_wd_clear_ss_errors():
        if request.method == 'OPTIONS': return '', 204
        try:
            site_id = macan_srv._get_site_id_from_url()
            return jsonify({'success': True, 'removed': wd_agent.clear_all_ss_errors(site_id), 'site_id': site_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/checker/config', methods=['GET', 'POST', 'OPTIONS'])
    def api_wd_checker_config():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        if request.method == 'GET':
            return jsonify({'success': True, 'config': dict(wd_agent.checker_config),
                            'devices': wd_agent.get_checker_device_states(),
                            'queue': wd_agent.get_checker_queue_count()})
        try:
            data = request.get_json(force=True, silent=True) or {}
            cfg = {}
            devices = data.get('devices')
            if isinstance(devices, str):
                devices = [x.strip() for x in re.split(r'[,\n]+', devices) if x.strip()]
            if isinstance(devices, list):
                cfg['devices'] = []
                for d in devices:
                    d = str(d or '').strip()
                    if d and d not in cfg['devices']: cfg['devices'].append(d)
                cfg['device_ip'] = cfg['devices'][0] if cfg['devices'] else ''
            elif data.get('device_ip') is not None:
                cfg['device_ip'] = str(data.get('device_ip', '')).strip()
            if isinstance(data.get('banks'), dict):
                cfg['banks'] = {str(k).lower().strip(): bool(v) for k, v in data['banks'].items()}
            if 'interbank_targets' in data:
                cfg['interbank_targets'] = data.get('interbank_targets')
            if 'enabled' in data:
                cfg['enabled'] = bool(data['enabled'])
            wd_agent.update_checker_config(cfg)
            return jsonify({'success': True, 'config': dict(wd_agent.checker_config)})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/checker/status', methods=['GET'])
    def api_wd_checker_status():
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        return jsonify({'success': True, 'config': dict(wd_agent.checker_config),
                        'devices': wd_agent.get_checker_device_states(),
                        'queue': wd_agent.get_checker_queue_count()})

    @bp.route('/api/wd/checker/test', methods=['POST', 'OPTIONS'])
    def api_wd_checker_test():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            data = request.get_json(force=True, silent=True) or {}
            username = str(data.get('username', '')).strip()
            account = str(data.get('account_number', '')).strip()
            bank = str(data.get('bank', '')).strip()
            if not account or not bank:
                return jsonify({'success': False, 'error': 'account_number and bank are required'}), 400
            manual_id = wd_agent.submit_manual_check(
                username=username,
                account_number=account,
                bank=bank,
                bank_holder_name=str(data.get('bank_holder_name', '')).strip(),
                website=str(data.get('website', '')).strip(),
                amount=data.get('amount', 0))
            return jsonify({'success': True, 'manual_id': manual_id})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/wd/checker/test/<manual_id>', methods=['GET'])
    def api_wd_checker_test_result(manual_id):
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        res = wd_agent.get_manual_check_result(manual_id)
        if not res:
            return jsonify({'success': False, 'error': 'Unknown manual check id'}), 404
        return jsonify({'success': True, 'result': res})

    @bp.route('/api/wd/checker/screenshot/<path:filename>', methods=['GET'])
    def api_wd_checker_screenshot(filename):
        if ".." in filename or filename.startswith(("/", "\\")):
            return jsonify({'error': 'Invalid path'}), 400
        base = os.path.join(macan_srv._base_dir, 'banks', 'screenshots')
        path = os.path.normpath(os.path.join(base, filename))
        if not path.startswith(os.path.normpath(base)) or not os.path.isfile(path):
            return jsonify({'error': 'Screenshot not found'}), 404
        return flask_send_file(path)

    @bp.route('/api/wd/open-site', methods=['POST', 'OPTIONS'])
    def api_wd_open_site():
        if request.method == 'OPTIONS': return '', 204
        if not _agent_ok():
            return jsonify({'success': False, 'error': 'wd_agent.py is not available'}), 503
        try:
            site_id = macan_srv._get_site_id_from_url()
            ok = wd_agent.open_or_focus_site(site_id)
            return jsonify({'success': bool(ok), 'site_id': site_id, 'error': '' if ok else 'Open the agent first (Start) so Chrome is running'})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    # ═══════════════════════════════════════════════════════════════════════
    # SCREENSHOTS + SS SEARCH
    # ═══════════════════════════════════════════════════════════════════════
    def _iter_screenshots():
        roots = [
            (macan_srv._screenshots_dir, 'device', '/macan/api/screenshots/'),
            (os.path.join(macan_srv._base_dir, 'banks', 'screenshots'), 'checker', '/macan/api/wd/checker/screenshot/'),
        ]
        for base, source, url_prefix in roots:
            if not os.path.isdir(base):
                continue
            for root, _dirs, files in os.walk(base):
                for name in files:
                    if not name.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
                        continue
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, base).replace('\\', '/')
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    yield {'file': rel, 'name': name, 'source': source,
                           'url': url_prefix + rel, 'mtime': st.st_mtime,
                           'size': st.st_size}

    @bp.route('/api/screenshots/list', methods=['GET'])
    def api_screenshots_list():
        q = str(request.args.get('q', '')).strip().lower()
        items = [x for x in _iter_screenshots() if not q or q in x['file'].lower() or q in x['name'].lower()]
        items.sort(key=lambda x: x['mtime'], reverse=True)
        return jsonify({'success': True, 'screenshots': items[:500], 'count': len(items)})

    @bp.route('/api/screenshots/search', methods=['GET'])
    def api_screenshots_search():
        q = str(request.args.get('q', '')).strip().lower()
        if not q:
            return jsonify({'success': True, 'screenshots': [], 'count': 0})
        items = [x for x in _iter_screenshots() if q in x['file'].lower() or q in x['name'].lower()]
        items.sort(key=lambda x: x['mtime'], reverse=True)
        return jsonify({'success': True, 'screenshots': items[:200], 'count': len(items)})

    # ═══════════════════════════════════════════════════════════════════════
    # ADMIN (shared authorized_ips.json)
    # ═══════════════════════════════════════════════════════════════════════
    def _app_root():
        if getattr(sys, 'frozen', False):
            return os.path.dirname(sys.executable)
        return base_dir

    def _ips_path():
        return os.path.join(_app_root(), 'config', 'authorized_ips.json')

    def _load_ips():
        try:
            with open(_ips_path(), 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    # ═══════════════════════════════════════════════════════════════════════════
    # APP UPDATE ENDPOINTS (from markisa_server.py)
    # ═══════════════════════════════════════════════════════════════════════════
    def _get_updater():
        try:
            import updater as _u
            return _u
        except Exception:
            return None

    def _update_log(msg):
        try:
            macan_srv.log_message(msg, "info")
        except Exception:
            pass

    def _update_unavailable():
        return jsonify({'success': False, 'error': 'updater.py not found next to the app'}), 503

    @bp.route('/api/update/status', methods=['GET'])
    def api_update_app_status():
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            return jsonify({'success': True, 'status': u.get_status()})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/update/settings', methods=['POST', 'OPTIONS'])
    def api_update_settings():
        if request.method == 'OPTIONS': return '', 204
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            data = request.get_json(force=True, silent=True) or {}
            current = u.load_settings()
            for key in (
                'enabled', 'manifest_url', 'github_repo', 'branch', 'github_token',
                'check_on_start', 'check_interval_hours', 'auto_download',
                'auto_apply_code', 'auto_apply_full', 'channel',
            ):
                if key in data:
                    current[key] = data[key]
            u.save_settings(current)
            macan_srv.log_message("💾 Update settings saved", "success")
            return jsonify({'success': True, 'settings': u.public_settings()})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/update/check', methods=['POST', 'OPTIONS'])
    def api_update_check():
        if request.method == 'OPTIONS': return '', 204
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            result = u.check_for_update(log_fn=_update_log)
            return jsonify({'success': bool(result.get('success')), 'result': result})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/update/start', methods=['POST', 'OPTIONS'])
    def api_update_start():
        if request.method == 'OPTIONS': return '', 204
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            data = request.get_json(force=True, silent=True) or {}
            kind = str(data.get('kind') or 'auto').strip().lower()
            res = u.start_update_job(kind=kind, force=bool(data.get('force')), log_fn=_update_log)
            code = 202 if res.get('success') else (409 if res.get('busy') else 400)
            return jsonify(res), code
        except Exception as e:
            macan_srv.log_message(f"❌ Could not start update: {e}", "error")
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/update/progress', methods=['GET'])
    def api_update_progress():
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            job_id = (request.args.get('job_id') or request.args.get('id') or '').strip() or None
            job = u.get_update_job(job_id)
            if job_id and not job:
                return jsonify({'success': False, 'error': 'Update job not found'}), 404
            return jsonify({'success': True, 'job': job})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/restart', methods=['POST', 'OPTIONS'])
    def api_restart():
        if request.method == 'OPTIONS': return '', 204
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            res = u.restart_app()
            return jsonify(res), (200 if res.get('success') else 400)
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/update/apply', methods=['POST', 'OPTIONS'])
    def api_update_apply():
        if request.method == 'OPTIONS': return '', 204
        u = _get_updater()
        if u is None: return _update_unavailable()
        try:
            data = request.get_json(force=True, silent=True) or {}
            kind = (data.get('kind') or 'code').lower()
            check = u.check_for_update(log_fn=_update_log)
            if not check.get('success'):
                return jsonify({'success': False, 'error': check.get('error') or 'Update check failed'}), 400
            if not check.get('update_available') and kind == 'code' and not data.get('force'):
                return jsonify({'success': True, 'result': check, 'message': 'Already up to date'})
            if kind == 'full' and not check.get('full_available'):
                return jsonify({
                    'success': False,
                    'error': 'Full update package is not available for this release. Use Update Now for the code update.'
                }), 400
            info = u.download_update(kind, manifest=check.get('manifest'), log_fn=_update_log)
            if kind == 'full':
                u.apply_full_update(info['staging'], log_fn=_update_log)
                u.record_installed_version(check.get('manifest', {}), full_applied=True)
                threading.Timer(2.0, lambda: os._exit(0)).start()
                return jsonify({
                    'success': True, 'result': check,
                    'message': 'Restarting now to finish the full update…',
                })
            applied = u.apply_code_update(info['staging'], log_fn=_update_log)
            u.record_installed_version(check.get('manifest', {}))
            if not applied:
                warning = (' A full package is still required for this release.'
                           if check.get('full_required') else '')
                return jsonify({
                    'success': True, 'result': check, 'applied': [],
                    'already_current': True, 'restart_recommended': False,
                    'restarting': False,
                    'message': 'Code files were already current.' + warning,
                })
            reload_msgs = []
            return jsonify({
                'success': True,
                'result': check,
                'applied': applied,
                'reload_messages': reload_msgs,
                'restart_recommended': any(
                    name in ('wd_agent.py', 'updater.py', 'auth.py', 'remote_config.py')
                    for name in applied
                ),
                'message': 'Update installed. Restart the app if you updated wd_agent.py or updater.py.',
            })
        except Exception as e:
            macan_srv.log_message(f"❌ Update failed: {e}", "error")
            return jsonify({'success': False, 'error': str(e)}), 500

    @bp.route('/api/admin/authorized-ips', methods=['GET', 'POST', 'OPTIONS'])
    def api_admin_authorized_ips():
        if request.method == 'OPTIONS': return '', 204
        if request.method == 'GET':
            return jsonify({'success': True, 'ips': _load_ips(), 'current_ip': request.remote_addr or ''})
        try:
            data = request.get_json(force=True, silent=True) or {}
            raw = data.get('ips', [])
            if isinstance(raw, str):
                raw = [x.strip() for x in re.split(r'[,\n]+', raw) if x.strip()]
            ips = []
            for ip in raw or []:
                ip = str(ip).strip()
                if ip and ip not in ips:
                    ips.append(ip)
            tmp = _ips_path() + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(ips, f, indent=2)
            os.replace(tmp, _ips_path())
            macan_srv.log_message(f"Saved {len(ips)} authorized IPs", "success")
            return jsonify({'success': True, 'ips': ips})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    return bp
