"""
✨ MPOPLAY AUTO WD — Headless Server v2.4.0
✅ No GUI · PyInstaller compatible · Multi-device · Web Panel
✅ Freeze-safe · Hot-reload banks/ folder · Graceful shutdown
✅ OPTIMIZED: Modular structure with performance enhancements
✅ PRODUCTION-READY: Security, Reliability, Performance (9.0/10)
✅ CRITICAL FIXES: HOLD & OBSCURE notes workflow
Run: python Mpobot.py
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
from functools import lru_cache
import glob
import heapq

# ══════════════════════════════════════════════════════════════════════════════
# OPTIMIZED MODULES (Performance Enhancement)
# ══════════════════════════════════════════════════════════════════════════════
try:
    from utils.file_ops import atomic_write_json, atomic_read_json, atomic_write_json as _atomic_write_json_optimized
    from core.config import (
        load_bank_methods, load_bank_aliases, save_bank_methods, save_bank_aliases,
        get_shared_config_path
    )
    from core.bank_loader import get_bank_loader
    from core.device_manager import check_device_lock, mark_device_locked, release_device_lock
    from core.name_matcher import (
        fuzzy_match, is_masked_name, match_masked_to_real, 
        masked_word_matches_real, name_matches_core, normalize_person_name,
        name_matches, bni_ewallet_name_matches, classify_name_check,
        EWALLET_BANKS as _BNI_EWALLET_BANKS, NAME_TITLES as _NAME_TITLES,
        NAME_MATCH_MAX_EXTRA_WORDS
    )
    from core.secure_credentials import get_secure_credentials
    _OPTIMIZED_MODULES_AVAILABLE = True
    print("[OK] Optimized modules loaded (full)", flush=True)
except ImportError as e:
    _OPTIMIZED_MODULES_AVAILABLE = False
    _BNI_EWALLET_BANKS = {"dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku"}
    _NAME_TITLES = set()
    NAME_MATCH_MAX_EXTRA_WORDS = 1
    print(f"[WARN] Optimized modules not available: {e}", flush=True)

    def get_shared_config_path(filename: str) -> str:
        if getattr(sys, 'frozen', False):
            base = os.environ.get('APPDATA') or os.path.expanduser('~')
            folder = os.path.join(base, 'MPOPLAY_AUTO_WD')
        else:
            folder = os.path.join(_get_base_path(), 'config')
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, filename)

try:
    import device_hints
except Exception:
    device_hints = None

# Windows consoles/pipes can default to cp1252, which cannot encode the emoji
# used in log messages. Force UTF-8 so the app never crashes just from logging.
try:
    if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

# ══════════════════════════════════════════════════════════════════════════════
# DATABASE CONFIGURATION (SQLite for Transaction Storage)
# ══════════════════════════════════════════════════════════════════════════════
USE_SQLITE = True  # Set to False to use legacy CSV storage

if USE_SQLITE:
    try:
        from core.database import get_transaction_db
        from core.db_adapter import create_db_adapter
        _transaction_db = get_transaction_db()
        _USE_SQLITE_ACTIVE = True
        print("[OK] SQLite database enabled for transactions", flush=True)
    except Exception as e:
        print(f"[WARN] Failed to initialize SQLite, falling back to CSV: {e}", flush=True)
        _USE_SQLITE_ACTIVE = False
else:
    _USE_SQLITE_ACTIVE = False
    print("[INFO] Using legacy CSV storage for transactions", flush=True)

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


if getattr(sys, 'frozen', False):
    _exe_dir = os.path.dirname(sys.executable)
    if _exe_dir not in sys.path:
        sys.path.append(_exe_dir)
        


# ── third-party (optional) ────────────────────────────────────────────────────
# OPTIMIZATION: Lazy loading for optional dependencies
SELENIUM_AVAILABLE = False
PANDAS_AVAILABLE = False

def _lazy_import_selenium():
    """Lazy import selenium only when needed - reduces startup time."""
    global SELENIUM_AVAILABLE, webdriver, Options, By, WebDriverWait, EC
    if not SELENIUM_AVAILABLE:
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            SELENIUM_AVAILABLE = True
            print("✅ selenium loaded on-demand", flush=True)
        except ImportError:
            print("⚠️ selenium not found. Run: pip install selenium", flush=True)
    return SELENIUM_AVAILABLE

def _lazy_import_pandas():
    """Lazy import pandas only when needed - reduces startup time."""
    global PANDAS_AVAILABLE, pd
    if not PANDAS_AVAILABLE:
        try:
            import pandas as pd
            PANDAS_AVAILABLE = True
            print("✅ pandas loaded on-demand", flush=True)
        except ImportError:
            print("⚠️ pandas not found. Run: pip install pandas", flush=True)
    return PANDAS_AVAILABLE

try:
    from flask import Flask, g, jsonify, request, send_file as flask_send_file
    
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
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


def _ensure_tools_adb_on_path() -> str:
    """Prefer the project's bundled tools/adb over any system or adbutils adb.

    Every bank module and checker.py calls bare "adb"/"adb.exe", so putting
    tools/adb at the front of PATH makes all of them use the bundled binary.
    ADBUTILS_ADB_PATH is also set for the parts that call adbutils.adb_path().
    """
    tools_dirs = [os.path.join(_get_base_path(), "tools", "adb")]
    if getattr(sys, 'frozen', False):
        tools_dirs.append(os.path.join(os.path.dirname(sys.executable), "tools", "adb"))
    for adb_dir in tools_dirs:
        adb_exe = os.path.join(adb_dir, "adb.exe" if os.name == "nt" else "adb")
        if os.path.isfile(adb_exe):
            parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
            if adb_dir not in parts:
                parts.insert(0, adb_dir)
            os.environ["PATH"] = os.pathsep.join(parts)
            os.environ["ADBUTILS_ADB_PATH"] = adb_exe
            print(f"✅ Using bundled ADB from tools: {adb_exe}", flush=True)
            return adb_exe
    print("⚠️ tools/adb not found — falling back to system PATH for ADB", flush=True)
    return ""


# ══════════════════════════════════════════════════════════════════════════════
# AUTO-UPDATER INTEGRATION
# ══════════════════════════════════════════════════════════════════════════════
UPDATER_AVAILABLE = False
updater = None

def _load_updater_module():
    """Loads updater.py from disk (not frozen) so the updater can update itself."""
    global updater, UPDATER_AVAILABLE
    updater_path = os.path.join(_get_base_path(), "updater.py")
    if not os.path.exists(updater_path):
        print(f"⚠️ updater.py not found at {updater_path} — auto-update disabled", flush=True)
        return
    try:
        spec = importlib.util.spec_from_file_location("updater", updater_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["updater"] = module
        spec.loader.exec_module(module)
        updater = module
        UPDATER_AVAILABLE = True
        version = module.get_local_version().get("version", "?")
        print(f"✅ Auto-updater loaded from disk (version {version})", flush=True)
    except Exception as e:
        print(f"⚠️ updater.py failed to load: {e}", flush=True)


# ✅ Must run BEFORE wd_agent.py and the bank modules are loaded so they all
# inherit the PATH pointing at tools/adb.
_ensure_tools_adb_on_path()

# ✅ Load wd_agent.py from disk now that _get_base_path() is defined —
# calling this any earlier raises NameError since _get_base_path didn't exist yet.
_load_wd_agent_module()
_load_updater_module()




# ══════════════════════════════════════════════════════════════════════════════
# BANK CONFIGURATION (Using Optimized Modules)
# ══════════════════════════════════════════════════════════════════════════════
# Load bank methods and aliases at startup using optimized modules from core/config.py
bank_method_map = load_bank_methods()
bank_alias_map = load_bank_aliases()

# ══════════════════════════════════════════════════════════════════════════════
# CACHED CONFIG ACCESS (Performance Optimization)
# ══════════════════════════════════════════════════════════════════════════════
@lru_cache(maxsize=256)
def get_bank_method_cached(bank_name: str) -> str:
    """Cached bank method lookup - prevents repeated dict lookups.
    
    Args:
        bank_name: Bank name to look up
        
    Returns:
        'mpay' or 'manual'
    """
    return bank_method_map.get(bank_name.lower(), 'manual')

@lru_cache(maxsize=512)
def get_bank_alias_cached(bank_name: str) -> str:
    """Cached bank alias resolution - prevents repeated map lookups.
    
    Args:
        bank_name: Bank name to resolve
        
    Returns:
        Normalized bank code
    """
    bank_lower = bank_name.lower().strip()
    for find_text, replace_code in bank_alias_map.items():
        if find_text in bank_lower:
            return replace_code
    return bank_name.lower()

def clear_config_cache():
    """Clear cached configs when bank_methods.txt or bank_aliases.txt changes."""
    get_bank_method_cached.cache_clear()
    get_bank_alias_cached.cache_clear()
    print("🔄 Config cache cleared", flush=True)

# Convenience functions for backward compatibility
def is_bank_mpay(bank_name: str) -> bool:
    """Check if bank uses MPay (automated)."""
    return get_bank_method_cached(bank_name) == 'mpay'

def get_bank_method(bank_name: str) -> str:
    """Get bank method: 'mpay' or 'manual'."""
    return get_bank_method_cached(bank_name)

# ── DEVICE LOCK COORDINATION (Shared with wd_agent.py) ────────────────────────
DEVICE_LOCK_FILE = get_shared_config_path('device_locks.json')

# ✅ OPTIMIZED: Using atomic_write_json from utils.file_ops module
def _atomic_write_json(filepath, data):
    """Atomic JSON write - uses optimized module if available."""
    if 'atomic_write_json' in globals():
        atomic_write_json(filepath, data)
    else:
        # Fallback implementation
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
CHECKER_CONFIG_FILE = get_shared_config_path('checker_config.json')
checker_config = {
    "device_ip": "",
    "banks": {"bca": False, "bni": False},
    "interbank_targets": ["dana"],
    "enabled": False
}

# ══════════════════════════════════════════════════════════════════════════════
# AUTHORIZED IPS CONFIG (For Remote Write Access)
# ══════════════════════════════════════════════════════════════════════════════
AUTHORIZED_IPS_FILE = get_shared_config_path('authorized_ips.json')
authorized_ips = []

# ── SHARED UI STATE (so every browser sees the same order / cleared view) ──
UI_STATE_FILE = os.path.join(_get_base_path(), 'ui_state.json')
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
                loaded = json.load(f)
            checker_config.update(loaded)
            if "interbank_targets" not in loaded:
                checker_config["interbank_targets"] = ["dana"]
                save_checker_config()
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
# ✅ OPTIMIZED: Using modular bank_loader from core.bank_loader
# ══════════════════════════════════════════════════════════════════════════════
if 'get_bank_loader' in globals():
    # Use optimized bank loader
    bank_loader = get_bank_loader()
    print("✅ Using optimized BankModuleLoader from core.bank_loader", flush=True)
else:
    # Fallback: Legacy BankModuleLoader class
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

    # Initialize bank_loader - use optimized version if available
    if 'get_bank_loader' not in globals():
        bank_loader = BankModuleLoader()
    # else: already initialized above

# ── Web-panel name verification bridge ──
_verify_lock = threading.Lock()
pending_verifications = {}   # ticket -> dict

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
WEB_PORT  = 9090
APP_NAME  = "MPOPLAY AUTO WD"

# Every flow (Mystic / MACAN / Markisa / QQDEWA) reads the SAME phone_ips.json.
# They register here so a change made in one panel is pushed into all of them.
_SHARED_DEVICE_SERVERS = []

_log_buffer: deque = deque(maxlen=5000)   # was 500 — web panel /api/log can show much further back now
_log_lock          = threading.Lock()
_log_seq           = 0

_LOG_DIR = os.path.join(_get_base_path(), "logs")
os.makedirs(_LOG_DIR, exist_ok=True)

_LOG_FILE_PATH       = os.path.join(_get_base_path(), "mpobot.log")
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

# Show Agent activity (wd_agent.log) in this panel's Activity Log as it happens.
try:
    try:
        from core.agent_log import start_agent_log_tailer as _start_agent_tailer
    except Exception:
        import importlib.util as _ilu
        _agent_log_path = os.path.join(_get_base_path(), "core", "agent_log.py")
        _spec = _ilu.spec_from_file_location("_agent_log_helper", _agent_log_path)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _start_agent_tailer = _mod.start_agent_log_tailer
    if _start_agent_tailer:
        _start_agent_tailer(_add_log, name="mpobot")
except Exception:
    pass

available_devices = {
    f'Device{i}': {
        'ip': None,
        'banks': {
            'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'use_device1_interbank': False, 'busy': False, 'source': ''},
            'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'source': ''},
            'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'password': 'Bb789789', 'source': ''},
            'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'source': ''},
            'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'busy': False, 'source': ''},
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
                        # OPTIMIZED: Event-based waiting instead of busy loop
                        wait_count = 0
                        device_ready_event = threading.Event()
                        while wait_count < 120:  # Wait up to 2 minutes
                            if check_device_lock(bank_ip):
                                device_ready_event.set()
                                break
                            # Interruptible wait - more responsive to stop signals
                            device_ready_event.wait(timeout=1)
                            wait_count += 1
                            if ticket_number in removed_tickets or self.server.stop_queue_processing:
                                requeued = True
                                break
                        
                        if wait_count >= 120 and not device_ready_event.is_set():
                            self.server.log_message(f"⏱️ Timeout waiting for WD Agent on {bank_ip}", "warning")
                            processing_tickets.discard(ticket_number)
                            requeued = True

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
def _browser_exclusive(fn):
    """Serialises everything that drives the shared Selenium Chrome tab
    (monitoring scans + the Mark-ALREADY-SEND job) so they never fight
    over the same page / filters."""
    import functools
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._browser_lock:
            return fn(self, *a, **kw)
    return wrapper


class AutoWDServer:
    def __init__(self):
        self.initial_refresh_done = False
        self.transaction_status = {}
        self.config = {}
        try:
            _config_path = os.path.join(_get_base_path(), 'config', 'bot_config.json')
            if os.path.exists(_config_path):
                with open(_config_path, 'r', encoding='utf-8') as _config_file:
                    _loaded_config = json.load(_config_file)
                if isinstance(_loaded_config, dict):
                    self.config = _loaded_config
        except Exception:
            self.config = {}
        self.chrome_debug_port = 9222
        
        self.chrome_user_data_dir = os.path.join(
            os.environ.get('APPDATA', os.path.expanduser('~')),
            'MPOPLAY_AUTO_WD', 'ChromeProfile'
        )
        os.makedirs(self.chrome_user_data_dir, exist_ok=True)

        self.is_monitoring = False
        self.baseline_scrape_done = False   # ✅ NEW — first scan just marks tickets seen, doesn't queue them
        self.monitoring_paused_for_remark = False  # ✅ NEW — pause monitoring briefly for auto-remark
        self.driver = None
        self.screenshots = {}
        self._ss_search_misses = set()   # ✅ cache tickets with no screenshot found
        
        # Initialize transaction storage (SQLite or CSV)
        if _USE_SQLITE_ACTIVE:
            self.all_data = create_db_adapter(_transaction_db)
            self.log_message("✅ Using SQLite database for transaction storage", "success")
        else:
            self.all_data = []
            self.log_message("ℹ️  Using CSV file for transaction storage", "info")
        
        # ── BACKUP SYSTEM ──
        try:
            from core.backup_manager import get_backup_manager
            self.backup_manager = get_backup_manager()
            
            # Define files to backup
            db_files = []
            if _USE_SQLITE_ACTIVE:
                db_files.append(os.path.join('data', 'transactions.db'))
            
            config_files = [
                'phone_ips.json',
                'sheet_config.json',
                'bot_config.json',
                os.path.join('auth_data', 'encryption.key')
            ]
            
            # Start automatic backups (every 6 hours)
            self.backup_manager.start_auto_backup(db_files, config_files)
            self.log_message("📦 Automated backup system started (6-hour interval)", "success")
        except Exception as e:
            self.backup_manager = None
            self.log_message(f"⚠️  Backup system init failed: {e}", "warning")
        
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
        
        self._browser_lock = threading.RLock()   # guards the shared Selenium driver
        self._no_remark_lock = threading.RLock()
        self._no_remark_file = os.path.join(_get_base_path(), "data", "wd_agent_data", "no_remark_tickets.json")
        self._no_remark_tickets = {}
        self._load_no_remark_tickets()
        self._wdlist_length_notified = False
        self._wdlist_length_warned = False
        self._mark_jobs = {}                     # job_id -> progress dict (Mark DONE MANUAL)
        self._mark_jobs_lock = threading.Lock()
        self.target_url = self._load_agent_settings().get(
            "mystic_list_url",
            "https://mystic-river.launchframer.com/transactions/withdraw/list"
        )
        self.device_processors = []
        self.device_threads = []
        self.web_server_started = False
        self._flask_ready = threading.Event()
        self._flask_server = None
        self._flask_server_lock = threading.Lock()
        
        self.interbank_supported_banks = {
            "bca syariah": "BCA Syariah",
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
        
        self.csv_output_dir = "manual_transactions"
        self.main_csv_file = "all_manual_transactions.csv"
        self.processed_tickets_file = "processed_tickets.txt"
        self.wait_before_click = 4
        self.wait_after_click = 5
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
        self.archive_dir = os.path.join(_get_base_path(), 'archive')
        os.makedirs(self.archive_dir, exist_ok=True)
        
        self.device_config = {
            f'Device{i}': {
                'ip': '',
                'name': '',
                'banks': {
                    'BCA': {'enabled': False, 'ewallet': False, 'interbank': False, 'use_device1_interbank': False, 'name': '', 'source': '', 'password': '', 'pin': ''},
                    'BNI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'source': '', 'password': '', 'pin': ''},
                    'BRI': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'source': '', 'password': 'Bb789789', 'pin': ''},
                    'MDR': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'source': '', 'password': '', 'pin': ''},
                    'DNM': {'enabled': False, 'ewallet': False, 'interbank': False, 'name': '', 'source': '', 'password': '', 'pin': ''},
                }
            }
            for i in range(1, 7)
        }
        
                # 📸 Screenshot Manager Directories
        self.screenshot_dir = os.path.join(_get_base_path(), 'banks', 'screenshots')
        self.backup_dir = os.path.join(_get_base_path(), 'backup')
        self.thumbnail_dir = os.path.join(_get_base_path(), 'thumbnails')
        
        # ✅ ADD THIS LINE HERE (Points to the root 'screenshots' folder where Bank modules save transaction proofs)
        self.transaction_screenshot_dir = os.path.join(_get_base_path(), 'screenshots')
        
        # ✅ Add it to the folder creation loop so it auto-creates if missing
        for d in [self.screenshot_dir, self.backup_dir, self.thumbnail_dir, self.transaction_screenshot_dir]:
            os.makedirs(d, exist_ok=True)
        self.allowed_backup_ips = ['127.0.0.1', '::1', 'localhost']

    def log_message(self, message: str, msg_type: str = "info") -> None:
        _add_log(message, msg_type)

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

    def _get_data_path(self, *path_parts: str) -> str:
        """Get path to data file, supporting subdirectories.
        Examples:
            _get_data_path('config', 'phone_ips.json')
            _get_data_path('phone_ips.json')  # legacy support
        """
        if getattr(sys, 'frozen', False):
            appdata = os.environ.get('APPDATA', os.path.expanduser('~'))
            data_dir = os.path.join(appdata, 'MPOPLAY_AUTO_WD')
            os.makedirs(data_dir, exist_ok=True)
            return os.path.join(data_dir, *path_parts)
        return os.path.join(os.getcwd(), *path_parts)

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
        try:
            with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
                s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
                s.bind(('0.0.0.0', port))
                return True
        except OSError:
            return False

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

    # ── Agent Settings (Mystic URL, Teams URL, bank passwords/PINs) ──────────
    _AGENT_SETTINGS_DEFAULTS = {
        "mystic_url": "https://mystic-river.launchframer.com/transactions/withdraw/new",
        "mystic_list_url": "https://mystic-river.launchframer.com/transactions/withdraw/list",
        "teams_url": "https://teams.live.com/v2/",
        "bank_credentials": {
            "BCA": {"password": "Bb789789", "pin": "789789"},
            "BNI": {"password": "Bb789789", "pin": "789789"},
            "BRI": {"password": "Bb789789", "pin": "789789"},
            "MDR": {"password": "Bb778899", "pin": "789789"},
        }
    }

    def _agent_settings_path(self):
        return get_shared_config_path("agent_settings.json")

    def _load_agent_settings(self) -> dict:
        try:
            p = self._agent_settings_path()
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                merged = dict(self._AGENT_SETTINGS_DEFAULTS)
                merged.update(data)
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

    # ── WD list table layout (Settings -> "WD List Table") ───────────────────
    # What the Selenium scraper reads from the withdraw-list table. Columns are 1-based (1 = first column).
    # If the website changes its table, change it in Settings - saved in agent_settings.json["wdlist_table"],
    # used on the next scrape, no restart. To support a NEW field later: add it to WDLIST_COLUMN_KEYS +
    # WDLIST_DEFAULTS["columns"] and read it with self._wdl_col(cells, "<key>").
    WDLIST_COLUMN_KEYS = ("no", "ticket", "website", "username", "bank", "currency", "wallet",
                          "amount", "created", "status", "processed", "admin", "notes", "remark")
    WDLIST_DISPLAY_LENGTH = 100
    WDLIST_DEFAULTS = {
        "table_id": "withdrawlist",
        "search_button_id": "withdrawlistSearch",
        "filter_id": "filter",
        "min_cells": 16,
        "columns": {"no": 1, "ticket": 2, "website": 3, "username": 4, "bank": 6, "currency": 7,
                    "wallet": 8, "amount": 9, "created": 10, "status": 11, "processed": 12,
                    "admin": 13, "notes": 14, "remark": 15},
    }

    @classmethod
    def _clean_wdlist_table(cls, v) -> dict:
        """Validate user input; anything invalid is dropped (falls back to the default)."""
        out = {}
        if not isinstance(v, dict):
            return out
        for k in ("table_id", "search_button_id", "filter_id"):
            val = str(v.get(k, "") or "").strip().lstrip("#")
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:.-]{0,60}", val or ""):
                out[k] = val
        try:
            n = int(str(v.get("min_cells", "")).strip())
            if 1 <= n <= 80:
                out["min_cells"] = n
        except Exception:
            pass
        cols_in = v.get("columns") if isinstance(v.get("columns"), dict) else v
        cols = {}
        for k in cls.WDLIST_COLUMN_KEYS:
            try:
                n = int(str(cols_in.get(k, "")).strip())
                if 1 <= n <= 80:
                    cols[k] = n
            except Exception:
                pass
        if cols:
            out["columns"] = cols
        return out

    def _wdlist_merge(self, saved) -> dict:
        d = self.WDLIST_DEFAULTS
        c = self._clean_wdlist_table(saved)
        return {
            "table_id": c.get("table_id", d["table_id"]),
            "search_button_id": c.get("search_button_id", d["search_button_id"]),
            "filter_id": c.get("filter_id", d["filter_id"]),
            "min_cells": c.get("min_cells", d["min_cells"]),
            "columns": {**d["columns"], **c.get("columns", {})},
        }

    def _wdl(self) -> dict:
        """Current WD-list table config (cached; refreshed whenever settings are saved)."""
        cfg = getattr(self, "_wdlist_cfg", None)
        if cfg is None:
            try:
                cfg = self._wdlist_merge(self._load_agent_settings().get("wdlist_table"))
            except Exception:
                cfg = self._wdlist_merge(None)
            self._wdlist_cfg = cfg
        return cfg

    def _wdl_col(self, cells, key):
        """The <td> for field `key`, or None if the table has fewer columns than configured."""
        i = self._wdl()["columns"][key] - 1
        return cells[i] if 0 <= i < len(cells) else None

    def _load_no_remark_tickets(self):
        """Load persisted no-remark tickets from disk."""
        try:
            if os.path.exists(self._no_remark_file):
                with open(self._no_remark_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    with self._no_remark_lock:
                        self._no_remark_tickets = {
                            str(k): v for k, v in data.items()
                            if isinstance(v, dict)
                            and str(v.get("status", "")).strip().lower() == "approved"
                        }
        except Exception as e:
            self._no_remark_tickets = {}
            try:
                self.log_message(f"⚠️ [No-Remark] Failed to load no_remark_tickets.json: {e}", "warning")
            except Exception:
                pass

    def _save_no_remark_tickets(self):
        """Persist no-remark tickets to disk."""
        try:
            with self._no_remark_lock:
                os.makedirs(os.path.dirname(self._no_remark_file), exist_ok=True)
                tmp = self._no_remark_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._no_remark_tickets, f, indent=2, ensure_ascii=False)
                os.replace(tmp, self._no_remark_file)
        except Exception as e:
            self.log_message(f"❌ [No-Remark] Failed to save no_remark_tickets.json: {e}", "error")

    def _add_no_remark_ticket(self, ticket_id, username, amount, bank, status, remark, site_id="mystic"):
        """Add a ticket with a missing remark; returns True only when newly tracked."""
        if str(status or "").strip().lower() != "approved":
            return False
        with self._no_remark_lock:
            if ticket_id in self._no_remark_tickets:
                return False
            self._no_remark_tickets[ticket_id] = {
                "ticket_id": ticket_id,
                "username": username,
                "amount": amount,
                "bank": bank,
                "status": status,
                "detected_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "remark": remark or "",
                "site_id": site_id,
                "handled": False,
                "handled_at": "",
                "handled_note": "",
            }
            self._save_no_remark_tickets()
        self.log_message(f"⚠️ [No-Remark] Added ticket {ticket_id} ({username}) - Remark: '{remark or ''}'", "warning")
        return True

    def _remove_no_remark_ticket(self, ticket_id):
        """Remove a tracked ticket when its remark is present on the site."""
        with self._no_remark_lock:
            if ticket_id not in self._no_remark_tickets:
                return False
            del self._no_remark_tickets[ticket_id]
            self._save_no_remark_tickets()
        self.log_message(f"✅ [No-Remark] Removed ticket {ticket_id} from tracking", "info")
        return True

    def mark_no_remark_ticket_handled(self, ticket_id, note=""):
        """Mark a tracked ticket as handled so it stays hidden."""
        with self._no_remark_lock:
            entry = self._no_remark_tickets.get(ticket_id)
            if entry is None:
                return False
            entry["handled"] = True
            entry["handled_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry["handled_note"] = str(note or "").strip()
            self._save_no_remark_tickets()
        self.log_message(f"✅ [No-Remark] Marked ticket {ticket_id} as handled", "info")
        return True

    def get_no_remark_tickets(self, include_handled=False):
        """Return tracked tickets, only unhandled by default."""
        with self._no_remark_lock:
            items = [dict(v) for v in self._no_remark_tickets.values()]
        if not include_handled:
            items = [v for v in items if not v.get("handled")]
        return {v["ticket_id"]: v for v in items if v.get("ticket_id")}

    def clear_no_remark_tickets(self):
        """Clear all tracked no-remark tickets."""
        with self._no_remark_lock:
            self._no_remark_tickets.clear()
            self._save_no_remark_tickets()
        self.log_message("🗑️ [No-Remark] Cleared all no-remark tickets", "info")

    def _wait_for_wdlist_idle(self, driver, table_id, timeout=10):
        """Wait until the WD-list DataTables processing overlay disappears."""
        deadline = time.time() + timeout
        time.sleep(0.2)
        while time.time() < deadline:
            try:
                busy = driver.execute_script(
                    """
                    var id = arguments[0];
                    var selectors = ['#' + id + '_processing', '#' + id + '_wrapper .dataTables_processing'];
                    for (var i = 0; i < selectors.length; i++) {
                        var p = document.querySelector(selectors[i]);
                        if (!p) continue;
                        var st = window.getComputedStyle(p);
                        if (st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0') return true;
                    }
                    return false;
                    """,
                    table_id,
                )
                if not busy:
                    time.sleep(0.25)
                    return True
            except Exception:
                return False
            time.sleep(0.25)
        return False

    def _ensure_wdlist_display_length(self, driver, length=None):
        """Set the WD-list DataTables display length to 100 entries before scraping."""
        length = int(length or self.WDLIST_DISPLAY_LENGTH)
        table_id = self._wdl()["table_id"]
        try:
            status = driver.execute_script(
                """
                var tableId = arguments[0];
                var length = arguments[1];
                var tableEl = document.getElementById(tableId);
                if (!tableEl) return 'no-table';
                var want = String(length);
                var sel = document.querySelector('#' + tableId + '_length select') ||
                          document.querySelector('select[name="' + tableId + '_length"]');
                var jq = window.jQuery;
                var changed = false;
                var controlled = false;
                if (jq && jq.fn && jq.fn.dataTable && jq.fn.dataTable.isDataTable && jq.fn.dataTable.isDataTable(tableEl)) {
                    controlled = true;
                    var api = jq(tableEl).DataTable();
                    var current = api.page && typeof api.page.len === 'function' ? String(api.page.len()) : null;
                    if (current !== want) {
                        api.page.len(length).draw(false);
                        changed = true;
                    } else if (sel && String(sel.value) !== want) {
                        sel.value = want;
                    }
                }
                if (sel) {
                    controlled = true;
                    if (String(sel.value) !== want) {
                        var opt = Array.prototype.slice.call(sel.options).find(function (o) { return String(o.value) === want; });
                        if (!opt) {
                            opt = document.createElement('option');
                            opt.value = want;
                            opt.textContent = want;
                            sel.appendChild(opt);
                        }
                        sel.value = want;
                        if (!changed) {
                            if (jq && jq.fn) jq(sel).trigger('change');
                            else sel.dispatchEvent(new Event('change', { bubbles: true }));
                            changed = true;
                        }
                    }
                }
                if (!controlled) return 'no-control';
                return changed ? 'changed' : 'ok';
                """,
                table_id,
                length,
            )
        except Exception as e:
            self.log_message(f"⚠️ [No-Remark] WD list display length error: {e}", "warning")
            return False
        if status == "no-table":
            if not getattr(self, "_wdlist_length_warned", False):
                self.log_message(f"⚠️ [No-Remark] WD list table #{table_id} not found", "warning")
                self._wdlist_length_warned = True
            return False
        if status == "no-control":
            if not getattr(self, "_wdlist_length_warned", False):
                self.log_message(f"⚠️ [No-Remark] No DataTables length control found for #{table_id}", "warning")
                self._wdlist_length_warned = True
            return False
        if status == "changed":
            if not self._wait_for_wdlist_idle(driver, table_id):
                self.log_message(f"⚠️ [No-Remark] WD list still loading after switching display length to {length}", "warning")
            if not getattr(self, "_wdlist_length_notified", False):
                self.log_message(f"🔢 [No-Remark] WD list display length set to {length}", "info")
                self._wdlist_length_notified = True
        return True

    @property
    def search_button_id(self):
        return self._wdl()["search_button_id"]

    def record_finish_time(self, ticket_number: str) -> None:
        """Stamp the FINISH time (success or failure, not cancelled). This is the
        Time shown in Transactions and the sort key."""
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
        if not self._is_port_free(9222):
            self.log_message("ℹ️ Port 9222 already in use. Chrome is running — skipping launch.", "info")
            return True

        # Cold start: open only the selected flow's own tab, never other flows.
        URLS = [
            getattr(self, "target_url", "") or "https://mystic-river.launchframer.com/transactions/withdraw/list",
        ]

        profile_dir = os.path.join(
            os.environ.get('APPDATA', os.path.expanduser('~')),
            'MPOPLAY_AUTO_WD', 'ChromeProfile'
        )
        os.makedirs(profile_dir, exist_ok=True)

        chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        if not os.path.exists(chrome_path):
            chrome_path = "chrome"

        cmd = [chrome_path, "--remote-debugging-port=9222", f"--user-data-dir={profile_dir}"] + URLS

        self.log_message("🚀 Launching Chrome (single selected-flow tab)...", "info")
        for i, url in enumerate(URLS, 1):
            self.log_message(f"   Tab {i}: {url}", "info")
        try:
            creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            subprocess.Popen(cmd, creationflags=creation_flag)
            time.sleep(5)
            self.log_message("✅ Chrome launched with the selected flow tab.", "success")
            return True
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
            self.log_message(f"📦 Moved {moved_count} files from {os.path.basename(self.screenshot_dir)} to backup", "success")
            try:
                cache.clear()
            except Exception:
                pass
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
            try:
                cache.clear()
            except Exception:
                pass
        except Exception as e:
            self.log_message(f"❌ Folder backup error: {e}", "error")

    # ══════════════════════════════════════════════════════════════════════════
    # FLASK WEB SERVER
    # ══════════════════════════════════════════════════════════════════════════
    def get_flask_app(self):
        """
        Create and configure Flask app with all routes.
        Does NOT start the server - returns the configured app object.
        
        This allows server.py to get the app and run it in a separate process,
        enabling code reloads without restarting the Flask server.
        """
        if not FLASK_AVAILABLE:
            self.log_message("⚠️ Flask not available. pip install flask", "warning")
            return None
        
        base_dir = _get_base_path()
        index_path = os.path.join(base_dir, 'ui', 'index.html')
        app = Flask('mpoplay_autowd', template_folder=base_dir)
        
        # ── SECURITY: Flask Secret Key ──
        secret_file = os.path.join('auth_data', 'flask_secret.key')
        if os.path.exists(secret_file):
            with open(secret_file, 'rb') as f:
                app.secret_key = f.read()
        else:
            import secrets
            app.secret_key = secrets.token_bytes(32)
            os.makedirs('auth_data', exist_ok=True)
            with open(secret_file, 'wb') as f:
                f.write(app.secret_key)
            self.log_message("🔐 Flask secret key generated", "success")
        
        # Session security configuration
        from datetime import timedelta
        app.config.update(
            SESSION_COOKIE_SECURE=False,  # Set True if using HTTPS
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE='Lax',
            PERMANENT_SESSION_LIFETIME=timedelta(hours=12)
        )
        
        # Initialize Cache and Compress for ultra-fast screenshot loading
        cache.init_app(app)
        Compress(app)
        
        # ── SECURITY: Rate Limiting ──
        try:
            from flask_limiter import Limiter
            from flask_limiter.util import get_remote_address
            
            # Exempt localhost/127.0.0.1 from rate limiting (web panel needs frequent polling)
            def rate_limit_key():
                addr = get_remote_address()
                # Skip rate limiting for localhost
                if addr in ('127.0.0.1', '::1', 'localhost'):
                    return '127.0.0.1'
                return addr or '127.0.0.1'

            def _local_only_exempt():
                return get_remote_address() in ('127.0.0.1', '::1', 'localhost')
            
            limiter = Limiter(
                app=app,
                key_func=rate_limit_key,
                default_limits=["10000 per day", "2000 per hour"],  # High limits for authenticated panel users
                storage_uri="memory://",
                default_limits_exempt_when=_local_only_exempt,
            )
            self.log_message("🛡️ Rate limiting enabled (localhost exempt, 2000/hour for others)", "success")
        except ImportError:
            self.log_message("⚠️ Flask-Limiter not installed - run: pip install Flask-Limiter", "warning")
            limiter = None

        # ── NODE IDENTITY (node_identity.py) ──
        # Stable node_id + hostname + module/version, saved in node_config.json.
        # The same file also holds the optional Master URL / shared sync token.
        _node_identity = None
        try:
            import node_identity
            _node_identity = node_identity
            self.node_info = node_identity.init(base_dir, port=WEB_PORT)
            self.log_message(
                f"🆔 Node identity: {self.node_info.get('friendly_name')} "
                f"({self.node_info.get('node_id')})", "success")
        except Exception as e:
            self.node_info = {}
            self.log_message(f"⚠️ Node identity failed: {e}", "warning")

        # ── PASSWORD LOGIN + ROLES + AUDIT + MASTER SYNC (auth.py) ──
        # Must be registered BEFORE enforce_access_policy so the login check runs first.
        # Data (users.json, audit.log, secret.key) is kept in the 'auth_data' folder next to this script / exe.
        try:
            import auth
            auth.init(app, os.path.join(base_dir, 'auth_data'),
                      node_info=getattr(self, 'node_info', {}))
            self.log_message("🔐 Username-only login + roles + audit + Master sync enabled (auth_data/)", "success")
        except Exception as e:
            # fail CLOSED: never serve the panel unprotected by accident
            self.log_message(f"❌ auth.py could not load ({e}) — web panel NOT started", "error")
            return
        
        # ── ERROR HANDLERS ──
        @app.errorhandler(404)
        def handle_404(error):
            """Handle 404 Not Found errors."""
            return jsonify({
                'success': False,
                'error': 'Not found',
                'path': request.path
            }), 404
        
        @app.errorhandler(500)
        def handle_500(error):
            """Handle 500 Internal Server Error."""
            import traceback
            error_trace = traceback.format_exc()
            self.log_message(f"❌ Internal server error: {error}", "error")
            
            # Log full trace to console (not sent to client)
            print(error_trace)
            
            # Return safe error message to client
            return jsonify({
                'success': False,
                'error': 'Internal server error',
                'message': 'An unexpected error occurred'
            }), 500
        
        @app.errorhandler(400)
        def handle_400(error):
            """Handle 400 Bad Request errors."""
            return jsonify({
                'success': False,
                'error': 'Bad request',
                'message': str(error.description) if hasattr(error, 'description') else 'Invalid request'
            }), 400
        
        @app.errorhandler(403)
        def handle_403(error):
            """Handle 403 Forbidden errors."""
            return jsonify({
                'success': False,
                'error': 'Forbidden',
                'message': 'You do not have permission to access this resource'
            }), 403
        
        @app.errorhandler(429)
        def handle_429(error):
            """Handle 429 Too Many Requests (rate limiting)."""
            return jsonify({
                'success': False,
                'error': 'Too many requests',
                'message': 'Rate limit exceeded. Please try again later.'
            }), 429
        
        @app.errorhandler(Exception)
        def handle_unexpected_error(error):
            """Catch-all handler for unexpected errors."""
            import traceback
            error_trace = traceback.format_exc()
            self.log_message(f"❌ Unexpected error: {error}", "error")
            print(error_trace)
            
            return jsonify({
                'success': False,
                'error': 'Unexpected error',
                'message': 'An unexpected error occurred'
            }), 500
        
        ALLOWED_LOCAL_IPS = {'127.0.0.1', '::1', 'localhost'}
        READ_ONLY_ENDPOINTS = {
            'GET': ['/api/health', '/api/log', '/api/monitoring/status', '/api/transactions', '/api/popups', '/api/stats', '/api/devices/config', '/api/devices/find']
        }

        # ── ACCESS CONTROL ────────────────────────────────────────────────────
        # Full control (every POST/PUT/DELETE/PATCH) = this HOST PC + IPs in Admin > Authorized IPs.
        # Everyone else = view only. We trust ONLY the real socket address (remote_addr):
        # Host / X-Forwarded-For headers are client-controlled and can be faked.
        _host_ips_cache = {'t': 0.0, 'ips': {'127.0.0.1', '::1'}}

        def get_client_ip_real(req):
            ip = (req.remote_addr or '').strip()
            if ip.startswith('::ffff:'):
                ip = ip[7:]
            return ip

        def host_ip_set():
            """All IPs of THIS machine (so the host also counts as host when opened via its LAN IP)."""
            now = time.time()
            if now - _host_ips_cache['t'] > 60:
                ips = {'127.0.0.1', '::1'}
                try:
                    ips.update(_socket.gethostbyname_ex(_socket.gethostname())[2])
                except Exception:
                    pass
                try:
                    for info in _socket.getaddrinfo(_socket.gethostname(), None):
                        ips.add(info[4][0])
                except Exception:
                    pass
                _host_ips_cache.update(t=now, ips=ips)
            return _host_ips_cache['ips']

        def is_local_request(req):
            return get_client_ip_real(req) in host_ip_set()

        def is_admin_request(req):
            ip = get_client_ip_real(req)
            return ip in host_ip_set() or ip in authorized_ips

        def check_access_permission(req):
            # auth.py runs first and already requires a login for every protected
            # route, so the logged-in role is the source of truth here.
            auth_user = getattr(g, 'user', None)
            if auth_user:
                role = str(auth_user.get('role', '')).lower()
                if role == 'admin':
                    return True, f"Admin ({auth_user.get('username', '')})"
                if req.method in ('GET', 'HEAD', 'OPTIONS'):
                    return True, f"Read-only {role} ({auth_user.get('username', '')})"
                if role == 'operator':
                    return True, f"Operator ({auth_user.get('username', '')})"
                return False, "View-only role: this account cannot make changes"
            # Fallback for the legacy IP allow-list (open paths / no login).
            if is_admin_request(req): return True, "Host / authorized admin IP — full access"
            method = req.method
            path = req.path
            if path in ('/login', '/logout'): return True, "Login page"   # auth.py: everyone must be able to log in
            if method == 'GET' and any(path.startswith(ep) for ep in READ_ONLY_ENDPOINTS.get('GET', [])):
                return True, "Remote read-only access granted"
            if method in ['POST', 'PUT', 'DELETE', 'PATCH']:
                return False, "✋ View-only: only the host PC and Admin > Authorized IPs can make changes"
            return True, "Access granted"
            
        @app.route('/api/bank-methods', methods=['GET'])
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

        @app.route('/api/bank-methods/update', methods=['POST'])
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
                clear_config_cache()
                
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

        @app.route('/api/bank-methods/add', methods=['POST'])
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
                clear_config_cache()
                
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

        @app.route('/api/bank-methods/remove', methods=['POST'])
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
                clear_config_cache()
                
                global bank_method_map
                bank_method_map = methods
                
                return jsonify({
                    'success': True,
                    'message': f'Removed {bank}',
                    'bank': bank
                })
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/bank-methods/move', methods=['POST'])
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
                clear_config_cache()
                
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

        @app.route('/api/bank-methods/reload', methods=['POST'])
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

        @app.route('/api/bank-aliases', methods=['GET'])
        def api_get_bank_aliases():
            try:
                aliases = load_bank_aliases()
                return jsonify({'success': True, 'aliases': aliases, 'total': len(aliases)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/bank-aliases/add', methods=['POST'])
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
                clear_config_cache()
                bank_alias_map = new_aliases
                return jsonify({'success': True, 'find': find_text, 'replace': replace_code})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/bank-aliases/remove', methods=['POST'])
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
                clear_config_cache()
                bank_alias_map = aliases
                return jsonify({'success': True, 'removed': find_text})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/bank-aliases/reorder', methods=['POST'])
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

        @app.route('/api/bank-aliases/reload', methods=['POST'])
        def api_reload_bank_aliases():
            try:
                global bank_alias_map
                bank_alias_map = load_bank_aliases()
                return jsonify({'success': True, 'total': len(bank_alias_map)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
            
        @app.before_request
        def enforce_access_policy():
            allowed, msg = check_access_permission(request)
            if not allowed:
                if request.path != '/api/ui-state':  # panel auto-saves this constantly; not worth logging
                    self.log_message(f"🚫 Blocked {request.method} {request.path} from {request.remote_addr}", "warning")
                return jsonify({'success': False, 'error': msg, 'remote_access': True}), 403

        @app.after_request
        def add_cors(response):
            response.headers['Access-Control-Allow-Origin'] = '*'
            response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS, PUT, DELETE'
            if response.mimetype in ('text/html', 'text/css', 'text/javascript', 'application/javascript'):
                response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
                response.headers['Pragma'] = 'no-cache'
                response.headers['Expires'] = '0'
            return response

        @app.route('/api/popups/verification', methods=['GET'])
        @app.route('/api/wd/verification-pending', methods=['GET'])
        def api_verification_pending():
            with _verify_lock:
                for e in pending_verifications.values():
                    return jsonify({'success': True, 'pending': {
                        k: e[k] for k in ('ticket', 'expected', 'extracted', 'transfer_type', 'verdict')}})
            return jsonify({'success': True, 'pending': None})

        @app.route('/api/popups/verification/respond', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/name-checks', methods=['GET'])
        def api_name_checks():
            """Name-check history. ?verdict=VALID|NO MATCH|SS ERROR to filter."""
            want = (request.args.get('verdict') or '').strip().upper()
            with _name_check_lock:
                rows = [r for r in name_check_log if not want or r['verdict'] == want]
            counts = {}
            for r in rows: counts[r['verdict']] = counts.get(r['verdict'], 0) + 1
            return jsonify({'success': True, 'counts': counts, 'checks': list(reversed(rows))[:200]})

        @app.route('/api/health', methods=['GET', 'OPTIONS'])
        def api_health():
            """Enhanced health check endpoint with comprehensive diagnostics."""
            if request.method == 'OPTIONS':
                return '', 204
            
            # Quick health check (default)
            detailed = request.args.get('detailed', 'false').lower() == 'true'
            
            if detailed:
                # Comprehensive health check
                try:
                    from core.health_checker import get_health_checker
                    health_checker = get_health_checker()
                    
                    config = {
                        'database_path': os.path.join('data', 'transactions.db') if _USE_SQLITE_ACTIVE else None,
                        'critical_files': ['phone_ips.json', 'sheet_config.json', 'bot_config.json']
                    }
                    
                    health_result = health_checker.perform_full_check(config)
                    health_result['status'] = 'healthy' if health_result['overall_healthy'] else 'unhealthy'
                    health_result['port'] = WEB_PORT
                    health_result['app'] = APP_NAME
                    
                    return jsonify(health_result)
                    
                except Exception as e:
                    return jsonify({
                        'status': 'error',
                        'error': str(e),
                        'port': WEB_PORT,
                        'app': APP_NAME
                    }), 500
            else:
                # Quick health check
                return jsonify({
                    'status': 'ok',
                    'port': WEB_PORT,
                    'time': datetime.datetime.now().isoformat(),
                    'app': APP_NAME
                })

        @app.route('/', methods=['GET'])
        def index():
            """Root route: redirect authenticated users to flow selector"""
            from flask import redirect, url_for
            # If user is authenticated (checked by auth.py), show flow selector
            # Otherwise auth.py will redirect to /login
            return redirect('/flow-selector')

        @app.route('/flow-selector', methods=['GET'])
        def flow_selector():
            """Flow selector page - choose between Mystic, MACAN or MARKISA"""
            selector_path = os.path.join(base_dir, 'ui', 'flow_selector_public.html')
            if os.path.exists(selector_path):
                return flask_send_file(selector_path)
            return '<h1>Flow selector not found</h1>', 404

        @app.route('/mystic', methods=['GET'])
        def mystic_dashboard():
            """Mystic/MPOPLAY dashboard"""
            if os.path.exists(index_path):
                response = flask_send_file(index_path)
                # Prevent HTML caching - force browser to always fetch fresh HTML
                # This ensures cache busters (panel.css?v=X) are always up to date
                response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
                response.headers['Pragma'] = 'no-cache'
                response.headers['Expires'] = '0'
                return response
            return f'<h1>Mystic dashboard not found at {index_path}</h1>', 404

        @app.route('/octopus_logo.png', methods=['GET'])
        def octopus_logo():
            logo_path = os.path.join(base_dir, 'ui', 'octopus_logo.png')
            if os.path.exists(logo_path):
                return flask_send_file(logo_path, mimetype='image/png')
            return '', 404

        @app.route('/flow.png', methods=['GET'])
        @app.route('/macan.png', methods=['GET'])
        @app.route('/markisa.png', methods=['GET'])
        @app.route('/qqdewa.png', methods=['GET'])
        @app.route('/sepuh.png', methods=['GET'])
        def flow_logo():
            logo_path = os.path.join(base_dir, 'ui', os.path.basename(request.path))
            if os.path.exists(logo_path):
                return flask_send_file(logo_path, mimetype='image/png')
            return '', 404

        @app.route('/assets/<path:filename>', methods=['GET'])
        @app.route('/mystic/assets/<path:filename>', methods=['GET'])
        @app.route('/macan/assets/<path:filename>', methods=['GET'])
        @app.route('/markisa/assets/<path:filename>', methods=['GET'])
        @app.route('/qqdewa/assets/<path:filename>', methods=['GET'])
        @app.route('/sepuh/assets/<path:filename>', methods=['GET'])
        def shared_assets(filename):
            """Shared CSS/JS used by the flow panels (assets/panel.css, panel.js, ...)"""
            assets_dir = os.path.realpath(os.path.join(base_dir, 'assets'))
            full_path = os.path.realpath(os.path.join(assets_dir, filename))
            try:
                inside = os.path.commonpath([assets_dir, full_path]) == assets_dir
            except ValueError:
                inside = False
            if not inside or not os.path.isfile(full_path):
                return '', 404
            return flask_send_file(full_path, conditional=True, max_age=86400)

        @app.route('/api/log', methods=['GET'])
        def api_log():
            since = int(request.args.get('since', 0))
            with _log_lock:
                entries = [e for e in _log_buffer if e['id'] > since]
                latest = _log_seq
            return jsonify({'success': True, 'entries': entries, 'latest_id': latest})

        @app.route('/api/monitoring/status', methods=['GET'])
        def api_monitoring_status():
            return jsonify({
                'success': True, 'is_monitoring': self.is_monitoring, 'paused': queue_paused,
                'queue_size': processing_queue.qsize(), 'active_tasks': len(active_popups),
                'total_records': len(self.all_data), 'processed': len(self.processed_tickets), 'queued': len(self.queued_tickets),
            })

        # ── NODE IDENTITY / HEALTH / MASTER COMMAND ──────────────────────────
        # Lightweight endpoints for the Master Dashboard. They only expose safe
        # identity/status data and never the sync token.
        def _node_health_payload():
            wd_available = bool(WD_AGENT_AVAILABLE)
            wd_stats = {}
            if wd_available:
                try:
                    wd_stats = wd_agent.get_bot_stats() or {}
                except Exception as e:
                    wd_stats = {'error': str(e)}
            extra = {
                'queue_size': processing_queue.qsize(),
                'paused': queue_paused,
                'active_tasks': len(active_popups),
                'processing_now': len(processing_tickets),
                'processed_count': len(self.processed_tickets),
                'queued_count': len(self.queued_tickets),
                'total_records': len(self.all_data),
                'is_monitoring': bool(self.is_monitoring),
                'wd_available': wd_available,
                'wd_agent': {'available': wd_available, **wd_stats},
            }
            try:
                import auth as _auth_module
                extra.update(_auth_module.activity_summary())
            except Exception:
                pass
            try:
                return _node_identity.health(extra)
            except Exception:
                return {'status': 'online', 'node_id': '', **extra}

        @app.route('/api/node/info', methods=['GET'])
        def api_node_info():
            info = _node_identity.info() if _node_identity else {}
            return jsonify({'success': True, **info, 'app': APP_NAME,
                            'capabilities': ['mpobot', 'queue', 'monitoring',
                                             'wd_agent', 'screenshots', 'sso']})

        @app.route('/api/ui-ping', methods=['POST', 'OPTIONS'])
        def api_ui_ping():
            if request.method == 'OPTIONS': return '', 204
            return jsonify({'success': True})

        @app.route('/api/node/health', methods=['GET'])
        def api_node_health():
            payload = _node_health_payload()
            payload['success'] = True
            return jsonify(payload)

        @app.route('/api/node/command', methods=['POST', 'OPTIONS'])
        def api_node_command():
            if request.method == 'OPTIONS': return '', 204
            user = getattr(g, 'user', None) or {}
            # Master can call with the shared sync token (accepted by auth guard as admin).
            if user.get('role') not in ('admin',):
                return jsonify({'success': False, 'error': 'Admin or Master token required'}), 403
            data = request.get_json(force=True, silent=True) or {}
            command = str(data.get('command') or '').strip()
            try:
                if command == 'get_health':
                    pass
                elif command == 'pause_queue':
                    if not queue_paused: self.toggle_queue_pause()
                elif command == 'resume_queue':
                    if queue_paused: self.toggle_queue_pause()
                elif command == 'set_queue_paused':
                    want = bool(data.get('paused'))
                    if want != queue_paused: self.toggle_queue_pause()
                elif command == 'start_wd':
                    if not WD_AGENT_AVAILABLE:
                        return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
                    if wd_agent.start_site('mystic') is False:
                        return jsonify({'success': False, 'error': 'WD Agent is still stopping — try again'}), 409
                elif command == 'stop_wd':
                    if not WD_AGENT_AVAILABLE:
                        return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
                    wd_agent.stop_site('mystic')
                elif command == 'hard_stop_wd':
                    if not WD_AGENT_AVAILABLE:
                        return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
                    wd_agent.hard_stop_bot()
                else:
                    return jsonify({'success': False,
                                    'error': f'Unknown command: {command or "(empty)"}'}), 400
                try:
                    import auth as _auth
                    node_id = _node_identity.info().get('node_id', '') if _node_identity else ''
                    _auth.log_action(f'Master command: {command}', target_node=node_id)
                except Exception:
                    pass
                time.sleep(0.15)
                return jsonify({'success': True, 'command': command,
                                'health': _node_health_payload()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # ═══════════════ NO-REMARK TICKETS API ═══════════════
        @app.route('/api/wd-agent/no-remark-tickets', methods=['GET'])
        def api_no_remark_tickets():
            """Get all tickets with missing remarks"""
            try:
                tickets = self.get_no_remark_tickets()
                return jsonify({'success': True, 'tickets': list(tickets.values()), 'count': len(tickets)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd-agent/update-remark', methods=['POST', 'OPTIONS'])
        @app.route('/api/wd-agent/mark-handled', methods=['POST', 'OPTIONS'])
        def api_update_no_remark():
            """Mark a no-remark ticket as handled (persisted so it stays hidden)"""
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                ticket_id = str(data.get('ticket_id', '')).strip()
                note = str(data.get('remark', '') or data.get('note', '')).strip()
                if not ticket_id:
                    return jsonify({'success': False, 'error': 'ticket_id required'}), 400
                handled = self.mark_no_remark_ticket_handled(ticket_id, note)
                if handled:
                    return jsonify({'success': True, 'message': 'Ticket marked as handled'})
                else:
                    return jsonify({'success': False, 'error': 'Ticket not found in no-remark tracking'}), 404
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd-agent/clear-no-remark', methods=['POST', 'OPTIONS'])
        def api_clear_no_remark():
            """Clear all no-remark tickets"""
            if request.method == 'OPTIONS': return '', 204
            try:
                self.clear_no_remark_tickets()
                return jsonify({'success': True, 'message': 'All no-remark tickets cleared'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/tickets/remove-bulk', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/monitoring/start', methods=['POST', 'OPTIONS'])
        def api_monitoring_start():
            if request.method == 'OPTIONS': return '', 204
            if self.is_monitoring: return jsonify({'success': False, 'error': 'Already monitoring'})
            threading.Thread(target=self.start_monitoring, daemon=True).start()
            return jsonify({'success': True, 'message': 'Monitoring started'})

        @app.route('/api/monitoring/stop', methods=['POST', 'OPTIONS'])
        def api_monitoring_stop():
            if request.method == 'OPTIONS': return '', 204
            self.stop_monitoring()
            return jsonify({'success': True, 'message': 'Monitoring stopped'})

        @app.route('/api/monitoring/scan', methods=['POST', 'OPTIONS'])
        def api_monitoring_scan():
            if request.method == 'OPTIONS': return '', 204
            threading.Thread(target=self.run_single_collection_direct_manual, daemon=True).start()
            return jsonify({'success': True, 'message': 'Single scan started'})

        # ── Mark tickets "<today> DONE MANUAL" on the Mystic withdraw list ──
        @app.route('/api/ticket/mark-sent', methods=['POST', 'OPTIONS'])
        def api_ticket_mark_sent():
            if request.method == 'OPTIONS': return '', 204
            try:
                data = request.get_json(force=True, silent=True) or {}
                raw = data.get('tickets', data.get('ticket', ''))
                if isinstance(raw, str):
                    raw = re.split(r'[\s,;]+', raw)
                tickets, seen = [], set()
                for t in raw:
                    t = str(t).strip()
                    if t and t not in seen:
                        seen.add(t); tickets.append(t)
                if not tickets:
                    return jsonify({'success': False, 'error': 'No ticket ID given'}), 400
                if len(tickets) > 200:
                    return jsonify({'success': False, 'error': 'Max 200 tickets per request'}), 400
                # ✅ remark text typed in the web panel (saved as the new default); empty -> saved/default
                remark_label = None
                if str(data.get('remark_text', '')).strip():
                    remark_label = self.set_mark_remark_text(data.get('remark_text'))
                job_id = f"{int(time.time() * 1000)}{random.randint(100, 999)}"
                job = {'id': job_id, 'status': 'running', 'total': len(tickets),
                       'done': 0, 'results': [], 'error': None}
                with self._mark_jobs_lock:
                    self._mark_jobs[job_id] = job
                    for old in list(self._mark_jobs)[:-20]:      # keep last 20 jobs
                        self._mark_jobs.pop(old, None)
                threading.Thread(target=self._run_mark_job, args=(job, tickets, remark_label),
                                 daemon=True, name="MarkSentJob").start()
                return jsonify({'success': True, 'job_id': job_id, 'total': len(tickets)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/ticket/mark-sent/<job_id>', methods=['GET'])
        def api_ticket_mark_sent_status(job_id):
            with self._mark_jobs_lock:
                job = self._mark_jobs.get(job_id)
                if not job:
                    return jsonify({'success': False, 'error': 'Unknown job'}), 404
                return jsonify({'success': True, **json.loads(json.dumps(job))})

        @app.route('/api/ticket/mark-config', methods=['GET', 'POST', 'OPTIONS'])
        def api_ticket_mark_config():
            if request.method == 'OPTIONS': return '', 204
            try:
                if request.method == 'POST':
                    data = request.get_json(force=True, silent=True) or {}
                    text = self.set_mark_remark_text(data.get('remark_text', ''))
                    self.log_message(f"✅ Mark remark text saved: {text}", "success")
                else:
                    text = self.get_mark_remark_text()
                return jsonify({'success': True, 'remark_text': text, 'default': self.ALREADY_SENT_TEXT})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/devices/config', methods=['GET'])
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

        @app.route('/api/devices/save', methods=['POST', 'OPTIONS'])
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
                        for key in ['enabled', 'ewallet', 'interbank', 'use_device1_interbank']:
                            if key in settings: self.device_config[dn]['banks'][bank][key] = bool(settings[key])
                        if 'name' in settings: self.device_config[dn]['banks'][bank]['name'] = str(settings['name']).strip()[:40]
                        if 'source' in settings:
                            self.device_config[dn]['banks'][bank]['source'] = str(settings['source']).strip()[:120]
                        if settings.get('password'):
                            self.device_config[dn]['banks'][bank]['password'] = str(settings['password'])
                        if settings.get('pin'):
                            self.device_config[dn]['banks'][bank]['pin'] = str(settings['pin']).strip()
                self.save_phone_ips()
                self.update_available_devices()
                self._check_device_overlap()
                # ✅ Return the config exactly as persisted (post-sanitization,
                # e.g. name truncated to 40 chars) so the frontend can apply it
                # directly instead of doing a second GET round-trip. That second
                # round-trip was the actual source of the "need to refresh first"
                # feeling — the backend was already updated instantly, but the
                # UI had a window where it hadn't re-fetched yet.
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
            return get_shared_config_path('sheet_config.json')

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

        @app.route('/api/sheet/config', methods=['GET', 'POST', 'OPTIONS'])
        def api_sheet_config():
            if request.method == 'OPTIONS': return '', 204
            try:
                import sheet_logger as _sl
            except Exception:
                return jsonify({'success': False, 'error': 'sheet_logger.py not found next to Mpobot.py'}), 500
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

        @app.route('/api/sheet/test', methods=['POST', 'OPTIONS'])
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

        # ══════════════════════════════════════════════════════════════════════
        # REMOTE CONFIG SYNC (GitHub-based)
        # ══════════════════════════════════════════════════════════════════════
        @app.route('/api/remote-config/status', methods=['GET'])
        def api_remote_config_status():
            """Return current remote config settings (no secret exposure)."""
            try:
                import remote_config as _rc
                return jsonify({'success': True, 'status': _rc.get_status()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/remote-config/settings', methods=['POST', 'OPTIONS'])
        def api_remote_config_save_settings():
            """Save GitHub URLs and token to remote_config_settings.json."""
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

        @app.route('/api/remote-config/sync', methods=['POST', 'OPTIONS'])
        def api_remote_config_sync():
            """Pull latest config files from GitHub and hot-reload them."""
            if request.method == 'OPTIONS': return '', 204
            try:
                import remote_config as _rc
                self.log_message("🔄 Manual config sync triggered from web panel...", "info")

                def _log(msg):
                    self.log_message(msg, "info")

                result = _rc.sync_all(log_fn=_log)

                # Hot-reload any file that was updated
                updated = result.get('updated', [])
                reload_msgs = []

                if 'bot_config.json' in updated:
                    try:
                        cfg_path = os.path.join(_get_base_path(), 'config', 'bot_config.json')
                        with open(cfg_path, 'r', encoding='utf-8') as f:
                            new_cfg = json.load(f)
                        self.config.update(new_cfg)
                        reload_msgs.append("bot_config.json reloaded ✅")
                        self.log_message("♻️ bot_config.json hot-reloaded", "success")
                    except Exception as e:
                        reload_msgs.append(f"bot_config.json reload failed: {e}")
                        self.log_message(f"⚠️ bot_config.json hot-reload failed: {e}", "warning")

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

        # ══════════════════════════════════════════════════════════════════════
        # AUTO-UPDATER — check / download / install new versions
        #   GET  /api/update/status    → local version, settings, last check
        #   POST /api/update/settings  → save update settings
        #   POST /api/update/check     → check now
        #   POST /api/update/apply     → install {kind: "code" | "full"}
        # ══════════════════════════════════════════════════════════════════════
        def _update_log(msg):
            try:
                self.log_message(msg, "info")
            except Exception:
                pass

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
            if request.method == 'OPTIONS': return '', 204
            if not UPDATER_AVAILABLE:
                return _update_unavailable()
            try:
                data = request.get_json(force=True, silent=True) or {}
                current = updater.load_settings()
                for key in (
                    'enabled', 'manifest_url', 'github_repo', 'branch', 'github_token',
                    'check_on_start', 'check_interval_hours', 'auto_download',
                    'auto_apply_code', 'auto_apply_full', 'channel',
                ):
                    if key in data:
                        current[key] = data[key]
                updater.save_settings(current)
                self.log_message("💾 Update settings saved", "success")
                return jsonify({'success': True, 'settings': updater.public_settings()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/update/check', methods=['POST', 'OPTIONS'])
        def api_update_check():
            if request.method == 'OPTIONS': return '', 204
            if not UPDATER_AVAILABLE:
                return _update_unavailable()
            try:
                result = updater.check_for_update(log_fn=_update_log)
                return jsonify({'success': bool(result.get('success')), 'result': result})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/update/start', methods=['POST', 'OPTIONS'])
        def api_update_start():
            if request.method == 'OPTIONS': return '', 204
            if not UPDATER_AVAILABLE:
                return _update_unavailable()
            try:
                data = request.get_json(force=True, silent=True) or {}
                kind = str(data.get('kind') or 'auto').strip().lower()
                res = updater.start_update_job(
                    kind=kind,
                    force=bool(data.get('force')),
                    log_fn=_update_log,
                )
                code = 202 if res.get('success') else (409 if res.get('busy') else 400)
                return jsonify(res), code
            except Exception as e:
                self.log_message(f"❌ Could not start update: {e}", "error")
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
            if request.method == 'OPTIONS': return '', 204
            if not UPDATER_AVAILABLE:
                return _update_unavailable()
            try:
                res = updater.restart_app()
                return jsonify(res), (200 if res.get('success') else 400)
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/update/apply', methods=['POST', 'OPTIONS'])
        def api_update_apply():
            if request.method == 'OPTIONS': return '', 204
            if not UPDATER_AVAILABLE:
                return _update_unavailable()
            try:
                data = request.get_json(force=True, silent=True) or {}
                kind = (data.get('kind') or 'code').lower()

                check = updater.check_for_update(log_fn=_update_log)
                if not check.get('success'):
                    return jsonify({'success': False, 'error': check.get('error') or 'Update check failed'}), 400
                if not check.get('update_available') and kind == 'code' and not data.get('force'):
                    return jsonify({'success': True, 'result': check, 'message': 'Already up to date'})
                if kind == 'full' and not check.get('full_available'):
                    return jsonify({
                        'success': False,
                        'error': 'Full update package is not available for this release. Use Update Now for the code update.'
                    }), 400

                info = updater.download_update(kind, manifest=check.get('manifest'), log_fn=_update_log)

                if kind == 'full':
                    updater.apply_full_update(info['staging'], log_fn=_update_log)
                    updater.record_installed_version(check.get('manifest', {}), full_applied=True)
                    # Exit codes: new supervisor listens for 4, old supervisors treat anything
                    # other than 0/3 as a crash, so old installs must keep exiting with 0.
                    full_exit_code = 4 if os.environ.get('SUPERVISOR_PROTOCOL') == '2' else 0
                    threading.Timer(2.0, lambda c=full_exit_code: os._exit(c)).start()
                    return jsonify({
                        'success': True, 'result': check,
                        'message': 'Restarting now to finish the full update…',
                    })

                applied = updater.apply_code_update(info['staging'], log_fn=_update_log)
                updater.record_installed_version(check.get('manifest', {}))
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
                should_restart = (getattr(sys, 'frozen', False)
                                  and os.environ.get('SUPERVISOR_PROTOCOL') == '2')
                if should_restart:
                    threading.Timer(2.0, lambda: os._exit(3)).start()
                return jsonify({
                    'success': True,
                    'result': check,
                    'applied': applied,
                    'reload_messages': reload_msgs,
                    'restart_recommended': restart_recommended,
                    'restarting': should_restart,
                    'message': ('Update installed. Restarting now to load the new code…'
                                if should_restart else
                                'Update installed. Restart the app if you updated wd_agent.py or updater.py.'),
                })
            except Exception as e:
                self.log_message(f"❌ Update failed: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/browser/open', methods=['POST', 'OPTIONS'])
        def api_browser_open():
            if request.method == 'OPTIONS': return '', 204
            try:
                self.open_browser()
                return jsonify({'success': True, 'message': 'Chrome launched with --remote-debugging-port=9222'})
            except Exception as e:
                self.log_message(f"❌ Failed to launch Chrome via API: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        # ══════════════════════════════════════════════════════════════════════
        # AGENT SETTINGS — Mystic URL, Teams URL, Bank Passwords & PINs
        #   GET  /api/agent-settings  → current settings (passwords masked)
        #   POST /api/agent-settings  → save & hot-reload; empty string = keep old value
        # ══════════════════════════════════════════════════════════════════════
        @app.route('/api/agent-settings', methods=['GET', 'POST', 'OPTIONS'])
        def api_agent_settings():
            if request.method == 'OPTIONS': return '', 204

            if request.method == 'GET':
                try:
                    settings = self._load_agent_settings()
                    # Mask credential values for display — send flag instead of actual value
                    safe = {
                        'mystic_url': settings.get('mystic_url', ''),
                        'mystic_list_url': settings.get('mystic_list_url', ''),
                        'teams_url': settings.get('teams_url', ''),
                        'teams_gc_names': (wd_agent.get_teams_gc_names() if WD_AGENT_AVAILABLE else []),
                        'mystic_table': (wd_agent.get_mystic_table() if WD_AGENT_AVAILABLE else {}),
                        'wdlist_table': {'current': self._wdlist_merge(settings.get('wdlist_table')),
                                         'defaults': self._wdlist_merge(None)},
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

            # POST — save changes
            try:
                data = request.get_json(force=True, silent=True) or {}
                current = self._load_agent_settings()

                # URL fields — only update if a non-empty value was sent
                for key in ('mystic_url', 'mystic_list_url', 'teams_url'):
                    val = str(data.get(key, '')).strip()
                    if val:
                        current[key] = val

                # Mystic table layout (column numbers)
                if isinstance(data.get('mystic_table'), dict):
                    current['mystic_table'] = data['mystic_table']

                # WD list table layout (table id, button ids, column numbers)
                if isinstance(data.get('wdlist_table'), dict):
                    current['wdlist_table'] = self._clean_wdlist_table(data['wdlist_table'])
                    self._wdlist_cfg = self._wdlist_merge(current['wdlist_table'])   # hot-reload, no restart

                # Teams GC renames: {original GC name: new name}
                if isinstance(data.get('teams_gc_renames'), dict):
                    current['teams_gc_renames'] = {
                        str(k).strip(): str(v).strip()
                        for k, v in data['teams_gc_renames'].items()
                        if str(k).strip() and str(v).strip() and str(k).strip() != str(v).strip()
                    }

                # Bank credentials — only update if non-empty
                for bank, creds in data.get('bank_credentials', {}).items():
                    bank_up = bank.upper()
                    if bank_up not in current['bank_credentials']:
                        current['bank_credentials'][bank_up] = {}
                    if creds.get('password', '').strip():
                        current['bank_credentials'][bank_up]['password'] = creds['password'].strip()
                    if creds.get('pin', '').strip():
                        current['bank_credentials'][bank_up]['pin'] = creds['pin'].strip()

                self._save_agent_settings(current)

                # Hot-reload mystic list URL on this instance
                self.target_url = current.get('mystic_list_url', self.target_url)

                # Hot-reload wd_agent's URL globals (if loaded)
                if WD_AGENT_AVAILABLE:
                    try:
                        wd_agent.update_agent_settings(current)
                    except Exception as e:
                        self.log_message(f"⚠️ wd_agent hot-reload failed: {e}", "warning")

                self.log_message("💾 Agent settings saved", "success")
                return jsonify({'success': True, 'message': 'Settings saved successfully. URL changes take effect on next bot restart.'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/autoremark-template', methods=['GET', 'POST', 'OPTIONS'])
        def api_autoremark_template():
            """GET/POST the auto-remark template from bot_config.json"""
            if request.method == 'OPTIONS': return '', 204

            cfg_path = os.path.join(_get_base_path(), 'config', 'bot_config.json')
            default_template = 'WD USE {BANK} ({DEVICE}) - {STATUS}'

            def read_config():
                if os.path.exists(cfg_path):
                    with open(cfg_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        return data
                return {}

            if request.method == 'GET':
                try:
                    template = read_config().get('auto_remark_template', default_template)
                    return jsonify({'success': True, 'template': template})
                except Exception as e:
                    return jsonify({'success': False, 'error': str(e)}), 500

            # POST — save template
            try:
                data = request.get_json(force=True, silent=True) or {}
                template = str(data.get('template', '')).strip()

                if not template:
                    return jsonify({'success': False, 'error': 'Template cannot be empty'}), 400

                # Validate that required variables are present
                if '{BANK}' not in template or '{DEVICE}' not in template or '{STATUS}' not in template:
                    return jsonify({'success': False, 'error': 'Template must contain {BANK}, {DEVICE}, and {STATUS} variables'}), 400

                # Load, update, and save
                os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
                cfg = read_config()

                cfg['auto_remark_template'] = template

                tmp_path = cfg_path + '.tmp'
                with open(tmp_path, 'w', encoding='utf-8') as f:
                    json.dump(cfg, f, indent=2, ensure_ascii=False)
                os.replace(tmp_path, cfg_path)

                # Hot-reload into memory
                self.config['auto_remark_template'] = template

                self.log_message(f"💾 Auto-remark template saved: {template}", "success")
                return jsonify({'success': True, 'message': 'Template saved successfully. Takes effect immediately.'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/devices/find', methods=['POST', 'OPTIONS'])
        def api_devices_find():
            if request.method == 'OPTIONS': return '', 204
            output = self.find_device_ips()
            return jsonify({'success': True, 'output': output,
                            'devices': self._parse_adb_devices(output)})

        # ═══════════ DEVICE NAMES (shared phone_ips.json — used by every flow) ═══════════
        @app.route('/api/device_names', methods=['GET', 'POST', 'OPTIONS'])
        def api_device_names():
            """GET / POST the name + IP of each phone (Device1_Name … Device6_Name).

            POST body:
              {"Device1": "AHMAD"}                      (name only)
              {"Device1": {"name": "AHMAD", "ip": "10.0.0.1"}}   (name + IP)
            """
            if request.method == 'OPTIONS': return '', 204
            path = get_shared_config_path('phone_ips.json')
            try:
                data = {}
                if os.path.exists(path):
                    try:
                        with open(path, 'r', encoding='utf-8-sig') as f:
                            data = json.load(f)
                    except Exception:
                        data = {}
                if request.method == 'POST':
                    payload = request.get_json(force=True, silent=True) or {}
                    for i in range(1, 7):
                        dn = f'Device{i}'
                        if dn not in payload:
                            continue
                        val = payload[dn]
                        if isinstance(val, dict):
                            if 'name' in val:
                                data[f'{dn}_Name'] = str(val.get('name') or '').strip()[:40]
                            if 'ip' in val:
                                data[f'{dn}_IP'] = str(val.get('ip') or '').strip()[:64]
                        else:
                            data[f'{dn}_Name'] = str(val or '').strip()[:40]
                    tmp = path + '.tmp'
                    with open(tmp, 'w', encoding='utf-8') as f:
                        json.dump(data, f, indent=2)
                    os.replace(tmp, path)
                    # keep every running flow in sync (one shared config file)
                    for srv in _SHARED_DEVICE_SERVERS:
                        try:
                            _reload = (getattr(srv, 'load_saved_ips', None)
                                       or getattr(srv, '_load_saved_ips', None))
                            if _reload:
                                _reload()
                        except Exception:
                            pass
                    for i in range(1, 7):
                        dn = f'Device{i}'
                        if dn in self.device_config:
                            self.device_config[dn]['name'] = str(data.get(f'{dn}_Name', '')).strip()
                            self.device_config[dn]['ip'] = str(data.get(f'{dn}_IP', '')).strip()
                    self.update_available_devices()
                    self.log_message("📱 Device names saved", "success")
                names = {f'Device{i}': str(data.get(f'Device{i}_Name', '')).strip()
                         for i in range(1, 7)}
                ips = {f'Device{i}': str(data.get(f'Device{i}_IP', '')).strip()
                       for i in range(1, 7)}
                return jsonify({'success': True, 'names': names, 'ips': ips})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/popups', methods=['GET'])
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

        @app.route('/api/popups/stop', methods=['POST', 'OPTIONS'])
        def api_popups_stop():
            if request.method == 'OPTIONS': return '', 204
            data = request.get_json(force=True, silent=True) or {}
            ticket = str(data.get('ticket', ''))
            if ticket in active_popups:
                active_popups[ticket].stop_automation()
                return jsonify({'success': True})
            return jsonify({'success': False, 'error': 'Task not found'}), 404

        @app.route('/api/transactions', methods=['GET'])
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
            

        @app.route('/api/ticket/status', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/stats', methods=['GET'])
        def api_stats():
            return jsonify({
                'success': True, 'queue_size': processing_queue.qsize(), 'paused': queue_paused,
                'processed_count': len(self.processed_tickets), 'queued_count': len(self.queued_tickets),
                'removed_count': len(self.removed_tickets), 'active_tasks': len(active_popups),
                'total_records': len(self.all_data), 'processing_now': len(processing_tickets),
            })
        
        # ── PERFORMANCE MONITORING ENDPOINTS ──
        @app.route('/api/performance', methods=['GET'])
        def api_performance():
            """Get performance metrics and statistics."""
            try:
                from core.performance_monitor import get_performance_monitor
                perf = get_performance_monitor()
                stats = perf.get_statistics()
                return jsonify({'success': True, 'performance': stats})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
        
        @app.route('/api/cache/stats', methods=['GET'])
        def api_cache_stats():
            """Get cache statistics."""
            try:
                from core.cache_manager import get_cache_manager
                cache_mgr = get_cache_manager()
                return jsonify({'success': True, 'cache': cache_mgr.get_stats()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
        
        @app.route('/api/memory', methods=['GET'])
        def api_memory():
            """Get memory usage statistics."""
            try:
                from core.memory_optimizer import get_memory_optimizer
                mem_opt = get_memory_optimizer()
                return jsonify({'success': True, 'memory': mem_opt.get_memory_usage()})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
        
        @app.route('/api/memory/optimize', methods=['POST'])
        def api_memory_optimize():
            """Trigger memory optimization."""
            try:
                from core.memory_optimizer import get_memory_optimizer
                mem_opt = get_memory_optimizer()
                result = mem_opt.optimize_memory()
                return jsonify({'success': True, 'optimization': result})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
        
        @app.route('/api/cache/clear', methods=['POST'])
        def api_cache_clear():
            """Clear all caches."""
            try:
                from core.cache_manager import get_cache_manager
                cache_mgr = get_cache_manager()
                cache_mgr.clear_all()
                return jsonify({'success': True, 'message': 'All caches cleared'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/ticket/remove', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/tickets/exists', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/queue/pause', methods=['POST', 'OPTIONS'])
        def api_queue_pause():
            if request.method == 'OPTIONS': return '', 204
            self.toggle_queue_pause()
            time.sleep(0.1)
            return jsonify({'success': True, 'paused': queue_paused})

        @app.route('/api/queue/process-all', methods=['POST', 'OPTIONS'])
        def api_queue_process_all():
            if request.method == 'OPTIONS': return '', 204
            added = self.queue_all_pending()
            return jsonify({'success': True, 'added': added})

        @app.route('/api/queue/clear', methods=['POST', 'OPTIONS'])
        def api_queue_clear():
            if request.method == 'OPTIONS': return '', 204
            self.clear_processing_queue()
            return jsonify({'success': True})

        @app.route('/api/queue/retry-add', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/manual/add', methods=['POST', 'OPTIONS'])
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
            

        @app.route('/api/bulk/add', methods=['POST', 'OPTIONS'])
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

        @app.route('/api/wd/checker/config', methods=['GET', 'POST'])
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

        @app.route('/api/wd/checker/status', methods=['GET'])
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
        @app.route('/api/wd/checker/test', methods=['POST', 'OPTIONS'])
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
                    site_id='mystic'
                )
                return jsonify({'success': True, 'manual_id': manual_id})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/checker/test/<manual_id>', methods=['GET'])
        def api_wd_checker_test_result(manual_id):
            if not WD_AGENT_AVAILABLE or not hasattr(wd_agent, 'get_manual_check_result'):
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                res = wd_agent.get_manual_check_result(manual_id)
                return jsonify({'success': True, 'result': res})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/stats', methods=['GET'])
        def api_wd_stats():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                stats = wd_agent.get_bot_stats('mystic')
                return jsonify({'success': True, **stats})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/start', methods=['POST'])
        def api_wd_start():
            if not WD_AGENT_AVAILABLE:
                return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                result = wd_agent.start_site('mystic')
                if result is False:
                    return jsonify({
                        'success': False,
                        'error': 'Previous bot thread still stopping — wait 5 seconds and try again'
                    }), 409
                return jsonify({'success': True, 'running': True, 'message': 'Mystic flow started'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/stop', methods=['POST'])
        def api_wd_stop():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.stop_site('mystic')
                return jsonify({'success': True, 'running': False, 'message': 'Mystic flow paused'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        # ✅ NEW: Hard Stop endpoint to force kill the browser if needed
        @app.route('/api/wd/hard-stop', methods=['POST'])
        def api_wd_hard_stop():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                wd_agent.hard_stop_bot()
                return jsonify({'success': True, 'running': False, 'message': 'WD Bot hard stopped (browser closed)'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/config', methods=['GET', 'POST'])
        def api_wd_config():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            if request.method == 'GET':
                cfg = wd_agent.get_site_config('mystic')
                cfg.update({
                    'auto_check_reply_enabled': bool(wd_agent.config.get('auto_check_reply_enabled', True)),
                    'auto_screenshot_enabled': bool(wd_agent.config.get('auto_screenshot_enabled', True)),
                    'auto_reject_enabled': bool(wd_agent.config.get('auto_reject_enabled', True)),
                    'running': bool(wd_agent.config.get('running', False)),
                })
                return jsonify({'success': True, 'config': cfg})
            try:
                data = request.json or {}
                wd_agent.update_bot_config(
                    auto_check_reply_enabled=data.get('auto_check_reply_enabled'),
                    auto_screenshot_enabled=data.get('auto_screenshot_enabled'),
                    auto_reject_enabled=data.get('auto_reject_enabled'),
                )
                wd_agent.update_site_config(
                    'mystic',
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
                    ask_note_keywords=data.get('ask_note_keywords'),
                    hold_user_reasons=data.get('hold_user_reasons'),
                    hold_user_dates=data.get('hold_user_dates'),
                    hold_remark=data.get('hold_remark'),
                    url=data.get('url'),
                    list_url=data.get('list_url'),
                )
                return jsonify({'success': True, 'message': 'Config updated'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500
            
        @app.route('/api/wd/approve', methods=['POST'])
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

        @app.route('/api/wd/remove-pending', methods=['POST'])
        def api_wd_remove_pending():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                data = request.json or {}
                still_checking = wd_agent.remove_pending_ticket(data.get('ticket_id', ''))
                return jsonify({'success': True, 'message': 'Removed', 'still_checking': bool(still_checking)})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-pending', methods=['POST'])
        def api_wd_clear_pending():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_pending('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-screenshots', methods=['POST'])
        def api_wd_clear_screenshots():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_screenshot_checks('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-approved', methods=['POST'])
        def api_wd_clear_approved():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_approved('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-rejected', methods=['POST'])
        def api_wd_clear_rejected():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_rejected('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-no-reply', methods=['POST'])
        def api_wd_clear_no_reply():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_no_reply('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/wd/clear-ss-errors', methods=['POST'])
        def api_wd_clear_ss_errors():
            if not WD_AGENT_AVAILABLE: return jsonify({'success': False, 'error': 'WD Agent not available'}), 503
            try:
                count = wd_agent.clear_all_ss_errors('mystic')
                return jsonify({'success': True, 'cleared': count})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500

        @app.route('/api/banks/status', methods=['GET'])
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

        @app.route('/api/banks/reload', methods=['POST', 'OPTIONS'])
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
        
        
        @app.route('/api/screenshots/list', methods=['GET'])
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


        @app.route('/api/screenshots/search', methods=['GET'])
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

        @app.route('/api/screenshots/<path:filename>', methods=['GET'])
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
        

        @app.route('/api/screenshots_thumb/<path:filename>', methods=['GET'])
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
        @app.route('/api/backup/list', methods=['GET'])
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
                                try:
                                    images.append({'name': f, 'url': f'/api/backup/{site}/{f}', 'size': os.path.getsize(file_path), 'modified': os.path.getmtime(file_path)})
                                except Exception:
                                    pass
                        result.append({'site': site, 'images': images})
                    except Exception: pass
            return jsonify(result)

        @app.route('/api/backup/<path:filename>', methods=['GET'])
        def api_serve_backup(filename):
            full_path = os.path.normpath(os.path.join(self.backup_dir, filename.replace('/', os.sep)))
            if not full_path.startswith(self.backup_dir) or not os.path.exists(full_path):
                return jsonify({'error': 'File not found'}), 404
            return flask_send_file(full_path, mimetype='image/png' if filename.lower().endswith('.png') else 'image/jpeg', conditional=True, max_age=86400)

        @app.route('/api/backup_screenshots', methods=['POST'])
        def api_backup_screenshots():
            if not self.is_backup_allowed(request):
                return jsonify({'success': False, 'error': 'Access denied: IP not authorized'}), 403
            threading.Thread(target=self.run_backup_task, daemon=True).start()
            return jsonify({'success': True, 'message': 'Backup started in background.'})

        @app.route('/api/backup_folder/<path:foldername>', methods=['POST'])
        def api_backup_folder(foldername):
            threading.Thread(target=self.run_folder_backup_task, args=(foldername,), daemon=True).start()
            return jsonify({'success': True, 'message': f'Backup of {foldername} started.'})

        @app.route('/api/clear_backup_folder/<path:foldername>', methods=['POST'])
        def api_clear_backup_folder(foldername):
            folder_path = os.path.join(self.backup_dir, os.path.basename(foldername))
            if os.path.exists(folder_path) and os.path.isdir(folder_path):
                shutil.rmtree(folder_path)
                self.log_message(f"🗑 Deleted backup folder {foldername}", "success")
                return jsonify({'success': True})
            return jsonify({'error': 'Folder not found'}), 404

        @app.route('/api/clear_backup', methods=['POST'])
        def api_clear_backup():
            if not self.is_backup_allowed(request):
                return jsonify({'success': False, 'error': 'Access denied'}), 403
            if os.path.exists(self.backup_dir):
                shutil.rmtree(self.backup_dir)
                os.makedirs(self.backup_dir, exist_ok=True)
                self.log_message("🗑 Backup folder emptied", "success")
            return jsonify({'success': True})

        @app.route('/api/get-client-ip', methods=['GET'])
        def api_get_client_ip():
            client_ip = self.get_client_ip(request)
            return jsonify({'ip': client_ip, 'backup_allowed': self.is_backup_allowed(request)})

        @app.route('/api/access-mode', methods=['GET'])
        def api_access_mode():
            """Tells the page if this PC may write (local, or IP listed in Admin > Authorized IPs)."""
            client_ip = get_client_ip_real(request)
            local = is_local_request(request)
            authorized = bool(is_admin_request(request))
            return jsonify({'success': True, 'ip': client_ip, 'local': local, 'authorized': authorized})

        @app.route('/api/admin/authorized-ips', methods=['GET'])
        def api_get_authorized_ips():
            return jsonify({'success': True, 'ips': authorized_ips})

        @app.route('/api/admin/authorized-ips', methods=['POST'])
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
        
        @app.route('/api/ui-state', methods=['GET', 'POST'])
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

        @app.route('/api/clear_cache', methods=['POST'])
        def api_clear_cache():
            try:
                cache.clear()
                self.log_message("🔄 Screenshot cache cleared via API", "info")
                return jsonify({'success': True, 'message': 'Cache cleared'})
            except Exception as e:
                return jsonify({'success': False, 'error': str(e)}), 500


        @app.route('/api/test/create_screenshot', methods=['POST'])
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

        # ══════════════════════════════════════════════════════════════════════
        # MACAN FLOW INTEGRATION
        # ══════════════════════════════════════════════════════════════════════
        # the Mystic flow itself shares the same phone_ips.json
        _SHARED_DEVICE_SERVERS.append(self)

        try:
            from flows.macan_server import create_macan_blueprint, MacanWDServer
            macan_srv = MacanWDServer(base_dir=base_dir)
            _SHARED_DEVICE_SERVERS.append(macan_srv)
            macan_srv.startup()
            macan_bp = create_macan_blueprint(macan_srv, base_dir)
            app.register_blueprint(macan_bp, url_prefix='/macan')
            self.log_message("🐯 MACAN flow registered at /macan", "success")
        except ImportError as e:
            self.log_message(f"⚠️ MACAN server not available: {e}", "warning")
        except Exception as e:
            self.log_message(f"❌ MACAN integration failed: {e}", "error")

        # ══════════════════════════════════════════════════════════════════════
        # MARKISA FLOW INTEGRATION (shares banks/ and device locks with Mystic)
        # ══════════════════════════════════════════════════════════════════════
        try:
            from flows.markisa_server import create_markisa_blueprint, MarkisaWDServer
            markisa_srv = MarkisaWDServer(base_dir=base_dir)
            _SHARED_DEVICE_SERVERS.append(markisa_srv)
            markisa_srv.startup()
            markisa_bp = create_markisa_blueprint(markisa_srv, base_dir)
            app.register_blueprint(markisa_bp, url_prefix='/markisa')
            self.log_message("🌺 MARKISA flow registered at /markisa", "success")
        except ImportError as e:
            self.log_message(f"⚠️ MARKISA server not available: {e}", "warning")
        except Exception as e:
            self.log_message(f"❌ MARKISA integration failed: {e}", "error")

        try:
            from flows.qqdewa_server import create_qqdewa_blueprint, QQDEWAServer
            qqdewa_srv = QQDEWAServer()
            _SHARED_DEVICE_SERVERS.append(qqdewa_srv)
            qqdewa_srv.startup()
            qqdewa_bp = create_qqdewa_blueprint(qqdewa_srv, base_dir)
            app.register_blueprint(qqdewa_bp, url_prefix='/qqdewa')
            self.log_message("QQDEWA flow registered at /qqdewa", "success")
        except ImportError as e:
            self.log_message(f"QQDEWA server not available: {e}", "warning")
        except Exception as e:
            self.log_message(f"QQDEWA integration failed: {e}", "error")

        # ════════════════════════════════════════════════════════════════════
        # SEPUHPLAY FLOW (under maintenance — panel served, API stubbed)
        # ════════════════════════════════════════════════════════════════════
        try:
            from flows.sepuh_server import create_sepuh_blueprint, SepuhWDServer
            sepuh_srv = SepuhWDServer(base_dir=base_dir)
            sepuh_srv.startup()
            sepuh_bp = create_sepuh_blueprint(sepuh_srv, base_dir)
            app.register_blueprint(sepuh_bp, url_prefix='/sepuh')
            self.log_message("SEPUHPLAY flow registered at /sepuh", "success")
        except ImportError as e:
            self.log_message(f"SEPUHPLAY server not available: {e}", "warning")
        except Exception as e:
            self.log_message(f"SEPUHPLAY integration failed: {e}", "error")

        # Store app reference for external access
        self._flask_app = app
        
        # Return the configured app (don't start server)
        return app

    def start_web_server(self):
        """
        Start Flask web server in a separate thread.
        Uses get_flask_app() to get the configured app, then starts the server.
        Maintains backward compatibility with the old monolithic approach.
        """
        if not FLASK_AVAILABLE:
            self.log_message("⚠️ Flask not available. pip install flask", "warning")
            return
        
        # Port cleanup
        if not self._is_port_free(WEB_PORT):
            self.log_message(f"⚠️ Port {WEB_PORT} in use — freeing…", "warning")
            self._kill_port_process(WEB_PORT)
        
        # Get the configured Flask app
        app = self.get_flask_app()
        if not app:
            self.log_message("❌ Failed to create Flask app", "error")
            return

        def run_server():
            import logging
            logging.getLogger('werkzeug').setLevel(logging.ERROR)
            try:
                from werkzeug.serving import make_server as _make_server
                self.log_message(f"🔗 Binding Flask on 0.0.0.0:{WEB_PORT}…", "info")
                srv = _make_server('0.0.0.0', WEB_PORT, app, threaded=True)
                with self._flask_server_lock:
                    self._flask_server = srv
                self.web_server_started = True
                self._flask_ready.set()
                self.log_message(f"✅ COPY THIS IN YOUR BROWSER → http://127.0.0.1:{WEB_PORT}", "success")
                import webbrowser
                webbrowser.open(f"http://127.0.0.1:{WEB_PORT}", new=2)
                srv.serve_forever()
            except OSError as e:
                self.log_message(f"❌ Flask OSError: {e}", "error")
                self._flask_ready.set()
            except Exception as e:
                self.log_message(f"❌ Flask crash: {e}\n{traceback.format_exc()}", "error")
                self._flask_ready.set()

        def _flask_watchdog():
            # ✅ Auto-restart guard: if run_server() ever exits (crash, socket
            # error, anything), this loop notices the thread died and starts
            # a fresh one — instead of the web panel silently staying dead
            # forever while the rest of the bot keeps running normally.
            restart_count = 0
            while True:
                th = threading.Thread(target=run_server, daemon=True, name="FlaskServer")
                th.start()
                th.join()  # blocks here until run_server() returns/dies
                restart_count += 1
                self.web_server_started = False
                self._flask_ready.clear()
                self.log_message(
                    f"⚠️ Flask server thread stopped (restart #{restart_count}) — restarting in 3s…",
                    "warning"
                )
                time.sleep(3)

        watchdog_thread = threading.Thread(target=_flask_watchdog, daemon=True, name="FlaskWatchdog")
        watchdog_thread.start()
        if self._flask_ready.wait(timeout=15):
            if self.web_server_started:
                try:
                    import urllib.request
                    urllib.request.urlopen(f"http://127.0.0.1:{WEB_PORT}/api/health", timeout=5)
                    self.log_message("🌐 Health check OK", "success")
                except Exception as e:
                    self.log_message(f"⚠️ Health check: {e}", "warning")
            else:
                self.log_message("⚠️ Flask startup timed out after 15s", "warning")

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
        self._clear_device_hint(ticket_number)
        for store in [active_processes, active_popups]:
            task = store.pop(ticket_number, None)
            if task:
                try: task.stop_automation()
                except Exception: pass
        self.log_message(f"🗑️ Ticket {ticket_number} removed", "success")

    @staticmethod
    def _clear_device_hint(ticket_number):
        if not device_hints or not ticket_number:
            return
        try:
            device_hints.clear_hint(ticket_number)
        except Exception:
            pass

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

            # wd_agent records which device/bank account it selected on the
            # website. Honour that hint strictly: pay from that exact slot (or
            # an identical-source slot) and wait if it is busy. Never guess
            # another account.
            hint = device_hints.get_hint(transaction_data.get('ticket_number')) if device_hints else None
            if hint:
                return self._route_via_hint(
                    transaction_data, hint, order, target_bank,
                    is_ewallet=is_ewallet, is_interbank=is_interbank, bank_name=bank_name,
                )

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

    def _apply_hint_flow(self, transaction_data, hint_flow, is_interbank):
        """Align transaction_data with the flow that was approved on the site."""
        hint_flow = str(hint_flow or "").strip().lower()
        if hint_flow == "interbank" and not is_interbank:
            transaction_data.setdefault('interbank_fallback_orig', {
                'is_ewallet': transaction_data.get('is_ewallet', False),
                'is_interbank': transaction_data.get('is_interbank', False),
                'payment_type': transaction_data.get('payment_type', ''),
            })
            transaction_data['is_ewallet'] = False
            transaction_data['is_interbank'] = True
            transaction_data['payment_type'] = 'interbank'
        elif hint_flow == "ewallet":
            transaction_data['is_ewallet'] = True
            transaction_data['is_interbank'] = False
            transaction_data['payment_type'] = 'e-wallet'
        elif hint_flow == "own":
            transaction_data['is_ewallet'] = False
            transaction_data['is_interbank'] = False
            transaction_data['payment_type'] = 'bank_transfer'

    def _route_via_hint(self, transaction_data, hint, order, target_bank,
                        is_ewallet=False, is_interbank=False, bank_name=""):
        """Route to the slot whose payout source was selected on the website.

        Called with processing_lock held. Returns a device-info dict when the
        hinted slot (or an identical-source slot) is free, otherwise None so the
        ticket stays queued and is retried. It never falls back to a slot with a
        different account.
        """
        ticket = transaction_data.get('ticket_number', '?')
        hint_device = str(hint.get('device') or '').strip()
        hint_bank = str(hint.get('bank') or '').strip().upper()
        hint_source = str(hint.get('source') or '').strip()
        hint_flow = str(hint.get('flow') or '').strip().lower()

        def _flow_ok(bc):
            if hint_flow == 'ewallet':
                return bool(bc.get('ewallet'))
            if hint_flow == 'interbank':
                return bool(bc.get('interbank'))
            return hint_bank == target_bank

        def _slot_info(dname, bank, require_free):
            device = available_devices.get(dname)
            if not device or not device.get('ip'):
                return None
            bc = device['banks'].get(bank)
            if not bc or not bc.get('enabled') or not _flow_ok(bc):
                return None
            current_source = str(bc.get('source') or '').strip()
            if not current_source:
                return None
            if hint_source and (device_hints.source_key(current_source) != device_hints.source_key(hint_source)):
                return None
            if require_free and bc.get('busy'):
                return None
            return self.prepare_device_info(dname, bank, device)

        # 1) Exact hinted slot (must still be configured with the same source).
        info = _slot_info(hint_device, hint_bank, require_free=False)
        if info is None:
            self.log_message(
                f"⚠️ [Hint] {ticket}: {hint_device}/{hint_bank} is disabled, offline or its "
                f"payout source changed — holding (approved source: '{hint_source}').",
                "warning"
            )
            return None

        if not available_devices[hint_device]['banks'][hint_bank].get('busy'):
            self._apply_hint_flow(transaction_data, hint_flow, is_interbank)
            self.log_message(
                f"🎯 [Hint] {ticket}: routing to {hint_device}/{hint_bank} "
                f"as approved (source '{hint_source}').", "info")
            return info

        # 2) Hinted slot busy: another slot with the SAME account is safe.
        for dname in order:
            device = available_devices.get(dname)
            if not device or not device.get('ip'):
                continue
            for bank in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                if dname == hint_device and bank == hint_bank:
                    continue
                bc = device['banks'].get(bank)
                if not bc or not bc.get('source'):
                    continue
                if device_hints.source_key(bc['source']) != device_hints.source_key(hint_source):
                    continue
                info2 = _slot_info(dname, bank, require_free=True)
                if info2:
                    self._apply_hint_flow(transaction_data, hint_flow, is_interbank)
                    self.log_message(
                        f"🎯 [Hint] {ticket}: {hint_device}/{hint_bank} is busy — using "
                        f"{dname}/{bank} with the same source '{hint_source}'.", "info")
                    return info2

        self.log_message(
            f"⏳ [Hint] {ticket}: waiting for {hint_device}/{hint_bank} "
            f"(source '{hint_source}') to become free.", "info")
        return None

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
        # Default bank class mapping
        bank_class_name = None
        
        if target_bank == 'BCA':
            if device_name == 'Device1':
                bank_class_name = 'BCABank'
            else:
                # Device 2+: Check if they want to use Device1's interbank flow
                bc = device['banks'].get('BCA', {})
                use_device1_interbank = bc.get('use_device1_interbank', False)
                bank_class_name = 'BCABank' if use_device1_interbank else 'BCABank2'
                if use_device1_interbank:
                    self.log_message(f"🔄 {device_name} BCA: Using Device1's interbank script (BCABank.py) on {device.get('ip', 'unknown IP')}", "info")
        elif target_bank == 'BNI':
            bank_class_name = 'BNIBank'
        elif target_bank == 'BRI':
            bank_class_name = 'BRIBank'
        elif target_bank == 'MDR':
            bank_class_name = 'MandiriBank'
        elif target_bank == 'DNM':
            bank_class_name = 'DNMbank'
        
        if not bank_class_name:
            self.log_message(f"No bank mapping for {device_name}/{target_bank}", "error")
            return None
        bc = device['banks'][target_bank]
        password = (bc.get('password') or '').strip() or None
        pin = (bc.get('pin') or '').strip() or None
        return {
            'device_name': device_name, 'bank_class_name': bank_class_name,
            'ip': device['ip'], 'password': password, 'pin': pin, 'bank_type': target_bank,
            'source': (bc.get('source') or '').strip(),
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
                # Detect if IP, password, or PIN changed in the UI
                old_ip = getattr(cached, 'device_ip', None)
                old_pwd = getattr(cached, 'default_password', None) or getattr(cached, 'password', None)
                old_pin = getattr(cached, 'default_pin', None)

                ip_changed = (old_ip != bank_ip)
                pwd_changed = (bool(password) and old_pwd != password) or (bool(pin) and old_pin != pin)

                # Point it at THIS ticket's task so status updates/logging
                # go to the right place - everything else (self.d, profile,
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
            
            script_info = f" [Script: {bank_class_name}]" if bank_class_name in ['BCABank', 'BCABank2'] else ""
            self.log_message(f"🔍 Processing [{ticket_number}] | Device: {device_label}:{bank_ip} | Bank: {bank_type}{script_info} | Acc: {account_number} | Amt: {amount} | Player: {player_name}", "info")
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
                    self._clear_device_hint(ticket_number)
                    task.complete_automation()
                    remark = f"✅ SUCCESS - {device_label} ({device_name}):{bank_ip} ({bank_type})"
                else:
                    with processing_lock:
                        self.queued_tickets.discard(ticket_number)
                        self.processed_tickets.add(ticket_number)   # ✅ NEW — failure is terminal too, blocks rescrape/queue_all
                    self._clear_device_hint(ticket_number)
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
                
                self._push_to_sheet(transaction_data, device_label, device_name, bank_type, ticket_number, amount, success, remark)
                self.update_processed_by_remark(ticket_number, remark, success)
                
                # ✅ NEW FEATURE: AUTO-UPDATE WITHDRAWAL LIST REMARKS FOR ALL TRANSACTIONS
                # After successful or failed bank automation, update the website withdrawal list
                # with remark showing which device/bank was used and the result
                try:
                    # Get bank payout source details from device config
                    bank_name_holder = ""
                    bank_account_number = ""
                    if device_name in self.device_config and bank_type in self.device_config[device_name]['banks']:
                        bank_cfg = self.device_config[device_name]['banks'][bank_type]
                        bank_name_holder = bank_cfg.get('name', '').strip()
                        bank_account_number = bank_cfg.get('source', '').strip()
                    
                    # Build full payout source: "CHAIRUL IMAM SITORUS 6125288328"
                    if bank_name_holder and bank_account_number:
                        device_display = f"{bank_name_holder} {bank_account_number}"
                    elif bank_account_number:
                        device_display = bank_account_number
                    elif bank_name_holder:
                        device_display = bank_name_holder
                    else:
                        device_display = device_label
                    
                    # Get remark template from config (editable in bot_config.json)
                    # ✅ Template format:  WD USE {BANK} {DEVICE} - {STATUS}
                    # Example result: "19 Nov 2026  WD USE BCA CHAIRUL IMAM SITORUS 6125288328 - SUCCESS"
                    remark_template = self.config.get('auto_remark_template', 'WD USE {BANK} {DEVICE} - {STATUS}')
                    
                    # Build remark text using template (no parentheses around device)
                    success_text = "SUCCESS" if success else "FAILED"
                    remark_text = remark_template.replace('{BANK}', bank_type.upper()).replace('{DEVICE}', device_display).replace('{STATUS}', success_text)
                    
                    # Update withdrawal list remark in background thread
                    self.log_message(f"📝 Queuing auto-remark for {ticket_number}: {remark_text}", "info")
                    threading.Thread(
                        target=self._auto_update_withdrawal_list_remark,
                        args=(ticket_number, remark_text),
                        daemon=True,
                        name=f"AutoMark-{ticket_number}"
                    ).start()
                except Exception as e:
                    self.log_message(f"⚠️ Auto-remark setup for {ticket_number} failed: {e}", "warning")
                
                active_popups.pop(ticket_number, None)
                return success
            except Exception as e:
                if getattr(task, 'stopped_by_user', False):
                    with processing_lock:
                        self.processed_tickets.add(ticket_number)
                        self.queued_tickets.discard(ticket_number)
                    self._clear_device_hint(ticket_number)
                    self.update_processed_by_remark(ticket_number, f"CANCELLED {device_label} ({device_name}):{bank_ip} ({bank_type})", False, "cancelled")
                    try:
                        self.save_processed_tickets(self.processed_tickets)
                    except Exception as e2:
                        self.log_message(f"⚠️ Failed to persist processed_tickets after cancel {ticket_number}: {e2}", "warning")
                    
                    # ✅ NEW FEATURE: AUTO-REMARK FOR CANCELLED TRANSACTIONS
                    try:
                        # Combine account holder name + account number for full payout source
                        bank_name = ""
                        bank_source = ""
                        if device_name in self.device_config and bank_type in self.device_config[device_name]['banks']:
                            bank_info = self.device_config[device_name]['banks'][bank_type]
                            bank_name = bank_info.get('name', '').strip()
                            bank_source = bank_info.get('source', '').strip()
                        
                        if bank_name and bank_source:
                            device_display = f"{bank_name} {bank_source}"
                        elif bank_source:
                            device_display = bank_source
                        else:
                            device_display = device_label
                        
                        # Get remark template from config (no parentheses around device)
                        remark_template = self.config.get('auto_remark_template', 'WD USE {BANK} {DEVICE} - {STATUS}')
                        remark_text = remark_template.replace('{BANK}', bank_type.upper()).replace('{DEVICE}', device_display).replace('{STATUS}', 'CANCELLED')
                        
                        self.log_message(f"📝 Queuing auto-remark for cancelled {ticket_number}: {remark_text}", "info")
                        threading.Thread(
                            target=self._auto_update_withdrawal_list_remark,
                            args=(ticket_number, remark_text),
                            daemon=True,
                            name=f"AutoMark-Cancelled-{ticket_number}"
                        ).start()
                    except Exception as mark_error:
                        self.log_message(f"⚠️ Auto-remark for cancelled {ticket_number} failed: {mark_error}", "warning")
                else:
                    task.failed_automation(str(e))
                    self._clear_device_hint(ticket_number)
                    self._push_to_sheet(transaction_data, device_label, device_name, bank_type, ticket_number, amount, False, str(e)[:60])
                    self.update_processed_by_remark(ticket_number, f"❌ {device_label} ({device_name}):{bank_ip} ({bank_type}) ERROR: {str(e)[:50]}", False)
                    
                    # ✅ NEW FEATURE: AUTO-REMARK FOR FAILED TRANSACTIONS
                    try:
                        # Combine account holder name + account number for full payout source
                        bank_name = ""
                        bank_source = ""
                        if device_name in self.device_config and bank_type in self.device_config[device_name]['banks']:
                            bank_info = self.device_config[device_name]['banks'][bank_type]
                            bank_name = bank_info.get('name', '').strip()
                            bank_source = bank_info.get('source', '').strip()
                        
                        if bank_name and bank_source:
                            device_display = f"{bank_name} {bank_source}"
                        elif bank_source:
                            device_display = bank_source
                        else:
                            device_display = device_label
                        
                        # Get remark template from config (no parentheses around device)
                        remark_template = self.config.get('auto_remark_template', 'WD USE {BANK} {DEVICE} - {STATUS}')
                        error_snippet = str(e)[:30].replace('\n', ' ')
                        remark_text = remark_template.replace('{BANK}', bank_type.upper()).replace('{DEVICE}', device_display).replace('{STATUS}', f'FAILED ({error_snippet})')
                        
                        self.log_message(f"📝 Queuing auto-remark for failed {ticket_number}: {remark_text}", "info")
                        threading.Thread(
                            target=self._auto_update_withdrawal_list_remark,
                            args=(ticket_number, remark_text),
                            daemon=True,
                            name=f"AutoMark-Failed-{ticket_number}"
                        ).start()
                    except Exception as mark_error:
                        self.log_message(f"⚠️ Auto-remark for failed {ticket_number} failed: {mark_error}", "warning")
                
                active_popups.pop(ticket_number, None)
                return False
        except Exception as e:
            self.log_message(f"❌ Device {device_name} error: {e}", "error")
            active_popups.pop(transaction_data.get('ticket_number', ''), None)
            return False

    def update_ticket_status(self, ticket_number, new_status):
        """Instantly update a ticket's status in memory and UI"""
        with data_lock:
            for row in self.all_data:
                if len(row) > 1 and str(row[1]) == str(ticket_number):
                    while len(row) < 17: row.append("")
                    row[11] = new_status.upper()
                    self.transaction_status[ticket_number] = new_status
                    break

    def _push_to_sheet(self, transaction_data, device_label, device_name, bank_type, ticket_number, amount, success, message=""):
        """Send the result to Google Sheet. Never raises, never blocks the bot."""
        try:
            import sheet_logger
            # Device 2-6 BCA ticked "use Device1 interbank flow" runs Device 1's flow -> Device 1 fee
            _d1flow = False
            try:
                if str(bank_type).upper() == 'BCA' and str(device_name) != 'Device1':
                    _d1flow = bool(self.device_config[device_name]['banks']['BCA'].get('use_device1_interbank', False))
            except Exception:
                pass
            sheet_logger.log_withdrawal(
                get_shared_config_path('sheet_config.json'),
                ticket=ticket_number,
                status='success' if success else 'failed',
                user=transaction_data.get('username', ''),
                name=transaction_data.get('player_name', ''),
                amount=self.clean_amount_for_bank(str(amount)),
                device_label=device_label, device_name=device_name, bank_type=bank_type,
                message=message, log=lambda m: self.log_message(m, "info"),
                is_interbank=bool(transaction_data.get('is_interbank', False)),
                is_ewallet=bool(transaction_data.get('is_ewallet', False)),
                bank_name=str(transaction_data.get('bank_name', '') or ''),
                device1_flow=_d1flow)
            # DEBUG: Log what we're sending
            self.log_message(f"📊 Sending to sheet: ticket={ticket_number} status={'success' if success else 'failed'} success={success}", "info")
        except Exception as e:
            try: self.log_message(f"⚠️ Sheet push skipped: {e}", "warning")
            except Exception: pass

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

    def _auto_update_withdrawal_list_remark(self, ticket_number, remark_text):
        """Automatically update withdrawal list remark for manual bot transactions.
        
        This method calls mark_tickets_already_sent to update the remark on the
        website withdrawal list with the specified remark text.
        
        ✅ NEW: Pauses monitoring briefly to avoid browser lock conflict.
        """
        try:
            # ✅ Pause monitoring to free up the browser lock
            was_monitoring = self.is_monitoring
            if was_monitoring:
                self.log_message(f"⏸️ Pausing monitoring briefly for auto-remark: {ticket_number}", "info")
                self.monitoring_paused_for_remark = True
                # Wait for current scan to finish (max 10 seconds)
                waited = 0
                while self.current_collection_running and waited < 10:
                    time.sleep(0.5)
                    waited += 0.5
            
            self.log_message(f"📝 Auto-updating withdrawal list remark for {ticket_number}: {remark_text}", "info")
            
            # Call the existing mark_tickets_already_sent method
            results = self.mark_tickets_already_sent([ticket_number], remark_label=remark_text)
            
            # Log results
            for result in results:
                if result.get('status') == 'done':
                    self.log_message(f"✅ Auto-mark successful for {result['ticket']}: {result['remark']}", "success")
                elif result.get('status') == 'unverified':
                    self.log_message(f"⚠️ Auto-mark unverified for {result['ticket']}: {result['message']}", "warning")
                elif result.get('status') == 'not_found':
                    self.log_message(f"⚠️ Auto-mark ticket not found: {result['ticket']}", "warning")
                elif result.get('status') == 'error':
                    self.log_message(f"❌ Auto-mark error for {result['ticket']}: {result['message']}", "error")
        except Exception as e:
            self.log_message(f"❌ Auto-mark for {ticket_number} failed: {e}", "error")
        finally:
            # ✅ Resume monitoring
            if was_monitoring:
                self.monitoring_paused_for_remark = False
                self.log_message(f"▶️ Monitoring resumed after auto-remark", "info")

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
        self._clear_device_hint(ticket_number)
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
                    self._clear_device_hint(ticket)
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
                if b == 'BCA':
                    data[f'{dn}_BCA_UseDevice1Interbank'] = bool(self.device_config[dn]['banks'][b].get('use_device1_interbank', False))
                data[f'{dn}_{b}_Name'] = self.device_config[dn]['banks'][b].get('name', '')
                data[f'{dn}_{b}_Source'] = self.device_config[dn]['banks'][b].get('source', '')
                data[f'{dn}_{b}_Password'] = self.device_config[dn]['banks'][b].get('password', '')
                data[f'{dn}_{b}_Pin'] = self.device_config[dn]['banks'][b].get('pin', '')
        try:
            path = get_shared_config_path('phone_ips.json')
            with open(path, 'w') as f: json.dump(data, f, indent=2)
            self.log_message(f"✅ Config saved to {path}", "success")
        except Exception as e:
            self.log_message(f"❌ Save failed: {e}", "error")

    def load_saved_ips(self):
        try:
            # Initialize secure credentials (will decrypt passwords)
            try:
                _secure_creds = get_secure_credentials()
            except Exception as e:
                self.log_message(f"⚠️ Secure credentials not available: {e}", "warning")
                _secure_creds = None
            
            path = get_shared_config_path('phone_ips.json')
            if not os.path.exists(path): path = os.path.join('config', 'phone_ips.json')
            with open(path, 'r') as f: data = json.load(f)
            for d in range(1, 7):
                dn = f'Device{d}'
                self.device_config[dn]['ip'] = str(data.get(f'{dn}_IP', '')).strip()
                self.device_config[dn]['name'] = str(data.get(f'{dn}_Name', '')).strip()
                for b in ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']:
                    self.device_config[dn]['banks'][b]['enabled'] = data.get(f'{dn}_{b}_Enabled', False)
                    self.device_config[dn]['banks'][b]['ewallet'] = data.get(f'{dn}_{b}_Ewallet', False)
                    self.device_config[dn]['banks'][b]['interbank'] = data.get(f'{dn}_{b}_Interbank', False)
                    if b == 'BCA':
                        self.device_config[dn]['banks'][b]['use_device1_interbank'] = bool(data.get(f'{dn}_BCA_UseDevice1Interbank', False))
                    self.device_config[dn]['banks'][b]['name'] = str(data.get(f'{dn}_{b}_Name', '')).strip()
                    self.device_config[dn]['banks'][b]['source'] = str(data.get(f'{dn}_{b}_Source', '') or '').strip()
                    pw = data.get(f'{dn}_{b}_Password')
                    if pw is None and b == 'BRI': pw = data.get(f'{dn}_BRI_Password')
                    if pw is None: pw = 'Bb789789' if b == 'BRI' else ''
                    # Decrypt password if secure credentials available
                    if _secure_creds and pw:
                        pw = _secure_creds.decrypt(str(pw))
                    self.device_config[dn]['banks'][b]['password'] = str(pw)
                    pin_value = data.get(f'{dn}_{b}_Pin', '') or ''
                    # Decrypt PIN if secure credentials available
                    if _secure_creds and pin_value:
                        pin_value = _secure_creds.decrypt(str(pin_value))
                    self.device_config[dn]['banks'][b]['pin'] = str(pin_value)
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
                        'source': cfg.get('source', ''),
                    })
                    if b == 'BCA':
                        available_devices[dn]['banks'][b]['use_device1_interbank'] = bool(cfg.get('use_device1_interbank', False))
                    available_devices[dn]['banks'][b]['password'] = cfg.get('password', '')
                    available_devices[dn]['banks'][b]['pin'] = cfg.get('pin', '')
        self.log_message("✅ Device configs updated", "success")

    # ── SHARED device config (one phone_ips.json for every flow) ───────────
    def _shared_phone_ips_path(self) -> str:
        return get_shared_config_path('phone_ips.json')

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
                    'source': str(data.get(f'{dn}_{b}_Source', '') or '').strip(),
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
        """Load existing transaction data from SQLite or CSV."""
        if _USE_SQLITE_ACTIVE:
            # SQLite mode - data is already loaded via adapter
            try:
                with data_lock:
                    count = len(self.all_data)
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
                            self.processed_tickets.add(ticket)
                            self.transaction_status[ticket] = 'failure'
                        elif status in ('REMOVED', 'CANCELLED', 'CANCELED'):
                            self.removed_tickets.add(ticket)
                            removed_tickets.add(ticket)
                self.log_message(f"✅ Loaded {count} records from SQLite database", "success")
            except Exception as e:
                self.log_message(f"❌ Failed to load from database: {e}", "error")
            return
        
        # Legacy CSV mode
        if not _lazy_import_pandas():
            self.log_message("⚠️ pandas not available — skipping CSV load (install: pip install pandas)", "warning")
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
        # Try lazy loading selenium first
        if not _lazy_import_selenium():
            self.log_message("⚠️ Selenium not available (install: pip install selenium)", "warning")
            return False
        if self._is_port_free(9222):
            self.log_message("ℹ️ Chrome not running. Launching...", "info")
            if not self.open_browser():
                return False
            time.sleep(5)
        try:
            if not self.driver:
                opts = Options()
                opts.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
                self.driver = webdriver.Chrome(options=opts)
            LIST_URL = "mystic-river.launchframer.com/transactions/withdraw/list"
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
                self.log_message("✅ Navigated existing tab to withdraw/list.", "success")
            self._withdraw_list_handle = self.driver.current_window_handle
            self._dismiss_announcement(self.driver)
            self.log_message("✅ Connected — withdraw/list tab locked in.", "success")
            return True
        except Exception as e:
            self.log_message(f"❌ Browser connection failed: {e}", "error")
            self.driver = None
            return False

    def _ensure_on_withdraw_list_tab(self):
        if not self.driver:
            return False
        try:
            LIST_URL = "mystic-river.launchframer.com/transactions/withdraw/list"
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
            # ✅ Pause monitoring if auto-remark is running
            if self.monitoring_paused_for_remark:
                time.sleep(0.5)  # Check every 500ms
                continue
            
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

    @_browser_exclusive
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

    @_browser_exclusive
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

    @_browser_exclusive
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

    def click_search_button_manual(self, driver):
        for attempt in range(2):
            self._dismiss_announcement(driver)   # a popup would block the Search click
            try:
                btn = WebDriverWait(driver, 5).until(EC.element_to_be_clickable((By.ID, self.search_button_id)))
                btn.click()
                if not self._wait_for_wdlist_idle(driver, self._wdl()["table_id"], timeout=max(3, self.wait_after_click)):
                    time.sleep(self.wait_after_click)
                return True
            except Exception as e:
                if attempt == 0:
                    try:
                        driver.refresh()
                        if not self._wait_for_wdlist_idle(driver, self._wdl()["table_id"], timeout=5):
                            time.sleep(self.wait_after_click)
                    except Exception: pass
                else:
                    self.log_message(f"❌ Search button error: {e}", "error")
                    return False
        return False

    def _wdl_text(self, cells, key, span=False):
        """Text of the configured column `key` ('' if the column doesn't exist). span=True prefers the inner <span>."""
        c = self._wdl_col(cells, key)
        if c is None: return ""
        if span:
            try: return c.find_element(By.TAG_NAME, "span").text.strip()
            except Exception: pass
        return c.text.strip()

    def _wdl_record(self, cells):
        """Reads one withdraw-list row into the 17-column record, using the configured column numbers."""
        t = lambda k: self._wdl_text(cells, k)
        bank, account_number, account_name = self.transform_player_bank(t("bank"))
        return [
            t("no"), t("ticket"), t("website"), self._wdl_text(cells, "username", True),
            bank, account_number, account_name, t("currency"),
            t("wallet"), self.format_amount(self._wdl_text(cells, "amount", True)), t("created"),
            self._wdl_text(cells, "status", True),
            t("processed"), t("admin"), t("notes"),
            self._wdl_text(cells, "remark", True), datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        ]

    def _track_no_remark_row(self, cells, ticket_id, status, remark_text):
        """Update no-remark tracking for one WD-list row; returns True when newly tracked."""
        if not self.is_monitoring or not ticket_id:
            return False
        tracked_id = f"mystic:{ticket_id}"
        if status.strip().lower() != "approved" or remark_text.strip():
            self._remove_no_remark_ticket(tracked_id)
            return False
        return self._add_no_remark_ticket(
            tracked_id,
            self._wdl_text(cells, "username", True),
            self._wdl_text(cells, "amount", True),
            self._wdl_text(cells, "bank"),
            status.strip(),
            remark_text,
        )

    def extract_selected_columns_from_current_page(self, driver, processed_tickets):
        transactions, new_tickets = [], []
        no_remark_added = 0
        try:
            wl = self._wdl()
            WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.ID, wl["table_id"])))
            rows = driver.find_element(By.CSS_SELECTOR, "#" + wl["table_id"] + " tbody").find_elements(By.TAG_NAME, "tr")
            for i, row in enumerate(rows):
                try:
                    cells = row.find_elements(By.TAG_NAME, "td")
                    if len(cells) < wl["min_cells"]: continue
                    ticket_id = self._wdl_text(cells, "ticket")
                    status = self._wdl_text(cells, "status", True)
                    remark_text = self._wdl_text(cells, "remark", True)
                    if self._track_no_remark_row(cells, ticket_id, status, remark_text):
                        no_remark_added += 1
                    if (ticket_id in processed_tickets or ticket_id in self.existing_tickets or
                        ticket_id in self.processed_tickets or ticket_id in self.queued_tickets or
                        ticket_id in removed_tickets or ticket_id in processing_tickets):
                        continue
                    if remark_text.upper() != "MANUAL BOT" or status.upper() != "APPROVED": continue
                    tx_data = self._wdl_record(cells)
                    amount = tx_data[9]
                    transactions.append(tx_data)
                    new_tickets.append(ticket_id)
                    processed_tickets.add(ticket_id)
                    self.log_message(f"✅ Found: {ticket_id} | {amount}", "success")
                except Exception as e:
                    self.log_message(f"⚠️ Row {i + 1} error: {e}", "warning")
            if no_remark_added:
                open_total = len(self.get_no_remark_tickets())
                self.log_message(f"⚠️ [No-Remark] Found {no_remark_added} new ticket(s) with no remark (Open total: {open_total})", "warning")
        except Exception as e:
            self.log_message(f"❌ Extraction error: {e}", "error")
        return transactions, new_tickets

    def scrape_table_data_manual(self, driver, collection_time):
        try:
            self._ensure_wdlist_display_length(driver)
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

    def _dismiss_announcement(self, driver=None):
        """Announcement / maintenance popup: click "I Agree" (#announcementGlobalPopupAckBtn) as soon as it is
        detected, same as wd_agent. Instant check - nothing is waited for when the popup is not there."""
        d = driver or self.driver
        if not d:
            return False
        try:
            for el in d.find_elements(By.ID, "announcementGlobalPopupAckBtn"):
                if el.is_displayed():
                    try:
                        el.click()
                    except Exception:
                        d.execute_script("arguments[0].click();", el)
                    self.log_message("📢 Announcement popup detected — clicked 'I Agree'", "info")
                    time.sleep(0.5)
                    return True
        except Exception:
            pass
        return False

    def wait_for_page_load(self, timeout=8):
        start = time.time()
        while time.time() - start < timeout:
            if self.is_page_loaded():
                time.sleep(3)
                self._dismiss_announcement()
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
        so they are only a tie-breaker inside one timestamp."""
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
        return ts - (row_num * 0.0005)

    def prepare_transaction_data(self, row_data):
        ticket = row_data[1] if len(row_data) > 1 else "Unknown"
        bank = row_data[4] if len(row_data) > 4 else ""
        account = row_data[5] if len(row_data) > 5 else ""
        name = row_data[6] if len(row_data) > 6 else ""
        amount = row_data[9] if len(row_data) > 9 else ""
        username = str(row_data[3]).strip() if len(row_data) > 3 else ""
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
                main_banks = ["bca", "bni", "bri", "mandiri", "mdr", "danamon", "dnm"]
                is_interbank = not any(mb in bl for mb in main_banks) if bank else False
                target_bank = self.get_bank_code(bank)
        return {
            'ticket_number': ticket, 'payment_method': 'bank_transfer',
            'payment_type': 'interbank' if is_interbank else ('e-wallet' if is_ewallet else 'bank_transfer'),
            'amount': amount, 'account_number': account, 'bank_name': bank, 'player_name': name,
            'username': username,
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
            configured = ["bca", "bni", "bri", "mandiri", "mdr", "danamon", "dnm"]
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
        try:
            parts = player_bank.split(' - ')
            bank = ''
            account_number = ''
            account_name = ''
            for kw in ['bcadigi', 'bca', 'bni', 'bri', 'mandiri', 'mdr', 'danamon', 'permata']:
                if kw in player_bank.lower():
                    bank = kw
                    break
            numbers = re.findall(r'\d+', player_bank)
            if numbers: account_number = numbers[0]
            account_name = re.sub(r'\d+', '', player_bank).replace('-', '').replace(bank, '').strip()
            if len(parts) >= 3:
                bank, account_number, account_name = parts[0].strip().lower(), parts[1].strip(), parts[2].strip()
            elif len(parts) == 2:
                bank, account_number = parts[0].strip().lower(), parts[1].strip()
            return bank, account_number, account_name
        except Exception:
            return player_bank, "", ""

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

    def _start_update_worker(self):
        """Updates are manual only — they run when the user presses a button."""
        return

    # ══════════════════════════════════════════════════════════════════════════
    # MARK "<today> DONE MANUAL" — drives the Mystic withdraw list remark editor
    #   Submitted Date -> This Month ; Filter -> Ticket ID ; paste ticket ;
    #   Search ; pencil (Edit Remark) ; type remark ; Submit ; verify
    # ══════════════════════════════════════════════════════════════════════════
    ALREADY_SENT_TEXT = "DONE MANUAL"
    ALREADY_SENT_DATE_FORMAT = "%d %b %Y"      # -> "03 Nov 2026" (same style as the table)
    ALREADY_SENT_DATE_RANGE = "This Month"     # daterangepicker range key

    # ✅ The remark text is editable from the web panel (Mark Sent tab).
    # ALREADY_SENT_TEXT above is only the DEFAULT; the saved value lives in mark_config.json.
    def get_mark_remark_text(self) -> str:
        try:
            path = get_shared_config_path('mark_config.json')
            if os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    t = " ".join(str(json.load(f).get('remark_text', '')).split())
                if t:
                    return t
        except Exception as e:
            self.log_message(f"⚠️ mark_config.json read failed, using default: {e}", "warning")
        return self.ALREADY_SENT_TEXT

    def set_mark_remark_text(self, text) -> str:
        """Sanitise + persist. Empty text resets to the default (DONE MANUAL)."""
        text = " ".join(str(text or '').split())[:60] or self.ALREADY_SENT_TEXT
        try:
            _atomic_write_json(get_shared_config_path('mark_config.json'), {'remark_text': text})
        except Exception as e:
            self.log_message(f"❌ Could not save mark remark text: {e}", "error")
        return text

    def _mark_prepare_page(self):
        """Fresh page, Submitted Date = This Month, filter column = Ticket ID."""
        d = self.driver
        d.refresh()
        self.wait_for_page_load(timeout=15)
        WebDriverWait(d, 15).until(EC.element_to_be_clickable((By.ID, "dateSearch")))

        # 1) Submitted Date -> This Month
        d.find_element(By.ID, "dateSearch").click()
        def _visible_picker(_d):
            for pk in _d.find_elements(By.CSS_SELECTOR, ".daterangepicker"):
                if pk.is_displayed():
                    return pk
            return False
        picker = WebDriverWait(d, 8).until(_visible_picker)
        picker.find_element(
            By.CSS_SELECTOR, f'li[data-range-key="{self.ALREADY_SENT_DATE_RANGE}"]'
        ).click()
        time.sleep(0.6)
        try:
            if picker.is_displayed():                       # not auto-applied -> press Apply
                picker.find_element(By.CSS_SELECTOR, ".applyBtn").click()
        except Exception:
            pass
        WebDriverWait(d, 6).until(lambda _d: not picker.is_displayed())

        # 2) Filter column -> Ticket ID (bootstrap-select wraps a hidden <select>)
        ok = d.execute_script("""
            var s = document.getElementById('filterColumn'); if (!s) return false;
            var $ = window.jQuery;
            if ($) { $(s).val('TID'); if ($.fn.selectpicker) { $(s).selectpicker('refresh'); } $(s).trigger('change'); }
            else { s.value = 'TID'; s.dispatchEvent(new Event('change', {bubbles: true})); }
            return s.value === 'TID';
        """)
        if not ok:
            raise RuntimeError("Could not select 'Ticket ID' in the filter column")

    def _mark_table_idle(self):
        try:
            return bool(self.driver.execute_script(
                "var p=document.getElementById(arguments[0]+'_processing');"
                "return !p || getComputedStyle(p).display==='none';", self._wdl()["table_id"]))
        except Exception:
            return True

    def _mark_search_ticket(self, ticket):
        """Types the ticket into #filter, clicks Search, returns the <tr> whose
        Ticket ID cell EXACTLY equals `ticket` (or None)."""
        d = self.driver
        for attempt in range(2):
            box = d.find_element(By.ID, self._wdl()["filter_id"])
            box.clear()
            if box.get_attribute("value"):
                d.execute_script("arguments[0].value='';", box)
            box.send_keys(ticket)
            d.find_element(By.ID, self.search_button_id).click()
            started = time.time()
            while time.time() - started < 15:
                wl = self._wdl()
                for tr in d.find_elements(By.CSS_SELECTOR, "#" + wl["table_id"] + " tbody tr"):
                    tds = tr.find_elements(By.TAG_NAME, "td")
                    tcell = self._wdl_col(tds, "ticket")
                    if len(tds) >= wl["min_cells"] and tcell is not None and tcell.text.strip() == ticket:
                        return tr
                if (time.time() - started > 2.0 and self._mark_table_idle()
                        and d.find_elements(By.CSS_SELECTOR, "#" + self._wdl()["table_id"] + " tbody td.dataTables_empty")):
                    break                                   # genuinely empty result
                time.sleep(0.25)
        return None

    def _mark_set_remark(self, row, remark_text):
        """Opens the pencil modal for `row`, writes remark_text, submits, verifies.
        Returns True if the table shows the new remark, False if it could not be verified."""
        d = self.driver
        self._dismiss_announcement(d)   # a popup would block the pencil click
        btn = row.find_element(By.CSS_SELECTOR, 'a[onclick="remark(this)"]')
        uuid = btn.get_attribute("data-uuid")
        d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
        btn.click()

        def _modal_input(_d):
            for inp in _d.find_elements(By.CSS_SELECTOR, '.modal.show input[name="remark"]'):
                if inp.is_displayed():
                    return inp
            return False
        inp = WebDriverWait(d, 10).until(_modal_input)
        modal = inp.find_element(By.XPATH, "./ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' modal ')][1]")
        hidden_uuid = modal.find_element(By.CSS_SELECTOR, 'input[name="uuid"]').get_attribute("value")
        if hidden_uuid != uuid:
            raise RuntimeError("Remark modal opened for a different row — aborted")

        inp.click()
        inp.clear()
        inp.send_keys(remark_text)
        if (inp.get_attribute("value") or "") != remark_text:     # safety net
            d.execute_script(
                "var i=arguments[0];i.value=arguments[1];"
                "['input','keyup','change'].forEach(function(e){i.dispatchEvent(new Event(e,{bubbles:true}));});",
                inp, remark_text)

        submit = modal.find_element(By.CSS_SELECTOR, ".submitbtn")
        WebDriverWait(d, 8).until(lambda _d: submit.is_enabled())
        submit.click()

        # SweetAlert "Add Remark? — Are you sure you want add remark for <user>?" -> click Yes
        def _swal_confirm(_d):
            for b in _d.find_elements(By.CSS_SELECTOR, ".swal2-popup .swal2-confirm"):
                if b.is_displayed() and b.is_enabled():
                    return b
            return False
        try:
            yes_btn = WebDriverWait(d, 10).until(_swal_confirm)
            yes_btn.click()
        except Exception:
            raise RuntimeError("'Add Remark?' confirmation popup did not appear")
        # wait for that popup to close; if a follow-up popup (e.g. success "OK") appears, dismiss it
        end = time.time() + 6
        while time.time() < end:
            time.sleep(0.4)
            try:
                b = _swal_confirm(d)
                if b:
                    b.click()
                    time.sleep(0.4)
                elif not any(p.is_displayed() for p in d.find_elements(By.CSS_SELECTOR, ".swal2-popup")):
                    break
            except Exception:
                break

        try:
            WebDriverWait(d, 10).until(EC.invisibility_of_element(modal))
        except Exception:
            pass

        # verify: span#remark<uuid> (text-transform may uppercase it -> compare case-insensitively)
        want = " ".join(remark_text.split()).upper()
        def _current():
            try: return " ".join(d.find_element(By.ID, "remark" + uuid).text.split()).upper()
            except Exception: return None
        end = time.time() + 6
        while time.time() < end:
            if _current() == want: return True
            time.sleep(0.3)
        try:                                                       # table may not auto-refresh
            d.find_element(By.ID, self.search_button_id).click()
        except Exception:
            pass
        end = time.time() + 8
        while time.time() < end:
            if _current() == want: return True
            time.sleep(0.4)
        return False

    def _mark_scrape_row(self, row):
        """Reads one withdraw-list <tr> into the same 17-column record the normal scan produces."""
        cells = row.find_elements(By.TAG_NAME, "td")
        if len(cells) < self._wdl()["min_cells"]:
            return None
        return self._wdl_record(cells)

    def _mark_add_to_transactions(self, tx_data, remark_text, queue_it=True):
        """Adds the Mark-Sent ticket to Transactions and (if queue_it) puts it in the
        processing queue so the bot AUTO SENDs it. NO 'baseline' status here —
        baseline is only for the Start Monitoring scan.
        Returns 'queued', 'pending' or 'exists'."""
        global _priority_counter
        ticket = str(tx_data[1]).strip()
        with data_lock:
            already = (ticket in self.existing_tickets or ticket in self.processed_tickets
                       or ticket in self.queued_tickets or ticket in removed_tickets
                       or ticket in processing_tickets
                       or any(len(r) > 1 and str(r[1]).strip() == ticket for r in self.all_data))
        if already:
            return 'exists'            # never add / queue twice (prevents a double send)
        tx_data = list(tx_data)
        tx_data[15] = remark_text      # remark as it now is on the website
        headers = ["No", "Ticket ID", "Website", "Username", "Bank", "Account Number", "Account Name",
                   "Currency", "Wallet", "Amount", "Created Time", "Status", "Processed Time",
                   "Admin", "Notes", "Remark", "Collection Time"]
        with data_lock:
            self.all_data.append(tx_data)
            self.existing_tickets.add(ticket)
        self.save_to_csv_manual(headers, [tx_data])
        if not queue_it:
            self.transaction_status[ticket] = 'pending'
            return 'pending'
        # same atomic claim + enqueue as the normal scrape path
        with processing_lock:
            if (ticket in self.processed_tickets or ticket in self.queued_tickets
                    or ticket in removed_tickets or ticket in processing_tickets):
                return 'exists'
            self.queued_tickets.add(ticket)
        self.transaction_status[ticket] = 'queued'
        tx = self.prepare_transaction_data(tx_data)
        priority_score = self._queue_priority(tx_data)
        with _priority_lock:
            _priority_counter += 1
            cnt = _priority_counter
            processing_queue.put((priority_score, cnt, tx))
        return 'queued'

    def mark_tickets_already_sent(self, tickets, on_result=None, remark_label=None):
        """Marks every ticket's remark as '<dd Mon yyyy> DONE MANUAL'.
        Returns a list of {ticket, status, message, remark}.
        status: done | unverified | not_found | error"""
        results = []
        def _push(r):
            results.append(r)
            if on_result: on_result(r)

        # Try lazy loading selenium first
        if not _lazy_import_selenium():
            for t in tickets: _push({'ticket': t, 'status': 'error', 'message': 'Selenium not available (optional)', 'remark': ''})
            return results
        if not self._browser_lock.acquire(timeout=90):
            for t in tickets: _push({'ticket': t, 'status': 'error', 'message': 'Browser busy — try again', 'remark': ''})
            return results
        try:
            if not self.driver and not self.connect_to_browser():
                raise RuntimeError("Could not connect to Chrome (port 9222)")
            if not self._ensure_on_withdraw_list_tab():
                self.driver = None
                if not self.connect_to_browser():
                    raise RuntimeError("withdraw/list tab not found")
            label = " ".join(str(remark_label or '').split()) or self.get_mark_remark_text()
            self.log_message(f"📝 Mark '{label}' — {len(tickets)} ticket(s)…", "info")
            self._mark_prepare_page()
            for t in tickets:
                new_remark_suffix = f"{datetime.datetime.now().strftime(self.ALREADY_SENT_DATE_FORMAT)} {label}"
                try:
                    row = self._mark_search_ticket(t)
                    if row is None:
                        self.log_message(f"⚠️ {t}: not found in {self.ALREADY_SENT_DATE_RANGE}", "warning")
                        _push({'ticket': t, 'status': 'not_found',
                               'message': f'Not found in "{self.ALREADY_SENT_DATE_RANGE}"', 'remark': ''})
                        continue
                    tx_data = None
                    existing_remark = ""
                    try: 
                        tx_data = self._mark_scrape_row(row)       # read the row BEFORE it is edited
                        if tx_data and len(tx_data) > 15:
                            existing_remark = str(tx_data[15]).strip()
                    except Exception as e: self.log_message(f"⚠️ {t}: could not scrape row: {e}", "warning")
                    
                    # ✅ APPEND TO EXISTING REMARK instead of replacing
                    if existing_remark:
                        remark_text = f"{existing_remark}  {new_remark_suffix}"
                    else:
                        remark_text = new_remark_suffix
                    
                    verified = self._mark_set_remark(row, remark_text)
                    tx_note = ""
                    # Only scrape/send tickets whose website status is a success status. On this site a paid /
                    # approved withdrawal shows as "Approved" (green label), so APPROVED counts as success.
                    # Any other status (pending, failure, cancelled...) still gets its remark marked,
                    # but is NOT added to Transactions and NOT queued for auto send.
                    site_status = str(tx_data[11]).strip().upper() if tx_data and len(tx_data) > 11 else ""
                    if tx_data and site_status not in ('APPROVED'):
                        tx_note = f" · status is '{site_status or 'unknown'}' (not SUCCESS/APPROVED) — not added to Transactions, not sent"
                        self.log_message(f"⏭️ {t}: website status '{site_status or 'unknown'}' is not SUCCESS/APPROVED — skipped scrape/send", "info")
                    elif tx_data:
                        try:
                            # queue for AUTO SEND only once the DONE MANUAL remark is confirmed on the site
                            res = self._mark_add_to_transactions(tx_data, remark_text, queue_it=bool(verified))
                            tx_note = {"queued": " · added to Transactions & queued for auto send",
                                       "pending": " · added to Transactions as PENDING (remark not verified — not queued)",
                                       "exists": " · already in Transactions (not added again)"}.get(res, "")
                        except Exception as e:
                            tx_note = " · could not add to Transactions"
                            self.log_message(f"⚠️ {t}: add to Transactions failed: {e}", "warning")
                    else:
                        tx_note = " · could not add to Transactions"
                    if verified:
                        self.log_message(f"✅ {t}: remark set → {remark_text}{tx_note}", "success")
                        _push({'ticket': t, 'status': 'done', 'message': 'Remark updated' + tx_note, 'remark': remark_text})
                    else:
                        self.log_message(f"⚠️ {t}: submitted but could not verify the new remark{tx_note}", "warning")
                        _push({'ticket': t, 'status': 'unverified',
                               'message': 'Submitted, but the table did not show the new remark' + tx_note, 'remark': remark_text})
                except Exception as e:
                    self.log_message(f"❌ {t}: {str(e)[:120]}", "error")
                    _push({'ticket': t, 'status': 'error', 'message': str(e)[:160], 'remark': ''})
                    try:                                            # recover to a clean state for the next ticket
                        self._mark_prepare_page()
                    except Exception:
                        pass
        except Exception as e:
            done_already = {r['ticket'] for r in results}
            for t in tickets:
                if t not in done_already:
                    _push({'ticket': t, 'status': 'error', 'message': str(e)[:160], 'remark': ''})
        finally:
            # leave the page on its defaults so the monitoring scan is not affected by our filters
            try:
                self.driver.refresh()
                self.wait_for_page_load(timeout=10)
            except Exception:
                pass
            self._browser_lock.release()
        return results

    def _run_mark_job(self, job, tickets, remark_label=None):
        def _on_result(r):
            with self._mark_jobs_lock:
                job['results'].append(r)
                job['done'] = len(job['results'])
        try:
            self.mark_tickets_already_sent(tickets, on_result=_on_result, remark_label=remark_label)
            with self._mark_jobs_lock:
                job['status'] = 'finished'
        except Exception as e:
            with self._mark_jobs_lock:
                job['status'] = 'failed'
                job['error'] = str(e)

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
        
        if WD_AGENT_AVAILABLE:
            self.log_message("🤖 Starting WD Bot Agent in background...", "info")
            wd_agent.start_bot_background(self)
            # ✅ Re-sync AFTER wd_agent's own load_checker_config() runs, so
            # Mpobot's copy (the source of truth for the API/UI) wins and
            # both sides end up with the identical enabled/device_ip values —
            # instead of silently disagreeing based on load order.
            wd_agent.update_checker_config(checker_config)
            self.log_message(
                f"🔗 Checker config synced to WD Agent: device_ip={checker_config.get('device_ip')} "
                f"enabled={checker_config.get('enabled')}", "info"
            )
        else:
            self.log_message("⚠️ wd_agent.py not found. WD Bot features disabled.", "warning")
        
        self.start_device_processors()
        self.start_web_server()
        self._start_maintenance_worker()
        self._start_update_worker()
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
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════
def main():
    if sys.platform == 'win32' and getattr(sys, 'frozen', False):
        import multiprocessing
        multiprocessing.freeze_support()
    
    
    
    server = AutoWDServer().startup()
    
    print(f"\n{'=' * 57}")
    print(f"  ✨ {APP_NAME} — Headless Server v3.2")
    print(f"  🌐 Web Panel  : http://127.0.0.1:{WEB_PORT}")
    print(f"  📊 API Health : http://127.0.0.1:{WEB_PORT}/api/health")
    print(f"  🏦 Banks API  : http://127.0.0.1:{WEB_PORT}/api/banks/status")
    print(f"  📁 Banks dir  : {bank_loader.get_banks_dir()}")
    print(f"  Press Ctrl+C to stop")
    print(f"{'=' * 57}\n")
    
    def _handle_signal(sig, frame):
        print("\n🔌 Shutting down gracefully…", flush=True)
        server._cleanup_on_exit()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        server._cleanup_on_exit()

if __name__ == "__main__":
    main()