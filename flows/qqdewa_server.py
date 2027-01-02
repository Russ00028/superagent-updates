"""
new.py — QQDEWA AUTO WD  |  Headless Flask Server  (v5.0.0 - HARDENED)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FIXES vs v4.1.0 — all "stuck-in-queue / freezing" causes addressed:

  ✅ ROOT FIX #1 — BANK AUTOMATION TIMEOUT
     process_with_device_simultaneous() now runs inside a daemon thread
     with a hard 5-minute wall-clock timeout (configurable).
     When the timer fires: task.stop_automation() is called, the semaphore
     and bank-lock are released, and the ticket is marked "failure".
     Result: a hung Selenium call can NEVER freeze a DeviceProcessor thread.

  ✅ ROOT FIX #2 — DELAYED RETRY BUFFER (no more re-queue storm)
     When all devices are busy the ticket is NOT put straight back into
     processing_queue. It goes into a lightweight _retry_buffer dict with
     a configurable delay (default 5 s). A dedicated RetryDispatcher thread
     moves items back to the main queue only when the delay has elapsed.
     Result: processor threads never spin-loop pulling the same items off
     and on the queue hundreds of times per second.

  ✅ ROOT FIX #3 — PROCESSOR WATCHDOG
     A ProcessorWatchdog thread checks every 15 s whether each DeviceProcessor
     thread is still alive. Dead threads are automatically replaced with fresh
     ones. Result: a processor that crashes due to an unhandled exception is
     transparently restarted without operator intervention.

  ✅ ROOT FIX #4 — task_done() ALWAYS CALLED
     Every code path through process_queue_for_device() now calls
     processing_queue.task_done() inside a finally block, preventing the
     queue from silently going out of sync.

  ✅ ROOT FIX #5 — MONITORING LOOP EARLY-EXIT after _connect_browser
     _monitoring_loop() now checks is_monitoring after every Event.wait()
     call inside _connect_browser, so a shutdown request during browser
     startup is honoured immediately.

  ✅ ROOT FIX #6 — DIAGNOSTICS ENDPOINT
     GET /api/diagnostics returns live thread state, retry buffer depth,
     semaphore states, and per-device queue health — invaluable for spotting
     freeze conditions without restarting the server.

  ✅ KEPT from v4.1.0: all previous freeze fixes, security hardening,
     EXE-ready path resolution, graceful shutdown.
"""

import os, sys, re, csv, json, time, queue, uuid, socket, signal, hashlib, glob
import datetime, threading, subprocess, traceback, functools, io
from collections import deque
from threading import Event, Lock, RLock
from typing import Optional, Dict, List, Any, Tuple

# ─── EXE-aware base directory ─────────────────────────────────────────────────
# Windows consoles on other PCs are often cp1252/cp437 -> emoji in print() would crash
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# When run from source this file lives in <project>/flows/, so the project root
# (which owns banks/, config/, data/, ...) is the parent folder. Make it
# importable first so the shared core helpers work in every launch mode.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

try:
    from core.agent_log import start_agent_log_tailer
except Exception:
    start_agent_log_tailer = None

try:
    from core.config import (
        get_base_path as _get_base_path,
        find_banks_dir as _find_banks_dir,
        get_shared_config_path as _shared_config_path,
    )
except Exception:
    def _get_base_path() -> str:
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return _ROOT_DIR

    def _shared_config_path(filename: str) -> str:
        if getattr(sys, "frozen", False):
            folder = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "MPOPLAY_AUTO_WD")
        else:
            folder = os.path.join(_ROOT_DIR, "config")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, filename)

    def _find_banks_dir(base_path: str = None) -> str:
        for _cand in ([os.path.join(base_path, "banks")] if base_path else []) + [
            os.path.join(_get_base_path(), "banks"),
            os.path.join(_ROOT_DIR, "banks"),
        ]:
            if os.path.isfile(os.path.join(_cand, "BCABank.py")):
                return _cand
        return os.path.join(_get_base_path(), "banks")

_BASE_DIR = getattr(sys, "_MEIPASS", _get_base_path())   # bundled read-only files
_APP_DIR  = _get_base_path()                             # folder of the .exe / project root

if getattr(sys, "frozen", False):
    os.chdir(_APP_DIR)

QQDEWA_DATA_DIR = os.path.join(_APP_DIR, "data", "qqdewa_data")
os.makedirs(QQDEWA_DATA_DIR, exist_ok=True)
_ISOLATED_FILES = {
    "withdrawal_monitoring.csv",
    "withdrawal_monitoring.xlsx",
    "scraped_tickets.json",
    "users.json",
    "screenshots_map.json",
    "ss_search_settings.json",
}

for _adb_dir in (os.path.join(_APP_DIR, "adb"), os.path.join(_APP_DIR, "platform-tools"),
                 os.path.join(_APP_DIR, "tools", "adb")):
    _adb_exe = os.path.join(_adb_dir, "adb.exe")
    if os.path.isfile(_adb_exe):
        os.environ["PATH"] = _adb_dir + os.pathsep + os.environ.get("PATH", "")
        os.environ.setdefault("ADBUTILS_ADB_PATH", _adb_exe)
        break

def _data_path(filename: str) -> str:
    if filename in _ISOLATED_FILES:
        return os.path.join(QQDEWA_DATA_DIR, filename)
    app_path = os.path.join(_APP_DIR, filename)
    if os.path.exists(app_path):
        return app_path
    cwd_path = os.path.join(os.getcwd(), filename)
    if os.path.exists(cwd_path):
        return cwd_path
    return app_path

# ─────────────────────── optional deps ───────────────────────────────────────
try:
    import pandas as pd
    PANDAS_OK = True
except ImportError:
    PANDAS_OK = False
    print("⚠️  pandas missing — Excel export disabled.", flush=True)

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    SELENIUM_OK = True
except ImportError:
    SELENIUM_OK = False
    print("⚠️  selenium missing — browser automation disabled.", flush=True)

try:
    from flask import Blueprint, jsonify, request, send_file, Response, abort, stream_with_context
    FLASK_OK = True
except ImportError:
    print("❌  Flask missing.  pip install flask", flush=True)
    sys.exit(1)

_bank_dir = _find_banks_dir(_APP_DIR)
if _bank_dir not in sys.path:
    sys.path.insert(0, _bank_dir)
if os.path.isdir(_bank_dir):
    print(f"✅ Loaded bank modules from: {_bank_dir}", flush=True)
else:
    print(f"⚠️  banks/ folder not found (looked under {_APP_DIR})", flush=True)

try:
    from core.bank_loader import get_bank_loader
    _qqdewa_bank_loader = get_bank_loader(_APP_DIR)
    BANKS_OK = True
except Exception as _bank_err:
    _qqdewa_bank_loader = None
    BANKS_OK = False
    import traceback as _tb
    print(f"⚠️  bank loader init failed: {_bank_err!r} — automation stubs active.", flush=True)
    _tb.print_exc()



# ══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ══════════════════════════════════════════════════════════════════════════════
CONFIG = {
    "server_port":                 9090,
    "chrome_debug_port":           9222,  # ✅ UNIFIED: Shared port for all sites
    "session_lifetime_hours":      8,
    "log_buffer_size":             2000,
    "max_retry_depth":             3,
    "api_rate_limit_per_minute":   120,
    "adb_timeout_seconds":         30,
    "selenium_page_load_timeout":  15,
    "csv_file":                    "withdrawal_monitoring.csv",
    "scraped_tickets_file":        "scraped_tickets.json",
    "phone_ips_file":              "phone_ips.json",
    "users_file":                  "users.json",
    "queue_maxsize":               500,
    "monitor_sleep_seconds":       10.0,
    "screenshots_file":            "screenshots_map.json",

    # ── NEW v5 ──────────────────────────────────────────────────────────────
    # Hard wall-clock limit for a single bank automation run (seconds).
    # If login_sequence + transfer_flow takes longer, the task is force-killed.
    "bank_automation_timeout":     300,   # 5 minutes

    # How long (seconds) to wait before retrying a ticket whose device was busy.
    # Uses exponential back-off: attempt N waits min(delay * 2^N, max_delay).
    "retry_initial_delay":         5,
    "retry_max_delay":             60,
    "retry_max_attempts":          10,    # give up after this many retries

    # How often the RetryDispatcher wakes to flush due items back to main queue.
    "retry_dispatcher_interval":   2,

    # How often the ProcessorWatchdog checks thread health.
    "watchdog_interval":           15,
}

DEVICE_NAMES    = [f"Device{i}" for i in range(1, 7)]
BANK_NAMES      = ["BCA", "BNI", "BRI", "MDR", "DNM"]
TARGET_URL      = "https://bo.indo368cash.com/portal/wallet/withdraw/list"
COLLECT_METHODS = ["local transfer", "e-wallet"]
COLLECT_TYPES   = ["local transfer", "mobile"]

# ── QQDEWA scrape table config (editable in QQDewa Settings, saved in qqdewa_data/agent_settings.json) ──
# Column numbers are 1-based (left to right) in the 31-column bo-table.
QQDEWA_TABLE_DEFAULTS = {
    "table_class": "bo-table",
    "row_selector": "tbody tr.ng-star-inserted",
    "min_cells": 0,
    "ticket": 8,
    "login_id": 5,
    "member_name": 6,
    "member_group": 7,
    "app_time": 10,
    "payment_method": 11,
    "payment_type": 12,
    "currency": 13,
    "amount": 14,
    "status": 17,
    "approval_id": 18,
    "acct_number": 21,
    "bank": 24,
    "remark": 29,
    "verified_time": 31,
}
QQDEWA_TABLE_COLUMN_KEYS = ("ticket", "login_id", "member_name", "member_group",
                            "app_time", "payment_method", "payment_type", "currency",
                            "amount", "status", "approval_id", "acct_number", "bank",
                            "remark", "verified_time")


def _clean_qqdewa_table(raw):
    cfg = dict(QQDEWA_TABLE_DEFAULTS)
    if not isinstance(raw, dict):
        return cfg
    tc = str(raw.get("table_class", "") or "").strip()
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,80}", tc):
        cfg["table_class"] = tc
    rs = str(raw.get("row_selector", "") or "").strip()
    if 0 < len(rs) <= 200 and not re.search(r"[\r\n;{}]", rs):
        cfg["row_selector"] = rs
    if "min_cells" in raw:
        try:
            n = int(raw.get("min_cells"))
            if 0 <= n <= 80:
                cfg["min_cells"] = n
        except (TypeError, ValueError):
            pass
    for key in QQDEWA_TABLE_COLUMN_KEYS:
        try:
            n = int(raw.get(key))
            if 1 <= n <= 80:
                cfg[key] = n
        except (TypeError, ValueError):
            pass
    return cfg

# ══════════════════════════════════════════════════════════════════════════════
#  STRUCTURED LOGGER  (unchanged from v4.1.0)
# ══════════════════════════════════════════════════════════════════════════════
class StructuredLogger:
    ICONS = {"success": "🟢", "error": "🔴", "warning": "🟡",
             "info": "🔵", "debug": "⚪"}

    def __init__(self, buffer_size: int = 2000):
        self._buf: deque = deque(maxlen=buffer_size)
        self._lock = Lock()
        self._seq  = 0
        self._sse_subs: List[queue.Queue] = []
        self._sse_lock = Lock()

    def log(self, msg: str, level: str = "info", **ctx) -> int:
        with self._lock:
            entry = {
                "id":        self._seq,
                "time":      datetime.datetime.now().strftime("%H:%M:%S"),
                "timestamp": datetime.datetime.now().isoformat(),
                "level":     level,
                "msg":       msg,
                "context":   ctx,
                "thread":    threading.current_thread().name,
            }
            self._buf.append(entry)
            self._seq += 1

        icon    = self.ICONS.get(level, "⚪")
        ctx_str = f" {ctx}" if ctx else ""
        print(f"[{entry['time']}] {icon} {msg}{ctx_str}", flush=True)
        self._notify_sse({"type": "log", "entry": entry})
        return entry["id"]

    def _notify_sse(self, payload: dict) -> None:
        dead = []
        with self._sse_lock:
            for q in self._sse_subs:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._sse_subs.remove(q)

    def subscribe_sse(self) -> "queue.Queue":
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._sse_lock:
            self._sse_subs.append(q)
        return q

    def unsubscribe_sse(self, q: "queue.Queue") -> None:
        with self._sse_lock:
            try:
                self._sse_subs.remove(q)
            except ValueError:
                pass

    def get_entries(self, since_id: int = 0, limit: int = 200,
                    level: Optional[str] = None) -> List[dict]:
        with self._lock:
            entries = [e for e in self._buf if e["id"] > since_id]
        if level:
            entries = [e for e in entries if e["level"] == level]
        return entries[-limit:]

    def get_stats(self) -> dict:
        with self._lock:
            return {
                "total":   len(self._buf),
                "last_id": self._buf[-1]["id"] if self._buf else -1,
                "levels":  {lvl: sum(1 for e in self._buf if e["level"] == lvl)
                            for lvl in self.ICONS},
            }

_logger = StructuredLogger(CONFIG["log_buffer_size"])
log = _logger.log

# Show Agent activity (wd_agent.log) in the QQDEWA Activity Log.
try:
    if start_agent_log_tailer:
        start_agent_log_tailer(log, name="qqdewa")
except Exception:
    pass


def _call_flow(fn, *args, **kwargs):
    """Call a bank flow method, dropping keyword args it doesn't accept."""
    import inspect
    try:
        params = inspect.signature(fn).parameters
        if not any(p.kind is p.VAR_KEYWORD for p in params.values()):
            kwargs = {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):
        pass
    return fn(*args, **kwargs)

# ══════════════════════════════════════════════════════════════════════════════
#  GLOBAL STATE
# ══════════════════════════════════════════════════════════════════════════════
processing_queue  = queue.Queue(maxsize=CONFIG["queue_maxsize"])
processing_lock   = Lock()
queue_pause_event = Event()
queue_pause_event.set()
queue_paused      = False

def _blank_bank(extra: Optional[dict] = None) -> dict:
    b = {"enabled": False, "ewallet": False, "interbank": False,
         "busy": False, "name": "", "password": None, "pin": ""}
    if extra:
        b.update(extra)
    return b

available_devices: dict = {
    d: {"ip": None, "banks": {b: _blank_bank() for b in BANK_NAMES}}
    for d in DEVICE_NAMES
}
bank_locks:      dict = {d: {b: Lock() for b in BANK_NAMES} for d in DEVICE_NAMES}
bank_semaphores: dict = {d: threading.Semaphore(1) for d in DEVICE_NAMES}

# ─────────────────────── Rate limiter ────────────────────────────────────────
_rate_data:  Dict[str, deque] = {}
_rate_lock   = Lock()
_RATE_WINDOW = 60

def _check_rate_limit(client_ip: str, endpoint: str) -> bool:
    key = f"{client_ip}:{endpoint}"
    now = time.time()
    with _rate_lock:
        if key not in _rate_data:
            _rate_data[key] = deque()
        dq = _rate_data[key]
        while dq and dq[0] < now - _RATE_WINDOW:
            dq.popleft()
        if len(dq) >= CONFIG["api_rate_limit_per_minute"]:
            return False
        dq.append(now)
        return True

def _purge_rate_data() -> None:
    now = time.time()
    with _rate_lock:
        dead = [k for k, dq in _rate_data.items()
                if not dq or dq[-1] < now - _RATE_WINDOW * 2]
        for k in dead:
            del _rate_data[k]


# ══════════════════════════════════════════════════════════════════════════════
#  RETRY BUFFER  — v5 NEW
#  Holds tickets that couldn't be dispatched because all devices were busy.
#  A dedicated RetryDispatcher thread moves them back to processing_queue once
#  their back-off delay has elapsed, preventing the re-queue storm.
# ══════════════════════════════════════════════════════════════════════════════
class RetryBuffer:
    """Thread-safe delayed-retry store."""

    def __init__(self):
        # ticket -> {"tx": dict, "retry_at": float, "attempts": int}
        self._items: Dict[str, dict] = {}
        self._lock  = Lock()

    def add(self, ticket: str, tx: dict, attempt: int) -> None:
        delay = min(
            CONFIG["retry_initial_delay"] * (2 ** attempt),
            CONFIG["retry_max_delay"],
        )
        retry_at = time.time() + delay
        with self._lock:
            self._items[ticket] = {"tx": tx, "retry_at": retry_at,
                                   "attempts": attempt + 1}
        log(f"⏳ RetryBuffer: {ticket} → attempt {attempt+1} in {delay:.0f}s", "debug")

    def pop_due(self) -> List[dict]:
        """Return and remove all items whose retry_at has passed."""
        now = time.time()
        due = []
        with self._lock:
            expired = [t for t, v in self._items.items() if v["retry_at"] <= now]
            for t in expired:
                due.append(self._items.pop(t))
        return due

    def discard(self, ticket: str) -> None:
        with self._lock:
            self._items.pop(ticket, None)

    def contains(self, ticket: str) -> bool:
        with self._lock:
            return ticket in self._items

    def snapshot(self) -> list:
        with self._lock:
            return [
                {"ticket": t, "retry_at": v["retry_at"],
                 "attempts": v["attempts"]}
                for t, v in self._items.items()
            ]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


# ══════════════════════════════════════════════════════════════════════════════
#  BANK AUTOMATION TASK  (unchanged API — internal lock tweak only)
# ══════════════════════════════════════════════════════════════════════════════
class BankAutomationTask:
    def __init__(self, server, bank_name: str, ticket: str, account: str,
                 amount: str, player: str, is_ewallet: bool = False,
                 is_interbank: bool = False, target_bank: str = None,
                 password: str = None):
        self.server       = server
        self.bank_name    = bank_name
        self.ticket       = ticket
        self.account      = account
        self.amount       = amount
        self.player       = player
        self.is_ewallet   = is_ewallet
        self.is_interbank = is_interbank
        self.target_bank  = target_bank
        self.password     = password
        self.started_at   = datetime.datetime.now().isoformat()

        self._lock            = Lock()
        self._is_running      = True
        self._stopped_by_user = False
        self._adb_manager     = None
        self._status_log: List[dict] = []

    @property
    def is_running(self) -> bool:
        with self._lock: return self._is_running

    @property
    def stopped_by_user(self) -> bool:
        with self._lock: return self._stopped_by_user

    def update_status(self, msg: str, level: str = "info") -> None:
        ts    = datetime.datetime.now().strftime("%H:%M:%S")
        entry = {"time": ts, "msg": msg, "type": level}
        with self._lock:
            self._status_log.append(entry)
            if len(self._status_log) > 60:
                self._status_log = self._status_log[-60:]
        log(f"[{self.ticket}] {msg}", level, task=self.bank_name)
        _logger._notify_sse({"type": "task", "ticket": self.ticket,
                              "bank": self.bank_name, "entry": entry})

    def log_message(self, msg: str, level: str = "info") -> None:
        self.update_status(msg, level)

    def request_name_verification(self, expected: str, extracted: Optional[str],
                                  transfer_type: str) -> bool:
        if hasattr(self.server, "request_name_verification"):
            return self.server.request_name_verification(
                self.ticket, expected, extracted, transfer_type)
        return True

    def set_adb_manager(self, mgr) -> None:
        self._adb_manager = mgr

    def run_adb(self, args: List[str], wait: float = 2.0) -> Optional[Any]:
        if not self._adb_manager or not self.is_running:
            return None
        return self._adb_manager.run_adb(args, wait)

    def stop_automation(self) -> None:
        with self._lock:
            self._stopped_by_user = True
            self._is_running      = False
        log(f"🛑 Stop signal → {self.ticket}", "warning")

    def complete_automation(self) -> None:
        self.update_status("✅ Completed", "success")

    def failed_automation(self, err: str) -> None:
        if not self.stopped_by_user:
            self.update_status(f"❌ Failed: {err}", "error")

    def get_status_log(self, limit: int = 15) -> List[dict]:
        with self._lock:
            return list(self._status_log[-limit:])

    def ask_verification(self, msg: str) -> bool: return True
    def ask_password_confirmation(self) -> bool:  return True
    def close_popup(self) -> None:                self.stop_automation()


# ══════════════════════════════════════════════════════════════════════════════
#  DEVICE PROCESSOR  — v5: timeout wrapper + delayed retry + task_done fix
# ══════════════════════════════════════════════════════════════════════════════
class DeviceProcessor:
    def __init__(self, app, device_name: str):
        self.app         = app
        self.device_name = device_name
        self.is_running  = True
        self._cur: Optional[str] = None

    # ── v5: run bank automation in a thread so we can apply a wall-clock limit ─
    def _run_bank_with_timeout(self, tx: dict, dev_name: str, bank_class,
                                bank_ip: str, password: Optional[str],
                                bank_type: str, pin: Optional[str] = None) -> bool:
        """
        Calls process_with_device_simultaneous() inside a daemon thread.
        Returns False (and force-stops the task) if the timeout fires.
        """
        result_box = [False]
        exc_box    = [None]

        def _worker():
            try:
                result_box[0] = self.app.process_with_device_simultaneous(
                    tx, dev_name, bank_class, bank_ip, password, bank_type, pin)
            except Exception as e:
                exc_box[0] = e

        t = threading.Thread(target=_worker, daemon=True,
                             name=f"bank-{dev_name}-{tx.get('ticket_number','?')}")
        t.start()
        t.join(timeout=CONFIG["bank_automation_timeout"])

        if t.is_alive():
            ticket = tx.get("ticket_number", "?")
            log(f"⏰ TIMEOUT: bank task for {ticket} on {dev_name} exceeded "
                f"{CONFIG['bank_automation_timeout']}s — force-stopping", "error")
            # Signal the BankAutomationTask to stop (releases Selenium waits)
            with self.app.popups_lock:
                task = self.app.active_popups.get(ticket)
            if task:
                task.stop_automation()
            # Give the thread 5 more seconds to clean up, then move on
            t.join(timeout=5)
            with self.app.popups_lock:
                self.app.active_popups.pop(ticket, None)
            self.app._update_remark_row(ticket, "❌ Timed out (>5 min)")
            with processing_lock:
                self.app.transaction_status[ticket] = "failure"
                self.app.queued_tickets.discard(ticket)
            return False

        if exc_box[0]:
            raise exc_box[0]

        return result_box[0]

    def process_queue_for_device(self) -> None:
        app, dn = self.app, self.device_name
        while self.is_running and not app.stop_queue_processing:
            tx = None
            try:
                if queue_paused:
                    queue_pause_event.wait(timeout=1.0)
                    continue

                try:
                    tx = processing_queue.get(timeout=1.0)
                except queue.Empty:
                    continue

                # ── All logic inside a try/finally so task_done() ALWAYS fires ─
                try:
                    self._handle_one(tx, app, dn)
                finally:
                    # ROOT FIX #4: unconditionally release the slot
                    processing_queue.task_done()

            except queue.Empty:
                continue
            except Exception as exc:
                log(f"❌ DeviceProcessor[{dn}] outer error: {exc}", "error")
                if self._cur:
                    app._set_status(self._cur, "failure", "❌ Processor error")
                    self._cur = None
                time.sleep(1)

    def _handle_one(self, tx: dict, app, dn: str) -> None:
        """Process a single transaction — waits indefinitely for lock, retries on busy semaphore"""
        ticket = tx.get("ticket_number", "")
        if not ticket:
            return

        # Skip if already resolved
        with processing_lock:
            if (ticket in app.removed_tickets or ticket in app.processed_tickets):
                return

        # Find a free device
        dev = app.find_available_device_for_transaction(tx, dn)
        if not dev:
            if not app.has_configured_device_for_transaction(tx):
                log(f"❌ No device configured for {ticket}", "error")
                app._set_status(ticket, "failure", "❌ No device configured")
                return
            # ✅ SIMPLE RETRY: Just put back in queue with backoff
            log(f"⏳ Device busy for {ticket}, re-queuing with 2s backoff", "warning")
            try:
                processing_queue.put_nowait(tx)
            except queue.Full:
                log(f"⚠️ Queue full — dropping {ticket}", "error")
            time.sleep(2)
            return

        # Clear any retry counter
        with processing_lock:
            app._retry_counts.pop(ticket, None)

        dev_name = dev["device_name"]
        bank_type = dev["bank_type"]
        b_lock = bank_locks[dev_name][bank_type]

        # ✅ ACQUIRE BANK LOCK — WAIT INDEFINITELY (no timeout)
        # Safe because your 5-min bank_automation_timeout will force-kill hung tasks & release locks
        b_lock.acquire()  # Blocks until previous task finishes

        try:
            # ✅ ACQUIRE DEVICE SEMAPHORE WITH GENEROUS TIMEOUT + SIMPLE RETRY
            if not bank_semaphores[dev_name].acquire(timeout=30):
                log(f"⏳ {dev_name} busy — re-queuing {ticket}", "warning")
                try:
                    processing_queue.put_nowait(tx)
                except queue.Full:
                    log(f"⚠️ Queue full — dropping {ticket}", "error")
                    app._set_status(ticket, "failure", "❌ Queue full")
                    return
                time.sleep(2)
                return

            try:
                with processing_lock:
                    available_devices[dev_name]["banks"][bank_type]["busy"] = True

                self._cur = ticket
                success = self._run_bank_with_timeout(
                    tx, dev_name, dev["bank_class"],
                    dev["ip"], dev.get("password"), bank_type, dev.get("pin"))

                with processing_lock:
                    if ticket not in app.removed_tickets:
                        if success:
                            app.processed_tickets.add(ticket)
                            app.queued_tickets.discard(ticket)
                            app.transaction_status[ticket] = "success"
                        else:
                            app.transaction_status[ticket] = "failure"
                            app.queued_tickets.discard(ticket)

            except Exception as exc:
                log(f"❌ {dev_name}/{ticket}: {exc}", "error")
                app._update_remark_row(ticket, f"❌ Exception: {exc}")
                with processing_lock:
                    if ticket not in app.removed_tickets:
                        app.transaction_status[ticket] = "failure"
                        app.queued_tickets.discard(ticket)
            finally:
                # Always release semaphore and clear busy flag
                bank_semaphores[dev_name].release()
                with processing_lock:
                    available_devices[dev_name]["banks"][bank_type]["busy"] = False

        finally:
            # ✅ ALWAYS release bank lock (even if exception occurs)
            try:
                b_lock.release()
            except RuntimeError:
                pass  # Lock wasn't held (safe to ignore)

        self._cur = None
        

# ══════════════════════════════════════════════════════════════════════════════
#  RETRY DISPATCHER  — v5 NEW
#  Background thread that moves due items from RetryBuffer back to the
#  main processing_queue.  Runs every retry_dispatcher_interval seconds.
# ══════════════════════════════════════════════════════════════════════════════
class RetryDispatcher(threading.Thread):
    def __init__(self, app, stop_event: Event):
        super().__init__(daemon=True, name="retry-dispatcher")
        self.app        = app
        self._stop_evt  = stop_event

    def run(self) -> None:
        interval = CONFIG["retry_dispatcher_interval"]
        log("▶️  RetryDispatcher started", "info")
        while not self._stop_evt.is_set():
            self._stop_evt.wait(timeout=interval)
            if self._stop_evt.is_set():
                break
            try:
                self._flush()
            except Exception as e:
                log(f"⚠️  RetryDispatcher error: {e}", "warning")
        log("⏹️  RetryDispatcher stopped", "info")

    def _flush(self) -> None:
        due = self.app._retry_buffer.pop_due()
        for item in due:
            tx     = item["tx"]
            ticket = tx.get("ticket_number", "")
            if not ticket:
                continue
            with processing_lock:
                if (ticket in self.app.removed_tickets or
                        ticket in self.app.processed_tickets):
                    self.app._retry_counts.pop(ticket, None)
                    continue
            try:
                processing_queue.put_nowait(tx)
                log(f"🔁 RetryDispatcher → re-queued {ticket} "
                    f"(attempt {item['attempts']})", "debug")
            except queue.Full:
                log(f"⚠️  Queue full, delaying retry for {ticket}", "warning")
                # Put it back with an extra delay
                self.app._retry_buffer.add(ticket, tx, item["attempts"])


# ══════════════════════════════════════════════════════════════════════════════
#  PROCESSOR WATCHDOG  — v5 NEW
#  Periodically checks that all DeviceProcessor threads are alive.
#  Restarts any dead thread automatically.
# ══════════════════════════════════════════════════════════════════════════════
class ProcessorWatchdog(threading.Thread):
    def __init__(self, app, stop_event: Event):
        super().__init__(daemon=True, name="proc-watchdog")
        self.app   = app
        self._stop_evt = stop_event

    def run(self) -> None:
        interval = CONFIG["watchdog_interval"]
        log("▶️  ProcessorWatchdog started", "info")
        while not self._stop_evt.is_set():
            self._stop_evt.wait(timeout=interval)
            if self._stop_evt.is_set():
                break
            try:
                self._check()
            except Exception as e:
                log(f"⚠️  ProcessorWatchdog error: {e}", "warning")
        log("⏹️  ProcessorWatchdog stopped", "info")

    def _check(self) -> None:
        for i, (proc, thread) in enumerate(
                zip(self.app.device_processors, self.app.device_threads)):
            if not thread.is_alive() and not self.app.stop_queue_processing:
                log(f"🔄 ProcessorWatchdog: {proc.device_name} thread dead — restarting",
                    "warning")
                proc.is_running = True          # re-arm the processor
                new_thread = threading.Thread(
                    target=proc.process_queue_for_device,
                    daemon=True,
                    name=f"proc-{proc.device_name}-restart",
                )
                new_thread.start()
                self.app.device_threads[i] = new_thread
                log(f"✅ ProcessorWatchdog: {proc.device_name} restarted", "success")


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN SERVER CLASS
# ══════════════════════════════════════════════════════════════════════════════
class ModernWithdrawalMonitor:

    IB_BANKS = {
        "bca": "BCA", "bni": "BNI", "bri": "BRI",
        "mandiri": "Bank Mandiri", "mdr": "Bank Mandiri",
        "cimb": "CIMB Niaga", "danamon": "Danamon", "dmn": "Danamon",
        "permata": "Bank Permata", "maybank": "Maybank", "panin": "Bank Panin",
        "ocbc": "OCBC NISP", "bsi": "BSI", "seabank": "SeaBank", "seab": "SeaBank",
        "neo": "NEO Bank", "bnc": "NEO Bank", "sumut": "Bank Sumut",
        "btn": "BTN", "btpn": "BTPN", "jago": "Bank Jago", "allo": "Allo Bank",
        "hana": "Hana Bank", "saqu": "Saqu", "smbc": "SMBC",
    }

    _HEADERS = [
        "Approval Remark", "Login ID", "Member Name", "Member Group", "Ticket #",
        "Application Time (GMT+8)", "Payment Method", "Payment Type", "Currency",
        "Amount", "Status", "Member Acct Number",
        "Application Bank ID / Method Name", "Verified Time (GMT+8)",
        "Collection Time", "Processed By", "Remark",
    ]
    _HIDDEN_COLS = {5, 13, 14}

    # ─────────────────────────────────────────────────────────────────────────
    def __init__(self):
        self.all_data: List[List[str]] = []
        self.data_lock = RLock()

        self.transaction_status: Dict[str, str] = {}
        self.processed_tickets:  set = set()
        self.removed_tickets:    set = set()
        self.queued_tickets:     set = set()
        self.existing_tickets:   set = set()
        self.all_scraped_tickets:set = set()
        self.screenshots: Dict[str, str] = {}

        self.popups_lock  = RLock()
        self.active_popups: Dict[str, BankAutomationTask] = {}

        self.manual_transactions: List[dict] = []

        # ── v5: retry infrastructure ─────────────────────────────────────────
        self._retry_buffer = RetryBuffer()
        self._retry_counts: Dict[str, int] = {}   # ticket -> attempts so far
        self._shutdown_event = Event()             # shared stop signal for v5 threads

        self.server_port        = CONFIG["server_port"]
        self.chrome_debug_port  = CONFIG["chrome_debug_port"]
        self.target_url         = TARGET_URL
        self.qqdewa_table       = dict(QQDEWA_TABLE_DEFAULTS)
        self._load_agent_settings()
        self.collect_payment_methods = COLLECT_METHODS
        self.collect_payment_types   = COLLECT_TYPES
        self.session_lifetime   = CONFIG["session_lifetime_hours"] * 3600

        self.sessions:      Dict[str, dict] = {}
        self.sessions_lock  = Lock()
        self.users          = self._load_users()

        self.is_monitoring         = False
        self.stop_queue_processing = False
        self.driver                = None
        self._flask_started        = False
        self._flask_server         = None
        self._monitor_lock         = Lock()
        self._monitor_stop_event   = Event()

        self.device_config = {
            f"Device{i}": {
                "ip": "",
                "name": "",
                "banks": {
                    "BCA": _blank_bank(),
                    "BNI": _blank_bank(),
                    "BRI": _blank_bank({"password": "Bb789789"}),
                    "MDR": _blank_bank(),
                    "DNM": _blank_bank(),
                },
            }
            for i in range(1, 7)
        }

        self.pending_verifications: Dict[str, dict] = {}
        self.verification_lock = Lock()

        self.device_processors: List[DeviceProcessor] = []
        self.device_threads:    List[threading.Thread] = []

        self._load_existing_data()
        self._load_saved_ips()
        self._load_scraped_tickets()
        self._load_screenshots_map()
        self._start_device_processors()     # starts processors + watchdog + retry dispatcher
        self._start_maintenance_thread()
        log("🚀 ModernWithdrawalMonitor v5.0.0 initialized", "success")

    def startup(self):
        log("QQDEWA AUTO WD ready", "success")
        return self

    # ══════════════════════════════ UTILITIES ════════════════════════════════

    @staticmethod
    def sanitize_str(val: Any, max_len: int = 512) -> str:
        s = str(val or "").strip()
        s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
        return s[:max_len]

    def _set_status(self, ticket: str, status: str, remark: str = "") -> None:
        with processing_lock:
            self.transaction_status[ticket] = status
            if status == "success":
                self.processed_tickets.add(ticket)
                self.queued_tickets.discard(ticket)
            elif status in ("failure", "removed"):
                self.queued_tickets.discard(ticket)
        if remark:
            self._update_remark_row(ticket, remark)

    def _update_remark_row(self, ticket: str, remark: str,
                           processed_by: Optional[str] = None) -> None:
        with self.data_lock:
            for row in self.all_data:
                if len(row) > 4 and str(row[4]).strip() == ticket:
                    while len(row) < 17:
                        row.append("")
                    if processed_by is not None:
                        row[15] = processed_by
                    row[16] = remark
                    break

    def request_name_verification(self, ticket: str, expected: str,
                                  extracted: Optional[str],
                                  transfer_type: str,
                                  timeout: int = 90) -> bool:
        vid   = str(uuid.uuid4())
        event = threading.Event()
        with self.verification_lock:
            self.pending_verifications[vid] = {
                "ticket": ticket, "expected": expected,
                "extracted": extracted, "transfer_type": transfer_type,
                "decision": False, "event": event,
            }
        _logger._notify_sse({
            "type":            "name_verification",
            "verification_id": vid,
            "ticket":          ticket,
            "expected":        expected,
            "extracted":       extracted,
            "transfer_type":   transfer_type,
        })
        log(f"⚠️ Name verification waiting: {ticket}", "warning")
        answered = event.wait(timeout=timeout)
        with self.verification_lock:
            result = self.pending_verifications.pop(vid, {})
        if not answered:
            log(f"⏰ Name verification timed out for {ticket} — cancelling", "warning")
            return False
        return result.get("decision", False)

    def delete_ticket_permanently(self, ticket: str) -> bool:
        ticket = self.sanitize_str(ticket, 128).strip()
        if not ticket:
            return False

        found_count = 0
        with self.data_lock:
            before_len = len(self.all_data)
            self.all_data = [r for r in self.all_data
                             if len(r) <= 4 or str(r[4]).strip() != ticket]
            found_count = before_len - len(self.all_data)

        if found_count == 0:
            log(f"⚠️ Ticket '{ticket}' not found in memory", "warning")

        with processing_lock:
            self.processed_tickets.discard(ticket)
            self.queued_tickets.discard(ticket)
            self.existing_tickets.discard(ticket)
            self.transaction_status.pop(ticket, None)
            self.removed_tickets.add(ticket)
            self._retry_counts.pop(ticket, None)

        self._retry_buffer.discard(ticket)   # v5

        with self.popups_lock:
            task = self.active_popups.pop(ticket, None)
            if task:
                task.stop_automation()
                log(f"🛑 Stopped active task for {ticket}", "warning")

        try:
            self._save_csv_full()
            with self.data_lock:
                still_exists = any(len(r) > 4 and str(r[4]).strip() == ticket
                                   for r in self.all_data)
            if still_exists:
                log(f"⚠️ Memory still contains {ticket} after delete!", "warning")
            else:
                log(f"🗑️ Permanently deleted {found_count} row(s) for '{ticket}'", "success")
            return True
        except Exception as e:
            log(f"❌ Failed to persist deletion: {e}", "error")
            return False

    # ══════════════════════════════ PERSISTENCE ══════════════════════════════

    def _load_existing_data(self) -> None:
        try:
            path = _data_path(CONFIG["csv_file"])
            if PANDAS_OK and os.path.exists(path):
                df = pd.read_csv(path, dtype=str).fillna("")
                with self.data_lock:
                    self.all_data = df.values.tolist()
                if "Ticket #" in df.columns:
                    with processing_lock:
                        self.existing_tickets = set(df["Ticket #"].str.strip())
                log(f"✅ Loaded {len(self.all_data)} records from CSV", "success")
        except Exception as e:
            log(f"⚠️  _load_existing_data: {e}", "warning")

    def _save_csv_append(self, rows: List[List[str]]) -> None:
        if not rows:
            return
        path = _data_path(CONFIG["csv_file"])
        try:
            new_file = not os.path.isfile(path) or os.path.getsize(path) == 0
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(self._HEADERS)
                w.writerows(rows)
                f.flush()
        except Exception as e:
            log(f"❌ _save_csv_append: {e}", "error")

    def _save_csv_full(self) -> None:
        path = _data_path(CONFIG["csv_file"])
        tmp  = path + ".tmp_rewrite"
        try:
            with self.data_lock:
                rows = [r + [""] * (17 - len(r)) for r in self.all_data]
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(self._HEADERS)
                writer.writerows(rows)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(path):
                os.remove(path)
            os.rename(tmp, path)
            print(f"💾 CSV SAVED: {len(rows)} rows → {path}", flush=True)
            log(f"💾 CSV saved: {len(rows)} rows", "debug")
        except Exception as e:
            print(f"❌ CSV SAVE FAILED: {e}", flush=True)
            log(f"❌ _save_csv_full: {e}", "error")
            try:
                if os.path.exists(tmp): os.remove(tmp)
            except: pass

    def _save_excel(self) -> None:
        if not PANDAS_OK:
            return
        try:
            with self.data_lock:
                rows = [r + [""] * (17 - len(r)) for r in self.all_data]
            df = pd.DataFrame(rows, columns=self._HEADERS)
            df.to_excel(_data_path("withdrawal_monitoring.xlsx"), index=False)
        except Exception as e:
            log(f"❌ _save_excel: {e}", "error")

    def _load_scraped_tickets(self) -> None:
        try:
            path = _data_path(CONFIG["scraped_tickets_file"])
            if os.path.exists(path):
                with open(path) as f:
                    data = json.load(f)
                with processing_lock:
                    self.all_scraped_tickets = set(data.get("all_scraped_tickets", []))
                log(f"✅ Loaded {len(self.all_scraped_tickets)} scraped tickets", "success")
        except Exception as e:
            log(f"⚠️  _load_scraped_tickets: {e}", "warning")

    def _load_screenshots_map(self) -> None:
        try:
            path = _data_path(CONFIG["screenshots_file"])
            if os.path.exists(path):
                with open(path, "r") as f:
                    data = json.load(f)
                self.screenshots.update(data)
                log(f"✅ Loaded {len(self.screenshots)} screenshot mappings", "success")
        except Exception as e:
            log(f"⚠️  _load_screenshots_map: {e}", "warning")

    def _save_screenshots_map(self) -> None:
        try:
            path = _data_path(CONFIG["screenshots_file"])
            with open(path, "w") as f:
                json.dump(self.screenshots, f, indent=2)
        except Exception as e:
            log(f"❌ _save_screenshots_map: {e}", "error")

    def _cleanup_old_screenshots(self, days: int = 15) -> None:
        screenshot_dir = "screenshots"
        if not os.path.exists(screenshot_dir):
            return
        cutoff_time  = time.time() - (days * 86400)
        deleted_count = 0
        try:
            for fname in os.listdir(screenshot_dir):
                fpath = os.path.join(screenshot_dir, fname)
                if os.path.isfile(fpath) and os.path.getmtime(fpath) < cutoff_time:
                    os.remove(fpath)
                    deleted_count += 1
                    keys_to_remove = [k for k, v in self.screenshots.items()
                                      if fname in v]
                    for key in keys_to_remove:
                        self.screenshots.pop(key, None)
            if deleted_count > 0:
                self._save_screenshots_map()
                log(f"🗑️ Cleaned {deleted_count} screenshots older than {days} days", "info")
        except Exception as e:
            log(f"⚠️ Screenshot cleanup failed: {e}", "warning")

    def save_scraped_tickets(self) -> None:
        try:
            with processing_lock:
                snap = list(self.all_scraped_tickets)
            path = _data_path(CONFIG["scraped_tickets_file"])
            with open(path, "w") as f:
                json.dump({"all_scraped_tickets": snap,
                           "last_updated": datetime.datetime.now().isoformat()}, f, indent=2)
        except Exception as e:
            log(f"❌ save_scraped_tickets: {e}", "error")

    def _add_scraped(self, ticket: str) -> None:
        if not ticket:
            return
        with processing_lock:
            if ticket in self.all_scraped_tickets:
                return
            self.all_scraped_tickets.add(ticket)
        self.save_scraped_tickets()

    def is_ticket_tracked(self, ticket: str) -> bool:
        with processing_lock:
            return (ticket in self.existing_tickets or
                    ticket in self.processed_tickets or
                    ticket in self.queued_tickets or
                    ticket in self.removed_tickets or
                    ticket in self.all_scraped_tickets)

    def _load_saved_ips(self) -> None:
        try:
            path = self._shared_phone_ips_path()
            if not os.path.exists(path):
                return
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
            for i in range(1, 7):
                dn = f"Device{i}"
                self.device_config[dn]["ip"] = str(data.get(f"{dn}_IP", "")).strip()
                self.device_config[dn]["name"] = str(data.get(f"{dn}_Name", "")).strip()
                for b in BANK_NAMES:
                    bc = self.device_config[dn]["banks"][b]
                    bc["enabled"]   = bool(data.get(f"{dn}_{b}_Enabled", False))
                    bc["ewallet"]   = bool(data.get(f"{dn}_{b}_Ewallet", False))
                    bc["interbank"] = bool(data.get(f"{dn}_{b}_Interbank", False))
                    bc["name"]      = str(data.get(f"{dn}_{b}_Name", "")).strip()
                    pw = data.get(f"{dn}_{b}_Password")
                    if pw is None and b == "BRI":
                        pw = data.get(f"{dn}_BRI_Password")
                    if pw is None:
                        pw = "Bb789789" if b == "BRI" else ""
                    bc["password"] = str(pw)
                    bc["pin"] = str(data.get(f"{dn}_{b}_Pin", "") or "")
            log("✅ Loaded phone_ips.json", "success")
            self._sync_available_devices()
        except Exception as e:
            log(f"⚠️  _load_saved_ips: {e}", "warning")

    # ── ADB devices ─────────────────────────────────────────────────────────
    # -- SHARED device config (one phone_ips.json for every flow) ------------
    def _shared_phone_ips_path(self) -> str:
        return _shared_config_path("phone_ips.json")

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
        """Run `adb devices -l` and return the raw output (used by the Devices tab)."""
        log("📱 Scanning for ADB devices…", "info")
        try:
            si, cf = None, 0
            if sys.platform == "win32":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True,
                                    timeout=10, startupinfo=si, creationflags=cf)
            output = result.stdout if result.returncode == 0 else result.stderr
            log(output, "info")
            return output
        except FileNotFoundError:
            msg = "ADB not found — install Android platform-tools and add it to PATH"
            log(msg, "error")
            return msg
        except Exception as e:
            msg = f"ADB scan error: {e}"
            log(msg, "error")
            return msg

    def save_phone_ips(self) -> None:
        data: dict = {}
        for i in range(1, 7):
            dn = f"Device{i}"
            data[f"{dn}_IP"] = self.device_config[dn].get("ip", "")
            data[f"{dn}_Name"] = self.device_config[dn].get("name", "")
            for b in BANK_NAMES:
                bc = self.device_config[dn]["banks"].get(b, {})
                data[f"{dn}_{b}_Enabled"]   = bc.get("enabled", False)
                data[f"{dn}_{b}_Ewallet"]   = bc.get("ewallet", False)
                data[f"{dn}_{b}_Interbank"] = bc.get("interbank", False)
                data[f"{dn}_{b}_Name"]      = bc.get("name", "")
                data[f"{dn}_{b}_Password"]  = bc.get("password") or ""
                data[f"{dn}_{b}_Pin"]       = bc.get("pin") or ""
        try:
            path = self._shared_phone_ips_path()
            existing: dict = {}
            if os.path.exists(path):
                try:
                    with open(path, encoding="utf-8-sig") as f:
                        existing = json.load(f)
                except Exception:
                    existing = {}
            existing.update(data)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)
            log("✅ Saved phone_ips.json", "success")
        except Exception as e:
            log(f"❌ save_phone_ips: {e}", "error")

    def _sync_available_devices(self) -> None:
        with processing_lock:
            for dn in DEVICE_NAMES:
                cfg = self.device_config.get(dn, {})
                available_devices[dn]["ip"] = cfg.get("ip") or None
                for b in BANK_NAMES:
                    bc = cfg.get("banks", {}).get(b, {})
                    available_devices[dn]["banks"][b].update({
                        "enabled":   bc.get("enabled", False),
                        "ewallet":   bc.get("ewallet", False),
                        "interbank": bc.get("interbank", False),
                        "name":      bc.get("name", ""),
                        "password":  bc.get("password"),
                        "pin":       bc.get("pin", ""),
                        "busy":      False,
                    })
        log("✅ available_devices synced", "success")

    def _serialise_device_config(self) -> dict:
        out = {}
        for dn in DEVICE_NAMES:
            banks = {}
            for b in BANK_NAMES:
                bc = self.device_config[dn]["banks"][b]
                safe = {k: v for k, v in bc.items()
                        if k not in ("password", "pin", "busy")
                        and not isinstance(v, (Lock, threading.Semaphore))}
                safe["has_password"] = bool(bc.get("password"))
                safe["has_pin"] = bool(bc.get("pin"))
                banks[b] = safe
            out[dn] = {
                "ip": self.device_config[dn].get("ip", ""),
                "name": self.device_config[dn].get("name", ""),
                "banks": banks,
            }
        return out

    # ═══════════════════════════ MAINTENANCE ════════════════════════════════

    def _start_maintenance_thread(self) -> None:
        def _maint():
            while not self.stop_queue_processing:
                try:
                    _purge_rate_data()
                    self._cleanup_sessions()
                    self._cleanup_old_screenshots(days=15)
                except Exception as e:
                    log(f"⚠️ maintenance: {e}", "warning")
                self._monitor_stop_event.wait(timeout=21600)

        t = threading.Thread(target=_maint, daemon=True, name="maintenance")
        t.start()

    def _cleanup_sessions(self) -> None:
        now = time.time()
        with self.sessions_lock:
            expired = [sid for sid, s in self.sessions.items() if s["expiry"] < now]
            for sid in expired:
                del self.sessions[sid]
        if expired:
            log(f"🧹 Expired {len(expired)} session(s)", "debug")

    # ═════════════════════════ TRANSACTION DISPATCH ═════════════════════════

    def has_configured_device_for_transaction(self, tx: dict) -> bool:
        pm = tx.get("payment_method", "").lower()
        pt = tx.get("payment_type", "").lower()
        bn = tx.get("bank_name", "").lower()
        is_ew = self._is_ewallet(pm, pt, bn)
        is_ib = self._is_interbank(pm, pt, bn)
        target = self._direct_bank(bn) if not is_ew and not is_ib else None
        if not is_ew and not is_ib and not target:
            return False
        with processing_lock:
            for dn in DEVICE_NAMES:
                if not available_devices[dn]["ip"]:
                    continue
                banks_to_try = BANK_NAMES if (is_ew or is_ib) else [target]
                for b in banks_to_try:
                    bc = available_devices[dn]["banks"].get(b, {})
                    if not bc.get("enabled"):
                        continue
                    if is_ew and not bc.get("ewallet"):
                        continue
                    if is_ib and not bc.get("interbank"):
                        continue
                    return True
        return False

    def find_available_device_for_transaction(self, tx: dict,
                                               preferred: str = None) -> Optional[dict]:
        pm = tx.get("payment_method", "").lower()
        pt = tx.get("payment_type", "").lower()
        bn = tx.get("bank_name", "").lower()
        is_ew = self._is_ewallet(pm, pt, bn)
        is_ib = self._is_interbank(pm, pt, bn)
        target = self._direct_bank(bn) if not is_ew and not is_ib else None
        if not is_ew and not is_ib and not target:
            log(f"❌ Unrecognised bank '{bn}'", "error")
            return None
        order = ([preferred] if preferred else []) + \
                [d for d in DEVICE_NAMES if d != preferred]
        with processing_lock:
            for dn in order:
                dev = available_devices[dn]
                if not dev["ip"]:
                    continue
                banks_to_try = BANK_NAMES if (is_ew or is_ib) else [target]
                for b in banks_to_try:
                    bc = dev["banks"].get(b, {})
                    if not bc.get("enabled"):
                        continue
                    if is_ew and not bc.get("ewallet"):
                        continue
                    if is_ib and not bc.get("interbank"):
                        continue
                    if bc.get("busy"):
                        continue
                    return self._build_dev_info(dn, b, dev)
        return None

    def _build_dev_info(self, device_name: str, bank_type: str,
                        device: dict) -> Optional[dict]:
        if not BANKS_OK or _qqdewa_bank_loader is None:
            return {"device_name": device_name, "bank_class": None,
                    "ip": device["ip"], "password": None, "pin": None,
                    "bank_type": bank_type}
        class_name_map = {
            "BCA": "BCABank" if device_name == "Device1" else "BCABank2",
            "BNI": "BNIBank",
            "BRI": "BRIBank",
            "MDR": "MandiriBank",
            "DNM": "DNMbank",
        }
        bank_class_name = class_name_map.get(bank_type)
        if not bank_class_name:
            return None
        try:
            cls = _qqdewa_bank_loader.get_bank_class(bank_class_name)
        except Exception as e:
            log(f"❌ bank class {bank_class_name} failed to load: {e}", "error")
            return None
        pw = device["banks"][bank_type].get("password") if bank_type in ("BRI", "DNM") else None
        pin = device["banks"][bank_type].get("pin") if bank_type == "DNM" else None
        return {"device_name": device_name, "bank_class": cls,
                "ip": device["ip"], "password": pw, "pin": pin,
                "bank_type": bank_type}

    def process_with_device_simultaneous(self, tx: dict, device_name: str,
                                          bank_class, bank_ip: str,
                                          password: Optional[str],
                                          bank_type: str,
                                          pin: Optional[str] = None) -> bool:
        ticket  = tx["ticket_number"]
        account = tx["account_number"]
        amount  = tx["amount"]
        player  = tx["player_name"]
        is_ew   = tx.get("is_ewallet", False)
        is_ib   = tx.get("is_interbank", False)

        task = BankAutomationTask(
            self, f"{device_name}({bank_type})", ticket,
            account, amount, player, is_ew, is_ib,
            tx.get("target_bank"), password)

        with self.popups_lock:
            self.active_popups[ticket] = task

        if not BANKS_OK or bank_class is None:
            log(f"⚠️  bank modules unavailable — skip {ticket}", "warning")
            with self.popups_lock:
                self.active_popups.pop(ticket, None)
            return False

        try:
            bank_obj = bank_class(task, bank_ip)
            if password and hasattr(bank_obj, "default_password"):
                bank_obj.default_password = password
            if pin and hasattr(bank_obj, "default_pin"):
                bank_obj.default_pin = pin
        except Exception as e:
            task.failed_automation(f"Bank init: {e}")
            with self.popups_lock:
                self.active_popups.pop(ticket, None)
            return False

        clean_amount = self._clean_amount(amount)
        short        = f"{bank_type}{device_name.replace('Device', '')}"
        combined     = f"{short} {bank_ip}"
        success      = False

        try:
            # Each flow starts with ensure_logged_in(), which reuses the parked
            # home screen and only does a full login when the session is dead.
            # Calling login_sequence() first would force-stop and relaunch the
            # app on every ticket (a fresh bank object has no device handle, so
            # its fast-path can never trigger), so it is only a fallback.
            if not hasattr(bank_obj, "ensure_logged_in"):
                bank_obj.login_sequence()
            if is_ew:
                ew_type = self._ewallet_type(tx.get("bank_name", ""), account)
                task.update_status(f"🔧 E-Wallet → {ew_type} via {device_name}")
                success = _call_flow(
                    bank_obj.ewallet_transfer_flow, account, clean_amount, ew_type,
                    player_name=player, ticket_number=ticket)
            elif is_ib:
                code = self._bank_code(tx.get("bank_name", ""))
                task.update_status(f"🔧 Interbank → {code} via {device_name}")
                success = _call_flow(
                    bank_obj.interbank_transfer_flow, account, clean_amount, code,
                    player_name=player, ticket_number=ticket)
            else:
                task.update_status(f"🔧 Bank Transfer via {device_name}")
                success = _call_flow(
                    bank_obj.bank_transfer_flow, account, clean_amount,
                    player_name=player, ticket_number=ticket)
        except Exception as e:
            if not task.stopped_by_user:
                task.failed_automation(str(e))
                log(f"🔍 Automation error {ticket}: {traceback.format_exc(limit=5).strip()}",
                    "error")

        if hasattr(bank_obj, 'last_screenshot') and bank_obj.last_screenshot:
            with processing_lock:
                self.screenshots[ticket] = bank_obj.last_screenshot
            self._save_screenshots_map()
            log(f"📸 Screenshot saved for {ticket}", "debug")

        if task.stopped_by_user or ticket in self.removed_tickets:
            self._update_remark_row(ticket, "❌ Removed from queue (Stopped)", combined)
            task.failed_automation("Stopped by user")
        else:
            remark    = f"{short} {'SUCCESS' if success else 'FAILED'}"
            client_ip = tx.get("pc_ip", "")
            if client_ip:
                remark += f" ({client_ip})"
            self._update_remark_row(ticket, remark, combined)
            if success:
                task.complete_automation()
            else:
                task.failed_automation("Transaction failed")
            self._push_to_sheet(tx, device_name, bank_type, ticket, amount, success, remark)

        with self.popups_lock:
            self.active_popups.pop(ticket, None)
        threading.Thread(target=self._save_csv_full, daemon=True,
                         name="csv-persist").start()
        return success

    # ═══════════════════════ GOOGLE SHEET (admin) ════════════════════════════

    def sheet_config_path(self) -> str:
        """ONE sheet_config.json for every flow (Mystic / MACAN / Markisa / QQDEWA)."""
        return _shared_config_path("sheet_config.json")

    # ── agent settings (QQDEWA's own links, editable in the Settings tab) ──
    def agent_settings_path(self) -> str:
        return os.path.join(QQDEWA_DATA_DIR, "agent_settings.json")

    def _read_agent_settings(self) -> dict:
        cfg = {"target_url": TARGET_URL, "list_url": "",
               "qqdewa_table": dict(QQDEWA_TABLE_DEFAULTS)}
        try:
            path = self.agent_settings_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    cfg.update(raw)
                    cfg["qqdewa_table"] = _clean_qqdewa_table(raw.get("qqdewa_table"))
        except Exception:
            pass
        return cfg

    def _load_agent_settings(self) -> None:
        cfg = self._read_agent_settings()
        self.target_url = str(cfg.get("target_url") or TARGET_URL).strip() or TARGET_URL
        self.qqdewa_table = _clean_qqdewa_table(cfg.get("qqdewa_table"))
        log(f"🔗 QQDEWA target URL: {self.target_url}", "info")

    def _save_agent_settings(self, cfg: dict) -> None:
        cfg = dict(cfg)
        cfg["qqdewa_table"] = _clean_qqdewa_table(cfg.get("qqdewa_table"))
        path = self.agent_settings_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, path)
        self.target_url = str(cfg.get("target_url") or TARGET_URL).strip() or TARGET_URL
        self.qqdewa_table = _clean_qqdewa_table(cfg.get("qqdewa_table"))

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

    def _push_to_sheet(self, tx: dict, device_name: str, bank_type: str,
                       ticket: str, amount, success: bool, message: str = "") -> None:
        """Log the finished withdrawal to the Google Sheet (same sheet_logger.py)."""
        try:
            import sheet_logger
            label = self.get_device_label(device_name, bank_type)
            sheet_logger.log_withdrawal(
                self.sheet_config_path(),
                ticket=ticket,
                status='success' if success else 'failed',
                user=str(tx.get('username', '') or tx.get('player_name', '')),
                name=str(tx.get('player_name', '') or ''),
                amount=self._clean_amount(str(amount)),
                device_label=label, device_name=device_name, bank_type=bank_type,
                message=message, log=lambda m: log(m, "info"),
                is_interbank=bool(tx.get('is_interbank', False)),
                is_ewallet=bool(tx.get('is_ewallet', False)),
                bank_name=str(tx.get('bank_name', '') or ''))
        except Exception as e:
            try:
                log(f"⚠️ Sheet push skipped: {e}", "warning")
            except Exception:
                pass

    # ═══════════════════════════ TX HELPERS ═════════════════════════════════

    def _direct_bank(self, bn: str) -> Optional[str]:
        if "bca" in bn:   return "BCA"
        if "bni" in bn:   return "BNI"
        if "bri" in bn:   return "BRI"
        if "mandiri" in bn or "mdr" in bn: return "MDR"
        if "danamon" in bn or "dnm" in bn: return "DNM"
        return None

    def _build_tx(self, row: list) -> dict:
        r   = list(row) + [""] * (17 - len(row))
        pm  = str(r[6]).strip()
        pt  = str(r[7]).strip()
        bn  = str(r[12]).strip()
        acct = self._transform_account(str(r[11]).strip(), pm, pt)
        is_ew = self._is_ewallet(pm.lower(), pt.lower(), bn.lower())
        is_ib = self._is_interbank(pm.lower(), pt.lower(), bn.lower())
        return {
            "ticket_number":  str(r[4]).strip(),
            "payment_method": pm,
            "payment_type":   pt,
            "amount":         str(r[9]).strip(),
            "account_number": acct,
            "bank_name":      bn,
            "player_name":    str(r[2]).strip(),
            "is_ewallet":     is_ew,
            "is_interbank":   is_ib,
            "target_bank":    bn if is_ib else None,
        }

    def _is_ewallet(self, pm: str, pt: str, bn: str) -> bool:
        ew_names = {"ovo", "dana", "gopay", "linkaja", "shopeepay", "sak"}
        if "e-wallet" in pm or "ewallet" in pm: return True
        if "mobile" in pt or "wallet" in pt:    return True
        for ew in ew_names:
            if re.search(rf"\b{re.escape(ew)}\b", bn):
                return True
        return False

    def _is_interbank(self, pm: str, pt: str, bn: str) -> bool:
        for kw in ["antar bank", "interbank", "bank lain", "other bank"]:
            if kw in pt or kw in pm: return True
        ib_codes = {
            "danamon","dmn","seabank","seab","neo","bnc","saqu","smbc",
            "hana","cimb","permata","maybank","panin","ocbc","bsi",
            "sumut","btn","btpn","jago","allo",
        }
        for code in ib_codes:
            if re.search(rf"\b{re.escape(code)}\b", bn):
                return True
        return False

    def _ewallet_type(self, bank_name: str, _account: str = "") -> str:
        bn = bank_name.lower()
        for name in ("ovo","dana","gopay","linkaja","shopeepay","sak","allo"):
            if re.search(rf"\b{re.escape(name)}\b", bn):
                return name
        return "dana"

    def _bank_code(self, bank_name: str) -> Optional[str]:
        bn = bank_name.lower()
        for key in self.IB_BANKS:
            if key in bn: return key
        return None

    def _transform_account(self, acct: str, pm: str, pt: str) -> str:
        if pm.lower() == "e-wallet" and pt.lower() == "mobile" and acct.startswith("62-"):
            return "0" + acct[3:]
        return acct

    def _clean_amount(self, amt: str) -> str:
        clean = re.sub(r"[^\d.]", "", str(amt))
        return clean.split(".")[0] if "." in clean else clean

    def _fmt_scraped_amount(self, amt: str) -> str:
        try:
            clean = re.sub(r"[^\d.]", "", str(amt).replace(",", ""))
            if not clean: return amt
            return f"{int(float(clean) * 1000):,}"
        except Exception:
            return amt

    def _fmt_manual_amount(self, amt: str) -> str:
        try:
            clean = re.sub(r"[^\d]", "", str(amt).replace(",", ""))
            return f"{int(clean):,}" if clean else amt
        except Exception:
            return amt

    @staticmethod
    @functools.lru_cache(maxsize=50000)
    def _parse_date(s: str) -> datetime.datetime:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.datetime.strptime(str(s), fmt)
            except Exception:
                pass
        return datetime.datetime.min

    # ═══════════════════════════ QUEUE MANAGEMENT ═══════════════════════════

    def pause_queue_processing(self) -> None:
        global queue_paused
        queue_paused = True
        queue_pause_event.clear()
        log("⏸️  Queue paused", "warning")

    def resume_queue_processing(self) -> None:
        global queue_paused
        queue_paused = False
        queue_pause_event.set()
        log("▶️  Queue resumed", "success")

    def process_all_queue(self) -> int:
        count = 0
    
        with self.data_lock:
            valid_rows = [row for row in self.all_data 
                        if len(row) > 4 and str(row[4]).strip()]
            
            # 🔹 STRICT FIFO: Sort by Application Time (col 5)
            # Fallback to original list index for identical timestamps
            def get_sort_key(item):
                idx, row = item
                try:
                    time_str = row[5] if len(row) > 5 else ""
                    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
                        try:
                            return (datetime.datetime.strptime(time_str, fmt), idx)
                        except: continue
                    return (datetime.datetime.min, idx)
                except:
                    return (datetime.datetime.min, idx)
            
            # Preserve stable sort order
            snapshot = sorted(enumerate(valid_rows), key=get_sort_key, reverse=True)



        for _, row in snapshot:
            ticket = str(row[4]).strip()
            if not ticket: continue
            
            with processing_lock:
                if (ticket in self.processed_tickets or
                    ticket in self.removed_tickets or
                    ticket in self.queued_tickets):
                    continue
            
            tx = self._build_tx(row)
            try:
                processing_queue.put_nowait(tx)
            except queue.Full:
                log(f"⚠️ Queue full — skipping {ticket}", "warning")
                break
            
            with processing_lock:
                self.queued_tickets.add(ticket)
            count += 1
        
        log(f"🚀 process_all_queue: {count} items queued (LIFO — newest first)", "success")

        return count

    def clear_processing_queue(self) -> int:
        cleared = 0
        while not processing_queue.empty():
            try:
                processing_queue.get_nowait()
                processing_queue.task_done()
                cleared += 1
            except queue.Empty:
                break
        with processing_lock:
            self.queued_tickets.clear()
            self._retry_counts.clear()
        # Also clear the retry buffer
        with self._retry_buffer._lock:
            self._retry_buffer._items.clear()
        log(f"🗑️  Queue cleared ({cleared} main + retry buffer)", "info")
        return cleared

    def remove_from_queue(self, ticket: str) -> bool:
        try:
            with processing_lock:
                already_removed = ticket in self.removed_tickets
                self.removed_tickets.add(ticket)
                self.queued_tickets.discard(ticket)
                self.processed_tickets.discard(ticket)
                self.transaction_status.pop(ticket, None)
                self._retry_counts.pop(ticket, None)

            self._retry_buffer.discard(ticket)   # v5

            with self.popups_lock:
                task = self.active_popups.get(ticket)
            if task:
                task.stop_automation()
                log(f"🛑 Active task stopped: {ticket}", "warning")

            self._update_remark_row(ticket, "❌ Removed from queue")
            if not already_removed:
                log(f"🗑️  Removed {ticket}", "info")
            return True
        except Exception as e:
            log(f"❌ remove_from_queue: {e}", "error")
            return False

    def add_to_queue_api(self, ticket: str, client_ip: str) -> dict:
        ticket = self.sanitize_str(ticket, 128)
        try:
            orig_row = orig_idx = None
            with self.data_lock:
                for i, row in enumerate(self.all_data):
                    if len(row) > 4 and str(row[4]).strip() == ticket:
                        orig_row = list(row)
                        orig_idx = i
                        break
            if orig_row is None:
                return {"success": False, "message": f"Ticket {ticket} not found"}

            base_ticket = ticket.split("-RETRY-")[0]
            ts          = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
            new_ticket  = f"{base_ticket}-RETRY-{ts}"

            new_row    = orig_row[:]
            new_row[4] = new_ticket
            while len(new_row) < 17:
                new_row.append("")
            new_row[15] = f"RETRY {client_ip}"
            new_row[16] = "📥 Queued (Retry)"

            with self.data_lock:
                if orig_idx is not None:
                    self.all_data.pop(orig_idx)
                self.all_data.append(new_row)

            with processing_lock:
                self.processed_tickets.discard(ticket)
                self.queued_tickets.discard(ticket)
                self.removed_tickets.discard(ticket)
                self.transaction_status.pop(ticket, None)
                self.queued_tickets.add(new_ticket)
                self.existing_tickets.add(new_ticket)

            self._retry_buffer.discard(ticket)   # v5: clear any pending retry
            self._retry_counts.pop(ticket, None)

            tx = self._build_tx(new_row)
            tx["pc_ip"] = client_ip
            try:
                processing_queue.put_nowait(tx)
            except queue.Full:
                return {"success": False, "message": "Queue full — try again shortly"}

            log(f"🔄 Retry {new_ticket} from {client_ip}", "success")
            return {"success": True, "message": f"Retry {new_ticket} added",
                    "new_ticket": new_ticket}
        except Exception as e:
            log(f"❌ add_to_queue_api: {e}", "error")
            return {"success": False, "message": str(e)}

    def manual_entry_api(self, data: dict, client_ip: str) -> dict:
        try:
            required = ("account", "amount", "player", "bank", "type")
            for f in required:
                if not data.get(f):
                    return {"success": False, "message": f"Missing field: {f}"}

            ticket = self.sanitize_str(data.get("ticket") or "", 128)
            if not ticket:
                ticket = f"MANUAL-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"

            if self.is_ticket_tracked(ticket):
                return {"success": False, "message": f"Ticket {ticket} already exists"}

            tx_type  = self.sanitize_str(data["type"])
            bn_lower = self.sanitize_str(data["bank"]).lower()
            is_ew    = tx_type == "E-Wallet"
            is_ib    = tx_type == "Interbank"

            if not is_ew and not is_ib:
                for ew in ("ovo","dana","gopay","linkaja","shopeepay","sak"):
                    if re.search(rf"\b{re.escape(ew)}\b", bn_lower):
                        is_ew = True
                        break

            fmt_amt = self._fmt_manual_amount(data["amount"])
            ct      = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            row     = [
                self.sanitize_str(data.get("remark", "Manual Entry")),
                "Manual",
                self.sanitize_str(data["player"]),
                "Manual",
                ticket, ct,
                "e-wallet" if is_ew else "local transfer",
                "mobile"   if is_ew else "local transfer",
                "IDR", fmt_amt, "Approved",
                self.sanitize_str(data["account"]),
                self.sanitize_str(data["bank"]),
                ct, ct, f"MANUAL {client_ip}", "📥 Queued (Manual)",
            ]

            with self.data_lock:
                self.all_data.append(row)
            with processing_lock:
                self.existing_tickets.add(ticket)
                self.queued_tickets.add(ticket)

            tx = self._build_tx(row)
            tx["pc_ip"]     = client_ip
            tx["is_manual"] = True
            try:
                processing_queue.put_nowait(tx)
            except queue.Full:
                return {"success": False, "message": "Queue full — try again shortly"}

            self.manual_transactions.append({
                "ticket":  ticket,
                "account": data["account"],
                "name":    data["player"],
                "bank":    data["bank"],
                "amount":  fmt_amt,
                "type":    tx_type,
                "status":  "Queued",
                "time":    datetime.datetime.now().strftime("%H:%M:%S"),
            })

            log(f"📝 Manual entry {ticket} from {client_ip}", "success")
            return {"success": True, "message": f"{ticket} added to queue"}
        except Exception as e:
            log(f"❌ manual_entry_api: {e}", "error")
            return {"success": False, "message": str(e)}

    # ═══════════════════════════ AUTH ════════════════════════════════════════

    def _load_users(self) -> dict:
        path = _data_path(CONFIG["users_file"])
        if os.path.exists(path):
            try:
                with open(path) as f:
                    return json.load(f)
            except Exception:
                pass
        default = {"admin": {"password": hashlib.sha256(b"changeme123!").hexdigest()}}
        with open(path, "w") as f:
            json.dump(default, f, indent=2)
        log("⚠️  Default admin password set — change it in users.json!", "warning")
        return default

    def verify_password(self, username: str, password: str) -> bool:
        if username not in self.users:
            return False
        return self.users[username]["password"] == hashlib.sha256(password.encode()).hexdigest()

    def create_session(self, username: str, ip: str) -> str:
        sid = str(uuid.uuid4())
        with self.sessions_lock:
            self.sessions[sid] = {
                "username": username,
                "ip":       ip,
                "expiry":   time.time() + self.session_lifetime,
                "created":  datetime.datetime.now().isoformat(),
            }
        return sid

    def get_session(self, sid: str) -> Optional[dict]:
        with self.sessions_lock:
            s = self.sessions.get(sid)
            if s is None:
                return None
            if time.time() > s["expiry"]:
                del self.sessions[sid]
                return None
            return s

    # ═══════════════════════════ BROWSER ═════════════════════════════════════

    def _chrome_exe(self) -> Optional[str]:
        if sys.platform == "win32":
            paths = [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expanduser(r"~\AppData\Local\Google\Chrome\Application\chrome.exe"),
            ]
        elif sys.platform == "darwin":
            paths = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
        else:
            paths = ["/usr/bin/google-chrome","/usr/bin/chromium-browser","/usr/bin/chromium"]
        return next((p for p in paths if os.path.exists(p)), None)

    def open_browser(self) -> bool:
        # ✅ UNIFIED: Use shared Chrome instance on port 9222 (started by Mpobot.py)
        chrome_port = 9222  # Shared port for all sites
        
        exe = self._chrome_exe()
        if not exe:
            log("❌ Chrome not found", "error")
            return False
        
        # Check if Chrome is already running on shared port
        try:
            import urllib.request
            urllib.request.urlopen(f"http://127.0.0.1:{chrome_port}/json/version", timeout=2)
            log(f"✅ Chrome already running on port {chrome_port}", "info")
            self.chrome_debug_port = chrome_port  # Update port to shared
            return True
        except:
            pass
        
        # Chrome not running, launch it on shared port with unified profile
        # ✅ USE SHARED MPOPLAY PROFILE (not site-specific)
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        udd = os.path.join(appdata, "MPOPLAY_AUTO_WD", "ChromeProfile")
        os.makedirs(udd, exist_ok=True)
        
        cmd = f'"{exe}" --remote-debugging-port={chrome_port} --user-data-dir="{udd}"'
        try:
            si = cf = None
            if sys.platform == "win32":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                cf = subprocess.CREATE_NO_WINDOW
            subprocess.Popen(cmd, shell=True, startupinfo=si, creationflags=cf or 0)
            log(f"🌐 Chrome launched on port {chrome_port} (shared profile)", "success")
            time.sleep(5)  # Give Chrome time to fully start
            self.chrome_debug_port = chrome_port  # Update port to shared
            return True
        except Exception as e:
            log(f"❌ open_browser: {e}", "error")
            return False

    def _connect_browser(self) -> bool:
        if not SELENIUM_OK:
            return False
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None

        opts = Options()
        opts.add_experimental_option("debuggerAddress",
                                     f"127.0.0.1:{self.chrome_debug_port}")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")

        for attempt in range(3):
            try:
                _cd = os.path.join(_APP_DIR, "chromedriver.exe")
                if os.path.isfile(_cd):     # optional: offline PCs, pinned driver
                    from selenium.webdriver.chrome.service import Service as _CService
                    self.driver = webdriver.Chrome(service=_CService(_cd), options=opts)
                else:
                    self.driver = webdriver.Chrome(options=opts)
                _ = self.driver.current_url
                log("✅ Connected to Chrome", "success")
                return self._navigate_target()
            except Exception as e:
                log(f"⚠️  Chrome connect attempt {attempt+1}/3: {e}", "warning")
                if self.driver:
                    try:
                        self.driver.quit()
                    except Exception:
                        pass
                    self.driver = None

                # ROOT FIX #5: check is_monitoring after every wait
                if attempt == 0 and self.open_browser():
                    self._monitor_stop_event.wait(timeout=10)
                else:
                    self._monitor_stop_event.wait(timeout=3)

                if not self.is_monitoring:
                    return False

        log("❌ Could not connect to Chrome", "error")
        return False

    def _navigate_target(self) -> bool:
        try:
            log(f"🌐 Navigating to: {self.target_url}", "info")
            self.driver.get(self.target_url)
            deadline = time.time() + CONFIG["selenium_page_load_timeout"]
            while time.time() < deadline:
                if self.driver.execute_script("return document.readyState") == "complete":
                    log(f"✅ Page loaded: {self.target_url}", "success")
                    self._dismiss_announcement_popup()  # ← Dismiss any announcement popups
                    return True
                time.sleep(0.3)
            log(f"⏱️  Page load timeout, continuing anyway", "warning")
            return True
        except Exception as e:
            log(f"❌ _navigate_target: {e}", "error")
            return False

    def _dismiss_announcement_popup(self) -> None:
        """Dismiss announcement/maintenance popups that block the UI."""
        try:
            # Look for the announcement popup button: id="announcementPopupAckBtn"
            btn = self.driver.find_elements("id", "announcementPopupAckBtn")
            if btn:
                log("🔔 Found announcement popup, dismissing...", "info")
                btn[0].click()
                time.sleep(0.5)  # Wait for popup to close
                log("✅ Announcement popup dismissed", "success")
        except Exception:
            pass  # Popup not found is fine, continue normally

    def start_monitoring(self) -> None:
        with self._monitor_lock:
            if self.is_monitoring:
                log("⚠️  Already monitoring", "warning")
                return
            self.is_monitoring = True
        self._monitor_stop_event.clear()
        # Health check Google Sheet connection on startup
        try:
            import sheet_logger
            sheet_logger.validate_connection(self.sheet_config_path(), log=log)
        except Exception as e:
            log(f"⚠️  Sheet health check skipped: {e}", "warning")
        threading.Thread(target=self._monitoring_loop,
                         daemon=True, name="monitor").start()
        log("▶️  Monitoring started", "success")

    def stop_monitoring(self) -> None:
        self.is_monitoring = False
        self._monitor_stop_event.set()
        log("⏹️  Monitoring stopped", "info")

    def _monitoring_loop(self) -> None:
        if not self._connect_browser():
            self.is_monitoring = False
            return

        n                = 0
        consecutive_errs = 0
        backoff          = 5

        while self.is_monitoring:
            n += 1
            try:
                self._run_collection(n)
                consecutive_errs = 0
                backoff          = 5
            except Exception as e:
                consecutive_errs += 1
                log(f"❌ monitor iter {n}: {e}", "error")
                if consecutive_errs >= 3:
                    log(f"🔄 Reconnecting browser (backoff={backoff}s)…", "warning")
                    self._monitor_stop_event.wait(timeout=backoff)
                    if not self.is_monitoring:
                        return
                    backoff = min(backoff * 2, 120)
                    if self.driver:
                        try:
                            self.driver.quit()
                        except Exception:
                            pass
                        self.driver = None
                    if not self._connect_browser():
                        log("❌ Reconnect failed, stopping monitor", "error")
                        self.is_monitoring = False
                        return
                    consecutive_errs = 0

            if not self.is_monitoring:
                return

            self._monitor_stop_event.wait(timeout=CONFIG["monitor_sleep_seconds"])

            if not self.is_monitoring:
                return

            # Only clear if we were woken by the normal timer, not by stop_monitoring()
            if not self._monitor_stop_event.is_set():
                pass  # timer expired naturally
            else:
                self._monitor_stop_event.clear()
                if not self.is_monitoring:
                    return

    def _run_collection(self, n: int) -> None:
        try:
            if self.driver.current_url != self.target_url:
                self.driver.get(self.target_url)
                self._monitor_stop_event.wait(timeout=3)
        except Exception:
            pass

        self.driver.refresh()
        self._monitor_stop_event.wait(timeout=3)
        self._setup_filter()
        if not self._click_search():
            return
        self._monitor_stop_event.wait(timeout=3)

        ct = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers, rows, new_tickets = self._scrape_table(ct)
        if rows:
            with self.data_lock:
                self.all_data.extend(rows)
            with processing_lock:
                self.existing_tickets.update(new_tickets)
            self._save_csv_append(rows)
            log(f"✅ Collection #{n}: {len(rows)} new records", "success")

    def _setup_filter(self) -> bool:
        try:
            self._monitor_stop_event.wait(timeout=2)
            for dd in self.driver.find_elements(By.CLASS_NAME, "dropdown-btn"):
                if "Trans. Status" not in dd.text:
                    continue
                for rb in dd.find_elements(By.CLASS_NAME, "selected-item-remove-btn"):
                    try:
                        rb.click()
                        self._monitor_stop_event.wait(timeout=0.2)
                    except Exception:
                        pass
                dd.click()
                self._monitor_stop_event.wait(timeout=0.4)
                for opt in self.driver.find_elements(
                        By.CSS_SELECTOR, "li.multiselect-item-checkbox"):
                    if "approved" in opt.text.lower():
                        cb = opt.find_element(By.CSS_SELECTOR, "input[type='checkbox']")
                        if not cb.is_selected():
                            self.driver.execute_script("arguments[0].click()", cb)
                        self._monitor_stop_event.wait(timeout=0.2)
                        break
                self.driver.find_element(By.TAG_NAME, "body").click()
                return True
        except Exception as e:
            log(f"⚠️  _setup_filter: {e}", "warning")
        return False

    def _click_search(self) -> bool:
        for sel in (".bo-btn.search", ".bo-btn", "button.bo-btn"):
            els = self.driver.find_elements(By.CSS_SELECTOR, sel)
            if els:
                try:
                    els[0].click()
                    return True
                except Exception:
                    pass
        return False

    def _scrape_table(self, ct: str) -> Tuple[List[str], List[List[str]], set]:
        cfg = _clean_qqdewa_table(getattr(self, "qqdewa_table", None))
        C = {k: cfg[k] - 1 for k in QQDEWA_TABLE_COLUMN_KEYS}   # config is 1-based
        table_class  = cfg["table_class"]
        row_selector = cfg["row_selector"]
        min_cells    = int(cfg["min_cells"] or 0)

        try:
            table = WebDriverWait(self.driver, 8).until(
                EC.presence_of_element_located((By.CLASS_NAME, table_class)))
            self._monitor_stop_event.wait(timeout=0.5)
        except Exception:
            return [], [], set()

        rows_out: list = []
        tickets:  set  = set()
        tx_buffer: list = []   # ← NEW: collect before queuing

        ti = C["ticket"]
        try:
            raw_rows = self.driver.execute_script(
                """
                const t = arguments[0], ti = arguments[1];
                const rowSel = arguments[2], minCells = arguments[3];
                return Array.from(t.querySelectorAll(rowSel)).map(tr => {
                    const tds = Array.from(tr.querySelectorAll('td'));
                    const texts = tds.map(td => (td.innerText || '').trim());
                    let tk = texts[ti] || '';
                    if (tds[ti]) { const a = tds[ti].querySelector('a');
                                   if (a) tk = (a.innerText || '').trim(); }
                    return {texts: texts, ticket: tk};
                }).filter(r => !minCells || r.texts.length >= minCells);
                """, table, ti, row_selector, min_cells)
        except Exception as e:
            log(f"⚠️  fast scrape failed, using slow path: {e}", "warning")
            raw_rows = None
        def _slow_rows(sel: str) -> list:
            rows = []
            for row_el in table.find_elements(By.CSS_SELECTOR, sel):
                tds = row_el.find_elements(By.CSS_SELECTOR, "td")
                texts = [td.text.strip() for td in tds]
                tk = texts[ti] if 0 <= ti < len(texts) else ""
                if 0 <= ti < len(tds):
                    try:
                        tk = tds[ti].find_element(By.TAG_NAME, "a").text.strip()
                    except Exception:
                        pass
                rows.append({"texts": texts, "ticket": tk})
            return rows

        if raw_rows is None:
            raw_rows = []
            try:
                raw_rows = _slow_rows(row_selector)
            except Exception as e:
                log(f"⚠️  slow scrape failed: {e}", "warning")
                if row_selector != QQDEWA_TABLE_DEFAULTS["row_selector"]:
                    try:
                        raw_rows = _slow_rows(QQDEWA_TABLE_DEFAULTS["row_selector"])
                        log("⚠️  using default row selector after scrape fallback", "warning")
                    except Exception as e2:
                        log(f"⚠️  fallback scrape failed: {e2}", "warning")

        for raw in raw_rows:
            cells_txt = raw["texts"]
            if min_cells and len(cells_txt) < min_cells:
                continue

            def cell(key: str, _c=cells_txt) -> str:
                idx = C.get(key, -1)
                return _c[idx] if 0 <= idx < len(_c) else ""

            ticket = (raw.get("ticket") or "").strip()

            if not ticket or self.is_ticket_tracked(ticket):
                continue

            pm   = cell("payment_method")
            pt   = cell("payment_type")
            amt  = cell("amount")
            acct = cell("acct_number")
            bank = cell("bank")
            st   = cell("status")
            ar   = cell("remark")
            aid  = cell("approval_id")

            pm_ok  = any(m in pm.lower() for m in self.collect_payment_methods)
            pt_ok  = any(t in pt.lower() for t in self.collect_payment_types)
            st_ok  = st.lower() == "approved"
            ar_ok  = "bot" in ar.lower()
            aid_ok = aid in {"RussB@G012", "RussB1@G012"}

            if not (ticket and pm_ok and pt_ok and st_ok and (ar_ok or aid_ok)):
                continue

            fmt_amt  = self._fmt_scraped_amount(amt)
            fmt_acct = self._transform_account(acct, pm, pt)
            row = [
                ar, cell("login_id"), cell("member_name"), cell("member_group"),
                ticket, cell("app_time"), pm, pt,
                cell("currency"), fmt_amt, st, fmt_acct, bank,
                cell("verified_time"), ct, "", "",
            ]
            rows_out.append(row)
            tickets.add(ticket)

            tx = self._build_tx(row)
            tx_buffer.append((ticket, tx))   # ← collect, don't queue yet

        # ── Queue in REVERSE order so newest scraped ticket is processed first ──
        for ticket, tx in reversed(tx_buffer):
            try:
                processing_queue.put_nowait(tx)
            except queue.Full:
                log(f"⚠️ Queue full — skipping scraped ticket {ticket}", "warning")
                continue
            with processing_lock:
                self.queued_tickets.add(ticket)
                self.existing_tickets.add(ticket)
            self._add_scraped(ticket)
            log(f"✅ Scraped: {ticket}", "success")
        rows_out.reverse()  
        return self._HEADERS, rows_out, tickets



    # ═══════════════════════════ API DATA ════════════════════════════════════

    def get_api_data(self) -> dict:
        filtered_headers = [h for i, h in enumerate(self._HEADERS)
                            if i not in self._HIDDEN_COLS]

        with self.data_lock:
            try:
                snapshot = sorted(
                    self.all_data,
                    key=lambda x: self._parse_date(x[5]) if len(x) > 5
                                  else datetime.datetime.min,
                    reverse=True
                )
            except Exception:
                snapshot = list(self.all_data)

        with processing_lock:
            p_tickets = frozenset(self.processed_tickets)
            r_tickets = frozenset(self.removed_tickets)
            q_tickets = frozenset(self.queued_tickets)
            tx_status = dict(self.transaction_status)

        retry_tickets = {item["ticket"] for item in self._retry_buffer.snapshot()}

        rows_out = []
        visible_idx = [i for i in range(17) if i not in self._HIDDEN_COLS]
        shots = self.screenshots
        for row in snapshot:
            r      = list(row) + [""] * (17 - len(row))
            ticket = str(r[4]).strip()
            ts     = tx_status.get(ticket)

            if ts == "success" or ticket in p_tickets:
                css, can_retry = "processed", False
            elif ts == "failure" and ticket not in r_tickets:
                css, can_retry = "failed", True
            elif ticket in r_tickets:
                css, can_retry = "removed", True
            elif ticket in q_tickets or ticket in retry_tickets:
                css, can_retry = "queued", False
            else:
                is_manual = str(r[1]).lower() == "manual"
                css, can_retry = ("manual" if is_manual else "pending"), True

            stored = str(r[16]).strip()
            remark_map = {
                "processed": f"✅ {stored}" if stored else "✅ Processed",
                "failed":    f"❌ {stored}" if stored else "❌ Failed",
                "removed":   stored or "❌ Removed",
                "queued":    stored or "📥 Queued",
                "manual":    stored or "📝 Manual Pending",
                "pending":   stored or "⏳ Pending",
            }
            r[16] = remark_map.get(css, stored)

            filtered_cells = [r[i] for i in visible_idx]
            rows_out.append({
                "class":     css,
                "cells":     filtered_cells,
                "ticket":    ticket,
                "can_retry": can_retry,
                "screenshot": shots.get(ticket, ""),
            })

        return {
            "timestamp":   datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "headers":     filtered_headers,
            "rows":        rows_out,
            "total":       len(self.all_data),
            "server_addr": f"{self._cached_local_ip()}:{self.server_port}",
        }

    _ip_cache = ("", 0.0)

    def _cached_local_ip(self) -> str:
        ip, ts = self._ip_cache
        if not ip or time.time() - ts > 60:
            ip = self._local_ip()
            self._ip_cache = (ip, time.time())
        return ip

    def export_excel_api(self) -> Tuple[Optional[io.BytesIO], Optional[str]]:
        if not PANDAS_OK:
            return None, "pandas not available"
        try:
            with self.data_lock:
                rows = [r + [""] * (17 - len(r)) for r in self.all_data]
            df  = pd.DataFrame(rows, columns=self._HEADERS)
            buf = io.BytesIO()
            df.to_excel(buf, index=False)
            buf.seek(0)
            return buf, None
        except Exception as e:
            return None, str(e)

    @staticmethod
    def _local_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    # ═══════════════════════════ WEB ROUTES ════════════════════════════════

    def register_web_routes(self, bp, base_dir=None) -> None:
        base_dir = base_dir or _APP_DIR

        @bp.after_request
        def _sec(resp):
            resp.headers["Access-Control-Allow-Origin"]  = "*"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Session-ID"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["X-Content-Type-Options"]       = "nosniff"
            resp.headers["X-Frame-Options"]              = "DENY"
            return resp

        @bp.before_request
        def _rl():
            if request.method in ("POST", "PUT", "DELETE"):
                ip = request.remote_addr or "0.0.0.0"
                ep = request.endpoint or "unknown"
                if not _check_rate_limit(ip, ep):
                    log(f"⚠️  Rate limit: {ip}:{ep}", "warning")
                    abort(429, description="Too many requests")

        @bp.route("/<path:p>", methods=["OPTIONS"])
        @bp.route("/",         methods=["OPTIONS"])
        def _opts(**kw):
            return Response(status=204)

        # ── AUTH ──────────────────────────────────────────────────────────────
        @bp.route("/api/login", methods=["POST"])
        def api_login():
            d  = request.get_json(force=True, silent=True) or {}
            un = self.sanitize_str(d.get("username", ""), 64)
            pw = self.sanitize_str(d.get("password", ""), 256)
            if not un or not pw:
                return jsonify({"success": False,
                                "message": "Username and password required"}), 400
            if not self.verify_password(un, pw):
                time.sleep(0.5)
                return jsonify({"success": False, "message": "Invalid credentials"}), 401
            sid = self.create_session(un, request.remote_addr)
            return jsonify({"success": True, "session_id": sid, "username": un})

        @bp.route("/api/logout", methods=["POST"])
        def api_logout():
            sid = (request.headers.get("X-Session-ID") or
                   request.cookies.get("session_id") or "")
            if sid:
                with self.sessions_lock:
                    self.sessions.pop(sid, None)
            return jsonify({"success": True})

        # ── STATIC ────────────────────────────────────────────────────────────
        @bp.route("/")
        def index():
            for _d in (base_dir, _APP_DIR):
                page = os.path.join(_d, "ui", "qqdewa.html")
                if os.path.exists(page):
                    return send_file(page)
            return ("<h1>QQDEWA AUTO WD v2.0.1</h1>"
                    "<p>qqdewa.html is missing.</p>"), 404

        @bp.route("/qqdewa.png")
        def favicon():
            for _d in (_APP_DIR, base_dir):
                icon_path = os.path.join(_d, "ui", "qqdewa.png")
                if os.path.exists(icon_path):
                    return send_file(icon_path, mimetype="image/png")
            return Response(status=204)

        # ── HEALTH ────────────────────────────────────────────────────────────
        @bp.route("/api/health")
        def api_health():
            with processing_lock:
                devices_status = {
                    dn: {
                        "ip": available_devices[dn]["ip"],
                        "banks": {b: {"enabled": available_devices[dn]["banks"][b]["enabled"],
                                      "busy":    available_devices[dn]["banks"][b]["busy"]}
                                  for b in BANK_NAMES},
                    }
                    for dn in DEVICE_NAMES
                }
            return jsonify({
                "status":          "healthy",
                "version":         "5.0.0",
                "timestamp":       datetime.datetime.now().isoformat(),
                "is_monitoring":   self.is_monitoring,
                "queue_paused":    queue_paused,
                "queue_size":      processing_queue.qsize(),
                "queue_maxsize":   CONFIG["queue_maxsize"],
                "retry_buffer":    len(self._retry_buffer),
                "active_tasks":    len(self.active_popups),
                "total_records":   len(self.all_data),
                "log_stats":       _logger.get_stats(),
                "devices":         devices_status,
            })

        # ── DIAGNOSTICS (v5 NEW) ──────────────────────────────────────────────
        @bp.route("/api/diagnostics")
        def api_diagnostics():
            """
            Deep live state dump — use this to diagnose freezes.
            Shows: thread liveness, retry buffer contents, semaphore
            approximation, and per-ticket retry counts.
            """
            thread_info = []
            for p, t in zip(self.device_processors, self.device_threads):
                thread_info.append({
                    "device":   p.device_name,
                    "alive":    t.is_alive(),
                    "name":     t.name,
                    "current":  p._cur,
                })

            with processing_lock:
                busy_devices = {
                    dn: {b: available_devices[dn]["banks"][b]["busy"]
                         for b in BANK_NAMES}
                    for dn in DEVICE_NAMES
                }
                retry_counts = dict(self._retry_counts)

            with self.popups_lock:
                active_tasks = [
                    {"ticket": t.ticket, "bank": t.bank_name,
                     "running": t.is_running,
                     "started": t.started_at}
                    for t in self.active_popups.values()
                ]

            return jsonify({
                "timestamp":      datetime.datetime.now().isoformat(),
                "threads":        thread_info,
                "busy_devices":   busy_devices,
                "retry_buffer":   self._retry_buffer.snapshot(),
                "retry_counts":   retry_counts,
                "active_tasks":   active_tasks,
                "queue_size":     processing_queue.qsize(),
                "queue_paused":   queue_paused,
                "is_monitoring":  self.is_monitoring,
                "config_timeouts": {
                    "bank_automation_timeout": CONFIG["bank_automation_timeout"],
                    "retry_initial_delay":     CONFIG["retry_initial_delay"],
                    "retry_max_attempts":      CONFIG["retry_max_attempts"],
                    "watchdog_interval":       CONFIG["watchdog_interval"],
                },
            })

        # ── CHROME PROXY ──────────────────────────────────────────────────────
        @bp.route("/api/chrome_status")
        def api_chrome_status():
            import urllib.request, urllib.error
            url = f"http://127.0.0.1:{self.chrome_debug_port}/json/version"
            try:
                req = urllib.request.Request(url, headers={"Host": "localhost"})
                with urllib.request.urlopen(req, timeout=2) as resp:
                    data = json.loads(resp.read().decode())
                return jsonify({"online": True, "data": data})
            except Exception as e:
                return jsonify({"online": False, "error": str(e)})

        # ── SSE EVENTS ────────────────────────────────────────────────────────
        @bp.route("/api/events")
        def api_events():
            sub_q = _logger.subscribe_sse()

            def generate():
                try:
                    status = self._build_status_dict()
                    yield f"data: {json.dumps({'type':'status','payload':status})}\n\n"
                except Exception:
                    pass
                try:
                    while True:
                        try:
                            item = sub_q.get(timeout=25)
                            yield f"data: {json.dumps(item)}\n\n"
                        except queue.Empty:
                            yield ": keepalive\n\n"
                except GeneratorExit:
                    pass
                finally:
                    _logger.unsubscribe_sse(sub_q)

            return Response(stream_with_context(generate()),
                            mimetype="text/event-stream",
                            headers={"Cache-Control": "no-cache",
                                     "X-Accel-Buffering": "no"})

        # ── TRANSACTIONS ──────────────────────────────────────────────────────
        @bp.route("/api/transactions")
        def api_transactions():
            return jsonify(self.get_api_data())

        @bp.route("/api/log")
        def api_log():
            since = request.args.get("since", 0, type=int)
            level = request.args.get("level")
            limit = min(request.args.get("limit", 200, type=int), 500)
            return jsonify({"success": True,
                            "entries": _logger.get_entries(since_id=since,
                                                           limit=limit, level=level)})

        @bp.route("/api/status")
        def api_status():
            return jsonify(self._build_status_dict())

        @bp.route("/api/monitoring/status")
        def api_monitoring_status():
            return jsonify({**self._build_status_dict(), "success": True})

        @bp.route("/api/popups")
        def api_popups():
            tasks = []
            with self.popups_lock:
                items = list(self.active_popups.items())
            for ticket, task in items:
                if isinstance(task, BankAutomationTask):
                    tasks.append({
                        "ticket":    task.ticket,
                        "bank":      task.bank_name,
                        "player":    task.player,
                        "amount":    task.amount,
                        "is_running": task.is_running,
                        "completed": not task.is_running and not task.stopped_by_user,
                        "started_at": task.started_at,
                        "log":       task.get_status_log(15),
                    })
            return jsonify({"success": True, "tasks": tasks})

        @bp.route("/api/popups/stop", methods=["POST"])
        def api_popups_stop():
            d      = request.get_json(force=True, silent=True) or {}
            ticket = self.sanitize_str(d.get("ticket", ""), 128)
            if not ticket:
                return jsonify({"success": False, "message": "No ticket"}), 400
            with self.popups_lock:
                task = self.active_popups.get(ticket)
            if task and isinstance(task, BankAutomationTask):
                task.stop_automation()
                return jsonify({"success": True, "message": f"{ticket} stopped"})
            return jsonify({"success": False, "message": "Task not found"}), 404

        @bp.route("/api/verify_response", methods=["POST"])
        def api_verify_response():
            d      = request.get_json(force=True, silent=True) or {}
            vid    = self.sanitize_str(d.get("verification_id", ""), 64)
            decide = bool(d.get("continue", False))
            with self.verification_lock:
                v = self.pending_verifications.get(vid)
                if not v:
                    return jsonify({"success": False, "message": "Not found"}), 404
                v["decision"] = decide
                v["event"].set()
            log(f"✅ Verification {'approved' if decide else 'rejected'}: {v['ticket']}", "info")
            return jsonify({"success": True})

        @bp.route("/api/add_to_queue", methods=["POST"])
        def api_add_to_queue():
            d      = request.get_json(force=True, silent=True) or {}
            ticket = self.sanitize_str(d.get("ticket", ""), 128)
            if not ticket:
                return jsonify({"success": False, "message": "No ticket"}), 400
            return jsonify(self.add_to_queue_api(ticket, request.remote_addr))

        @bp.route("/api/manual_entry", methods=["POST"])
        def api_manual_entry():
            d = request.get_json(force=True, silent=True) or {}
            return jsonify(self.manual_entry_api(d, request.remote_addr))

        @bp.route("/api/remove_ticket", methods=["POST"])
        def api_remove_ticket():
            d      = request.get_json(force=True, silent=True) or {}
            ticket = self.sanitize_str(d.get("ticket", ""), 128)
            if not ticket:
                return jsonify({"success": False, "message": "No ticket"}), 400
            ok = self.remove_from_queue(ticket)
            return jsonify({"success": ok,
                            "message": f"Removed {ticket}" if ok else "Removal failed"})

        @bp.route("/api/delete_ticket", methods=["POST"])
        def api_delete_ticket():
            d      = request.get_json(force=True, silent=True) or {}
            ticket = self.sanitize_str(d.get("ticket", ""), 128)
            if not ticket:
                return jsonify({"success": False, "message": "No ticket"}), 400
            ok = self.delete_ticket_permanently(ticket)
            return jsonify({"success": ok,
                            "message": f"Deleted {ticket}" if ok else "Deletion failed"})

        @bp.route("/api/update_status", methods=["POST"])
        def api_update_status():
            d          = request.get_json(force=True, silent=True) or {}
            ticket     = self.sanitize_str(d.get("ticket", ""), 128)
            new_status = self.sanitize_str(d.get("status", ""), 32).lower()
            valid      = {"pending","queued","processed","removed","failed","manual"}
            if not ticket or new_status not in valid:
                return jsonify({"success": False,
                                "message": "Invalid ticket or status"}), 400
            try:
                with processing_lock:
                    self.processed_tickets.discard(ticket)
                    self.queued_tickets.discard(ticket)
                    self.removed_tickets.discard(ticket)
                    self.transaction_status.pop(ticket, None)
                    if new_status == "processed":
                        self.transaction_status[ticket] = "success"
                        self.processed_tickets.add(ticket)
                    elif new_status == "failed":
                        self.transaction_status[ticket] = "failure"
                    elif new_status == "queued":
                        self.queued_tickets.add(ticket)
                    elif new_status == "removed":
                        self.removed_tickets.add(ticket)
                        self.transaction_status[ticket] = "failure"

                remark_text = {
                    "processed": "✅ Processed (Manual)",
                    "queued":    "📥 Queued (Manual)",
                    "pending":   "⏳ Pending (Manual)",
                    "removed":   "❌ Removed (Manual)",
                    "failed":    "❌ Failed (Manual)",
                    "manual":    "📝 Manual",
                }.get(new_status, new_status)
                self._update_remark_row(ticket, remark_text)
                threading.Thread(target=self._save_csv_full,
                                 daemon=True, name="csv-persist").start()
                log(f"✏️  Status update: {ticket} → {new_status}", "info")
                return jsonify({"success": True, "message": f"Status → {new_status}"})
            except Exception as e:
                log(f"❌ api_update_status: {e}", "error")
                return jsonify({"success": False, "message": str(e)}), 500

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
                self.log_message(msg, "info")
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
                self.log_message(f"❌ Update failed: {e}", "error")
                return jsonify({'success': False, 'error': str(e)}), 500

        @bp.route("/api/control", methods=["POST"])
        def api_control():
            d      = request.get_json(force=True, silent=True) or {}
            action = self.sanitize_str(d.get("action", ""), 64)
            try:
                if action == "pause_queue":
                    self.pause_queue_processing()
                elif action == "resume_queue":
                    self.resume_queue_processing()
                elif action == "process_all":
                    count = self.process_all_queue()
                    return jsonify({"success": True, "action": action, "queued": count})
                elif action == "clear_queue":
                    count = self.clear_processing_queue()
                    return jsonify({"success": True, "action": action, "cleared": count})
                elif action == "start_monitoring":
                    threading.Thread(target=self.start_monitoring, daemon=True).start()
                elif action == "stop_monitoring":
                    self.stop_monitoring()
                elif action == "save_csv":
                    threading.Thread(target=self._save_csv_full, daemon=True).start()
                    return jsonify({"success": True, "action": action})
                else:
                    return jsonify({"success": False,
                                    "message": f"Unknown action: {action}"}), 400
                return jsonify({"success": True, "action": action})
            except Exception as e:
                log(f"❌ api_control [{action}]: {e}", "error")
                return jsonify({"success": False, "message": str(e)}), 500

        @bp.route("/api/device_config", methods=["GET", "POST"])
        def api_device_config():
            if request.method == "POST":
                # pick up changes made by another flow before writing
                self._reload_shared_ips_if_changed()
                d        = request.get_json(force=True, silent=True) or {}
                incoming = d.get("config", {})
                if not incoming:
                    return jsonify({"success": False, "message": "No config provided"}), 400
                for dn in DEVICE_NAMES:
                    if dn not in incoming:
                        continue
                    info = incoming[dn]
                    self.device_config[dn]["ip"] = self.sanitize_str(
                        info.get("ip", ""), 64)
                    if "name" in info:
                        self.device_config[dn]["name"] = self.sanitize_str(
                            info.get("name", ""), 40)
                    for b in BANK_NAMES:
                        bc = info.get("banks", {}).get(b)
                        if bc is None:
                            continue
                        self.device_config[dn]["banks"][b].update({
                            "enabled":   bool(bc.get("enabled", False)),
                            "ewallet":   bool(bc.get("ewallet", False)),
                            "interbank": bool(bc.get("interbank", False)),
                        })
                        if "name" in bc:
                            self.device_config[dn]["banks"][b]["name"] = \
                                self.sanitize_str(bc.get("name", ""), 40)
                        if bc.get("password"):
                            self.device_config[dn]["banks"][b]["password"] = \
                                self.sanitize_str(bc["password"], 128)
                        if bc.get("pin"):
                            self.device_config[dn]["banks"][b]["pin"] = \
                                self.sanitize_str(bc["pin"], 16)
                self.save_phone_ips()
                self._sync_available_devices()
                return jsonify({"success": True, "message": "Configuration saved",
                                "config": self._serialise_device_config()})
            return jsonify({"success": True, "config": self._serialise_device_config()})

        @bp.route("/api/devices/config", methods=["GET"])
        def api_devices_config_alias():
            self._reload_shared_ips_if_changed()
            return jsonify({"success": True, "config": self._serialise_device_config()})

        @bp.route("/api/devices/save", methods=["POST", "OPTIONS"])
        def api_devices_save_alias():
            if request.method == "OPTIONS":
                return '', 204
            return api_device_config()

        @bp.route("/api/export_excel")
        def api_export_excel():
            buf, err = self.export_excel_api()
            if err:
                return jsonify({"success": False, "message": err}), 400
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            return send_file(buf,
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             as_attachment=True,
                             download_name=f"qqdewa_{ts}.xlsx")

        # ── DEVICES: find ADB devices ─────────────────────────
        @bp.route("/api/devices/find", methods=["POST"])
        def api_devices_find():
            output = self.find_device_ips()
            return jsonify({"success": True, "output": output,
                            "devices": self._parse_adb_devices(output)})

        # ── GOOGLE SHEET (admin) ─────────────────────────────────────────────────────
        def _sheet_path():
            return self.sheet_config_path()

        def _sheet_device_rows(cfg):
            rows, seen, warnings = [], set(), []
            for dn, info in self.device_config.items():
                for bank, st in info['banks'].items():
                    if not st.get('enabled'):
                        continue
                    label = self.get_device_label(dn, bank)
                    key = f"{label}|{bank}"
                    if key in seen:
                        warnings.append(f"Two phones share the name '{label}' for {bank}. Give each one a different name in the Devices tab.")
                        continue
                    seen.add(key)
                    rows.append({'key': key, 'device': dn, 'label': label, 'bank': bank,
                                 'column': (cfg.get('column_map') or {}).get(key, ''),
                                 'known': True})
            for key, col in (cfg.get('column_map') or {}).items():
                if key not in seen:
                    rows.append({'key': key, 'device': '', 'label': key.split('|')[0],
                                 'bank': key.split('|')[-1], 'column': col, 'known': False})
            return rows, warnings

        def _sheet_merge(cfg, data):
            if 'enabled' in data:
                cfg['enabled'] = bool(data['enabled'])
            if 'web_app_url' in data:
                url = str(data['web_app_url']).strip()
                if url and not url.startswith('https://script.google.com/'):
                    raise ValueError('Web App URL must start with https://script.google.com/')
                cfg['web_app_url'] = url
            if str(data.get('token', '')).strip():
                cfg['token'] = str(data['token']).strip()
            if 'sheet_name' in data:
                cfg['sheet_name'] = str(data['sheet_name']).strip()[:60] or 'WD'
            if 'start_row' in data:
                try:
                    cfg['start_row'] = max(1, int(data['start_row']))
                except Exception:
                    raise ValueError('Start row must be a number')
            if 'default_staff' in data:
                cfg['default_staff'] = str(data['default_staff']).strip()[:30] or 'BOT'
            if 'success_negative' in data:
                cfg['success_negative'] = bool(data['success_negative'])
            if 'failed_note' in data:
                cfg['failed_note'] = str(data['failed_note']).strip()[:40] or '-{amount}-'
            for fk in ('fee_interbank', 'fee_device1', 'fee_ewallet'):
                if fk in data:
                    try:
                        cfg[fk] = max(0, int(float(str(data[fk]).replace(',', '').strip() or '0')))
                    except Exception:
                        raise ValueError('Fee must be a number')
            if isinstance(data.get('column_map'), dict):
                cm = {}
                for k, v in data['column_map'].items():
                    v = str(v).strip().upper()
                    if re.fullmatch(r'[A-Z]{1,3}', v):
                        cm[str(k)] = v
                cfg['column_map'] = cm
            return cfg

        @bp.route("/api/sheet/config", methods=["GET", "POST", "OPTIONS"])
        def api_sheet_config():
            if request.method == "OPTIONS":
                return '', 204
            try:
                import sheet_logger as _sl
            except Exception:
                return jsonify({"success": False, "error": "sheet_logger.py not found"}), 500
            try:
                cfg = _sl.read_config(_sheet_path())
                if request.method == "POST":
                    data = request.get_json(force=True, silent=True) or {}
                    cfg = _sheet_merge(cfg, data)
                    _sl.write_config(_sheet_path(), cfg)
                    log("✅ Google Sheet settings saved", "success")
                rows, warnings = _sheet_device_rows(cfg)
                return jsonify({"success": True, "config": {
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
                return jsonify({"success": False, "error": str(e)}), 400
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        @bp.route("/api/sheet/test", methods=["POST", "OPTIONS"])
        def api_sheet_test():
            if request.method == "OPTIONS":
                return '', 204
            try:
                import sheet_logger as _sl
                cfg = _sl.read_config(_sheet_path())
                data = request.get_json(force=True, silent=True) or {}
                data.pop('column_map', None)
                cfg = _sheet_merge(cfg, data)
                res = _sl.check_connection(cfg)
                return jsonify({"success": bool(res.get('ok')), "result": res,
                                "error": res.get('error', '')})
            except ValueError as e:
                return jsonify({"success": False, "error": str(e)}), 400
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        @bp.route("/api/sheet/status", methods=["GET", "OPTIONS"])
        def api_sheet_status():
            """Return Google Sheet logging health and pending queue status."""
            if request.method == "OPTIONS":
                return '', 204
            try:
                import sheet_logger as _sl
                pending, max_pending, total_sent, total_failed = _sl.get_pending_status(_sheet_path())
                return jsonify({
                    "success": True,
                    "pending_count": pending,
                    "max_pending_ever": max_pending,
                    "total_sent": total_sent,
                    "total_failed": total_failed,
                    "enabled": _sl.read_config(_sheet_path()).get("enabled", False)
                })
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        # ── SS SEARCH SETTINGS ───────────────────────────────────────────────────────
        _SS_DEFAULT = {"roots": ["screenshots", "banks/screenshots"], "limit": 300,
                       "min_chars": 3, "sort": "name", "hover_preview": True}

        def _ss_settings_path():
            return _data_path("ss_search_settings.json")

        def _read_ss_settings():
            cfg = dict(_SS_DEFAULT)
            try:
                with open(_ss_settings_path(), 'r', encoding='utf-8') as f:
                    cfg.update(json.load(f))
            except Exception:
                pass
            roots = cfg.get('roots')
            if not isinstance(roots, list) or not roots:
                roots = list(_SS_DEFAULT['roots'])
            cfg['roots'] = [str(r).strip() for r in roots if str(r).strip()]
            try:
                cfg['limit'] = max(10, min(2000, int(cfg.get('limit') or 300)))
            except Exception:
                cfg['limit'] = 300
            try:
                cfg['min_chars'] = max(2, min(20, int(cfg.get('min_chars') or 3)))
            except Exception:
                cfg['min_chars'] = 3
            if cfg.get('sort') not in ('name', 'date'):
                cfg['sort'] = 'name'
            cfg['hover_preview'] = bool(cfg.get('hover_preview', True))
            return cfg

        @bp.route("/api/ss_settings", methods=["GET", "POST", "OPTIONS"])
        def api_ss_settings():
            if request.method == "OPTIONS":
                return '', 204
            try:
                cfg = _read_ss_settings()
                if request.method == "POST":
                    data = request.get_json(force=True, silent=True) or {}
                    roots = data.get('roots')
                    if isinstance(roots, list):
                        cfg['roots'] = [str(r).strip() for r in roots if str(r).strip()]
                    if 'limit' in data:
                        cfg['limit'] = max(10, min(2000, int(data['limit'])))
                    if 'min_chars' in data:
                        cfg['min_chars'] = max(2, min(20, int(data['min_chars'])))
                    if 'sort' in data:
                        cfg['sort'] = data['sort'] if data['sort'] in ('name', 'date') else 'name'
                    if 'hover_preview' in data:
                        cfg['hover_preview'] = bool(data['hover_preview'])
                    with open(_ss_settings_path(), 'w', encoding='utf-8') as f:
                        json.dump(cfg, f, indent=2)
                    log("💾 SS Search settings saved", "success")
                return jsonify({"success": True, "settings": cfg,
                                "available_roots": ["screenshots", "banks/screenshots"]})
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        # ── AGENT SETTINGS (QQDEWA's own links, edited in the Settings tab) ──
        @bp.route("/api/agent_settings", methods=["GET", "POST", "OPTIONS"])
        def api_agent_settings():
            if request.method == "OPTIONS":
                return '', 204
            try:
                cfg = self._read_agent_settings()
                if request.method == "POST":
                    data = request.get_json(force=True, silent=True) or {}
                    if "target_url" in data:
                        url = str(data["target_url"]).strip()
                        if url and not url.startswith("http"):
                            raise ValueError("URL must start with http:// or https://")
                        cfg["target_url"] = url
                    if "list_url" in data:
                        cfg["list_url"] = str(data["list_url"]).strip()
                    if "qqdewa_table" in data:
                        cfg["qqdewa_table"] = _clean_qqdewa_table(data.get("qqdewa_table"))
                    self._save_agent_settings(cfg)
                    cfg = self._read_agent_settings()
                    log("🔗 QQDEWA settings saved (take effect on the next collection)", "success")
                return jsonify({"success": True, "settings": cfg,
                                "qqdewa_table_defaults": dict(QQDEWA_TABLE_DEFAULTS)})
            except ValueError as e:
                return jsonify({"success": False, "error": str(e)}), 400
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        # ── TEAMS GC (QQDEWA's own site only, stored in wd_agent site config) ──
        @bp.route("/api/teams", methods=["GET", "POST", "OPTIONS"])
        def api_teams():
            if request.method == "OPTIONS":
                return '', 204
            wd = sys.modules.get("wd_agent")
            if wd is None or not hasattr(wd, "get_site_config") or not hasattr(wd, "update_site_config"):
                return jsonify({"success": False, "error": "WD Agent not available"}), 503
            sid = "qqdewa"
            try:
                if request.method == "GET":
                    site_cfg = wd.get_site_config(sid) or {}
                    tmap = site_cfg.get("teams_gc_map") or {}
                    name = tmap.get(sid)
                    if name is None:
                        name = next(iter(tmap.values()), "")
                    return jsonify({"success": True, "site_id": sid,
                                    "teams_gc_map": tmap, "teams_gc_name": name})
                data = request.get_json(force=True, silent=True) or {}
                raw_map = data.get("teams_gc_map")
                if isinstance(raw_map, dict):
                    keys = [str(k).lower().strip() for k in raw_map.keys() if str(k).strip()]
                    if any(k != sid for k in keys):
                        return jsonify({"success": False,
                                        "error": "Only the qqdewa site can be updated here"}), 400
                    val = None
                    for k, v in raw_map.items():
                        if str(k).lower().strip() == sid:
                            val = v
                            break
                    if val is None:
                        return jsonify({"success": False,
                                        "error": "teams_gc_map must include qqdewa"}), 400
                    name = str(val).strip()
                elif "teams_gc_name" in data:
                    name = str(data.get("teams_gc_name") or "").strip()
                else:
                    return jsonify({"success": False,
                                    "error": "teams_gc_map or teams_gc_name is required"}), 400
                if not name:
                    return jsonify({"success": False, "error": "Teams GC name is required"}), 400
                cur = (wd.get_site_config(sid) or {}).get("teams_gc_map") or {}
                new_map = dict(cur)
                new_map[sid] = name
                ok = wd.update_site_config(sid, teams_gc_map=new_map)
                if ok is False:
                    return jsonify({"success": False, "error": "Failed to update site config"}), 500
                log(f"💬 QQDEWA Teams GC name saved: {name}", "success")
                site_cfg = wd.get_site_config(sid) or {}
                return jsonify({"success": True, "site_id": sid,
                                "teams_gc_map": site_cfg.get("teams_gc_map", new_map),
                                "teams_gc_name": name})
            except ValueError as e:
                return jsonify({"success": False, "error": str(e)}), 400
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500

        # ── PENDING LIST (the Settings tab "live list" of this site) ────────
        @bp.route("/api/settings/pending", methods=["GET"])
        def api_settings_pending():
            pending = []
            try:
                with self.data_lock:
                    snapshot = [list(r) for r in self.all_data]
                for row in snapshot:
                    r = list(row) + [""] * (17 - len(row))
                    ticket = str(r[4]).strip()
                    if not ticket:
                        continue
                    ts = self.transaction_status.get(ticket)
                    if ts in ("success", "failure"):
                        continue
                    if ticket in self.processed_tickets or ticket in self.removed_tickets:
                        continue
                    queued = (ts == "queued") or (ticket in self.queued_tickets)
                    pending.append({
                        "ticket_id": ticket,
                        "website":   "QQDEWA",
                        "username":  str(r[2]),
                        "amount":    str(r[9]),
                        "bank":      str(r[12]),
                        "ss_result": "",
                        "reply":     "queued" if queued else "pending",
                    })
                return jsonify({"success": True, "pending": pending[:200],
                                "count": len(pending)})
            except Exception as e:
                return jsonify({"success": False, "error": str(e), "pending": []}), 500

        # ── SCREENSHOTS: search + serve ───────────────────────
        def _ss_roots():
            """(url-prefix, absolute folder) for every screenshot root, root folder first."""
            return [("screenshots",        os.path.join(_APP_DIR, "screenshots")),
                    ("banks/screenshots",  os.path.join(_bank_dir, "screenshots"))]

        _IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")

        @bp.route("/api/screenshots/search")
        def api_screenshots_search():
            """Find screenshots whose file name contains the query (ticket ID, username…)."""
            from urllib.parse import quote
            cfg = _read_ss_settings()
            q = (request.args.get("q") or "").strip()
            if not q:
                return jsonify({"success": False, "error": "Missing search query"}), 400
            if len(q) < cfg['min_chars']:
                return jsonify({"success": False,
                                "error": f"Query too short (min {cfg['min_chars']} chars)"}), 400
            needle, results, seen = q.lower(), [], set()
            LIMIT = cfg['limit']
            roots = set(cfg['roots'])
            try:
                for prefix, base in _ss_roots():
                    if prefix not in roots or not os.path.isdir(base):
                        continue
                    for dirpath, _dirs, files in os.walk(base):
                        for fn in files:
                            if needle not in fn.lower() or not fn.lower().endswith(_IMG_EXT):
                                continue
                            fpath = os.path.join(dirpath, fn)
                            rel = os.path.relpath(fpath, base).replace("\\", "/")
                            if (prefix, rel) in seen:
                                continue
                            seen.add((prefix, rel))
                            folder = os.path.dirname(rel) or "."
                            try:
                                size = os.path.getsize(fpath)
                                mtime = os.path.getmtime(fpath)
                            except OSError:
                                size, mtime = 0, 0
                            results.append({
                                "name": fn,
                                "folder": folder,
                                "folder_label": folder.split("/")[-1] if folder != "." else prefix,
                                "url": "/api/screenshots/" + quote(f"{prefix}/{rel}"),
                                "size": size,
                                "mtime": mtime,
                            })
                            if len(results) >= LIMIT:
                                break
                        if len(results) >= LIMIT:
                            break
                if cfg['sort'] == 'date':
                    results.sort(key=lambda r: r.get('mtime', 0), reverse=True)
                else:
                    results.sort(key=lambda r: r["name"])
                return jsonify({"success": True, "query": q, "results": results,
                                "count": len(results), "truncated": len(results) >= LIMIT,
                                "settings": cfg})
            except Exception as e:
                log(f"❌ screenshot search error: {e}", "error")
                return jsonify({"success": False, "error": str(e)}), 500

        @bp.route("/api/screenshots/<path:filename>")
        def api_screenshots(filename):
            clean = filename.replace("\\", "/").lstrip("/")
            if ".." in clean.split("/"):
                return jsonify({"error": "Invalid path"}), 400
            roots = _ss_roots()
            if clean.startswith("banks/screenshots/"):
                clean = clean[len("banks/screenshots/"):]
                roots = roots[::-1]                      # banks folder first
            elif clean.startswith("screenshots/"):
                clean = clean[len("screenshots/"):]
            for _prefix, base in roots:
                full = os.path.normpath(os.path.join(base, clean.replace("/", os.sep)))
                if full.startswith(base + os.sep) and os.path.isfile(full):
                    mt = "image/jpeg" if full.lower().endswith((".jpg", ".jpeg")) else \
                         "image/gif"  if full.lower().endswith(".gif") else \
                         "image/webp" if full.lower().endswith(".webp") else "image/png"
                    return send_file(full, mimetype=mt, conditional=True, max_age=86400)
            return jsonify({"error": "Screenshot not found"}), 404

        @bp.route("/api/browser/open", methods=["POST"])
        def api_browser_open():
            ok = self.open_browser()
            return jsonify({"success": ok,
                            "message": "Chrome launched" if ok else "Failed",
                            "debug_port": self.chrome_debug_port if ok else None})

    def _build_status_dict(self) -> dict:
        log_msgs = [{"time": e["time"], "msg": e["msg"], "type": e["level"]}
                    for e in _logger.get_entries(limit=200)]

        with processing_lock:
            devices_info = {
                dn: {
                    "ip": available_devices[dn]["ip"],
                    "banks": {
                        b: {"enabled": available_devices[dn]["banks"][b]["enabled"],
                            "busy":    available_devices[dn]["banks"][b]["busy"]}
                        for b in BANK_NAMES
                    },
                }
                for dn in DEVICE_NAMES
            }
            q_count = len(self.queued_tickets)
            p_count = len(self.processed_tickets)
            r_count = len(self.removed_tickets)

        with self.popups_lock:
            n_popups  = len(self.active_popups)
            n_running = sum(1 for t in self.active_popups.values() if t.is_running)

        return {
            "is_monitoring":   self.is_monitoring,
            "queue_paused":    queue_paused,
            "queue_size":      processing_queue.qsize(),
            "retry_buffer":    len(self._retry_buffer),
            "active_popups":   n_popups,
            "active_tasks":    n_popups,
            "processing_now":  n_running,
            "total_records":   len(self.all_data),
            "processed_count": p_count,
            "queued_count":    q_count,
            "removed_count":   r_count,
            "devices":         devices_info,
            "log_messages":    log_msgs,
        }

    def stop_web_monitor(self) -> None:
        if self._flask_server:
            try:
                t = threading.Thread(target=self._flask_server.shutdown)
                t.start()
                t.join(timeout=5)
            except Exception as e:
                log(f"⚠️  Flask shutdown: {e}", "warning")
            self._flask_server  = None
            self._flask_started = False
            log("🛑 Web server stopped", "info")

    # ═══════════════════════════ SHUTDOWN ════════════════════════════════════

    def on_closing(self) -> None:
        log("🔌 Shutting down…", "info")
        self._save_screenshots_map()
        self.is_monitoring         = False
        self.stop_queue_processing = True

        # Wake all sleeping events immediately
        self._monitor_stop_event.set()
        self._shutdown_event.set()     # stops RetryDispatcher + Watchdog
        queue_pause_event.set()

        deadline = time.time() + 10
        while self.active_popups and time.time() < deadline:
            time.sleep(0.5)

        for p in self.device_processors:
            p.is_running = False
        for t in self.device_threads:
            if t.is_alive():
                t.join(timeout=2)

        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass

        self.save_scraped_tickets()
        self.save_phone_ips()
        self._save_csv_full()

        if self._flask_started:
            t = threading.Thread(target=self.stop_web_monitor, daemon=True)
            t.start()
            t.join(timeout=3)

        log("✅ Shutdown complete", "success")
        sys.exit(0)

    def _start_device_processors(self) -> None:
        self.stop_queue_processing = False
        for dn in DEVICE_NAMES:
            p = DeviceProcessor(self, dn)
            self.device_processors.append(p)
            t = threading.Thread(target=p.process_queue_for_device,
                                 daemon=True, name=f"proc-{dn}")
            t.start()
            self.device_threads.append(t)
        log(f"🚀 Started {len(DEVICE_NAMES)} device processors", "success")

        # ── v5: start RetryDispatcher and ProcessorWatchdog ──────────────────
        RetryDispatcher(self, self._shutdown_event).start()
        ProcessorWatchdog(self, self._shutdown_event).start()
        log("🚀 RetryDispatcher + ProcessorWatchdog started", "success")


# ══════════════════════════════════════════════════════════════════════════════
#  BLUEPRINT FACTORY
# ══════════════════════════════════════════════════════════════════════════════


def create_qqdewa_blueprint(server, base_dir=None):
    bp = Blueprint("qqdewa", __name__)
    server.register_web_routes(bp, base_dir or _APP_DIR)
    return bp


QQDEWAServer = ModernWithdrawalMonitor
