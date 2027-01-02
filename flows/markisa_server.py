"""
markisa_server.py — MARKISAWIN AUTO WD engine as a Flask Blueprint.

Registered by Mpobot.py on the shared Flask app under the /markisa prefix:

    from markisa_server import create_markisa_blueprint, MarkisaWDServer
    markisa_srv = MarkisaWDServer(base_dir=base_dir)
    markisa_srv.startup()
    bp = create_markisa_blueprint(markisa_srv, base_dir)
    app.register_blueprint(bp, url_prefix='/markisa')

Uses the shared banks/ folder (same bank modules as the Mystic flow) and
keeps all of its mutable data inside markisa_data/.
"""
# ── stdlib ────────────────────────────────────────────────────────────────────
import csv
import datetime
import importlib
import importlib.util
import json
import os
import queue
import random
import re
import signal
import socket as _socket
import subprocess
import sys
import threading
import time
import atexit
import traceback
from collections import deque
from threading import Event, Lock, Semaphore
import glob
import heapq

try:
    from adbutils import AdbError, adb_path
except ImportError as exc:
    print(f"⚠️ adbutils not found; ADB commands may fail: {exc}", flush=True)
else:
    try:
        _adb_path = adb_path()
    except AdbError as exc:
        print(f"⚠️ ADB executable not found; install Android platform-tools: {exc}", flush=True)
    else:
        _adb_dir = os.path.dirname(_adb_path)
        os.environ["PATH"] = os.pathsep.join(
            path for path in (_adb_dir, os.environ.get("PATH", "")) if path
        )

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False
    print("⚠️ Pillow not found. Run: pip install Pillow", flush=True)

import shutil
import ipaddress

# Force UTF-8 console output so emoji log lines never crash the app on Windows.
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')


if getattr(sys, 'frozen', False):
    _exe_dir = os.path.dirname(sys.executable)
    if _exe_dir not in sys.path:
        sys.path.append(_exe_dir)

# When run from source this file lives in <project>/flows/, so the project root
# (which owns banks/, config/, data/, ...) is the parent folder.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from core.device_manager import check_device_lock, mark_device_locked, release_device_lock
from core.name_matcher import (
    fuzzy_match, is_masked_name, match_masked_to_real, masked_word_matches_real,
    name_matches, bni_ewallet_name_matches, classify_name_check,
)
try:
    from core.agent_log import start_agent_log_tailer
except Exception:
    start_agent_log_tailer = None

# ── third-party (optional) ────────────────────────────────────────────────────
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    
    SELENIUM_AVAILABLE = True
except ImportError:
    SELENIUM_AVAILABLE = False
    print("⚠️ selenium not found. Run: pip install selenium", flush=True)

try:
    import pandas as pd
    PANDAS_AVAILABLE = True
except ImportError:
    PANDAS_AVAILABLE = False
    print("⚠️ pandas not found. Run: pip install pandas", flush=True)

try:
    from flask import Blueprint, Flask, jsonify, request, send_file as flask_send_file
    
    from flask_caching import Cache
    from flask_compress import Compress

    cache = Cache(config={'CACHE_TYPE': 'SimpleCache', 'CACHE_DEFAULT_TIMEOUT': 10})
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False
    print("⚠️ Flask not found. Run: pip install flask", flush=True)

# ══════════════════════════════════════════════════════════════════════════════
# WD AGENT INTEGRATION (Playwright-based WD Bot)
# ══════════════════════════════════════════════════════════════════════════════
WD_AGENT_AVAILABLE = False
wd_agent = None

def _load_wd_agent_module():
    """Loads wd_agent.py from disk at runtime instead of import — so it stays
    editable next to the exe after compiling, same pattern as BankModuleLoader."""
    global wd_agent, WD_AGENT_AVAILABLE
    wd_agent_path = os.path.join(_get_base_path(), "wd_agent.py")
    if not os.path.exists(wd_agent_path):
        print(f"⚠️ wd_agent.py not found at {wd_agent_path}", flush=True)
        return
    try:
        spec = importlib.util.spec_from_file_location("wd_agent", wd_agent_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["wd_agent"] = module  # so its own `import wd_agent` references (if any) resolve
        spec.loader.exec_module(module)
        wd_agent = module
        wd_agent.init_agent_state()  # Initialize config, load saved settings
        WD_AGENT_AVAILABLE = True
        print("✅ WD Agent (wd_agent.py) loaded successfully from disk", flush=True)
    except Exception as e:
        print(f"⚠️ WD Agent failed to load: {e}", flush=True)

# ══════════════════════════════════════════════════════════════════════════════
# PYINSTALLER FREEZE HELPERS
# ══════════════════════════════════════════════════════════════════════════════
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

# ✅ MARKISA DATA DIR — isolated config/logs/CSV/screenshots maps so the
# Markisa flow never touches the Mystic flow's files. The banks/ folder,
# device-lock file, and phone_ips.json device configuration stay SHARED on
# purpose (same phones, same bank code, one Devices tab).
MARKISA_DATA_DIR = os.path.join(_get_base_path(), 'data', 'markisa_data')
os.makedirs(MARKISA_DATA_DIR, exist_ok=True)
SHARED_DEVICE_CONFIG = _shared_config_path('phone_ips.json')

# The WD Agent (Teams/screenshot checker) is loaded and started once by
# Mpobot at app startup. Markisa only reuses it for shared device-lock
# coordination; its links, settings and Chrome session stay separate and
# the /api/wd/* proxy is disabled for this flow.
wd_agent = None
WD_AGENT_AVAILABLE = False

def _bind_wd_agent():
    """Bind to the WD agent module already loaded by Mpobot.

    Loading wd_agent.py a second time would overwrite sys.modules['wd_agent']
    and start a competing Teams/Chrome bot, so we only fall back to the disk
    loader when this module is imported outside the main app.
    """
    global wd_agent, WD_AGENT_AVAILABLE
    existing = sys.modules.get("wd_agent")
    if existing is not None and hasattr(existing, "get_bot_stats"):
        wd_agent = existing
        WD_AGENT_AVAILABLE = True
        print("✅ Markisa: reusing shared WD Agent (wd_agent.py)", flush=True)
        return
    _load_wd_agent_module()

_bind_wd_agent()



# ══════════════════════════════════════════════════════════════════════════════
# SIMPLE BANK METHOD CONFIG (Manual vs MPay)
# ══════════════════════════════════════════════════════════════════════════════
BANK_METHODS_FILE = os.path.join(_get_base_path(), 'bank_methods.txt')

def load_bank_methods() -> dict:
    """
    Load bank methods from simple text file.
    Returns dict like: {'bca': 'mpay', 'mandiri': 'manual', ...}
    """
    bank_methods = {}
    
    if not os.path.exists(BANK_METHODS_FILE):
        # Create default file
        create_default_bank_methods()
        return load_bank_methods()
    
    current_category = None
    
    try:
        with open(BANK_METHODS_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                
                # Skip empty lines and comments
                if not line or line.startswith('#'):
                    continue
                
                # Check for category headers
                if line.startswith('[') and line.endswith(']'):
                    current_category = line[1:-1].strip().lower()
                    continue
                
                # Add bank to current category
                if current_category and line:
                    bank_name = line.lower().strip()
                    bank_methods[bank_name] = current_category
                    
        print(f"✅ Loaded {len(bank_methods)} bank methods from {BANK_METHODS_FILE}", flush=True)
        return bank_methods
        
    except Exception as e:
        print(f"❌ Failed to load bank methods: {e}", flush=True)
        return {}

def create_default_bank_methods():
    """Create default bank_methods.txt file"""
    default_content = """# ============================================
# BANK PAYMENT METHODS CONFIGURATION
# ============================================
# Just add bank names under the appropriate category
# Lines starting with # are comments
# ============================================

[mpay]
bca
bni
bri
mandiri
cimb
dana
ovo
gopay
shopeepay

[manual]
# Add banks that need manual processing here
# Example:
# seabank
# jago
"""
    
    try:
        with open(BANK_METHODS_FILE, 'w', encoding='utf-8') as f:
            f.write(default_content)
        print(f"📝 Created default bank config: {BANK_METHODS_FILE}", flush=True)
    except Exception as e:
        print(f"❌ Failed to create bank config: {e}", flush=True)

def save_bank_methods(bank_methods: dict):
    """Save bank methods back to text file"""
    # Group banks by method
    methods = {'mpay': [], 'manual': []}
    for bank, method in bank_methods.items():
        method = method.lower()
        if method in methods:
            methods[method].append(bank)
    
    try:
        with open(BANK_METHODS_FILE, 'w', encoding='utf-8') as f:
            f.write("# ============================================\n")
            f.write("# BANK PAYMENT METHODS CONFIGURATION\n")
            f.write("# ============================================\n")
            f.write("# Just add bank names under the appropriate category\n")
            f.write("# Lines starting with # are comments\n")
            f.write("# ============================================\n\n")
            
            for method in ['mpay', 'manual']:
                f.write(f"[{method}]\n")
                for bank in sorted(methods[method]):
                    f.write(f"{bank}\n")
                f.write("\n")
                
        print(f"💾 Saved {len(bank_methods)} bank methods", flush=True)
    except Exception as e:
        print(f"❌ Failed to save bank methods: {e}", flush=True)

def is_bank_mpay(bank_name: str) -> bool:
    """Check if bank uses MPay (automated)"""
    bank_methods = load_bank_methods()
    return bank_methods.get(bank_name.lower(), 'manual') == 'mpay'

def get_bank_method(bank_name: str) -> str:
    """Get bank method: 'mpay' or 'manual'"""
    bank_methods = load_bank_methods()
    return bank_methods.get(bank_name.lower(), 'manual')

# Load at startup
bank_method_map = load_bank_methods()

# ══════════════════════════════════════════════════════════════════════════════
# BANK NAME FIND-AND-REPLACE (aliases) — replaces the old silent "bni" fallback
# ══════════════════════════════════════════════════════════════════════════════
BANK_ALIASES_FILE = os.path.join(_get_base_path(), 'bank_aliases.txt')

def load_bank_aliases() -> dict:
    aliases = {}
    if not os.path.exists(BANK_ALIASES_FILE):
        create_default_bank_aliases()
        return load_bank_aliases()
    try:
        with open(BANK_ALIASES_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                find_text, replace_code = line.split('=', 1)
                find_text = find_text.strip().lower()
                replace_code = replace_code.strip().lower()
                if find_text and replace_code:
                    aliases[find_text] = replace_code
        print(f"✅ Loaded {len(aliases)} bank aliases from {BANK_ALIASES_FILE}", flush=True)
        return aliases
    except Exception as e:
        print(f"❌ Failed to load bank aliases: {e}", flush=True)
        return {}

def create_default_bank_aliases():
    default_content = """# ============================================
# BANK NAME FIND-AND-REPLACE MAP
# ============================================
# format: find_text = replace_code
# ORDER MATTERS — first match wins top to bottom,
# put more specific names ABOVE shorter ones
# (e.g. "bcadigi" must come before "bca").
# ============================================

bcadigi = digital
danamon = danamon
bca = bca
bni = bni
bri = bri
mandiri = mandiri
cimb = cimb
permata = permata
maybank = maybank
panin = panin
ocbc = ocbc
bsi = bsi
seabank = seabank
sumut = sumut
btn = btn
btpn = btpn
jago = jago
allo = allo
superbank = spb
spb = superbank
line = keb hana
bnc = NEO
nobu = nobu
jenius = SMBC
uob = uob
kaltimtara = kaltimtara
dana = dana
ovo = ovo
gopay = gopay
linkaja = linkaja
shopeepay = shopeepay
sakuku = sakuku
"""
    try:
        with open(BANK_ALIASES_FILE, 'w', encoding='utf-8') as f:
            f.write(default_content)
        print(f"📝 Created default bank alias map: {BANK_ALIASES_FILE}", flush=True)
    except Exception as e:
        print(f"❌ Failed to create bank alias file: {e}", flush=True)

def save_bank_aliases(aliases: dict):
    try:
        with open(BANK_ALIASES_FILE, 'w', encoding='utf-8') as f:
            f.write("# ============================================\n")
            f.write("# BANK NAME FIND-AND-REPLACE MAP\n")
            f.write("# format: find_text = replace_code — order matters\n")
            f.write("# ============================================\n\n")
            for find_text, replace_code in aliases.items():
                f.write(f"{find_text} = {replace_code}\n")
        print(f"💾 Saved {len(aliases)} bank aliases", flush=True)
    except Exception as e:
        print(f"❌ Failed to save bank aliases: {e}", flush=True)

bank_alias_map = load_bank_aliases()

# ── DEVICE LOCK COORDINATION (Shared with wd_agent.py) ────────────────────────
DEVICE_LOCK_FILE = _shared_config_path('device_locks.json')

def _atomic_write_json(filepath, data):
    """Same pattern as wd_agent.py's atomic_json_write — temp file + os.replace,
    so a concurrent reader never sees a half-written file."""
    import tempfile
    dir_name = os.path.dirname(os.path.abspath(filepath)) or "."
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=dir_name, delete=False, encoding="utf-8", suffix=".tmp"
        ) as f:
            json.dump(data, f, indent=2)
            temp_path = f.name
        os.replace(temp_path, filepath)
        temp_path = None
    finally:
        if temp_path and os.path.exists(temp_path):
            try: os.remove(temp_path)
            except Exception: pass

# ══════════════════════════════════════════════════════════════════════════════
# CHECKER CONFIG (For WD Agent Local Screenshot Capture)
# ══════════════════════════════════════════════════════════════════════════════
CHECKER_CONFIG_FILE = _shared_config_path('checker_config.json')
checker_config = {
    "device_ip": "",
    "banks": {"bca": False, "bni": False},
    "interbank_targets": ["dana"],
    "enabled": False
}

# ══════════════════════════════════════════════════════════════════════════════
# AUTHORIZED IPS CONFIG (For Remote Write Access)
# ══════════════════════════════════════════════════════════════════════════════
AUTHORIZED_IPS_FILE = _shared_config_path('authorized_ips.json')
authorized_ips = []

# ── SHARED UI STATE (so every browser sees the same order / cleared view) ──
UI_STATE_FILE = os.path.join(MARKISA_DATA_DIR, 'ui_state.json')
_ui_state_lock = threading.Lock()

def load_ui_state():
    try:
        if os.path.exists(UI_STATE_FILE):
            with open(UI_STATE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        print(f"⚠️ Failed to load UI state: {e}", flush=True)
    return {}

def save_ui_state(state):
    try:
        _atomic_write_json(UI_STATE_FILE, state)
    except Exception as e:
        print(f"⚠️ Failed to save UI state: {e}", flush=True)

def load_authorized_ips():
    global authorized_ips
    if os.path.exists(AUTHORIZED_IPS_FILE):
        try:
            with open(AUTHORIZED_IPS_FILE, 'r') as f:
                authorized_ips = json.load(f)
        except Exception as e:
            print(f"⚠️ Failed to load authorized IPs: {e}", flush=True)
            authorized_ips = []
    else:
        authorized_ips = []

def save_authorized_ips(ips):
    global authorized_ips
    authorized_ips = ips
    try:
        with open(AUTHORIZED_IPS_FILE, 'w') as f:
            json.dump(ips, f, indent=2)
        print(f"💾 Saved {len(ips)} authorized IPs", flush=True)
    except Exception as e:
        print(f"❌ Failed to save authorized IPs: {e}", flush=True)


def load_checker_config():
    global checker_config
    if os.path.exists(CHECKER_CONFIG_FILE):
        try:
            with open(CHECKER_CONFIG_FILE, 'r') as f:
                checker_config.update(json.load(f))
            # ✅ Match wd_agent's own auto-fix so both copies agree on
            # "enabled" even if the on-disk file is stale/hand-edited.
            if checker_config.get("device_ip") and not checker_config.get("enabled"):
                checker_config["enabled"] = True
        except Exception as e:
            print(f"⚠️ Failed to load checker config: {e}", flush=True)


def save_checker_config():
    try:
        with open(CHECKER_CONFIG_FILE, 'w') as f:
            json.dump(checker_config, f, indent=2)
    except Exception as e:
        print(f"❌ Failed to save checker config: {e}", flush=True)

# ══════════════════════════════════════════════════════════════════════════════
# BANK MODULE LOADER (hot-reload, freeze-safe)
# ══════════════════════════════════════════════════════════════════════════════
class BankModuleLoader:
    def __init__(self):
        self.banks_dir = os.path.join(_get_base_path(), 'banks')
        self._lock = threading.Lock()
        self._log(f"📂 BankModuleLoader: banks dir = {self.banks_dir}")
        if not os.path.isdir(self.banks_dir):
            self._log(f"⚠️ WARNING: banks/ folder NOT FOUND at: {self.banks_dir}")

    def _log(self, msg: str) -> None:
        print(f"[BankLoader] {msg}", flush=True)

    def _load_fresh(self, class_name: str, filepath: str):
        module_name = f"_bank_{class_name}"
        spec = importlib.util.spec_from_file_location(module_name, filepath)
        if spec is None:
            raise ImportError(f"Cannot create spec for {filepath}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        module._file_mtime = os.path.getmtime(filepath)
        return module

    def get_bank_class(self, class_name: str):
        filepath = os.path.join(self.banks_dir, f"{class_name}.py")
        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Bank module not found: {filepath}")
        module_name = f"_bank_{class_name}"
        with self._lock:
            current_mtime = os.path.getmtime(filepath)
            existing = sys.modules.get(module_name)
            if existing is not None:
                cached_mtime = getattr(existing, '_file_mtime', 0)
                if cached_mtime == current_mtime:
                    return getattr(existing, class_name)
                self._log(f"🔄 Hot-reloading {class_name}")
                sys.modules.pop(module_name, None)
                try:
                    module = self._load_fresh(class_name, filepath)
                    self._log(f"✅ Hot-reload OK: {class_name}")
                    return getattr(module, class_name)

                except Exception as e:
                    self._log(f"❌ Hot-reload FAILED for {class_name}: {e}")
                    raise
            self._log(f"📦 Loading {class_name} from {filepath}")
            module = self._load_fresh(class_name, filepath)
            self._log(f"✅ Loaded {class_name}")
            return getattr(module, class_name)

    def get_banks_dir(self) -> str:
        return self.banks_dir

    def list_available_banks(self) -> list:
        if not os.path.isdir(self.banks_dir):
            return []
        return [f[:-3] for f in os.listdir(self.banks_dir) if f.endswith('.py') and f not in ('__init__.py', 'checker.py')]

    def force_reload_all(self) -> None:
        with self._lock:
            to_remove = [k for k in sys.modules if k.startswith('_bank_')]
            for key in to_remove:
                del sys.modules[key]
            self._log("♻️ All bank modules cleared — will reload on next use")

bank_loader = BankModuleLoader()

# ── Web-panel name verification bridge ──
_verify_lock = threading.Lock()
pending_verifications = {}   # ticket -> dict

# ══════════════════════════════════════════════════════════════════════════════
# ── Name matching / classification lives in core.name_matcher (imported above) ──

# History of every name check (VALID / NO MATCH / SS ERROR) for the web panel
name_check_log = deque(maxlen=500)
_name_check_lock = threading.Lock()

def _record_name_check(ticket, expected, extracted, transfer_type, verdict, decision=""):
    with _name_check_lock:
        name_check_log.append({
            'time': datetime.datetime.now().isoformat(timespec='seconds'),
            'ticket': str(ticket), 'expected': expected, 'extracted': extracted,
            'transfer_type': transfer_type, 'verdict': verdict, 'decision': decision})

def request_web_verification(task, expected, extracted, transfer_type, timeout=300):
    verdict = classify_name_check(expected, extracted, transfer_type, getattr(task, 'bank_name', ''))
    if verdict == "VALID":
        # Auto-proceed like wd_agent: names match, nobody needs to look at it.
        _record_name_check(task.ticket_number, expected, extracted, transfer_type, verdict, "auto-proceed")
        print(f"[{task.ticket_number}] ✅ Name VALID: '{extracted}' ~ '{expected}' — auto-proceed", flush=True)
        return True
    print(f"[{task.ticket_number}] ⏸️ Name {verdict}: '{extracted}' vs '{expected}' — waiting for operator", flush=True)
    ev = threading.Event()
    entry = {'ticket': task.ticket_number, 'expected': expected, 'extracted': extracted,
             'transfer_type': transfer_type, 'verdict': verdict,
             'event': ev, 'result': False}
    with _verify_lock:
        pending_verifications[task.ticket_number] = entry
    print(f"[{task.ticket_number}] ⚠️ Waiting for name verification in web panel", flush=True)
    deadline = time.time() + timeout
    while time.time() < deadline and task.is_running:
        if ev.wait(1.0):
            break
    with _verify_lock:
        pending_verifications.pop(task.ticket_number, None)
    decided = bool(entry['result']) if ev.is_set() else False
    _record_name_check(task.ticket_number, expected, extracted, transfer_type, verdict,
                       "operator: proceed" if decided else ("operator: cancel" if ev.is_set() else "timeout/stopped"))
    return decided

# ══════════════════════════════════════════════════════════════════════════════
# GLOBALS
# ══════════════════════════════════════════════════════════════════════════════
processing_queue   = queue.PriorityQueue()
_priority_counter  = 0
_priority_lock     = threading.Lock()
processing_lock    = threading.Lock()
data_lock          = threading.RLock()
_processed_tickets_file_lock = threading.Lock()
active_processes   = {}
active_popups      = {}
processing_tickets = set()
removed_tickets    = set()
queue_pause_event  = Event()
queue_pause_event.set()
queue_paused       = False
WEB_PORT  = 9999
APP_NAME  = "MARKISAWIN AUTO WD"

# ══════════════════════════════════════════════════════════════════════════════
# TARGET SITE CONFIG — MARKISAWIN  (edit here, nowhere else)
# ══════════════════════════════════════════════════════════════════════════════
SITE_NAME           = "MARKISAWIN"
WITHDRAW_LIST_URL   = "https://longanwin.bo.m5web.vip/ID/withdrawalhistory"
WITHDRAW_LIST_MATCH = "longanwin.bo.m5web.vip/ID/withdrawalhistory"   # used to find the right Chrome tab

# The history table (a Yajra DataTable). The first selector is preferred, the second is a fallback.
WITHDRAW_TABLE_CSS          = 'table.yajra-datatable[data-class="WithdrawalHistoryList"]'
WITHDRAW_TABLE_FALLBACK_CSS = "table.yajra-datatable"

# 0-based column positions of the table (matches the data-cols attribute on the site)
WITHDRAW_COLS = {
    "no": 0, "ticket": 1, "ref": 2, "member": 3, "ip": 4, "currency": 5,
    "amount": 6, "from_bank": 7, "to_bank": 8, "channel": 9, "other": 10,
    "group": 11, "remark": 12, "total": 13, "created": 14, "referrer": 15,
    "action_by": 16, "updated": 17, "status": 18, "action": 19,
} 

# Which rows the bot is allowed to pick up (all compared lower-case).
#   status  : text of the Status badge       -> {"approved"}
#   channel : text of the Channel column     -> {"bank transfer"}  (MPay rows are handled by the site itself)
#   remark  : optional text that Remark must contain ("" = ignore remark)
# Leave a set empty (set()) to accept anything for that column.
PROCESS_STATUSES = {"success"}
PROCESS_CHANNELS = set()            # any channel (was {"bank transfer"})
PROCESS_REMARK   = "MANUAL BOT"     # Remark column must contain this (case-insensitive)

# ── MARKISA scrape table config (editable in Markisa Settings, saved in markisa_config.json) ──
# Column numbers are 1-based (left to right) in the Yajra withdrawal-history table.
MARKISA_TABLE_DEFAULTS = {
    "table_css": WITHDRAW_TABLE_CSS,
    "table_fallback_css": WITHDRAW_TABLE_FALLBACK_CSS,
    "min_cells": 19,
    "no": 1,
    "ticket": 2,
    "member": 4,
    "currency": 6,
    "amount": 7,
    "to_bank": 9,
    "channel": 10,
    "group": 12,
    "remark": 13,
    "created": 15,
    "action_by": 17,
    "updated": 18,
    "status": 19,
}
MARKISA_TABLE_COLUMN_KEYS = ("no", "ticket", "member", "currency", "amount", "to_bank",
                             "channel", "group", "remark", "created", "action_by",
                             "updated", "status")


def _clean_markisa_table(raw):
    cfg = dict(MARKISA_TABLE_DEFAULTS)
    if not isinstance(raw, dict):
        return cfg
    for key in ("table_css", "table_fallback_css"):
        val = str(raw.get(key, "") or "").strip()
        if 0 < len(val) <= 200 and not re.search(r"[\r\n;{}]", val):
            cfg[key] = val
    if "min_cells" in raw:
        try:
            n = int(raw.get("min_cells"))
            if 0 <= n <= 80:
                cfg["min_cells"] = n
        except (TypeError, ValueError):
            pass
    for key in MARKISA_TABLE_COLUMN_KEYS:
        try:
            n = int(raw.get(key))
            if 1 <= n <= 80:
                cfg[key] = n
        except (TypeError, ValueError):
            pass
    return cfg

# Each cycle the bot clicks the sidebar link  Withdrawal > Withdrawal History  (a real page
# reload), waits until the DataTable has finished loading, then scrapes it.
NAV_HISTORY_LINK_CSS    = 'a.nav-link[href$="/ID/withdrawalhistory"]'
NAV_WITHDRAW_MENU_XPATH = "//a[@href='#'][.//p[starts-with(normalize-space(.),'Withdrawal')]]"   # parent menu, opened if collapsed

_log_buffer: deque = deque(maxlen=5000)   # was 500 — web panel /api/log can show much further back now
_log_lock          = threading.Lock()
_log_seq           = 0

_LOG_DIR = os.path.join(MARKISA_DATA_DIR, "logs")
os.makedirs(_LOG_DIR, exist_ok=True)

_LOG_FILE_PATH       = os.path.join(MARKISA_DATA_DIR, "markisa.log")
_LOG_FILE_MAX_BYTES  = 5 * 1024 * 1024   # 5MB per file before archiving
_LOG_ARCHIVE_KEEP    = 30                # how many old archives to keep (None/0 = keep forever)
_log_rotate_lock     = threading.Lock()

def _archive_full_log() -> None:
    """
    Called when mpobot.log crosses the size limit.
    Moves the CURRENT full log into logs/mpobot_YYYYMMDD_HHMMSS.log
    (never overwritten — each fill-up gets its own timestamped file)
    and starts a brand new empty mpobot.log.
    Old archives beyond _LOG_ARCHIVE_KEEP are pruned (oldest first),
    unless _LOG_ARCHIVE_KEEP is falsy, in which case nothing is ever deleted.
    """
    with _log_rotate_lock:
        try:
            if not os.path.exists(_LOG_FILE_PATH):
                return
            if os.path.getsize(_LOG_FILE_PATH) <= _LOG_FILE_MAX_BYTES:
                return  # someone else already rotated it while we waited on the lock

            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            archive_path = os.path.join(_LOG_DIR, f"mpobot_{ts}.log")
            # guard against a same-second collision
            suffix = 1
            while os.path.exists(archive_path):
                archive_path = os.path.join(_LOG_DIR, f"mpobot_{ts}_{suffix}.log")
                suffix += 1

            os.rename(_LOG_FILE_PATH, archive_path)
            print(f"📦 Log full — archived to {archive_path}, starting fresh mpobot.log", flush=True)

            if _LOG_ARCHIVE_KEEP:
                try:
                    archives = sorted(
                        glob.glob(os.path.join(_LOG_DIR, "mpobot_*.log")),
                        key=os.path.getmtime,
                    )
                    excess = len(archives) - _LOG_ARCHIVE_KEEP
                    for old_file in archives[:max(0, excess)]:
                        try:
                            os.remove(old_file)
                            print(f"🗑 Pruned old log archive: {old_file}", flush=True)
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception as e:
            print(f"⚠️ Log archive/rotate failed: {e}", flush=True)

def _write_log_to_file(line: str) -> None:
    try:
        if os.path.exists(_LOG_FILE_PATH) and os.path.getsize(_LOG_FILE_PATH) > _LOG_FILE_MAX_BYTES:
            _archive_full_log()
        with open(_LOG_FILE_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass  # never let logging itself crash the bot

def _add_log(msg: str, level: str = "info") -> None:
    global _log_seq
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    with _log_lock:
        _log_seq += 1
        _log_buffer.append({"id": _log_seq, "time": ts, "msg": msg, "level": level})
    icons = {"success": "✅", "error": "❌", "warning": "⚠️", "info": "ℹ️"}
    line = f"[{ts}] {icons.get(level, '•')} {msg}"
    print(line, flush=True)
    _write_log_to_file(f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {level.upper():8} | {msg}")

# Show Agent activity (wd_agent.log) in the MARKISA Activity Log.
try:
    if start_agent_log_tailer:
        start_agent_log_tailer(_add_log, name="markisa")
except Exception:
    pass

available_devices = {
    f'Device{i}': {
        'ip': None,
        'banks': {
            'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False},
            'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False},
            'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'password': 'Bb789789'},
            'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False},
            'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False},
        }
    }
    for i in range(1, 7)
}
bank_locks      = {f'Device{i}': {b: threading.Lock() for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']} for i in range(1, 7)}
bank_semaphores = {f'Device{i}': threading.Semaphore(1) for i in range(1, 7)}

# ══════════════════════════════════════════════════════════════════════════════
# FAKE WINDOW (duck-typing shim)
# ══════════════════════════════════════════════════════════════════════════════
class _HeadlessWindow:
    def winfo_exists(self): return True
    def winfo_x(self): return 0
    def winfo_y(self): return 0
    def winfo_width(self): return 800
    def winfo_height(self): return 600
    def after(self, ms, fn=None):
        if fn: threading.Timer(ms / 1000, fn).start()
    def update(self): pass
    def lift(self): pass
    def attributes(self, *a, **kw): return False
    def iconify(self): pass
    def destroy(self): pass
    def protocol(self, *a, **kw): pass
    def bind(self, *a, **kw): pass
    def configure(self, **kw): pass
    def geometry(self, *a): pass
    def transient(self, *a): pass
    def resizable(self, *a): pass
    def update_idletasks(self): pass

# ══════════════════════════════════════════════════════════════════════════════
# BANK AUTOMATION TASK
# ══════════════════════════════════════════════════════════════════════════════
class BankAutomationTask:
    def __init__(self, parent, bank_name, ticket_number, account_number, amount,
                 player_name, is_ewallet=False, is_interbank=False,
                 target_bank=None, password=None):
        self.parent = parent
        self.bank_name = bank_name
        self.ticket_number = ticket_number
        self.account_number = account_number
        self.amount = amount
        self.player_name = player_name
        self.is_ewallet = is_ewallet
        self.is_interbank = is_interbank
        self.target_bank = target_bank
        self.password = password
        self.is_running = True
        self.stopped_by_user = False
        self.processing_completed = False
        self.cleanup_done = False
        self.auto_close_enabled = True
        self.auto_close_delay = 1
        self.auto_close_delay_failure = 2
        self.adb_manager = None
        self.status_log: list = []
        self.popup = _HeadlessWindow()

    def log_message(self, msg, level="info"): self.update_status(msg, level)
    def set_adb_manager(self, adb_manager): self.adb_manager = adb_manager
    
    def run_adb(self, args, wait=2):
        if self.adb_manager: return self.adb_manager.run_adb(args, wait)
        self.update_status(f"❌ ADB Manager not set for: {args}", "error")
        return None

    def on_popup_close(self): self.stop_automation()
    def on_focus_in(self, e=None): pass
    def on_focus_out(self, e=None): pass
    def toggle_always_on_top(self): pass
    def minimize_popup(self): pass

    def update_status(self, message, status_type="info"):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        entry = {"time": ts, "msg": message, "type": status_type}
        self.status_log.append(entry)
        _add_log(f"[{self.ticket_number}] [{self.bank_name}] {message}", status_type)

    def request_name_verification(self, expected, extracted, transfer_type):
        return request_web_verification(self, expected, extracted, transfer_type)

    def ask_verification(self, message):
        self.update_status(f"⚠️ Auto-confirm: {message}", "warning")
        return True

    def ask_password_confirmation(self):
        self.update_status("🔐 Auto-confirm password", "warning")
        return True

    def stop_automation(self):
        if self.cleanup_done: return
        self.cleanup_done = True
        self.stopped_by_user = True
        self.is_running = False
        try:
            if hasattr(self.parent, 'remove_ticket_from_processing'):
                self.parent.remove_ticket_from_processing(self.ticket_number)
        except Exception: pass
        processing_tickets.discard(self.ticket_number)
        removed_tickets.add(self.ticket_number)
        active_popups.pop(self.ticket_number, None)
        self.update_status("🛑 Task stopped", "warning")

    def close_popup(self): self.stop_automation()

    def complete_automation(self):
        self.processing_completed = True
        self.update_status("✅ Automation completed!", "success")
        processing_tickets.discard(self.ticket_number)

    def failed_automation(self, error_message):
        self.processing_completed = True
        self.update_status(f"❌ Failed: {error_message}", "error")
        processing_tickets.discard(self.ticket_number)

    def auto_close_popup(self):
        if not self.cleanup_done:
            self.cleanup_done = True
            self.is_running = False
            active_popups.pop(self.ticket_number, None)

# ══════════════════════════════════════════════════════════════════════════════
# ADB MANAGER
# ══════════════════════════════════════════════════════════════════════════════
class ADBManager:
    def __init__(self, server, device_ip=None):
        self.server = server
        self.device_ip = device_ip
        self.is_running = True

    def run_adb(self, args, wait=2):
        try:
            full_args = (["adb", "-s", self.device_ip] if self.device_ip else ["adb"]) + args
            self.log_message(f"🔧 ADB: {' '.join(full_args)}", "info")
            si, cf = None, 0
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(full_args, capture_output=True, text=True, timeout=wait + 5, startupinfo=si, creationflags=cf)
            if result.returncode != 0:
                self.log_message(f"❌ ADB Error: {result.stderr}", "error")
            else:
                self.log_message(f"✅ ADB OK: {result.stdout[:80]}", "success")
            time.sleep(wait)
            return result
        except subprocess.TimeoutExpired:
            self.log_message("❌ ADB Timeout", "error")
            return None
        except Exception as e:
            self.log_message(f"❌ ADB Error: {e}", "error")
            return None

    def log_message(self, message, msg_type="info"):
        self.server.log_message(message, msg_type)

# ══════════════════════════════════════════════════════════════════════════════
# DEVICE PROCESSOR
# ══════════════════════════════════════════════════════════════════════════════
class DeviceProcessor:
    def __init__(self, server, device_name):
        self.server = server
        self.main_app = server
        self.device_name = device_name
        self.is_running = True
        self.current_transaction = None

    def process_queue_for_device(self):
        global queue_paused, queue_pause_event, _priority_counter
        while self.is_running and not self.server.stop_queue_processing:
            ticket_number = None
            transaction_data = None
            try:
                if queue_paused:
                    queue_pause_event.wait(timeout=1.0)
                    continue
                if not self.is_running or self.server.stop_queue_processing: break
                if not self._any_device_available():
                    time.sleep(0.5)
                    continue
                
                try:
                    priority, _, transaction_data = processing_queue.get_nowait()
                except queue.Empty:
                    time.sleep(0.5)
                    continue
                
                ticket_number = transaction_data.get('ticket_number')
                if ticket_number in removed_tickets or ticket_number in processing_tickets:
                    # Fast-path only — NOT authoritative. The real check happens
                    # under processing_lock below.
                    processing_queue.task_done()
                    continue
                
                with processing_lock:
                    if ticket_number in self.server.processed_tickets:
                        processing_queue.task_done()
                        continue
                    # ✅ CRITICAL FIX: re-check processing_tickets INSIDE the lock,
                    # right before claiming it. Without this, two DeviceProcessor
                    # threads that both dequeue a (duplicate) entry for the same
                    # ticket at nearly the same instant can both pass the unlocked
                    # check above, both reach here, and both proceed to run the
                    # actual bank automation for the same withdrawal — a real
                    # double-send. Checking membership and claiming it must be one
                    # atomic step under the same lock, not two separate checks.
                    if ticket_number in processing_tickets:
                        # Another device processor already claimed this ticket.
                        processing_queue.task_done()
                        continue
                    processing_tickets.add(ticket_number)
                    self.current_transaction = transaction_data
                    # ✅ Mark as PROCESSING immediately when a device grabs it
                    self.server.update_ticket_status(ticket_number, 'processing')
                    # (start time intentionally NOT recorded: Time = FINISH time only)
                    requeued = False
                
                try:
                    device_info = self.server.find_available_device_for_transaction(transaction_data)
                    if device_info:
                        dname = device_info['device_name']
                        bank_class_name = device_info['bank_class_name']
                        bank_ip = device_info['ip']
                        password = device_info.get('password')
                        pin = device_info.get('pin')
                        bank_type = device_info.get('bank_type')
                        bank_lock = bank_locks[dname][bank_type]

                        # ✅ 1. WAIT FOR WD AGENT TO RELEASE THE DEVICE (JSON LOCK)
                        wait_count = 0
                        while not check_device_lock(bank_ip):
                            time.sleep(1)
                            wait_count += 1
                            if wait_count > 120:  # Wait up to 2 minutes
                                self.server.log_message(f"⏱️ Timeout waiting for WD Agent on {bank_ip}", "warning")
                                processing_tickets.discard(ticket_number)
                                requeued = True
                                break
                            if ticket_number in removed_tickets or self.server.stop_queue_processing:
                                requeued = True
                                break

                        if not requeued:
                            # ✅ 2. MARK DEVICE AS BUSY FOR SERVER
                            mark_device_locked(bank_ip, "server_transaction")
                            # ✅ HEARTBEAT: refresh the lock every 10s for the entire
                            # duration of the withdraw automation. Without this, a
                            # transaction that takes longer than the checker's
                            # staleness threshold (interbank/e-wallet flows with
                            # multiple popups easily exceed 60s) would look "stale"
                            # to the checker and get force-released mid-transaction —
                            # letting the checker grab the same device Mpobot is
                            # still actively using.
                            #
                            # ✅ HARD CEILING: if the automation genuinely hangs (a
                            # popup that never appears, a frozen page, an ADB call
                            # that never returns), this thread would otherwise keep
                            # refreshing the lock forever — meaning the checker could
                            # starve indefinitely, since check_device_available()
                            # would never see a stale timestamp. Stop refreshing after
                            # WD_DEVICE_MAX_HOLD_SECS so the lock naturally goes stale
                            # and the checker's existing staleness recovery (45s) can
                            # reclaim the device. This does NOT kill the stuck
                            # automation itself (it keeps running synchronously in
                            # this thread) — it only stops Mpobot from lying about
                            # still actively using the device once it's clearly stuck.
                            WD_DEVICE_MAX_HOLD_SECS = 180
                            _wd_hb_stop = threading.Event()
                            _wd_hb_start = time.monotonic()
                            def _wd_refresh_lock(ip=bank_ip, stop=_wd_hb_stop, start=_wd_hb_start, ticket=ticket_number):
                                while not stop.wait(timeout=10):
                                    if time.monotonic() - start > WD_DEVICE_MAX_HOLD_SECS:
                                        self.log_message(
                                            f"⚠️ {ticket} has held {ip} for over "
                                            f"{WD_DEVICE_MAX_HOLD_SECS}s — stopping lock "
                                            f"heartbeat so it can be reclaimed if stuck. "
                                            f"Automation is still running.",
                                            "warning"
                                        )
                                        return
                                    mark_device_locked(ip, "server_transaction")
                            _wd_hb_thread = threading.Thread(
                                target=_wd_refresh_lock, daemon=True, name="WDDeviceHeartbeat"
                            )
                            _wd_hb_thread.start()
                            try:
                                if bank_lock.acquire(timeout=2):
                                    try:
                                        with processing_lock:
                                            if ticket_number in self.server.processed_tickets:
                                                processing_tickets.discard(ticket_number)
                                                requeued = True

                                        if not requeued:
                                            if bank_semaphores[dname].acquire(timeout=10):
                                                try:
                                                    with processing_lock:
                                                        available_devices[dname]['banks'][bank_type]['busy'] = True
                                                    success = self.server.process_with_device_simultaneous(
                                                        transaction_data, dname, bank_class_name, bank_ip, password, bank_type, pin)
                                                    if success:
                                                        with processing_lock:
                                                            self.server.processed_tickets.add(ticket_number)
                                                    else:
                                                        self.server.log_message(f"⚠️ {dname} failed {ticket_number}", "warning")
                                                except Exception as e:
                                                    self.server.log_message(f"❌ {dname} error {ticket_number}: {e}", "error")
                                                finally:
                                                    bank_semaphores[dname].release()
                                                    with processing_lock:
                                                        available_devices[dname]['banks'][bank_type]['busy'] = False
                                            else:
                                                processing_tickets.discard(ticket_number)
                                                requeued = True
                                    finally:
                                        bank_lock.release()
                                else:
                                    processing_tickets.discard(ticket_number)
                                    requeued = True
                            finally:
                                # ✅ Stop the heartbeat before releasing the lock,
                                # so nothing races to re-mark it busy after release.
                                _wd_hb_stop.set()
                                _wd_hb_thread.join(timeout=2)
                                # ✅ 3. RELEASE JSON LOCK SO WD AGENT CAN USE IT
                                release_device_lock(bank_ip)
                                # ✅ REAL HANDOFF: keep yielding in small steps for
                                # as long as the checker is ACTUALLY still waiting
                                # on this device — not just once. This guarantees
                                # every checker job eventually gets its window,
                                # instead of hoping a single fixed sleep was long
                                # enough. Capped so a stuck/buggy flag can never
                                # stall Mpobot indefinitely.
                                if WD_AGENT_AVAILABLE:
                                    try:
                                        _yield_start = time.monotonic()
                                        _MAX_YIELD_SECS = 15
                                        _logged_once = False
                                        while wd_agent.is_checker_waiting(bank_ip):
                                            if time.monotonic() - _yield_start > _MAX_YIELD_SECS:
                                                self.log_message(
                                                    f"⚠️ Checker still waiting on {bank_ip} after "
                                                    f"{_MAX_YIELD_SECS}s — proceeding anyway (safety cap)",
                                                    "warning"
                                                )
                                                break
                                            if not _logged_once:
                                                self.log_message(
                                                    f"🤝 Checker waiting on {bank_ip} — yielding...", "info"
                                                )
                                                _logged_once = True
                                            time.sleep(1)
                                        if _logged_once and not wd_agent.is_checker_waiting(bank_ip):
                                            elapsed = time.monotonic() - _yield_start
                                            self.log_message(
                                                f"✅ Checker took {bank_ip} after {elapsed:.1f}s yield", "success"
                                            )
                                    except Exception:
                                        pass
                    else:
                        processing_tickets.discard(ticket_number)
                        requeued = True
                    
                    if requeued:
                        # ✅ Revert status back to QUEUED if no device was available
                        self.server.update_ticket_status(ticket_number, 'queued')
                        with _priority_lock:
                            _priority_counter += 1
                            cnt = _priority_counter
                            processing_queue.put((priority + 2.0, cnt, transaction_data))
                    
                    if self.device_name == 'Device1':
                        self.server.log_message(f"⏸️ No device for {ticket_number}, re-queued", "info")
                    time.sleep(3)
                finally:
                    processing_tickets.discard(ticket_number)
                    self.current_transaction = None
                    processing_queue.task_done()
            except Exception as e:
                self.server.log_message(f"❌ {self.device_name} processor crash: {e}", "error")
                time.sleep(2)

    def _any_device_available(self):
        with processing_lock:
            for dname, device in available_devices.items():
                if not device['ip']: continue
                for bank, bc in device['banks'].items():
                    if bc['enabled'] and not bc['busy']: return True
        return False

# ══════════════════════════════════════════════════════════════════════════════
# MAIN SERVER
# ══════════════════════════════════════════════════════════════════════════════
class AutoWDServer:
    def __init__(self, base_dir=None):
        self._base_dir = base_dir or _get_base_path()
        self._data_dir = MARKISA_DATA_DIR
        os.makedirs(self._data_dir, exist_ok=True)
        self.initial_refresh_done = False
        self.transaction_status = {}
        self.chrome_debug_port = 9222  # ✅ UNIFIED: Shared port for all sites
        
        self.chrome_user_data_dir = os.path.join(
            os.environ.get('APPDATA', os.path.expanduser('~')),
            'MARKISA_AUTO_WD', 'ChromeProfile'
        )
        os.makedirs(self.chrome_user_data_dir, exist_ok=True)

        self.is_monitoring = False
        self.baseline_scrape_done = False   # ✅ NEW — first scan just marks tickets seen, doesn't queue them
        self.driver = None
        self.screenshots = {}
        self._ss_search_misses = set()   # ✅ cache tickets with no screenshot found
        self.all_data = []
        self.processed_tickets = set()
        self.removed_tickets = set()
        self.queued_tickets = set()
        self.existing_tickets = set()
        self.collection_count = 0
        self.successful_collections = 0
        self.total_new_records = 0
        self.current_collection_running = False
        self.manual_transactions = []
        self.stop_queue_processing = False

        # ✅ Reuse one bank-automation object per (device, bank) slot instead
        # of building a brand new one every ticket. A fresh object has
        # self.d = None, which always forces login_sequence() into a full
        # cold-start relogin — this is what let BCABank2's home-menu
        # fast-path (self.d and self.d(text="Transfer")...) never fire.
        # Safe without extra locking beyond bank_instances_lock: bank_lock +
        # bank_semaphores already guarantee only one thread is ever inside a
        # given (device, bank) slot at a time.
        self.bank_instances = {}
        self.bank_instances_lock = threading.Lock()
        
        self.balances = {}              # ticket -> scraped balance text
        self.balance_screenshots = {}   # ticket -> relative path, e.g. "Bscreenshot/xxx.png"
        self.processing_times = {}      # ticket -> timestamp when a device first claimed it (authoritative sort key)
        self._finish_recorded = set()   # tickets already stamped with a finish time
        self._load_screenshots_map()
        self._load_balances_map()
        self._load_processing_times_map()
        
        self.target_url = self._load_agent_settings().get('markisa_list_url') or WITHDRAW_LIST_URL
        self.markisa_table = dict(MARKISA_TABLE_DEFAULTS)
        self._load_markisa_config()
        self.search_button_id = "withdrawlistSearch"
        self.device_processors = []
        self.device_threads = []
        self.web_server_started = False
        self._flask_ready = threading.Event()
        self._flask_server = None
        self._flask_server_lock = threading.Lock()
        
        self.interbank_supported_banks = {
            "bca": "BCA", "bni": "BNI", "bri": "BRI", "mandiri": "Bank Mandiri",
            "cimb": "CIMB Niaga", "danamon": "Bank Danamon", "permata": "Bank Permata",
            "maybank": "Maybank Indonesia", "panin": "Bank Panin", "ocbc": "OCBC NISP",
            "bsi": "BSI", "seabank": "SeaBank", "sumut": "Bank Sumut",
            "btn": "BTN", "btpn": "BTPN", "jago": "Bank Jago", "allo": "Allo Bank",
            "spb": "Superbank",
            "line": "KEB Hana",
            "bcadigi": "Digital",
            "bnc": "NEO",
            "nobu": "NOBU",
            "jenius": "SMBC",
            "uob": "UOB",
            "kaltimtara": "Kaltimtara",
        }
        
        self.csv_output_dir = self._get_data_path("manual_transactions")
        self.main_csv_file = "all_manual_transactions.csv"
        self.processed_tickets_file = self._get_data_path("processed_tickets.txt")
        self.wait_before_click = 4
        self.wait_after_click = 1
        self.max_pages = 1

        # ✅ 24/7 UPKEEP: self.all_data (and its CSV) never shrinks otherwise
        # — every ticket ever scraped stays in memory forever, and every
        # single status update rewrites the ENTIRE CSV from scratch. After
        # months of uptime this list gets huge and every write gets slower.
        # Rows in a TERMINAL state (success/failure/removed/cancelled)
        # older than ARCHIVE_AFTER_DAYS get moved out to a dated archive
        # CSV and dropped from the live list — their ticket_id STAYS in
        # processed_tickets/removed_tickets (already persisted separately
        # in processed_tickets.txt) so they can never be re-scraped.
        self.ARCHIVE_AFTER_DAYS = 30
        self.archive_dir = os.path.join(self._data_dir, 'archive')
        os.makedirs(self.archive_dir, exist_ok=True)
        
        self.device_config = {
            f'Device{i}': {
                'ip': '',
                'name': '',
                'banks': {
                    'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': '', 'pin': ''},
                    'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': '', 'pin': ''},
                    'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': 'Bb789789', 'pin': ''},
                    'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': '', 'pin': ''},
                    'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'password': '', 'pin': ''},
                }
            }
            for i in range(1, 7)
        }
        
                # 📸 Screenshot Manager Directories (shared with the Mystic flow:
                # the bank modules write their proofs there, and the manager
                # maps each Markisa ticket to its own file inside those folders)
        self.screenshot_dir = os.path.join(_get_base_path(), 'banks', 'screenshots')
        self.backup_dir = os.path.join(self._data_dir, 'backup')
        self.thumbnail_dir = os.path.join(self._data_dir, 'thumbnails')
        
        # ✅ ADD THIS LINE HERE (Points to the root 'screenshots' folder where Bank modules save transaction proofs)
        self.transaction_screenshot_dir = os.path.join(_get_base_path(), 'screenshots')
        
        # ✅ Add it to the folder creation loop so it auto-creates if missing
        for d in [self.screenshot_dir, self.backup_dir, self.thumbnail_dir, self.transaction_screenshot_dir]:
            os.makedirs(d, exist_ok=True)
        self.allowed_backup_ips = ['127.0.0.1', '::1', 'localhost']

    def log_message(self, message: str, msg_type: str = "info") -> None:
        _add_log(message, msg_type)

    # ── Agent settings (URLs / bank credentials) — stored in markisa_data/ ──
    _AGENT_SETTINGS_DEFAULTS = {
        "markisa_url": WITHDRAW_LIST_URL,
        "markisa_list_url": WITHDRAW_LIST_URL,
        "teams_url": "",
        "bank_credentials": {
            "BCA": {"password": "Bb789789", "pin": "789789"},
            "BNI": {"password": "Bb789789", "pin": "789789"},
            "BRI": {"password": "Bb789789", "pin": "789789"},
            "MDR": {"password": "Bb778899", "pin": "789789"},
            "DNM": {"password": "Bb789789", "pin": "789789"},
        }
    }

    def _agent_settings_path(self):
        return _shared_config_path("agent_settings.json")

    def _markisa_config_path(self):
        return self._get_data_path("markisa_config.json")

    def _load_markisa_config(self):
        try:
            path = self._markisa_config_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.markisa_table = _clean_markisa_table(data.get("markisa_table"))
        except Exception as e:
            self.log_message(f"⚠️ markisa config load: {e}", "warning")

    def _save_markisa_config(self):
        try:
            path = self._markisa_config_path()
            data = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f) or {}
                    if not isinstance(data, dict):
                        data = {}
                except Exception:
                    data = {}
            data["markisa_table"] = _clean_markisa_table(self.markisa_table)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            self.log_message(f"❌ markisa config save: {e}", "error")

    def _load_agent_settings(self) -> dict:
        try:
            p = self._agent_settings_path()
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                merged = dict(self._AGENT_SETTINGS_DEFAULTS)
                merged.update(data)
                if not data.get("markisa_url") and data.get("mystic_url"):
                    if "mystic" not in str(data["mystic_url"]).lower():
                        merged["markisa_url"] = data["mystic_url"]
                if not data.get("markisa_list_url") and data.get("mystic_list_url"):
                    if "mystic" not in str(data["mystic_list_url"]).lower():
                        merged["markisa_list_url"] = data["mystic_list_url"]
                merged.pop("mystic_url", None)
                merged.pop("mystic_list_url", None)
                creds = dict(self._AGENT_SETTINGS_DEFAULTS["bank_credentials"])
                creds.update(data.get("bank_credentials", {}))
                merged["bank_credentials"] = creds
                return merged
        except Exception as e:
            self.log_message(f"⚠️ _load_agent_settings: {e}", "warning")
        return dict(self._AGENT_SETTINGS_DEFAULTS)

    def _save_agent_settings(self, settings: dict):
        p = self._agent_settings_path()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)

    def get_device_label(self, device_name: str, bank_type: str = None) -> str:
        """Returns the custom device name if the user set one (e.g. 'Office Phone A'),
        otherwise falls back to the raw slot name (e.g. 'Device2'). Used everywhere a
        device is mentioned in logs/remarks so operators see meaningful names instead
        of anonymous slot numbers."""
        info = self.device_config.get(device_name, {})
        if bank_type:   # a name given to this specific bank wins (e.g. 'Yusuf' for BCA on Device2)
            bank_name = (info.get('banks', {}).get(bank_type, {}).get('name') or '').strip()
            if bank_name: return bank_name
        custom = (info.get('name') or '').strip()
        return custom if custom else device_name

    def is_device_busy(self, device_ip: str) -> bool:
        if not device_ip: return False
        with processing_lock:
            for dname, info in available_devices.items():
                if info.get('ip') == device_ip:
                    for bank, bc in info['banks'].items():
                        if bc.get('busy'):
                            return True
        return False

    def refresh_data_view(self): pass

    def _get_data_path(self, filename: str) -> str:
        if filename == 'phone_ips.json':
            return SHARED_DEVICE_CONFIG
        return os.path.join(self._data_dir, filename)

    def _kill_port_process(self, port: int) -> None:
        try:
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                CF = subprocess.CREATE_NO_WINDOW
                result = subprocess.run(['netstat', '-ano'], capture_output=True, text=True, timeout=8, startupinfo=si, creationflags=CF)
                own_pid = os.getpid()
                killed = []
                for line in result.stdout.splitlines():
                    if f':{port}' in line and 'LISTENING' in line:
                        parts = line.split()
                        if not parts: continue
                        pid_s = parts[-1]
                        if not pid_s.isdigit(): continue
                        pid_i = int(pid_s)
                        if pid_i in (own_pid, 0) or pid_i in killed: continue
                        try:
                            subprocess.run(['taskkill', '/F', '/PID', str(pid_i)], capture_output=True, startupinfo=si, creationflags=CF, timeout=5)
                            killed.append(pid_i)
                            self.log_message(f"🔪 Freed port {port}: killed PID {pid_i}", "info")
                        except Exception: pass
                if killed: time.sleep(1.5)
            else:
                try:
                    subprocess.run(['fuser', '-k', f'{port}/tcp'], capture_output=True, timeout=5)
                    time.sleep(0.5)
                except FileNotFoundError:
                    result = subprocess.run(['lsof', '-ti', f':{port}'], capture_output=True, text=True, timeout=5)
                    for pid_s in result.stdout.strip().split('\n'):
                        if pid_s.isdigit():
                            try: os.kill(int(pid_s), 9)
                            except Exception: pass
                    time.sleep(0.5)
        except Exception as e:
            self.log_message(f"⚠️ Port cleanup: {e}", "warning")

    def _is_port_free(self, port: int) -> bool:
        # Free = nothing is listening on 127.0.0.1:port (connect test, reliable on Windows)
        try:
            with _socket.create_connection(('127.0.0.1', port), timeout=0.5):
                return False
        except OSError:
            return True

    def _load_screenshots_map(self) -> None:
        try:
            path = self._get_data_path("screenshots_map.json")
            if os.path.exists(path):
                with open(path, "r") as f:
                    data = json.load(f)
                self.screenshots.update(data)
                self.log_message(f"✅ Loaded {len(self.screenshots)} screenshot mappings", "success")
        except Exception as e:
            self.log_message(f"⚠️ _load_screenshots_map: {e}", "warning")

    def _save_screenshots_map(self) -> None:
        try:
            path = self._get_data_path("screenshots_map.json")
            with open(path, "w") as f:
                json.dump(self.screenshots, f, indent=2)
        except Exception as e:
            self.log_message(f"❌ _save_screenshots_map: {e}", "error")

    def _load_balances_map(self) -> None:
        try:
            path = self._get_data_path("balances_map.json")
            if os.path.exists(path):
                with open(path, "r") as f:
                    data = json.load(f)
                self.balances.update(data.get('balances', {}))
                self.balance_screenshots.update(data.get('balance_screenshots', {}))
                self.log_message(f"✅ Loaded {len(self.balances)} balance mappings", "success")
        except Exception as e:
            self.log_message(f"⚠️ _load_balances_map: {e}", "warning")

    def _save_balances_map(self) -> None:
        try:
            path = self._get_data_path("balances_map.json")
            with open(path, "w") as f:
                json.dump({'balances': self.balances, 'balance_screenshots': self.balance_screenshots}, f, indent=2)
        except Exception as e:
            self.log_message(f"❌ _save_balances_map: {e}", "error")

    def _load_processing_times_map(self) -> None:
        try:
            path = self._get_data_path("processing_times_map.json")
            if os.path.exists(path):
                with open(path, "r") as f:
                    data = json.load(f)
                self.processing_times.update(data)
                self.log_message(f"✅ Loaded {len(self.processing_times)} processing-time mappings", "success")
        except Exception as e:
            self.log_message(f"⚠️ _load_processing_times_map: {e}", "warning")

    def _save_processing_times_map(self) -> None:
        try:
            path = self._get_data_path("processing_times_map.json")
            with open(path, "w") as f:
                json.dump(self.processing_times, f, indent=2)
        except Exception as e:
            self.log_message(f"❌ _save_processing_times_map: {e}", "error")

    def record_processing_time(self, ticket_number: str) -> None:
        """Called once, the instant a device claims a ticket — this is the
        authoritative 'work actually started' timestamp used for sorting,
        independent of any browser tab being open to observe it."""
        if not ticket_number or ticket_number in self.processing_times:
            return
        self.processing_times[ticket_number] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        threading.Thread(target=self._save_processing_times_map, daemon=True, name="proctime-persist").start()

    def record_finish_time(self, ticket_number: str) -> None:
        """Called once when a ticket FINISHES (success or failure, not cancelled).
        Overwrites the start/claim time with the finish time, so the Time shown in
        Transactions (and the sort order) = the moment processing completed.
        Starting time is kept while the ticket is still processing, so it still
        shows a live time. One device = one ticket at a time, so finish order is
        the same as start order and the list stays in order."""
        if not ticket_number or ticket_number in self._finish_recorded:
            return
        self._finish_recorded.add(ticket_number)
        self.processing_times[ticket_number] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        threading.Thread(target=self._save_processing_times_map, daemon=True, name="proctime-persist").start()

    def _remove_ticket_from_priority_queue(self, ticket_number: str) -> None:
        if not ticket_number: return
        temp_items = []
        found = False
        while True:
            try:
                item = processing_queue.get_nowait()
                priority, counter, tx_data = item
                if tx_data.get('ticket_number') != ticket_number:
                    temp_items.append(item)
                else:
                    found = True
                    processing_queue.task_done()
            except queue.Empty: break
        for item in temp_items: 
            processing_queue.task_done()
            processing_queue.put(item)
        if found:
            self.removed_tickets.add(ticket_number)
            removed_tickets.add(ticket_number)
            self.log_message(f"🗑 Removed {ticket_number} from processing queue", "info")
        else:
            self.log_message(f"ℹ️ {ticket_number} not found in queue (may already be processing)", "info")

    def _shutdown_flask_server(self) -> None:
        with self._flask_server_lock:
            srv, self._flask_server = self._flask_server, None
            if srv:
                try: srv.shutdown()
                except Exception: pass
                try:
                    if hasattr(srv, 'socket') and srv.socket: srv.socket.close()
                except Exception: pass

    
    def open_browser(self):
        # ✅ UNIFIED: Use shared Chrome instance on port 9222 (started by Mpobot.py)
        chrome_port = 9222  # Shared port for all sites
        
        if not self._is_port_free(chrome_port):
            self.log_message(f"ℹ️ Port {chrome_port} already in use. Chrome is running — use 'Switch Flow' button", "info")
            self.chrome_debug_port = chrome_port  # Update to shared port
            return True

        profile_dir = os.path.join(
            os.environ.get('APPDATA', os.path.expanduser('~')),
            'MPOPLAY_AUTO_WD', 'ChromeProfile'  # Use shared profile
        )
        os.makedirs(profile_dir, exist_ok=True)

        chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        if not os.path.exists(chrome_path):
            chrome_path = "chrome"

        URLS = [
            "http://127.0.0.1:9090/markisa",
        ]

        cmd = [chrome_path, f"--remote-debugging-port={chrome_port}", f"--user-data-dir={profile_dir}"] + URLS

        self.log_message("🚀 Launching shared Chrome (single instance with all sites)...", "info")
        try:
            creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            subprocess.Popen(cmd, creationflags=creation_flag)
            for i in range(30):                      # wait up to 30s for the debug port
                time.sleep(1) 
                if not self._is_port_free(chrome_port):
                    self.log_message(f"✅ Chrome debug port {chrome_port} is up ({i+1}s)", "success")
                    self.chrome_debug_port = chrome_port  # Update to shared port
                    return True
            self.log_message(f"❌ Chrome started but port {chrome_port} never opened", "error")
            return False
        except Exception as e:
            self.log_message(f"❌ Failed to launch Chrome: {e}", "error")
            return False

    # ══════════════════════════════════════════════════════════════════════════
    # 📸 SCREENSHOT MANAGER HELPERS
    # ══════════════════════════════════════════════════════════════════════════
    def get_client_ip(self, req):
        for header in ['X-Forwarded-For', 'X-Real-IP', 'CF-Connecting-IP']:
            if header in req.headers:
                return req.headers.get(header).split(',')[0].strip()
        return req.remote_addr or '127.0.0.1'

    def is_backup_allowed(self, req):
        client_ip = self.get_client_ip(req)
        if not self.allowed_backup_ips: return True
        try:
            client_addr = ipaddress.ip_address(client_ip if client_ip else '127.0.0.1')
            for rule in self.allowed_backup_ips:
                if '/' in rule:
                    if client_addr in ipaddress.ip_network(rule, strict=False): return True
                elif client_ip == rule: return True
            return False
        except ValueError:
            return client_ip in ['127.0.0.1', '::1', 'localhost']

    def get_thumbnail_path(self, original_path):
        base, filename = os.path.split(original_path)
        name, ext = os.path.splitext(filename)
        thumb_name = f"{name}_thumb{ext}"
        rel_path = os.path.relpath(base, self.screenshot_dir) if 'screenshots' in base else os.path.relpath(base, self.backup_dir)
        thumb_dir = os.path.join(self.thumbnail_dir, rel_path)
        os.makedirs(thumb_dir, exist_ok=True)
        return os.path.join(thumb_dir, thumb_name)

    def generate_thumbnail(self, original_path, thumb_path, size=(150, 150)):
        try:
            with Image.open(original_path) as img:
                # ✅ BILINEAR is 5x faster than LANCZOS
                img.thumbnail(size, Image.Resampling.BILINEAR)
                if img.mode in ('RGBA', 'P'):
                    img.save(thumb_path, 'PNG', optimize=True)
                else:
                    img.save(thumb_path, 'JPEG', quality=85, optimize=True)
            return True
        except Exception as e:
            self.log_message(f"Thumbnail error: {e}", "warning")
            return False

    def run_backup_task(self):
        if not os.path.exists(self.screenshot_dir):
            self.log_message("❌ Backup failed: screenshots folder not found", "error")
            return
        try:
            moved_count = 0
            for root, dirs, files in os.walk(self.screenshot_dir):
                rel_path = os.path.relpath(root, self.screenshot_dir)
                target_root = self.backup_dir if rel_path == '.' else os.path.join(self.backup_dir, rel_path)
                os.makedirs(target_root, exist_ok=True)
                for file in files:
                    if file.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                        src_file = os.path.join(root, file)
                        dst_file = os.path.join(target_root, file)
                        try:
                            shutil.move(src_file, dst_file)
                            moved_count += 1
                        except Exception: pass
            self.log_message(f"📦 Moved {moved_count} files from {foldername} to backup", "success")
            try: cache.clear()
            except: pass
        except Exception as e:
            self.log_message(f"❌ Backup error: {e}", "error")

    def run_folder_backup_task(self, foldername):
        try:
            foldername = os.path.basename(foldername)
            src_folder = os.path.join(self.screenshot_dir, foldername)
            if not os.path.isdir(src_folder):
                self.log_message(f"❌ Folder '{foldername}' not found", "error")
                return
            dst_folder = os.path.join(self.backup_dir, foldername)
            os.makedirs(dst_folder, exist_ok=True)
            moved_count = 0
            for file in os.listdir(src_folder):
                if file.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                    try:
                        shutil.move(os.path.join(src_folder, file), os.path.join(dst_folder, file))
                        moved_count += 1
                    except Exception: pass
            self.log_message(f"📦 Moved {moved_count} files from {foldername} to backup", "success")
            try: cache.clear()
            except: pass
        except Exception as e:
            self.log_message(f"❌ Folder backup error: {e}", "error")

    # ══════════════════════════════════════════════════════════════════════════
    # FLASK ROUTES (registered as a Blueprint on the main SuperAgent app)
    # ══════════════════════════════════════════════════════════════════════════
    def register_web_routes(self, bp, base_dir):
        if not FLASK_AVAILABLE:
            self.log_message("⚠️ Flask not available. pip install flask", "warning")
            return
        
        index_path = os.path.join(base_dir, 'ui', 'markisa.html')
        
        ALLOWED_LOCAL_IPS = {'127.0.0.1', '::1', 'localhost'}
        READ_ONLY_ENDPOINTS = {
            'GET': ['/api/health', '/api/log', '/api/monitoring/status', '/api/transactions', '/api/popups', '/api/stats', '/api/devices/config', '/api/devices/find']
        }

        def is_local_request(req):
            host = req.host.split(':')[0]
            remote = req.remote_addr
            return host in ALLOWED_LOCAL_IPS or remote in ALLOWED_LOCAL_IPS or remote == '127.0.0.1'

        def check_access_permission(req):
            if is_local_request(req): return True, "Local access granted"
            method = req.method
            path = req.path
            if method == 'GET' and any(path.startswith(ep) for ep in READ_ONLY_ENDPOINTS.get('GET', [])):
                return True, "Remote read-only access granted"
            if method in ['POST', 'PUT', 'DELETE', 'PATCH']:
                client_ip = req.remote_addr
                # Check X-Forwarded-For if behind proxy
                if 'X-Forwarded-For' in req.headers:
                    client_ip = req.headers['X-Forwarded-For'].split(',')[0].strip()
                
                if client_ip in authorized_ips:
                    return True, "Authorized remote write access granted"
                return False, "✋ Write operations blocked for remote access (IP not authorized)"
            return True, "Access granted"
            
        @bp.route('/api/bank-methods', methods=['GET'])
        def api_get_bank_methods():
            """Get current bank methods configuration"""
            try:
                methods = load_bank_methods()
                # Group by category
                mpay_banks = [b for b, m in methods.items() if m == 'mpay']
                manual_banks = [b for b, m in methods.items() if m == 'manual']
                
                return jsonify({
                    'success': True,
                    'mpay': sorted(mpay_banks),
                    'manual': sorted(manual_banks),
                    'total': len(methods)
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-methods/update', methods=['POST'])
        def api_update_bank_methods():
            """Update bank methods configuration"""
            try:
                data = request.get_json(force=True, silent=True) or {}
                mpay = data.get('mpay', [])
                manual = data.get('manual', [])
                
                # Build new map
                new_methods = {}
                for bank in mpay:
                    new_methods[str(bank).lower().strip()] = 'mpay'
                for bank in manual:
                    new_methods[str(bank).lower().strip()] = 'manual'
                
                # Save
                save_bank_methods(new_methods)
                
                # Reload global map
                global bank_method_map
                bank_method_map = new_methods
                
                return jsonify({
                    'success': True,
                    'message': f'Updated {len(new_methods)} bank methods',
                    'mpay_count': len([b for b, m in new_methods.items() if m == 'mpay']),
                    'manual_count': len([b for b, m in new_methods.items() if m == 'manual'])
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-methods/add', methods=['POST'])
        def api_add_bank_method():
            """Add a single bank to a category"""
            try:
                data = request.get_json(force=True, silent=True) or {}
                bank = str(data.get('bank', '')).lower().strip()
                method = str(data.get('method', 'manual')).lower().strip()
                
                if not bank:
                    return jsonify({'success': False, 'error': 'Bank name required'}), 400
                
                if method not in ['mpay', 'manual']:
                    return jsonify({'success': False, 'error': 'Method must be mpay or manual'}), 400
                
                # Load current
                methods = load_bank_methods()
                methods[bank] = method
                
                # Save
                save_bank_methods(methods)
                
                global bank_method_map
                bank_method_map = methods
                
                return jsonify({
                    'success': True,
                    'message': f'Added {bank} to {method}',
                    'bank': bank,
                    'method': method
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-methods/remove', methods=['POST'])
        def api_remove_bank_method():
            """Remove a bank from configuration"""
            try:
                data = request.get_json(force=True, silent=True) or {}
                bank = str(data.get('bank', '')).lower().strip()
                
                if not bank:
                    return jsonify({'success': False, 'error': 'Bank name required'}), 400
                
                # Load current
                methods = load_bank_methods()
                
                if bank not in methods:
                    return jsonify({'success': False, 'error': 'Bank not found'}), 404
                
                del methods[bank]
                
                # Save
                save_bank_methods(methods)
                
                global bank_method_map
                bank_method_map = methods
                
                return jsonify({
                    'success': True,
                    'message': f'Removed {bank}',
                    'bank': bank
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-methods/move', methods=['POST'])
        def api_move_bank_method():
            """Move a bank between categories"""
            try:
                data = request.get_json(force=True, silent=True) or {}
                bank = str(data.get('bank', '')).lower().strip()
                to_method = str(data.get('to', '')).lower().strip()
                
                if not bank or not to_method:
                    return jsonify({'success': False, 'error': 'Bank and target method required'}), 400
                
                if to_method not in ['mpay', 'manual']:
                    return jsonify({'success': False, 'error': 'Target must be mpay or manual'}), 400
                
                # Load current
                methods = load_bank_methods()
                
                if bank not in methods:
                    return jsonify({'success': False, 'error': 'Bank not found'}), 404
                
                old_method = methods[bank]
                methods[bank] = to_method
                
                # Save
                save_bank_methods(methods)
                
                global bank_method_map
                bank_method_map = methods
                
                return jsonify({
                    'success': True,
                    'message': f'Moved {bank} from {old_method} to {to_method}',
                    'bank': bank,
                    'from': old_method,
                    'to': to_method
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-methods/reload', methods=['POST'])
        def api_reload_bank_methods():
            """Reload bank methods from file"""
            try:
                global bank_method_map
                bank_method_map = load_bank_methods()
                
                mpay_banks = [b for b, m in bank_method_map.items() if m == 'mpay']
                manual_banks = [b for b, m in bank_method_map.items() if m == 'manual']
                
                return jsonify({
                    'success': True,
                    'message': 'Bank methods reloaded',
                    'mpay': sorted(mpay_banks),
                    'manual': sorted(manual_banks),
                    'total': len(bank_method_map)
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-aliases', methods=['GET'])
        def api_get_bank_aliases():
            try:
                aliases = load_bank_aliases()
                return jsonify({'success': True, 'aliases': aliases, 'total': len(aliases)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-aliases/add', methods=['POST'])
        def api_add_bank_alias():
            try:
                data = request.get_json(force=True, silent=True) or {}
                find_text = str(data.get('find', '')).lower().strip()
                replace_code = str(data.get('replace', '')).lower().strip()
                if not find_text or not replace_code:
                    return jsonify({'success': False, 'error': 'find and replace both required'}), 400
                global bank_alias_map
                aliases = load_bank_aliases()
                new_aliases = {find_text: replace_code}
                new_aliases.update(aliases)
                save_bank_aliases(new_aliases)
                bank_alias_map = new_aliases
                return jsonify({'success': True, 'find': find_text, 'replace': replace_code})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-aliases/remove', methods=['POST'])
        def api_remove_bank_alias():
            try:
                data = request.get_json(force=True, silent=True) or {}
                find_text = str(data.get('find', '')).lower().strip()
                if not find_text:
                    return jsonify({'success': False, 'error': 'find required'}), 400
                global bank_alias_map
                aliases = load_bank_aliases()
                if find_text not in aliases:
                    return jsonify({'success': False, 'error': 'Alias not found'}), 404
                del aliases[find_text]
                save_bank_aliases(aliases)
                bank_alias_map = aliases
                return jsonify({'success': True, 'removed': find_text})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-aliases/reorder', methods=['POST'])
        def api_reorder_bank_aliases():
            try:
                data = request.get_json(force=True, silent=True) or {}
                order = data.get('order', [])
                global bank_alias_map
                current = load_bank_aliases()
                reordered = {}
                for k in order:
                    k = str(k).lower().strip()
                    if k in current:
                        reordered[k] = current[k]
                for k, v in current.items():
                    if k not in reordered:
                        reordered[k] = v
                save_bank_aliases(reordered)
                bank_alias_map = reordered
                return jsonify({'success': True, 'aliases': reordered})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/bank-aliases/reload', methods=['POST'])
        def api_reload_bank_aliases():
            try:
                global bank_alias_map
                bank_alias_map = load_bank_aliases()
                return jsonify({'success': True, 'total': len(bank_alias_map)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
            
        @bp.route('/api/popups/verification', methods=['GET'])
        def api_verification_pending():
            with _verify_lock:
                for e in pending_verifications.values():
                    return jsonify({'success': True, 'pending': {
                        k: e[k] for k in ('ticket', 'expected', 'extracted', 'transfer_type', 'verdict')}})
            return jsonify({'success': True, 'pending': None})

        @bp.route('/api/popups/verification/respond', methods=['POST', 'OPTIONS'])
        def api_verification_respond():
            if request.method == 'OPTIONS': return '', 204
            data = request.get_json(force=True, silent=True) or {}
            with _verify_lock:
                e = pending_verifications.get(str(data.get('ticket', '')))
            if not e:
                return jsonify({'success': False, 'error': 'Nothing pending'}), 404
            e['result'] = bool(data.get('proceed'))
            e['event'].set()
            return jsonify({'success': True})

        @bp.route('/api/name-checks', methods=['GET'])
        def api_name_checks():
            """Name-check history. ?verdict=VALID|NO MATCH|SS ERROR to filter."""
            want = (request.args.get('verdict') or '').strip().upper()
            with _name_check_lock:
                rows = [r for r in name_check_log if not want or r['verdict'] == want]
            counts = {}
            for r in rows: counts[r['verdict']] = counts.get(r['verdict'], 0) + 1
            return jsonify({'success': True, 'counts': counts, 'checks': list(reversed(rows))[:200]})

        @bp.route('/api/health', methods=['GET', 'OPTIONS'])
        def api_health():
            return jsonify({'status': 'ok', 'port': WEB_PORT, 'time': datetime.datetime.now().isoformat(), 'app': APP_NAME})

        @bp.route('/', methods=['GET'])
        def index():
            if os.path.exists(index_path): return flask_send_file(index_path)
            return f'<h1>markisa.html not found at {index_path}</h1>', 404

        @bp.route('/markisa.png', methods=['GET'])
        def markisa_logo():
            logo_path = os.path.join(base_dir, 'ui', 'markisa.png')
            if os.path.exists(logo_path):
                return flask_send_file(logo_path, mimetype='image/png', conditional=True, max_age=86400)
            return '', 404

        @bp.route('/api/log', methods=['GET'])
        def api_log():
            since = int(request.args.get('since', 0))
            with _log_lock:
                entries = [e for e in _log_buffer if e['id'] > since]
                latest = _log_seq
            return jsonify({'success': True, 'entries': entries, 'latest_id': latest})

        @bp.route('/api/monitoring/status', methods=['GET'])
        def api_monitoring_status():
            return jsonify({
                'success': True, 'is_monitoring': self.is_monitoring, 'paused': queue_paused,
                'queue_size': processing_queue.qsize(), 'active_tasks': len(active_popups),
                'total_records': len(self.all_data), 'processed': len(self.processed_tickets), 'queued': len(self.queued_tickets),
            })

        @bp.route('/api/tickets/remove-bulk', methods=['POST', 'OPTIONS'])
        def api_tickets_remove_bulk():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                tickets = [str(t).strip() for t in data.get('tickets', []) if str(t).strip()]
                if not tickets: return jsonify({'success': False, 'error': 'No tickets provided'}), 400
                deleted_count = 0
                with data_lock:
                    original_len = len(self.all_data)
                    self.all_data = [row for row in self.all_data if len(row) <= 1 or str(row[1]).strip() not in tickets]
                    deleted_count = original_len - len(self.all_data)
                    for t in tickets:
                        task = active_popups.pop(t, None)
                        if task:
                            try: task.stop_automation()
                            except Exception: pass
                        self.removed_tickets.discard(t); removed_tickets.discard(t)
                        self.queued_tickets.discard(t); processing_tickets.discard(t)
                        # ✅ Keep in processed_tickets (same as single-ticket remove) so a
                        # bulk-deleted ticket can never be re-scraped or re-queued. The old
                        # .discard() here stripped protection from already-succeeded or
                        # already-failed tickets, making them eligible to be picked up again
                        # and sent as a real duplicate withdrawal.
                        self.processed_tickets.add(t)
                        self.existing_tickets.discard(t)
                        self.transaction_status[t] = 'removed'   # ✅ don't let /api/transactions fall through to 'success'
                        self._remove_ticket_from_priority_queue(t)
                    try:
                        self.save_processed_tickets(self.processed_tickets)
                    except Exception as e:
                        self.log_message(f"⚠️ Failed to persist processed_tickets after bulk delete: {e}", "warning")
                if deleted_count > 0:
                    try:
                        csv_path = self._get_data_path("withdrawal_monitoring.csv")
                        headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]
                        with data_lock:
                            if PANDAS_AVAILABLE:
                                df = pd.DataFrame(list(self.all_data), columns=headers)
                                df.to_csv(csv_path, index=False, encoding='utf-8')
                        self.log_message(f"🗑 Bulk deleted {deleted_count} records", "success")
                    except Exception as e:
                        self.log_message(f"⚠️ CSV save failed: {e}", "warning")
                return jsonify({'success': True, 'deleted': deleted_count, 'requested': len(tickets)})
            except Exception as e:
                self.log_message(f"❌ Bulk delete crash: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/monitoring/start', methods=['POST', 'OPTIONS'])
        def api_monitoring_start():
            if request.method == 'OPTIONS': return '', 204
            if self.is_monitoring: return jsonify({'success': False, 'error': 'Already monitoring'})
            threading.Thread(target=self.start_monitoring, daemon=True).start()
            return jsonify({'success': True, 'message': 'Monitoring started'})

        @bp.route('/api/monitoring/stop', methods=['POST', 'OPTIONS'])
        def api_monitoring_stop():
            if request.method == 'OPTIONS': return '', 204
            self.stop_monitoring()
            return jsonify({'success': True, 'message': 'Monitoring stopped'})

        @bp.route('/api/monitoring/scan', methods=['POST', 'OPTIONS'])
        def api_monitoring_scan():
            if request.method == 'OPTIONS': return '', 204
            threading.Thread(target=self.run_single_collection_direct_manual, daemon=True).start()
            return jsonify({'success': True, 'message': 'Single scan started'})

        @bp.route('/api/devices/config', methods=['GET'])
        def api_devices_config():
            self._reload_shared_ips_if_changed()
            cfg = {}
            for dn, info in self.device_config.items():
                cfg[dn] = {'ip': info['ip'], 'name': info.get('name', ''), 'banks': {}}
                for bank, settings in info['banks'].items():
                    cfg[dn]['banks'][bank] = {k: v for k, v in settings.items() if k not in ('password', 'pin')}
                    cfg[dn]['banks'][bank]['has_password'] = bool(settings.get('password'))
                    cfg[dn]['banks'][bank]['has_pin'] = bool(settings.get('pin'))
            return jsonify({'success': True, 'config': cfg})

        @bp.route('/api/devices/save', methods=['POST', 'OPTIONS'])
        def api_devices_save():
            if request.method == 'OPTIONS': return '', 204
            # pick up changes made by another flow before writing
            self._reload_shared_ips_if_changed()
            try:
                data = request.get_json(force=True, silent=True) or {}
                cfg = data.get('config', {})
                for dn, info in cfg.items():
                    if dn not in self.device_config: continue
                    if 'ip' in info: self.device_config[dn]['ip'] = str(info['ip']).strip()
                    if 'name' in info: self.device_config[dn]['name'] = str(info['name']).strip()[:40]
                    for bank, settings in info.get('banks', {}).items():
                        if bank not in self.device_config[dn]['banks']: continue
                        for key in ['enabled', 'ewallet', 'interbank']:
                            if key in settings: self.device_config[dn]['banks'][bank][key] = bool(settings[key])
                        if 'name' in settings: self.device_config[dn]['banks'][bank]['name'] = str(settings['name']).strip()[:40]
                        if settings.get('password'):
                            self.device_config[dn]['banks'][bank]['password'] = str(settings['password'])
                        if settings.get('pin'):
                            self.device_config[dn]['banks'][bank]['pin'] = str(settings['pin']).strip()
                self.save_phone_ips()
                self.update_available_devices()
                self._check_device_overlap()
                # ✅ Return the config exactly as persisted (post-sanitization,
                # e.g. name truncated to 40 chars) so the frontend can apply it
                # directly instead of doing a second GET round-trip.
                saved_cfg = {}
                for dn, info in self.device_config.items():
                    saved_cfg[dn] = {'ip': info['ip'], 'name': info.get('name', ''), 'banks': {}}
                    for bank, settings in info['banks'].items():
                        saved_cfg[dn]['banks'][bank] = {k: v for k, v in settings.items() if k not in ('password', 'pin')}
                        saved_cfg[dn]['banks'][bank]['has_password'] = bool(settings.get('password'))
                        saved_cfg[dn]['banks'][bank]['has_pin'] = bool(settings.get('pin'))
                return jsonify({'success': True, 'message': 'Config saved', 'config': saved_cfg})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # ═══════════ GOOGLE SHEET SETTINGS (used by the "Google Sheet" tab in the web page) ═══════════
        def _sheet_cfg_path():
            # ONE sheet_config.json for every flow (Mystic / MACAN / Markisa / QQDEWA)
            return _shared_config_path('sheet_config.json')

        _sheet_warnings = []

        def _sheet_device_rows(cfg):
            rows, seen = [], set()
            del _sheet_warnings[:]
            for dn, info in self.device_config.items():
                for bank, st in info['banks'].items():
                    if st.get('enabled'):
                        label = self.get_device_label(dn, bank)
                        key = f"{label}|{bank}"
                        if key in seen:
                            _sheet_warnings.append(f"Two phones share the name '{label}' for {bank}. Give each one a different name in the Devices tab.")
                            continue
                        seen.add(key)
                        rows.append({'key': key, 'device': dn, 'label': label, 'bank': bank,
                                     'column': cfg['column_map'].get(key, ''), 'known': True})
            for key, col in cfg['column_map'].items():
                if key not in seen:
                    rows.append({'key': key, 'device': '', 'label': key.split('|')[0], 'bank': key.split('|')[-1],
                                 'column': col, 'known': False})
            return rows

        def _sheet_merge(cfg, data):
            """Apply fields from the web page onto cfg. Empty token = keep the saved one."""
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
            for _fk in ('fee_interbank', 'fee_device1'):
                if _fk in data:
                    try: cfg[_fk] = max(0, int(float(str(data[_fk]).replace(',', '').strip() or '0')))
                    except Exception: raise ValueError('Fee must be a number (use 0 for no fee)')
            if isinstance(data.get('column_map'), dict):
                cm = {}
                for k, v in data['column_map'].items():
                    v = str(v).strip().upper()
                    if re.fullmatch(r'[A-Z]{1,3}', v): cm[str(k)] = v
                cfg['column_map'] = cm
            return cfg

        @bp.route('/api/sheet/config', methods=['GET', 'POST', 'OPTIONS'])
        def api_sheet_config():
            if request.method == 'OPTIONS': return '', 204
            try:
                import sheet_logger as _sl
            except Exception:
                return jsonify({'success': False, 'error': 'sheet_logger.py not found next to markisa_server.py'}), 500
            try:
                path = _sheet_cfg_path()
                cfg = _sl.read_config(path)
                if request.method == 'POST':
                    data = request.get_json(force=True, silent=True) or {}
                    cfg = _sheet_merge(cfg, data)
                    _sl.write_config(path, cfg)
                    self.log_message("✅ Google Sheet settings saved", "success")
                local = is_local_request(request)
                url = cfg.get('web_app_url', '')
                shown_url = url if local else (url[:40] + '…' if url else '')
                return jsonify({'success': True, 'config': {
                    'enabled': cfg['enabled'], 'web_app_url': shown_url, 'has_token': bool(cfg.get('token')),
                    'sheet_name': cfg['sheet_name'], 'start_row': cfg['start_row'],
                    'default_staff': cfg['default_staff'],
                    'success_negative': cfg.get('success_negative', True), 'failed_note': cfg.get('failed_note', '-{amount}-'),
                    'fee_interbank': cfg.get('fee_interbank', 2500), 'fee_device1': cfg.get('fee_device1', 6500)},
                    'devices': _sheet_device_rows(cfg), 'warnings': list(_sheet_warnings)})
            except ValueError as e:
                return jsonify({'success': False, 'error': str(e)}), 400
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/sheet/test', methods=['POST', 'OPTIONS'])
        def api_sheet_test():
            if request.method == 'OPTIONS': return '', 204
            try:
                import sheet_logger as _sl
                cfg = _sl.read_config(_sheet_cfg_path())
                data = request.get_json(force=True, silent=True) or {}
                data.pop('column_map', None)
                cfg = _sheet_merge(cfg, data)          # test what is typed on screen, even before saving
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
                pending, max_pending, total_sent, total_failed = _sl.get_pending_status(_sheet_cfg_path())
                return jsonify({
                    'success': True,
                    'pending_count': pending,
                    'max_pending_ever': max_pending,
                    'total_sent': total_sent,
                    'total_failed': total_failed,
                    'enabled': _sl.read_config(_sheet_cfg_path()).get('enabled', False)
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/browser/open', methods=['POST', 'OPTIONS'])
        def api_browser_open():
            if request.method == 'OPTIONS': return '', 204
            try:
                self.open_browser()
                return jsonify({'success': True, 'message': f'Chrome launched with --remote-debugging-port={self.chrome_debug_port}'})
            except Exception as e:
                self.log_message(f"❌ Failed to launch Chrome via API: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/devices/find', methods=['POST', 'OPTIONS'])
        def api_devices_find():
            if request.method == 'OPTIONS': return '', 204
            output = self.find_device_ips()
            return jsonify({'success': True, 'output': output,
                            'devices': self._parse_adb_devices(output)})

        @bp.route('/api/popups', methods=['GET'])
        def api_popups():
            tasks = []
            for ticket, task in list(active_popups.items()):
                if isinstance(task, BankAutomationTask):
                    tasks.append({
                        'ticket': task.ticket_number, 'bank': task.bank_name, 'player': task.player_name,
                        'amount': task.amount, 'is_running': task.is_running, 'completed': task.processing_completed,
                        'log': task.status_log[-15:],
                    })
            return jsonify({'success': True, 'tasks': tasks})

        @bp.route('/api/popups/stop', methods=['POST', 'OPTIONS'])
        def api_popups_stop():
            if request.method == 'OPTIONS': return '', 204
            data = request.get_json(force=True, silent=True) or {}
            ticket = str(data.get('ticket', ''))
            if ticket in active_popups:
                active_popups[ticket].stop_automation()
                return jsonify({'success': True})
            return jsonify({'success': False, 'error': 'Task not found'}), 404

        @bp.route('/api/transactions', methods=['GET'])
        def api_transactions():
            try:
                data = []
                with data_lock:
                    snapshot = [list(row) for row in self.all_data]
                
                for row in snapshot:
                    try:
                        while len(row) < 17: row.append("")
                        ticket = str(row[1]).strip() if len(row) > 1 else ""
                        status = self.transaction_status.get(ticket, '')
                        if not status:
                            if ticket in self.processed_tickets: status = 'success'
                            elif ticket in self.queued_tickets: status = 'queued'
                            elif ticket in self.removed_tickets or ticket in removed_tickets: status = 'removed'
                            elif ticket in processing_tickets: status = 'queued'
                            else: status = 'pending'
                        
                        # ✅ DYNAMIC SCREENSHOT DISCOVERY (searches BOTH screenshot roots)
                                            
                        ss_path = self.screenshots.get(ticket, '')
                        if not ss_path and ticket not in self._ss_search_misses:    
                            ss_root = self.screenshot_dir
                            # 1. Search for ticket ID in filename (root screenshots/ first — R screenshots live there)
                            found_files = []
                            for _base in (self.transaction_screenshot_dir, self.screenshot_dir):
                                found_files = glob.glob(os.path.join(_base, '**', f'*{ticket}*'), recursive=True)
                                if found_files:
                                    ss_root = _base
                                    break
                            if not found_files:
                                # 2. Fallback: Search for username in filename
                                username = str(row[3]).strip()
                                if username:
                                    for _base in (self.transaction_screenshot_dir, self.screenshot_dir):
                                        found_files = glob.glob(os.path.join(_base, '**', f'*{username}*'), recursive=True)
                                        if found_files:
                                            ss_root = _base
                                            break
                            if found_files:
                                raw_ss = found_files[0]
                                try:
                                    rel_path = os.path.relpath(raw_ss, ss_root).replace('\\', '/')
                                    if rel_path.startswith('..'):
                                        rel_path = os.path.basename(raw_ss)
                                except Exception:
                                    rel_path = os.path.basename(raw_ss)
                                ss_path = rel_path
                            
                                # Cache it in memory and save to JSON for next time
                                self.screenshots[ticket] = ss_path
                                self._ss_search_misses.discard(ticket)
                                threading.Thread(target=self._save_screenshots_map, daemon=True, name="ss-persist").start()
                            else:
                                self._ss_search_misses.add(ticket)  # ✅ don't search again

                        data.append({
                            'no': str(row[0]).strip(), 'ticket_id': ticket, 'website': str(row[2]).strip(),
                            'username': str(row[3]).strip(), 'bank': str(row[4]).strip(), 'account_number': str(row[5]).strip(),
                            'account_name': str(row[6]).strip(), 'currency': str(row[7]).strip(), 'wallet': str(row[8]).strip(),
                            'amount': str(row[9]).strip(), 'created_time': str(row[10]).strip(), 'status': str(row[11]).strip(),
                            'processed_time': str(row[12]).strip(), 'admin': str(row[13]).strip(), 'notes': str(row[14]).strip(),
                            'remark': str(row[15]).strip(), 'collection_time': str(row[16]).strip(), 'bot_status': status,
                            'screenshot': ss_path,
                            'balance': self.balances.get(ticket, ''),
                            'balance_screenshot': self.balance_screenshots.get(ticket, ''),
                            'process_time': self.processing_times.get(ticket, ''),
                        })
                    except Exception as e:
                        self.log_message(f"⚠️ Row parse error: {e}", "warning")
                        continue
                return jsonify({'success': True, 'data': data, 'count': len(data)})
            except Exception as e:
                self.log_message(f"❌ /api/transactions error: {e}", "error")
                return jsonify({'success': False, 'error': str(e), 'data': []}), 500
            

        @bp.route('/api/ticket/status', methods=['POST', 'OPTIONS'])
        def api_ticket_status():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                ticket = str(data.get('ticket', '')).strip()
                new_status = str(data.get('status', '')).strip().lower()
                if not ticket or not new_status: return jsonify({'success': False, 'error': 'Missing ticket or status'}), 400
                valid = ['pending', 'queued', 'processing', 'success', 'failure', 'cancelled', 'removed', 'baseline']
                if new_status not in valid: return jsonify({'success': False, 'error': f'Invalid status. Use: {valid}'}), 400
                found = False
                with data_lock:
                    for row in self.all_data:
                        if len(row) > 1 and str(row[1]) == ticket:
                            while len(row) < 17: row.append("")
                            old_status = row[11]
                            row[11] = new_status.upper()
                            old_remark = row[15] if len(row) > 15 else ""
                            row[15] = f"{old_remark} | 🔄 {old_status}→{new_status}".strip(" |")
                            self.transaction_status[ticket] = new_status
                            if new_status == 'success':
                                self.processed_tickets.add(ticket); self.existing_tickets.add(ticket)
                                self.queued_tickets.discard(ticket); processing_tickets.discard(ticket)
                            elif new_status == 'removed':
                                self.removed_tickets.add(ticket); self.existing_tickets.add(ticket)
                                removed_tickets.add(ticket)
                                self.queued_tickets.discard(ticket); processing_tickets.discard(ticket)
                            elif new_status == 'queued':
                                self.queued_tickets.add(ticket); self.processed_tickets.discard(ticket)
                            elif new_status in ['failure', 'cancelled']:
                                processing_tickets.discard(ticket)
                            found = True
                            break
                if not found: return jsonify({'success': False, 'error': f'Ticket {ticket} not found'}), 404
                try:
                    csv_path = self._get_data_path("withdrawal_monitoring.csv")
                    if PANDAS_AVAILABLE:
                        headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]
                        with data_lock:
                            df = pd.DataFrame(list(self.all_data), columns=headers)
                            df.to_csv(csv_path, index=False, encoding='utf-8')
                except Exception: pass
                return jsonify({'success': True, 'ticket': ticket, 'status': new_status})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/stats', methods=['GET'])
        def api_stats():
            return jsonify({
                'success': True, 'queue_size': processing_queue.qsize(), 'paused': queue_paused,
                'processed_count': len(self.processed_tickets), 'queued_count': len(self.queued_tickets),
                'removed_count': len(self.removed_tickets), 'active_tasks': len(active_popups),
                'total_records': len(self.all_data), 'processing_now': len(processing_tickets),
            })

        @bp.route('/api/ticket/remove', methods=['POST', 'OPTIONS'])
        def api_ticket_remove():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                ticket = str(data.get('ticket', '')).strip()
                if not ticket: return jsonify({'success': False, 'error': 'Missing ticket'}), 400
                deleted = False
                with data_lock:
                    original_len = len(self.all_data)
                    self.all_data = [row for row in self.all_data if len(row) <= 1 or str(row[1]).strip() != ticket]
                    deleted = (len(self.all_data) < original_len)
                    self.removed_tickets.discard(ticket); removed_tickets.discard(ticket)
                    self.queued_tickets.discard(ticket); processing_tickets.discard(ticket)
                    # ✅ Keep ticket in processed_tickets so it won't be re-scraped
                    # self.processed_tickets.discard(ticket)
                    self.existing_tickets.discard(ticket)
                    self.transaction_status.pop(ticket, None)
                    task = active_popups.pop(ticket, None)
                    if task:
                        try: task.stop_automation()
                        except Exception: pass
                if deleted:
                    try:
                        csv_path = self._get_data_path("withdrawal_monitoring.csv")
                        if os.path.exists(csv_path) and PANDAS_AVAILABLE:
                            headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]
                            with data_lock:
                                df = pd.DataFrame(list(self.all_data), columns=headers)
                                df.to_csv(csv_path, index=False, encoding='utf-8')
                        self.log_message(f"🗑 Permanently deleted {ticket} from CSV", "success")
                    except Exception as e:
                        self.log_message(f"⚠️ CSV update failed: {e}", "warning")
                    self._remove_ticket_from_priority_queue(ticket)
                
                # ✅ Save to processed_tickets.txt so it persists across restarts
                try:
                    self.processed_tickets.add(ticket)
                    self.transaction_status[ticket] = 'removed'   # ✅ don't let /api/transactions fall through to 'success'
                    self.save_processed_tickets(self.processed_tickets)
                    self.log_message(f" {ticket} kept in processed_tickets.txt", "info")
                except Exception as e:
                    self.log_message(f"⚠️ Failed to save processed_tickets.txt: {e}", "warning")

                return jsonify({'success': True, 'deleted': deleted})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/tickets/exists', methods=['POST', 'OPTIONS'])
        def api_tickets_exists():
            """✅ Authoritative check for the web panel's Simple WD View: given a
            list of ticket IDs the client has locally marked as 'cleared', tell it
            exactly which ones are no longer in self.all_data (i.e. genuinely
            archived/deleted server-side) vs which ones are still live. This lets
            the frontend prune its cleared-tickets set safely, instead of guessing
            from a single possibly-incomplete /api/transactions response — which
            was letting a transient/partial fetch silently un-clear tickets and
            make them reappear."""
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                tickets = [str(t).strip() for t in data.get('tickets', []) if str(t).strip()]
                if not tickets:
                    return jsonify({'success': True, 'existing': [], 'missing': []})
                with data_lock:
                    live_set = {str(row[1]).strip() for row in self.all_data if len(row) > 1}
                existing = [t for t in tickets if t in live_set]
                missing = [t for t in tickets if t not in live_set]
                return jsonify({'success': True, 'existing': existing, 'missing': missing})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/queue/pause', methods=['POST', 'OPTIONS'])
        def api_queue_pause():
            if request.method == 'OPTIONS': return '', 204
            self.toggle_queue_pause()
            time.sleep(0.1)
            return jsonify({'success': True, 'paused': queue_paused})

        @bp.route('/api/queue/process-all', methods=['POST', 'OPTIONS'])
        def api_queue_process_all():
            if request.method == 'OPTIONS': return '', 204
            added = self.queue_all_pending()
            return jsonify({'success': True, 'added': added})

        @bp.route('/api/queue/clear', methods=['POST', 'OPTIONS'])
        def api_queue_clear():
            if request.method == 'OPTIONS': return '', 204
            self.clear_processing_queue()
            return jsonify({'success': True})

        @bp.route('/api/queue/retry-add', methods=['POST', 'OPTIONS'])
        def api_queue_retry_add():
            if request.method == 'OPTIONS': return '', 204
            global _priority_counter
            try:
                data = request.get_json(force=True, silent=True) or {}
                tickets = data.get('tickets', [])
                added, results = 0, []
                with data_lock:
                    for ticket in tickets:
                        original = str(ticket).strip()
                        if not original or original.lower() in ('none', 'null', 'undefined'):
                            results.append({'ticket': original, 'success': False, 'error': 'Invalid ticket id'})
                            continue

                        # ✅ Block retry if a device is ACTIVELY running this ticket right now.
                        with processing_lock:
                            actively_processing = original in processing_tickets
                        if actively_processing or original in active_popups:
                            results.append({
                                'ticket': original, 'success': False,
                                'error': 'Ticket is currently being processed — wait for it to finish before retrying'
                            })
                            self.log_message(f"⛔ Retry blocked: {original} is actively processing", "warning")
                            continue

                        # ✅ Block retry if this is already a retry ticket
                        if '-retry-' in original:
                            base_ticket = original.split('-retry-')[0]
                            results.append({
                                'ticket': original, 'success': False,
                                'error': f'This is already a retry ticket. Use base ticket {base_ticket} instead'
                            })
                            continue

                        original_row = None
                        original_idx = -1
                        for i, row in enumerate(self.all_data):
                            if len(row) > 1 and str(row[1]) == original:
                                original_row = list(row)
                                original_idx = i
                                break
                        if not original_row:
                            results.append({'ticket': original, 'success': False, 'error': 'Not found'})
                            continue

                        # ✅ THE ACTUAL FIX: even if the ticket isn't actively running yet,
                        # it may still be sitting inside processing_queue waiting its turn
                        # (e.g. it was auto-queued from the scrape, or a previous "Add
                        # Selected" click). If we don't purge that entry, BOTH the old
                        # queued entry and this new retry entry end up live at the same
                        # time — two different devices can pop them independently and the
                        # same real-world withdrawal gets sent twice. Remove any stale
                        # queue entry for this ticket before creating the retry.
                        self._remove_ticket_from_priority_queue(original)

                        # ✅ Re-check under lock right before mutating — closes the narrow
                        # window between the check above and this point.
                        with processing_lock:
                            if original in processing_tickets:
                                results.append({
                                    'ticket': original, 'success': False,
                                    'error': 'Ticket just started processing — retry blocked'
                                })
                                continue

                        self.all_data.pop(original_idx)
                        # ✅ Only clear ACTIVE-state markers — the retry ticket is what's in flight now.
                        for s in [self.queued_tickets, self.removed_tickets]:
                            s.discard(original)
                        with processing_lock:
                            processing_tickets.discard(original)
                        removed_tickets.discard(original)
                        self.transaction_status.pop(original, None)

                        # ✅ CRITICAL: keep the ORIGINAL ticket ID permanently marked as seen so the
                        # scraper never re-imports it as a "new" ticket once it's retried.
                        self.processed_tickets.add(original)
                        self.existing_tickets.add(original)
                        self.transaction_status[original] = 'retried'   # ✅ don't let /api/transactions fall through to 'success'
                        try:
                            self.save_processed_tickets(self.processed_tickets)
                        except Exception as e:
                            self.log_message(f"⚠️ Failed to persist processed_tickets after retry: {e}", "warning")

                        with _priority_lock:
                            _priority_counter += 1
                            cnt = _priority_counter
                        new_ticket = f"{original}-retry-{int(time.time())}-{cnt}"
                        new_row = original_row
                        new_row[1] = new_ticket
                        while len(new_row) < 17: new_row.append("")
                        new_row[15] = f"🔄 RETRY from {original}"
                        new_row[12] = ""

                        tx = self.prepare_transaction_data(new_row)
                        # ✅ Claim under processing_lock before enqueueing, same as
                        # every other path. The new_ticket is freshly generated
                        # (includes a timestamp+counter), so this claim can't
                        # collide with anything — but going through the same gate
                        # keeps the guarantee uniform across the whole codebase.
                        with processing_lock:
                            self.queued_tickets.add(new_ticket)
                        processing_queue.put((time.time(), cnt, tx))
                        self.existing_tickets.add(new_ticket)
                        self.all_data.append(new_row)
                        added += 1
                        results.append({'original': original, 'new': new_ticket, 'success': True})
                        self.log_message(f"🔄 Retry: {original} → {new_ticket}", "success")
                return jsonify({'success': True, 'added': added, 'results': results})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/manual/add', methods=['POST', 'OPTIONS'])
        def api_manual_add():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                ticket = str(data.get('ticket', '')).strip()
                username = str(data.get('username', '')).strip() or 'MANUAL'
                amount = self.clean_amount_for_bank(str(data.get('amount', '')))
                account = str(data.get('account', '')).strip()
                name = str(data.get('name', '')).strip()
                bank = str(data.get('bank', '')).strip()
                trans_type = str(data.get('type', 'regular')).strip()
                if not all([ticket, amount, account, name, bank]):
                    return jsonify({'success': False, 'error': 'Missing required fields'})
                # ✅ dup checks now happen atomically inside _add_manual_transaction_core
                result = self._add_manual_transaction_core(ticket, amount, account, name, bank, trans_type, username)
                return jsonify(result)
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
            

        @bp.route('/api/bulk/add', methods=['POST', 'OPTIONS'])
        def api_bulk_add():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                rows = data.get('rows', [])
                added, skipped = 0, 0
                for row in rows:
                    try:
                        ticket = str(row.get('ticket', '')).strip()
                        if not ticket:
                            skipped += 1; continue
                        # ✅ dup checks now happen atomically inside _add_manual_transaction_core,
                        # so this also correctly catches duplicate tickets WITHIN the same
                        # bulk-add payload, not just against pre-existing state.
                        result = self._add_manual_transaction_core(
                            ticket, self.clean_amount_for_bank(str(row.get('amount', ''))),
                            str(row.get('account', '')).strip(), str(row.get('account_name', '') or row.get('name', '')).strip(),
                            str(row.get('bank', '')).strip(), str(row.get('type', 'regular')).strip(),
                            str(row.get('username', '')).strip() or 'BULK',
                        )
                        if result.get('success'): added += 1
                        else: skipped += 1
                    except Exception: skipped += 1
                return jsonify({'success': True, 'added': added, 'skipped': skipped, 'total': len(rows)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/config', methods=['GET', 'POST'])
        def api_wd_checker_config():
            if request.method == 'GET':
                cfg = dict(checker_config)
                if WD_AGENT_AVAILABLE:
                    try:
                        cfg = {**cfg, **wd_agent.get_checker_config()}
                    except Exception:
                        pass
                return jsonify({'success': True, 'config': cfg})
            try:
                data = request.json or {}
                checker_config['device_ip'] = str(data.get('device_ip', '')).strip()
                if checker_config['device_ip']:
                    checker_config['devices'] = [checker_config['device_ip']]
                else:
                    checker_config['devices'] = []
                checker_config['banks'] = {
                    'bca': bool(data.get('banks', {}).get('bca', False)),
                    'bni': bool(data.get('banks', {}).get('bni', False))
                }
                if data.get('interbank_targets') is not None:
                    raw_targets = data.get('interbank_targets')
                    if isinstance(raw_targets, str):
                        raw_targets = [x.strip() for x in re.split(r'[,\n]+', raw_targets) if x.strip()]
                    checker_config['interbank_targets'] = []
                    for t in (raw_targets or []):
                        t = str(t or '').lower().strip()
                        if t and t not in checker_config['interbank_targets']:
                            checker_config['interbank_targets'].append(t)
                checker_config['enabled'] = bool(checker_config['device_ip'] and any(checker_config['banks'].values()))
                save_checker_config()
                if WD_AGENT_AVAILABLE:
                    wd_agent.update_checker_config(checker_config)
                self._check_device_overlap()
                return jsonify({'success': True, 'message': 'Checker config saved'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/status', methods=['GET'])
        def api_wd_checker_status():
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            return jsonify({
                'success': True,
                'busy': wd_agent.is_checker_busy(),
                'queue_count': wd_agent.get_checker_queue_count()
            })

        # ── MANUAL CHECKER TEST ─────────────────────────────────────────────
        # Feed a name / account number / bank straight into the real checker
        # pipeline (device lock + checker.py + name-match) without a ticket.
        @bp.route('/api/wd/checker/test', methods=['POST', 'OPTIONS'])
        def api_wd_checker_test():
            if request.method == 'OPTIONS': return '', 204
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            if not hasattr(wd_agent, 'submit_manual_check'):
                return jsonify({'success': False, 'error': 'wd_agent.py is outdated — it has no manual check support'}), 501
            try:
                data = request.json or {}
                name    = str(data.get('name', '')).strip()
                account = str(data.get('account_number', '')).strip()
                bank    = str(data.get('bank', '')).strip()
                if not (name and account and bank):
                    return jsonify({'success': False, 'error': 'Name, account number and bank are all required'}), 400
                if not checker_config.get('enabled') or not (checker_config.get('device_ip') or checker_config.get('devices')):
                    return jsonify({'success': False, 'error': 'Checker not configured — set Device IP + tick a bank and Save first'}), 400
                manual_id = wd_agent.submit_manual_check(
                    name, account, bank,
                    username=str(data.get('username', '')).strip(),
                    website=str(data.get('website', '')).strip(),
                    site_id='longanwin'
                )
                return jsonify({'success': True, 'manual_id': manual_id})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/checker/test/<manual_id>', methods=['GET'])
        def api_wd_checker_test_result(manual_id):
            if not WD_AGENT_AVAILABLE or not hasattr(wd_agent, 'get_manual_check_result'):
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                res = wd_agent.get_manual_check_result(manual_id)
                return jsonify({'success': True, 'result': res})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/stats', methods=['GET'])
        def api_wd_stats():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                stats = wd_agent.get_bot_stats('longanwin')
                return jsonify({'success': True, **stats})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/start', methods=['POST'])
        def api_wd_start():
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                result = wd_agent.start_site('longanwin')
                if result is False:
                    return jsonify({
                        'success': False,
                        'error': 'Previous bot thread still stopping — wait 5 seconds and try again'
                    }), 409
                return jsonify({'success': True, 'running': True, 'message': 'Markisa flow started'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/stop', methods=['POST'])
        def api_wd_stop():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.stop_site('longanwin')
                return jsonify({'success': True, 'running': False, 'message': 'Markisa flow paused'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # ✅ NEW: Hard Stop endpoint to force kill the browser if needed
        @bp.route('/api/wd/hard-stop', methods=['POST'])
        def api_wd_hard_stop():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.hard_stop_bot()
                return jsonify({'success': True, 'running': False, 'message': 'WD Bot hard stopped (browser closed)'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/config', methods=['GET', 'POST'])
        def api_wd_config():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            if request.method == 'GET':
                cfg = wd_agent.get_site_config('longanwin')
                cfg.update({
                    'auto_check_reply_enabled': bool(wd_agent.config.get('auto_check_reply_enabled', True)),
                    'auto_screenshot_enabled': bool(wd_agent.config.get('auto_screenshot_enabled', True)),
                    'auto_reject_enabled': bool(wd_agent.config.get('auto_reject_enabled', True)),
                    'running': bool(wd_agent.config.get('running', False)),
                })
                return jsonify({'success': True, 'config': cfg, 'site_id': 'longanwin',
                                'settings': wd_agent.agent_settings()})
            try:
                data = request.json or {}
                wd_agent.update_bot_config(
                    auto_check_reply_enabled=data.get('auto_check_reply_enabled'),
                    auto_screenshot_enabled=data.get('auto_screenshot_enabled'),
                    auto_reject_enabled=data.get('auto_reject_enabled'),
                )
                teams_map = data.get('teams_gc_map')
                if isinstance(teams_map, dict):
                    teams_map = {str(k).lower().strip(): str(v).strip()
                                 for k, v in teams_map.items() if str(k).strip()}
                elif data.get('teams_gc_name') is not None:
                    teams_map = {'longanwin': str(data.get('teams_gc_name')).strip()}
                else:
                    teams_map = None
                wd_agent.update_site_config(
                    'longanwin',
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
                    teams_gc_map=teams_map if teams_map else None,
                )
                return jsonify({'success': True, 'message': 'Config updated'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
            
        @bp.route('/api/wd/approve', methods=['POST'])
        def api_wd_approve():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.json or {}
                result = wd_agent.approve_ticket_manual(
                    username=data.get('username', ''),
                    ticket_id=data.get('ticket_id', ''),
                    gc_name=data.get('gc_name', 'Manual UI')
                )
                if result:
                    return jsonify({'success': True, 'message': 'Approved'})
                else:
                    return jsonify({'success': False, 'error': 'Approval blocked — screenshot not yet validated or ticket not found'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/remove-pending', methods=['POST'])
        def api_wd_remove_pending():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.json or {}
                still_checking = wd_agent.remove_pending_ticket(data.get('ticket_id', ''))
                return jsonify({'success': True, 'message': 'Removed', 'still_checking': bool(still_checking)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-pending', methods=['POST'])
        def api_wd_clear_pending():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_pending('longanwin')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-screenshots', methods=['POST'])
        def api_wd_clear_screenshots():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_screenshot_checks('longanwin')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-approved', methods=['POST'])
        def api_wd_clear_approved():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_approved('longanwin')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-rejected', methods=['POST'])
        def api_wd_clear_rejected():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_rejected('longanwin')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/clear-ss-errors', methods=['POST'])
        def api_wd_clear_ss_errors():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_ss_errors('longanwin')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/banks/status', methods=['GET'])
        def api_banks_status():
            banks_dir = bank_loader.get_banks_dir()
            available = bank_loader.list_available_banks()
            results = {}
            for name in available:
                try:
                    cls = bank_loader.get_bank_class(name)
                    results[name] = {'status': 'ok', 'class': cls.__name__}
                except Exception as e:
                    results[name] = {'status': 'error', 'error': str(e)}
            return jsonify({'success': True, 'banks_dir': banks_dir, 'dir_exists': os.path.isdir(banks_dir), 'banks': results})

        @bp.route('/api/banks/reload', methods=['POST', 'OPTIONS'])
        def api_banks_reload():
            if request.method == 'OPTIONS': return '', 204
            try:
                bank_loader.force_reload_all()
                self.log_message("♻️ Bank modules force-reloaded via API", "success")
                return jsonify({'success': True, 'message': 'All bank modules cleared and will reload on next use'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # Add this in __init__ method
        self.transaction_screenshot_dir = os.path.join(_get_base_path(), 'screenshots')  # For Transactions tab
        self.screenshot_manager_dir = os.path.join(_get_base_path(), 'banks', 'screenshots')  # For Screenshot tab

        # Update the API endpoint for transactions to use the correct folder
        
        
        @bp.route('/api/screenshots/list', methods=['GET'])
        @cache.cached(timeout=30, query_string=True)  # Increased cache timeout
        def api_screenshots_list():
            """List all screenshots from BOTH folders - OPTIMIZED"""
            result = []
            
            # Scan BOTH directories
            dirs_to_scan = [
                ('banks/screenshots', self.screenshot_dir),
                ('screenshots', self.transaction_screenshot_dir)
            ]
            
            for prefix, base_dir in dirs_to_scan:
                if not os.path.exists(base_dir):
                    continue
                    
                try:
                    # ✅ Use os.scandir() - 10x faster than os.listdir()
                    for entry in os.scandir(base_dir):
                        if entry.is_dir():
                            site = entry.name
                            site_path = entry.path
                            images = []
                            
                            try:
                                files_with_time = []
                                # ✅ Use os.scandir() for inner loop too
                                for file_entry in os.scandir(site_path):
                                    if file_entry.is_file() and file_entry.name.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                                        try:
                                            # ✅ Get all stats in ONE system call
                                            stat = file_entry.stat()
                                            files_with_time.append((file_entry.name, stat.st_mtime, stat.st_size))
                                        except OSError:
                                            pass
                                
                                # Sort by modification time (newest first)
                                # ✅ Use heapq.nlargest — avoids sorting ALL files
                                for f, mtime, size in heapq.nlargest(100, files_with_time, key=lambda x: x[1]):
                                    images.append({
                                        'name': f,
                                        'url': f'/api/screenshots/{prefix}/{site}/{f}',
                                        'thumb_url': f'/api/screenshots_thumb/{prefix}/{site}/{f}',
                                        'size': size,
                                        'modified': mtime
                                    })
                                
                                if images:
                                    result.append({'site': f"{prefix}/{site}", 'images': images, 'count': len(files_with_time)})
                            except Exception as e:
                                self.log_message(f"⚠️ Error listing {site}: {e}", "warning")
                except Exception as e:
                    self.log_message(f"❌ Error scanning {base_dir}: {e}", "error")
            
            result.sort(key=lambda x: x['site'])
            return jsonify(result)


        @bp.route('/api/screenshots/search', methods=['GET'])
        def api_screenshots_search():
            """✅ NEW — search BOTH screenshot roots for files matching a ticket ID."""
            try:
                q = (request.args.get('q') or '').strip()
                if not q:
                    return jsonify({'success': False, 'error': 'Missing search query'}), 400
                safe_q = q.replace('*', '').replace('?', '').strip()
                if len(safe_q) < 3:
                    return jsonify({'success': False, 'error': 'Query too short (min 3 chars)'}), 400
                results, seen = [], set()
                for prefix, base_dir in [('screenshots', self.transaction_screenshot_dir),
                                         ('banks/screenshots', self.screenshot_dir)]:
                    if not os.path.isdir(base_dir):
                        continue
                    try:
                        found = glob.glob(os.path.join(base_dir, '**', f'*{safe_q}*'), recursive=True)
                    except Exception:
                        continue
                    for fpath in found:
                        try:
                            if not os.path.isfile(fpath): continue
                            if not fpath.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')): continue
                            rel = os.path.relpath(fpath, base_dir).replace('\\', '/')
                            if (prefix, rel) in seen: continue
                            seen.add((prefix, rel))
                            folder = os.path.dirname(rel) or '.'
                            results.append({
                                'name': os.path.basename(fpath),
                                'folder': folder,
                                'folder_label': folder.split('/')[-1] if folder != '.' else prefix,
                                'url': f'/api/screenshots/{prefix}/{rel}',
                                'size': os.path.getsize(fpath),
                            })
                        except Exception:
                            continue
                results.sort(key=lambda r: r['name'])
                return jsonify({'success': True, 'query': q, 'results': results, 'count': len(results)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/screenshots/<path:filename>', methods=['GET'])
        def api_serve_screenshot(filename):
            """Serve screenshot files - checks both folders - FAST"""
            clean_name = filename.replace("\\", "/")
            
            # Remove prefix if present — handle nested prefix too
            for prefix in ['banks/screenshots/', 'screenshots/']:
                if clean_name.startswith(prefix):
                    remainder = clean_name[len(prefix):]
                    # Don't strip if remainder still has another valid prefix
                    clean_name = remainder
                    break
            # Safety: prevent path traversal
            clean_name = clean_name.lstrip('/')
            
            # Try banks/screenshots first
            full_path = os.path.normpath(os.path.join(self.screenshot_dir, clean_name.replace('/', os.sep)))
            
            # If not found, try root screenshots/
            if not os.path.exists(full_path) or not os.path.isfile(full_path):
                full_path = os.path.normpath(os.path.join(self.transaction_screenshot_dir, clean_name.replace('/', os.sep)))
            
            if not os.path.exists(full_path) or not os.path.isfile(full_path):
                return jsonify({'error': 'File not found'}), 404
            
            # Security check
            allowed_dirs = [os.path.normpath(self.screenshot_dir), os.path.normpath(self.transaction_screenshot_dir)]
            if not any(full_path.startswith(d) for d in allowed_dirs):
                return jsonify({'error': 'Invalid path'}), 403
            
            mimetype = 'image/png' if full_path.lower().endswith('.png') else 'image/jpeg'
            return flask_send_file(full_path, mimetype=mimetype, conditional=True, max_age=86400)
        

        @bp.route('/api/screenshots_thumb/<path:filename>', methods=['GET'])
        def api_serve_thumbnail(filename):
            """Serve thumbnail with auto-generation"""
            clean_name = filename.replace("\\", "/").replace("screenshots/", "")
            full_original = os.path.normpath(os.path.join(self.screenshot_dir, clean_name.replace('/', os.sep)))
            
            if not full_original.startswith(self.screenshot_dir) or not os.path.exists(full_original):
                return jsonify({'error': 'Original not found'}), 404
            
            thumb_path = self.get_thumbnail_path(full_original)
            
            if not os.path.exists(thumb_path):
                if not self.generate_thumbnail(full_original, thumb_path):
                    return jsonify({'error': 'Thumbnail generation failed'}), 500
            
            mimetype = 'image/png' if filename.lower().endswith('.png') else 'image/jpeg'
            return flask_send_file(thumb_path, mimetype=mimetype, conditional=True, max_age=86400)
        @bp.route('/api/backup/list', methods=['GET'])
        @cache.cached(timeout=10, query_string=True)
        def api_backup_list():
            result = []
            if not os.path.exists(self.backup_dir): return jsonify(result)
            for site in os.listdir(self.backup_dir):
                site_path = os.path.join(self.backup_dir, site)
                if os.path.isdir(site_path):
                    images = []
                    try:
                        for f in os.listdir(site_path)[:100]:
                            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                                file_path = os.path.join(site_path, f)
                                try: images.append({'name': f, 'url': f'/api/backup/{site}/{f}', 'size': os.path.getsize(file_path), 'modified': os.path.getmtime(file_path)})
                                except: pass
                        result.append({'site': site, 'images': images})
                    except Exception: pass
            return jsonify(result)

        @bp.route('/api/backup/<path:filename>', methods=['GET'])
        def api_serve_backup(filename):
            full_path = os.path.normpath(os.path.join(self.backup_dir, filename.replace('/', os.sep)))
            if not full_path.startswith(self.backup_dir) or not os.path.exists(full_path):
                return jsonify({'error': 'File not found'}), 404
            return flask_send_file(full_path, mimetype='image/png' if filename.lower().endswith('.png') else 'image/jpeg', conditional=True, max_age=86400)

        @bp.route('/api/backup_screenshots', methods=['POST'])
        def api_backup_screenshots():
            if not self.is_backup_allowed(request):
                return jsonify({'success': False, 'error': 'Access denied: IP not authorized'}), 403
            threading.Thread(target=self.run_backup_task, daemon=True).start()
            return jsonify({'success': True, 'message': 'Backup started in background.'})

        @bp.route('/api/backup_folder/<path:foldername>', methods=['POST'])
        def api_backup_folder(foldername):
            threading.Thread(target=self.run_folder_backup_task, args=(foldername,), daemon=True).start()
            return jsonify({'success': True, 'message': f'Backup of {foldername} started.'})

        @bp.route('/api/clear_backup_folder/<path:foldername>', methods=['POST'])
        def api_clear_backup_folder(foldername):
            folder_path = os.path.join(self.backup_dir, os.path.basename(foldername))
            if os.path.exists(folder_path) and os.path.isdir(folder_path):
                shutil.rmtree(folder_path)
                self.log_message(f"🗑 Deleted backup folder {foldername}", "success")
                return jsonify({'success': True})
            return jsonify({'error': 'Folder not found'}), 404

        @bp.route('/api/clear_backup', methods=['POST'])
        def api_clear_backup():
            if not self.is_backup_allowed(request):
                return jsonify({'success': False, 'error': 'Access denied'}), 403
            if os.path.exists(self.backup_dir):
                shutil.rmtree(self.backup_dir)
                os.makedirs(self.backup_dir, exist_ok=True)
                self.log_message("🗑 Backup folder emptied", "success")
            return jsonify({'success': True})

        @bp.route('/api/get-client-ip', methods=['GET'])
        def api_get_client_ip():
            client_ip = self.get_client_ip(request)
            return jsonify({'ip': client_ip, 'backup_allowed': self.is_backup_allowed(request)})

        @bp.route('/api/admin/authorized-ips', methods=['GET'])
        def api_get_authorized_ips():
            return jsonify({'success': True, 'ips': authorized_ips})

        @bp.route('/api/admin/authorized-ips', methods=['POST'])
        def api_save_authorized_ips():
            try:
                data = request.get_json(force=True, silent=True) or {}
                ips = data.get('ips', [])
                # Basic validation
                valid_ips = []
                for ip in ips:
                    ip = str(ip).strip()
                    if ip:
                        valid_ips.append(ip)
                save_authorized_ips(valid_ips)
                return jsonify({'success': True, 'ips': valid_ips})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
        
        @bp.route('/api/ui-state', methods=['GET', 'POST'])
        def api_ui_state():
            if request.method == 'GET':
                try:
                    return jsonify({'success': True, 'state': load_ui_state()})
                except Exception as e:
                    return jsonify({'success': False, 'error': str(e)}), 500
            try:
                data = request.get_json(force=True, silent=True) or {}
                state = data.get('state', {})
                with _ui_state_lock:
                    save_ui_state(state)
                return jsonify({'success': True})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/clear_cache', methods=['POST'])
        def api_clear_cache():
            try:
                cache.clear()
                self.log_message("🔄 Screenshot cache cleared via API", "info")
                return jsonify({'success': True, 'message': 'Cache cleared'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500


        @bp.route('/api/test/create_screenshot', methods=['POST'])
        def api_test_create_screenshot():
            if not PIL_AVAILABLE: return jsonify({'error': 'Pillow not installed'}), 500
            try:
                test_dir = os.path.join(self.screenshot_dir, 'test_folder')
                os.makedirs(test_dir, exist_ok=True)
                for i, color in enumerate(['red', 'blue', 'green'], 1):
                    img = Image.new('RGB', (800, 600), color=color)
                    img.save(os.path.join(test_dir, f'test_00{i}.jpg'), 'JPEG', quality=95)
                self.log_message("📸 Test screenshots created", "success")
                return jsonify({'success': True})
            except Exception as e:
                return jsonify({'error': str(e)}), 500

        # ════════════════════════════════════════════════════════════════════════
        # NODE / UI / SETTINGS / UPDATE / REMOTE-CONFIG (Mystic panel parity)
        # ════════════════════════════════════════════════════════════════════════
        @bp.route('/api/ui-ping', methods=['POST', 'OPTIONS'])
        def api_ui_ping():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True})

        @bp.route('/api/access-mode', methods=['GET'])
        def api_access_mode():
            """Tells the page if this PC may write (local, or IP listed in Admin > Authorized IPs)."""
            client_ip = self.get_client_ip(request)
            local = is_local_request(request)
            authorized = bool(local or client_ip in authorized_ips)
            return jsonify({'success': True, 'ip': client_ip, 'local': local, 'authorized': authorized})

        @bp.route('/api/markisa/config', methods=['GET'])
        def api_markisa_config_get():
            return jsonify({'success': True,
                            'markisa_table': _clean_markisa_table(getattr(self, 'markisa_table', None)),
                            'markisa_table_defaults': dict(MARKISA_TABLE_DEFAULTS)})

        @bp.route('/api/markisa/config/save', methods=['POST', 'OPTIONS'])
        def api_markisa_config_save():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                if 'markisa_table' in data:
                    self.markisa_table = _clean_markisa_table(data.get('markisa_table'))
                self._save_markisa_config()
                return jsonify({'success': True,
                                'markisa_table': _clean_markisa_table(self.markisa_table),
                                'markisa_table_defaults': dict(MARKISA_TABLE_DEFAULTS)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/agent-settings', methods=['GET', 'POST', 'OPTIONS'])
        def api_agent_settings():
            if request.method == 'OPTIONS': return '', 204

            if request.method == 'GET':
                try:
                    settings = self._load_agent_settings()
                    safe = {
                        'markisa_url': settings.get('markisa_url', ''),
                        'markisa_list_url': settings.get('markisa_list_url', ''),
                        'teams_url': settings.get('teams_url', ''),
                        'bank_credentials': {}
                    }
                    for bank, creds in settings.get('bank_credentials', {}).items():
                        safe['bank_credentials'][bank] = {
                            'has_password': bool(creds.get('password')),
                            'has_pin': bool(creds.get('pin')),
                        }
                    return jsonify({'success': True, 'settings': safe})
                except Exception as e:
                    return jsonify({'success': False, 'error': str(e)}), 500

            try:
                data = request.get_json(force=True, silent=True) or {}
                current = self._load_agent_settings()
                for key in ('markisa_url', 'markisa_list_url', 'teams_url'):
                    val = str(data.get(key, '')).strip()
                    if val:
                        current[key] = val
                for bank, creds in data.get('bank_credentials', {}).items():
                    bank_up = bank.upper()
                    if bank_up not in current['bank_credentials']:
                        current['bank_credentials'][bank_up] = {}
                    if creds.get('password', '').strip():
                        current['bank_credentials'][bank_up]['password'] = creds['password'].strip()
                    if creds.get('pin', '').strip():
                        current['bank_credentials'][bank_up]['pin'] = creds['pin'].strip()
                self._save_agent_settings(current)
                if WD_AGENT_AVAILABLE:
                    try:
                        wd_agent.update_agent_settings({
                            'markisa_url': current.get('markisa_url', ''),
                            'markisa_list_url': current.get('markisa_list_url', ''),
                            'teams_url': current.get('teams_url', ''),
                            'bank_credentials': current.get('bank_credentials', {}),
                        })
                    except Exception as _sync_err:
                        self.log_message(f"⚠️ Shared agent settings sync failed: {_sync_err}", "warning")
                self.target_url = current.get('markisa_list_url', self.target_url)
                self.log_message("✅ Markisa settings saved (restart Monitoring to reload)", "success")
                return jsonify({'success': True})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # ── Remote config sync (GitHub-based) ──
        @bp.route('/api/remote-config/status', methods=['GET'])
        def api_remote_config_status():
            try:
                import remote_config as _rc
                return jsonify({'success': True, 'status': _rc.get_status()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/remote-config/settings', methods=['POST', 'OPTIONS'])
        def api_remote_config_save_settings():
            if request.method == 'OPTIONS': return '', 204
            try:
                import remote_config as _rc
                data = request.get_json(force=True, silent=True) or {}
                settings = _rc.load_settings()
                if 'github_token' in data:
                    settings['github_token'] = str(data['github_token']).strip()
                if 'urls' in data and isinstance(data['urls'], dict):
                    for k in list(settings['urls'].keys()):
                        if k in data['urls']:
                            settings['urls'][k] = str(data['urls'][k]).strip()
                _rc.save_settings(settings)
                self.log_message("💾 Remote config settings saved", "success")
                return jsonify({'success': True})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/remote-config/sync', methods=['POST', 'OPTIONS'])
        def api_remote_config_sync():
            if request.method == 'OPTIONS': return '', 204
            try:
                import remote_config as _rc
                self.log_message("🔄 Manual config sync triggered from web panel...", "info")

                def _log(msg):
                    self.log_message(msg, "info")

                result = _rc.sync_all(log_fn=_log)
                updated = result.get('updated', [])
                reload_msgs = []

                if 'bank_methods.txt' in updated:
                    try:
                        global bank_method_map
                        bank_method_map = load_bank_methods()
                        reload_msgs.append("bank_methods.txt reloaded ✅")
                        self.log_message("♻️ bank_methods.txt hot-reloaded", "success")
                    except Exception as e:
                        reload_msgs.append(f"bank_methods.txt reload failed: {e}")
                        self.log_message(f"⚠️ bank_methods.txt hot-reload failed: {e}", "warning")

                if 'bank_aliases.txt' in updated:
                    try:
                        global bank_alias_map
                        bank_alias_map = load_bank_aliases()
                        reload_msgs.append("bank_aliases.txt reloaded ✅")
                        self.log_message("♻️ bank_aliases.txt hot-reloaded", "success")
                    except Exception as e:
                        reload_msgs.append(f"bank_aliases.txt reload failed: {e}")
                        self.log_message(f"⚠️ bank_aliases.txt hot-reload failed: {e}", "warning")

                result['reload_messages'] = reload_msgs
                if result['success']:
                    self.log_message(f"🎉 Remote sync done — {', '.join(updated)} updated & reloaded", "success")
                else:
                    self.log_message(f"⚠️ Remote sync finished with issues: {result.get('errors')}", "warning")

                return jsonify({'success': result['success'], 'result': result})
            except Exception as e:
                self.log_message(f"❌ Remote config sync failed: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        # ── Auto-updater ──
        def _get_updater():
            try:
                import updater as _u
                return _u
            except Exception:
                return None

        def _update_log(msg):
            try:
                self.log_message(msg, "info")
            except Exception:
                pass

        def _update_unavailable():
            return jsonify({'success': False, 'error': 'updater.py not found next to the app'}), 503

        @bp.route('/api/update/status', methods=['GET'])
        def api_update_status():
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
                self.log_message("💾 Update settings saved", "success")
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
                self.log_message(f"❌ Could not start update: {e}", "error")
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
                try:
                    bank_loader.force_reload_all()
                    reload_msgs.append("Bank modules will reload on next use")
                except Exception as e:
                    reload_msgs.append(f"Bank reload failed: {e}")
                for label, loader in (('bank_methods.txt', load_bank_methods),
                                      ('bank_aliases.txt', load_bank_aliases)):
                    try:
                        value = loader()
                        if label == 'bank_methods.txt':
                            globals()['bank_method_map'] = value
                        else:
                            globals()['bank_alias_map'] = value
                        reload_msgs.append(f"{label} reloaded")
                    except Exception as e:
                        reload_msgs.append(f"{label} reload failed: {e}")
                restart_recommended = any(
                    name in ('wd_agent.py', 'updater.py', 'auth.py', 'remote_config.py')
                    for name in applied
                )
                return jsonify({
                    'success': True,
                    'result': check,
                    'applied': applied,
                    'reload_messages': reload_msgs,
                    'restart_recommended': restart_recommended,
                    'message': 'Update installed. Restart the app if you updated wd_agent.py or updater.py.',
                })
            except Exception as e:
                self.log_message(f"❌ Update failed: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route('/api/wd/verification-pending', methods=['GET'])
        def api_wd_verification_pending():
            # WD Agent is Mystic-only; Markisa runs without it.
            return jsonify({'success': True, 'pending': None})

    # ══════════════════════════════════════════════════════════════════════════
    # MANUAL TRANSACTION CORE
    # ══════════════════════════════════════════════════════════════════════════
    def _add_manual_transaction_core(self, ticket, amount, account, name, bank, trans_type, username='MANUAL', created_time=None):
        global _priority_counter
        try:
            ticket = str(ticket).strip()
            if not ticket:
                return {'success': False, 'error': 'Missing ticket'}

            is_ewallet = (trans_type == 'ewallet')
            is_interbank = (trans_type == 'interbank')
            # ✅ FIX: banks that CONTAIN a main-bank name as substring
            # ("bcadigi" contains "bca") must ALWAYS be interbank,
            # even if the UI/bulk sent type='regular'.
            _bl = (bank or '').lower()
            if any(s in _bl for s in ["bcadigi", "digital"]):
                is_interbank = True
                is_ewallet = False
            tx = {
                'ticket_number': ticket, 'payment_method': 'bank_transfer',
                'payment_type': 'interbank' if is_interbank else ('e-wallet' if is_ewallet else 'bank_transfer'),
                'amount': amount, 'account_number': account, 'bank_name': bank.upper() if bank else '',
                'player_name': name, 'username': username, 'is_ewallet': is_ewallet, 'is_interbank': is_interbank,
                'target_bank': bank if (is_interbank or is_ewallet) else None,
            }
            # ✅ Use the REAL created time if provided, otherwise fallback to now
            created_str = str(created_time).strip() if created_time else ""
            if created_str:
                parsed = self.parse_date(created_str)
                ts = parsed.timestamp() if parsed != datetime.datetime.min else time.time()
            else:
                created_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                ts = time.time()

            row_data = [
                len(self.all_data) + 1, ticket, 'MANUAL', username, bank.upper() if bank else '', account, name, 'IDR', 'MANUAL', amount,
                datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'PENDING', '', '', '',
                f'Queued via {"bulk" if username == "BULK" else "manual"} entry', datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            ]

            # ✅ Atomic duplicate check + enqueue, guarded by processing_lock ONLY.
            # We deliberately do NOT nest this inside `with data_lock:` — the
            # DeviceProcessor loop takes processing_lock first and calls into
            # update_ticket_status() (which takes data_lock) WHILE still holding
            # processing_lock. If this function took data_lock first and
            # processing_lock second, two threads could deadlock on the reversed
            # lock order. Keeping processing_lock as the only lock held here
            # avoids that entirely, and it's still sufficient: the membership
            # check and the queue.put()/queued_tickets.add() happen as one
            # unbroken critical section, so no other caller can slip a duplicate
            # in between the check and the enqueue.
            with processing_lock:
                if ticket in self.processed_tickets:
                    return {'success': False, 'error': f'Ticket {ticket} already processed'}
                if ticket in self.removed_tickets or ticket in removed_tickets:
                    return {'success': False, 'error': f'Ticket {ticket} was removed'}
                if ticket in self.queued_tickets or ticket in processing_tickets:
                    return {'success': False, 'error': f'Ticket {ticket} already queued'}

                with _priority_lock:
                    _priority_counter += 1
                    cnt = _priority_counter
                    processing_queue.put((ts, cnt, tx))
                self.queued_tickets.add(ticket)
                self.existing_tickets.add(ticket)

            # ✅ data_lock is taken separately, AFTER processing_lock has already
            # been released above — never nested with it — purely to append the
            # row for the UI/CSV view. This keeps lock acquisition strictly
            # sequential instead of nested, matching how the rest of the file
            # uses these two locks independently.
            with data_lock:
                self.all_data.append(row_data)

            self.log_message(f"✅ Manual tx {ticket} [{username}] queued", "success")
            return {'success': True, 'ticket': ticket}
        except Exception as e:
            self.log_message(f"❌ Manual tx error: {e}", "error")
            return {'success': False, 'error': str(e)}

    # ══════════════════════════════════════════════════════════════════════════
    # DEVICE PROCESSORS
    # ══════════════════════════════════════════════════════════════════════════
    def start_device_processors(self):
        self.stop_queue_processing = False
        for i in range(1, 7):
            proc = DeviceProcessor(self, f'Device{i}')
            self.device_processors.append(proc)
            t = threading.Thread(target=proc.process_queue_for_device, daemon=True, name=f"DeviceProcessor-{i}")
            t.start()
            self.device_threads.append(t)
        self.log_message("🚀 Started 6 device processors", "success")

    def remove_ticket_from_processing(self, ticket_number):
        if not ticket_number: return
        removed_tickets.add(ticket_number); processing_tickets.discard(ticket_number)
        self.processed_tickets.discard(ticket_number); self.queued_tickets.discard(ticket_number)
        self.removed_tickets.add(ticket_number)
        for store in [active_processes, active_popups]:
            task = store.pop(ticket_number, None)
            if task:
                try: task.stop_automation()
                except Exception: pass
        self.log_message(f"🗑️ Ticket {ticket_number} removed", "success")

    # ══════════════════════════════════════════════════════════════════════════
    # DEVICE ROUTING
    # ══════════════════════════════════════════════════════════════════════════
    def find_available_device_for_transaction(self, transaction_data, preferred_device=None):
        # ✅ Undo any earlier →interbank fallback (ticket may be re-queued and
        # its own flow (e-wallet / bank transfer) could be configured by now)
        transaction_data.pop('ewallet_fallback', None)
        _orig = transaction_data.pop('interbank_fallback_orig', None)
        if _orig:
            transaction_data.update(_orig)

        payment_method = transaction_data.get('payment_method', '').lower()
        payment_type = transaction_data.get('payment_type', '').lower()
        bank_name = transaction_data.get('bank_name', '').lower()
        is_ewallet = self.is_ewallet_transaction(payment_method, payment_type, bank_name)
        is_interbank = self.is_interbank_transaction(payment_method, payment_type, bank_name)

        with processing_lock:
            target_bank = None
            if 'bca' in bank_name: target_bank = 'BCA'
            elif 'bni' in bank_name: target_bank = 'BNI'
            elif 'bri' in bank_name: target_bank = 'BRI'
            elif 'mandiri' in bank_name or 'mdr' in bank_name: target_bank = 'MDR'
            elif 'danamon' in bank_name or 'dnm' in bank_name: target_bank = 'DNM'

            order = [f'Device{i}' for i in range(1, 7)]
            if is_ewallet:
                # 1) Normal e-wallet routing
                for dname in order:
                    device = available_devices[dname]
                    if not device['ip']: continue
                    for bank in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                        bc = device['banks'].get(bank)
                        if bc and bc['enabled'] and not bc['busy'] and bc['ewallet']:
                            return self.prepare_device_info(dname, bank, device)

                # 2) Is E-Wallet ON anywhere? Then just wait for it to free up.
                ewallet_configured = any(
                    available_devices[d]['ip'] and bc['enabled'] and bc['ewallet']
                    for d in order
                    for bc in available_devices[d]['banks'].values()
                )
                if ewallet_configured:
                    return None

                # 3) E-Wallet is OFF everywhere → fall back to the Interbank flow
                return self._route_via_interbank_fallback(transaction_data, order, bank_name, "E-wallet OFF")

            elif is_interbank:
                for dname in order:
                    device = available_devices[dname]
                    if not device['ip']: continue
                    for bank in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                        bc = device['banks'].get(bank)
                        if bc and bc['enabled'] and not bc['busy'] and bc['interbank']:
                            return self.prepare_device_info(dname, bank, device)
                return None
            else:
                if not target_bank:
                    self.log_message(f"❌ Unrecognized bank: {bank_name}", "error")
                    return None
                for dname in order:
                    device = available_devices[dname]
                    if not device['ip']: continue
                    bc = device['banks'].get(target_bank)
                    if bc and bc['enabled'] and not bc['busy']:
                        return self.prepare_device_info(dname, target_bank, device)

                # 2) Is this bank enabled on any device? Then just wait for it to free up.
                own_configured = any(
                    available_devices[d]['ip']
                    and available_devices[d]['banks'].get(target_bank)
                    and available_devices[d]['banks'][target_bank]['enabled']
                    for d in order
                )
                if own_configured:
                    return None

                # 3) This bank is not enabled on ANY device → fall back to Interbank flow
                return self._route_via_interbank_fallback(transaction_data, order, bank_name, f"{target_bank} not enabled")

    def _route_via_interbank_fallback(self, transaction_data, order, bank_name, reason):
        """Pick a free Interbank-enabled device slot and flip the ticket to the
        interbank flow. Original flags are saved so a re-queue can undo it.
        Must be called while holding processing_lock."""
        for dname in order:
            device = available_devices[dname]
            if not device['ip']: continue
            for bank in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                bc = device['banks'].get(bank)
                if bc and bc['enabled'] and not bc['busy'] and bc['interbank']:
                    info = self.prepare_device_info(dname, bank, device)
                    if info:
                        transaction_data['interbank_fallback_orig'] = {
                            'is_ewallet': transaction_data.get('is_ewallet', False),
                            'is_interbank': transaction_data.get('is_interbank', False),
                            'payment_type': transaction_data.get('payment_type', ''),
                        }
                        transaction_data['is_ewallet'] = False
                        transaction_data['is_interbank'] = True
                        transaction_data['payment_type'] = 'interbank'
                        self.log_message(
                            f"🔀 {reason} → routing {transaction_data.get('ticket_number')} "
                            f"({bank_name}) via Interbank on {dname}/{bank}", "info")
                        return info
        return None

    def prepare_device_info(self, device_name, target_bank, device):
        bank_class_map = {
            ('Device1', 'BCA'): 'BCABank',
            **{(f'Device{i}', 'BCA'): 'BCABank2' for i in range(2, 7)},
            **{(f'Device{i}', 'BNI'): 'BNIBank' for i in range(1, 7)},
            **{(f'Device{i}', 'BRI'): 'BRIBank' for i in range(1, 7)},
            **{(f'Device{i}', 'MDR'): 'MandiriBank' for i in range(1, 7)},
            **{(f'Device{i}', 'DNM'): 'DNMbank' for i in range(1, 7)},
        }
        bank_class_name = bank_class_map.get((device_name, target_bank))
        if not bank_class_name:
            self.log_message(f"❌ No bank mapping for {device_name}/{target_bank}", "error")
            return None
        bc = device['banks'][target_bank]
        password = (bc.get('password') or '').strip() or None
        pin = (bc.get('pin') or '').strip() or None
        return {
            'device_name': device_name, 'bank_class_name': bank_class_name,
            'ip': device['ip'], 'password': password, 'pin': pin, 'bank_type': target_bank,
        }

    def _get_bank_instance(self, device_name, bank_type, bank_class_name, bank_ip, password, pin, task):
        """
        Return the cached bank-automation object for this (device, bank)
        slot, reusing its live device connection (self.d) so
        login_sequence()'s home-menu fast-path can actually skip the
        relogin. Falls back to building a fresh instance if none exists
        yet, or if the bank module was hot-reloaded (class identity
        changed via bank_loader).
        """
        key = (device_name, bank_type)
        with self.bank_instances_lock:
            BankClass = bank_loader.get_bank_class(bank_class_name)
            cached = self.bank_instances.get(key)
            if cached is not None and cached.__class__ is BankClass:
                # ✅ FIX: Detect if IP, Password, or PIN changed in the UI
                old_ip = getattr(cached, 'device_ip', None)
                old_pwd = getattr(cached, 'default_password', None) or getattr(cached, 'password', None)
                old_pin = getattr(cached, 'default_pin', None)
                
                ip_changed = (old_ip != bank_ip)
                pwd_changed = (bool(password) and old_pwd != password) or (bool(pin) and old_pin != pin)
                
                # Point it at THIS ticket's task so status updates/logging
                # go to the right place — everything else (self.d, profile,
                # login state) carries over from the previous ticket.
                cached.manager = task
                cached.device_ip = bank_ip
                if hasattr(cached, 'password') and password:
                    cached.password = password
                if hasattr(cached, 'default_password') and password:
                    cached.default_password = password
                if hasattr(cached, 'default_pin') and pin:
                    cached.default_pin = pin
                    
                # ✅ CRITICAL: If the IP or Password changed, the old uiautomator2 
                # connection is now pointing to the wrong phone (or a dead IP).
                # We MUST kill it so login_sequence() is forced to reconnect.
                if ip_changed or pwd_changed:
                    self.log_message(
                        f"🔄 Config changed for {self.get_device_label(device_name, bank_type)}/{bank_type} "
                        f"(IP: {old_ip} → {bank_ip}) — forcing reconnect", 
                        "warning"
                    )
                    try:
                        if hasattr(cached, 'quit_device'):
                            cached.quit_device()
                        elif hasattr(cached, 'd') and cached.d:
                            cached.d.service.stop()
                            cached.d = None
                    except Exception as e:
                        self.log_message(f"⚠️ Disconnect old session failed: {e}", "warning")
                        
                return cached
                
            instance = BankClass(task, bank_ip)
            if password and hasattr(instance, 'default_password'):
                instance.default_password = password
            if pin and hasattr(instance, 'default_pin'):
                instance.default_pin = pin
            self.bank_instances[key] = instance
            return instance
        
    def process_with_device_simultaneous(self, transaction_data, device_name, bank_class_name, bank_ip, password=None, bank_type=None, pin=None):
        try:
            device_label = self.get_device_label(device_name, bank_type)
            ticket_number = str(transaction_data['ticket_number'])
            account_number = str(transaction_data['account_number'])
            amount = str(transaction_data['amount'])
            player_name = str(transaction_data['player_name'])
            is_ewallet = transaction_data['is_ewallet']
            is_interbank = transaction_data['is_interbank']
            target_bank = transaction_data.get('target_bank')
            
            with processing_lock:
                if ticket_number in self.processed_tickets:
                    self.log_message(f"⛔ {ticket_number} already processed — skipping", "warning")
                    return False
            
            self.log_message(f"🔍 Processing [{ticket_number}] | Device: {device_label}:{bank_ip} | Bank: {bank_type} | Acc: {account_number} | Amt: {amount} | Player: {player_name}", "info")
            task = BankAutomationTask(self, f"{device_label}:{bank_ip} ({bank_type})", ticket_number, account_number, amount, player_name, is_ewallet, is_interbank, target_bank, password)
            active_popups[ticket_number] = task
            adb_manager = ADBManager(self, bank_ip)
            task.set_adb_manager(adb_manager)
            
            try:
                current_bank = self._get_bank_instance(device_name, bank_type, bank_class_name, bank_ip, password, pin, task)
            except Exception as e:
                self.log_message(f"❌ Bank class load failed: {e}", "error")
                task.failed_automation(f"Bank module error: {e}")
                active_popups.pop(ticket_number, None)
                return False
            
            clean_amount = self.clean_amount_for_bank(amount)
            try:
                success = False
                if is_ewallet:
                    ewallet_type = self.determine_ewallet_type(transaction_data.get('bank_name', ''), account_number)
                    task.update_status(f"🔧 E-Wallet → {ewallet_type} via {device_label}")
                    if not hasattr(current_bank, 'ewallet_transfer_flow'):
                        task.failed_automation("E-wallet not supported")
                        return False
                    try: current_bank.login_sequence()
                    except Exception: pass
                    success = current_bank.ewallet_transfer_flow(account_number, clean_amount, ewallet_type, player_name=player_name, ticket_number=ticket_number)
                elif is_interbank:
                    target_bank_name = self.get_bank_display_name(transaction_data.get('bank_name', ''))
                    task.update_status(f"🔧 Interbank → {target_bank_name} via {device_label}")
                    if not hasattr(current_bank, 'interbank_transfer_flow'):
                        task.failed_automation("Interbank not supported")
                        return False
                    try: current_bank.login_sequence()
                    except Exception: pass
                    bank_code = self.get_bank_code(transaction_data.get('bank_name', ''))
                    if not bank_code:
                        task.failed_automation(f"Could not determine target bank for '{transaction_data.get('bank_name')}'")
                        return False
                    success = current_bank.interbank_transfer_flow(account_number, clean_amount, bank_code, player_name=player_name, ticket_number=ticket_number)
                else:
                    task.update_status(f"🔧 Bank Transfer via {device_label} ({bank_type})")
                    try: current_bank.login_sequence()
                    except Exception: pass
                    success = current_bank.bank_transfer_flow(account_number, clean_amount, player_name=player_name, ticket_number=ticket_number)
                
                if success:
                    with processing_lock:
                        self.processed_tickets.add(ticket_number)
                        self.queued_tickets.discard(ticket_number)
                    task.complete_automation()
                    remark = f"✅ SUCCESS - {device_label} ({device_name}):{bank_ip} ({bank_type})"
                else:
                    with processing_lock:
                        self.queued_tickets.discard(ticket_number)
                        self.processed_tickets.add(ticket_number)   # ✅ NEW — failure is terminal too, blocks rescrape/queue_all
                    task.failed_automation("Transaction failed")
                    remark = f"❌ FAILED {device_label} ({device_name}):{bank_ip} ({bank_type})"

                # ✅ NEW — persist immediately so a crash/restart right after doesn't forget this ticket was handled
                try:
                    self.save_processed_tickets(self.processed_tickets)
                except Exception as e:
                    self.log_message(f"⚠️ Failed to persist processed_tickets after {ticket_number}: {e}", "warning")
                
                if hasattr(current_bank, 'last_screenshot') and current_bank.last_screenshot:
                    raw_ss = current_bank.last_screenshot
                    # ✅ VALIDATE ticket_number before saving screenshot
                    if ticket_number and ticket_number not in ('None', 'null', '', 'undefined'):
                        # ✅ Bank modules (e.g. bca_bank2.py) save to "screenshots/<subfolder>/file.png"
                        # relative to CWD — that matches self.transaction_screenshot_dir, NOT
                        # self.screenshot_dir ("banks/screenshots"). Computing relpath against the
                        # wrong base folder was dropping the subfolder (e.g. "Rscreenshots/") and
                        # storing just the bare filename, which then 404'd when served.
                        try:
                            rel_path = os.path.relpath(raw_ss, self.transaction_screenshot_dir)
                            rel_path = rel_path.replace('\\', '/')
                            if rel_path.startswith('..'):
                                # Genuinely outside both known screenshot roots — try screenshot_dir next
                                try:
                                    rel_path = os.path.relpath(raw_ss, self.screenshot_dir)
                                    rel_path = rel_path.replace('\\', '/')
                                    if rel_path.startswith('..'):
                                        rel_path = os.path.basename(raw_ss)
                                except Exception:
                                    rel_path = os.path.basename(raw_ss)
                        except Exception:
                            rel_path = os.path.basename(raw_ss)
                        self.screenshots[ticket_number] = rel_path
                        threading.Thread(target=self._save_screenshots_map, daemon=True, name="ss-persist").start()
                        self.log_message(f"📸 Screenshot saved for {ticket_number}: {rel_path}", "success")
                    else:
                        self.log_message(f"⚠️ Skipping screenshot save - invalid ticket_number: {ticket_number}", "warning")

                # ✅ NEW: pull the scraped balance straight off the bank instance —
                # bca_bank2.py runs in this same process, so this is just an
                # attribute read, no HTTP involved.
                if ticket_number and ticket_number not in ('None', 'null', '', 'undefined'):
                    bal_text = getattr(current_bank, 'last_balance', None)
                    bal_ss = getattr(current_bank, 'last_balance_screenshot', None)
                    if bal_text:
                        self.balances[ticket_number] = bal_text
                    if bal_ss:
                        try:
                            bal_rel = os.path.relpath(bal_ss, self.transaction_screenshot_dir)
                            bal_rel = bal_rel.replace('\\', '/')
                            if bal_rel.startswith('..'):
                                bal_rel = os.path.basename(bal_ss)
                        except Exception:
                            bal_rel = os.path.basename(bal_ss)
                        self.balance_screenshots[ticket_number] = bal_rel
                    if bal_text or bal_ss:
                        threading.Thread(target=self._save_balances_map, daemon=True, name="bal-persist").start()
                        self.log_message(f"💰 Balance captured for {ticket_number}: {bal_text}", "success")
                
                self._push_to_sheet(transaction_data, device_label, device_name, bank_type, ticket_number, amount, success)
                self.update_processed_by_remark(ticket_number, remark, success)
                active_popups.pop(ticket_number, None)
                return success
            except Exception as e:
                if getattr(task, 'stopped_by_user', False):
                    with processing_lock:
                        self.processed_tickets.add(ticket_number)
                        self.queued_tickets.discard(ticket_number)
                    self.update_processed_by_remark(ticket_number, f"CANCELLED {device_label} ({device_name}):{bank_ip} ({bank_type})", False, "cancelled")
                    try:
                        self.save_processed_tickets(self.processed_tickets)
                    except Exception as e2:
                        self.log_message(f"⚠️ Failed to persist processed_tickets after cancel {ticket_number}: {e2}", "warning")
                else:
                    task.failed_automation(str(e))
                    self._push_to_sheet(transaction_data, device_label, device_name, bank_type, ticket_number, amount, False, str(e)[:60])
                    self.update_processed_by_remark(ticket_number, f"❌ {device_label} ({device_name}):{bank_ip} ({bank_type}) ERROR: {str(e)[:50]}", False)
                active_popups.pop(ticket_number, None)
                return False
        except Exception as e:
            self.log_message(f"❌ Device {device_name} error: {e}", "error")
            active_popups.pop(transaction_data.get('ticket_number', ''), None)
            return False

    def _push_to_sheet(self, transaction_data, device_label, device_name, bank_type, ticket_number, amount, success, message=""):
        """Send the result to Google Sheet. Never raises, never blocks the bot."""
        try:
            import sheet_logger
            sheet_logger.log_withdrawal(
                _shared_config_path('sheet_config.json'),
                ticket=ticket_number,
                status='success' if success else 'failed',
                user=transaction_data.get('username', ''),
                name=transaction_data.get('player_name', ''),
                amount=self.clean_amount_for_bank(str(amount)),
                device_label=device_label, device_name=device_name, bank_type=bank_type,
                message=message, log=lambda m: self.log_message(m, "info"),
                is_interbank=bool(transaction_data.get('is_interbank', False)),
                is_ewallet=bool(transaction_data.get('is_ewallet', False)),
                bank_name=str(transaction_data.get('bank_name', '') or ''))
        except Exception as e:
            try: self.log_message(f"⚠️ Sheet push skipped: {e}", "warning")
            except Exception: pass

    def update_ticket_status(self, ticket_number, new_status):
        """Instantly update a ticket's status in memory and UI"""
        with data_lock:
            for row in self.all_data:
                if len(row) > 1 and str(row[1]) == str(ticket_number):
                    while len(row) < 17: row.append("")
                    row[11] = new_status.upper()
                    self.transaction_status[ticket_number] = new_status
                    break

    def update_processed_by_remark(self, ticket_number, processed_by_info, success=True, status_override=None):
        with data_lock:
            for row in self.all_data:
                if len(row) > 1 and str(row[1]) == str(ticket_number):
                    while len(row) < 16: row.append("")
                    if status_override == "cancelled":
                        status = "cancelled"
                        remark = f"⏸️ {processed_by_info}"
                        row[11] = "CANCELLED"
                    elif success:
                        status = "success"
                        remark = f"✅ {processed_by_info}"
                    else:
                        status = "failure"
                        remark = f"❌ {processed_by_info}"
                    row[15] = remark
                    self.transaction_status[ticket_number] = status
                    if status_override != "cancelled":
                        self.record_finish_time(ticket_number)
                    break

    # ══════════════════════════════════════════════════════════════════════════
    # QUEUE CONTROL
    # ══════════════════════════════════════════════════════════════════════════
    def toggle_queue_pause(self):
        global queue_paused, queue_pause_event
        if not queue_paused:
            queue_pause_event.clear()
            queue_paused = True
            self.log_message("⏸ Queue paused", "warning")
        else:
            queue_pause_event.set()
            queue_paused = False
            self.log_message("▶ Queue resumed", "success")

    def queue_all_pending(self) -> int:
        global _priority_counter
        added = 0
        with data_lock:
            # ✅ Sort descending so highest row numbers (bottom of HTML) come first
            snapshot = sorted(
                list(self.all_data),
                key=lambda r: -int(r[0]) if len(r) > 0 and str(r[0]).isdigit() else 0
            )
            for row in snapshot:
                if len(row) < 2: continue
                ticket = str(row[1])
                # ✅ Claim atomically under processing_lock — same gate as every
                # other enqueue path, so "Queue All" can't create a duplicate
                # queue entry for a ticket that a concurrent manual add / scrape
                # / retry just claimed.
                with processing_lock:
                    if (ticket in self.processed_tickets or ticket in self.removed_tickets or
                        ticket in removed_tickets or ticket in processing_tickets or ticket in self.queued_tickets):
                        continue
                    self.queued_tickets.add(ticket)
                tx = self.prepare_transaction_data(row)
                # ✅ INVERT the row number! Row 5 becomes -5, Row 1 becomes -1. Queue grabs -5 first!
                priority_score = self._queue_priority(row)
                with _priority_lock:
                    _priority_counter += 1
                    cnt = _priority_counter
                    processing_queue.put((priority_score, cnt, tx))
                added += 1
        self.log_message(f"🚀 Queued {added} pending transactions", "success")
        return added

    def remove_from_queue(self, ticket_number):
        self.removed_tickets.add(ticket_number); removed_tickets.add(ticket_number)
        self.queued_tickets.discard(ticket_number); processing_tickets.discard(ticket_number)
        task = active_popups.pop(ticket_number, None)
        if task:
            try: task.stop_automation()
            except Exception: pass

    def clear_processing_queue(self):
        global queue_paused, queue_pause_event
        was_paused = queue_paused
        if was_paused:
            queue_pause_event.set()
            queue_paused = False
        for ticket in list(active_popups.keys()):
            try: active_popups[ticket].stop_automation()
            except Exception: pass
        with data_lock:
            snapshot = list(self.all_data)
            for row in snapshot:
                if len(row) < 2: continue
                ticket = str(row[1])
                if ticket not in self.processed_tickets:
                    self.removed_tickets.add(ticket); removed_tickets.add(ticket)
                    self.queued_tickets.discard(ticket); processing_tickets.discard(ticket)
            try:
                while True:
                    processing_queue.get_nowait()
                    processing_queue.task_done()
            except queue.Empty: pass
        with data_lock:
            self.queued_tickets.clear()
        self.log_message("🗑️ Queue cleared", "success")
        if was_paused:
            queue_pause_event.clear()
            queue_paused = True

    # ══════════════════════════════════════════════════════════════════════════
    # DEVICE CONFIG
    # ══════════════════════════════════════════════════════════════════════════
    def save_phone_ips(self):
        data = {}
        for d in range(1, 7):
            dn = f'Device{d}'
            data[f'{dn}_IP'] = self.device_config[dn]['ip']
            data[f'{dn}_Name'] = self.device_config[dn].get('name', '')
            for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                data[f'{dn}_{b}_Enabled'] = self.device_config[dn]['banks'][b]['enabled']
                data[f'{dn}_{b}_Ewallet'] = self.device_config[dn]['banks'][b]['ewallet']
                data[f'{dn}_{b}_Interbank'] = self.device_config[dn]['banks'][b]['interbank']
                data[f'{dn}_{b}_Name'] = self.device_config[dn]['banks'][b].get('name', '')
                data[f'{dn}_{b}_Password'] = self.device_config[dn]['banks'][b].get('password', '')
                data[f'{dn}_{b}_Pin'] = self.device_config[dn]['banks'][b].get('pin', '')
        try:
            path = self._get_data_path('phone_ips.json')
            with open(path, 'w', encoding='utf-8') as f: json.dump(data, f, indent=2)
            self.log_message(f"✅ Config saved to {path}", "success")
        except Exception as e:
            self.log_message(f"❌ Save failed: {e}", "error")

    def load_saved_ips(self):
        try:
            path = self._get_data_path('phone_ips.json')
            if not os.path.exists(path): path = _shared_config_path('phone_ips.json')
            with open(path, 'r', encoding='utf-8-sig') as f: data = json.load(f)
            for d in range(1, 7):
                dn = f'Device{d}'
                self.device_config[dn]['ip'] = str(data.get(f'{dn}_IP', '')).strip()
                self.device_config[dn]['name'] = str(data.get(f'{dn}_Name', '')).strip()
                for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                    self.device_config[dn]['banks'][b]['enabled'] = data.get(f'{dn}_{b}_Enabled', False)
                    self.device_config[dn]['banks'][b]['ewallet'] = data.get(f'{dn}_{b}_Ewallet', False)
                    self.device_config[dn]['banks'][b]['interbank'] = data.get(f'{dn}_{b}_Interbank', False)
                    self.device_config[dn]['banks'][b]['name'] = str(data.get(f'{dn}_{b}_Name', '')).strip()
                    pw = data.get(f'{dn}_{b}_Password')
                    if pw is None and b == 'BRI': pw = data.get(f'{dn}_BRI_Password')
                    if pw is None: pw = 'Bb789789' if b == 'BRI' else ''
                    self.device_config[dn]['banks'][b]['password'] = str(pw)
                    self.device_config[dn]['banks'][b]['pin'] = str(data.get(f'{dn}_{b}_Pin', '') or '')
            self.log_message("✅ Config loaded from phone_ips.json", "success")
            self.update_available_devices()
        except FileNotFoundError:
            self.log_message("ℹ️ No saved config (phone_ips.json)", "info")
        except Exception as e:
            self.log_message(f"⚠️ Config load error: {e}", "warning")

    def update_available_devices(self):
        with processing_lock:
            for d in range(1, 7):
                dn = f'Device{d}'
                ip = self.device_config[dn]['ip']
                available_devices[dn]['ip'] = ip if ip else None
                for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                    cfg = self.device_config[dn]['banks'][b]
                    available_devices[dn]['banks'][b].update({
                        'enabled': cfg['enabled'], 'ewallet': cfg['ewallet'], 'interbank': cfg['interbank'],
                    })
                    available_devices[dn]['banks'][b]['password'] = cfg.get('password', '')
                    available_devices[dn]['banks'][b]['pin'] = cfg.get('pin', '')
        self.log_message("✅ Device configs updated", "success")

    # ── SHARED device config (one phone_ips.json for every flow) ───────────
    def _shared_phone_ips_path(self) -> str:
        return SHARED_DEVICE_CONFIG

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
        self.log_message("📱 Scanning for ADB devices…", "info")
        try:
            si, cf = None, 0
            if sys.platform == 'win32':
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True, timeout=10, startupinfo=si, creationflags=cf)
            output = result.stdout if result.returncode == 0 else result.stderr
            self.log_message(output, "info")
            return output
        except Exception as e:
            msg = f"ADB scan error: {e}"
            self.log_message(msg, "error")
            return msg

    def _check_device_overlap(self):
        """Cross-checks checker_config['device_ip'] against every enabled
        Device1-6 IP. Overlap is ALLOWED (the lock file makes it safe) but
        should never be silent — an accidental match means the checker and
        bank automation will serialize on one phone instead of running in
        parallel, which is easy to miss since nothing actually errors out."""
        checker_ip = (checker_config.get("device_ip") or "").strip()
        if not checker_ip:
            self.log_message("ℹ️ No checker device configured — nothing to cross-check.", "info")
            return

        overlapping = []
        for dn, info in self.device_config.items():
            ip = (info.get("ip") or "").strip()
            if ip and ip == checker_ip:
                enabled_banks = [b for b, bc in info["banks"].items() if bc.get("enabled")]
                if enabled_banks:
                    label = self.get_device_label(dn)
                    overlapping.append(f"{label} ({', '.join(enabled_banks)})")

        if overlapping:
            self.log_message(
                f"⚠️ SHARED DEVICE: checker device {checker_ip} is ALSO configured "
                f"for bank automation on: {', '.join(overlapping)}. Locking makes this "
                f"safe, but the checker and Mpobot will compete for this one phone and "
                f"slow each other down. If this wasn't intentional, fix the IP in either "
                f"phone_ips.json or checker_config.json.",
                "warning"
            )
        else:
            self.log_message(
                f"✅ Checker device ({checker_ip}) is separate from all Device1–6 IPs — no contention.",
                "info"
            )

    # ══════════════════════════════════════════════════════════════════════════
    # DATA PERSISTENCE
    # ══════════════════════════════════════════════════════════════════════════
    def load_existing_data(self):
        if not PANDAS_AVAILABLE:
            self.log_message("⚠️ pandas not available — skipping CSV load", "warning")
            return
        try:
            csv_path = self._get_data_path("withdrawal_monitoring.csv")
            if not os.path.exists(csv_path):
                self.log_message("ℹ️ No existing CSV (starting fresh)", "info")
                return
            df = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
            if df.empty:
                self.log_message("⚠️ CSV file is empty", "warning")
                return
            expected_cols = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]
            for col in expected_cols:
                if col not in df.columns: df[col] = ''
            df = df[expected_cols]
            with data_lock:
                self.all_data = []
                for _, row in df.iterrows():
                    row_list = [str(val).strip() if pd.notna(val) and str(val).strip() != 'nan' else '' for val in row.values]
                    while len(row_list) < 17: row_list.append('')
                    self.all_data.append(row_list[:17])
                self.existing_tickets = set()
                for row in self.all_data:
                    if len(row) < 2: continue
                    ticket = str(row[1]).strip()
                    if not ticket or ticket == 'nan': continue
                    self.existing_tickets.add(ticket)
                    status = str(row[11]).strip().upper() if len(row) > 11 else ''
                    if status in ('SUCCESS', 'PROCESSED', 'APPROVED', 'COMPLETED'):
                        self.processed_tickets.add(ticket)
                        self.transaction_status[ticket] = 'success'
                    elif status == 'FAILURE':
                        self.processed_tickets.add(ticket)          # ✅ NEW — still blocked from auto-rescrape/queue_all
                        self.transaction_status[ticket] = 'failure'  # but UI still shows it as failed, not success
                    elif status in ('REMOVED', 'CANCELLED', 'CANCELED'):
                        self.removed_tickets.add(ticket)
                        removed_tickets.add(ticket)
            self.log_message(f"✅ Loaded {len(self.all_data)} records from CSV", "success")
        except pd.errors.EmptyDataError:
            self.log_message("⚠️ CSV empty or corrupted", "warning")
        except Exception as e:
            self.log_message(f"❌ load_existing_data: {e}", "error")
            with data_lock: self.all_data = []

    # ══════════════════════════════════════════════════════════════════════════
    # MONITORING / SCRAPING
    # ══════════════════════════════════════════════════════════════════════════
    def connect_to_browser(self):
        if not SELENIUM_AVAILABLE:
            self.log_message("❌ selenium not installed", "error")
            return False
        if self._is_port_free(self.chrome_debug_port):
            self.log_message("ℹ️ Chrome not running. Launching...", "info")
            if not self.open_browser():
                return False
        try:
            if not self.driver:
                self.log_message("🔌 Attaching Selenium to Chrome...", "info")
                opts = Options()
                opts.add_experimental_option("debuggerAddress", f"127.0.0.1:{self.chrome_debug_port}")
                self.driver = webdriver.Chrome(options=opts)
            LIST_URL = WITHDRAW_LIST_MATCH
            found_handle = None
            for handle in self.driver.window_handles:
                try:
                    self.driver.switch_to.window(handle)
                    url = self.driver.current_url or ""
                    if LIST_URL in url:
                        found_handle = handle
                        self.log_message("✅ Found withdraw/list tab.", "success")
                        break
                except Exception:
                    continue
            if found_handle is None:
                self.log_message("ℹ️ withdraw/list tab not found — navigating existing tab instead of opening a new one.", "info")
                try:
                    # ✅ Reuse the first available tab instead of window.open()-ing a new one
                    self.driver.switch_to.window(self.driver.window_handles[0])
                except Exception:
                    pass
                self.driver.get(self.target_url)
                self.wait_for_page_load(timeout=15)
                self._dismiss_announcement_popup()  # ← Dismiss any announcement popups
                self.log_message("✅ Navigated existing tab to withdraw/list.", "success")
            self._withdraw_list_handle = self.driver.current_window_handle
            self.log_message("✅ Connected — withdraw/list tab locked in.", "success")
            return True
        except Exception as e:
            self.log_message(f"❌ Browser connection failed: {e}", "error")
            self.driver = None
            return False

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

    def _ensure_on_withdraw_list_tab(self):
        if not self.driver:
            return False
        try:
            LIST_URL = WITHDRAW_LIST_MATCH
            if hasattr(self, '_withdraw_list_handle') and self._withdraw_list_handle:
                try:
                    # Only switch (which raises/focuses the window) if we
                    # aren't already there — stops it from popping to the
                    # front every 5-8s when nothing actually changed.
                    if self.driver.current_window_handle != self._withdraw_list_handle:
                        self.driver.switch_to.window(self._withdraw_list_handle)
                    url = self.driver.current_url or ""
                    if LIST_URL in url:
                        return True
                except Exception:
                    pass
            for handle in self.driver.window_handles:
                try:
                    if self.driver.current_window_handle != handle:
                        self.driver.switch_to.window(handle)
                    url = self.driver.current_url or ""
                    if LIST_URL in url:
                        self._withdraw_list_handle = handle
                        return True
                except Exception:
                    continue
            return False
        except Exception:
            return False

    def start_monitoring(self):
        if not self.connect_to_browser():
            self.log_message("❌ Cannot start monitoring — browser not connected", "error")
            return
        self.is_monitoring = True
        # Health check Google Sheet connection on startup
        try:
            import sheet_logger
            sheet_logger.validate_connection(_shared_config_path('sheet_config.json'), 
                                            log=lambda m: self.log_message(m, "info"))
        except Exception as e:
            self.log_message(f"⚠️  Sheet health check skipped: {e}", "warning")
        self.log_message("🚀 Monitoring started", "success")
        self.monitoring_loop()

    def stop_monitoring(self):
        self.is_monitoring = False
        self.current_collection_running = False
        self.initial_refresh_done = False
        self.baseline_scrape_done = False   # ✅ NEW
        self.log_message("⏹ Monitoring stopped", "info")
        try:
            if self.driver: self.driver.execute_script("window.stop();")
        except Exception: pass

    def monitoring_loop(self):
        count = 0
        fails = 0
        MAX_FAILS = 3   # don't die on one bad scan: retry, then stop WITH a clear log line
        while self.is_monitoring:
            count += 1
            self.current_collection_running = True
            if not self.baseline_scrape_done:
                ok = self.run_baseline_collection()
                if ok:
                    self.baseline_scrape_done = True
            else:
                ok = self.run_single_collection_threaded(count)
            self.current_collection_running = False
            if not self.is_monitoring: break
            if not ok:
                fails += 1
                if fails >= MAX_FAILS:
                    self.log_message(f"⏹ Monitoring STOPPED: {fails} scans failed in a row (check Chrome tab / withdraw list page)", "error")
                    self.is_monitoring = False
                    break
                self.log_message(f"⚠️ Scan failed ({fails}/{MAX_FAILS}) — retrying…", "warning")
                time.sleep(3)
                continue
            fails = 0
            time.sleep(random.uniform(5.0, 8.0))  # ← pause between search clicks

    def run_single_collection_threaded(self, count):
        try:
            if not self.is_monitoring: return False
            success, records, _ = self.run_single_collection_manual(count)
            if success: self.log_message(f"✅ Collection {count}: {records} records", "success")
            # failed collections are no longer logged (only successes)
            return self.is_monitoring
        except Exception as e:
            self.log_message(f"❌ Collection error: {e}", "error")
            return self.is_monitoring

    def run_baseline_collection(self):
        """
        First pass after monitoring starts. Scrapes the current withdraw
        list and marks every ticket found as 'seen' (added to
        processed_tickets/existing_tickets) WITHOUT queuing or processing
        any of them. Prevents a flood of pre-existing withdrawal tickets
        from being auto-processed the instant monitoring turns on — only
        tickets that appear on later scrapes (i.e. genuinely new ones)
        ever get queued.
        """
        if not self.is_monitoring:
            return False
        self.log_message("🧭 Baseline scan — marking existing tickets as seen (not queuing)…", "info")
        try:
            if not self.driver:
                if not self.connect_to_browser():
                    return False
            if not self._ensure_on_withdraw_list_tab():
                self.log_message("⚠️ withdraw/list tab gone — reconnecting...", "warning")
                self.driver = None
                if not self.connect_to_browser():
                    return False

            if not self.initial_refresh_done:
                self.log_message("🔄 First run — refreshing page…", "info")
                try:
                    self.driver.refresh()
                    self.wait_for_page_load(timeout=10)
                    self.initial_refresh_done = True
                except Exception:
                    pass

            if not self.is_monitoring:
                return False

            if self.click_search_button_manual(self.driver):
                time.sleep(self.wait_after_click)
                ct = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                headers, rows, new_tickets = self.scrape_table_data_manual(self.driver, ct)
                if headers and rows:
                    with data_lock:
                        self.all_data.extend(rows)
                        self.existing_tickets.update(new_tickets)
                    with processing_lock:
                        for t in new_tickets:
                            # ✅ Mark seen so future scrapes never treat these as
                            # "new" — but never touch processing_queue/queued_tickets.
                            self.processed_tickets.add(t)
                    for row in rows:
                        if len(row) > 1:
                            self.transaction_status[str(row[1])] = 'baseline'
                    try:
                        self.save_processed_tickets(self.processed_tickets)
                    except Exception as e:
                        self.log_message(f"⚠️ Failed to persist baseline tickets: {e}", "warning")
                    self.collection_count += 1
                    self.successful_collections += 1
                    self.log_message(
                        f"✅ Baseline scan: {len(rows)} existing ticket(s) marked as seen, none queued",
                        "success"
                    )
                    return True
                self.log_message("ℹ️ Baseline scan: no rows found", "info")
                return True
            return False
        except Exception as e:
            self.log_message(f"❌ Baseline scan error: {e}", "error")
            try:
                self.driver.refresh()
                self.wait_for_page_load(timeout=5)
            except Exception:
                pass
            return False

    def run_single_collection_manual(self, collection_count=1):
        global _priority_counter
        if not self.is_monitoring: return False, 0, 0
        try:
            if not self.driver:
                if not self.connect_to_browser(): return False, 0, 0
            if not self._ensure_on_withdraw_list_tab():
                self.log_message("⚠️ withdraw/list tab gone — reconnecting...", "warning")
                self.driver = None
                if not self.connect_to_browser(): return False, 0, 0
            
            if not self.initial_refresh_done:
                self.log_message("🔄 First run — refreshing page…", "info")
                try:
                    self.driver.refresh()
                    self.wait_for_page_load(timeout=10)
                    self.initial_refresh_done = True
                except Exception: pass
            
            if not self.is_monitoring: return False, 0, 0
            if self.click_search_button_manual(self.driver):
                time.sleep(self.wait_after_click)
                ct = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                headers, rows, new_tickets = self.scrape_table_data_manual(self.driver, ct)
                if headers and rows:
                    # ✅ Sort descending (highest row numbers first)
                    rows_sorted = [list(r) for r in sorted(rows, key=lambda x: -int(x[0]) if len(x) > 0 and str(x[0]).isdigit() else 0)]
                    queued_count = 0
                    with data_lock:
                        self.all_data.extend(rows_sorted)
                        self.existing_tickets.update(new_tickets)
                        for row in rows_sorted:
                            ticket = str(row[1]).strip()
                            # ✅ Claim atomically under processing_lock — same gate as
                            # every other enqueue path, so a scrape and a manual/bulk
                            # add for the same ticket can never both succeed.
                            with processing_lock:
                                if (ticket in self.processed_tickets or ticket in self.queued_tickets
                                        or ticket in removed_tickets or ticket in processing_tickets):
                                    continue
                                self.queued_tickets.add(ticket)
                            tx = self.prepare_transaction_data(row)
                            # ✅ INVERT priority so Bottom of HTML (Row 5) processes before Top (Row 1)
                            priority_score = self._queue_priority(row)
                            with _priority_lock:
                                _priority_counter += 1
                                cnt = _priority_counter
                                processing_queue.put((priority_score, cnt, tx))
                                queued_count += 1
                    self.collection_count += 1; self.successful_collections += 1; self.total_new_records += len(rows)
                    self.log_message(f"✅ Collection {collection_count}: {len(rows)} scraped, {queued_count} queued", "success")
                    return True, len(rows), len(new_tickets)
                return False, 0, 0
            return False, 0, 0
        except Exception as e:
            self.log_message(f"❌ Collection error: {e}", "error")
            try:
                self.driver.refresh()
                self.wait_for_page_load(timeout=5)
            except Exception: pass
            return False, 0, 0

    def run_single_collection_direct_manual(self):
        global _priority_counter
        try:
            if not self.driver:
                if not self.connect_to_browser(): return
            if not self._ensure_on_withdraw_list_tab():
                self.log_message("⚠️ withdraw/list tab gone — reconnecting...", "warning")
                self.driver = None
                if not self.connect_to_browser(): return
            
            if not self.initial_refresh_done:
                self.log_message("🔄 First run — refreshing page…", "info")
                try:
                    self.driver.refresh()
                    self.wait_for_page_load(timeout=10)
                    self.initial_refresh_done = True
                except Exception: pass
            
            if self.click_search_button_manual(self.driver):
                time.sleep(self.wait_after_click)
                ct = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                headers, rows, new_tickets = self.scrape_table_data_manual(self.driver, ct)
                if headers and rows:
                    # ✅ Sort descending (highest row numbers first)
                    rows_sorted = [list(r) for r in sorted(rows, key=lambda x: -int(x[0]) if len(x) > 0 and str(x[0]).isdigit() else 0)]
                    queued_count = 0
                    with data_lock:
                        self.all_data.extend(rows_sorted)
                        self.existing_tickets.update(new_tickets)
                        for row in rows_sorted:
                            ticket = str(row[1]).strip()
                            # ✅ Claim atomically under processing_lock — same gate as
                            # every other enqueue path.
                            with processing_lock:
                                if (ticket in self.processed_tickets or ticket in self.queued_tickets
                                        or ticket in removed_tickets or ticket in processing_tickets):
                                    continue
                                self.queued_tickets.add(ticket)
                            tx = self.prepare_transaction_data(row)
                            # ✅ INVERT priority so Bottom of HTML (Row 5) processes before Top (Row 1)
                            priority_score = self._queue_priority(row)
                            with _priority_lock:
                                _priority_counter += 1
                                cnt = _priority_counter
                                processing_queue.put((priority_score, cnt, tx))
                                queued_count += 1
                    self.log_message(f"✅ Single scan: {len(rows)} scraped, {queued_count} queued", "success")
                else:
                    self.log_message("ℹ️ Single scan: no new records", "info")
        except Exception as e:
            self.log_message(f"❌ Single scan error: {e}", "error")

    def _wait_table_ready(self, driver, timeout=20):
        """Table exists, DataTables 'Processing...' is hidden and tbody has at least one row
        (data rows, or the single 'No data' row)."""
        cfg = _clean_markisa_table(getattr(self, "markisa_table", None))
        js = r"""
            var t = document.querySelector(arguments[0]) || document.querySelector(arguments[1]);
            if (!t || document.readyState === 'loading') return false;
            var p = document.querySelector('.dataTables_processing');
            if (p && window.getComputedStyle(p).display !== 'none') return false;
            return t.querySelectorAll(':scope > tbody > tr').length > 0;
        """
        WebDriverWait(driver, timeout).until(
            lambda d: d.execute_script(js, cfg["table_css"], cfg["table_fallback_css"]))

    def click_search_button_manual(self, driver):
        """Refresh = click sidebar 'Withdrawal History', wait for the table to load."""
        cfg = _clean_markisa_table(getattr(self, "markisa_table", None))
        for attempt in range(2):
            try:
                old_table = None
                try:
                    old_table = driver.find_element(By.CSS_SELECTOR, cfg["table_fallback_css"])
                except Exception:
                    pass

                try:
                    on_page = WITHDRAW_LIST_MATCH.lower() in (driver.current_url or "").lower()
                except Exception:
                    on_page = False

                if on_page and attempt == 0:
                    driver.refresh()                       # already on the history page -> plain reload
                    how = "page refresh"
                else:
                    driver.get(self.target_url)            # wrong page / retry -> go straight to the page
                    how = "direct URL"

                # the click reloads the page: wait for the old table to disappear, then the new one to fill
                if old_table is not None:
                    try:
                        WebDriverWait(driver, 6).until(EC.staleness_of(old_table))
                    except Exception:
                        pass
                self._wait_table_ready(driver, 20)

                if not getattr(self, "_search_method_logged", False):
                    self.log_message(f"🔎 Refreshing list via {how}", "info")
                    self._search_method_logged = True
                return True
            except Exception as e:
                if attempt == 0:
                    try:
                        driver.get(self.target_url)
                        time.sleep(2)
                    except Exception:
                        pass
                else:
                    self.log_message(f"❌ Refresh error: {e}", "error")
                    return False
        return False

    def extract_selected_columns_from_current_page(self, driver, processed_tickets):
        """Reads the Markisawin 'Withdrawal History' table and returns rows in the bot's
        17-column layout:  No | Ticket ID | Website | Username | Bank | Account Number |
        Account Name | Currency | Wallet(=Channel) | Amount | Created Time | Status |
        Processed Time | Admin | Notes(=Member Group) | Remark | Collection Time"""
        transactions, new_tickets = [], []
        cfg = _clean_markisa_table(getattr(self, "markisa_table", None))
        C = {k: cfg[k] - 1 for k in MARKISA_TABLE_COLUMN_KEYS}   # config is 1-based, JS cells[] is 0-based
        need = max([cfg["min_cells"]] + [C[k] + 1 for k in MARKISA_TABLE_COLUMN_KEYS])
        try:
            WebDriverWait(driver, 10).until(
                lambda d: d.find_elements(By.CSS_SELECTOR, cfg["table_css"])
                or d.find_elements(By.CSS_SELECTOR, cfg["table_fallback_css"])
            )
            tables = (driver.find_elements(By.CSS_SELECTOR, cfg["table_css"])
                      or driver.find_elements(By.CSS_SELECTOR, cfg["table_fallback_css"]))
            table = tables[0]

            # ONE JS call for the whole table (500 rows x 20 cells would be ~10k Selenium calls).
            # ':scope > tbody > tr' and ':scope > td' deliberately skip the nested
            # "Other Info" table that lives inside column 10 and would shift the columns.
            raw_rows = driver.execute_script(r"""
                const out = [];
                arguments[0].querySelectorAll(':scope > tbody > tr').forEach(function (tr) {
                    const tds = tr.querySelectorAll(':scope > td');
                    if (tds.length < %d) return;            // "No data available" / malformed row
                    out.push(Array.prototype.map.call(tds, function (td) {
                        return (td.textContent || '').replace(/\s+/g, ' ').trim();
                    }));
                });
                return out;
            """ % need, table) or []

            for i, cells in enumerate(raw_rows):
                try:
                    if len(cells) < need:
                        continue
                    ticket_id = cells[C["ticket"]].strip()
                    if not ticket_id:
                        continue
                    if (ticket_id in processed_tickets or ticket_id in self.existing_tickets or
                        ticket_id in self.processed_tickets or ticket_id in self.queued_tickets or
                        ticket_id in removed_tickets or ticket_id in processing_tickets):
                        continue

                    status = cells[C["status"]].strip()
                    channel = cells[C["channel"]].strip()
                    remark_text = cells[C["remark"]].strip()

                    if PROCESS_STATUSES and status.lower() not in PROCESS_STATUSES:
                        continue
                    if PROCESS_CHANNELS and channel.lower() not in PROCESS_CHANNELS:
                        continue
                    if PROCESS_REMARK and PROCESS_REMARK.lower() not in remark_text.lower():
                        continue

                    username = cells[C["member"]].strip()
                    amount = self.format_amount(cells[C["amount"]])
                    bank, account_number, account_name = self.transform_player_bank(cells[C["to_bank"]])

                    tx_data = [
                        cells[C["no"]], ticket_id, SITE_NAME, username,
                        bank, account_number, account_name, cells[C["currency"]],
                        channel, amount, cells[C["created"]], status,
                        cells[C["updated"]], cells[C["action_by"]], cells[C["group"]],
                        remark_text, datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    ]
                    transactions.append(tx_data)
                    new_tickets.append(ticket_id)
                    processed_tickets.add(ticket_id)
                    self.log_message(f"✅ Found: {ticket_id} | {amount} | {bank} {account_number}", "success")
                except Exception as e:
                    self.log_message(f"⚠️ Row {i + 1} error: {e}", "warning")
        except Exception as e:
            self.log_message(f"❌ Extraction error: {e}", "error")
        return transactions, new_tickets

    def scrape_table_data_manual(self, driver, collection_time):
        try:
            processed_tickets = self.load_processed_tickets()
            transactions, new_tickets = self.extract_selected_columns_from_current_page(driver, processed_tickets)
            if transactions:
                headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]
                # ✅ CRITICAL FIX: extract_selected_columns_from_current_page() mutates
                # the `processed_tickets` local set in-place, adding every freshly
                # scraped ticket_id to it (purely as within-page dedup). Passing THAT
                # polluted set into save_processed_tickets() was permanently marking
                # brand-new, never-processed tickets as "processed" the instant they
                # were scraped — before they ever reached the queue or a device. That's
                # why tickets showed bot_status='success' immediately after scraping.
                # Save self.processed_tickets (the true persisted state) instead.
                self.save_processed_tickets(self.processed_tickets)
                self.save_to_csv_manual(headers, transactions)
                return headers, transactions, set(t[1] for t in transactions)
            return [], [], set()
        except Exception as e:
            self.log_message(f"❌ Scrape error: {e}", "error")
            return [], [], set()

    def is_page_loaded(self):
        try: return self.driver.execute_script("return document.readyState") == "complete"
        except Exception: return False

    def wait_for_page_load(self, timeout=8):
        start = time.time()
        while time.time() - start < timeout:
            if self.is_page_loaded():
                time.sleep(3)
                return True
            time.sleep(1)
        return False

    # ══════════════════════════════════════════════════════════════════════════
    # HELPER UTILITIES
    # ══════════════════════════════════════════════════════════════════════════
    def parse_date(self, date_str):
        if not date_str: return datetime.datetime.min
        s = str(date_str).strip()
        for fmt in ["%d %b %Y %H:%M:%S", "%d %b %Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]:
            try: return datetime.datetime.strptime(s, fmt)
            except ValueError: continue
        return datetime.datetime.min

    def _queue_priority(self, row):
        """Priority for processing_queue (lowest value = processed first).
        OLDEST batch first (by Created Time), and inside the same batch the
        BOTTOM row (highest No.) first, because the site lists old at the
        bottom and new at the top. Row numbers restart at 1 on every scrape,
        so they are only used as a tie-breaker inside one timestamp."""
        try:
            row_num = int(row[0]) if len(row) > 0 and str(row[0]).isdigit() else 0
        except Exception:
            row_num = 0
        ts = 0.0
        try:
            created = self.parse_date(row[10]) if len(row) > 10 else datetime.datetime.min
            if created != datetime.datetime.min:
                ts = created.timestamp()
        except Exception:
            ts = 0.0
        if not ts:
            ts = time.time()
        # 0.0005s per row -> up to ~1000 rows still stay inside one second
        return ts - (row_num * 0.0005)

    def prepare_transaction_data(self, row_data):
        ticket = row_data[1] if len(row_data) > 1 else "Unknown"
        bank = row_data[4] if len(row_data) > 4 else ""
        account = row_data[5] if len(row_data) > 5 else ""
        name = row_data[6] if len(row_data) > 6 else ""
        amount = row_data[9] if len(row_data) > 9 else ""
        is_ewallet = self.is_ewallet_transaction("", "", bank)
        is_interbank = False
        target_bank = None
        if not is_ewallet:
            bl = (bank or '').lower()
            # ✅ FIX: these banks CONTAIN a main-bank name as substring
            # ("bcadigi" contains "bca") but are separate INTERBANK
            # destinations — check them FIRST so they never get
            # misrouted as regular BCA transfers.
            special_interbank = ["bcadigi", "digital"]
            if any(s in bl for s in special_interbank):
                is_interbank = True
                target_bank = self.get_bank_code(bank)
            else:
                main_banks = ["bca", "bni", "bri", "mandiri", "mdr"]
                is_interbank = not any(mb in bl for mb in main_banks) if bank else False
                target_bank = self.get_bank_code(bank)
        return {
            'ticket_number': ticket, 'payment_method': 'bank_transfer',
            'payment_type': 'interbank' if is_interbank else ('e-wallet' if is_ewallet else 'bank_transfer'),
            'amount': amount, 'account_number': account, 'bank_name': bank, 'player_name': name,
            'is_ewallet': is_ewallet, 'retry_count': 0, 'is_interbank': is_interbank, 'target_bank': target_bank,
        }

    def is_ewallet_transaction(self, payment_method, payment_type, bank_name):
        bl = (bank_name or '').lower()
        # ✅ FIX: "danamon" contains "dana" as a substring — exclude it explicitly
        # so Danamon bank transfers aren't misclassified as the "dana" e-wallet.
        if "danamon" in bl:
            return False
        ewallets = ["ovo", "dana", "gopay", "linkaja", "shopeepay", "sakuku"]
        if payment_method.lower() == "e-wallet" and payment_type.lower() == "mobile": return True
        for ew in ewallets:
            if ew in bl or ew in (payment_method or '').lower(): return True
        return False

    def is_interbank_transaction(self, payment_method, payment_type, bank_name):
        indicators = ["antar bank", "interbank", "bank lain", "other bank"]
        for ind in indicators:
            if ind in (payment_type or '').lower() or ind in (payment_method or '').lower(): return True
        if bank_name:
            configured = ["bca", "bni", "bri", "mandiri", "mdr"]
            if not any(b in bank_name.lower() for b in configured): return True
        return False

    def get_bank_code(self, bank_name):
        bl = (bank_name or '').lower().strip()
        if not bl:
            return None

        global bank_alias_map
        for find_text, replace_code in bank_alias_map.items():
            if find_text in bl:
                return replace_code

        # ✅ No alias matched — don't silently guess "bni" anymore.
        # Log it and pass the cleaned raw name through so the caller
        # can search for it instead of misrouting to the wrong bank.
        self.log_message(f"⚠️ No alias match for bank '{bank_name}' — using raw name for search", "warning")
        return re.sub(r'\s+', ' ', bank_name).strip().lower()

    def get_bank_display_name(self, bank_name):
        bl = (bank_name or '').lower()
        # ✅ Longest match wins — "bcadigi" beats "bca"
        best = None
        for code, name in self.interbank_supported_banks.items():
            if code in bl and (best is None or len(code) > len(best[0])):
                best = (code, name)
        return best[1] if best else bank_name

    def determine_ewallet_type(self, bank_name, account_number):
        bl = (bank_name or '').lower()
        # ✅ FIX: exclude Danamon before the "dana" substring check below
        if "danamon" in bl:
            return ""
        for ew in ["ovo", "dana", "gopay", "linkaja", "shopeepay", "sakuku"]:
            if ew in bl: return ew
        if "go-pay" in bl: return "gopay"
        if "link aja" in bl: return "linkaja"
        if "shopee" in bl: return "shopeepay"
        return "dana"

    def clean_amount_for_bank(self, amount_str):
        try:
            s = str(amount_str).strip().replace(',', '')
            return str(int(float(s)))
        except Exception:
            return re.sub(r'[^\d]', '', str(amount_str)) or "0"

    def format_amount(self, amount_str):
        try:
            s = str(amount_str).strip().replace(',', '')
            return f"{int(float(s)):,}"
        except Exception:
            return str(amount_str)

    def transform_player_bank(self, player_bank):
        """Splits the 'To Bank Account (Member)' cell into (bank, account_number, account_name).

        Markisawin format  : 'BANK BCA, 8611082568, roy fajar'
                             'DANA, 085721095201, iman soiman'
                             'BANK LAIN, 90410305281, Andi arya winandar BANK SMBC'  -> bank 'smbc'
        Legacy format      : 'BCA - 123456 - NAME'
        """
        try:
            raw = re.sub(r'\s+', ' ', str(player_bank or '')).strip()
            if not raw:
                return '', '', ''

            if ',' in raw:
                parts = [p.strip() for p in raw.split(',', 2)]
                while len(parts) < 3:
                    parts.append('')
                bank_raw, account_number, account_name = parts
                bank = re.sub(r'^bank\s+', '', bank_raw.lower()).strip()
                # "BANK LAIN" = other bank; the real bank is appended to the name: "... BANK SMBC"
                if bank in ('lain', 'lainnya', 'other'):
                    m = re.search(r'\s+bank\s+(.+)$', account_name, re.IGNORECASE)
                    if m:
                        bank = m.group(1).strip().lower()
                        account_name = account_name[:m.start()].strip()
                account_number = re.sub(r'[\s\-]', '', account_number)
                return bank, account_number, account_name

            # ---- legacy ' - ' format ----
            parts = raw.split(' - ')
            bank = ''
            account_number = ''
            account_name = ''
            for kw in ['bcadigi', 'bca', 'bni', 'bri', 'mandiri', 'mdr', 'danamon', 'permata']:
                if kw in raw.lower():
                    bank = kw
                    break
            numbers = re.findall(r'\d+', raw)
            if numbers:
                account_number = numbers[0]
            account_name = re.sub(r'\d+', '', raw).replace('-', '').replace(bank, '').strip()
            if len(parts) >= 3:
                bank, account_number, account_name = parts[0].strip().lower(), parts[1].strip(), parts[2].strip()
            elif len(parts) == 2:
                bank, account_number = parts[0].strip().lower(), parts[1].strip()
            return bank, account_number, account_name
        except Exception:
            return str(player_bank), "", ""

    def setup_csv_directory(self):
        try:
            os.makedirs(self.csv_output_dir, exist_ok=True)
            return True
        except Exception as e:
            self.log_message(f"❌ CSV dir error: {e}", "error")
            return False

    def load_processed_tickets(self):
        tickets = set()
        try:
            if os.path.exists(self.processed_tickets_file):
                with open(self.processed_tickets_file, 'r', encoding='utf-8') as f:
                    for line in f:
                        t = line.strip()
                        if t: tickets.add(t)
        except Exception as e:
            self.log_message(f"⚠️ Load tickets error: {e}", "warning")
        tickets.update(self.processed_tickets); tickets.update(self.existing_tickets)
        tickets.update(self.removed_tickets); tickets.update(removed_tickets)
        return tickets

    def save_processed_tickets(self, processed_tickets):
        """
        Merge-safe, atomic persist for processed_tickets.txt.

        ✅ ROBUSTNESS FIX: this used to be a blind overwrite with whatever
        set the caller passed in. scrape_table_data_manual() passes a LOCAL
        snapshot taken via load_processed_tickets() at the *start* of a
        scrape (which can take several seconds of Selenium work). If a
        ticket was removed via /api/ticket/remove or /api/tickets/remove-bulk
        while that scrape was still running, the removal endpoint would
        correctly persist the removal to disk — and then the scraper would
        finish and overwrite that file with its stale snapshot, silently
        un-removing the ticket and letting it get re-scraped/re-queued.

        Fix: treat every save as additive, never authoritative-overwrite.
        Re-read whatever is currently on disk, union it with the caller's
        set AND with the live self.processed_tickets (the true in-memory
        source of truth every removal/success/failure path mutates
        directly), then write that union back atomically (temp file +
        os.replace). Saves are now commutative — no matter what order two
        concurrent callers finish in, neither can erase a ticket the other
        already persisted.
        """
        with _processed_tickets_file_lock:
            try:
                on_disk = set()
                if os.path.exists(self.processed_tickets_file):
                    try:
                        with open(self.processed_tickets_file, 'r', encoding='utf-8') as f:
                            on_disk = {line.strip() for line in f if line.strip()}
                    except Exception as e:
                        self.log_message(f"⚠️ processed_tickets.txt read failed before merge: {e}", "warning")

                merged = on_disk | {str(t) for t in processed_tickets} | {str(t) for t in self.processed_tickets}

                import tempfile
                dir_name = os.path.dirname(os.path.abspath(self.processed_tickets_file)) or "."
                temp_path = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w", dir=dir_name, delete=False, encoding="utf-8", suffix=".tmp"
                    ) as f:
                        for t in sorted(merged):
                            f.write(t + '\n')
                        temp_path = f.name
                    os.replace(temp_path, self.processed_tickets_file)
                    temp_path = None
                finally:
                    if temp_path and os.path.exists(temp_path):
                        try: os.remove(temp_path)
                        except Exception: pass

                # Keep in-memory set in sync with what was just committed to disk
                self.processed_tickets.update(merged)
            except Exception as e:
                self.log_message(f"⚠️ Save tickets error: {e}", "warning")

    def save_to_csv_manual(self, headers, rows):
        try:
            path = os.path.join(self.csv_output_dir, self.main_csv_file)
            exists = os.path.exists(path)
            with open(path, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                if not exists: writer.writerow(headers)
                writer.writerows(rows)
        except Exception as e:
            self.log_message(f"❌ CSV save error: {e}", "error")

    # ══════════════════════════════════════════════════════════════════════════
    # 24/7 MAINTENANCE — DATA ARCHIVAL & SCREENSHOT CLEANUP
    # ══════════════════════════════════════════════════════════════════════════
    def _archive_old_rows(self):
        """Moves terminal-state rows older than ARCHIVE_AFTER_DAYS out of
        self.all_data into archive/withdrawal_archive_<ticket-date>.csv,
        then rewrites the (now smaller) live CSV. Never removes a ticket_id
        from processed_tickets/removed_tickets — only shrinks the in-memory
        list and the live CSV that /api/transactions iterates every poll."""
        try:
            cutoff = datetime.datetime.now() - datetime.timedelta(days=self.ARCHIVE_AFTER_DAYS)
            terminal_statuses = {'success', 'failure', 'removed', 'cancelled', 'baseline', 'retried'}
            headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number",
                       "Account Name", "Currency", "Wallet", "Amount", "Created Time", "Status",
                       "Processed Time", "Admin", "Notes", "Remark", "Collection Time"]

            with data_lock:
                keep_rows, archive_rows = [], []
                for row in self.all_data:
                    try:
                        ticket = str(row[1]).strip() if len(row) > 1 else ""
                        status = self.transaction_status.get(ticket, '').lower()
                        created_str = str(row[10]).strip() if len(row) > 10 else ""
                        created = self.parse_date(created_str)
                        is_old = created != datetime.datetime.min and created < cutoff
                        if status in terminal_statuses and is_old:
                            archive_rows.append(row)
                        else:
                            keep_rows.append(row)
                    except Exception:
                        keep_rows.append(row)
                
                if not archive_rows:
                    return 0

                self.all_data = keep_rows

                # ✅ Clean up display-only dicts for archived rows
                # ⚠️ Do NOT touch: processed_tickets, existing_tickets, removed_tickets
                #    Those are the dedup shields that prevent re-scraping
                for row in archive_rows:
                    ticket = str(row[1]).strip() if len(row) > 1 else ""
                    if not ticket:
                        continue
                    self.transaction_status.pop(ticket, None)
                    self.balances.pop(ticket, None)
                    self.balance_screenshots.pop(ticket, None)
                    self.processing_times.pop(ticket, None)
                    self.screenshots.pop(ticket, None)
                    self._ss_search_misses.discard(ticket)

                # Rewrite the live CSV

                if PANDAS_AVAILABLE:
                    csv_path = self._get_data_path("withdrawal_monitoring.csv")
                    df = pd.DataFrame(list(self.all_data), columns=headers)
                    df.to_csv(csv_path, index=False, encoding='utf-8')

                    archive_name = f"withdrawal_archive_{datetime.datetime.now().strftime('%Y%m')}.csv"
                    archive_path = os.path.join(self.archive_dir, archive_name)
                    archive_exists = os.path.exists(archive_path)
                    adf = pd.DataFrame(list(archive_rows), columns=headers)
                    adf.to_csv(archive_path, mode='a', index=False, header=not archive_exists, encoding='utf-8')

            self.log_message(
                f"🗄️ Archived {len(archive_rows)} row(s) older than {self.ARCHIVE_AFTER_DAYS}d "
                f"({len(keep_rows)} rows remain live)", "success"
            )
            return len(archive_rows)
        except Exception as e:
            self.log_message(f"⚠️ Archive job failed: {e}", "warning")
            return 0

    def _cleanup_old_screenshots(self, days=30):
        """Auto-backs-up screenshot files older than `days` (moves them from
        banks/screenshots/ into backup/, same as the manual 'Backup All'
        button) so the live screenshot folder — and every /api/screenshots/list
        scan — doesn't keep growing forever. Never deletes anything; just
        relocates old files, same as the existing manual backup flow."""
        try:
            if not os.path.exists(self.screenshot_dir):
                return 0
            cutoff_ts = time.time() - (days * 86400)
            moved = 0
            for root, dirs, files in os.walk(self.screenshot_dir):
                rel_path = os.path.relpath(root, self.screenshot_dir)
                for fname in files:
                    if not fname.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                        continue
                    src = os.path.join(root, fname)
                    try:
                        if os.path.getmtime(src) > cutoff_ts:
                            continue
                    except OSError:
                        continue
                    target_root = self.backup_dir if rel_path == '.' else os.path.join(self.backup_dir, rel_path)
                    os.makedirs(target_root, exist_ok=True)
                    dst = os.path.join(target_root, fname)
                    try:
                        shutil.move(src, dst)
                        moved += 1
                    except Exception:
                        pass
            if moved:
                self.log_message(f"🗄️ Auto-backed-up {moved} screenshot(s) older than {days}d", "success")
                try:
                    cache.clear()
                except Exception:
                    pass
            return moved
        except Exception as e:
            self.log_message(f"⚠️ Screenshot cleanup job failed: {e}", "warning")
            return 0

    def _start_maintenance_worker(self):
        """Runs once every 6 hours for the life of the process — archives
        old ticket rows and auto-backs-up old screenshots. Independent of
        monitoring/queue pause state, same pattern as WD Agent's own
        maintenance worker."""
        def _loop():
            # Small initial delay so this doesn't compete with startup I/O.
            time.sleep(120)
            while True:
                try:
                    self._archive_old_rows()
                    self._cleanup_old_screenshots(days=self.ARCHIVE_AFTER_DAYS)
                except Exception as e:
                    self.log_message(f"⚠️ Maintenance loop error: {e}", "warning")
                time.sleep(6 * 3600)
        threading.Thread(target=_loop, daemon=True, name="MpobotMaintenance").start()
        self.log_message("🧹 Maintenance worker started (archival every 6h)", "info")

    # ══════════════════════════════════════════════════════════════════════════
    # STARTUP / SHUTDOWN
    # ══════════════════════════════════════════════════════════════════════════
    def startup(self):
        self.log_message(f"✨ {APP_NAME} Server starting…", "success")
        self.log_message(f"📂 Base path : {_get_base_path()}", "info")
        self.log_message(f"📂 Data path : {self._get_data_path('')}", "info")
        self.log_message(f"📂 Banks dir : {bank_loader.get_banks_dir()}", "info")
        self.log_message(f"📂 Frozen : {getattr(sys, 'frozen', False)}", "info")
        
        self.setup_csv_directory()
        self.load_existing_data()
        # ✅ ROBUSTNESS: load_existing_data() only rebuilds self.processed_tickets
        # from rows still present in the CSV. Removed/retried-original tickets have
        # their rows deleted from the CSV, so without this sync self.processed_tickets
        # would "forget" them every restart even though processed_tickets.txt
        # correctly remembers them. Union the on-disk file in now.
        try:
            disk_tickets = self.load_processed_tickets()
            before = len(self.processed_tickets)
            self.processed_tickets.update(disk_tickets)
            self.log_message(
                f"✅ Synced processed_tickets from disk: {before} → {len(self.processed_tickets)}",
                "success"
            )
        except Exception as e:
            self.log_message(f"⚠️ Failed to sync processed_tickets from disk at startup: {e}", "warning")
        self.load_saved_ips()
        self._load_screenshots_map()
        load_checker_config()
        load_authorized_ips()
        self._check_device_overlap()
        
        self.start_device_processors()
        self._start_maintenance_worker()
        atexit.register(self._cleanup_on_exit)
        return self

    def _cleanup_on_exit(self):
        self.log_message("🔌 Cleaning up…", "info")
        self.stop_queue_processing = True
        for proc in self.device_processors: proc.is_running = False
        queue_pause_event.set()
        for t in list(active_popups.keys()):
            try: active_popups[t].stop_automation()
            except Exception: pass
        try: self._shutdown_flask_server()
        except Exception: pass
        try:
            if self.driver: self.driver.quit()
        except Exception: pass
        self.log_message("👋 Shutdown complete", "info")

# ══════════════════════════════════════════════════════════════════════════════
# PLAYWRIGHT CHROMIUM AUTO-INSTALLER
# ══════════════════════════════════════════════════════════════════════════════
def ensure_playwright_chromium():
    """Silently ensures Playwright Chromium is installed on first run."""
    try:
        # This command is idempotent: it does nothing if already installed, 
        # and silently downloads it if missing.
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            capture_output=True,
            timeout=120  # 2 minute timeout for download
        )
    except Exception:
        pass  # If it fails, Playwright will throw its own error later, which is fine.

# ══════════════════════════════════════════════════════════════════════════════
# BLUEPRINT FACTORY
# ══════════════════════════════════════════════════════════════════════════════
def create_markisa_blueprint(server, base_dir=None):
    """Build the /markisa Blueprint around an AutoWDServer instance."""
    bp = Blueprint('markisa', __name__)
    base_dir = base_dir or _get_base_path()

    if FLASK_AVAILABLE:
        bp.record_once(lambda state: cache.init_app(state.app))
    server.register_web_routes(bp, base_dir)
    return bp


# Backwards-compatible name (so markisa_server.MarkisaWDServer works like MacanWDServer)
MarkisaWDServer = AutoWDServer
