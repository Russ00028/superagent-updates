# wd_agent.py - WD Bot Agent (Playwright-based) — MULTI-SITE EDITION
#
# Supports multiple backoffice sites running simultaneously (or individually,
# via the per-site "enabled" flag). Each site has its own scraper + approve
# flow; Teams messaging, reply-classification, screenshot/checker gating,
# and config persistence are shared across all sites.
#
# Ticket IDs are namespaced as "<site_id>:<raw_ticket_number>" everywhere
# (pending_approvals, sent_tickets_global, approved/rejected dicts, etc.) so
# two sites using the same raw numbering (e.g. both using "W123...") never
# collide. Use _split_ticket(ticket_id) to recover (site_id, raw_id) and
# site_cfg(site_id) to get that site's config dict.
#
# TO ADD A NEW SITE:
#   1. Add an entry to SITE_DEFAULTS below (url, bank_method_map, teams_gc_map, etc.)
#   2. Write a `_scrape_tickets_inner_<site>(website_page) -> list` scraper
#   3. Write an `auto_approve_ticket_<site>(ticket_id, ticket_uuid, username,
#      bank_str, website_page, website_page_lock) -> bool` approver
#   4. Register both in SCRAPERS / APPROVERS at the bottom of this file
#   Nothing else needs to change — workers, config, UI endpoints are generic.

from playwright.async_api import async_playwright
import asyncio
import time
import random
import subprocess
import json
import os
import sys
import threading
import datetime
import re
import logging
import tempfile
import queue
from difflib import SequenceMatcher
import socket
import concurrent.futures
import importlib.util
import copy

try:
    from core.config import get_shared_config_path
except Exception:
    def get_shared_config_path(filename: str) -> str:
        return _runtime_path(filename)

try:
    import device_hints
except Exception:
    device_hints = None

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ═══════════════ SHUTDOWN GUARD ═══════════════
_shutdown_called = False
def safe_shutdown(reason: str = ""):
    global _shutdown_called
    if _shutdown_called: return
    _shutdown_called = True
    msg = f"🔌 Shutting down gracefully… ({reason})" if reason else "🔌 Shutting down gracefully…"
    print(msg)
    for _ip in _checker_devices():
        release_device_lock(_ip)

# ═══════════════ EXE-SAFE PATH HELPERS ═══════════════
def _get_runtime_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

_RUNTIME_DIR = _get_runtime_dir()
def _runtime_path(*parts: str) -> str:
    return os.path.join(_RUNTIME_DIR, *parts)

# Unified agent state shared by every flow (Mystic / Macan / Markisa / Sepuh).
_AGENT_DATA_DIR = _runtime_path("data", "wd_agent_data")
os.makedirs(_AGENT_DATA_DIR, exist_ok=True)
def _agent_path(*parts: str) -> str:
    return os.path.join(_AGENT_DATA_DIR, *parts)

# ═══════════════ LOGGING SETUP ═══════════════
from logging.handlers import RotatingFileHandler
LOG_FILE = _agent_path("wd_agent.log")
_log_formatter = logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
_console_handler = logging.StreamHandler()
_console_handler.setFormatter(_log_formatter)
_file_handler = RotatingFileHandler(LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
_file_handler.setFormatter(_log_formatter)
logging.basicConfig(level=logging.INFO, handlers=[_console_handler, _file_handler])
logger = logging.getLogger(__name__)



# ═══════════════ CHECKER MODULE LOAD ═══════════════
CHECKER_AVAILABLE = False
checker_module = None
try:
    checker_path = os.path.join(_RUNTIME_DIR, "banks", "checker.py")
    if os.path.exists(checker_path):
        spec = importlib.util.spec_from_file_location("checker", checker_path)
        if spec and spec.loader:
            checker_module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(checker_module)
            CHECKER_AVAILABLE = True
            logger.info("✅ checker.py loaded from banks/")
    else:
        logger.warning("⚠️ banks/checker.py not found. Local screenshot capture disabled.")
except Exception as e:
    logger.warning(f"⚠️ Failed to load checker.py: {e}")

# ═══════════════ CONFIGURATION ═══════════════
def _find_chrome_path() -> str:
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path): return path
    try:
        import winreg
        for hive, subkey in [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"), (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")]:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                    if value and os.path.exists(value): return value
            except FileNotFoundError: continue
    except Exception: pass
    return ""

CHROME_PATH       = _find_chrome_path()
CHROME_DEBUG_PORT = 9222
TEAMS_URL         = "https://teams.live.com/v2/"

# Reuse the main app's Chrome profile so every flow controls the same browser.
CHROME_USER_DATA = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "MPOPLAY_AUTO_WD", "ChromeProfile")
os.makedirs(CHROME_USER_DATA, exist_ok=True)

# ═══════════════ AGENT SETTINGS (editable via web panel) ═══════════════
_AGENT_SETTINGS_FILE = get_shared_config_path("agent_settings.json")
_agent_settings_lock = threading.Lock()

_DEFAULT_AGENT_SETTINGS = {
    "mystic_url": "https://mystic-river.launchframer.com/transactions/withdraw/new",
    "mystic_list_url": "https://mystic-river.launchframer.com/transactions/withdraw/list",
    "teams_url": "https://teams.live.com/v2/",
    "bank_credentials": {},
}

def load_agent_settings() -> dict:
    try:
        if os.path.exists(_AGENT_SETTINGS_FILE):
            with open(_AGENT_SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            merged = dict(_DEFAULT_AGENT_SETTINGS)
            merged.update(data)
            creds = dict(_DEFAULT_AGENT_SETTINGS.get("bank_credentials", {}))
            creds.update(data.get("bank_credentials", {}) or {})
            merged["bank_credentials"] = creds
            return merged
    except Exception as e:
        logger.warning(f"⚠️ Failed to load agent_settings.json: {e} — using defaults")
    return dict(_DEFAULT_AGENT_SETTINGS)

def save_agent_settings(settings: dict) -> None:
    tmp = _AGENT_SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    os.replace(tmp, _AGENT_SETTINGS_FILE)

# ── Mystic table layout (General settings) ───────────────────────────────────
# Column numbers (1 = first column) the Mystic scraper reads. If the website changes its table, change them in
# Settings -> "Mystic Table Columns" (saved in agent_settings.json) - no code edit, no restart.
MYSTIC_TABLE_DEFAULTS = {"table_id": "newwd", "ticket": 1, "website": 2, "bank": 5, "amount": 9, "status": 11, "notes": 16}
_mystic_table_cfg = dict(MYSTIC_TABLE_DEFAULTS)

def _clean_mystic_table(v) -> dict:
    out = {}
    if not isinstance(v, dict):
        return out
    tid = str(v.get("table_id", "") or "").strip().lstrip("#")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,60}", tid or ""):
        out["table_id"] = tid
    for k in ("ticket", "website", "bank", "amount", "status", "notes"):
        try:
            n = int(str(v.get(k, "")).strip())
            if 1 <= n <= 60:
                out[k] = n
        except Exception:
            pass
    return out

def _apply_mystic_table(v):
    global _mystic_table_cfg
    _mystic_table_cfg = {**MYSTIC_TABLE_DEFAULTS, **_clean_mystic_table(v)}

def _mystic_table() -> dict:
    return dict(_mystic_table_cfg)

def get_mystic_table() -> dict:
    return {"current": _mystic_table(), "defaults": dict(MYSTIC_TABLE_DEFAULTS)}

# ── Teams GC renames (General settings) ──────────────────────────────────────
# SITE_DEFAULTS keeps the original GC name; agent_settings.json["teams_gc_renames"] = {original: new name}
# lets you change a GC name from the panel when it is renamed in Teams, without editing the code.
def _clean_gc_renames(v) -> dict:
    out = {}
    if isinstance(v, dict):
        for o, n in v.items():
            o = re.sub(r"\s+", " ", str(o or "")).strip()
            n = re.sub(r"\s+", " ", str(n or "")).strip()
            if o and n and n != o:
                out[o] = n
    return out

def get_teams_gc_names() -> list:
    """[{original, current, sites:[labels]}] - one row per distinct Teams GC name used by the sites."""
    saved = _clean_gc_renames(load_agent_settings().get("teams_gc_renames"))
    seen = {}
    for sid in SITE_IDS:
        d = SITE_DEFAULTS[sid]
        for name in (d.get("teams_gc_map") or {}).values():
            e = seen.setdefault(name, {"original": name, "current": saved.get(name, name), "sites": []})
            lbl = d.get("label", sid)
            if lbl not in e["sites"]:
                e["sites"].append(lbl)
    return list(seen.values())

def _apply_gc_renames(renames: dict):
    """Rebuild every site's teams_gc_map from the source defaults + renames, and move tickets that are
    still waiting for a reply in the OLD GC name to the new one."""
    moved = {}
    for sid in SITE_IDS:
        default_map = SITE_DEFAULTS[sid].get("teams_gc_map") or {}
        cfg = site_cfg(sid)
        old_map = cfg.get("teams_gc_map") or {}
        new_map = {k: renames.get(v, v) for k, v in default_map.items()}
        for k, nv in new_map.items():
            ov = old_map.get(k)
            if ov and ov != nv:
                moved[ov] = nv
        cfg["teams_gc_map"] = new_map
    if not moved:
        return
    try:
        with state_lock:
            for info in pending_approvals.values():
                if isinstance(info, dict) and info.get("gc_name") in moved:
                    info["gc_name"] = moved[info["gc_name"]]
            for old, new in moved.items():
                if old in gc_ticket_send_order:
                    gc_ticket_send_order[new] = gc_ticket_send_order.pop(old)
                _gc_scan_signature.pop(old, None)
        with screenshot_lock:
            for info in pending_screenshot_checks.values():
                if isinstance(info, dict) and info.get("gc_name") in moved:
                    info["gc_name"] = moved[info["gc_name"]]
        save_pending(); save_screenshot_pending()
    except Exception as e:
        logger.warning(f"GC rename: could not move waiting tickets: {e}")
    logger.info("💬 Teams GC names changed: " + ", ".join(f"'{o}' -> '{n}'" for o, n in moved.items()))

def get_bank_credential(bank: str, field: str) -> str:
    try:
        settings = load_agent_settings()
        return settings.get("bank_credentials", {}).get(str(bank or "").upper(), {}).get(field, "")
    except Exception:
        return ""

TICKETS_FILE            = _agent_path("sent_tickets.json")
APPROVED_FILE           = _agent_path("approved_tickets.json")
PENDING_FILE            = _agent_path("pending_approvals.json")
CONFIG_FILE             = _agent_path("bot_config.json")
SCREENSHOT_PENDING_FILE = _agent_path("screenshot_pending.json")
REJECTED_FILE           = _agent_path("rejected_tickets.json")

def _parse_channel_map(text: str) -> dict:
    """Turns a simple 'bank = channel' text block into a bank_method_map dict.
    One mapping per line:
        bca = mvp
        dana = mpay
        gopay = banktransfer | BANK BCA - BANK BCA    <- optional account-text after '|'
    'channel' is matched at approve-time against the real dropdown's option
    values/text (see auto_approve_ticket_longanwin/tongkang), so you never
    need to know the real HTML option values here.
    """
    result = {}
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        bank, rest = line.split("=", 1)
        bank = bank.strip().lower()
        rest = rest.strip()
        if "|" in rest:
            channel_part, acc_part = rest.split("|", 1)
            result[bank] = {"channel": channel_part.strip(), "bankacc_text": acc_part.strip()}
        else:
            result[bank] = rest
    return result

# ═══════════════ NOTE KEYWORDS ═══════════════
DEFAULT_MANUAL_NOTE_KEYWORDS = ["do manual"]
DEFAULT_OBSCURE_NOTE_KEYWORDS = ["OBSCURE", "obscure"]
# Remark written on the website for HOLD / OBSCURE tickets. Deliberately NOT "MANUAL BOT": Mpobot only collects remark
# "MANUAL BOT" + APPROVED, so a hold ticket is approved with "MANUAL" and is never picked up / paid by the bot.
# (Banks set to method "manual" in the bank map still use "MANUAL BOT" - see _mystic_remark_for_bank.)
HOLD_NOTE_REMARK = "MANUAL"
# HOLD_NOTE_REMARK is the INTERNAL marker that flags a ticket as held. The text actually typed in the website's
# Remark box is the per-site "hold_remark" setting (Config -> Hold remark); empty = this default.

def _clean_hold_remark(v) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()[:40]
    if s.upper() == "MANUAL BOT":      # Mpobot pays every "MANUAL BOT" + APPROVED ticket - a hold must never use it
        return ""
    return s

def _hold_remark_for(site_id) -> str:
    try:
        return _clean_hold_remark(site_cfg(site_id).get("hold_remark")) or HOLD_NOTE_REMARK
    except Exception:
        return HOLD_NOTE_REMARK

def _resolve_hold_remark(ticket_id, remark):
    """Swap the internal hold marker for the site's chosen hold remark; any other remark is returned as is."""
    if remark == HOLD_NOTE_REMARK:
        try: return _hold_remark_for(_split_ticket(ticket_id)[0])
        except Exception: return remark
    return remark
# Teams text for HOLD / OBSCURE / ASK tickets:  "HELP CHECK THIS <word> IF CAN WD #<last 4 of ticket id>"
# <word> = the user's editable reason (Hold users) or the Notes word that matched (Hold notes / Ask notes).
HELP_CHECK_TEMPLATE = "HELP CHECK THIS {word} IF CAN WD"
HELP_WORD_MAX = 120                 # max characters of the word / reason shown in the message
ASK_NOTE_SITES = ("mystic",)        # "Ask notes" are only active on these sites
HOLD_USER_SITES = ("mystic",)       # "Hold users" are only active on these sites
HOLD_USER_DEFAULT_REASON = "ACCOUNT"
_HOLD_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_HOLD_MONTH_MAP = {name.lower(): i + 1 for i, name in enumerate(_HOLD_MONTHS)}
_remark_override = {}          # ticket_id -> remark forced for the website click
_bank_method_override = {}     # ticket_id -> bank method override (used for hold notes to force "manual")

def _first_kw_in(notes, keywords) -> str:
    """The keyword (from the given list) that appears FIRST in the notes text ('' if none)."""
    low = str(notes or "").lower()
    best = None
    for k in _clean_keywords(keywords):
        i = low.find(k)
        if i != -1 and (best is None or i < best[0] or (i == best[0] and len(k) > len(best[1]))):
            best = (i, k)
    return best[1] if best else ""

def _clean_user_reasons(v) -> dict:
    """{username (exactly as typed): reason}. Accepts a dict or a list of {"username":..,"reason":..}."""
    if isinstance(v, dict):
        items = list(v.items())
    elif isinstance(v, (list, tuple)):
        items = [((x or {}).get("username"), (x or {}).get("reason")) for x in v if isinstance(x, dict)]
    else:
        return {}
    out = {}
    for u, r in items:
        u = str(u or "").strip()          # keep EXACTLY as typed (case, digits, spelling)
        if not u:
            continue
        out[u] = re.sub(r"\s+", " ", str(r or "")).strip()[:HELP_WORD_MAX]
    return out

def _parse_hold_user_date(value):
    """Accept YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY or DD MMM YYYY and return datetime.date (or None)."""
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    if not s:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return datetime.date.fromisoformat(s)
        m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", s)
        if m:
            return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})", s)
        if m:
            month = _HOLD_MONTH_MAP.get(m.group(2)[:3].lower())
            if month:
                return datetime.date(int(m.group(3)), month, int(m.group(1)))
    except ValueError:
        pass
    return None

def _clean_hold_user_date(value) -> str:
    d = _parse_hold_user_date(value)
    return d.isoformat() if d else ""

def _format_hold_user_date(value) -> str:
    d = _parse_hold_user_date(value)
    if not d:
        return ""
    return f"{d.day:02d} {_HOLD_MONTHS[d.month - 1]} {d.year:04d}"

def _clean_user_dates(v, allowed_users=None) -> dict:
    """{username (exactly as typed): YYYY-MM-DD}. Blank/invalid dates are ignored."""
    if not isinstance(v, dict):
        return {}
    allowed = set(allowed_users) if allowed_users is not None else None
    out = {}
    for u, d in v.items():
        u = str(u or "").strip()
        if not u or (allowed is not None and u not in allowed):
            continue
        iso = _clean_hold_user_date(d)
        if iso:
            out[u] = iso
    return out

def _user_hold_reason(site_id, username):
    """Reason text when this USERNAME is on the site's 'Hold users' list, else None."""
    if site_id not in HOLD_USER_SITES:
        return None
    try:
        m = site_cfg(site_id).get("hold_user_reasons") or {}
        u = str(username or "").strip()   # exact match - no lowercasing
        if u and u in m:
            return str(m[u]).strip() or HOLD_USER_DEFAULT_REASON
    except Exception:
        pass
    return None

def _user_hold_date(site_id, username) -> str:
    """Formatted date ('DD MMM YYYY') for a Hold Users username, else ''."""
    if site_id not in HOLD_USER_SITES:
        return ""
    try:
        m = site_cfg(site_id).get("hold_user_dates") or {}
        u = str(username or "").strip()   # exact match - no lowercasing
        if u and u in m:
            return _format_hold_user_date(m[u])
    except Exception:
        pass
    return ""

def _help_check_message(ticket_id: str, username: str, word: str, website_name: str = "",
                        hold_date: str = "") -> str:
    """ticket id / user / 'HELP CHECK THIS <WORD> IF CAN WD' + optional date line + '#tag'.
    The #tag (last 4 of the ticket id) keeps every ticket's message unique, so a returning
    user's reply never matches an older ticket."""
    try:
        raw_id = _split_ticket(str(ticket_id))[1] or str(ticket_id)
    except Exception:
        raw_id = str(ticket_id)
    word = re.sub(r"\s+", " ", str(word or "")).strip()[:HELP_WORD_MAX].upper() or "OBSCURE"
    site_line = f"website : {website_name}\n" if website_name else ""   # only passed when the Teams group is shared
    date_line = f"\ndate : {hold_date}" if hold_date else ""
    base = f"ticket id : {raw_id}\nuser {username}\n{site_line}{HELP_CHECK_TEMPLATE.format(word=word)}{date_line}"
    return _with_ticket_tag(base, ticket_id)

def _obscure_note_message(ticket_id: str, username: str, website_name: str = "", notes: str = "", reason: str = "") -> str:
    """HOLD / OBSCURE tickets. The word in the message is, in this order:
       1) the editable reason of a 'Hold users' username   2) the Hold/Obscure note word found in the Notes."""
    try:
        site_id, _ = _split_ticket(str(ticket_id))
    except Exception:
        site_id = ""
    word = reason or _user_hold_reason(site_id, username)
    if not word:
        try:
            c = effective_cfg(site_id)
            kws = _clean_keywords(c.get("hold_note_keywords", [])) + _clean_keywords(
                c.get("obscure_note_keywords") or DEFAULT_OBSCURE_NOTE_KEYWORDS)
        except Exception:
            kws = _clean_keywords(DEFAULT_OBSCURE_NOTE_KEYWORDS)
        word = _first_kw_in(notes, kws)
    return _help_check_message(ticket_id, username, word or "OBSCURE", website_name,
                               hold_date=_user_hold_date(site_id, username))

def _ask_note_message(ticket_id: str, username: str, website_name: str = "", notes: str = "") -> str:
    """ASK tickets: same format, the word is the 'Ask notes' word found in the Notes."""
    try:
        site_id, _ = _split_ticket(str(ticket_id))
        kws = effective_cfg(site_id).get("ask_note_keywords", [])
    except Exception:
        kws = []
    return _help_check_message(ticket_id, username, _first_kw_in(notes, kws) or "NOTE", website_name)

def _clean_keywords(v) -> list:
    """Accepts a list or a comma/newline separated string."""
    if isinstance(v, str):
        v = re.split(r"[,\n]", v)
    return [str(k).lower().strip() for k in (v or []) if str(k).strip()]

def _note_has(notes_text, keywords) -> bool:
    t = str(notes_text or "").lower()
    return any(k in t for k in _clean_keywords(keywords))

def _hold_ticket_for_ui(ticket):
    tid = ticket["ticket_id"]; now = datetime.datetime.now()
    site_id, _ = _split_ticket(tid)
    _remark_override[tid] = HOLD_NOTE_REMARK
    _bank_method_override[tid] = "manual"
    with state_lock:
        sent_tickets_global.add(tid); queued_tickets_global.discard(tid)
        sent_usernames_global[ticket["username"]] = tid
        ticket_sent_time[tid] = now
        pending_approvals[tid] = {
            "ticket_id": tid, "ticket_uuid": ticket["ticket_uuid"], "gc_name": "AGENT UI - HOLD NOTE",
            "sent_message": f"HELD by note ({ticket.get('notes','')[:60]}) - approve in Agent UI",
            "bank_holder_name": ticket["bank_holder_name"], "bank_str": ticket["bank_str"],
            "tags": ticket["tags"], "timestamp": now.isoformat(), "amount": ticket["amount"],
            "username": ticket["username"], "notes": ticket.get("notes", ""),
            "batch_id": ticket.get("batch_id", "unknown"),
            "account_number": ticket.get("account_number", ""), "website_name": ticket.get("website_name", ""),
            "reply_approved": False, "reply_text": "", "replied_by": "",
            "held": True, "hold_mode": ticket.get("hold_mode", "manual")}
    save_tickets(); save_pending()
    _enqueue_ss_check(ticket, site_id)
    new_tickets_event.set()
    logger.info(f"[Hold] ⏸️ {ticket['username']} ({tid}) held, remark forced to {HOLD_NOTE_REMARK}, checker queued.")

def _notes_are_hold_or_obscure(ticket_id, notes, username="") -> bool:
    """LIVE check: the ticket's Notes match the CURRENT Hold / Obscure word lists, OR its USERNAME is in 'Hold users'.
    Safety net for tickets whose tags were set before the words / users were added or changed."""
    try:
        site_id, _ = _split_ticket(ticket_id)
        c = effective_cfg(site_id)
        if (_note_has(notes, c.get("hold_note_keywords", []))
                or _note_has(notes, c.get("obscure_note_keywords") or DEFAULT_OBSCURE_NOTE_KEYWORDS)):
            return True
        u = username or (pending_approvals.get(ticket_id) or {}).get("username", "")   # lock-free single read
        return _user_hold_reason(site_id, u) is not None
    except Exception:
        return False

def _ensure_note_overrides(ticket_id, tags, notes="", username="") -> bool:
    """HOLD / OBSCURE tickets must ALWAYS go out as MANUAL BOT (never MPay / a payment channel).
    The overrides are in-memory and set only at scrape time, so they are lost on restart and never exist for
    tickets that were not tagged yet. Re-applied right before every approval / website click."""
    if _is_note_ticket(tags) or _notes_are_hold_or_obscure(ticket_id, notes, username):
        _remark_override[ticket_id] = HOLD_NOTE_REMARK
        _bank_method_override[ticket_id] = "manual"
        return True
    return False

def _note_auto_mode(ticket_id) -> bool:
    """LIVE setting (Config -> 'Hold notes - how to approve'). True ONLY when it is Automatic.
    Applies to HOLD *and* OBSCURE tickets. Read at approve time, so changing the dropdown to Manual
    takes effect immediately, even for tickets that were scraped while it was on Automatic."""
    try:
        site_id, _ = _split_ticket(ticket_id)
        return str(effective_cfg(site_id).get("hold_note_mode", "manual")).lower() == "auto"
    except Exception:
        return False

# Sites whose approver has a real MANUAL BOT mode (remark + device payout). Every other site's approver can only
# click a bank_method_map channel (MPay etc.), so HOLD / OBSCURE tickets there are NEVER clicked by the bot:
# they stay for a person to approve on the website.
_MANUAL_BOT_SITES = ("mystic", "persikwin")

def _hold_site_needs_human(ticket_id) -> bool:
    try:
        site_id, _ = _split_ticket(ticket_id)
        if site_id in _MANUAL_BOT_SITES:
            return False
        return (_remark_override.get(ticket_id) == HOLD_NOTE_REMARK
                or str(_bank_method_override.get(ticket_id, "")).lower() == "manual")
    except Exception:
        return False

def _hold_auto_blocked(ticket_id, notes="") -> bool:
    """HOLD GATE (absolute). True = this is a HOLD/OBSCURE ticket and the bot must NOT click it on its own.
    Checked BEFORE every auto-approve click, whatever the bank / amount / repeat-eligibility is.
      - Config 'Hold notes - how to approve' = Manual    -> blocked; only a person clicking Approve in the Agent UI may click it.
      - Config 'Hold notes - how to approve' = Automatic -> not blocked here (Teams reply + screenshot gate it, then the
                                                             normal bank-map / Min-Max rules decide the click).
    A human approval from the Agent UI (reason 'manual_ui') is never blocked."""
    try:
        if _note_auto_mode(ticket_id):
            return False
        if not notes:
            with state_lock:
                notes = (pending_approvals.get(ticket_id) or {}).get("notes", "")
        is_hold = (_remark_override.get(ticket_id) == HOLD_NOTE_REMARK) or _notes_are_hold_or_obscure(ticket_id, notes)
        if not is_hold:
            return False
        with state_lock:
            reason = (approved_tickets_global.get(ticket_id) or {}).get("reason")
        return reason != "manual_ui"
    except Exception:
        return False

# ═══════════════ MULTI-SITE REGISTRY ═══════════════
# Every backoffice the bot talks to lives here. Add a new site by adding a
# new key — nothing else needs a new global. "enabled": False means the
# site's scraper/approve workers never start and its tab is never opened.
SITE_DEFAULTS = {
    "mystic": {
        "label": "Mystic",
        "enabled": True,
        "url": "https://mystic-river.launchframer.com/transactions/withdraw/new",
        "list_url": "https://mystic-river.launchframer.com/transactions/withdraw/list",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 5000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        "manual_banks": ["linkaja"],  # Banks that require manual bot processing
        "ask_note_keywords": [],      # ASK notes: ask Teams, then approve with the normal Bank Payment Method
        "hold_user_reasons": {},      # HOLD users: {username: reason shown in the Teams message}
        "hold_user_dates": {},        # HOLD users: {username: YYYY-MM-DD shown in the Teams message}
        "bank_method_map": {
            "bca": "mpay", "bni": "mpay", "bri": "mpay", "bsi": "mpay",
            "cimb": "mpay", "dana": "mpay", "gopay": "mpay", "jago": "mpay",
            "linkaja": "manual", "mandiri": "mpay", "ovo": "mpay",
            "seabank": "mpay", "bnc": "mpay",
        },
        "teams_gc_map": {
            "mpo888": "OP MPO888 & 88PULSA", "88pulsa": "OP MPO888 & 88PULSA",
            "pkr": "REPORT PKR, QQ998 & MPOFAFA", "qq998": "REPORT PKR, QQ998 & MPOFAFA",
            "mpofafa": "REPORT PKR, QQ998 & MPOFAFA", "mpo777": "OP MPO777",
            "ufo777": "OP UFO777", "mpo222": "OP MPO222", "qqslot": "OP QQSLOT",
            "mpofun": "OP MPOFUN", "mposport": "OP MPOSPORT",
            "indoslot88": "OP INDOSLOT88", "brani888": "OP BRANI888",
            "mpotwin": "OP MPOTWIN",
        },
        "allowed_websites": [],
        "agent_paused": True,
        "team_paused": True,
    },
    "macantogel": {
        "label": "Macantogel",
        "enabled": True,
        "url": "https://macantogelkantor.com/mimin/adminarea",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000000,
        "auto_approve_enabled": False,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: SCRIPT, LNPAY, HSPAY, CSPAY, or "manual" for manual processing
        "bank_method_map": {
            "bca": "SCRIPT",
            "bni": "SCRIPT",
            "bri": "SCRIPT",
            "mandiri": "SCRIPT",
            "dana": "SCRIPT",
            "gopay": "SCRIPT",
            "ovo": "SCRIPT",
            "seabank": "SCRIPT",
        },
        "channel_amount_ranges": {
            "HSPAY": {"min": 0, "max": 1000000},
            "LNPAY": {"min": 0, "max": 1000000},
            "CSPAY": {"min": 0, "max": 1000000},
            "SCRIPT": {"min": 0, "max": 1000000},
        },
        "teams_gc_map": {"macantogel": "OP MACANTOGEL"},
        "allowed_websites": [],
        "agent_paused": True,
        "team_paused": True,
    },
    "longanwin": {
        "label": "Markisa",
        "enabled": True,
        "url": "https://longanwin.bo.m5web.vip/ID/withdrawalpending",
        "min_amount": 1000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 3000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [
            "bca", "bri", "bni", "danamon", "mandiri", "bnc", "allo",
            "cimb niaga", "permata", "seabank", "shopeepay", "dana",
            "gopay", "ovo", "bsi", "jago", "linkaja",
        ],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: MPAY, MVP QRIS, or "manual" for manual processing
        # Note: linkaja is mapped to "manual" for manual processing
        "bank_method_map": {
            "allo": "MPAY", "bca": "MPAY", "bni": "MPAY", "bri": "MPAY",
            "bsi": "MPAY", "cimb": "MPAY", "dana": "MPAY", "danamon": "MPAY",
            "gopay": "MPAY", "jago": "MPAY", "mandiri": "MPAY", "ovo": "MPAY",
            "permata": "MPAY", "seabank": "MPAY", "shopeepay": "MPAY",
            "bnc": "MPAY", "linkaja": "manual",
        },
        "teams_gc_map": {"longanwin": "OP MARKISAWIN"},
        "allowed_websites": [],
        "channel_amount_ranges": {},
        "agent_paused": True,
        "team_paused": True,
    },
    "nngaming": {
        "label": "NNGaming",
        "enabled": True,
        "url": "https://backoffice.nngaming.com/WithdrawalVerfList",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000001,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": ["bca"],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: MPAY_CH03, MPAY_CH10, MPAY_CH11, or "manual" for manual processing
        "bank_method_map": {
            "allo": "MPAY_CH03", "bca": "MPAY_CH03", "bni": "MPAY_CH03",
            "bri": "MPAY_CH03", "bsi": "MPAY_CH03", "btn": "MPAY_CH11",
            "cim": "MPAY_CH11", "dana": "MPAY_CH10", "danamon": "MPAY_CH03",
            "gopay": "MPAY_CH10", "jago": "MPAY_CH03", "mandiri": "MPAY_CH03",
            "ovo": "MPAY_CH10", "seabank": "MPAY_CH03",
        },
        "teams_gc_map": {"sepuh": "OP SEPUHPLAY", "sepuhplay": "OP SEPUHPLAY"},
        "allowed_websites": [],
        "channel_amount_ranges": {
            "MPAY_CH03": {"min": 0, "max": 1000000},
            "MPAY_CH11": {"min": 0, "max": 1000000},
            "MPAY_CH10": {"min": 0, "max": 1000000},
        },
        "agent_paused": True,
        "team_paused": True,
    },
    "tongkang": {
        "label": "Tongkang",
        "enabled": False,
        "url": "https://tongkangwin.bo.m5web.vip/ID/withdrawalpending",
        "min_amount": 1000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: MPAY, MVP, or "manual" for manual processing
        "bank_method_map": {
            "allo": "MPAY", "bca": "MPAY", "bni": "MPAY", "bri": "MPAY",
            "bsi": "MPAY", "cimb niaga": "MPAY", "dana": "MPAY",
            "danamon": "MPAY", "gopay": "MPAY", "jago": "MPAY",
            "mandiri": "MPAY", "ovo": "MPAY", "seabank": "MPAY",
            "shopeepay": "MPAY",
        },
        "teams_gc_map": {"tongkang": "OP TOMATWIN"},
        "allowed_websites": [],
        "channel_amount_ranges": {},
        "agent_paused": True,
        "team_paused": True,
    },
    "nekatwin": {
        "label": "Nekatwin",
        "enabled": False,
        "url": "https://nekatwinoffice.com/mimin/adminarea",
        "min_amount": 1000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 3000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: ETPAY, HSPAY, LNPAY, CSPAY, SCRIPT, or "manual" for manual processing
        "bank_method_map": {
            "bca": "ETPAY", "bni": "ETPAY", "bri": "ETPAY", "bsi": "ETPAY",
            "mandiri": "ETPAY", "seabank": "ETPAY", "dana": "ETPAY",
            "gopay": "ETPAY", "ovo": "ETPAY",
        },
        "channel_amount_ranges": {
            "ETPAY": {"min": 0, "max": 1000000},
            "HSPAY": {"min": 0, "max": 1000000},
            "LNPAY": {"min": 0, "max": 1000000},
            "CSPAY": {"min": 0, "max": 1000000},
            "SCRIPT": {"min": 0, "max": 1000000},
        },
        "teams_gc_map": {"nekatwin": "OP NEKATWIN"},
        "allowed_websites": [],
        "agent_paused": True,
        "team_paused": True,
    },
    "persikwin": {
        "label": "Persikwin",
        "enabled": False,
        "url": "https://mystic-river.launchframer.com/transactions/withdraw/new",
        "list_url": "https://mystic-river.launchframer.com/transactions/withdraw/list",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": ["shopeepay", "linkaja"],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: mpay or "manual" for manual processing
        "bank_method_map": {
            "bca": "mpay", "bnc": "mpay", "bni": "mpay", "bri": "mpay",
            "bsi": "mpay", "cimb": "mpay", "dana": "mpay", "jago": "mpay",
            "mandiri": "mpay", "ovo": "mpay", "seabank": "mpay",
        },
        "teams_gc_map": {"persikwin": "OP PERSIKWIN", "mpotwin": "OP PERSIKWIN"},
        "allowed_websites": ["mpotwin", "persikwin"],
        "channel_amount_ranges": {},
        "agent_paused": True,
        "team_paused": True,
    },
    "sepuh": {
        "label": "Sepuh",
        "enabled": True,
        "url": "https://backoffice.nngaming.com/WithdrawalVerfList",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        # Allinone pattern: bank_method_map defines payment methods
        # Values can be: MPAY_CH03, MPAY_CH10, MPAY_CH11, or "manual" for manual processing
        "bank_method_map": {
            "bca": "MPAY_CH03", "bni": "MPAY_CH03", "bri": "MPAY_CH03",
            "mandiri": "MPAY_CH03", "dana": "MPAY_CH10", "gopay": "MPAY_CH10",
            "ovo": "MPAY_CH10", "seabank": "MPAY_CH03",
            "allo": "MPAY_CH03", "btn": "MPAY_CH11", "cim": "MPAY_CH11",
            "danamon": "MPAY_CH03", "jago": "MPAY_CH03",
        },
        "teams_gc_map": {"sepuh": "OP SEPUHPLAY", "sepuhplay": "OP SEPUHPLAY"},
        "allowed_websites": [],
        "channel_amount_ranges": {
            "MPAY_CH03": {"min": 0, "max": 1000000},
            "MPAY_CH10": {"min": 0, "max": 1000000},
            "MPAY_CH11": {"min": 0, "max": 1000000},
        },
        "agent_paused": True,
        "team_paused": True,
    },
    "qqdewa": {
        "label": "QQDEWA",
        "enabled": True,
        "url": "https://bo.indo368cash.com/portal/wallet/withdraw/list",
        "min_amount": 2000000,
        "big_amount": 1000000,
        "big_for_new": True,
        "big_for_optional": True,
        "big_for_manual": True,
        "auto_approve_min_amount": 0,
        "auto_approve_max_amount": 1000000,
        "auto_approve_enabled": True,
        "skip_non_new_auto_approve": False,
        "auto_send_enabled": True,
        "always_send_banks": [],
        "manual_banks": [],  # Banks that require manual bot processing
        # Flexible bank mappings: can be manual, mpay, or other methods
        # Editable via UI or bot_config.json
        "bank_method_map": {
            "bca": "manual", "bni": "manual", "bri": "manual",
            "mandiri": "manual", "dana": "manual", "gopay": "manual",
            "ovo": "manual", "seabank": "manual",
        },
        "teams_gc_map": {"qqdewa": "OP QQDEWA"},
        "allowed_websites": [],
        "channel_amount_ranges": {},
        "agent_paused": True,
        "team_paused": True,
    },
}

SITE_IDS = list(SITE_DEFAULTS.keys())

# Control-only sites: shown in the panel (Open Site + Pause Teams) but the Multi Agent
# never scrapes/sends/approves for them. NOT part of SITE_IDS on purpose, so no workers,
# locks or tickets are ever created for them. Their small config lives in config["control_sites"].
CONTROL_SITES = {}

config = {
    "running": False, "auto_check_reply_enabled": True, "auto_screenshot_enabled": True,
    "auto_reject_enabled": True,
    "sites": json.loads(json.dumps(SITE_DEFAULTS)),  # deep copy, per-site settings live here
}

APPROVAL_KEYWORDS = {"can", "c", "ca", "gas", "process", "pro", "yes", "g", "cab", "proses", "lanjut", "gass"}
AUTO_REJECT_WORDS = {"rej", "reject", "re"}   # the ONLY valid reject forms: "<user> rej|reject|re <remark>"
AUTO_REJECT_DEFAULT_REMARK = "REJECT"
AUTO_REJECT_REMARK_UPPER = True
AUTO_REJECT_REMARK_MAX = 60
REJECT_ONCLICK_MARKER = "withdrawAction(2"
# "all" after a keyword = bulk reply for every pending ticket ("can all", "c all", "ca all", "gas all", ...).
# It is only a filler word: "all" alone is still just chat.
BULK_FILLER_WORDS = {"all"}
WD_APPROVAL_COMBOS = re.compile(r"\b(gas|ok|oke|yes|can|pro|process|lanjut|proses|acc|boleh|cair)\b.*\bwd\b|\bwd\b.*\b(gas|ok|oke|yes|can|pro|process|lanjut|proses|acc|boleh|cair)\b", re.IGNORECASE)
REJECTION_WORDS = {"tidak", "batal", "reject", "rej", "re", "cancel", "cancelled", "waiting", "nggak", "jangan", "cannot", "cant", "don't", "nope", "wait", "hold", "salah", "wrong", "invalid", "ditolak", "tolak", "denied", "latter", "later"}
_UNAMBIGUOUS_REJECTION_WORDS = {"tidak", "batal", "reject", "rej", "cancel", "cancelled", "nggak", "jangan", "ditolak", "tolak", "denied"}
_WEAK_REJECTION_WORDS = {"to"}
# Wait/hold keywords require username + approval word to process (bare "wait" is ignored)
_WAIT_HOLD_KEYWORDS = {"wait", "hold", "later", "latter", "waiting", "tunggu", "nanti", "pending"}
# Words that mean the operator is talking ABOUT themselves / ADDRESSING a person, not approving a ticket.
# e.g. "Me process", "sir john russel process", "@jhon russel arcilla process"
_SELF_REFERENCE_WORDS = {"me", "i", "im", "i'm", "iam", "am", "ill", "i'll", "myself", "saya", "aku", "gue", "gw", "ane",
                         "my", "mine", "we", "us", "our", "u", "ur", "you", "he", "she", "they",
                         "is", "are", "was", "will", "let", "lemme", "checking", "check", "cek", "sedang", "lagi", "mau"}

_ADDRESSING_WORDS = {"sir", "maam", "ma'am", "mam", "madam", "boss", "bos", "bro", "sis", "kak", "pak", "bu", "mas", "mbak", "mba", "bang"}
_NON_USERNAME_PREFIXES = {"i", "you", "he", "she", "we", "they", "it", "this", "that", "who", "what", "which"}

SCREENSHOT_ERROR_MAX_RETRIES = 2
# STRICT: when either name is a SINGLE word (e.g. "SUPRIYADI"), it must match 100% (same letters, case/punctuation ignored).
# No missing/extra letter forgiven and no extra words allowed -> otherwise NO MATCH. Multi-word names keep the normal smart matching.
SINGLE_NAME_EXACT_MATCH = True
NAME_MATCH_THRESHOLD = 0.72  # fuzzy-match ratio (0-1) below which an extracted
                              # bank-account name is treated as NOT matching the
                              # withdrawal's registered holder name -> downgraded
                              # to NO MATCH instead of trusting checker.py's VALID.
REPLY_FAST_WINDOW_SECS       = 300
REPLY_MEDIUM_WINDOW_SECS     = 1800
REPLY_SLOW_GC_EVERY_N        = 3      # chats whose NEWEST pending ticket is past the fast window are only visited every Nth reply pass
PER_SITE_APPROVE_PAUSE       = True   # True: an approval only pauses scraping of ITS OWN site. False = old behaviour (pauses every site)
_reply_pass_counter          = 0
MAX_APPROVED_HISTORY   = 800
MAX_REJECTED_HISTORY   = 800
MAX_RESOLVED_SCREENSHOT_CHECKS = 800
MAX_SENT_TICKETS_HISTORY = 5000
MAINTENANCE_INTERVAL_SECS = 900
SCREENSHOT_CHECK_HARD_TIMEOUT_SECS = 600  # force SS ERROR if a check never resolves
_TEAMS_UI_NOISE_LINES = {"last read", "new messages", "seen"}
# Date divider lines like "Today", "Friday, June 26", "6/26/2026" — must not break the contiguous walk
_TEAMS_DATE_DIVIDER_RE = re.compile(
    r"^(today|yesterday"
    r"|(monday|tuesday|wednesday|thursday|friday|saturday|sunday),?\s*(\w+\s+\d{1,2}(,\s*\d{4})?)?"
    r"|\d{1,2}/\d{1,2}/\d{2,4})$",
    re.IGNORECASE
)

# ═══════════════ SINGLE PLAYWRIGHT EVENT LOOP ═══════════════
_playwright_loop = asyncio.new_event_loop()
def _start_playwright_loop():
    asyncio.set_event_loop(_playwright_loop)
    _playwright_loop.run_forever()

_playwright_loop_thread = threading.Thread(target=_start_playwright_loop, daemon=True, name="PlaywrightLoop")

def _ensure_playwright_loop_running():
    if not _playwright_loop_thread.is_alive():
        try:
            _playwright_loop_thread.start()
            import time as _t; _t.sleep(0.1)
        except RuntimeError: pass
    global teams_page_lock, website_page_locks
    if teams_page_lock is None or not website_page_locks:
        async def _mk_locks(): _create_page_locks()
        try: asyncio.run_coroutine_threadsafe(_mk_locks(), _playwright_loop).result(timeout=5)   # wait until the locks really exist
        except Exception as e: logger.error(f"Could not create page locks: {e}")

# ═══════════════ DEVICE COORDINATION ═══════════════
DEVICE_LOCK_FILE = get_shared_config_path("device_locks.json")
# One mutex for every read-modify-write of device_locks.json. With 2+ devices,
# each worker + its heartbeat thread update this same file; without a mutex one
# device could overwrite another device's lock entry (lost update).
_device_lock_mutex = threading.RLock()
def _with_device_lock(fn):
    import functools
    @functools.wraps(fn)
    def _wrapper(*a, **k):
        with _device_lock_mutex:
            return fn(*a, **k)
    return _wrapper

def _read_device_locks() -> dict:
    """device_locks.json can end up empty/corrupt. That caused thousands of 'Expecting value' warnings and
    left the device locks silently broken (two phones could take the same ticket). An unreadable file now
    just means 'no locks'; the next successful write repairs it."""
    try:
        with open(DEVICE_LOCK_FILE, 'r', encoding='utf-8') as f: raw = f.read()
        if not raw.strip(): return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}

@_with_device_lock
def check_device_available(device_ip: str) -> bool:
    if not device_ip: return False
    try:
        if os.path.exists(DEVICE_LOCK_FILE):
            locks = _read_device_locks()
            if device_ip in locks and locks[device_ip].get('busy'):
                ts_str = locks[device_ip].get('timestamp', '')
                if ts_str:
                    try:
                        lock_time = datetime.datetime.fromisoformat(ts_str)
                        age_secs = (datetime.datetime.now() - lock_time).total_seconds()
                        if age_secs > 45:
                            release_device_lock(device_ip)
                            return True
                    except Exception: pass
                return False
        return True
    except Exception: return True

@_with_device_lock
def mark_device_busy(device_ip: str, task_type: str = "screenshot_check"):
    if not device_ip: return
    try:
        locks = {}
        if os.path.exists(DEVICE_LOCK_FILE):
            locks = _read_device_locks()
        locks[device_ip] = {'busy': True, 'task': task_type, 'timestamp': datetime.datetime.now().isoformat()}
        atomic_json_write(DEVICE_LOCK_FILE, locks)
    except Exception as e: logger.warning(f"⚠️ Failed to mark device busy: {e}")

@_with_device_lock
def release_device_lock(device_ip: str):
    if not device_ip: return
    try:
        locks = {}
        if os.path.exists(DEVICE_LOCK_FILE):
            locks = _read_device_locks()
        if device_ip in locks: del locks[device_ip]
        atomic_json_write(DEVICE_LOCK_FILE, locks)
    except Exception as e: logger.warning(f"⚠️ Failed to release device lock: {e}")

def _is_device_actually_online(device_ip: str, timeout: int = 5) -> bool:
    """Real readiness check via `adb get-state` — a JSON lock file alone can say
    'available' even if the device was never connected."""
    try:
        result = subprocess.run(["adb", "-s", device_ip, "get-state"], capture_output=True, text=True, timeout=timeout)
        return result.returncode == 0 and result.stdout.strip() == "device"
    except Exception as e:
        logger.warning(f"⚠️ ADB liveness check failed for {device_ip}: {e}")
        return False

def run_pw(coro, timeout: float = 120):
    async def _with_timeout(): return await asyncio.wait_for(coro, timeout=timeout)
    fut = asyncio.run_coroutine_threadsafe(_with_timeout(), _playwright_loop)
    try: return fut.result(timeout=timeout + 10)
    except TimeoutError:
        logger.warning(f"⏱️ Playwright op timed out after {timeout}s — cancelling.")
        fut.cancel(); raise
    except (asyncio.CancelledError, concurrent.futures.CancelledError): raise
    except Exception as e:
        logger.error(f"❌ Playwright execution failed: {e}")
        fut.cancel(); raise

# ═══════════════ CHECKER STATE ═══════════════
checker_config = {"device_ip": "", "devices": [], "banks": {"bca": False, "bni": False}, "interbank_targets": ["dana"], "enabled": False}
checker_job_queue    = queue.Queue()
checker_result_queue = queue.Queue()
checker_is_busy      = False   # legacy flag, no longer used
checker_busy_devices: set = set()
_checker_retry_tracker: dict = {}
_checker_worker_threads: dict = {}
# Per-device live state shown in the Global tab (one entry per phone).
_checker_device_info: dict = {}
# Ticket ids currently queued, being checked, or waiting as a result. Prevents a
# resume/reconcile pass from enqueueing the same screenshot check twice.
_checker_job_lock: threading.Lock = threading.Lock()
_checker_active_ticket_ids: set = set()

def _checker_enqueue_job(job: dict) -> bool:
    tid = job.get("ticket_id")
    if not tid:
        return False
    with _checker_job_lock:
        if tid in _checker_active_ticket_ids:
            return False
        _checker_active_ticket_ids.add(tid)
    checker_job_queue.put(job)
    return True

def _checker_active_discard(ticket_id: str) -> None:
    if not ticket_id:
        return
    with _checker_job_lock:
        _checker_active_ticket_ids.discard(ticket_id)

def _requeue_checker_job(job: dict) -> None:
    checker_job_queue.put(job)
    checker_job_queue.task_done()

def _cdev_update(device_ip, **kw):
    with checker_lock:
        info = _checker_device_info.setdefault(device_ip, {
            "online": None, "ticket": "", "username": "", "last_status": "",
            "last_ticket": "", "last_at": 0, "done": 0, "errors": 0})
        info.update(kw)

def _cdev_bump(device_ip, key):
    with checker_lock:
        info = _checker_device_info.setdefault(device_ip, {
            "online": None, "ticket": "", "username": "", "last_status": "",
            "last_ticket": "", "last_at": 0, "done": 0, "errors": 0})
        info[key] = info.get(key, 0) + 1

def _checker_devices():
    """All configured checker devices (ordered, de-duplicated). Falls back to
    the old single device_ip so existing checker_config.json files still work."""
    raw = checker_config.get("devices")
    if not raw:
        raw = [checker_config.get("device_ip")]
    out = []
    for d in raw:
        d = str(d or "").strip()
        if d and d not in out:
            out.append(d)
    return out
checker_lock         = threading.Lock()
_checker_call_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="CheckerCall")
server_instance      = None
_CHECKER_CONFIG_FILE = get_shared_config_path("checker_config.json")
manual_check_results = {}
_manual_check_lock = threading.Lock()

def _normalize_checker_config(cfg: dict) -> dict:
    out = dict(cfg or {})
    devices = out.get("devices")
    if isinstance(devices, str):
        devices = [x.strip() for x in re.split(r"[,\n]+", devices) if x.strip()]
    clean = []
    if isinstance(devices, list):
        for d in devices:
            d = str(d or "").strip()
            if d and d not in clean:
                clean.append(d)
    device_ip = str(out.get("device_ip", "") or "").strip()
    if clean:
        out["devices"] = clean
        out["device_ip"] = clean[0]
    elif device_ip:
        out["devices"] = [device_ip]
        out["device_ip"] = device_ip
    else:
        out["devices"] = clean
        out["device_ip"] = ""
    if "interbank_targets" in out:
        targets = out.get("interbank_targets")
        if isinstance(targets, str):
            targets = [x.strip() for x in re.split(r"[,\n]+", targets) if x.strip()]
        clean_targets = []
        if isinstance(targets, list):
            for t in targets:
                t = str(t or "").lower().strip()
                if t and t not in clean_targets:
                    clean_targets.append(t)
        out["interbank_targets"] = clean_targets
    return out

def load_checker_config():
    global checker_config
    if os.path.exists(_CHECKER_CONFIG_FILE):
        try:
            with open(_CHECKER_CONFIG_FILE, "r", encoding="utf-8") as f: loaded = json.load(f)
            checker_config.update(_normalize_checker_config(loaded))
            if "interbank_targets" not in loaded:
                checker_config["interbank_targets"] = ["dana"]
                save_checker_config()
            if "enabled" not in loaded and checker_config.get("device_ip"): checker_config["enabled"] = True
            logger.info(f"📱 Checker config loaded: device_ip={checker_config.get('device_ip')} enabled={checker_config.get('enabled')}")
        except Exception as e: logger.warning(f"⚠️ Failed to load checker_config.json: {e}")
    else:
        logger.info("ℹ️ No checker_config.json found — checker disabled until configured via UI")

def get_checker_config() -> dict:
    return dict(checker_config)

def save_checker_config() -> bool:
    try:
        atomic_json_write(_CHECKER_CONFIG_FILE, checker_config)
        return True
    except Exception as e:
        logger.warning(f"Could not persist checker_config.json: {e}")
        return False


# ═══════════════ SCRIPT (MPay) LOGIN ═══════════════
# Credentials live in script_login.json (NOT in source) — same pattern as
# checker_config.json. Create that file next to wd_agent.py with:
#   {"email": "...", "password": "..."}
_SCRIPT_LOGIN_FILES = {
    "macantogel": _agent_path("script_login_macantogel.json"),
}

# ═══════════════ SITE (BACKOFFICE) AUTO-LOGIN ═══════════════
# For nekatwin's/macantogel's OWN backoffice login (not script.flxpy.com).
# Create login_nekatwin.json / login_macantogel.json next to wd_agent.py:
#   {"username": "...", "password": "..."}
# ⚠️ CONFIRM the selectors against the real login page (right-click the
# username/password field -> Inspect) — these are best-guess defaults,
# since both sites share the same admin-panel software.
SITE_LOGIN_CONFIG = {
    "macantogel": {
        "login_file": _agent_path("login_macantogel.json"),
        "username_selectors": ['input[name="username"]', 'input[name="email"]', 'input#username', 'input#email', 'input[type="text"]'],
        "password_selectors": ['input[name="password"]', 'input#password', 'input[type="password"]'],
        "submit_selectors": ['button[type="submit"]', 'input[type="submit"]', 'button:has-text("Login")', 'button:has-text("Sign In")'],
    },
}

_site_login_attempted_pages = set()
_site_last_login_ok = {}   # id(page) -> time of the last successful login (cooldown against login loops)

def _load_site_login(site_id: str) -> dict:
    cfg = SITE_LOGIN_CONFIG.get(site_id)
    if not cfg: return {"username": "", "password": ""}
    path = cfg["login_file"]
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {"username": data.get("username", "") or data.get("email", ""), "password": data.get("password", "")}
        except Exception as e:
            logger.warning(f"⚠️ Failed to load {os.path.basename(path)}: {e}")
    else:
        logger.warning(f"⚠️ No {os.path.basename(path)} found next to wd_agent.py — auto-login for '{site_id}' disabled until created.")
    return {"username": "", "password": ""}

async def _find_first_visible(page, selectors, timeout_each=1200):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            await loc.wait_for(state="visible", timeout=timeout_each)
            return loc
        except Exception:
            continue
    return None

async def _ensure_site_logged_in(page, site_id: str) -> bool:
    """Checks if a site's backoffice tab is showing a login form and, if so,
    logs in ONCE using SITE_LOGIN_CONFIG + login_<site>.json. NEVER retries
    automatically after one failed attempt this session — avoids hammering
    the account with bad credentials / risking a lockout. Returns True if
    already logged in or login succeeded."""
    cfg = SITE_LOGIN_CONFIG.get(site_id)
    if not cfg:
        return True  # no auto-login configured for this site

    try:
        current_url = (page.url or "").lower()
    except Exception:
        current_url = ""
    looks_like_login = "login" in current_url or "signin" in current_url or "sign-in" in current_url

    password_field = await _find_first_visible(page, cfg["password_selectors"], timeout_each=1000)
    if not password_field and not looks_like_login:
        return True  # already logged in

    if id(page) in _site_login_attempted_pages:
        logger.warning(f"🔒 [Site Login/{site_id}] Already attempted once this session and still on login page — NOT retrying. Log in manually.")
        return False
    if time.time() - _site_last_login_ok.get(id(page), 0) < 60:
        logger.warning(f"[Site Login/{site_id}] Logged out again within 60s of the last successful login - waiting before trying again (avoids a login loop).")
        return False
    _site_login_attempted_pages.add(id(page))

    creds = _load_site_login(site_id)
    if not creds["username"] or not creds["password"]:
        logger.error(f"🔒 [Site Login/{site_id}] login_{site_id}.json missing/empty — cannot auto-login. Log in manually or create the file.")
        return False

    logger.info(f"🔑 [Site Login/{site_id}] Login form detected — attempting sign-in (single attempt only)...")
    try:
        user_field = await _find_first_visible(page, cfg["username_selectors"], timeout_each=2000)
        password_field = password_field or await _find_first_visible(page, cfg["password_selectors"], timeout_each=2000)
        if not user_field or not password_field:
            logger.error(f"❌ [Site Login/{site_id}] Could not locate username/password fields — update SITE_LOGIN_CONFIG['{site_id}'] selectors to match the real login page.")
            return False

        await user_field.fill(creds["username"])
        await password_field.fill(creds["password"])

        submit_btn = await _find_first_visible(page, cfg["submit_selectors"], timeout_each=2000)
        if submit_btn:
            await submit_btn.click()
        else:
            await password_field.press("Enter")

        await asyncio.sleep(3)

        still_login = await _find_first_visible(page, cfg["password_selectors"], timeout_each=1500)
        new_url = (page.url or "").lower()
        if still_login or "login" in new_url or "signin" in new_url:
            logger.error(f"❌ [Site Login/{site_id}] Still on login page after submit — login failed (wrong credentials or extra step needed). NOT retrying, log in manually.")
            return False

        _site_login_attempted_pages.discard(id(page))   # success: allow a fresh login when the session expires again
        _site_last_login_ok[id(page)] = time.time()
        logger.info(f"✅ [Site Login/{site_id}] Logged in successfully.")
        return True
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"❌ [Site Login/{site_id}] Login attempt failed: {e} — NOT retrying, log in manually.")
        return False

# script.flxpy.com is NOT a site in SITE_DEFAULTS — it's only used as an
# approval TARGET by nekatwin's/macantogel's "SCRIPT" bank_method_map
# entries. Its tab is opened lazily on first use (see
# _get_or_open_script_page below) instead of at bot startup like a real site.
SCRIPT_URL = "https://script.flxpy.com/trx/withdrawals"

# Retry tuning for script.flxpy.com approvals (nekatwin/macantogel SCRIPT
# method). A failure here — stale DOM, slow render, a dropped session —
# gets a few full retries (refresh + re-login-if-needed + redo the steps)
# before giving up, instead of failing on the first hiccup.
SCRIPT_APPROVE_MAX_RETRIES = 3
SCRIPT_APPROVE_RETRY_DELAY_SECS = 3

# ═══════════════ SECONDARY CHROME PROFILES (isolated script.flxpy.com sessions) ═══════════════
# Sites listed here get their own SEPARATE Chrome process + profile + CDP
# port for script.flxpy.com, so logging in as their account never kicks out
# another site's script.flxpy.com session (which shares cookies would do).
# A site NOT listed here (e.g. nekatwin) keeps using the main bot browser.
SECONDARY_CHROME_PROFILES = {
    "macantogel": {
        "port": 9226,
        "user_data_dir": os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "MACAN_AUTO_WD", "ChromeProfile_macantogel_script"),
    },
}
for _prof in SECONDARY_CHROME_PROFILES.values():
    os.makedirs(_prof["user_data_dir"], exist_ok=True)

# ═══════════════ SITES THAT LIVE IN THEIR OWN CHROME (separate login/profile/port) ═══════════════
# A site listed here is NOT opened in the main bot Chrome. It gets its own Chrome process + profile + CDP
# port, so two accounts of the same system (e.g. Mystic and Persikwin) never share cookies/logins.
# First start: Chrome opens with an empty profile -> log in to Persikwin ONCE there; it is remembered.
SITE_CHROME_PROFILES = {}
for _prof in SITE_CHROME_PROFILES.values():
    os.makedirs(_prof["user_data_dir"], exist_ok=True)

_site_browsers: dict = {}     # site_id -> connected Playwright Browser (own Chrome)

def _open_site_chrome(site_id: str):
    prof = SITE_CHROME_PROFILES.get(site_id)
    if not prof or is_port_in_use(prof["port"]): return
    if not CHROME_PATH or not os.path.exists(CHROME_PATH):
        logger.error(f"❌ [{site_id}] Google Chrome not found — cannot open its own Chrome profile.")
        return
    try:
        creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.Popen([
            CHROME_PATH, f"--remote-debugging-port={prof['port']}", f"--user-data-dir={prof['user_data_dir']}",
            "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding", "--disable-hang-monitor", "--no-first-run",
            "--no-default-browser-check", site_cfg(site_id)["url"]
        ], creationflags=creation_flag)
        time.sleep(5)
    except Exception as e:
        logger.error(f"❌ [{site_id}] Failed to launch its own Chrome: {e}")

async def _ensure_site_context(site_id: str, default_context):
    """Browser context a site's tab must live in: its own Chrome if it has a profile, else the main one."""
    prof = SITE_CHROME_PROFILES.get(site_id)
    if not prof: return default_context
    br = _site_browsers.get(site_id)
    try:
        if br is not None and br.is_connected(): return br.contexts[0]
    except Exception: pass
    if _playwright_instance is None: return default_context
    await asyncio.get_running_loop().run_in_executor(None, _open_site_chrome, site_id)
    br = await _playwright_instance.chromium.connect_over_cdp(f"http://localhost:{prof['port']}")
    _site_browsers[site_id] = br
    await asyncio.sleep(1)
    return br.contexts[0]

_secondary_browsers: dict = {}      # owner_site -> connected Playwright Browser
_secondary_playwrights: dict = {}   # owner_site -> playwright instance (keeps it alive)
_secondary_pages: dict = {}         # owner_site -> cached script.flxpy.com page
_secondary_lock = threading.Lock()

def _open_secondary_chrome(owner_site: str):
    prof = SECONDARY_CHROME_PROFILES.get(owner_site)
    if not prof: return
    if is_port_in_use(prof["port"]): return
    if not CHROME_PATH or not os.path.exists(CHROME_PATH):
        logger.error(f"❌ [Script/{owner_site}] Google Chrome not found — cannot open secondary browser.")
        return
    try:
        creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        chrome_args = [
            CHROME_PATH, f"--remote-debugging-port={prof['port']}", f"--user-data-dir={prof['user_data_dir']}",
            "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding", "--disable-hang-monitor", "--no-first-run",
            "--no-default-browser-check", SCRIPT_URL
        ]
        subprocess.Popen(chrome_args, creationflags=creation_flag)
        time.sleep(4)
    except Exception as e:
        logger.error(f"❌ [Script/{owner_site}] Failed to launch secondary Chrome: {e}")

async def _get_secondary_context(owner_site: str):
    prof = SECONDARY_CHROME_PROFILES.get(owner_site)
    if not prof:
        return None
    existing = _secondary_browsers.get(owner_site)
    if existing is not None:
        try:
            if existing.is_connected():
                return existing.contexts[0]
        except Exception:
            pass
    _open_secondary_chrome(owner_site)
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.connect_over_cdp(f"http://localhost:{prof['port']}")
        _secondary_playwrights[owner_site] = pw
        _secondary_browsers[owner_site] = browser
        await asyncio.sleep(1)
        return browser.contexts[0]
    except Exception as e:
        logger.error(f"❌ [Script/{owner_site}] Failed to connect to secondary Chrome on port {prof['port']}: {e}")
        return None

def _load_script_login(owner_site: str = "nekatwin") -> dict:
    path = _SCRIPT_LOGIN_FILES.get(owner_site, _SCRIPT_LOGIN_FILES["nekatwin"])
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {"email": data.get("email", ""), "password": data.get("password", "")}
        except Exception as e:
            logger.warning(f"⚠️ Failed to load {os.path.basename(path)}: {e}")
    else:
        logger.warning(f"⚠️ No {os.path.basename(path)} found next to wd_agent.py — script.flxpy.com auto-login for '{owner_site}' disabled until created.")
    return {"email": "", "password": ""}
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          
# Tracks pages we've already attempted a login on, so a failed attempt is
# NEVER retried automatically within the same browser session — a repeat
# submit on bad/expired creds risks a lockout/rate-limit on the account.
_script_login_attempted_pages = set()

async def _ensure_script_logged_in(page, owner_site: str = "nekatwin") -> bool:
    """Checks if the 'script' (MPay) tab is showing the login form and, if
    so, logs in ONCE using script_login.json. Returns True if already
    logged in or login succeeded, False if login was needed but failed
    (or wasn't attempted because it already failed once this session)."""
    try:
        has_login_form = await asyncio.wait_for(
            page.evaluate("() => !!document.querySelector('input#email') && !!document.querySelector('input#password')"),
            timeout=5
        )
    except Exception:
        return True  # can't tell — don't block the caller on an uncertain check

    if not has_login_form:
        return True  # already logged in

    if id(page) in _script_login_attempted_pages:
        logger.warning(f"🔒 [Script Login/{owner_site}] Already attempted once this session and still on login page — NOT retrying. Log in manually.")
        return False
    _script_login_attempted_pages.add(id(page))

    creds = _load_script_login(owner_site)
    if not creds["email"] or not creds["password"]:
        logger.error(f"🔒 [Script Login/{owner_site}] script_login_{owner_site}.json missing/empty — cannot auto-login. Log in manually or create the file.")
        return False

    logger.info(f"🔑 [Script Login/{owner_site}] Login form detected on script.flxpy.com — attempting sign-in (single attempt only)...")
    try:
        await page.fill("input#email", creds["email"])
        await page.fill("input#password", creds["password"])
        await page.click("button[type='submit']")
        await asyncio.sleep(2.5)
        still_login = await asyncio.wait_for(
            page.evaluate("() => !!document.querySelector('input#email') && !!document.querySelector('input#password')"),
            timeout=5
        )
        if still_login:
            logger.error("❌ [Script Login] Still on login page after submit — login failed (wrong credentials or extra step needed). NOT retrying, log in manually.")
            return False
        _script_login_attempted_pages.discard(id(page))   # success: allow a fresh login if the session expires later
        logger.info("✅ [Script Login] Logged in successfully.")
        return True
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"❌ [Script Login] Login attempt failed: {e} — NOT retrying, log in manually.")
        return False
    
def update_checker_config(cfg):
    global checker_config
    checker_config.update(_normalize_checker_config({**checker_config, **(cfg or {})}))
    save_checker_config()
    logger.info(f"Checker config updated: enabled={checker_config.get('enabled')} devices={_checker_devices()}")
    _requeue_unfinished_screenshot_checks("checker config updated")
def is_checker_busy(): return bool(checker_busy_devices)
def get_checker_device_states():
    with checker_lock: busy = set(checker_busy_devices)
    with checker_lock: info = {k: dict(v) for k, v in _checker_device_info.items()}
    out = []
    for d in _checker_devices():
        i = info.get(d, {})
        out.append({"device": d, "busy": d in busy, "online": i.get("online"),
                    "ticket": i.get("ticket", ""), "username": i.get("username", ""),
                    "last_status": i.get("last_status", ""), "last_ticket": i.get("last_ticket", ""),
                    "last_at": i.get("last_at", 0), "done": i.get("done", 0), "errors": i.get("errors", 0)})
    return out
def get_checker_queue_count(): return checker_job_queue.qsize()

_EWALLET_BANKS_FOR_PHONE_NORMALIZE = {"dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku"}
def normalize_id_phone(number: str) -> str:
    digits = re.sub(r"\D", "", number or "")
    if digits.startswith("62"): return "0" + digits[2:]
    return digits

def extract_account_number(bank_str: str, bank_name: str = "") -> str:
    if not bank_str: return ""
    nums = re.findall(r"\d{5,}", bank_str)
    number = nums[0] if nums else ""
    if bank_name.lower() in _EWALLET_BANKS_FOR_PHONE_NORMALIZE: number = normalize_id_phone(number)
    return number

# ═══════════════ GLOBAL STATE ═══════════════
sent_tickets_global       = set()
approved_tickets_global   = {}
pending_approvals         = {}
rejected_tickets_global   = {}
pending_screenshot_checks = {}
loop_count_global         = 0

from collections import OrderedDict

class _OrderedSet:
    """Set that remembers insertion order so trimming drops the OLDEST."""
    def __init__(self):
        self._d = OrderedDict()
    def add(self, x):
        self._d[x] = None
        self._d.move_to_end(x)
    def discard(self, x):
        self._d.pop(x, None)
    def __contains__(self, x):
        return x in self._d
    def __iter__(self):
        return iter(list(self._d))
    def __len__(self):
        return len(self._d)
    def trim(self, keep):
        while len(self._d) > keep:
            self._d.popitem(last=False)

processed_reply_hashes    = _OrderedSet()
batch_counter             = 0
queued_tickets_global: set  = set()
sent_usernames_global: dict = {}

MYSTIC_BIG_AMOUNT = 1_000_000   # fixed BIG-A threshold for mystic (replaces the site Min Amount setting)
TICKET_TAG_DIGITS = 4   # how many trailing characters of the ticket id go in the Teams message (3 or 4)

def _with_ticket_tag(message: str, raw_ticket_id) -> str:
    """Append ' #<last N of ticket id>' so every Teams message is unique per ticket,
    e.g. 'asdf123 can Withdraw ? #9456'. A returning user's new ticket therefore never
    looks like (or gets matched to) the reply of their previous ticket."""
    t = re.sub(r"[^0-9A-Za-z]", "", str(raw_ticket_id or ""))
    return f"{message} #{t[-TICKET_TAG_DIGITS:]}" if t else message

_TAG_SHORT = {"FIRST WITHDRAWAL": "NEW", "OPTIONAL BANK": "OPT", "BIG AMOUNT": "BIG-A",
              "MANUAL PROCESS": "MANUAL", "AUTO APPROVE": "AUTO"}

def _short_tags(tags):
    """Short labels for the Teams message only (routing still uses the full tag names)."""
    return [_TAG_SHORT.get(t, t) for t in tags]

def _release_username(username, ticket_id=None):
    """Drop the username lock. If ticket_id is given, only drop it when the lock
    belongs to THAT ticket, so resolving an OLD ticket can never free/clear the lock
    of a NEWER ticket from the same user. Caller must hold state_lock."""
    if not username: return
    cur = sent_usernames_global.get(username)
    if cur is None: return
    if ticket_id is None or cur == ticket_id:
        sent_usernames_global.pop(username, None)

def _username_lock_snapshot():
    """Usernames that REALLY have an unresolved ticket (still waiting in Teams / queued).
    A lock whose ticket was already approved/rejected/removed is stale -> healed here, so a
    returning user with a NEW ticket id is always sent to Teams again.
    Caller must hold state_lock."""
    live = set()
    for uname, tid in list(sent_usernames_global.items()):
        if tid in pending_approvals or tid in queued_tickets_global:
            live.add(uname)
        else:
            sent_usernames_global.pop(uname, None)
    return live
ticket_sent_time: dict      = {}
new_tickets_event           = threading.Event()
gc_ticket_send_order: dict  = {}

teams_page_lock: asyncio.Lock = None
_teams_lock_owner = ""      # who currently holds the Teams lock (for diagnostics)
_teams_lock_since = 0.0
def _teams_lock_taken(who: str):
    global _teams_lock_owner, _teams_lock_since
    _teams_lock_owner, _teams_lock_since = who, time.monotonic()
def _teams_lock_holder() -> str:
    if not _teams_lock_owner: return "unknown"
    return f"{_teams_lock_owner} for {time.monotonic() - _teams_lock_since:.0f}s"
website_page_locks: dict = {}   # site_id -> asyncio.Lock
def _create_page_locks():
    global teams_page_lock, website_page_locks
    if teams_page_lock is None:
        teams_page_lock = asyncio.Lock()
    for sid in SITE_IDS:                      # never replace locks that already exist / are held
        website_page_locks.setdefault(sid, asyncio.Lock())

def _get_active_page(site_id: str):
    """Fetch another site's currently-open Playwright page from the running
    bot session, if any — used by approve flows that need to act on a
    DIFFERENT site's tab than the one their own ticket belongs to (e.g.
    nekatwin's 'script' bank-method tickets get approved on
    script.flxpy.com, not nekatwin's own site)."""
    with _session_state_lock:
        return _active_website_pages.get(site_id)

async def _open_script_page(context, owner_site: str = "nekatwin"):
    """Opens (or reuses, if already present in this Chrome window) the
    script.flxpy.com tab for a given owning site's credentials. NOTE: the
    same Chrome profile/cookie jar is used for every 'script_*' tab — if two
    different owner_site accounts are logged in around the same time, the
    later login may invalidate the earlier one's session (shared domain
    cookies). Only safe if nekatwin's and macantogel's SCRIPT approvals
    don't need to run concurrently."""
    url_key = SCRIPT_URL.split("?")[0].rstrip("/").split("://", 1)[-1]
    for pg in context.pages:
        try:
            if url_key in (pg.url or ""):
                _install_dialog_autoaccept(pg)
                await _ensure_script_logged_in(pg, owner_site)
                return pg
        except Exception:
            pass
    pg = await context.new_page()
    await pg.goto(SCRIPT_URL, timeout=30000)
    await asyncio.sleep(2)
    _install_dialog_autoaccept(pg)
    await _ensure_script_logged_in(pg, owner_site)
    return pg

async def _get_or_open_script_page(owner_site: str = "nekatwin"):
    """Returns the cached script.flxpy.com page for this owner_site if one's
    already open this session, otherwise opens it fresh and caches it under
    'script_<owner_site>' so repeated approvals reuse the same tab.

    If owner_site has an entry in SECONDARY_CHROME_PROFILES, this uses a
    completely separate Chrome process/profile so its script.flxpy.com login
    never shares cookies with another site's script.flxpy.com session."""
    cache_key = f"script_{owner_site}"

    if owner_site in SECONDARY_CHROME_PROFILES:
        with _secondary_lock:
            page = _secondary_pages.get(owner_site)
        if page is not None and not page.is_closed():
            return page
        context = await _get_secondary_context(owner_site)
        if context is None:
            logger.error(f"❌ [Script/{owner_site}] Cannot open script.flxpy.com — secondary browser unavailable.")
            return None
        try:
            page = await _open_script_page(context, owner_site)
        except Exception as e:
            logger.error(f"❌ [Script/{owner_site}] Failed to open script.flxpy.com tab (secondary browser): {e}")
            return None
        with _secondary_lock:
            _secondary_pages[owner_site] = page
            website_page_locks.setdefault(cache_key, asyncio.Lock())
        return page

    with _session_state_lock:
        page = _active_website_pages.get(cache_key)
        context = _active_browser_context
    if page is not None and not page.is_closed():
        return page
    if context is None:
        logger.error(f"❌ [Script/{owner_site}] Cannot open script.flxpy.com — bot/browser not running.")
        return None
    try:
        page = await _open_script_page(context, owner_site)
    except Exception as e:
        logger.error(f"❌ [Script/{owner_site}] Failed to open script.flxpy.com tab: {e}")
        return None
    with _session_state_lock:
        _active_website_pages[cache_key] = page
        website_page_locks.setdefault(cache_key, asyncio.Lock())
    return page

# Tracks the CURRENTLY RUNNING browser session so a site toggled ON mid-session
# can get its tab + scraper thread spun up live, without restarting the bot.
_session_state_lock = threading.Lock()
_active_website_pages: dict = {}          # site_id -> page (same dict object every worker holds)
_active_teams_page = None
_active_session_stop_event: threading.Event = None
_active_scraper_threads: dict = {}        # site_id -> Thread
_active_browser_context = None

state_lock                  = threading.Lock()
screenshot_lock             = threading.Lock()
processed_reply_hashes_lock = threading.Lock()

# Reply-reader helpers: skip unchanged GC scans + log-once dedupe
_gc_scan_signature: dict = {}      # gc_name -> (signature, monotonic_ts)
_logged_once: set = set()
REPLY_FORCE_RESCAN_SECS = 60       # re-scan even if the DOM is unchanged, as a safety net
send_queue    = queue.Queue()
approve_queue = queue.Queue()
_warned_stuck: set = set()
bot_stop_event  = threading.Event()
bot_thread      = None
browser_global       = None
_playwright_instance = None
_worker_heartbeats: dict = {}
_WORKER_TIMEOUT_SECS     = 180
class _CountingFlag:
    """Like threading.Event but counts: 2 sites approving at once -> still 'set' until BOTH finish.
    Site-aware: set("mystic") only blocks callers that ask is_set("mystic"). set() with no site (the
    shared script page) blocks everyone, and is_set() with no site means "is ANY approval running"."""
    def __init__(self): self._n = 0; self._by = {}; self._m = threading.Lock()
    def set(self, site=None):
        with self._m:
            if site is None: self._n += 1
            else: self._by[site] = self._by.get(site, 0) + 1
    def clear(self, site=None):
        with self._m:
            if site is None: self._n = max(0, self._n - 1)
            else:
                c = self._by.get(site, 0) - 1
                if c > 0: self._by[site] = c
                else: self._by.pop(site, None)
    def is_set(self, site=None):
        if self._n > 0: return True
        if site is None or not PER_SITE_APPROVE_PAUSE: return bool(self._by)
        return self._by.get(site, 0) > 0
is_approving_flag        = _CountingFlag()

checker_waiting_devices: set = set()
_checker_waiting_lock = threading.Lock()
def mark_checker_waiting(device_ip: str):
    if not device_ip: return
    with _checker_waiting_lock: checker_waiting_devices.add(device_ip)
def clear_checker_waiting(device_ip: str):
    if not device_ip: return
    with _checker_waiting_lock: checker_waiting_devices.discard(device_ip)
def is_checker_waiting(device_ip: str) -> bool:
    with _checker_waiting_lock: return device_ip in checker_waiting_devices

def _trim_history_dict(d: dict, max_size: int, pinned=None) -> int:
    excess = len(d) - max_size
    if excess <= 0: return 0
    pinned = pinned or ()
    removable = [k for k in d if k not in pinned]
    for k in removable[:excess]: d.pop(k, None)
    return min(excess, len(removable))

def _trim_sent_tickets(max_size: int) -> int:
    """sent_tickets_global is a set (no insertion order), so trim by dropping
    entries that no longer have an active timestamp — those are the
    resolved/oldest ones."""
    excess = len(sent_tickets_global) - max_size
    if excess <= 0: return 0
    droppable = [t for t in sent_tickets_global if t not in ticket_sent_time]
    to_drop = droppable[:excess]
    for t in to_drop: sent_tickets_global.discard(t)
    return len(to_drop)

def _maintenance_worker(stop_event: threading.Event):
    logger.info("🧹 [Maintenance] Worker started (15-min cleanup).")
    while not stop_event.wait(MAINTENANCE_INTERVAL_SECS):
        try:
            with _approval_retry_lock:
                _pinned_verify = set(_approval_retry_jobs)
            with state_lock:
                dropped_a = _trim_history_dict(approved_tickets_global, MAX_APPROVED_HISTORY, _pinned_verify)
                dropped_r = _trim_history_dict(rejected_tickets_global, MAX_REJECTED_HISTORY)
                dropped_s = _trim_sent_tickets(MAX_SENT_TICKETS_HISTORY)
            if dropped_a or dropped_r:
                save_approved(); save_rejected()
                logger.info(f"🧹 [Maintenance] Trimmed history: approved -{dropped_a}, rejected -{dropped_r}")
            if dropped_s:
                save_tickets()
                logger.info(f"🧹 [Maintenance] Trimmed sent_tickets: -{dropped_s}")
            with state_lock:
                _still_pending = set(pending_approvals.keys())   # never trim the SS result of a ticket still waiting
            with screenshot_lock:
                resolved_ids = [tid for tid, info in pending_screenshot_checks.items() if info.get("remark_filled") and tid not in _still_pending]
                dropped_ss = 0
                if len(resolved_ids) > MAX_RESOLVED_SCREENSHOT_CHECKS:
                    resolved_ids.sort(key=lambda t: pending_screenshot_checks[t].get("created_at", ""))
                    excess = len(resolved_ids) - MAX_RESOLVED_SCREENSHOT_CHECKS
                    for tid in resolved_ids[:excess]:
                        pending_screenshot_checks.pop(tid, None); dropped_ss += 1
            if dropped_ss:
                save_screenshot_pending()
                logger.info(f"🧹 [Maintenance] Trimmed {dropped_ss} resolved screenshot check(s)")
        except Exception as e:
            logger.warning(f"⚠️ [Maintenance] Cleanup error: {e}")
    logger.info("🧹 [Maintenance] Worker stopped.")

def _heartbeat(name: str): _worker_heartbeats[name] = time.monotonic()

def _is_browser_closed_error(e: Exception) -> bool:
    s = str(e).lower(); type_name = type(e).__name__.lower()
    return ("target page, context or browser has been closed" in s or "browser has been closed" in s or
            "targetclosederror" in s or "target closed" in s or "connection closed" in s or
            "targetclosederror" in type_name or "browserclosederror" in type_name or
            (hasattr(e, '__cause__') and e.__cause__ is not None and _is_browser_closed_error(e.__cause__)))

def _ns_ticket(site_id: str, raw_id: str) -> str:
    """Namespace a raw site ticket number so two sites using the same raw
    numbering (e.g. both 'W123...') never collide in pending_approvals /
    sent_tickets_global / etc."""
    return f"{site_id}:{raw_id}"

def _split_ticket(ticket_id: str):
    """Returns (site_id, raw_id). Falls back to (first site id, ticket_id)
    for any legacy un-namespaced ticket still on disk from before this change."""
    if ":" in ticket_id:
        site_id, raw_id = ticket_id.split(":", 1)
        if site_id in SITE_IDS: return site_id, raw_id
    return (SITE_IDS[0] if SITE_IDS else "default"), ticket_id

class _NeedsReconnect(Exception): pass

def request_browser_reconnect(reason=""):
    """Ask run_bot() to tear down this session and reconnect to Chrome (same as its
    own crash-recovery path). Safe to call from any thread, repeatedly."""
    with _session_state_lock:
        ev = _active_session_stop_event
    if ev is not None and not ev.is_set():
        logger.warning(f"🔁 Browser connection lost ({reason[:80]}) — reconnecting the session automatically...")
        ev.set()
        return True
    return False
class _RateLimited(Exception): pass

def _should_stop() -> bool: return bot_stop_event.is_set()
def _is_paused() -> bool: return not config.get("running", True)
def _wait_if_paused(check_interval: float = 0.5) -> bool:
    while _is_paused():
        if _should_stop(): return True
        time.sleep(check_interval)
    return _should_stop()

# ═══════════════ UTILITY FUNCTIONS ═══════════════
def atomic_json_write(filepath, data):
    dir_name = os.path.dirname(os.path.abspath(filepath)) or "."
    os.makedirs(dir_name, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=dir_name, delete=False, encoding="utf-8", suffix=".tmp") as f:
            json.dump(data, f, indent=2); temp_path = f.name
        try: os.replace(temp_path, filepath)
        except OSError:
            import shutil
            try: shutil.move(temp_path, filepath)
            except Exception:
                if os.path.exists(filepath): os.remove(filepath)
                shutil.copy2(temp_path, filepath); os.remove(temp_path)
            temp_path = None
    except Exception as e: logger.error(f"Failed to atomic write {filepath}: {e}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try: os.remove(temp_path)
            except Exception: pass

def fuzzy_match(a: str, b: str) -> float:
    a, b = a.lower().strip(), b.lower().strip()
    return SequenceMatcher(None, a, b).ratio()

# ── Name-check helpers (ordered matching) ──
def _norm_name(s: str) -> str:
    """Lowercase; every character except a-z, 0-9 and '*' becomes a space.
    's.arman' -> 's arman', "o'brien" -> 'o brien'."""
    import unicodedata
    s = re.sub(r"optional\s*bank", "", (s or "").lower())      # site badge, never part of a name
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))  # José -> jose
    s = re.sub(r"['\u2019\u2018\u02bc`\u00b4]", "", s)        # apostrophes JOIN: d'arc -> darc, o'brien -> obrien
    return re.sub(r"[^a-z0-9*]+", " ", s).strip()                # everything else (. - , / ( ) _) = space

def _name_word_eq(a: str, b: str) -> bool:
    """Same word, or differs by exactly ONE missing/extra character
    (the shorter word must be >= 4 letters): 'arman' ~ 'rman', 'muhammad' ~ 'muhamad'.
    A substituted CONSONANT (budi vs rudi) is NOT a match."""
    if a == b: return True
    if len(a) == len(b):
        # Spelling variants: only VOWELS differ (nasrullah ~ nasrollah ~ nasrulloh, muhammad ~ mohammad).
        # Words of 5-7 letters may differ in 1 vowel, 8+ letters in 2. Consonants must be identical.
        if len(a) < 5: return False
        diffs = [(x, y) for x, y in zip(a, b) if x != y]
        return bool(diffs) and len(diffs) <= (2 if len(a) >= 8 else 1) and all(x in "aeiou" and y in "aeiou" for x, y in diffs)
    if abs(len(a) - len(b)) != 1: return False
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    if len(short) < 4: return False
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))

def _is_initial_of(a: str, b: str) -> bool:
    """'s' is an initial of 'saragih' (single letter abbreviation)."""
    return len(a) == 1 and a.isalpha() and len(b) > 1 and b.startswith(a)

def _words_in_order(short: list, long_: list) -> bool:
    """Every word of `short` must be found in `long_`, in the SAME order.
    - a single letter is an initial ('s' ~ 'saragih')
    - in names of 2+ words the LAST word may be cut off by the bank: 3+ letters that start the other name's last
      word ('arc' ~ 'arcilla'). Earlier words must match in full.
    At least one FULL word must match, so a name made only of initials never passes."""
    ptr, full = 0, 0
    last_s, last_l = len(short) - 1, len(long_) - 1
    multi = len(short) >= 2          # cut-off rule needs another word to anchor on
    for k, w in enumerate(short):
        for i in range(ptr, len(long_)):
            x = long_[i]
            if _name_word_eq(w, x):
                full += 1; ptr = i + 1; break
            if multi and k == last_s and len(w) >= 3 and len(x) > len(w) and x.startswith(w):      # w is cut off
                full += 1; ptr = i + 1; break
            if multi and k == last_s and i == last_l and len(x) >= 3 and len(w) > len(x) and w.startswith(x):  # x is cut off
                full += 1; ptr = i + 1; break
            if _is_initial_of(w, x) or _is_initial_of(x, w):
                ptr = i + 1; break
        else:
            return False
    return full >= 1

def _joined_covered_by_words(joined: str, words: list) -> bool:
    """For names written WITHOUT spaces ('budisantoso'): can the no-space string be spelled by
    `words` taken in order? Extra words may be skipped; each used word may be missing one
    letter. 'budisantoso' ~ ['budi','santoso','wijaya'], 'budiwijaya' ~ same."""
    memo = {}
    def go(pos, wi):
        if pos == len(joined): return True
        key = (pos, wi)
        if key in memo: return memo[key]
        res = False
        for j in range(wi, len(words)):
            w = words[j]
            for L in (len(w), len(w) - 1):          # exact, or word missing one letter (the reverse direction covers an extra letter)
                if L <= 0 or pos + L > len(joined): continue
                if _name_word_eq(joined[pos:pos + L], w) and go(pos + L, j + 1):
                    res = True; break
            if res: break
        memo[key] = res
        return res
    return bool(joined) and go(0, 0)
# ═══════════════ SMART NAME MATCHING (From Old Single-Site Code) ═══════════════
_BNI_EWALLET_BANKS = {"dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku"}

def masked_word_matches_real(masked_word: str, real_word: str) -> bool:
    masked_lower, real_lower = masked_word.lower(), real_word.lower()
    visible = masked_lower.rstrip("x").rstrip("*") # Handle both X and * masking
    if not visible or not real_lower:
        return False
    if real_lower.startswith(visible) and len(real_lower) >= len(masked_lower):
        return True
    if visible in real_lower and len(real_lower) >= len(masked_lower):
        return True
    return False

def is_masked_name(name: str) -> bool:
    for word in name.upper().split():
        if re.match(r"^[A-Z]*[^X][X*]{2,}$", word) or re.match(r"^[A-Z]{3,}[X*]{1,}$", word):
            return True
    return False

def match_masked_to_real(masked_name: str, real_name: str) -> bool:
    masked_name = _norm_name(masked_name); real_name = _norm_name(real_name)
    masked_words = [w.replace("*", "X") for w in masked_name.upper().split()]
    real_words   = real_name.split()
    if not masked_words or not real_words:
        return False
    
    # Words must appear in the SAME ORDER as on the ticket
    matched, ptr = 0, 0
    for mw in masked_words:
        for i in range(ptr, len(real_words)):
            rw = real_words[i]
            if masked_word_matches_real(mw, rw) or ("X" not in mw and (_name_word_eq(mw.lower(), rw) or _is_initial_of(mw.lower(), rw))):
                matched += 1
                ptr = i + 1
                break
    
    if len(masked_words) > 0 and (matched / len(masked_words)) >= 0.8:
        return True
        
    # Fallback: concatenated match
    real_concat = real_name.lower().replace(" ", "")
    pos, concat_matched = 0, 0
    for mw in masked_words:
        visible = mw.lower().rstrip("x").rstrip("*")
        if not visible:
            continue
        idx = real_concat.find(visible, pos)
        if idx != -1:
            concat_matched += 1
            pos = idx + len(visible)
        else:
            for start in range(pos, len(real_concat)):
                chunk = real_concat[start: start + len(visible)]
                if fuzzy_match(visible, chunk) >= 0.85:
                    concat_matched += 1
                    pos = start + len(visible)
                    break
                    
    if len(masked_words) > 0 and (concat_matched / len(masked_words)) >= 0.8:
        return True
    return False

def _shows_all_words(extracted_name: str, real_name: str) -> bool:
    """For registered names of 3+ words: the phone must show part of EVERY word, in order.
    Words may be joined together; the last one may be cut off (3+ letters). Shorter names pass."""
    tokens = _norm_name(extracted_name).split()
    words = _norm_name(real_name).split()
    if len(words) < 3: return True
    def go(t, pos, w):
        if w == len(words): return True
        if t == len(tokens): return False
        word, rest = words[w], tokens[t][pos:]
        if pos == 0 and ("*" in rest or is_masked_name(rest) or _is_initial_of(rest, word)):
            if (_is_initial_of(rest, word) or _bni_ewallet_word_matches(rest, word)
                    or masked_word_matches_real(rest.replace("*", "X"), word)) and go(t + 1, 0, w + 1):
                return True
        for size in range(1, len(rest) + 1):
            piece = rest[:size]
            cut_off = w == len(words) - 1 and size == len(rest) and size >= 3 and word.startswith(piece)
            if _name_word_eq(piece, word) or cut_off:
                if go(t + 1, 0, w + 1) if size == len(rest) else go(t, pos + size, w + 1):
                    return True
        return pos == 0 and go(t + 1, 0, w)     # an extra word on the phone
    return go(0, 0, 0)

def name_matches(extracted_name: str, bank_holder_name: str, threshold: float = 0.95) -> bool:
    return (_loose_name_matches(extracted_name, bank_holder_name, threshold)
            and _shows_all_words(extracted_name, bank_holder_name))

def _loose_name_matches(extracted_name: str, bank_holder_name: str, threshold: float = 0.95) -> bool:
    """VALID rules: punctuation ignored ('s.arman' == 's arman'), word ORDER must match
    ('santoso budi' != 'budi santoso'), one missing/extra letter per word is OK
    ('arman' ~ 'rman'). Extra words on either side are OK as long as the shorter name's
    words all appear in order. `threshold` is kept only for backward compatibility."""
    if not extracted_name or not bank_holder_name:
        return False
    ew = _norm_name(extracted_name).split()
    bw = _norm_name(bank_holder_name).split()
    if not ew or not bw:
        return False
    if "".join(ew) == "".join(bw):                    # s.arman == s arman == sarman
        return True
    # Phone name joined and cut off at the end: 'MUHAMMAD RAYHANRIZA' ~ 'muhammad rayhan rizada'.
    # Every word before the last must be complete, plus at least 3 letters of the last one.
    joined = "".join(ew)
    if len(bw) >= 2 and "".join(bw).startswith(joined) and len(joined) >= len("".join(bw[:-1])) + 3:
        return True
    # Single-word name on either side: only an exact match (handled just above) counts.
    if SINGLE_NAME_EXACT_MATCH and (len(ew) == 1 or len(bw) == 1) and not ("*" in extracted_name or is_masked_name(extracted_name)):
        return False
    short, long_ = (ew, bw) if len(ew) <= len(bw) else (bw, ew)
    if _words_in_order(short, long_):
        return True
    # Names written without spaces (budisantoso) on either side
    if _joined_covered_by_words("".join(ew), bw) or _joined_covered_by_words("".join(bw), ew):
        return True
    # Masked names (BU** SA*****, BUDI SAXXXXX)
    if "*" in extracted_name or is_masked_name(extracted_name):
        return match_masked_to_real(extracted_name, bank_holder_name)
    return False

def _bni_ewallet_mask_regex(word: str):
    """Compile a masked word into a regex against ONE real word, or None if the word isn't masked.
    Visible letters must match in position (start / middle / end); each masked run hides >= 1 char.
      'ri**n'   -> ^ri.+n$        'b**i' -> ^b.+i$
      'saxxxxx' -> ^sa.+$         ('x' only counts as a mask when it is a trailing run of 2+)
      'xxxx' / '****' (nothing visible) -> never matches."""
    w = word.lower()
    if "*" in w:
        pieces = re.split(r"\*+", w)
    else:
        m = re.match(r"^([a-z0-9]*?)(x{2,})$", w)
        if not m:
            return None
        pieces = [m.group(1), ""]
    if not any(pieces):
        return re.compile(r"(?!)")
    return re.compile("^" + ".+".join(re.escape(p) for p in pieces) + "$")

def _bni_ewallet_word_matches(masked_word: str, real_word: str) -> bool:
    rx = _bni_ewallet_mask_regex(masked_word)
    if rx is not None:
        return bool(rx.match(real_word.lower()))
    return _name_word_eq(masked_word.lower(), real_word.lower()) or _is_initial_of(masked_word.lower(), real_word.lower())

# ── E-wallet masked-name SHAPE check ──
# GoPay / DANA / OVO etc. show a masked holder name such as "Fxxxxx Bxxxx": every word keeps its real LENGTH and
# its visible letters stay in their real POSITIONS, the rest is hidden with 'x' or '*'.
# The older matchers only checked the first letters and a MINIMUM length, so "Sxxxxxxx" also matched "Santoso"
# (7 letters) and "Sulistyo Wijaya" (2 words). This check compares the mask with the registered name directly:
#   - same number of words
#   - each word has the same length as the real word
#   - every visible character equals the real character at that position
# Result:
#   "MATCH"         -> 2+ words and the whole shape fits                         -> VALID
#   "MATCH_WEAK"    -> ONE word and the shape fits (e.g. Sxxxxxxx ~ Selviana)  -> see EWALLET_MASK_SINGLE_WORD_VALID
#   "MISMATCH"      -> readable mask, but it does NOT fit the registered name    -> NO MATCH
#   "UNVERIFIABLE"  -> some word shows NO visible letter at all (e.g. "xxxxx")   -> INVALID
# A single-word mask is a weak proof (many names fit "S + 7 letters"), so by default it is NOT auto-VALID:
# it is sent to Teams as NO MATCH with the screenshot so an operator confirms it.
# Set EWALLET_MASK_SINGLE_WORD_VALID = True to accept single-word shape matches as VALID automatically.
EWALLET_MASK_SINGLE_WORD_VALID = True
_MASK_CHARS = ("x", "*")

def _masked_word_fits(masked: str, real: str) -> bool:
    if len(masked) != len(real):
        return False
    return all(m in _MASK_CHARS or m == r for m, r in zip(masked, real))

def ewallet_masked_name_check(extracted_name: str, real_name: str) -> str:
    mw = _norm_name(extracted_name).split()
    rw = _norm_name(real_name).split()
    if not mw or not rw:
        return "MISMATCH"
    for w in mw:
        if not any(c not in _MASK_CHARS for c in w):
            return "UNVERIFIABLE"
    if len(mw) != len(rw):
        return "MISMATCH"
    if not all(_masked_word_fits(m, r) for m, r in zip(mw, rw)):
        return "MISMATCH"
    return "MATCH" if len(mw) >= 2 else "MATCH_WEAK"

def ewallet_masked_status(bank: str, extracted_name: str, real_name: str):
    """None when this is NOT a masked e-wallet name (caller uses its normal matching).
    Otherwise (status, shape) with status VALID / NO MATCH / INVALID."""
    if (bank or "").lower().strip() not in _EWALLET_BANKS_FOR_PHONE_NORMALIZE or not is_masked_name(extracted_name):
        return None
    shape = ewallet_masked_name_check(extracted_name, real_name)
    if shape == "MATCH":
        return "VALID", shape
    if shape == "MATCH_WEAK":
        return ("VALID" if EWALLET_MASK_SINGLE_WORD_VALID else "NO MATCH"), shape
    if shape == "UNVERIFIABLE":
        return "INVALID", shape
    return "NO MATCH", shape

def bni_ewallet_name_matches(extracted_masked: str, real_name: str, threshold: float = 0.7) -> bool:
    """E-wallet name check. Masks: '*' (RI**N, BU** SA*****) and 'X' (BUXX SAXXXXX), with or without
    spaces (BUDISA*****). Punctuation ignored; word ORDER must match; extra words on the ticket are
    OK; unmasked words may differ by one missing/extra letter (arman ~ rman)."""
    if not extracted_masked or not real_name:
        return False
    masked_words = _norm_name(extracted_masked).split()
    real_words   = _norm_name(real_name).split()
    if not masked_words or not real_words:
        return False
    if all(_bni_ewallet_mask_regex(w) is None for w in masked_words):
        return name_matches(extracted_masked, real_name)        # nothing masked: standard rules
    matched, ptr = 0, 0
    for mw in masked_words:
        found = False
        for i in range(ptr, len(real_words)):
            for k in range(i, len(real_words)):               # a token may span several ticket words (no-space names)
                if _bni_ewallet_word_matches(mw, "".join(real_words[i:k + 1])):
                    matched += 1; ptr = k + 1; found = True
                    break
            if found: break
    return (matched / len(masked_words)) >= threshold and _shows_all_words(extracted_masked, real_name)


# ── Placeholder-name guard ──
# Some sites (e.g. Mystic) show "dana - 083875830932 - dana" for a wallet with no registered name, so the
# "holder name" becomes just "dana", and the phone also shows only "DANA". Those two would match each other
# and come out VALID although NO real name was verified. Such names are treated as INVALID.
_PLACEHOLDER_NAME_WORDS = {
    "dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku", "isaku", "doku",
    "bca", "bni", "bri", "mandiri", "cimb", "bsi", "permata", "danamon",
    "bank", "ewallet", "wallet", "virtual", "account", "none", "null", "unknown",
}

def is_placeholder_name(name: str, bank: str = "", account_number: str = "") -> bool:
    """True when a 'name' is really just a bank/e-wallet label or a number
    (e.g. 'dana', 'DANA 083875830932', '083875830932'). Such a name proves nothing.
    An empty name returns False (unreadable is handled by the normal NO MATCH path).
    Masked names like 'BU** SA*****' are never placeholders."""
    n = _norm_name(name)
    if not n:
        return False
    words = n.split()
    bank_l = (bank or "").lower().strip()
    if all(w in _PLACEHOLDER_NAME_WORDS or w == bank_l or w.isdigit() for w in words):
        return True
    acct = re.sub(r"\D", "", account_number or "")
    digits_in_name = re.sub(r"\D", "", n)
    if len(acct) >= 6 and acct in digits_in_name:
        return True
    return False


_OPTIONAL_BANK_RE = re.compile(r"\(?\s*optional\s*bank\s*\)?", re.IGNORECASE)

def extract_bank_holder_name(bank_str: str) -> str:
    # The site's "OPTIONAL BANK" badge is part of the cell text — never part of the holder name.
    bank_str = _OPTIONAL_BANK_RE.sub("", bank_str or "")
    lines = [line.strip() for line in bank_str.split("\n") if line.strip()]
    if len(lines) > 1: return lines[-1]
    parts = bank_str.split(" - ")
    if len(parts) >= 3: return parts[-1].strip()
    elif len(parts) == 2: return parts[-1].strip()
    return bank_str.strip()

def extract_bank_name(bank_str: str) -> str:
    """nngaming-format bank string parser (two-line or ' - ' separated)."""
    if not bank_str: return ""
    lines = [line.strip() for line in bank_str.split("\n") if line.strip()]
    if not lines: return ""
    first_line = lines[0].lower().replace("optional bank", "").strip()
    if " - " in first_line: return first_line.split(" - ")[0].strip()
    return first_line.strip()

def extract_bank_name_longanwin(bank_str: str) -> str:
    """longanwin-format bank string parser: single line 'BANK , NUMBER'.
    Strips a leading 'bank ' prefix (e.g. 'BANK BCA' -> 'bca') so it matches
    the plain bank-name keys used in bank_method_map / always_send_banks."""
    if not bank_str: return ""
    name = bank_str.split(",")[0].strip().lower()
    return re.sub(r"^bank\s+", "", name)

def extract_account_number_longanwin(bank_str: str) -> str:
    if not bank_str: return ""
    nums = re.findall(r"\d{5,}", bank_str)
    number = nums[0] if nums else ""
    bank_name = extract_bank_name_longanwin(bank_str)
    if bank_name in _EWALLET_BANKS_FOR_PHONE_NORMALIZE: number = normalize_id_phone(number)
    return number

def parse_amount(amount_str: str) -> int:
    if not amount_str: return 0
    try:
        cleaned = re.sub(r"[^\d.,]", "", str(amount_str).strip())
        if not cleaned: return 0
        last_comma = cleaned.rfind(","); last_dot = cleaned.rfind(".")
        if last_comma > last_dot: cleaned = cleaned.replace(".", "").replace(",", ".")
        else: cleaned = cleaned.replace(",", "")
        return int(float(cleaned))
    except Exception: return 0

_INVISIBLE_CHARS_RE = re.compile(r"[\u00A0\u200B\u200C\u200D\uFEFF\u2060]")
def _normalize_for_match(s: str) -> str:
    if not s: return ""
    s = _INVISIBLE_CHARS_RE.sub(" ", s)
    s = s.replace("？", "?").replace("’", "'").replace("‘", "'").replace("‛", "'").replace("＂", '"').replace("＇", "'")
    return re.sub(r"\s+", " ", s).strip()

def _extract_reply_for_quoted(raw_text: str, sent_msg: str, all_sent_msgs: list) -> str:
    raw_text = _normalize_for_match(raw_text); sent_msg = _normalize_for_match(sent_msg)
    pos = raw_text.find(sent_msg)
    if pos == -1: return ""
    after = raw_text[pos + len(sent_msg):]
    for other_msg in all_sent_msgs:
        other_msg = _normalize_for_match(other_msg)
        if other_msg == sent_msg: continue
        next_pos = after.find(other_msg)
        if next_pos != -1: after = after[:next_pos]
    result_lines = []
    for line in after.split("\n"):
        line = line.strip()
        if not line: continue
        if re.search(r"\d{1,2}/\d{1,2}/\d{4}", line) or re.search(r"\d{4}-\d{2}-\d{2}", line): continue
        if re.search(r"\d{1,2}:\d{2}\s*(AM|PM)", line, re.IGNORECASE): continue
        result_lines.append(line)
    return " ".join(result_lines).strip()

def _extract_replied_by(reply_text: str) -> str:
    if " by " not in reply_text.lower(): return ""
    parts = re.split(r"\s+by\s+", reply_text, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2: return ""
    after = parts[1].strip()
    if not after: return ""
    tokens = after.split()
    for n in range(1, min(6, len(tokens) // 2) + 1):
        if tokens[:n] == tokens[n:2 * n]: return " ".join(tokens[:n])
    cut = re.split(r"\d{1,2}/\d{1,2}/\d{4}|CHAT BOT", after, maxsplit=1, flags=re.IGNORECASE)[0]
    return " ".join(cut.split()[:4]).strip()

def _is_username_query(text: str, pending_usernames: set = None) -> bool:
    """Guards against the bot's own outgoing phrasing ('user1 can Withdraw ?')
    being echoed back by an operator and misread as a confirmation."""
    words = text.lower().split()
    for i, w in enumerate(words):
        if w.strip("?") == "can" and i > 0:
            prev = words[i - 1].strip(".,!?;:'\"()")
            if (len(prev) >= 4 and re.match(r"^[\w'\-.]+$", prev, re.UNICODE)
                    and prev not in _NON_USERNAME_PREFIXES
                    and prev not in APPROVAL_KEYWORDS and prev not in REJECTION_WORDS):
                if pending_usernames and prev in pending_usernames: return False
                return True
    return False

def _is_status_query(text: str) -> bool:
    """Detects status queries like 'already approve po?', 'done?', 'processed?'
    These are questions about ticket status, not approval/rejection commands."""
    if not text: return False
    lower = text.lower().strip()
    
    # Status query patterns
    status_patterns = [
        r"\balready\s+(approve|process|done|finish|selesai|success)",
        r"\bsudah\s+(approve|process|done|finish|selesai)",
        r"\b(approved|processed|done|finished|completed)\s*\?",
        r"\b(approve|process|done|finish)\s+(po|na|already|sudah)\s*\?",
        r"\balready\s+\w+\s*\?",  # "already approve po?"
    ]
    
    for pattern in status_patterns:
        if re.search(pattern, lower):
            return True
    
    # Short question forms
    if lower.endswith("?"):
        words = lower.strip("?").split()
        if len(words) <= 4 and any(w in ["already", "sudah", "done", "finish", "selesai", "approve", "process"] for w in words):
            return True
    
    return False

import unicodedata

# ─────────────── REPLY READER (v3) ───────────────
# Principle: be LIBERAL when reading a rejection (typos, stretched letters, negation) and
# STRICT when reading an approval (exact words only, no fuzzy guessing).
_NEGATORS = {"no", "not", "dont", "don't", "never", "belum", "gak", "ga", "tdk", "jgn"}
_NEGATOR_SAFE_PHRASES = {"problem", "prob", "worries", "worry", "masalah"}   # "no problem" is not a rejection
_POLITE_FILLERS = {"pls", "plz", "please", "thx", "thanks", "ty", "ya", "yaa", "dong", "aja", "now", "mpay"}   # "mpay": "can mpay" is still just "can" (the website click always follows the bank map, never the reply wording)
_REJ_STEMS = ("reject", "cancel", "tolak", "batal", "wait", "hold", "wrong", "invalid", "salah", "jangan", "tidak", "nggak", "denied", "ditolak")
_REJ_INFLECT_RE = re.compile(r"^(?:" + "|".join(_REJ_STEMS) + r")(?:s|ed|ing|led|ling|ion|ions|lation|kan|an|nya|lah|in)?$")
_REJ_FUZZY_TARGETS = ("reject", "cancel", "cancelled", "ditolak", "jangan", "denied", "invalid", "waiting")
_REJ_FUZZY_STOP = {"cancer", "denies", "dented", "angan"}

def _osa_distance(a: str, b: str) -> int:
    """Edit distance with adjacent transpositions (so 'cancle'->'cancel' = 1, 'rejcet'->'reject' = 1)."""
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1): d[i][0] = i
    for j in range(lb + 1): d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]

def _is_rej_token(w: str) -> bool:
    """True if this single word is a rejection word: exact, a proper inflection ('rejected', 'batalkan'),
    or a one-typo version of a long rejection word ('rejct', 'cancle'). NOT a loose prefix match,
    so 'cantik' / 'await' / 'rejoin' are no longer rejections."""
    if not w: return False
    if w in (REJECTION_WORDS - _WEAK_REJECTION_WORDS): return True
    if _REJ_INFLECT_RE.match(w): return True
    if len(w) >= 5 and w not in _REJ_FUZZY_STOP:
        for t in _REJ_FUZZY_TARGETS:
            if abs(len(w) - len(t)) <= 1 and _osa_distance(w, t) <= 1: return True
    return False

def _has_real_rejection(words_clean: list) -> bool:
    return any(_is_rej_token(w) for w in words_clean)

def _canon_words(raw_words: list, protected: set) -> list:
    """Normalise tokens: 'c a n' -> 'can', 'gasss' -> 'gas', 'cann' -> 'can'. Pending usernames are never touched."""
    vocab = APPROVAL_KEYWORDS | REJECTION_WORDS | _NEGATORS | BULK_FILLER_WORDS
    joined, i = [], 0
    while i < len(raw_words):                       # join runs of single letters: "c a n", "r e j"
        j = i
        while j < len(raw_words) and len(raw_words[j]) == 1 and raw_words[j].isalpha() and raw_words[j] not in protected: j += 1
        if j - i >= 2 and "".join(raw_words[i:j]) in vocab:
            joined.append("".join(raw_words[i:j])); i = j
        else:
            joined.append(raw_words[i]); i += 1
    out = []
    for w in joined:
        if w in protected or w in vocab or len(w) < 3 or not w.isalpha(): out.append(w); continue
        a = re.sub(r"(.)\1{2,}", r"\1", w)          # stretched letters: gasss -> gas
        if a in vocab or _is_rej_token(a): out.append(a); continue
        b = re.sub(r"(.)\1+", r"\1", a)             # doubled letters: cann -> can
        out.append(b if (b in vocab and len(b) >= 3) else a)
    return out

def _segment_decisions(words: list, pending_lower: set):
    """Read 'can user1 reject user2' / 'user1 can user2 reject' as per-user decisions.
    Returns {username: 'approve'|'reject'} or None when the sentence is ambiguous (caller then falls back to
    the safe rule: any rejection wins)."""
    seq, i = [], 0
    while i < len(words):
        w = words[i]
        if w in pending_lower: seq.append(("N", w))
        elif w in _NEGATORS and i + 1 < len(words) and words[i + 1] in APPROVAL_KEYWORDS:
            seq.append(("R", w)); i += 1
        elif w in _NEGATORS or _is_rej_token(w): seq.append(("R", w))
        elif w in APPROVAL_KEYWORDS: seq.append(("A", w))
        i += 1
    segs, cur, last = [], {"names": [], "dec": None}, None
    def flush():
        nonlocal cur
        if cur["names"] or cur["dec"]: segs.append(cur)
        cur = {"names": [], "dec": None}
    for kind, tok in seq:
        if kind == "N":
            if cur["dec"] and cur["names"] and last != "N": flush()
            cur["names"].append(tok)
        else:
            if cur["dec"] and cur["names"]: flush()
            cur["dec"] = "R" if "R" in (cur["dec"], kind) else "A"
        last = kind
    flush()
    result = {}
    for s in segs:
        if not s["names"] or not s["dec"]: return None     # orphan keyword / orphan name -> ambiguous
        for n in s["names"]:
            d = "reject" if s["dec"] == "R" else "approve"
            if result.get(n) == "reject": continue          # rejection wins for the same user
            result[n] = d
    return result or None


def _reply_poll_interval() -> float:
    now = datetime.datetime.now()
    with state_lock:
        if not pending_approvals: return 5.0
        ages = [(now - sent).total_seconds() for tid in pending_approvals if (sent := ticket_sent_time.get(tid))]
    if not ages: return 5.0
    youngest = min(ages)
    if youngest < REPLY_FAST_WINDOW_SECS: return 1.0
    if youngest < REPLY_MEDIUM_WINDOW_SECS: return 3.0
    return 10.0

# ═══════════════ CONFIG & STATE MANAGEMENT ═══════════════
def load_config():
    global config, TEAMS_URL
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f: loaded = json.load(f)
            config.update({k: v for k, v in loaded.items() if k != "sites"})
            loaded_sites = loaded.get("sites", {})
            for site_id, defaults in SITE_DEFAULTS.items():
                merged = dict(defaults)
                merged.update(loaded_sites.get(site_id, {}))
                merged["label"] = defaults["label"]  # label always comes from source code, never the saved file
                # GC names always come from source code too: a stale teams_gc_map in bot_config.json
                # (e.g. old "OP TONGKANGWIN") must never override SITE_DEFAULTS (e.g. "OP TOMATWIN").
                if not isinstance(merged.get("teams_gc_map"), dict) or not merged.get("teams_gc_map"):
                    merged["teams_gc_map"] = dict(defaults.get("teams_gc_map", {}))
                config["sites"][site_id] = merged
            for k, v in {"auto_check_reply_enabled": True, "auto_screenshot_enabled": True,
                         "auto_reject_enabled": True}.items():
                config.setdefault(k, v)
            settings = load_agent_settings()
            mystic_cfg = config["sites"].get("mystic", {})
            if settings.get("mystic_url"):
                mystic_cfg["url"] = str(settings["mystic_url"]).strip()
            if settings.get("mystic_list_url"):
                mystic_cfg["list_url"] = str(settings["mystic_list_url"]).strip()
            if settings.get("teams_url"):
                config["teams_url"] = str(settings["teams_url"]).strip()
            if config.get("teams_url"):
                TEAMS_URL = str(config["teams_url"]).strip()
            _apply_mystic_table(settings.get("mystic_table"))
            _gc_ren = _clean_gc_renames(settings.get("teams_gc_renames"))
            if _gc_ren:
                _apply_gc_renames(_gc_ren)
            for sid, cfg in config["sites"].items():
                d = SITE_DEFAULTS.get(sid, {})
                for k in ("big_amount", "big_for_new", "big_for_optional", "big_for_manual",
                          "agent_paused", "team_paused"):
                    cfg.setdefault(k, d.get(k))
            logger.info("✅ Config loaded. Sites (effective): " + ", ".join(
                f"{sid}={'RUN' if is_site_enabled(sid) else 'PAUSED'}" for sid in SITE_IDS))
        except Exception as e: logger.error(f"Failed to load config: {e}")
    else:
        logger.info("ℹ️ No config file found, using defaults.")

def site_cfg(site_id: str) -> dict:
    """Get (creating if missing) the config dict for a site."""
    if site_id in CONTROL_SITES:
        cur = config.setdefault("control_sites", {}).setdefault(site_id, {})
        for k, v in CONTROL_SITES[site_id].items():
            cur.setdefault(k, v)
        cur["label"] = CONTROL_SITES[site_id]["label"]
        cur["url"] = CONTROL_SITES[site_id]["url"]
        return cur
    return config["sites"].setdefault(site_id, dict(SITE_DEFAULTS.get(site_id, {})))

def _site_cfg_enabled(site_id: str) -> bool:
    """Raw 'Site Enabled' switch (tab/thread lifecycle). Ignores pause."""
    return bool(site_cfg(site_id).get("enabled", False))

def is_site_agent_paused(site_id: str) -> bool:
    return bool(site_cfg(site_id).get("agent_paused", False))

def is_site_team_paused(site_id: str) -> bool:
    return bool(site_cfg(site_id).get("team_paused", False))

def is_site_enabled(site_id: str) -> bool:
    """True only if the site is enabled AND the Multi Agent is not paused for it.
    Every worker (scrape/send/approve/reply/screenshot) gates on this, so
    'Pause Agent' idles all of them for that site while tabs stay open."""
    return _site_cfg_enabled(site_id) and not is_site_agent_paused(site_id)

# ═══════════════ PER-WEBSITE CONFIG (Mystic-like sites) ═══════════════
# Mystic / Persikwin show MANY websites (mpo888, qqslot ...) in one table. A website that was added in
# "Websites to process" can get its OWN config, stored in config["sites"][site]["website_configs"][website].
# A website without its own config keeps using the normal site-wide settings, so nothing changes until you
# switch it on in the Config tab.
WEBSITE_CFG_SITES = ()
WEBSITE_CFG_KEYS = ("auto_approve_enabled", "skip_non_new_auto_approve", "auto_send_enabled",
                    "auto_approve_min_amount", "auto_approve_max_amount", "bank_method_map", "always_send_banks")
_ticket_website = {}            # ticket_id -> website name (so later steps know which website's config to use)


def _wkey(name) -> str:
    return str(name or "").lower().strip()


def effective_cfg(site_id: str, website_name=None) -> dict:
    """Site-wide config, overlaid with that website's own config when it has one."""
    base = site_cfg(site_id)
    if site_id not in WEBSITE_CFG_SITES:
        return base
    w = _wkey(website_name)
    if not w:
        return base
    own = (base.get("website_configs") or {}).get(w)
    if not isinstance(own, dict) or not own:
        return base
    merged = dict(base)
    for k in WEBSITE_CFG_KEYS:
        if k in own:
            merged[k] = own[k]
    return merged


def note_ticket_website(ticket_id: str, website_name) -> None:
    w = _wkey(website_name)
    if not w:
        return
    _ticket_website[ticket_id] = w
    if len(_ticket_website) > 5000:                     # keep it small: forget the oldest 1000
        for k in list(_ticket_website)[:1000]:
            _ticket_website.pop(k, None)


def ticket_cfg(ticket_id: str, website_name=None) -> dict:
    """Config that applies to ONE ticket (its website's own config, else the site-wide one)."""
    site_id, _ = _split_ticket(ticket_id)
    w = website_name or _ticket_website.get(ticket_id)
    if not w:
        w = (pending_approvals.get(ticket_id) or {}).get("website_name")     # no lock: single read
    return effective_cfg(site_id, w)


def _sanitize_website_configs(raw, allowed) -> dict:
    """Keeps only websites that are in 'Websites to process' and only known, valid keys."""
    out = {}
    allowed = {_wkey(x) for x in (allowed or []) if _wkey(x)}
    if not isinstance(raw, dict):
        return out
    for name, own in raw.items():
        w = _wkey(name)
        if not w or w not in allowed or not isinstance(own, dict):
            continue
        clean = {}
        for k in ("auto_approve_enabled", "skip_non_new_auto_approve", "auto_send_enabled"):
            if k in own:
                clean[k] = bool(own[k])
        for k in ("auto_approve_min_amount", "auto_approve_max_amount"):
            if own.get(k) not in (None, ""):
                clean[k] = max(0, int(own[k]))
        if clean.get("auto_approve_min_amount", 0) > clean.get("auto_approve_max_amount", 10**12):
            raise ValueError(f"{w}: Auto-Approve Min is greater than Max")
        if isinstance(own.get("bank_method_map"), dict):
            clean["bank_method_map"] = own["bank_method_map"]
        if isinstance(own.get("always_send_banks"), (list, tuple)):
            clean["always_send_banks"] = [str(b).lower().strip() for b in own["always_send_banks"] if str(b).strip()]
        if clean:
            out[w] = clean
    return out


def list_sites() -> list:
    """Returns [{id, label, enabled, url}, ...] for the UI to build tabs from."""
    result = []
    for sid in SITE_IDS:
        cfg = site_cfg(sid)
        result.append({
            "id": sid,
            "label": cfg.get("label", sid.title()),
            "enabled": bool(cfg.get("enabled", False)),
            "agent_paused": bool(cfg.get("agent_paused", False)),
            "team_paused": bool(cfg.get("team_paused", False)),
            "url": cfg.get("url", ""),
        })
    for cid in CONTROL_SITES:
        cfg = site_cfg(cid)
        result.append({"id": cid, "label": cfg["label"], "enabled": True, "agent_paused": False,
                       "team_paused": bool(cfg.get("team_paused", False)), "url": cfg["url"], "control_only": True})
    return result

def get_site_config(site_id: str) -> dict:
    return dict(site_cfg(site_id))

def update_site_config(site_id, enabled=None, min_amount=None, auto_approve_enabled=None,
                        auto_approve_min=None, auto_approve_max=None, bank_method_map=None,
                        auto_send_enabled=None, always_send_banks=None, teams_gc_map=None,
                        channel_amount_ranges=None, skip_non_new_auto_approve=None,
                        allowed_websites=None, agent_paused=None, team_paused=None, website_configs=None,
                        url=None, list_url=None, big_amount=None, big_for_new=None,
                        big_for_optional=None, big_for_manual=None,
                        auto_approve_min_amount=None, auto_approve_max_amount=None,
                        manual_note_keywords=None, hold_note_keywords=None, hold_note_mode=None, obscure_note_keywords=None,
                        ask_note_keywords=None, hold_user_reasons=None, hold_user_dates=None, hold_remark=None):
    if site_id not in SITE_IDS and site_id not in CONTROL_SITES:
        return False
    cfg = site_cfg(site_id)
    was_active = is_site_enabled(site_id)
    new_wcfg = None            # validated BEFORE anything is changed, so a bad value changes nothing
    if site_id in WEBSITE_CFG_SITES and (website_configs is not None or allowed_websites is not None):
        _allowed_now = allowed_websites if allowed_websites is not None else cfg.get("allowed_websites")
        _raw = website_configs if website_configs is not None else cfg.get("website_configs")
        new_wcfg = _sanitize_website_configs(_raw, _allowed_now)
    if site_id in CONTROL_SITES:      # control-only: only the Teams pause is meaningful
        if team_paused is not None:
            cfg["team_paused"] = bool(team_paused)
            logger.info(f"{'⏸️' if cfg['team_paused'] else '▶️'} Control site '{site_id}' Team Management feed {'PAUSED' if cfg['team_paused'] else 'RESUMED'}.")
            save_config()
        return True
    if enabled is not None: cfg["enabled"] = bool(enabled)
    if url is not None and str(url).strip(): cfg["url"] = str(url).strip()
    if list_url is not None and str(list_url).strip(): cfg["list_url"] = str(list_url).strip()
    if agent_paused is not None:
        cfg["agent_paused"] = bool(agent_paused)
        logger.info(f"{'⏸️' if cfg['agent_paused'] else '▶️'} Site '{site_id}' Multi Agent {'PAUSED' if cfg['agent_paused'] else 'RESUMED'} (Team Management unaffected).")
    if team_paused is not None:
        cfg["team_paused"] = bool(team_paused)
        logger.info(f"{'⏸️' if cfg['team_paused'] else '▶️'} Site '{site_id}' Team Management feed {'PAUSED' if cfg['team_paused'] else 'RESUMED'} (Multi Agent unaffected).")
    if min_amount is not None: cfg["min_amount"] = int(min_amount)
    if big_amount is not None and int(big_amount) > 0: cfg["big_amount"] = int(big_amount)
    if big_for_new is not None: cfg["big_for_new"] = bool(big_for_new)
    if big_for_optional is not None: cfg["big_for_optional"] = bool(big_for_optional)
    if big_for_manual is not None: cfg["big_for_manual"] = bool(big_for_manual)
    if manual_note_keywords is not None: cfg["manual_note_keywords"] = _clean_keywords(manual_note_keywords)
    if hold_note_keywords is not None: cfg["hold_note_keywords"] = _clean_keywords(hold_note_keywords)
    if obscure_note_keywords is not None: cfg["obscure_note_keywords"] = _clean_keywords(obscure_note_keywords)
    if ask_note_keywords is not None: cfg["ask_note_keywords"] = _clean_keywords(ask_note_keywords)
    if hold_user_reasons is not None: cfg["hold_user_reasons"] = _clean_user_reasons(hold_user_reasons)
    if hold_user_dates is not None:
        cfg["hold_user_dates"] = _clean_user_dates(hold_user_dates, cfg.get("hold_user_reasons", {}))
    if hold_remark is not None: cfg["hold_remark"] = _clean_hold_remark(hold_remark)
    if hold_note_mode is not None: cfg["hold_note_mode"] = "auto" if str(hold_note_mode).lower() == "auto" else "manual"
    if auto_approve_enabled is not None: cfg["auto_approve_enabled"] = bool(auto_approve_enabled)
    if skip_non_new_auto_approve is not None: cfg["skip_non_new_auto_approve"] = bool(skip_non_new_auto_approve)
    _aa_min = auto_approve_min_amount if auto_approve_min_amount is not None else auto_approve_min
    _aa_max = auto_approve_max_amount if auto_approve_max_amount is not None else auto_approve_max
    if _aa_min is not None: cfg["auto_approve_min_amount"] = max(0, int(_aa_min))
    if _aa_max is not None: cfg["auto_approve_max_amount"] = max(0, int(_aa_max))
    if bank_method_map is not None: cfg["bank_method_map"] = bank_method_map
    if auto_send_enabled is not None: cfg["auto_send_enabled"] = bool(auto_send_enabled)
    if always_send_banks is not None: cfg["always_send_banks"] = [str(b).lower().strip() for b in always_send_banks if str(b).strip()]
    if teams_gc_map is not None: cfg["teams_gc_map"] = teams_gc_map
    if allowed_websites is not None:
        cfg["allowed_websites"] = sorted({str(x).lower().strip() for x in allowed_websites if str(x).strip()})
    if new_wcfg is not None:
        cfg["website_configs"] = new_wcfg
    if channel_amount_ranges is not None:
        # {"HSPAY": {"min": 0, "max": 500000}, "LNPAY": {...}, "CSPAY": {...}}
        cfg["channel_amount_ranges"] = channel_amount_ranges
    save_config()
    logger.info(f"⚙️ Site config updated: {site_id} -> enabled={cfg.get('enabled')}")
    now_active = is_site_enabled(site_id)
    if was_active and not now_active:
        _checker_pause_clock(site_id)
    elif not was_active and now_active:
        _checker_resume_clock(site_id)

    if enabled is not None:
        if cfg["enabled"]:
            logger.info(f"🟢 Site '{site_id}' ENABLED — resuming scrape/send/approve/screenshot immediately.")
            _spawn_site_worker_if_needed(site_id)
        else:
            logger.info(f"🔴 Site '{site_id}' DISABLED — pausing scrape/send/approve/screenshot immediately (tab/pending data kept, not deleted).")
    return True

_config_save_lock = threading.Lock()
def save_config():
    try:
        with _config_save_lock:
            atomic_json_write(CONFIG_FILE, copy.deepcopy(config))
    except Exception as e: logger.error(f"Failed to save config: {e}")

def load_tickets():
    if os.path.exists(TICKETS_FILE):
        try:
            with open(TICKETS_FILE, "r", encoding="utf-8") as f: return set(json.load(f))
        except Exception: pass
    return set()

def save_tickets(s=None):
    with state_lock: data = list(s if s is not None else sent_tickets_global)
    atomic_json_write(TICKETS_FILE, data)

def load_approved():
    global approved_tickets_global
    if os.path.exists(APPROVED_FILE):
        try:
            with open(APPROVED_FILE, "r", encoding="utf-8") as f: approved_tickets_global = json.load(f)
        except Exception: pass

def save_approved():
    with state_lock: data = dict(approved_tickets_global)
    atomic_json_write(APPROVED_FILE, data)

def load_pending():
    global pending_approvals
    if os.path.exists(PENDING_FILE):
        try:
            with open(PENDING_FILE, "r", encoding="utf-8") as f: raw = json.load(f)
            pending_approvals = {}
            for k, v in raw.items():
                key = v.get("ticket_id", k)
                if key in pending_approvals: continue
                pending_approvals[key] = v
                ts = v.get("timestamp")
                if ts:
                    try: ticket_sent_time[key] = datetime.datetime.fromisoformat(ts)
                    except Exception: pass
        except Exception as e: logger.error(f"Failed to load pending: {e}")

def save_pending():
    with state_lock: data = dict(pending_approvals)
    atomic_json_write(PENDING_FILE, data)

def load_rejected():
    global rejected_tickets_global
    if os.path.exists(REJECTED_FILE):
        try:
            with open(REJECTED_FILE, "r", encoding="utf-8") as f: rejected_tickets_global = json.load(f)
        except Exception: pass

def save_rejected():
    with state_lock: data = dict(rejected_tickets_global)
    atomic_json_write(REJECTED_FILE, data)

def load_screenshot_pending():
    global pending_screenshot_checks
    if os.path.exists(SCREENSHOT_PENDING_FILE):
        try:
            saved_at = datetime.datetime.fromtimestamp(os.path.getmtime(SCREENSHOT_PENDING_FILE)).isoformat()
            with open(SCREENSHOT_PENDING_FILE, "r", encoding="utf-8") as f: loaded = json.load(f)
            pending_screenshot_checks = loaded if isinstance(loaded, dict) else {}
            # Downtime between app runs must not count toward the checker hard timeout.
            for info in pending_screenshot_checks.values():
                if isinstance(info, dict) and not info.get("remark_filled") and not info.get("paused_at"):
                    info["paused_at"] = saved_at
        except Exception: pass

def save_screenshot_pending():
    with screenshot_lock: data = dict(pending_screenshot_checks)
    atomic_json_write(SCREENSHOT_PENDING_FILE, data)

# ═══════════════ MANUAL CHECKER (Agent UI) ═══════════════
def _manual_store(manual_id, **kw):
    with _manual_check_lock:
        entry = manual_check_results.setdefault(manual_id, {})
        entry.update(kw)

def _manual_check_worker(manual_id, username, account_number, bank, bank_holder_name, website, amount, site_id="mystic"):
    device_ip = ""
    try:
        if not CHECKER_AVAILABLE:
            _manual_store(manual_id, done=True, status="SS ERROR", name="", screenshot_file="", error="checker.py not available")
            return
        if not checker_config.get("enabled") or not _checker_devices():
            _manual_store(manual_id, done=True, status="SS ERROR", name="", screenshot_file="", error="Checker is disabled or no device configured")
            return
        deadline = time.time() + 120
        while time.time() < deadline and not bot_stop_event.is_set():
            for d in _checker_devices():
                if check_device_available(d) and _is_device_actually_online(d):
                    device_ip = d
                    break
            if device_ip:
                break
            time.sleep(2)
        if not device_ip:
            _manual_store(manual_id, done=True, status="SS ERROR", name="", screenshot_file="", error="No checker device online")
            return
        mark_device_busy(device_ip, "manual_check")
        try:
            result = checker_module.process_check_job({
                "username": username,
                "account_number": account_number,
                "bank": bank,
                "website": website or site_cfg(site_id).get("url", ""),
                "device_ip": device_ip,
                "enabled_banks": checker_config.get("banks", {}),
                "interbank_targets": checker_config.get("interbank_targets", []),
            }) or {}
        finally:
            release_device_lock(device_ip)

        if not result.get("success"):
            _manual_store(manual_id, done=True, status="SS ERROR", name=result.get("name", "") or "",
                          screenshot_file=_resolve_checker_screenshot_rel(result.get("file", "") or ""),
                          device=device_ip, error=result.get("error", "Check failed"))
            return
        raw_file = result.get("file", "") or ""
        rel_file = _resolve_checker_screenshot_rel(raw_file)
        extracted = result.get("name", "") or ""
        engine = result.get("engine", "") or ""
        bank_for_job = str(bank or "").lower().strip()
        _ew = ewallet_masked_status(bank_for_job, extracted, bank_holder_name)
        if result.get("status") == "INVALID":
            status = "INVALID"
        elif (is_placeholder_name(extracted, bank_for_job, account_number)
              or is_placeholder_name(bank_holder_name, bank_for_job, account_number)):
            status = "INVALID"
        elif _ew is not None:
            status = _ew[0]
        elif engine == "bni" and bank_for_job in _BNI_EWALLET_BANKS:
            status = "VALID" if bni_ewallet_name_matches(extracted, bank_holder_name) else "NO MATCH"
        else:
            status = "VALID" if name_matches(extracted, bank_holder_name) else "NO MATCH"
        _manual_store(manual_id, done=True, status=status, name=extracted,
                      screenshot_file=rel_file, device=device_ip, engine=engine,
                      extracted_name=extracted)
    except Exception as e:
        _manual_store(manual_id, done=True, status="SS ERROR", name="", screenshot_file="",
                      device=device_ip, error=str(e))

def submit_manual_check(*args, **kwargs):
    """Accepts both call styles:
      - Macan: submit_manual_check(username=..., account_number=..., bank=..., bank_holder_name=..., amount=...)
      - Mystic/Markisa: submit_manual_check(name, account_number, bank, username=..., website=...)
    """
    if "bank_holder_name" in kwargs or "amount" in kwargs or "account_number" in kwargs:
        username = str(kwargs.get("username", "")).strip()
        account_number = str(kwargs.get("account_number", "")).strip()
        bank = str(kwargs.get("bank", "")).strip()
        bank_holder_name = str(kwargs.get("bank_holder_name", "")).strip()
        website = str(kwargs.get("website", "")).strip()
        amount = kwargs.get("amount", 0)
    else:
        bank_holder_name = str(args[0] if args else kwargs.get("name", "")).strip()
        account_number = str(args[1] if len(args) > 1 else kwargs.get("account_number", "")).strip()
        bank = str(args[2] if len(args) > 2 else kwargs.get("bank", "")).strip()
        username = str(kwargs.get("username", "")).strip()
        website = str(kwargs.get("website", "")).strip()
        amount = kwargs.get("amount", 0)
    site_id = str(kwargs.get("site_id", "")).strip()
    if site_id not in SITE_IDS:
        w = website.lower()
        site_id = ("macantogel" if "macan" in w else
                   "longanwin" if "longan" in w or "markisa" in w else
                   "nngaming" if "nngaming" in w or "sepuh" in w else "mystic")
    manual_id = f"MAN-{int(time.time() * 1000)}-{random.randint(100, 999)}"
    _manual_store(manual_id, done=False, status="RUNNING", name="", screenshot_file="",
                  username=username, account_number=account_number, bank=bank,
                  bank_holder_name=bank_holder_name, created_at=time.time(), amount=amount)
    with _manual_check_lock:
        if len(manual_check_results) > 200:
            for k in list(manual_check_results)[:-100]:
                manual_check_results.pop(k, None)
    threading.Thread(target=_manual_check_worker,
                     args=(manual_id, username, account_number, bank, bank_holder_name, website, amount, site_id),
                     daemon=True, name=f"ManualCheck-{manual_id}").start()
    return manual_id

def get_manual_check_result(manual_id):
    with _manual_check_lock:
        return dict(manual_check_results.get(manual_id, {}))

# ═══════════════ LIFECYCLE (used by macan_server) ═══════════════
_agent_state_loaded = False
_supervisor_threads = {}

def _any_active_site() -> bool:
    return any(is_site_enabled(sid) for sid in SITE_IDS)

def _paused_site_ids() -> list:
    return [sid for sid in SITE_IDS if not is_site_enabled(sid)]

def _ensure_agent_supervisors():
    for name, target in (("CheckerSupervisor", checker_supervisor),
                         ("MaintenanceWorker", lambda: _maintenance_worker(threading.Event()))):
        t = _supervisor_threads.get(name)
        if t is None or not t.is_alive():
            t = threading.Thread(target=target, daemon=True, name=name)
            _supervisor_threads[name] = t
            t.start()

def init_agent_state():
    global _agent_state_loaded, sent_tickets_global
    if _agent_state_loaded:
        return
    _agent_state_loaded = True
    # Ensure data directory exists before loading config
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    load_config()
    load_checker_config()
    sent_tickets_global = load_tickets()
    load_approved()
    load_pending()
    load_rejected()
    load_screenshot_pending()
    _reconcile_screenshot_gates()
    for sid in SITE_IDS:
        if is_site_enabled(sid):
            _checker_resume_clock(sid)
        else:
            _checker_pause_clock(sid)
    _requeue_unfinished_screenshot_checks("agent startup")

def start_agent(server_ref=None):
    global server_instance
    server_instance = server_ref
    _ensure_playwright_loop_running()
    init_agent_state()
    _ensure_agent_supervisors()
    if _any_active_site():
        start_bot()
    else:
        logger.info("⏸️ No active site yet — bot thread idle until a flow is started.")
    logger.info("WD Bot & Checker started successfully")
    return True

def start_site(site_id: str):
    if site_id not in SITE_IDS:
        return False
    update_site_config(site_id, enabled=True, agent_paused=False, team_paused=False)
    return start_bot()

def stop_site(site_id: str):
    if site_id not in SITE_IDS:
        return False
    update_site_config(site_id, agent_paused=True, team_paused=True)
    if not _any_active_site():
        # Pause only: bot thread/browser stay alive, checker waits and resumes on Start.
        stop_bot()
    return True

def agent_settings():
    mystic = site_cfg("mystic")
    macan = site_cfg("macantogel")
    markisa = site_cfg("longanwin")
    saved = load_agent_settings()
    return {
        "mystic_url": mystic.get("url", ""),
        "mystic_list_url": mystic.get("list_url", ""),
        "markisa_url": markisa.get("url", ""),
        "markisa_list_url": markisa.get("list_url", markisa.get("url", "")),
        "macan_url": macan.get("url", ""),
        "teams_url": TEAMS_URL,
        "teams_gc_name": next(iter(macan.get("teams_gc_map", {}).values()), ""),
        "bank_credentials": saved.get("bank_credentials", {}),
    }

def update_agent_settings(*args, **kwargs):
    """Accepts either a dict (Mystic/Markisa panel style) or keyword args
    (legacy Macan style) and mirrors URL changes into the matching site."""
    global TEAMS_URL
    data = {}
    if args and isinstance(args[0], dict):
        data.update(args[0])
    data.update({k: v for k, v in kwargs.items() if v is not None})

    with _agent_settings_lock:
        current = load_agent_settings()
        for key in ("mystic_url", "mystic_list_url", "markisa_url", "markisa_list_url",
                    "macan_url", "teams_url"):
            if key in data and str(data[key]).strip():
                current[key] = str(data[key]).strip()
        if "mystic_table" in data:
            current["mystic_table"] = _clean_mystic_table(data.get("mystic_table"))
        if "teams_gc_renames" in data:
            current["teams_gc_renames"] = _clean_gc_renames(data.get("teams_gc_renames"))
        creds_in = data.get("bank_credentials")
        if isinstance(creds_in, dict):
            for bank, creds in creds_in.items():
                bank_up = str(bank).upper()
                cur = current.setdefault("bank_credentials", {}).setdefault(bank_up, {})
                if isinstance(creds, dict):
                    for field in ("password", "pin"):
                        if creds.get(field):
                            cur[field] = str(creds[field])
        save_agent_settings(current)

    if current.get("mystic_url"):
        site_cfg("mystic")["url"] = current["mystic_url"]
    if current.get("mystic_list_url"):
        site_cfg("mystic")["list_url"] = current["mystic_list_url"]
    if current.get("markisa_url"):
        site_cfg("longanwin")["url"] = current["markisa_url"]
    if current.get("markisa_list_url"):
        site_cfg("longanwin")["list_url"] = current["markisa_list_url"]
    if current.get("macan_url"):
        # Detect which site based on URL content
        url_lower = current["macan_url"].lower()
        if "nekatwin" in url_lower:
            site_cfg("nekatwin")["url"] = current["macan_url"]
            logger.info(f"✅ Updated nekatwin URL: {current['macan_url']}")
        elif "macan" in url_lower:
            site_cfg("macantogel")["url"] = current["macan_url"]
            logger.info(f"✅ Updated macantogel URL: {current['macan_url']}")
        else:
            # Default to macantogel if unclear
            site_cfg("macantogel")["url"] = current["macan_url"]
    if data.get("teams_gc_name") is not None:
        cfg = site_cfg("macantogel")
        key = next(iter(cfg.get("teams_gc_map", {})), "macantogel")
        cfg["teams_gc_map"] = {key: str(data["teams_gc_name"]).strip()}
    if "mystic_table" in data:
        _apply_mystic_table(current.get("mystic_table"))
    if "teams_gc_renames" in data:
        _apply_gc_renames(current.get("teams_gc_renames") or {})
    if current.get("teams_url"):
        TEAMS_URL = current["teams_url"]
        config["teams_url"] = TEAMS_URL
    save_config()
    logger.info(f"✅ Agent settings saved: mystic={current.get('mystic_url')}")
    return current

# ═══════════════ API INTEGRATION FUNCTIONS ═══════════════
def _ticket_site_matches(ticket_id: str, site_id: str) -> bool:
    sid, _ = _split_ticket(ticket_id)
    return sid == site_id

def get_bot_stats(site_id: str = None, summary: bool = False):
    """If site_id is given, all ticket lists/counters are filtered to that
    site only (by ticket-ID prefix). Without site_id, returns global totals
    across every site (legacy / dashboard-wide behavior)."""
    if site_id in CONTROL_SITES:
        return {"control_only": True, "pending": 0, "approved": 0, "rejected": 0}
    with state_lock:
        if site_id:
            cfg = site_cfg(site_id)
            pend = {k: v for k, v in pending_approvals.items() if _ticket_site_matches(k, site_id)}
            appr = {k: v for k, v in approved_tickets_global.items() if _ticket_site_matches(k, site_id)}
            rej  = {k: v for k, v in rejected_tickets_global.items() if _ticket_site_matches(k, site_id)}
            sent_count = sum(1 for t in sent_tickets_global if _ticket_site_matches(t, site_id))
        else:
            cfg = {}
            pend, appr, rej = pending_approvals, approved_tickets_global, rejected_tickets_global
            sent_count = len(sent_tickets_global)

        ss_err = {k: v for k, v in rej.items() if _is_ss_error_entry(v)}
        no_reply = {k: v for k, v in rej.items() if (v or {}).get("reason") == "no_reply"}
        rej = {k: v for k, v in rej.items() if k not in ss_err and k not in no_reply}
        with screenshot_lock:
            if site_id:
                ss_checks = {k: v for k, v in pending_screenshot_checks.items() if _ticket_site_matches(k, site_id)}
            else:
                ss_checks = dict(pending_screenshot_checks)

        global_running = bool(config.get("running", False))
        thread_alive = bool(bot_thread is not None and bot_thread.is_alive())
        site_running = global_running and (is_site_enabled(site_id) if site_id else thread_alive)
        return {
            "running": site_running,
            "global_running": global_running,
            "bot_thread_alive": thread_alive,
            "agent_paused": bool(cfg.get("agent_paused", False)) if site_id else False,
            "team_paused": bool(cfg.get("team_paused", False)) if site_id else False,
            "auto_approve_enabled": cfg.get("auto_approve_enabled", False),
            "skip_non_new_auto_approve": cfg.get("skip_non_new_auto_approve", False),
            "auto_send_enabled": cfg.get("auto_send_enabled", True),
            "auto_check_reply_enabled": config.get("auto_check_reply_enabled", True),
            "auto_screenshot_enabled": config.get("auto_screenshot_enabled", True),
            "auto_approve_min_amount": cfg.get("auto_approve_min_amount", 0),
            "auto_approve_max_amount": cfg.get("auto_approve_max_amount", 1000000),
            "min_amount": cfg.get("min_amount", 2000000),
            "tickets_sent": sent_count, "tickets_approved": len(appr),
            "tickets_rejected": len(rej), "tickets_ss_errors": len(ss_err), "tickets_no_reply": len(no_reply), "pending_count": len(pend), "loop_count": loop_count_global,
            "screenshot_pending_count": sum(1 for x in ss_checks.values() if not x.get("remark_filled")),
            # summary=True: counters only. The UI uses this for background
            # site tabs and the header totals, where the lists are thrown
            # away anyway — skipping them avoids serialising thousands of
            # dicts while the bot threads are contending for state_lock.
            "pending": [] if summary else list(reversed(list(pend.values()))),
            "approved": [] if summary else list(reversed(list(appr.values())))[:20],
            "rejected": [] if summary else list(reversed(list(rej.values())))[:20],
            "ss_errors": [] if summary else list(reversed(list(ss_err.values())))[:50],
            "no_reply": [] if summary else list(reversed(list(no_reply.values())))[:50],
            "screenshot_checks": [] if summary else list(reversed(list(ss_checks.values())))[:20],
        }

def start_bot():
    global bot_thread
    if bot_stop_event.is_set() and bot_thread is not None and bot_thread.is_alive():
        logger.info("⏳ Start requested while the previous stop is still finishing - try again in a few seconds.")
        return False
    config["running"] = True; save_config()
    if not _any_active_site():
        logger.info("⏸️ Start requested but every site is paused — bot thread stays idle.")
        return False
    _ensure_agent_supervisors()
    for sid in SITE_IDS:
        if is_site_enabled(sid):
            _checker_resume_clock(sid)
    _requeue_unfinished_screenshot_checks("bot start")
    if bot_thread is None or not bot_thread.is_alive():
        logger.info("▶️ Bot thread not running. Starting fresh...")
        bot_stop_event.clear(); _worker_heartbeats.clear()
        bot_thread = threading.Thread(target=run_bot, daemon=True, name="WDBot"); bot_thread.start()
    else:
        bot_stop_event.clear()
        logger.info("▶️ Bot RESUMED — workers unpaused, browser connection intact.")
    return True

def stop_bot():
    config["running"] = False; save_config()
    for sid in SITE_IDS:
        _checker_pause_clock(sid)
    logger.info("⏸️ Bot PAUSED — workers idling, browser alive, checker waiting for Start.")
    return True

def hard_stop_bot(kill_browser=True):
    """Real stop: pause every site, signal ALL worker threads (including the per-session event the
    workers actually watch), cancel Playwright tasks, wait for the bot thread to end, stop Playwright,
    and (by default) kill the Chrome the agent started."""
    global browser_global, _playwright_instance
    for sid in SITE_IDS:
        cfg = site_cfg(sid)
        cfg["agent_paused"] = True
        cfg["team_paused"] = True
    config["running"] = False; save_config()
    for sid in SITE_IDS:
        _checker_pause_clock(sid)
    bot_stop_event.set()
    ev = _active_session_stop_event
    if ev is not None:
        try: ev.set()
        except Exception: pass
    logger.info("🛑 HARD STOP — all sites paused, stop signal sent to every worker...")
    _purge_playwright_loop()

    def _finish():
        t0 = time.time()
        th = bot_thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=15)
            if th.is_alive():
                logger.warning("⚠️ Bot thread did not exit within 15s — forcing browser/Playwright shutdown.")
        try:
            if _playwright_instance is not None:
                run_pw(_playwright_instance.stop(), timeout=10)
        except Exception:
            pass
        _playwright_instance = None
        browser_global = None
        if kill_browser:
            n = _kill_chrome_on_debug_port()
            logger.info(f"🛑 Closed {n} Chrome process(es).")
        logger.info(f"✅ Hard stop complete in {time.time() - t0:.1f}s.")
    threading.Thread(target=_finish, daemon=True, name="HardStopFinisher").start()
    return True

def update_bot_config(auto_check_reply_enabled=None, auto_screenshot_enabled=None,
                      auto_reject_enabled=None):
    """Global (non-site-scoped) toggles only. Site-scoped settings (min_amount,
    auto_approve_*, bank_method_map, auto_send_enabled, always_send_banks) go
    through update_site_config(site_id, ...) instead."""
    if auto_check_reply_enabled is not None: config["auto_check_reply_enabled"] = bool(auto_check_reply_enabled)
    if auto_screenshot_enabled is not None: config["auto_screenshot_enabled"] = bool(auto_screenshot_enabled)
    if auto_reject_enabled is not None: config["auto_reject_enabled"] = bool(auto_reject_enabled)
    save_config()
    if auto_screenshot_enabled:
        _requeue_unfinished_screenshot_checks("auto screenshot enabled")
    return True

def approve_ticket_manual(username, ticket_id, gc_name="Manual UI"):
    with state_lock:
        exists = ticket_id in pending_approvals
        if not exists:
            logger.warning(f"⚠️ [MANUAL UI] Manual approval failed: {ticket_id} not found in pending_approvals")
            return False
        info = pending_approvals[ticket_id].copy()

    # HOLD / OBSCURE tickets: a person clicking Approve in the UI IS the manual decision, so neither the
    # screenshot check nor the Teams reply is required (the checker may be stuck / still running).
    # Normal tickets keep both gates.
    is_note_hold = (_is_note_ticket(info.get("tags", []))
                    or bool(info.get("held"))
                    or _notes_are_hold_or_obscure(ticket_id, info.get("notes", ""), info.get("username", "")))

    is_ss_needed = _is_screenshot_needed(ticket_id)
    if is_ss_needed:
        ss_result = _get_screenshot_result(ticket_id)
        if is_note_hold:
            if ss_result != "VALID":
                logger.warning(f"⚠️ [MANUAL UI] HOLD/OBSCURE {ticket_id} ({username}): screenshot = '{ss_result or 'not validated yet'}' - approving manually anyway.")
        else:
            if ss_result == "":
                logger.warning(f"⚠️ [MANUAL UI] BLOCKED: {ticket_id} ({username}) screenshot not yet validated")
                return False
            if ss_result != "VALID":
                logger.warning(f"⚠️ [MANUAL UI] BLOCKED: {ticket_id} ({username}) screenshot = {ss_result}")
                return False

    if is_note_hold:
        logger.info(f"✅ [MANUAL UI] HOLD/OBSCURE {ticket_id} ({username}): manual approve - no Teams reply needed.")

    _ensure_note_overrides(ticket_id, info.get("tags", []), info.get("notes", ""), info.get("username", ""))   # remark = HOLD_NOTE_REMARK ("MANUAL")

    ticket_uuid = info.get("ticket_uuid", "")
    bank_str    = info.get("bank_str", "")
    amount      = float(info.get("amount", 0) or 0)
    site_id, _  = _split_ticket(ticket_id)
    cfg         = effective_cfg(site_id, info.get("website_name"))
    bank_name   = _extract_bank_name_for_site(site_id, bank_str).lower()
    bank_map    = cfg.get("bank_method_map", {})
    in_bank_map = bank_name in {k.lower() for k in bank_map}
    channel_code = _resolve_channel_code_for_site(site_id, cfg, bank_name, ticket_id)
    aa_min, aa_max = _nekatwin_channel_range(cfg, channel_code)
    override = _human_approved_range_override(site_id, info.get("tags", [])) and not _is_note_ticket(info.get("tags", []))
    will_click = bool(ticket_uuid and in_bank_map and (override or aa_min <= amount <= aa_max))
    if will_click and _hold_site_needs_human(ticket_id):
        will_click = False
        logger.warning(f"  ✋ [MANUAL UI] HOLD/OBSCURE {ticket_id} ({username}): NOT clicking the website (would use '{channel_code or 'MPay'}'). Approve it MANUALLY on the {site_id} website.")
    if will_click:
        _ok, _why = _mystic_source_precheck(ticket_id, bank_str, cfg=cfg, bank_name=bank_name)
        if not _ok:
            logger.warning(f"⚠️ [MANUAL UI] BLOCKED: {ticket_id} ({username}) — {_why}. Configure Devices → Payout Source, then approve again.")
            return False

    approve_ticket(username, ticket_id, gc_name, "Manually approved via UI", replied_by="UI", reason="manual_ui")

    if not ticket_uuid:
        logger.warning(f"⚠️ [MANUAL UI] Approved in memory, but NO ticket_uuid found for {ticket_id}.")
        return True

    if not in_bank_map:
        logger.warning(f"⚠️ [MANUAL UI] Approved in memory, but Bank '{bank_name}' is NOT in {site_id}'s bank_method_map.")
        return True

    if will_click:
        logger.info(f"  🚀 [MANUAL UI] Queuing website click for {ticket_id} bank='{bank_name}' channel='{channel_code or '-'}' (amount {amount} within {aa_min}-{aa_max})")
        approve_queue.put({"type": "direct_approve", "ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "username": username, "bank_str": bank_str, "amount": amount, "skip_range": override})
    else:
        logger.warning(f"⚠️ [MANUAL UI] Approved in memory, but SKIPPED website click for {ticket_id}. Amount {amount} outside {aa_min}-{aa_max}" + (f" for channel '{channel_code}'" if channel_code else "") + ".")
    return True

def remove_pending_ticket(ticket_id):
    if device_hints:
        try: device_hints.clear_hint(_hint_key(ticket_id))
        except Exception: pass
    with state_lock:
        if ticket_id in pending_approvals:
            info = pending_approvals[ticket_id]; username = info.get("username", "")
            pending_approvals.pop(ticket_id, None); ticket_sent_time.pop(ticket_id, None); _release_username(username, ticket_id)
    save_pending()
    still_checking = False
    with screenshot_lock:
        ss_info = pending_screenshot_checks.get(ticket_id)
        if ss_info is not None:
            if ss_info.get("remark_filled"): pending_screenshot_checks.pop(ticket_id, None)
            else: ss_info["dismissed"] = True; still_checking = True
    save_screenshot_pending()
    return still_checking

def clear_all_pending(site_id: str = None):
    with state_lock:
        if site_id:
            ids = [tid for tid in pending_approvals if _ticket_site_matches(tid, site_id)]
            for tid in ids:
                info = pending_approvals.pop(tid, {})
                ticket_sent_time.pop(tid, None); _release_username(info.get("username", ""), tid)
                if device_hints:
                    try: device_hints.clear_hint(_hint_key(tid))
                    except Exception: pass
            for gc in list(gc_ticket_send_order.keys()):
                gc_ticket_send_order[gc] = [t for t in gc_ticket_send_order[gc] if t not in ids]
            count = len(ids)
        else:
            count = len(pending_approvals)
            if device_hints:
                try: device_hints.clear_hints([_hint_key(t) for t in pending_approvals.keys()])
                except Exception: pass
            pending_approvals.clear(); ticket_sent_time.clear(); sent_usernames_global.clear(); gc_ticket_send_order.clear()
    save_pending()
    with screenshot_lock:
        if site_id:
            for tid in [t for t in pending_screenshot_checks if _ticket_site_matches(t, site_id)]:
                pending_screenshot_checks.pop(tid, None)
        else:
            pending_screenshot_checks.clear()
    save_screenshot_pending()
    logger.info(f"🗑️ Cleared pending tickets ({count} removed){' for ' + site_id if site_id else ''}")
    return count

def clear_all_screenshot_checks(site_id: str = None):
    with state_lock: active_pending_ids = set(pending_approvals.keys())
    with screenshot_lock:
        keys = [t for t in pending_screenshot_checks if (not site_id or _ticket_site_matches(t, site_id))]
        protected = [tid for tid in keys if tid in active_pending_ids]
        count = len(keys) - len(protected)
        for tid in keys:
            if tid not in active_pending_ids: pending_screenshot_checks.pop(tid, None)
    save_screenshot_pending()
    logger.info(f"🗑️ Cleared {count} screenshot check(s) (kept {len(protected)} still-pending)")
    return count

def clear_all_approved(site_id: str = None):
    with state_lock:
        if site_id:
            ids = [tid for tid in approved_tickets_global if _ticket_site_matches(tid, site_id)]
            for tid in ids: approved_tickets_global.pop(tid, None)
            count = len(ids)
        else:
            count = len(approved_tickets_global); approved_tickets_global.clear()
    save_approved(); logger.info(f"🗑️ Cleared approved tickets ({count} removed)"); return count

def clear_all_rejected(site_id: str = None):
    """Clears the Rejected tab only — SS Errors entries are kept (see clear_all_ss_errors)."""
    with state_lock:
        ids = [tid for tid, v in rejected_tickets_global.items() if not _is_ss_error_entry(v) and (v or {}).get("reason") != "no_reply" and (not site_id or _ticket_site_matches(tid, site_id))]
        for tid in ids: rejected_tickets_global.pop(tid, None)
        count = len(ids)
    save_rejected(); logger.info(f"🗑️ Cleared rejected tickets ({count} removed)"); return count

def clear_all_no_reply(site_id: str = None):
    with state_lock:
        ids = [tid for tid, v in rejected_tickets_global.items() if (v or {}).get("reason") == "no_reply" and (not site_id or _ticket_site_matches(tid, site_id))]
        for tid in ids: rejected_tickets_global.pop(tid, None)
        count = len(ids)
    save_rejected(); logger.info(f"🗑️ Cleared No Reply tickets ({count} removed)"); return count

def clear_all_ss_errors(site_id: str = None):
    with state_lock:
        ids = [tid for tid, v in rejected_tickets_global.items() if _is_ss_error_entry(v) and (not site_id or _ticket_site_matches(tid, site_id))]
        for tid in ids: rejected_tickets_global.pop(tid, None)
        count = len(ids)
    save_rejected(); logger.info(f"🗑️ Cleared SS error tickets ({count} removed)"); return count

# ═══════════════ DUAL-GATE AUTO-APPROVE HELPERS ═══════════════
def _is_screenshot_needed(ticket_id: str) -> bool:
    with screenshot_lock: return ticket_id in pending_screenshot_checks

def _get_screenshot_result(ticket_id: str) -> str:
    with screenshot_lock:
        info = pending_screenshot_checks.get(ticket_id)
        if not info: return "NOT_NEEDED"
        if info.get("remark_filled"): return info.get("remark_result", "")
        return ""

def _is_reply_approved(ticket_id: str) -> bool:
    with state_lock: return pending_approvals.get(ticket_id, {}).get("reply_approved", False)

def _mark_reply_approved(ticket_id: str, gc_name: str, reply_text: str, replied_by: str):
    with state_lock:
        if ticket_id in pending_approvals:
            pending_approvals[ticket_id]["reply_approved"] = True; pending_approvals[ticket_id]["reply_text"] = reply_text[:120]
            pending_approvals[ticket_id]["replied_by"] = replied_by; pending_approvals[ticket_id]["reply_gc_name"] = gc_name
    save_pending()

# False = the Auto-Approve Min/Max range is ALWAYS enforced, even when a person approves in Teams.
#         A ticket outside the range is tracked as approved but the website is NOT clicked -> approve it by hand.
# True  = old behaviour: a person's Teams approval of a Mystic BIG AMOUNT / MANUAL PROCESS ticket skips the range.
MYSTIC_HUMAN_RANGE_OVERRIDE = False

def _human_approved_range_override(site_id: str, tags) -> bool:
    """Mystic BIG AMOUNT / MANUAL PROCESS tickets are always sent to Teams. Only when
    MYSTIC_HUMAN_RANGE_OVERRIDE is True does a person's reply let the website click skip the amount range."""
    if not MYSTIC_HUMAN_RANGE_OVERRIDE:
        return False
    return site_id in ("mystic", "persikwin") and any(t in (tags or []) for t in ("BIG AMOUNT", "MANUAL PROCESS"))

def _try_dual_gate_approve(ticket_id: str) -> bool:
    with state_lock:
        info = pending_approvals.get(ticket_id)
        if not info: return False
        reply_approved = info.get("reply_approved", False)
        username = info.get("username", ""); gc_name = info.get("reply_gc_name", info.get("gc_name", ""))
        reply_text = info.get("reply_text", ""); replied_by = info.get("replied_by", "")
        ticket_uuid = info.get("ticket_uuid", ""); bank_str = info.get("bank_str", "")
        amount = float(info.get("amount", 0) or 0); tags = info.get("tags", [])
        notes_txt = info.get("notes", "")

    if not reply_approved: return False

    # SAFETY NET: Notes match a Hold/Obscure word NOW but the ticket was not tagged as one (tags are fixed at
    # scrape time). In Manual mode it must NEVER be approved/clicked automatically.
    if (not _is_note_ticket(tags)) and (not _note_auto_mode(ticket_id)) and _notes_are_hold_or_obscure(ticket_id, notes_txt, username):
        logger.info(f"  ⏸️ [DualGate] {ticket_id} ({username}) Notes match a HOLD/OBSCURE word but ticket was not tagged - mode is MANUAL, kept in pending. Approve it yourself in the Agent UI.")
        return False

    ss_result = _get_screenshot_result(ticket_id); is_ss_needed = _is_screenshot_needed(ticket_id)
    # FAIL-CLOSED: the ticket's own tags say a screenshot check is REQUIRED, but its check record is gone
    # (trimmed / lost file). Missing record used to read as "NOT_NEEDED" and let INVALID tickets through.
    if _needs_ss_check(tags) and not is_ss_needed:
        logger.warning(f"  ⛔ [DualGate] {ticket_id} ({username}) requires a screenshot check but its record is missing - BLOCKED, re-running the check.")
        try:
            _enqueue_ss_check({"ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "username": username,
                "bank_holder_name": info.get("bank_holder_name", ""), "tags": tags, "bank_str": bank_str, "amount": amount,
                "account_number": info.get("account_number", ""), "website_name": info.get("website_name", ""),
                "gc_name": gc_name}, _split_ticket(ticket_id)[0])
        except Exception as _e:
            logger.error(f"  [DualGate] could not re-queue screenshot check for {ticket_id}: {_e}")
        return False
    if is_ss_needed:
        if ss_result == "":
            return False
        if ss_result != "VALID":
            logger.info(f"  ⏸️ Dual-gate: {ticket_id} ({username}) reply=✅ screenshot={ss_result} → kept in pending for manual review")
            return False

    # STRICT: FIRST WITHDRAWAL / OPTIONAL BANK / OBSCURE NOTE / NOTE HOLD must have screenshot status exactly VALID.
    if _needs_ss_check(tags) and _get_screenshot_result(ticket_id) != "VALID":
        logger.info(f"  ⛔ [DualGate] {ticket_id} ({username}) screenshot status is not VALID - BLOCKED.")
        return False

    if _is_note_ticket(tags):
        if not _note_auto_mode(ticket_id):
            logger.info(f"  ⏸️ [DualGate] {ticket_id} ({username}) OBSCURE/HOLD: Teams reply OK + screenshot OK, mode is MANUAL - kept in pending, click Approve in the Agent UI.")
            return False
        # AUTOMATIC: Teams reply + screenshot are done -> fall through to the normal path below.
        # The website is clicked ONLY if the bank is in the bank map AND the amount is inside Auto-Approve Min/Max.

    _ensure_note_overrides(ticket_id, tags, notes_txt, username)   # HOLD/OBSCURE -> remark = MANUAL BOT, never MPay

    # If the website click will be queued for a device-paid ticket, a usable
    # Payout Source must exist BEFORE we mark it approved in memory.
    _will_queue = False
    if ticket_uuid:
        _sid, _ = _split_ticket(ticket_id)
        _cfg = effective_cfg(_sid, info.get("website_name"))
        if _cfg.get("auto_approve_enabled", False):
            _bank = _extract_bank_name_for_site(_sid, bank_str).lower()
            _bank_map = _cfg.get("bank_method_map", {})
            _chan = _resolve_channel_code_for_site(_sid, _cfg, _bank, ticket_id)
            _amin, _amax = _nekatwin_channel_range(_cfg, _chan)
            _override = _human_approved_range_override(_sid, tags) and not _is_note_ticket(tags)
            _will_queue = (_bank in {k.lower() for k in _bank_map}) and (_override or _amin <= amount <= _amax) and not _hold_site_needs_human(ticket_id)
    if _will_queue:
        _ok, _why = _mystic_source_precheck(ticket_id, bank_str, cfg=_cfg)
        if not _ok:
            logger.warning(f"  ⚠️ [DualGate] BLOCKED: {ticket_id} ({username}) — {_why}. Configure Devices → Payout Source.")
            return False

    approve_ticket(username, ticket_id, gc_name, reply_text, replied_by=replied_by, reason="dual_gate_auto_approve")

    if ticket_uuid:
        site_id, _ = _split_ticket(ticket_id)
        cfg = effective_cfg(site_id, info.get("website_name"))
        if not cfg.get("auto_approve_enabled", False):
            logger.info(f"  ℹ️ [DualGate] {ticket_id} ({username}) tracked as approved, but auto_approve_enabled is OFF for '{site_id}' — website NOT clicked. Enable it in that site's Config tab if this should be automatic.")
        else:
            bank_name = _extract_bank_name_for_site(site_id, bank_str).lower()
            bank_map = cfg.get("bank_method_map", {})
            channel_code = _resolve_channel_code_for_site(site_id, cfg, bank_name, ticket_id)
            aa_min, aa_max = _nekatwin_channel_range(cfg, channel_code)  # generic despite the name — falls back to site-wide range if no per-channel entry
            in_bank_map = bank_name in {k.lower() for k in bank_map}
            override = _human_approved_range_override(site_id, tags) and not _is_note_ticket(tags)
            in_range = override or (aa_min <= amount <= aa_max)
            if in_bank_map and in_range and not _hold_site_needs_human(ticket_id):
                approve_queue.put({"type": "direct_approve", "ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "username": username, "bank_str": bank_str, "amount": amount, "skip_range": override})
                logger.info(f"  🚀 [DualGate] Queuing website click: {ticket_id} ({username}) bank='{bank_name}' channel='{channel_code or '-'}' amount={amount} (allowed range {aa_min}-{aa_max})")
            else:
                reasons = []
                if not in_bank_map: reasons.append(f"bank '{bank_name}' not in bank_method_map")
                if _hold_site_needs_human(ticket_id): reasons.append("HOLD/OBSCURE is never auto-clicked (no MPay) - approve it MANUALLY on the website")
                if not in_range: reasons.append(f"amount {amount} outside {aa_min}-{aa_max}" + (f" for channel '{channel_code}'" if channel_code else ""))
                logger.warning(f"  ⚠️ [DualGate] {ticket_id} ({username}) tracked as approved, but website NOT clicked — {', '.join(reasons)}.")
    return True

# ═══════════════ CORE BOT LOGIC ═══════════════
def mark_as_auto_approved(username, ticket_id):
    with state_lock:
        queued_tickets_global.discard(ticket_id)
        if ticket_id not in approved_tickets_global:
            approved_tickets_global[ticket_id] = {"ticket_id": ticket_id, "username": username, "gc_name": "AUTO-APPROVE", "sent_message": "Auto-approved by bot", "reply_text": "VALID (Auto)", "replied_by": "BOT", "timestamp": datetime.datetime.now().isoformat(), "reason": "auto_approve"}
        pending_approvals.pop(ticket_id, None); ticket_sent_time.pop(ticket_id, None); _release_username(username, ticket_id)
    save_approved(); save_pending()

def _extract_bank_name_for_site(site_id: str, bank_str: str) -> str:
    """Picks the right bank-string parser per site. nngaming and mystic use
    the same two-line/' - ' format; nekatwin's scraper already stores a bare
    lowercase bank code directly; everything else (longanwin, tongkang,
    future comma-format sites) uses the longanwin-style ' , ' parser."""
    if site_id in ("nngaming", "mystic", "persikwin"):
        return extract_bank_name(bank_str)
    if site_id == "nekatwin":
        return (bank_str or "").strip().lower()
    return extract_bank_name_longanwin(bank_str)

def _resolve_wd_channels(bank_cfg) -> list:
    """Normalize a bank_method_map entry into an ordered list of acceptable
    wdMode channel codes to try, most-preferred first.

    Supported config shapes (all optional/back-compat):
      "MPAY_CH11"                          -> ["MPAY_CH11"]
      "MPAY_CH11,MPAY_CH03"                -> ["MPAY_CH11", "MPAY_CH03"]  (fallback chain)
      ["MPAY_CH11", "MPAY_CH03"]           -> as-is
      {"method": "MPAY_CH11"}              -> ["MPAY_CH11"]              (legacy dict)
      {"method": "MPAY_CH11", "fallback": ["MPAY_CH03"]} -> ["MPAY_CH11", "MPAY_CH03"]

    "MANUAL" / empty entries are stripped.
    """
    codes = []
    if isinstance(bank_cfg, dict):
        primary = bank_cfg.get("method", "")
        if primary: codes.append(primary)
        codes.extend(bank_cfg.get("fallback", []) or [])
    elif isinstance(bank_cfg, (list, tuple)):
        codes.extend(bank_cfg)
    elif isinstance(bank_cfg, str):
        codes.extend([c.strip() for c in bank_cfg.split(",") if c.strip()])

    seen = set(); result = []
    for c in codes:
        c = str(c).strip().upper()
        if not c or c == "MANUAL" or c in seen: continue
        seen.add(c); result.append(c)
    return result

# ─────────────────────────────────────────────────────────────
# NNGAMING: approve flow (native <select name="wdMode"> popup)
# ─────────────────────────────────────────────────────────────
async def auto_approve_ticket_nngaming(ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock):
    await website_page_lock.acquire()
    is_approving_flag.set("nngaming")
    logger.info(f"  🚀 [WEB CLICK/nngaming] STARTED: {username} ({ticket_id}) | Page: {website_page.url}")
    try:
        cfg = site_cfg("nngaming")
        bank_name = extract_bank_name(bank_str)
        bank_cfg  = cfg.get("bank_method_map", {}).get(bank_name)
        if not bank_cfg:
            logger.error(f"  ❌ [WEB CLICK/nngaming] No bank config found for '{bank_name}' — skipping (not configured).")
            return False

        candidate_channels = _resolve_wd_channels(bank_cfg)
        if not candidate_channels:
            logger.error(f"  ❌ [WEB CLICK/nngaming] Bank '{bank_name}' config has no usable channel codes: {bank_cfg!r}")
            return False

        _, raw_id = _split_ticket(ticket_id)

        # STEP 1: click Approve link
        clicked = False
        try:
            approve_link = website_page.locator(f'a[value="{raw_id}"]')
            await approve_link.wait_for(state="visible", timeout=5000)
            await approve_link.click()
            clicked = True
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/nngaming] Step 1 FAILED: {e}")
        if not clicked: return False
        logger.info("  ✅ [WEB CLICK/nngaming] Step 1 SUCCESS: Clicked 'Approve' link.")

        # STEP 2: wait for the popup and confirm it's showing THIS ticket.
        try:
            await website_page.wait_for_selector('select[name="wdMode"]', state="visible", timeout=7000)
            matches_ticket = await website_page.evaluate(
                "(tid) => document.body.innerText.includes(tid)", raw_id
            )
            if not matches_ticket:
                logger.error(f"  ❌ [WEB CLICK/nngaming] Step 2 FAILED: popup opened but doesn't reference {raw_id} "
                             f"(stale/mismatched popup) — aborting to avoid approving the wrong ticket.")
                return False
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/nngaming] Step 2 FAILED: popup / wdMode select never appeared: {e}")
            return False
        logger.info("  ✅ [WEB CLICK/nngaming] Step 2 SUCCESS: Popup appeared and matches ticket.")

        # STEP 2b: poll until real channel options finish loading (opens with only MANUAL).
        options_ready = False
        for _poll_attempt in range(15):
            try:
                option_count = await website_page.evaluate(
                    "() => { const s = document.querySelector('select[name=\"wdMode\"]'); return s ? s.options.length : 0; }"
                )
                if option_count > 1:
                    options_ready = True
                    break
            except Exception:
                pass
            await asyncio.sleep(0.3)
        if not options_ready:
            logger.warning(f"  ⚠️ [WEB CLICK/nngaming] wdMode dropdown still only shows MANUAL after waiting for {ticket_id} "
                            f"— proceeding anyway, Step 3 will report exactly what's available.")
        else:
            logger.info("  ✅ [WEB CLICK/nngaming] Step 2b SUCCESS: Channel options finished loading.")

        # STEP 3: set wdMode dropdown via Playwright's native select_option().
        try:
            wd_select = website_page.locator('select[name="wdMode"]')
            await wd_select.wait_for(state="visible", timeout=5000)

            available = await wd_select.evaluate(
                "(s) => Array.from(s.options).map(o => ({value: o.value, text: o.text}))"
            )

            matched_value = ""
            for target in candidate_channels:
                t = target.strip().upper()
                for opt in available:
                    if opt["value"].strip().upper() == t:
                        matched_value = opt["value"]; break
                if matched_value: break
            if not matched_value:
                for target in candidate_channels:
                    t = target.strip().upper()
                    for opt in available:
                        if t in opt["value"].strip().upper() or t in opt["text"].strip().upper():
                            matched_value = opt["value"]; break
                    if matched_value: break

            if not matched_value:
                available_list = [f"{o['value']} ({o['text']})" for o in available]
                logger.error(
                    f"  ❌ [WEB CLICK/nngaming] Step 3 FAILED: none of {candidate_channels} found in dropdown for "
                    f"{ticket_id}. Available options today: {available_list} — aborting, nothing clicked."
                )
                return False

            await wd_select.click()
            await asyncio.sleep(0.3)
            await wd_select.select_option(value=matched_value, timeout=5000)
            await asyncio.sleep(0.8)

            actual_value = await wd_select.evaluate("(s) => s.value")
            if actual_value.strip().upper() != matched_value.strip().upper():
                logger.warning(f"  ⚠️ [WEB CLICK/nngaming] First select attempt didn't stick "
                                f"(expected {matched_value}, got {actual_value}) — retrying once.")
                await wd_select.click()
                await asyncio.sleep(0.3)
                await wd_select.select_option(value=matched_value, timeout=5000)
                await asyncio.sleep(1.2)
                actual_value = await wd_select.evaluate("(s) => s.value")
                if actual_value.strip().upper() != matched_value.strip().upper():
                    logger.error(f"  ❌ [WEB CLICK/nngaming] Step 3 FAILED after retry: dropdown still shows "
                                 f"'{actual_value}' instead of '{matched_value}' — aborting, nothing clicked.")
                    return False
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/nngaming] Step 3 FAILED: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/nngaming] Step 3 SUCCESS: Dropdown confirmed set to '{matched_value}' "
                     f"(candidates tried, in order: {candidate_channels}).")

        await asyncio.sleep(1.0)

        # STEP 4: click Approve button.
        approve_clicked = False
        try:
            scoped_btn = website_page.locator('select[name="wdMode"]') \
                .locator('xpath=ancestor::div[contains(@class,"mt-6")][1]') \
                .locator('button:has-text("Approve")').first
            await scoped_btn.wait_for(state="visible", timeout=3000)
            await scoped_btn.click()
            approve_clicked = True
        except Exception as e:
            logger.warning(f"  ⚠️ [WEB CLICK/nngaming] Scoped Approve button not found ({e}), trying page-wide fallback.")
            try:
                fallback_btn = website_page.get_by_role("button", name="Approve").last
                await fallback_btn.wait_for(state="visible", timeout=3000)
                await fallback_btn.click()
                approve_clicked = True
            except Exception as e2:
                logger.error(f"  ❌ [WEB CLICK/nngaming] Step 4 FAILED: {e2}")

        if not approve_clicked:
            logger.error("  ❌ [WEB CLICK/nngaming] Step 4 FAILED: Approve button not found/clickable.")
            return False

        logger.info(f"  🎉 [WEB CLICK/nngaming] AUTO-APPROVE COMPLETE: {username} ({ticket_id}) | Method: {matched_value}")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/nngaming] CRASH during auto-approve for {ticket_id}: {e}", exc_info=True)
        return False
    finally:
        is_approving_flag.clear("nngaming")
        website_page_lock.release()

# ─────────────────────────────────────────────────────────────
# LONGANWIN: approve flow (AJAX modal + $.ajax POST submit)
# ─────────────────────────────────────────────────────────────
async def _approve_modal_site(site_id, ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock):
    """longanwin approve flow: click row's Approve link (data-ajax-popup) ->
    #commonModal AJAX-loads formWithdrawalApproveApprove -> optionally pick
    channel / from_bankacc_id -> click .approved-btn, which the page's own
    JS intercepts and POSTs via $.ajax (no navigation)."""
    await website_page_lock.acquire()
    is_approving_flag.set(site_id)
    logger.info(f"  🚀 [WEB CLICK/{site_id}] STARTED: {username} ({ticket_id}) internal_id={ticket_uuid}")
    try:
        cfg = site_cfg(site_id)
        bank_name = extract_bank_name_longanwin(bank_str)   # tongkang uses the same parser
        bank_cfg = cfg.get("bank_method_map", {}).get(bank_name)
        if not bank_cfg:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] No channel config for '{bank_name}' — skipping.")
            return False

        if isinstance(bank_cfg, dict):
            channel_alias = str(bank_cfg.get("channel", "")).strip()
            desired_option_text = bank_cfg.get("bankacc_text", "")
        else:
            channel_alias = str(bank_cfg).strip()
            desired_option_text = ""

        if not channel_alias:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Bank '{bank_name}' config has no usable channel value: {bank_cfg!r}")
            return False

        # STEP 1: click Approve link
        try:
            approve_link = website_page.locator(f'a[data-url*="approveafterapproved/{ticket_uuid}"]')
            await approve_link.wait_for(state="visible", timeout=5000)
            await approve_link.click()
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 1 FAILED: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 1 SUCCESS: Clicked Approve link.")

        # STEP 2: wait for the modal + verify ticket id
        try:
            await website_page.wait_for_selector('#formWithdrawalApproveApprove', state="visible", timeout=8000)
            actual_id = await website_page.locator('#formWithdrawalApproveApprove input[name="id"]').get_attribute("value")
            if str(actual_id).strip() != str(ticket_uuid).strip():
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 FAILED: modal id={actual_id} != expected {ticket_uuid} — aborting.")
                return False
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 FAILED: modal never appeared: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 2 SUCCESS: Modal matches ticket.")

        # STEP 3: match the alias ('mpay'/'mvp') against the real dropdown
        # options (value or text) and select it — no hardcoded HTML values needed.
        try:
            channel_select = website_page.locator('#formWithdrawalApproveApprove select[name="channel"]')
            if await channel_select.count() == 0:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: channel select not found.")
                return False
            options = await channel_select.evaluate("(s) => Array.from(s.options).map(o => ({value:o.value, text:o.text}))")
            alias_lc = channel_alias.lower()
            match = next((o for o in options if alias_lc == o["value"].strip().lower() or alias_lc in o["text"].strip().lower()), None)
            if not match:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: no channel option matches '{channel_alias}' among {options} — fix the bank_method_map entry for '{bank_name}'.")
                return False
            channel_value = match["value"]
            await channel_select.select_option(value=channel_value)
            await asyncio.sleep(0.8)
            actual = await channel_select.evaluate("(s) => s.value")
            if actual.strip() != channel_value.strip():
                logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Channel didn't stick (expected {channel_value}, got {actual}) — retrying once.")
                await channel_select.select_option(value=channel_value)
                await asyncio.sleep(0.8)
                actual = await channel_select.evaluate("(s) => s.value")
                if actual.strip() != channel_value.strip():
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED after retry: channel still shows '{actual}' instead of '{channel_value}' — aborting, nothing clicked.")
                    return False
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 3 SUCCESS: Channel confirmed set to '{channel_value}' (matched alias '{channel_alias}').")

        # STEP 4: pick the account, only if there's more than one to choose from
        try:
            acc_select = website_page.locator(f'#formWithdrawalApproveApprove div.pgw-channel-{channel_value} select[name="from_bankacc_id"]')
            # select2 keeps the real <select> permanently hidden (aria-hidden) and
            # renders a fake styled dropdown on top — waiting for "visible" here
            # times out forever whenever there's more than one account option.
            # "attached" just confirms it's in the DOM; force=True on
            # select_option bypasses Playwright's visibility actionability check.
            await acc_select.wait_for(state="attached", timeout=5000)
            options = await acc_select.evaluate("(s) => Array.from(s.options).map(o => ({value:o.value, text:o.text}))")
            if len(options) <= 1:
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4: single option pre-selected, leaving as-is.")
            else:
                if not desired_option_text:
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] {len(options)} account options for '{bank_name}' but no bankacc_text configured to disambiguate — aborting rather than guessing. Add \"bankacc_text\" to this bank's config entry.")
                    return False
                match = next((o for o in options if desired_option_text.strip().lower() in o["text"].strip().lower()), None)
                if not match:
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: '{desired_option_text}' not found among {options}")
                    return False
                await acc_select.select_option(value=match["value"], force=True)
                await asyncio.sleep(0.5)
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4 SUCCESS: from_bankacc_id set to '{match['text']}'.")
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: {e}")
            return False

        try:
            submit_btn = website_page.locator('#formWithdrawalApproveApprove input.approved-btn')
            await submit_btn.wait_for(state="visible", timeout=3000)
            await submit_btn.click()
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 5 FAILED: submit click: {e}")
            return False

        try:
            await website_page.wait_for_selector('#formWithdrawalApproveApprove', state="hidden", timeout=10000)
        except Exception:
            logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Modal didn't confirm-close within 10s — assuming success, verify manually if unsure.")

        logger.info(f"  🎉 [WEB CLICK/{site_id}] AUTO-APPROVE COMPLETE: {username} ({ticket_id})")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/{site_id}] CRASH: {e}", exc_info=True)
        return False
    finally:
        try:
            if await website_page.locator('#formWithdrawalApproveApprove').is_visible():
                await website_page.keyboard.press("Escape")
                await asyncio.sleep(0.5)
                if await website_page.locator('#formWithdrawalApproveApprove').is_visible():
                    await website_page.reload(timeout=20000)
        except BaseException:
            pass
        is_approving_flag.clear(site_id)
        website_page_lock.release()

# ─────────────────────────────────────────────────────────────
# TONGKANG: scraper (same template as longanwin, separate site_id)
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_tongkang(website_page) -> list:
    site_id = "tongkang"
    try:
        current_url = (website_page.url or "").lower()
        if "login" in current_url or "signin" in current_url:
            logger.error(f"🔒 [Scraper/{site_id}] Not logged in ({current_url}). Log in manually.")
            return []
    except Exception: pass

    refreshed = False
    for selector in ["button:has-text('Search')", "button:has-text('Filter')", ".dt-button:has-text('Reload')", "a.btn-refresh"]:
        try:
            btn = await website_page.query_selector(selector)
            if btn and await asyncio.wait_for(btn.is_visible(), timeout=2):
                await asyncio.wait_for(btn.click(), timeout=5); refreshed = True; break
        except Exception: continue
    if not refreshed:
        try: await website_page.reload(timeout=20000); await asyncio.sleep(3)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    for _ in range(20):
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(website_page.evaluate("() => document.querySelectorAll('#DataTables_Table_0 tbody tr').length > 0"), timeout=3)
            if has_rows: break
        except Exception: pass

    await asyncio.sleep(0.8)
    try: await website_page.wait_for_selector('#DataTables_Table_0_processing', state='hidden', timeout=8000)
    except Exception: pass
    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""() => {
                const table = document.getElementById('DataTables_Table_0');
                if (!table) return [];
                const rows = table.querySelectorAll('tbody tr');
                const results = [];
                for (const row of rows) {
                    try {
                        const rowFullText = (row.textContent || '').replace(/\\s+/g, ' ').trim();
                        const cells = row.querySelectorAll('td');
                        if (cells.length < 16) continue;

                        const statusText = (cells[14]?.textContent || '').trim().toLowerCase();
                        if (statusText !== 'pending') continue;

                        const ticketNo = (cells[1]?.textContent || '').trim();
                        if (!ticketNo) continue;

                        const approveLink = cells[15]?.querySelector('a.btn-success[data-title="Approve"]');
                        if (!approveLink) continue;
                        const dataUrl = approveLink.getAttribute('data-url') || '';
                        const idMatch = dataUrl.match(/approveafterapproved\\/(\\d+)/);
                        const internalId = idMatch ? idMatch[1] : '';
                        if (!internalId) continue;

                        const memberLink = cells[2]?.querySelector('a');
                        const username = (memberLink?.textContent || cells[2]?.textContent || '').trim();

                        const amountText = (cells[5]?.textContent || '').replace(/[^\\d]/g, '');
                        const bankHolder = (cells[6]?.textContent || '').trim();
                        const bankAccountText = (cells[7]?.textContent || '').trim().replace(/^bank\\s+/i, '');

                        const memberGroupText = (cells[10]?.textContent || '').toLowerCase();
                        const isFirstWithdrawal = memberGroupText.includes('first withdrawal') || /new[\\s_-]*member/.test(memberGroupText);

                        results.push({
                            ticket_id: ticketNo, internal_id: internalId,
                            amount_text: amountText, username: username,
                            bank_holder_name: bankHolder, bank_str: bankAccountText,
                            is_new: isFirstWithdrawal, notes_text: rowFullText,
                        });
                    } catch(e) {}
                }
                return results;
            }"""), timeout=15)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                if raw_ticket_id:
                    _a = approved_tickets_global.get(ticket_id)
                    if _a and _a.get("reason") == "auto_approve" and ticket_id not in _warned_stuck:
                        try: _age = (datetime.datetime.now() - datetime.datetime.fromisoformat(_a["timestamp"])).total_seconds()
                        except Exception: _age = 0
                        if _age > 30:
                            _warned_stuck.add(ticket_id)
                            logger.warning(f"[Scraper/{site_id}] ⚠️ {ticket_id} was auto-approved {int(_age)}s ago but is STILL pending on the site - approve it MANUALLY.")
                    logger.debug(f"[Scraper/{site_id}] skip {ticket_id}: already sent/approved/queued")
                continue
            username = row["username"]
            if username in pending_usernames_copy: continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = bool(row.get("is_new", False))
            amount = parse_amount(row["amount_text"])
            is_big = amount >= cfg.get("min_amount", 2000000)
            bank_str = row["bank_str"]
            bank_name_check = extract_bank_name_longanwin(bank_str)
            has_channel_cfg = bank_name_check in {k.lower() for k in cfg.get("bank_method_map", {})}

            always_send_list = [str(b).lower().strip() for b in cfg.get("always_send_banks", [])]
            is_always_send = bank_name_check in always_send_list

            aa_min, aa_max = _nekatwin_channel_range(cfg, _resolve_channel_code_for_site(site_id, cfg, bank_name_check, ticket_id))
            # GAP FIX: a repeat ticket ABOVE the auto-approve ceiling but BELOW min_amount used to match nothing
            # (never auto-approved, never sent to Teams) and just sat there. Treat it as BIG so it goes to Teams.
            if not is_big and cfg.get("auto_approve_enabled", False) and amount > aa_max:
                is_big = True
            is_repeat_auto_eligible = (
                not is_obscure_note   # HOLD GATE: hold notes are never auto-approved by the scraper
                and cfg.get("auto_approve_enabled", False)
                and not is_new
                and not is_always_send
                and has_channel_cfg
                and (aa_min <= amount <= aa_max)
            )

            if not (is_new or is_big or is_always_send or is_repeat_auto_eligible or is_obscure_note):
                _log_once(f"skip|{site_id}|{ticket_id}", f"[Scraper/{site_id}] ⏭️ NOT handled by the bot (repeat ticket; bank '{bank_name_check}' has no channel mapping or amount is outside the auto-approve range) - handle MANUALLY: {username} ({raw_ticket_id}) amount={amount}")
                continue

            bank_holder_name = row["bank_holder_name"]
            account_number = extract_account_number_longanwin(bank_str)

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")
            if is_big: tags.append("BIG AMOUNT")
            if is_always_send: tags.append("ALWAYS SEND")
            if is_repeat_auto_eligible: tags.append("AUTO APPROVE")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if not tags: tags.append("OTHER")

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == site_id), None)
            if not gc_name and not is_repeat_auto_eligible and not is_obscure_note:
                continue

            is_shared = sum(1 for v in cfg.get("teams_gc_map", {}).values() if v == gc_name) > 1
            site_suffix = ""   # site name is only shown for mystic (shared GC)
            if is_obscure_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, notes=notes_text)
            else:
                message = f"{username} can Withdraw ? {row['amount_text'].strip()}{site_suffix}" if is_big else f"{username} can Withdraw ?{site_suffix}"
                message = _with_ticket_tag(message, raw_ticket_id)
                display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags]
                if display_tags: message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # OBSCURE notes: send to Teams but force MANUAL BOT (never MPay)
            if is_obscure_note:
                _remark_override[ticket_id] = HOLD_NOTE_REMARK
                _bank_method_override[ticket_id] = "manual"
            
            action = "hold_note" if is_obscure_note else ("auto_approve_repeat" if is_repeat_auto_eligible else "send")

            results.append({
                "ticket_id": ticket_id, "ticket_uuid": row["internal_id"], "message": message,
                "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_str,
                "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name,
                "account_number": account_number, "website_name": site_id, "site": site_id, "action": action, "obscure_note": is_obscure_note,
            })
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    return results

# ─────────────────────────────────────────────────────────────
# TONGKANG: approve flow (same AJAX-modal template as longanwin)
# ─────────────────────────────────────────────────────────────
async def _OLD_broken_tongkang_approver(ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock):
    site_id = "tongkang"
    await website_page_lock.acquire()
    is_approving_flag.set()
    logger.info(f"  🚀 [WEB CLICK/{site_id}] STARTED: {username} ({ticket_id}) internal_id={ticket_uuid}")
    try:
        cfg = site_cfg(site_id)
        bank_name = extract_bank_name_longanwin(bank_str)   # tongkang uses the same parser
        bank_cfg = cfg.get("bank_method_map", {}).get(bank_name)
        if not bank_cfg:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] No channel config for '{bank_name}' — skipping.")
            return False

        if isinstance(bank_cfg, dict):
            channel_value = _resolve_channel_alias(bank_cfg.get("channel", ""))
            desired_option_text = bank_cfg.get("bankacc_text", "")
        else:
            channel_value = _resolve_channel_alias(str(bank_cfg))
            desired_option_text = ""

        if not channel_value:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Bank '{bank_name}' config has no usable channel value: {bank_cfg!r}")
            return False

        ...

        # STEP 3: select channel + VERIFY it actually stuck (mirrors nngaming's check)
        try:
            channel_select = website_page.locator('#formWithdrawalApproveApprove select[name="channel"]')
            if await channel_select.count() == 0:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: channel select not found.")
                return False

            await channel_select.select_option(value=channel_value)
            await asyncio.sleep(0.8)

            actual = await channel_select.evaluate("(s) => s.value")
            if actual.strip().upper() != channel_value.strip().upper():
                logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Channel didn't stick (expected {channel_value}, got {actual}) — retrying once.")
                await channel_select.select_option(value=channel_value)
                await asyncio.sleep(0.8)
                actual = await channel_select.evaluate("(s) => s.value")
                if actual.strip().upper() != channel_value.strip().upper():
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED after retry: channel still shows '{actual}' instead of '{channel_value}' — aborting, nothing clicked.")
                    return False
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 3 SUCCESS: Channel confirmed set to '{channel_value}'.")

        # STEP 4: pick the account, only if there's more than one to choose from
        try:
            acc_select = website_page.locator(f'#formWithdrawalApproveApprove div.pgw-channel-{channel_value} select[name="from_bankacc_id"]')
            await acc_select.wait_for(state="attached", timeout=5000)
            options = await acc_select.evaluate("(s) => Array.from(s.options).map(o => ({value:o.value, text:o.text}))")
            if len(options) <= 1:
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4: single option pre-selected, leaving as-is.")
            else:
                if not desired_option_text:
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] {len(options)} account options for '{bank_name}' but no bankacc_text configured to disambiguate — aborting rather than guessing. Add \"bankacc_text\" to this bank's config entry.")
                    return False
                match = next((o for o in options if desired_option_text.strip().lower() in o["text"].strip().lower()), None)
                if not match:
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: '{desired_option_text}' not found among {options}")
                    return False
                await acc_select.select_option(value=match["value"], force=True)
                await asyncio.sleep(0.5)
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4 SUCCESS: from_bankacc_id set to '{match['text']}'.")
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: {e}")
            return False

        try:
            acc_select = website_page.locator(f'#formWithdrawalApproveApprove div.pgw-channel-{channel_value} select[name="from_bankacc_id"]')
            # select2 keeps the real <select> permanently hidden (aria-hidden) and
            # renders a fake styled dropdown on top — waiting for "visible" here
            # times out forever whenever there's more than one account option.
            # "attached" just confirms it's in the DOM; force=True on
            # select_option bypasses Playwright's visibility actionability check.
            await acc_select.wait_for(state="attached", timeout=5000)
            options = await acc_select.evaluate("(s) => Array.from(s.options).map(o => ({value:o.value, text:o.text}))")
            if len(options) <= 1:
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4: single option pre-selected, leaving as-is.")
            else:
                match = next((o for o in options if desired_option_text.strip().lower() in o["text"].strip().lower()), None)
                if not match:
                    logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: '{desired_option_text}' not found among {options}")
                    return False
                await acc_select.select_option(value=match["value"], force=True)
                await asyncio.sleep(0.5)
                logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 4 SUCCESS: from_bankacc_id set to '{match['text']}'.")
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: {e}")
            return False

        try:
            submit_btn = website_page.locator('#formWithdrawalApproveApprove input.approved-btn')
            await submit_btn.wait_for(state="visible", timeout=3000)
            await submit_btn.click()
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 5 FAILED: submit click: {e}")
            return False

        try:
            await website_page.wait_for_selector('#formWithdrawalApproveApprove', state="hidden", timeout=10000)
        except Exception:
            logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Modal didn't confirm-close within 10s — assuming success, verify manually if unsure.")

        logger.info(f"  🎉 [WEB CLICK/{site_id}] AUTO-APPROVE COMPLETE: {username} ({ticket_id})")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/{site_id}] CRASH: {e}", exc_info=True)
        return False
    finally:
        is_approving_flag.clear()
        website_page_lock.release()
        

async def try_direct_auto_approve(ticket_id, ticket_uuid, username, bank_str, amount, website_page, skip_range=False):
    site_id, _ = _split_ticket(ticket_id)
    cfg = ticket_cfg(ticket_id)
    if not cfg.get("auto_approve_enabled", False): return False
    if not website_page: return False
    if _hold_site_needs_human(ticket_id):
        logger.warning(f"[Approve] ✋ {ticket_id} ({username}) is HOLD/OBSCURE - website click blocked (never MPay). Approve it MANUALLY on the {site_id} website.")
        return False
    if _hold_auto_blocked(ticket_id):
        logger.warning(f"[Approve] ✋ HOLD GATE: {ticket_id} ({username}) Notes are HOLD/OBSCURE and mode is MANUAL - NOT auto-approved. Click Approve in the Agent UI.")
        return False
    bank_name = _extract_bank_name_for_site(site_id, bank_str)
    if bank_name not in {k.lower() for k in cfg.get("bank_method_map", {})}: return False
    # Uses per-channel range (channel_amount_ranges) when the site has one —
    # e.g. nekatwin's HSPAY/LNPAY/CSPAY — and falls back to the site-wide
    # auto_approve_min/max_amount otherwise, so this stays consistent with
    # _try_dual_gate_approve / approve_ticket_manual for every site.
    channel_code = _resolve_channel_code_for_site(site_id, cfg, bank_name)
    aa_min, aa_max = _nekatwin_channel_range(cfg, channel_code)
    if not skip_range and not (aa_min <= amount <= aa_max): return False
    lock = website_page_locks[site_id]
    approver = APPROVERS.get(site_id)
    if not approver:
        logger.error(f"[Approve] No approver registered for site '{site_id}'")
        return False
    result = await approver(ticket_id, ticket_uuid, username, bank_str, website_page, lock)
    if result in (True, "already_done"):
        mark_as_auto_approved(username, ticket_id)
        return True
    if result == "status_changed":
        return "status_changed"
    if result == "source_missing":
        logger.warning(f"[Approve] {ticket_id} ({username}): payout source not configured/ambiguous — NOT approved.")
        return "source_missing"
    return False

# ───────── Teams screenshot-paste timing (tune here) ─────────
TEAMS_IMG_WAIT_SECS     = 12    # max seconds to wait for the pasted image to appear in the composer
TEAMS_IMG_SETTLE_SECS   = 1.0   # extra pause once the image looks ready (lets Teams finish processing)
TEAMS_IMG_PASTE_RETRIES = 1     # re-paste this many times if the image never shows up
TEAMS_SEND_VERIFY_SECS  = 6     # after sending, wait this long for the composer to clear

# Snapshot of the composer: how many image/attachment previews are in it,
# how many of them have fully loaded, and whether any upload spinner is still active.
# Enhanced to detect dialogs, spinners, and composer editability.
_TEAMS_COMPOSER_STATE_JS = """() => {
  const ed = document.querySelector("[data-tid='ckeditor']");
  if (!ed) return {found:false, imgs:0, ready:0, busy:0, text:"", hasDialog:false, hasSpinner:false, isEditable:false};
  let root = ed.closest("[data-tid='message-pane-footer']");
  if (!root) {
    root = ed;
    for (let i = 0; i < 5 && root.parentElement; i++) root = root.parentElement;
  }
  const items = Array.from(root.querySelectorAll(
    "[data-tid='ckeditor'] img, img[src^='blob:'], img[src^='data:'], " +
    "[data-tid*='attachment' i], [data-tid*='file-preview' i], [data-tid*='filePreview' i]"
  ));
  const imgs = items.length;
  const ready = items.filter(el => el.tagName !== 'IMG' || (el.complete && el.naturalWidth > 0)).length;
  const busy = root.querySelectorAll(
    "[role='progressbar'], [aria-busy='true'], [data-tid*='progress' i], [data-tid*='uploading' i]"
  ).length;
  
  // Enhanced checks for robustness
  const hasDialog = document.querySelectorAll('[role="dialog"], .ms-Dialog, .ui-dialog').length > 0;
  const hasSpinner = root.querySelectorAll('[class*="spinner" i], [class*="loading" i]').length > 0;
  const isEditable = ed.contentEditable === 'true' || !!ed.querySelector('[contenteditable="true"]');
  
  return {found:true, imgs, ready, busy, text:(ed.innerText || "").trim(), hasDialog, hasSpinner, isEditable};
}"""

async def _teams_composer_state(teams_page) -> dict:
    try:
        return await teams_page.evaluate(_TEAMS_COMPOSER_STATE_JS)
    except Exception:
        return {"found": False, "imgs": 0, "ready": 0, "busy": 0, "text": "", "hasDialog": False, "hasSpinner": False, "isEditable": False}

async def _set_clipboard_image(path: str) -> bool:
    """Put an image on the Windows clipboard. Returns True only if PowerShell succeeded."""
    safe_path = path.replace("'", "''")
    ps_command = f"""
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $src = [System.Drawing.Image]::FromFile('{safe_path}')
    $img = New-Object System.Drawing.Bitmap($src)
    $src.Dispose()
    [System.Windows.Forms.Clipboard]::SetImage($img)
    $img.Dispose()
    """
    try:
        res = await asyncio.to_thread(
            subprocess.run,
            ["powershell", "-NoProfile", "-STA", "-Command", ps_command],
            capture_output=True, timeout=15
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", errors="replace").strip()[:200]
            logger.warning(f"⚠️ Clipboard set failed (rc={res.returncode}): {err}")
            return False
        return True
    except Exception as e:
        logger.warning(f"⚠️ Clipboard set error: {e}")
        return False

# Pastes the image file straight into the Teams composer as a paste event.
# This NEVER touches the Windows clipboard, so whatever the operator copies
# with Ctrl+C at the same time can no longer get sent by mistake.
_TEAMS_SYNTHETIC_PASTE_JS = """async ({b64, mime, name}) => {
  const ed = document.querySelector("[data-tid='ckeditor']");
  if (!ed) return false;
  ed.focus();
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const file = new File([arr], name, {type: mime});
  const dt = new DataTransfer();
  dt.items.add(file);
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  ed.dispatchEvent(ev);
  return true;
}"""

async def _paste_image_synthetic(teams_page, editor, path: str) -> bool:
    import base64, mimetypes
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        mime = mimetypes.guess_type(path)[0] or "image/png"
        try: await editor.click()
        except Exception: pass
        await asyncio.sleep(0.1)
        await teams_page.evaluate(_TEAMS_SYNTHETIC_PASTE_JS, {"b64": b64, "mime": mime, "name": os.path.basename(path)})
        return True
    except Exception as e:
        logger.warning(f"Synthetic paste error: {e}")
        return False

# ═══════════════ ROBUST TEAMS SCREENSHOT SENDING ═══════════════

async def _dismiss_teams_dialogs(teams_page) -> int:
    """Dismiss any blocking Teams dialogs/popups. Returns count dismissed."""
    dismissed_count = 0
    try:
        # Try to close dialogs via close buttons
        close_selectors = [
            'button[aria-label="Close"]',
            'button[title="Close"]',
            '[data-tid="dismiss-button"]',
            '[data-icon-name="Cancel"]',
            'button[aria-label*="close" i]',
            'button[title*="close" i]'
        ]
        for selector in close_selectors:
            try:
                close_buttons = await teams_page.query_selector_all(selector)
                for btn in close_buttons[:2]:  # Max 2 per selector to avoid infinite loop
                    try:
                        if await btn.is_visible():
                            await btn.click()
                            dismissed_count += 1
                            await asyncio.sleep(0.3)
                    except Exception:
                        pass
            except Exception:
                pass
        
        # Press Escape key as fallback (always safe)
        await teams_page.keyboard.press("Escape")
        await asyncio.sleep(0.2)
        
        if dismissed_count > 0:
            logger.debug(f"✅ Dismissed {dismissed_count} Teams dialog(s)")
    except Exception as e:
        logger.debug(f"Dialog dismissal error: {e}")
    return dismissed_count

async def _clear_composer_attachments(teams_page, editor) -> bool:
    """Clear any stuck attachments/uploads from composer."""
    try:
        # Click editor first
        await editor.click()
        await asyncio.sleep(0.2)
        
        # Try to find and remove attachment previews
        remove_js = """() => {
            const root = document.querySelector('[data-tid="ckeditor"]');
            if (!root) return 0;
            
            let removed = 0;
            // Find attachment containers
            const attachments = root.querySelectorAll(
                'img, [data-tid*="attachment"], [data-tid*="file-preview"], ' +
                '[class*="attachment"], [class*="filePreview"]'
            );
            attachments.forEach(elem => {
                try {
                    // Find and click remove/delete button
                    const listItem = elem.closest('[role="listitem"]');
                    if (listItem) {
                        const removeBtn = listItem.querySelector(
                            'button[aria-label*="Remove"], button[title*="Remove"], ' +
                            'button[aria-label*="Delete"], button[title*="Delete"]'
                        );
                        if (removeBtn) {
                            removeBtn.click();
                            removed++;
                            return;
                        }
                    }
                    // If no button, try removing the element directly
                    const parent = elem.parentElement;
                    if (parent) {
                        parent.remove();
                        removed++;
                    }
                } catch (e) {
                    // Ignore individual removal errors
                }
            });
            return removed;
        }
        """
        removed = await teams_page.evaluate(remove_js)
        if removed > 0:
            logger.info(f"🧹 Cleared {removed} stuck attachment(s) from composer")
            await asyncio.sleep(0.5)
        return removed > 0
    except Exception as e:
        logger.debug(f"Composer cleanup error: {e}")
        return False

async def _prepare_composer_for_paste(teams_page, editor, username) -> bool:
    """Prepare composer for image paste: dismiss dialogs, clear stuck state."""
    try:
        # 1. Dismiss any dialogs
        dismissed = await _dismiss_teams_dialogs(teams_page)
        if dismissed > 0:
            logger.debug(f"🧹 [{username}] Dismissed {dismissed} dialog(s)")
        
        # 2. Click editor to focus
        await editor.click()
        await asyncio.sleep(0.3)
        
        # 3. Check composer state
        state = await _teams_composer_state(teams_page)
        
        # 4. If composer has existing images/attachments, clear them
        if state.get("imgs", 0) > 0 or state.get("busy") or state.get("hasSpinner"):
            logger.warning(f"⚠️ [{username}] Composer has existing attachments or is busy, clearing...")
            await _clear_composer_attachments(teams_page, editor)
            await asyncio.sleep(0.5)
        
        # 5. If dialog still present, try escape key
        if state.get("hasDialog"):
            logger.debug(f"🔍 [{username}] Dialog detected, pressing Escape")
            await teams_page.keyboard.press("Escape")
            await asyncio.sleep(0.3)
        
        # 6. Final state check
        final_state = await _teams_composer_state(teams_page)
        is_ready = (final_state.get("found") and 
                   not final_state.get("hasDialog") and
                   final_state.get("isEditable", True))
        
        if is_ready:
            logger.debug(f"✅ [{username}] Composer ready for paste")
        else:
            logger.warning(f"⚠️ [{username}] Composer may not be ready: hasDialog={final_state.get('hasDialog')}, isEditable={final_state.get('isEditable')}")
        
        return is_ready
    except Exception as e:
        logger.warning(f"⚠️ [{username}] Composer prep failed: {e}")
        return False

async def _wait_composer_image(teams_page, base_imgs: int, username: str) -> bool:
    """Wait until a NEW image is in the composer, fully loaded, and no upload is in progress."""
    deadline = time.monotonic() + TEAMS_IMG_WAIT_SECS
    stable = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        st = await _teams_composer_state(teams_page)
        appeared = st.get("imgs", 0) > base_imgs
        loaded = st.get("ready", 0) >= st.get("imgs", 0)
        idle = st.get("busy", 0) == 0
        if appeared and loaded and idle:
            stable += 1
            if stable >= 3:  # ~0.75s stable so we don't catch a half-rendered state
                await asyncio.sleep(TEAMS_IMG_SETTLE_SECS)
                return True
        else:
            stable = 0
    return False

async def _paste_image_and_wait(teams_page, editor, abs_screenshot_file: str, username: str) -> bool:
    """Attach the screenshot and WAIT until it is really in the composer before returning.
    Enhanced with robust error handling, dialog dismissal, and cleanup.
    Method 1 (preferred): direct paste event with the file — no clipboard involved.
    Method 2 (fallback):  Windows clipboard + Ctrl+V — only if method 1 didn't work."""
    
    # Prepare composer before attempting paste
    logger.debug(f"🔍 [{username}] Preparing composer for screenshot paste...")
    prepared = await _prepare_composer_for_paste(teams_page, editor, username)
    if not prepared:
        logger.warning(f"⚠️ [{username}] Composer not ready, attempting paste anyway...")
    
    # Try direct paste method (multiple attempts with cleanup between)
    for attempt in range(TEAMS_IMG_PASTE_RETRIES + 1):
        logger.debug(f"🔍 [{username}] Paste attempt {attempt + 1}/{TEAMS_IMG_PASTE_RETRIES + 1} (direct method)")
        before = await _teams_composer_state(teams_page)
        base = before.get("imgs", 0)
        
        if await _paste_image_synthetic(teams_page, editor, abs_screenshot_file):
            if await _wait_composer_image(teams_page, base, username):
                logger.info(f"🖼️ [{username}] Screenshot attached (direct, attempt {attempt + 1})")
                return True
        
        logger.warning(f"⏳ [{username}] Direct paste failed (attempt {attempt + 1})")
        
        # Clean up before retry
        if attempt < TEAMS_IMG_PASTE_RETRIES:
            logger.debug(f"🧹 [{username}] Cleaning up before retry...")
            await _dismiss_teams_dialogs(teams_page)
            await teams_page.keyboard.press("Escape")
            await asyncio.sleep(0.3)
            await editor.click()
            await asyncio.sleep(0.2)

    # Fallback to clipboard method
    logger.warning(f"↩️ [{username}] Trying clipboard paste fallback")
    
    # Prepare again before clipboard attempt
    await _prepare_composer_for_paste(teams_page, editor, username)
    
    before = await _teams_composer_state(teams_page)
    base = before.get("imgs", 0)
    
    if not await _set_clipboard_image(abs_screenshot_file):
        return False
    
    try:
        await editor.click()
    except Exception:
        pass
    await asyncio.sleep(0.2)
    await teams_page.keyboard.press("Control+v")
    
    if await _wait_composer_image(teams_page, base, username):
        logger.info(f"🖼️ [{username}] Screenshot attached (clipboard fallback)")
        return True
    
    # Final cleanup attempt if still failed
    logger.warning(f"⚠️ [{username}] All paste attempts failed, performing final cleanup")
    await _dismiss_teams_dialogs(teams_page)
    return False

async def _flush_leftover_composer(teams_page, editor, label: str = "") -> bool:
    """If the Teams message box still holds text/an image from an earlier message, SEND it first with Ctrl+Enter
    (instead of wiping it), then wait until the box is empty. Returns True only if something was sent.
    If Ctrl+Enter does not empty the box in time, returns False and the caller clears the box as before."""
    try:
        st = await _teams_composer_state(teams_page)
        if not st.get("found") or not (st.get("text") or st.get("imgs", 0) > 0):
            return False
        logger.info(f"📤 [{label}] Teams box still has an old message ({(st.get('text') or '')[:60]!r}, images={st.get('imgs', 0)}) - sending it with Ctrl+Enter before the new one.")
        try:
            await editor.click()
        except Exception:
            pass
        await asyncio.sleep(0.2)
        await teams_page.keyboard.press("Control+Enter")
        deadline = time.monotonic() + TEAMS_SEND_VERIFY_SECS
        while time.monotonic() < deadline:
            await asyncio.sleep(0.4)
            st = await _teams_composer_state(teams_page)
            if st.get("found") and not st.get("text") and st.get("imgs", 0) == 0:
                logger.info(f"✅ [{label}] Old message sent, Teams box is empty - continuing with the new message.")
                await asyncio.sleep(0.3)
                return True
        logger.warning(f"⚠️ [{label}] Teams box still not empty after Ctrl+Enter - it will be cleared instead.")
        return False
    except Exception as e:
        if _is_browser_closed_error(e):
            raise
        logger.debug(f"Leftover flush error: {e}")
        return False

# ───────── Second Teams tab: used ONLY for INVALID / NO MATCH screenshot notices ─────────
NOTIFY_SEND_TIMEOUT_SECS = 120      # one stuck notice may not hold the line longer than this
NOTIFY_TAB_IDLE_CLOSE_SECS = 600    # close the notice tab after this long with no notice (saves RAM)
SS_NOTIFY_MAX_TRIES = 3
_notify_page = None
_notify_lock = None
_notify_tasks: dict = {}            # ticket_id -> asyncio.Task (only touched on the Playwright loop)
_notify_last_used = 0.0

def _reset_notify_tab():
    global _notify_page, _notify_lock
    _notify_page, _notify_lock = None, asyncio.Lock()
    _notify_tasks.clear()

async def _ensure_notify_page(main_page):
    """Return the notice tab, opening it if it is missing or was closed. Never returns the main Teams tab."""
    global _notify_page
    if _notify_page is not None and not _notify_page.is_closed() and _notify_page is not main_page:
        return _notify_page
    context = main_page.context
    key = TEAMS_URL.split("://", 1)[-1].rstrip("/")
    page = next((p for p in context.pages if p is not main_page and key in (p.url or "")), None)
    if page is None:
        page = await context.new_page()
        await page.goto(TEAMS_URL, timeout=30000)
        await asyncio.sleep(8)
        logger.info("🆕 [TeamsNotify] Opened the second Teams tab for screenshot notices.")
    _notify_page = page
    return page

async def _run_notice(main_page, ticket_id, gc_name, username, status, ss_file, site_name):
    """Notices wait here one after another. True = sent, False = failed, None = not needed / site paused."""
    global _notify_last_used
    async with _notify_lock:
        site_id, _ = _split_ticket(ticket_id)
        with screenshot_lock:
            wanted = ticket_id in pending_screenshot_checks
        if not wanted or not is_site_enabled(site_id):
            return None
        page = None
        try:
            page = await _ensure_notify_page(main_page)
            sent = await asyncio.wait_for(send_teams_notification(page, gc_name, username, status, ss_file, site_name),
                                          timeout=NOTIFY_SEND_TIMEOUT_SECS)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"❌ [TeamsNotify] Notice for {ticket_id} ({username}) crashed: {e}")
            sent = False
        if not sent and page is not None and not page.is_closed():
            try:
                await page.reload(timeout=20000); await asyncio.sleep(3)   # unstick the notice tab only
            except Exception as e:
                logger.warning(f"⚠️ [TeamsNotify] Could not reload the notice tab: {e}")
        _notify_last_used = time.monotonic()
        return sent

async def _close_idle_notify_tab():
    global _notify_page
    if _notify_page is None or any(not t.done() for t in _notify_tasks.values()):
        return
    if time.monotonic() - _notify_last_used > NOTIFY_TAB_IDLE_CLOSE_SECS:
        page, _notify_page = _notify_page, None
        if not page.is_closed():
            await page.close()
            logger.info("🧹 [RAM] Closed the idle notice tab (it reopens for the next notice).")

async def send_teams_notification(teams_page, gc_name, username, status, screenshot_file, website_name=""):
    if True:   # runs on the notice tab; _run_notice holds its lock, so the main tab is never blocked
        try:
            try:
                target = teams_page.get_by_text(gc_name, exact=True).first
                await asyncio.wait_for(target.click(), timeout=10)
            except Exception:
                target = teams_page.get_by_text(gc_name).first
                await asyncio.wait_for(target.click(), timeout=10)
            await asyncio.sleep(2.5)
            editor = await asyncio.wait_for(teams_page.wait_for_selector("[data-tid='ckeditor']"), timeout=10)
            await editor.click(); await asyncio.sleep(0.5)
            await _flush_leftover_composer(teams_page, editor, f"notify:{username}")   # send the old leftover message first
            all_gc_names = [v for sid in SITE_IDS for v in site_cfg(sid).get("teams_gc_map", {}).values()]
            is_shared = all_gc_names.count(gc_name) > 1
            site_suffix = f" {website_name}" if (is_shared and website_name) else ""
            status_label = "INVALID" if status == "INVALID" else "NO MATCH"
            msg = f"⚠️ {username} {status_label}{site_suffix}"
            await teams_page.keyboard.type(msg, delay=10); await asyncio.sleep(0.2)

            abs_screenshot_file = (screenshot_file if (screenshot_file and os.path.isabs(screenshot_file)) else (_runtime_path(screenshot_file) if screenshot_file else ""))
            if abs_screenshot_file and os.path.exists(abs_screenshot_file):
                await teams_page.keyboard.press("Shift+Enter"); await asyncio.sleep(0.3)
                try:
                    ok = await _paste_image_and_wait(teams_page, editor, abs_screenshot_file, username)
                    if not ok:
                        logger.warning(f"⚠️ [{username}] Screenshot never showed up in composer — sending text only.")
                except Exception as e:
                    logger.warning(f"⚠️ [{username}] Could not attach screenshot: {e}")
            elif screenshot_file:
                logger.warning(f"⚠️ [{username}] Screenshot file missing: {abs_screenshot_file}")

            # Dismiss any dialogs that appeared after paste
            await asyncio.sleep(0.3)
            logger.debug(f"🔍 [{username}] Checking for dialogs before send...")
            await _dismiss_teams_dialogs(teams_page)
            
            # Verify no dialog is blocking
            state = await _teams_composer_state(teams_page)
            if state.get("hasDialog"):
                logger.warning(f"⚠️ [{username}] Dialog still present, pressing Escape")
                await teams_page.keyboard.press("Escape")
                await asyncio.sleep(0.3)
            
            # Now send
            logger.debug(f"🔍 [{username}] Sending message...")
            await teams_page.keyboard.press("Control+Enter")

            # Verify the message actually went out (composer cleared); retry the send with cleanup if not.
            sent = False
            for send_try in range(3):  # Increased from 2 to 3 attempts
                deadline = time.monotonic() + TEAMS_SEND_VERIFY_SECS
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.4)
                    st = await _teams_composer_state(teams_page)
                    
                    # Composer cleared = sent successfully
                    if st.get("found") and not st.get("text") and st.get("imgs", 0) == 0:
                        sent = True
                        break
                    
                    # If dialog appeared, dismiss it
                    if st.get("hasDialog"):
                        logger.debug(f"🧹 [{username}] Dialog appeared during send, dismissing...")
                        await _dismiss_teams_dialogs(teams_page)
                        await asyncio.sleep(0.2)
                
                if sent:
                    break
                
                if send_try < 2:
                    logger.warning(f"⏳ [{username}] Send attempt {send_try + 1} failed, retrying...")
                    
                    # Cleanup before retry
                    await _dismiss_teams_dialogs(teams_page)
                    await teams_page.keyboard.press("Escape")
                    await asyncio.sleep(0.3)
                    
                    # Focus and try again
                    try:
                        await editor.click()
                    except Exception:
                        pass
                    await asyncio.sleep(0.2)
                    await teams_page.keyboard.press("Control+Enter")
            await asyncio.sleep(0.5)
            if not sent:   # empty the box, so the retry cannot send this message twice
                await editor.click()
                await teams_page.keyboard.press("Control+a")
                await teams_page.keyboard.press("Backspace")
                await _clear_composer_attachments(teams_page, editor)
            if sent:
                logger.info(f"✅ Teams notification sent for {username}")
            else:
                logger.warning(f"⚠️ Teams notification for {username}: could not confirm it was sent (check the chat).")
            return sent
        except Exception as e:
            logger.error(f"❌ Failed to send Teams notification for {username}: {e}")
            return False

SS_CHECK_TAGS = ("FIRST WITHDRAWAL", "OPTIONAL BANK", "OBSCURE NOTE", "NOTE HOLD")

def _needs_ss_check(tags) -> bool:
    return any(t in (tags or []) for t in SS_CHECK_TAGS)

def _enqueue_ss_check(ticket, site_id):
    queue_screenshot_check(ticket["ticket_id"], ticket["ticket_uuid"], ticket["username"],
        ticket["bank_holder_name"], ticket["tags"], ticket["bank_str"], ticket["amount"],
        ticket.get("account_number", ""), ticket.get("website_name", ""), ticket.get("gc_name") or "")
    bank = _extract_bank_name_for_site(site_id, ticket["bank_str"])
    if config.get("auto_screenshot_enabled", True) and checker_config.get("enabled") and _checker_devices():
        _checker_enqueue_job({"ticket_id": ticket["ticket_id"], "ticket_uuid": ticket["ticket_uuid"],
            "username": ticket["username"], "account_number": ticket.get("account_number", ""),
            "bank": bank, "website": ticket.get("website_name", ""),
            "bank_holder_name": ticket["bank_holder_name"]})
    else:
        logger.warning(f"⏸️ Checker not configured — {ticket['ticket_id']} stays BLOCKED until resolved.")

def queue_screenshot_check(ticket_id, ticket_uuid, username, bank_holder_name, tags, bank_str="", amount=0, account_number="", website_name="", gc_name=""):
    if not _needs_ss_check(tags): return
    if not checker_config.get("enabled") or not _checker_devices():
        logger.warning(f"⚠️ Checker not enabled/configured — {ticket_id} ({username}) will be BLOCKED from approval until a screenshot device is configured.")
    with screenshot_lock:
        pending_screenshot_checks[ticket_id] = {"ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_str, "tags": tags, "retries": 0, "error_retries": 0, "next_check_time": datetime.datetime.now().isoformat(), "created_at": datetime.datetime.now().isoformat(), "paused_at": None, "remark_filled": False, "amount": amount, "account_number": account_number, "website_name": website_name, "screenshot_file": "", "extracted_name": "", "needs_remark_fill": False, "remark_result": "", "gc_name": gc_name}
    save_screenshot_pending()
    logger.info(f"📋 Queued screenshot check: {username} (Ticket: {ticket_id})")

def _checker_pause_clock(site_id: str) -> bool:
    changed = False
    stamp = datetime.datetime.now().isoformat()
    with screenshot_lock:
        for tid, info in pending_screenshot_checks.items():
            if not isinstance(info, dict) or info.get("remark_filled"):
                continue
            if _split_ticket(tid)[0] != site_id:
                continue
            if not info.get("paused_at"):
                info["paused_at"] = stamp
                changed = True
    if changed:
        save_screenshot_pending()
    return changed

def _checker_resume_clock(site_id: str) -> bool:
    changed = False
    now = datetime.datetime.now()
    with screenshot_lock:
        for tid, info in pending_screenshot_checks.items():
            if not isinstance(info, dict) or info.get("remark_filled"):
                continue
            if _split_ticket(tid)[0] != site_id:
                continue
            paused_at = info.get("paused_at")
            if not paused_at:
                continue
            try:
                paused_dt = datetime.datetime.fromisoformat(paused_at)
                delta = (now - paused_dt).total_seconds()
                if delta > 0:
                    created_at = info.get("created_at")
                    if created_at:
                        info["created_at"] = (datetime.datetime.fromisoformat(created_at) + datetime.timedelta(seconds=delta)).isoformat()
                    else:
                        info["created_at"] = now.isoformat()
            except Exception:
                pass
            info["paused_at"] = None
            info["next_check_time"] = now.isoformat()
            changed = True
    if changed:
        save_screenshot_pending()
    return changed

def _checker_job_for_pending(ticket_id: str, info: dict) -> dict:
    site_id, _ = _split_ticket(ticket_id)
    return {"ticket_id": ticket_id, "ticket_uuid": info.get("ticket_uuid", ""),
            "username": info.get("username", ""), "account_number": info.get("account_number", ""),
            "bank": _extract_bank_name_for_site(site_id, info.get("bank_str", "")),
            "website": info.get("website_name", ""),
            "bank_holder_name": info.get("bank_holder_name", "")}

def _requeue_unfinished_screenshot_checks(reason: str = "") -> int:
    if not (config.get("auto_screenshot_enabled", True) and checker_config.get("enabled") and _checker_devices()):
        return 0
    with screenshot_lock:
        pending = [(tid, dict(info)) for tid, info in pending_screenshot_checks.items() if isinstance(info, dict)]
    queued = 0
    for tid, info in pending:
        if info.get("remark_filled") or info.get("remark_result") or info.get("needs_remark_fill"):
            continue
        if _checker_enqueue_job(_checker_job_for_pending(tid, info)):
            queued += 1
    if queued:
        logger.info(f"🔁 [Checker] Re-queued {queued} unfinished screenshot check(s){' (' + reason + ')' if reason else ''}.")
    return queued

async def process_screenshot_checks(website_page, teams_page):
    """Lock is only held while snapshotting due_tickets; the per-ticket loop
    below re-acquires it briefly and never nests acquisitions."""
    now = datetime.datetime.now()
    with screenshot_lock:
        due_tickets = [tid for tid, info in pending_screenshot_checks.items() if not info.get("remark_filled") and not info.get("paused_at") and datetime.datetime.fromisoformat(info.get("next_check_time", now.isoformat())) <= now]
    await _close_idle_notify_tab()

    for ticket_id in due_tickets:
        with screenshot_lock:
            info = pending_screenshot_checks.get(ticket_id)
        if not info: continue

        task = _notify_tasks.get(ticket_id)
        if task is not None and not task.done():
            continue   # its notice is still waiting / sending on the notice tab

        ss_site_id, _ = _split_ticket(ticket_id)
        if not is_site_enabled(ss_site_id):
            # Site paused — leave this check exactly where it is; don't burn
            # a retry or let the hard-timeout clock advance while disabled.
            with screenshot_lock:
                info["next_check_time"] = (datetime.datetime.now() + datetime.timedelta(seconds=5)).isoformat()
            continue

        username = info.get("username", "")

        created_at_str = info.get("created_at", "")
        if created_at_str:
            try:
                created_at = datetime.datetime.fromisoformat(created_at_str)
                age_secs = (datetime.datetime.now() - created_at).total_seconds()
                if age_secs > SCREENSHOT_CHECK_HARD_TIMEOUT_SECS and not info.get("remark_filled") and not info.get("paused_at") and task is None:
                    logger.warning(f"⏱️ Screenshot check timed out after {int(age_secs)}s for {ticket_id} ({username})")
                    with screenshot_lock:
                        info["remark_filled"] = True; info["remark_result"] = "SS ERROR"; info["needs_remark_fill"] = False
                    save_screenshot_pending()
                    if _is_reply_approved(ticket_id): _try_dual_gate_approve(ticket_id)
                    move_to_ss_errors(ticket_id, "SS ERROR", info)
                    continue
            except Exception: pass

        with state_lock:
            is_rejected = ticket_id in rejected_tickets_global
            is_approved = ticket_id in approved_tickets_global
            is_pending  = ticket_id in pending_approvals
            is_queued   = ticket_id in queued_tickets_global
        is_dismissed = info.get("dismissed", False)

        if is_rejected or is_approved or (not is_pending and not is_queued and not is_dismissed):
            with screenshot_lock:
                info["remark_filled"] = True; info["remark_result"] = "ALREADY_PROCESSED"
            save_screenshot_pending()
            continue

        # ✅ FIX: Check if screenshot result is VALID before allowing Teams approval to trigger dual_gate_approve
        if _is_reply_approved(ticket_id):
            ss_result = info.get("remark_result", "")
            if info.get("remark_filled") and ss_result and ss_result != "VALID":
                logger.info(f"⚠️ [DualGate] {ticket_id} ({username}) Teams approved but screenshot={ss_result} (not VALID) — blocking auto-approve, needs manual review")
                # Don't call _try_dual_gate_approve here — keep in pending for manual decision
            elif info.get("remark_filled") and ss_result == "VALID":
                logger.info(f"✅ [DualGate] {ticket_id} ({username}) Teams approved + screenshot=VALID → triggering dual-gate")
                _try_dual_gate_approve(ticket_id)
            elif not info.get("remark_filled"):
                logger.info(f"⏳ [DualGate] {ticket_id} ({username}) Teams approved but screenshot check still pending — waiting for result")
                # Screenshot check still in progress, don't approve yet
        
        if info.get("needs_remark_fill") and info.get("remark_result"):
            result = info["remark_result"]
        else:
            next_time = (datetime.datetime.now() + datetime.timedelta(seconds=5)).isoformat()
            with screenshot_lock:
                info["next_check_time"] = next_time
            save_screenshot_pending()
            continue

        if result == "VALID":
            with screenshot_lock:
                info["remark_filled"] = True; info["remark_result"] = "VALID"; info["needs_remark_fill"] = False
            save_screenshot_pending()
            logger.info(f"✅ Screenshot VALID: {ticket_id} ({username})")
            _try_dual_gate_approve(ticket_id)
            with state_lock:
                _p = pending_approvals.get(ticket_id) or {}
            _auto_hold = False   # a Teams reply is ALWAYS required for HOLD/OBSCURE (handled by _try_dual_gate_approve)
            if _auto_hold:
                approve_ticket_manual(username, ticket_id, "AUTO HOLD")

        elif result in ("NO MATCH", "NO_MATCH_FOUND", "INVALID"):
            status = "INVALID" if result == "INVALID" else "NO MATCH"
            gc_name = info.get("gc_name", ""); ss_file = info.get("screenshot_file", ""); site_name = info.get("website_name", "")
            # Send first, finish the check only afterwards, so a failed notice is retried.
            if gc_name and teams_page and is_site_enabled(ss_site_id):
                task = _notify_tasks.pop(ticket_id, None)
                if task is None or task.cancelled():
                    _notify_tasks[ticket_id] = asyncio.create_task(_run_notice(
                        teams_page, ticket_id, gc_name, username, status, ss_file, site_name))
                    continue   # do not wait; the result is picked up on a later pass
                sent_ok = task.result()
                if sent_ok is None:
                    continue
                if not sent_ok:
                    tries = info.get("notify_tries", 0) + 1
                    with screenshot_lock:
                        info["notify_tries"] = tries
                        info["next_check_time"] = (datetime.datetime.now() + datetime.timedelta(seconds=10)).isoformat()
                    save_screenshot_pending()
                    if tries < SS_NOTIFY_MAX_TRIES:
                        logger.warning(f"🔁 {status} notice for {ticket_id} ({username}) not posted (try {tries}/{SS_NOTIFY_MAX_TRIES}) - retrying in 10s")
                        continue
                    logger.error(f"❌ {status} notice for {ticket_id} ({username}) could NOT be posted - moving to SS Errors, tell the team manually.")
            with screenshot_lock:
                info["remark_filled"] = True; info["remark_result"] = status; info["needs_remark_fill"] = False
            save_screenshot_pending()
            logger.info(f"⏸️ Screenshot {status} for {ticket_id} ({username})")
            move_to_ss_errors(ticket_id, status, info)

        elif result == "SS ERROR":
            with screenshot_lock:
                info["remark_filled"] = True; info["remark_result"] = "SS ERROR"; info["needs_remark_fill"] = False
            save_screenshot_pending()
            logger.info(f"⏸️ Screenshot SS ERROR for {ticket_id} ({username})")
            move_to_ss_errors(ticket_id, "SS ERROR", info)

def _reconcile_screenshot_gates():
    with state_lock: pending_snapshot = dict(pending_approvals)
    with screenshot_lock: existing_ss_ids = set(pending_screenshot_checks.keys())
    for tid, info in pending_snapshot.items():
        tags = info.get("tags", [])
        if _needs_ss_check(tags) and tid not in existing_ss_ids:
            logger.warning(f"⚠️ RECONCILE: {tid} ({info.get('username','')}) missing its screenshot-check record — re-creating.")
            queue_screenshot_check(tid, info.get("ticket_uuid", ""), info.get("username", ""), info.get("bank_holder_name", ""), tags, info.get("bank_str", ""), info.get("amount", 0), info.get("account_number", ""), info.get("website_name", ""), info.get("gc_name", ""))

def approve_ticket(username, ticket_id, gc_name, reply_text, replied_by="", reason=""):
    with state_lock:
        sent_msg = pending_approvals.get(ticket_id, {}).get("sent_message", "")
        pending_info = pending_approvals.get(ticket_id, {})
        approved_tickets_global[ticket_id] = {"ticket_id": ticket_id, "username": username, "gc_name": gc_name, "sent_message": sent_msg, "reply_text": reply_text[:120], "replied_by": replied_by, "timestamp": datetime.datetime.now().isoformat(), "reason": reason}
        pending_approvals.pop(ticket_id, None); ticket_sent_time.pop(ticket_id, None); _release_username(username, ticket_id)
        with processed_reply_hashes_lock:
            stale = [h for h in processed_reply_hashes if ticket_id in h]
            for h in stale: processed_reply_hashes.discard(h)
        for gc, order_list in gc_ticket_send_order.items():
            if ticket_id in order_list: order_list.remove(ticket_id)
    save_approved(); save_pending()
    logger.info(f"✅ Approved: {ticket_id} / {username} (reason: {reason})")

SS_ERROR_AUTO_MOVE = False   # NO MATCH / INVALID / SS ERROR tickets leave Pending and go to the "SS Errors" tab

def _is_ss_error_entry(v) -> bool:
    return str((v or {}).get("reason", "")).startswith("ss_")

def move_to_ss_errors(ticket_id: str, result: str, info: dict) -> bool:
    """Screenshot check failed (NO MATCH / INVALID / SS ERROR): take the ticket OUT of Pending and park it
    in the SS Errors tab so Pending only holds tickets that still need a decision. Stored in the rejected
    store with reason 'ss_*' (so it persists, is trimmed and is skipped by the scraper like any rejected
    ticket) and shown in its own tab instead of the Rejected tab."""
    if not SS_ERROR_AUTO_MOVE: return False
    with state_lock: pend = dict(pending_approvals.get(ticket_id) or {})
    if not pend: return False
    username = info.get("username") or pend.get("username", "")
    gc_name = info.get("gc_name") or pend.get("gc_name", "")
    reject_ticket(username, ticket_id, gc_name, f"SS {result}", replied_by="SS CHECK", reason="ss_" + result.lower().replace(" ", "_"))
    with state_lock:
        rec = rejected_tickets_global.get(ticket_id)
        if rec is not None:
            rec.update({"ss_result": result, "extracted_name": info.get("extracted_name", ""),
                        "bank_holder_name": info.get("bank_holder_name") or pend.get("bank_holder_name", ""),
                        "screenshot_file": info.get("screenshot_file", ""), "website_name": info.get("website_name", "") or pend.get("website_name", "")})
    save_rejected()
    logger.info(f"🧹 [SS Errors] {ticket_id} ({username}) moved out of Pending → SS Errors tab ({result})")
    return True

def reject_ticket(username, ticket_id, gc_name, reply_text, replied_by="", reason=""):
    with state_lock:
        sent_msg = pending_approvals.get(ticket_id, {}).get("sent_message", ""); tags = pending_approvals.get(ticket_id, {}).get("tags", []); amount = pending_approvals.get(ticket_id, {}).get("amount", 0)
        rejected_tickets_global[ticket_id] = {"ticket_id": ticket_id, "username": username, "gc_name": gc_name, "sent_message": sent_msg, "reply_text": reply_text[:120], "replied_by": replied_by, "timestamp": datetime.datetime.now().isoformat(), "reason": reason, "tags": tags, "amount": amount}
        pending_approvals.pop(ticket_id, None); ticket_sent_time.pop(ticket_id, None); _release_username(username, ticket_id)
        with processed_reply_hashes_lock:
            stale = [h for h in processed_reply_hashes if ticket_id in h]
            for h in stale: processed_reply_hashes.discard(h)
        for gc, order_list in gc_ticket_send_order.items():
            if ticket_id in order_list: order_list.remove(ticket_id)
    save_pending(); save_rejected()
    logger.info(f"❌ Rejected: {ticket_id} / {username} (reason: {reason})")

# ═══════════════ TEAMS TEXT HELPERS ═══════════════
def clean_teams_dom_text(raw_text: str) -> str:
    if not raw_text: return ""
    cleaned = re.sub(r"(\d+\s+[a-zA-Z0-9\s]+?\s+react(?:ion)?s?\.?\s*)+", "", raw_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"^Begin Reference,\s*.*?(?=\bby\b)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+by\s+[A-Za-z][\w\s\.\-']*?(?=\s+\d{1,2}/\d{1,2}/\d{4}|\s+CHAT BOT|\s*$)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+([^\s][\w\.\'\-\s]*?[^\s])\s+\1(?:\s|$)", " ", cleaned, flags=re.IGNORECASE | re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()

# The bot's OWN help line contains "help" / "check". Remove it first, otherwise a reply that quotes the
# bot's message is mistaken for chit-chat and ignored.
_HELP_FORMAT_RE = re.compile(r"\bHELP CHECK THIS .{1,140}? IF CAN WD\b|\bHELP DOUBLE CHECK THIS ID PO THANKS\b", re.IGNORECASE)

def is_conversational_message(text: str) -> bool:
    lower = _HELP_FORMAT_RE.sub(" ", text.lower())
    if "help" in lower or "tolong" in lower or "bantu" in lower: return True
    bank_indicators = ["dana", "gopay", "ovo", "shopee", "bca", "bni", "bri", "mandiri"]
    if any(phrase in lower for phrase in ["check", "cek", "verify", "verif"]):
        if any(bank in lower for bank in bank_indicators): return True
    return False

def is_bot_own_message(raw_text: str, gc_sent_messages: dict) -> bool:
    if not raw_text: return False
    raw_text = _normalize_for_match(raw_text)
    clean_raw = re.sub(r"\b([a-zA-Z])\s+(?=[a-zA-Z]\b)", r"\1", raw_text)
    clean_raw = re.sub(r"\s+", " ", clean_raw).strip()
    clean_lower = clean_raw.lower()
    if clean_lower in {"can", "ca", "gas", "ok", "oke", "rej", "reject", "pro", "process", "yes", "gass", "gasss", "lanjut", "proses", "acc", "boleh"}:
        return False
    for sent_msg in gc_sent_messages.keys():
        msg = _normalize_for_match(sent_msg)
        if not msg: continue
        msg_lower = msg.lower()
        if clean_lower == msg_lower: return True
        if clean_lower.startswith(msg_lower):
            remainder = clean_lower[len(msg_lower):].strip()
            if not remainder or re.match(r"^\d+\s+\w+\s+react", remainder): return True
        if msg_lower in clean_lower:
            idx = clean_lower.find(msg_lower)
            after_msg = clean_lower[idx + len(msg_lower):].strip()
            if after_msg.startswith("by ") or " by " in after_msg[:30]: return True
            if clean_lower.count(msg_lower) >= 2: return True
    return False

def _resolve_bulk_targets_in_order(gc_name: str, gc_pending: list) -> list:
    """When several tickets are eligible for a bulk reply, resolve them in the
    order they were actually SENT to this GC, so a single 'can' approves
    the oldest-first, matching operator expectation."""
    with state_lock:
        order = gc_ticket_send_order.get(gc_name, [])
        pending_ids = set(tid for tid, _ in gc_pending)
        result = []
        for tid in order:
            if tid in pending_ids:
                u = next((u for t, u in gc_pending if t == tid), None)
                if u: result.append((tid, u))
    return result

_RESIDUE_TAG_GROUP_RE = re.compile(
    r"\(\s*(?:new|opt|optional bank|big-a|big amount|manual|manual process|auto|auto approve|always send|others?)"
    r"(?:\s*\|\s*[\w\- ]+?)*\s*\)", re.IGNORECASE)
_RESIDUE_TICKET_TAG_RE = re.compile(r"(?<![\w])#[0-9a-z]{3,4}(?![\w])", re.IGNORECASE)
_RESIDUE_AMOUNT_RE = re.compile(r"(?<![\w])(?:rp\.?\s*)?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?(?![\w])", re.IGNORECASE)

def _strip_bot_format_residue(text: str) -> str:
    """Remove pieces of the bot's OWN message that can leak into a reply's text (quote preview /
    operator copy-paste): the '#1234' ticket tag, the '( NEW | BIG-A )' label group and the amount.
    Without this, '#1234' trips the ID-like-token block and 'big-a' / the amount count as 'extra words',
    so a plain 'can' reply gets ignored."""
    t = _RESIDUE_TAG_GROUP_RE.sub(" ", text)
    t = _RESIDUE_TICKET_TAG_RE.sub(" ", t)
    t = _RESIDUE_AMOUNT_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_auto_reject(reply_text: str, pending_names: list) -> dict:
    """Strict reader for "<username> rej [remark]". Returns {username_lower: REMARK}."""
    if not reply_text or not pending_names:
        return {}
    text = unicodedata.normalize("NFKC", reply_text)
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text).replace("\u2019", "'")
    text = _strip_bot_format_residue(text)
    toks = text.split()
    names = {u.lower() for u in pending_names if u}

    def n(t):
        return t.strip(".,!?;:'\"()[]@").lower()

    starts, ambiguous = [], False
    for i in range(len(toks) - 1):
        if n(toks[i]) in names:
            nxt = n(toks[i + 1])
            if nxt in AUTO_REJECT_WORDS:
                starts.append(i)
            elif nxt in APPROVAL_KEYWORDS or nxt in REJECTION_WORDS or nxt in _NEGATORS:
                ambiguous = True
    if ambiguous or not starts or starts[0] != 0:
        return {}
    out = {}
    for k, s in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(toks)
        remark = " ".join(toks[s + 2:end]).strip()
        remark = re.sub(r"^[\-:,.]+\s*", "", remark).strip()[:AUTO_REJECT_REMARK_MAX].strip()
        if AUTO_REJECT_REMARK_UPPER:
            remark = remark.upper()
        out[n(toks[s])] = remark or AUTO_REJECT_DEFAULT_REMARK
    return out

# ---- PATCH START: read reject replies that quote the bot's NO MATCH / INVALID alert ----
_ALERT_QUOTE_RE = re.compile(
    r"^\s*(?:by\s+)?chat bot\s+\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}\s*[ap]m\s+"
    r"\u26a0\ufe0f?\s*\S+\s+(?:no match|invalid)\b(?:[^\U0001F4C4]{0,30}\U0001F4C4)?\s*", re.I)

_parse_auto_reject_original = parse_auto_reject

def parse_auto_reject(reply_text: str, pending_names: list) -> dict:
    text = unicodedata.normalize("NFKC", reply_text or "")
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text)
    return _parse_auto_reject_original(_ALERT_QUOTE_RE.sub("", text), pending_names)
# ---- PATCH END ----

def _auto_reject_remark_for(reply_text: str, username: str, pending_names: list):
    if not config.get("auto_reject_enabled", True):
        return None
    return parse_auto_reject(reply_text, pending_names).get((username or "").lower())

def _queue_auto_reject(ticket_id: str, username: str, remark: str) -> bool:
    """Queue the website Reject click (fills the remark, clicks Reject, confirms the popup)."""
    with state_lock:
        ticket_uuid = pending_approvals.get(ticket_id, {}).get("ticket_uuid", "")
    if not ticket_uuid:
        logger.warning(f"  ⚠️ Auto-reject: no ticket_uuid for {username} ({ticket_id}) - reject it manually on the site")
        return False
    approve_queue.put({"type": "auto_reject", "ticket_id": ticket_id, "ticket_uuid": ticket_uuid,
                       "username": username, "remark": remark})
    logger.info(f"  📨 Auto-reject queued (website click): {username} ({ticket_id}) remark='{remark}'")
    return True

def _process_reject_reply(ticket_id: str, username: str, reply_text: str, pending_names: list,
                          gc_name: str = "", replied_by: str = "") -> bool:
    """A valid '<user> rej|reject|re <remark>' reply: click Reject on the website (Mystic/Persikwin),
    then record the ticket in the Rejected tab and remove it from Pending."""
    remark = _auto_reject_remark_for(reply_text, username, pending_names)
    if not remark:
        return False
    site_id, _ = _split_ticket(ticket_id)
    if site_id in ("mystic", "persikwin"):
        _queue_auto_reject(ticket_id, username, remark)
    else:
        logger.warning(f"  ⚠️ [{site_id}] has no website auto-reject - reject {username} ({ticket_id}) MANUALLY on the site.")
    reject_ticket(username, ticket_id, gc_name, reply_text, replied_by=replied_by, reason="py_reject_reply")
    logger.info(f"  ❌ Reject reply handled: {username} ({ticket_id}) remark='{remark}' - recorded in the Rejected tab")
    return True

async def auto_reject_ticket(ticket_id, ticket_uuid, username, remark, website_page_lock, website_page):
    """Fills the Mystic remark, clicks Reject and confirms the popup."""
    await website_page_lock.acquire()
    is_approving_flag.set()
    logger.info(f"  🚀 AUTO-REJECT started: {username} ({ticket_id}) remark='{remark}'")
    try:
        filled = await asyncio.wait_for(
            website_page.evaluate(
                """(args) => {
                    const input = document.getElementById('remark' + args.uuid);
                    if (!input) return false;
                    input.value = args.remarkText;
                    input.dispatchEvent(new Event('input',  { bubbles: true }));
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                    return true;
                }""",
                {"uuid": ticket_uuid, "remarkText": remark}
            ), timeout=10)
        if not filled:
            logger.warning(f"  ⚠️ Remark input not found for {ticket_uuid}")
        clicked = await asyncio.wait_for(
            website_page.evaluate(
                """(args) => {
                    for (const link of document.querySelectorAll('a.btn')) {
                        const oc = link.getAttribute('onclick') || '';
                        if (oc.includes(args.marker) && oc.includes(args.uuid)) {
                            link.click(); return true;
                        }
                    }
                    return false;
                }""",
                {"uuid": ticket_uuid, "marker": REJECT_ONCLICK_MARKER}
            ), timeout=10)
        if not clicked:
            logger.warning(f"  ⚠️ Reject button not found for {username} ({ticket_id})")
            return "not_found"
        await asyncio.sleep(0.5)
        try:
            await asyncio.wait_for(
                website_page.wait_for_selector(".swal2-popup.swal2-show", state="visible"), timeout=5)
            await asyncio.sleep(0.5)
            box = await website_page.query_selector(
                ".swal2-popup.swal2-show textarea.swal2-textarea, .swal2-popup.swal2-show input.swal2-input")
            if box and await box.is_visible():
                try:
                    if not (await box.input_value()).strip():
                        await box.fill(remark)
                except Exception:
                    pass
            await asyncio.wait_for(
                website_page.click(".swal2-popup.swal2-show button.swal2-confirm"), timeout=5)
        except asyncio.TimeoutError:
            logger.error(f"  ❌ Reject confirm popup timed out for {username}")
            return False
        except Exception as e:
            if _is_browser_closed_error(e):
                raise
            logger.error(f"  ❌ Reject confirm popup failed: {e}")
            return False
        await asyncio.sleep(0.5)
        try:
            await asyncio.wait_for(
                website_page.wait_for_selector(".swal2-icon-success.swal2-show", state="visible"), timeout=6)
            try:
                await asyncio.wait_for(
                    website_page.click(".swal2-icon-success.swal2-show button.swal2-confirm"), timeout=4)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(website_page.click(".swal2-container"), timeout=3)
                except Exception:
                    pass
        except asyncio.TimeoutError:
            logger.warning(f"  ⚠️ Reject success popup timed out for {username}")
            return False
        except Exception as e:
            if _is_browser_closed_error(e):
                raise
            logger.warning(f"  ⚠️ Reject success popup error for {username}: {e}")
            return False
        logger.info(f"  🎉 AUTO-REJECT SUCCESS: {username} ({ticket_id}) | Remark: {remark}")
        return True
    finally:
        is_approving_flag.clear()
        website_page_lock.release()

def _is_bot_alert_item(raw_text: str) -> bool:
    """The bot's own '⚠️ user NOT SAME NAME' / 'INVALID / FAILED ACCOUNT' post (sender CHAT BOT). It is NOT an
    operator reply - without this it could be read as a reject/approve for the tickets above it."""
    t = _normalize_for_match(raw_text).lower()
    if t.lstrip().startswith("begin reference"):
        return False
    return "⚠" in t and (
        "not same name" in t
        or "invalid / failed account" in t
        or "invalid" in t
        or "no match" in t
    )

def _known_usernames() -> set:
    """Every username the bot has seen on a ticket (pending, approved, rejected). Used so a reply that is
    addressed to SOMEONE ELSE (e.g. 'ucuprispek rej first') is never applied to the other tickets."""
    names = set()
    try:
        for d in (pending_approvals, approved_tickets_global, rejected_tickets_global):
            for v in list(d.values()):
                u = (v or {}).get("username", "") if isinstance(v, dict) else ""
                if u: names.add(str(u).lower())
    except Exception:
        pass
    return names

def _reply_addressed_to_other(words, pending_names_lower, all_keywords) -> bool:
    """True when the reply mentions a username that is NOT one of the pending tickets of this GC
    (an old/other-GC ticket, or a username-looking word such as 'abc123')."""
    known = _known_usernames()
    for w in words:
        if not w or w in pending_names_lower or w in all_keywords or len(w) <= 2:
            continue
        if w in known:
            return True
        # username-looking: letters+digits mixed, 4+ chars (e.g. 'bems52', 'azrexp1') — not 'x1', '1x', '10/25/2026'
        if len(w) >= 4 and re.fullmatch(r"[a-z0-9_.\-]+", w) and re.search(r"[a-z]", w) and re.search(r"\d", w):
            return True
    return False

_PERSON_QUOTE_RE = re.compile(
    r"^(?:by\s+)?(?:edited\s+)?[^\d\n]{1,60}?\s+\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}\s*[ap]m\s+"
    r"(?P<user>[a-z0-9_.\-]{3,40})\s+cwd\b\s*(?P<rest>.*)$", re.I | re.S)
_TRAILING_TIME_RE = re.compile(r"\s+\d{1,2}:\d{2}\s*[ap]m\s*$", re.I)

def _strip_person_quote_header(text: str, sender_name: str = "") -> str:
    """A reply that quotes a PERSON's message (not the bot's) arrives as
         'by Vincent TRX 12/16/2026 6:14 PM <user> cwd [<user>] can'
    The sender / date / time / 'cwd' used to count as reply words, so the reply was 'too long' and ignored.
    The quoted '<user> cwd' names the ticket, so the username is KEPT as the target:
         'gaass02 cwd can' -> 'gaass02 can'   (only that ticket is approved, never a bulk approve).
    Also removes a trailing message time ('can 6:17 PM') and the sender's own display name that Teams
    appends to some messages ('danieel90 can mpay Vincent TRX')."""
    t = (text or "").strip()
    t = _TRAILING_TIME_RE.sub("", t)
    m = _PERSON_QUOTE_RE.match(t)
    if m:
        user = m.group("user").lower()
        rest = m.group("rest").strip()
        rest_words = [w.strip(".,!?;:'\"()[]") for w in rest.lower().split()]
        t = rest if user in rest_words else f"{user} {rest}".strip()
    sn = " ".join(str(sender_name or "").lower().split())
    if sn and t.lower().endswith(" " + sn):
        t = t[:-(len(sn) + 1)].rstrip()
    return t

def python_brain_classify(bot_question: str, operator_reply: str, pending_names: list, sender_name: str = "") -> dict:
    """Reads an operator reply and returns {"intent": approve|reject|chat|mixed, "targets": [...]|"bulk",
    "reason": str, ["per_target": {user: intent}]}.  Strict on approvals, liberal on rejections."""
    CHAT = {"intent": "chat", "targets": []}
    if not operator_reply: return dict(CHAT, reason="empty")
    lower = unicodedata.normalize("NFKC", operator_reply)
    lower = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", lower).replace("\u2019", "'").lower().strip()
    lower = _strip_person_quote_header(lower, sender_name)
    lower = _strip_bot_format_residue(lower)
    replied_by = ""
    if " by " in lower:
        parts = lower.split(" by ", 1)
        replied_by = parts[1].strip(); lower = parts[0].strip()
    replied_by_words = set(replied_by.split())
    lower = lower.strip(".,!?;:'\"()[]")
    if not lower: return dict(CHAT, reason="empty")
    pending_names_lower = {u.lower() for u in pending_names}
    # STRICT REJECT: the only valid form is "<user> rej|reject|re <remark>" (checked first, any length).
    if config.get("auto_reject_enabled", True):
        _strict_rej = parse_auto_reject(operator_reply, pending_names)
        if _strict_rej:
            return {"intent": "reject", "targets": sorted(_strict_rej), "reason": "user rej remark"}
    raw_words = [w.strip(".,!?;:'\"()[]") for w in re.split(r"[\s,;&+]+", lower)]
    raw_words = [w for w in raw_words if w]
    if not raw_words: return dict(CHAT, reason="empty")
    words = _canon_words(raw_words, pending_names_lower)
    words = [w for w in words if w != "manual" or w in pending_names_lower]   # "can manual" reads like "can"

    near_miss = any(w in APPROVAL_KEYWORDS or w in _NEGATORS or _is_rej_token(w) for w in words)
    def ignored(reason: str) -> dict:
        if near_miss: _log_once(f"ignored|{lower}|{reason}", f"  🤔 IGNORED reply ({reason}): \"{lower[:120]}\"")
        return dict(CHAT, reason=reason)

    # Long messages are explanations / questions / chat, never a decision.
    # A real reply is short: "can", "gas all", "can user1 reject user2".
    MAX_REPLY_WORDS = 8
    if len(words) > MAX_REPLY_WORDS:
        return ignored(f"too long ({len(words)} words)")

    # ── 1. Rejection reading (liberal) ──
    force_reject = _has_real_rejection(words)
    if force_reject and len(words) > 3 and not any(w in _UNAMBIGUOUS_REJECTION_WORDS for w in words):
        force_reject = False   # "wait let me check first" is chat, not a rejection
    neg_before_approval = any(words[i] in _NEGATORS and words[i + 1] in APPROVAL_KEYWORDS for i in range(len(words) - 1))
    bare_negator = (len(words) <= 2 and any(w in _NEGATORS for w in words)
                    and not any(w in _NEGATOR_SAFE_PHRASES for w in words))
    if neg_before_approval or bare_negator: force_reject = True

    # ── 2. Is this even addressed at a ticket? ──
    all_keywords = APPROVAL_KEYWORDS | REJECTION_WORDS | _NEGATORS
    extra_words = [w for w in words if w not in pending_names_lower and w not in all_keywords
                   and w not in BULK_FILLER_WORDS and w not in _POLITE_FILLERS and len(w) > 2 and not _is_rej_token(w)]
    has_strong_rejection = any(w in _UNAMBIGUOUS_REJECTION_WORDS for w in words)
    if extra_words and not has_strong_rejection and not force_reject:
        return ignored("extra words: " + " ".join(extra_words[:4]))

    has_strong_keyword = any(w in APPROVAL_KEYWORDS or w in REJECTION_WORDS for w in words)
    if lower.endswith("?") and not force_reject:
        if re.search(r"\b(wd|withdraw)\b", lower): return ignored("question about wd")
        if not has_strong_keyword: return ignored("question")
    if len(words) >= 3 and all(len(w) <= 2 for w in words):
        strong_keywords = {"gas", "ok", "oke", "cair", "proses", "lanjut", "acc", "boleh", "bisa", "wd", "can", "yes"}
        if not force_reject and not any(w in strong_keywords for w in words): return ignored("only short words")

    safe_words = [w for w in words if w and not (len(w) <= 2 and w in replied_by_words
                  and w not in APPROVAL_KEYWORDS and w not in REJECTION_WORDS)]
    if not safe_words: return ignored("empty after cleanup")
    if is_conversational_message(operator_reply) and not force_reject: return ignored("conversational")

    # ── 3. Wait/Hold keyword validation ──
    # "wait", "hold", "later" etc. without username or approval word → IGNORE
    has_wait_hold = any(w in _WAIT_HOLD_KEYWORDS for w in safe_words)
    has_approval_word = any(w in APPROVAL_KEYWORDS for w in safe_words)
    has_username = any(w in pending_names_lower for w in safe_words)
    
    if has_wait_hold and not has_approval_word:
        # Bare "wait" or "user123 wait" → both ignored (need "can" to approve)
        if has_username:
            return ignored(f"wait/hold with username - use 'can' to approve")
        else:
            return ignored(f"wait/hold alone - need username + approval word")
    
    # ── 4. Decide ──
    is_rejection = force_reject or _has_real_rejection(safe_words)
    is_approval = any(w in APPROVAL_KEYWORDS for w in safe_words)
    if not is_approval and WD_APPROVAL_COMBOS.search(lower): is_approval = True
    if not is_approval and not is_rejection: return ignored("no decision word")
    # Any other reject-ish reply (bulk "rej", "cancel", "can user1 reject user2" ...) does
    # NOTHING: not approved, not rejected - the ticket keeps waiting for a real "can" or "<user> rej <remark>".
    if is_rejection: return ignored("reject must be: <username> rej <remark> - waiting for another reply")

    # Approvals are blocked when the reply is really talking TO/ABOUT someone: @mention, "me process",
    # "sir john process", or an ID-like token. (Rejections are never blocked.)
    block = None
    if "@" in lower: block = "@mention"
    elif any((w in _SELF_REFERENCE_WORDS or w in _ADDRESSING_WORDS) and w not in pending_names_lower for w in words): block = "addressed to a person / self-reference"
    elif any(len(w) >= 4 and any(c.isdigit() for c in w) and w not in pending_names_lower for w in words): block = "ID-like token"
    if is_approval and not is_rejection and block: return ignored("not an approval: " + block)

    # STRICT: an approval may contain ONLY approval words, "all", polite fillers and pending usernames.
    if is_approval and not is_rejection:
        _wd_combo_words = {"ok", "oke", "acc", "boleh", "cair", "bisa", "wd", "withdraw"}
        _allowed = APPROVAL_KEYWORDS | BULK_FILLER_WORDS | _POLITE_FILLERS | _wd_combo_words | pending_names_lower
        _stray = [w for w in safe_words if w not in _allowed]
        if _stray:
            return ignored("approval has stray words: " + " ".join(_stray[:4]))

    # Optional Edit 3: only one approval keyword per reply
    if is_approval and not is_rejection:
        if len({w for w in safe_words if w in APPROVAL_KEYWORDS}) > 1:
            return ignored("multiple approval keywords")

    mentioned_names = [u for u in pending_names if re.search(r"(?<![a-zA-Z0-9])" + re.escape(u.lower()) + r"(?![a-zA-Z0-9])", lower)]
    if not mentioned_names and _reply_addressed_to_other(words, pending_names_lower, all_keywords):
        return {"intent": "reject" if (is_rejection and not is_approval) else "approve", "targets": "foreign"}
    targets = [u.lower() for u in mentioned_names] if mentioned_names else "bulk"

    # ── 4. Mixed reply: "can user1 reject user2" -> per-user decisions ──
    token_names = {w for w in words if w in pending_names_lower}
    if is_approval and is_rejection and len(token_names) >= 2 and len(token_names) == len(mentioned_names):
        per = _segment_decisions(words, pending_names_lower)
        if per and set(per) == token_names:
            if block: per = {n: d for n, d in per.items() if d == "reject"}
            vals = set(per.values())
            if len(vals) == 1:
                return {"intent": vals.pop(), "targets": sorted(per), "reason": "per-user (uniform)"}
            if vals:
                return {"intent": "mixed", "targets": sorted(per), "per_target": per, "reason": "per-user (mixed)"}

    intent = "reject" if is_rejection else "approve"
    return {"intent": intent, "targets": targets, "reason": "rejection word" if is_rejection else "approval word"}

def _log_once(key: str, msg: str):
    """Log a message only the first time we see this key (bounded memory)."""
    if key in _logged_once: return
    if len(_logged_once) > 3000: _logged_once.clear()
    _logged_once.add(key)
    logger.info(msg)

def _is_reply_item(raw_text: str) -> bool:
    """Teams renders a reply-with-quote as 'Begin Reference, <preview> by <replier> ...'.
    These are operator replies, NEVER the bot's own message."""
    return (raw_text or "").lstrip().lower().startswith("begin reference")

_BOT_FORMAT_RE = re.compile(
    r"\bcan withdraw\s*\?"
    r"|\b[\w.\-']+\s+can manual\s+#[0-9a-z]{3,4}\b"
    r"|\bHELP DOUBLE CHECK THIS ID PO THANKS\b"
    r"|\bHELP CHECK THIS .{1,140}? IF CAN WD\b",
    re.IGNORECASE)

_NOTE_TICKET_TAGS = ("NOTE HOLD", "OBSCURE NOTE")
def _is_note_ticket(tags) -> bool:
    return any(t in (tags or []) for t in _NOTE_TICKET_TAGS)

def _manual_reply_text(text) -> bool:
    """True when a reply contains the word 'manual' (e.g. 'can manual'). Such a reply is only accepted
    for HOLD / OBSCURE tickets."""
    return bool(re.search(r"\bmanual\b", (text or "").lower()))

def _is_pure_bot_item(raw_text: str) -> bool:
    """A non-reply DOM item containing the bot's 'user can Withdraw ?' format."""
    if _is_reply_item(raw_text): return False
    return bool(_BOT_FORMAT_RE.search(raw_text or ""))

def _contains_msg(haystack_lower: str, msg_lower: str) -> bool:
    """Substring match with a left word-boundary, so 'cokro889 can Withdraw ?'
    doesn't match inside 'xcokro889 can Withdraw ?'."""
    start = 0
    while True:
        i = haystack_lower.find(msg_lower, start)
        if i == -1: return False
        if i == 0 or not haystack_lower[i - 1].isalnum(): return True
        start = i + 1

def _is_bot_alert_line(text: str) -> bool:
    """The bot's own '⚠️ user NOT SAME NAME' / 'INVALID / FAILED ACCOUNT' notice —
    must not be mistaken for a real operator message that breaks the walk."""
    t = _normalize_for_match(text).lower().lstrip()
    return t.startswith("⚠") and (
        "not same name" in t
        or "invalid / failed account" in t
        or "invalid" in t
        or "no match" in t
    )

def _count_bot_msgs_since_last_reply(dom_idx: int, cleaned_scanned_texts: list, gc_sent_messages: dict) -> list:
    found_tids = []
    for i in range(dom_idx - 1, -1, -1):
        txt = cleaned_scanned_texts[i].strip()
        if not txt: continue
        # Teams UI markers / date dividers aren't real messages — don't break the walk
        if txt.lower() in _TEAMS_UI_NOISE_LINES or _TEAMS_DATE_DIVIDER_RE.match(txt.lower()): continue
        # The bot's own NOT SAME NAME / INVALID alert isn't an operator reply
        if _is_bot_alert_line(txt): continue
        is_bot = False
        txt_lower = _normalize_for_match(txt).lower()
        for sent_msg, (u, tid) in gc_sent_messages.items():
            clean_sent = _normalize_for_match(sent_msg).lower()
            if not clean_sent: continue
            if txt_lower == clean_sent or txt_lower == f"{clean_sent} {clean_sent}" or clean_sent in txt_lower:
                is_bot = True
                if tid not in found_tids: found_tids.insert(0, tid)
                break
        if not is_bot: break
    return found_tids

# ═══════════════ CHECK REPLIES ═══════════════
async def check_replies(teams_page, website_page=None):
    global processed_reply_hashes, _reply_pass_counter
    with state_lock:
        if not pending_approvals: return
        pending_snapshot = {tid: info for tid, info in pending_approvals.items()
                             if is_site_enabled(_split_ticket(tid)[0]) and not info.get("held")}
    if not pending_snapshot: return
    try:
        teams_url = (teams_page.url or "").lower()
        if "login" in teams_url or "signin" in teams_url or "sign-in" in teams_url:
            logger.error(f"🔒 [Teams] Session is NOT logged in. Log in manually in ({CHROME_USER_DATA}).")
            return
    except Exception: pass

    logger.debug(f"🔍 [Teams] Checking {len(pending_snapshot)} pending ticket(s)...")
    # Newest tickets first; chats whose newest ticket is already past the fast window are only visited
    # every REPLY_SLOW_GC_EVERY_N-th pass. Keeps a pass short when many old tickets are still pending.
    _now_dt = datetime.datetime.now()
    _gc_youngest = {}
    with state_lock:
        for _tid, _info in pending_snapshot.items():
            _sent = ticket_sent_time.get(_tid)
            _age = (_now_dt - _sent).total_seconds() if _sent else 0.0
            _g = _info["gc_name"]
            if _g not in _gc_youngest or _age < _gc_youngest[_g]: _gc_youngest[_g] = _age
    _reply_pass_counter += 1
    gcs_to_check = sorted(_gc_youngest, key=lambda g: _gc_youngest[g])
    gcs_to_check = [g for g in gcs_to_check
                    if _gc_youngest[g] < REPLY_FAST_WINDOW_SECS or _reply_pass_counter % REPLY_SLOW_GC_EVERY_N == 0]

    for gc_name in gcs_to_check:
        try: await asyncio.wait_for(teams_page_lock.acquire(), timeout=45)
        except asyncio.TimeoutError:
            # Teams is busy (usually sending). Don't retry every remaining GC - each would
            # wait again. The reply worker polls again shortly anyway.
            logger.debug(f"⏳ Teams page busy ({_teams_lock_holder()}) - reply check for {gc_name} deferred to next poll")
            break
        _teams_lock_taken(f"reply:{gc_name}")

        try:
            navigated = False
            for attempt in range(3):
                try:
                    try:
                        await asyncio.wait_for(teams_page.get_by_text(gc_name, exact=True).first.click(), timeout=15)
                    except Exception:
                        await asyncio.wait_for(teams_page.get_by_text(gc_name).first.click(), timeout=15)
                    await asyncio.sleep(0.5)
                    try: await asyncio.wait_for(teams_page.wait_for_load_state("domcontentloaded"), timeout=3)
                    except asyncio.TimeoutError: pass
                    await asyncio.sleep(0.2)
                    navigated = True
                    break
                except asyncio.TimeoutError:
                    logger.warning(f"❌ [Teams] GC click timed out (attempt {attempt + 1}/3) for '{gc_name}'")
                    await asyncio.sleep(2)
                except Exception as e:
                    if _is_browser_closed_error(e): raise
                    logger.warning(f"❌ [Teams] GC click attempt {attempt + 1}/3 for '{gc_name}': {e}")
                    await asyncio.sleep(2)
            if not navigated: continue

            gc_sent_messages, gc_pending = {}, []
            for tid, info in pending_snapshot.items():
                if info["gc_name"] != gc_name: continue
                msg = info.get("sent_message", "")
                if msg: gc_sent_messages[msg] = (info["username"], tid)
                gc_pending.append((tid, info["username"]))
            if not gc_sent_messages: continue
            pending_usernames = {username.lower() for _, username in gc_pending}

            # One browser round-trip for the last 35 messages (instead of one inner_text() call each)
            # Enhanced scraping: capture both sender and message content
            scanned_messages = []
            for selector in ["[data-tid='chat-pane-item']", "[data-tid='message-body']", ".fui-ChatMessage"]:
                try:
                    messages = await asyncio.wait_for(
                        teams_page.eval_on_selector_all(selector, """
                            els => els.slice(-35).map(e => {
                                // Try multiple selectors to find sender name
                                let sender = '';
                                const senderSelectors = [
                                    '[data-tid="message-author-name"]',
                                    '.ui-chat__message__author',
                                    '.fui-MessageAuthor',
                                    '[class*="author"]',
                                    '[class*="sender"]'
                                ];
                                for (const sel of senderSelectors) {
                                    const elem = e.querySelector(sel);
                                    if (elem && elem.innerText && elem.innerText.trim()) {
                                        sender = elem.innerText.trim();
                                        break;
                                    }
                                }
                                const content = (e.innerText || '').trim();
                                return { sender: sender, content: content };
                            })
                        """),
                        timeout=8)
                except Exception as e:
                    if _is_browser_closed_error(e): raise
                    messages = []
                if messages:
                    # Store as dict with sender and content
                    scanned_messages = messages
                    break
            if not scanned_messages: continue
            _gc_checked_at[gc_name] = datetime.datetime.now()
            
            # For backward compatibility, create scanned_texts list from content
            scanned_texts = [re.sub(r"\s+", " ", msg.get("content", "") if isinstance(msg, dict) else str(msg)) for msg in scanned_messages]

            # Skip the heavy analysis when nothing changed since the last pass
            _sig = hash((tuple(scanned_texts), tuple(sorted(tid for tid, _ in gc_pending))))
            _now_m = time.monotonic()
            _prev = _gc_scan_signature.get(gc_name)
            if _prev and _prev[0] == _sig and (_now_m - _prev[1]) < REPLY_FORCE_RESCAN_SECS:
                continue
            _gc_scan_signature[gc_name] = (_sig, _now_m)

            cleaned_scanned_texts = [clean_teams_dom_text(t) for t in scanned_texts]

            # Locate each ticket's REAL bot message. Items starting with "Begin Reference" are
            # operator replies quoting the bot — never map to them. Newest pure bot message wins.
            bot_msg_dom_index = {}
            for dom_idx in range(len(scanned_texts) - 1, -1, -1):
                raw_text = scanned_texts[dom_idx]
                if not raw_text or _is_reply_item(raw_text): continue
                norm_lower = _normalize_for_match(raw_text).lower()
                for sent_msg, (u, tid) in gc_sent_messages.items():
                    if tid in bot_msg_dom_index: continue
                    msg_lower = _normalize_for_match(sent_msg).lower()
                    if msg_lower and _contains_msg(norm_lower, msg_lower):
                        bot_msg_dom_index[tid] = dom_idx

            invisible_tids = {tid for tid, username in gc_pending if tid not in bot_msg_dom_index}
            handled_tids = set()

            for dom_idx, raw_text in enumerate(scanned_texts):
                # Get sender info from scanned_messages
                msg_obj = scanned_messages[dom_idx] if dom_idx < len(scanned_messages) else {}
                sender = msg_obj.get("sender", "") if isinstance(msg_obj, dict) else ""
                
                original_raw_text = raw_text
                raw_text = clean_teams_dom_text(raw_text)
                if not raw_text: continue
                if _is_bot_alert_item(original_raw_text): continue
                if _is_pure_bot_item(original_raw_text): continue   # the bot's own "user can Withdraw ?" line

                nearest_anchor_tid = None; nearest_anchor_idx = -1
                for _tid, _idx in bot_msg_dom_index.items():
                    if _idx < dom_idx and _idx > nearest_anchor_idx:
                        nearest_anchor_idx = _idx; nearest_anchor_tid = _tid
                anchor = nearest_anchor_tid or "no_anchor"
                pos_hash = f"nonquoted|{gc_name}|{anchor}|{raw_text[:100]}"
                with processed_reply_hashes_lock:
                    if pos_hash in processed_reply_hashes: continue

                if is_bot_own_message(raw_text, gc_sent_messages): continue
                if is_conversational_message(raw_text): continue
                if raw_text.lower().startswith("begin reference"): continue
                raw_text = re.sub(r"\s+", " ", raw_text)
                if not raw_text: continue
                
                # Enhanced logging with sender information
                sender_label = f"[{sender}]" if sender and sender.upper() != "CHAT BOT" else f"[Teams/{gc_name}]"
                _log_once(f"saw|{gc_name}|{pos_hash}", f"  👁️ {sender_label} SAW: \"{raw_text[:200]}\"")

                raw_text_norm = _normalize_for_match(raw_text)
                all_quoted = []
                for sent_msg, (u, tid) in gc_sent_messages.items():
                    if _normalize_for_match(sent_msg) in raw_text_norm:
                        if bot_msg_dom_index.get(tid) == dom_idx: continue
                        all_quoted.append((u, tid, sent_msg))

                if all_quoted:
                    all_sent_in_item = [sm for _, _, sm in all_quoted]
                    for quoted_u, quoted_tid, matched_msg in all_quoted:
                        if quoted_tid in handled_tids: continue
                        reply_text = _extract_reply_for_quoted(raw_text, matched_msg, all_sent_in_item)
                        if not reply_text: continue
                        inline_hash = f"quoted|{gc_name}|{quoted_tid}|{reply_text[:80]}"
                        with processed_reply_hashes_lock:
                            if inline_hash in processed_reply_hashes: continue
                        
                        # Check for status queries (not commands)
                        if _is_status_query(reply_text):
                            sender_label = f"[{sender}]" if sender else "[Unknown]"
                            _log_once(f"status_query|{inline_hash}", f"  🤔 {sender_label} Status query ignored: \"{reply_text[:100]}\"")
                            with processed_reply_hashes_lock:
                                processed_reply_hashes.add(inline_hash)
                            continue
                        
                        if _is_username_query(reply_text, pending_usernames): continue

                        pending_names = [u for _, u in gc_pending]
                        brain_result = python_brain_classify(matched_msg, reply_text, pending_names, sender_name=sender or "")
                        intent = brain_result.get("intent", "chat").lower()
                        if intent == "chat": continue

                        brain_targets = brain_result.get("targets", [])
                        if brain_targets == "foreign":
                            continue
                        per_target = brain_result.get("per_target") or {}
                        if brain_targets == "bulk" or not brain_targets:
                            targets = [quoted_tid]
                        else:
                            named_targets = [tid for tid, u in gc_pending if u.lower() in [t.lower() for t in brain_targets]]
                            targets = named_targets if named_targets else [quoted_tid]
                        
                        # Use scraped sender instead of parsing from content
                        replied_by = sender if sender and sender.upper() != "CHAT BOT" else _extract_replied_by(original_raw_text)

                        for tid in targets:
                            if tid in handled_tids: continue
                            with state_lock:
                                if tid not in pending_approvals: continue
                            u = next((un for t, un in gc_pending if t == tid), quoted_u)
                            tags = pending_snapshot.get(tid, {}).get("tags", [])
                            is_new_or_optional = any(t in tags for t in ["FIRST WITHDRAWAL", "OPTIONAL BANK"])
                            is_always_send = "ALWAYS SEND" in tags
                            is_teams_only  = "OTHERS" in tags
                            cur_intent = per_target.get(u.lower(), "reject" if intent == "mixed" else intent)
                            if cur_intent == "approve" and _manual_reply_text(reply_text) and not _is_note_ticket(tags):
                                logger.info(f"  ↪️ [{replied_by or 'Unknown'}] 'manual' reply ignored for {u} ({tid}): only HOLD/OBSCURE tickets accept it")
                                continue
                            if cur_intent == "approve":
                                # EVERY ticket sent to Teams goes through the dual gate: a person's reply approves it
                                # and the website is clicked when bank map + amount range (+ screenshot) allow it.
                                _mark_reply_approved(tid, gc_name, reply_text, replied_by)
                                _try_dual_gate_approve(tid)
                            else:
                                _process_reject_reply(tid, u, reply_text, pending_names, gc_name=gc_name, replied_by=replied_by)
                            handled_tids.add(tid)
                    with processed_reply_hashes_lock:
                        processed_reply_hashes.add(pos_hash)
                    continue

                eligible = [(tid, username) for tid, username in gc_pending if tid not in handled_tids and tid not in invisible_tids and bot_msg_dom_index.get(tid, 0) < dom_idx]
                if not eligible: continue
                
                # Check for status queries (not commands)
                if _is_status_query(raw_text):
                    sender_label = f"[{sender}]" if sender else "[Unknown]"
                    _log_once(f"status_query|{pos_hash}", f"  🤔 {sender_label} Status query ignored: \"{raw_text[:100]}\"")
                    with processed_reply_hashes_lock:
                        processed_reply_hashes.add(pos_hash)
                    continue
                
                if _is_username_query(raw_text, pending_usernames): continue

                pending_names = [u for _, u in gc_pending]
                brain_result = python_brain_classify("", raw_text, pending_names, sender_name=sender or "")
                intent = brain_result.get("intent", "chat").lower()
                if intent == "chat": continue

                brain_targets = brain_result.get("targets", [])
                if brain_targets == "foreign":
                    continue
                per_target = brain_result.get("per_target") or {}
                if brain_targets == "bulk" or not brain_targets:
                    contextual_tids = _count_bot_msgs_since_last_reply(dom_idx, cleaned_scanned_texts, gc_sent_messages)
                    eligible_ids = {tid for tid, _ in eligible}
                    contextual_tids = [t for t in contextual_tids if t in eligible_ids]
                    if len(contextual_tids) == 1:
                        single_tid = contextual_tids[0]
                        single_u = next((u for t, u in gc_pending if t == single_tid), None)
                        targets = [(single_tid, single_u)] if single_u else []
                        label = "SINGLE"
                    elif len(contextual_tids) >= 2:
                        targets = [(t, u) for t, u in eligible if t in contextual_tids]
                        ordered = _resolve_bulk_targets_in_order(gc_name, targets)
                        targets = ordered if ordered else targets
                        label = "BULK"
                    else:
                        targets = []; label = "SKIP"
                else:
                    targets = [(tid, u) for tid, u in eligible if u.lower() in [t.lower() for t in brain_targets]]
                    label = "TARGETED"

                if not targets: continue
                acted_on_any = False
                # Use scraped sender instead of parsing from content
                replied_by = sender if sender and sender.upper() != "CHAT BOT" else _extract_replied_by(original_raw_text)

                for tid, username in targets:
                    with state_lock:
                        if tid not in pending_approvals: continue
                    tags = pending_snapshot.get(tid, {}).get("tags", [])
                    is_new_or_optional = any(t in tags for t in ["FIRST WITHDRAWAL", "OPTIONAL BANK"])
                    is_always_send = "ALWAYS SEND" in tags
                    is_big_amount  = "BIG AMOUNT" in tags
                    is_teams_only  = "OTHERS" in tags
                    cur_intent = per_target.get(username.lower(), "reject" if intent == "mixed" else intent)
                    if cur_intent == "approve" and _manual_reply_text(raw_text) and not _is_note_ticket(tags):
                        logger.info(f"  ↪️ 'manual' reply ignored for {username} ({tid}): only HOLD/OBSCURE tickets accept it")
                        continue
                    if cur_intent == "approve":
                        # EVERY ticket sent to Teams goes through the dual gate (see quoted path above).
                        _mark_reply_approved(tid, gc_name, raw_text, replied_by)
                        _try_dual_gate_approve(tid)
                    else:
                        _process_reject_reply(tid, username, raw_text, pending_names, gc_name=gc_name, replied_by=replied_by)
                    handled_tids.add(tid); acted_on_any = True

                if acted_on_any:
                    with processed_reply_hashes_lock:
                        processed_reply_hashes.add(pos_hash)
                        if len(processed_reply_hashes) > 2000:
                            processed_reply_hashes.trim(1000)
        finally:
            teams_page_lock.release()
    logger.debug("✅ [Teams] Reply check complete")

# ═══════════════ SCRAPE TICKETS ═══════════════
_ANNOUNCEMENT_ACK_JS = """() => {
    const b = document.getElementById('announcementGlobalPopupAckBtn');
    if (!b) return false;
    const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
    if (r.width <= 0 || r.height <= 0 || cs.visibility === 'hidden' || cs.display === 'none') return false;
    b.click();
    return true;
}"""

async def _dismiss_announcement(page, site_id: str = "") -> bool:
    """Announcement / maintenance popup ("I Agree"): click it the moment it is detected, on every scrape / approve,
    not only when the tab is first opened. One instant in-page check - it does NOT wait when the popup is absent."""
    try:
        clicked = await asyncio.wait_for(page.evaluate(_ANNOUNCEMENT_ACK_JS), timeout=3)
        if clicked:
            logger.info(f"[Scraper/{site_id or '?'}] 📢 Announcement popup detected - clicked 'I Agree'.")
            await asyncio.sleep(0.4)
            return True
    except Exception as e:
        if _is_browser_closed_error(e): raise
    return False

async def scrape_tickets(site_id, website_page) -> list:
    lock = website_page_locks[site_id]
    await lock.acquire()
    try:
        await _dismiss_announcement(website_page, site_id)
        scraper = SCRAPERS.get(site_id)
        if not scraper:
            logger.error(f"[Scraper] No scraper registered for site '{site_id}'")
            return []
        result = await scraper(website_page)
        # 📡 Shared feed: let Team Management reuse this very scrape (reads the table the
        # agent just loaded — no extra page load). Never allowed to affect the agent.
        if _scrape_hub is not None:
            try:
                await asyncio.wait_for(_scrape_hub.after_scrape(site_id, website_page), timeout=20)
            except Exception:
                pass
        return result
    finally:
        lock.release()

# ─────────────────────────────────────────────────────────────
# NNGAMING: scraper (WithdrawalVerfList — React table)
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_nngaming(website_page) -> list:
    site_id = "nngaming"
    try:
        current_url = (website_page.url or "").lower()
        if "login" in current_url or "signin" in current_url:
            logger.error(f"🔒 [Scraper/{site_id}] Not logged in ({current_url}). Log in manually in ({CHROME_USER_DATA}).")
            return []
    except Exception: pass

    refreshed = False
    for selector in ["#withdrawlistSearch", "#withdrawlistCari", "#searchBtn", "#cariBtn", "button.btn-search", "button.btn-cari", "a.btn-refresh", ".reload-table", "text=Cari", "button:has-text('Cari')", "a:has-text('Cari')"]:
        try:
            btn = await website_page.query_selector(selector)
            if btn and await asyncio.wait_for(btn.is_visible(), timeout=2):
                await asyncio.wait_for(btn.click(), timeout=5); refreshed = True; break
        except Exception: continue

    if not refreshed:
        logger.warning(f"[Scraper/{site_id}] Search button not found — reloading tab...")
        try: await website_page.reload(timeout=20000); await asyncio.sleep(3)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    for _ in range(20):
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(website_page.evaluate("() => document.querySelectorAll('#TableId tbody tr, table tbody tr').length > 0"), timeout=3)
            if has_rows: break
        except Exception: pass

    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""() => {
                const table = document.getElementById('TableId');
                if (!table) return [];
                const rows = table.querySelectorAll('tbody tr');
                const results = [];
                for (const row of rows) {
                    try {
                        const cells = row.querySelectorAll('td');
                        if (cells.length < 13) continue;
                        const rowText = row.innerText.toLowerCase();
                        const rowFullText = (row.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (rowText.includes('no data') || rowText.includes('tidak ada')) continue;

                        const cell3Html = cells[3]?.innerHTML || '';
                        const ticketMatch = cell3Html.match(/(W\\d+)/);
                        if (!ticketMatch) continue;
                        const txId = ticketMatch[1];

                        const approveLink = cells[12]?.querySelector('a');
                        if (!approveLink || approveLink.textContent.trim() !== 'Approve') continue;

                        const typeText = (cells[4]?.textContent || '').toLowerCase();
                        const isFirstWithdrawal = typeText.includes('first withdrawal');

                        const bankDivs = cells[5]?.querySelectorAll('.flex-col > div') || [];
                        const bankLine1 = (bankDivs[0]?.textContent || '').trim();
                        const bankLine2 = (bankDivs[1]?.textContent || '').trim();
                        const bankText = (bankLine2 ? (bankLine1 + '\\n' + bankLine2) : (cells[5]?.textContent || '')).toUpperCase();

                        const amountText = (cells[9]?.querySelector('span')?.textContent || cells[9]?.textContent || '').trim().replace(/,/g, '');

                        const userDivs = cells[1]?.querySelectorAll('.flex-col > div') || [];
                        const username = (userDivs[1]?.textContent || userDivs[0]?.textContent || cells[1]?.textContent || '').trim();

                        results.push({
                            ticket_id: txId, ticket_uuid: txId, website_name: 'sepuh',
                            amount_text: amountText, username: username, username_id: txId,
                            is_new: isFirstWithdrawal, is_optional: bankText.includes('OPTIONAL BANK'),
                            bank_str: bankText, notes_text: rowFullText,
                        });
                    } catch(e) {}
                }
                return results;
            }"""), timeout=15)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            website_name = row["website_name"]; amount_text = row["amount_text"]
            amount = parse_amount(amount_text)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                if raw_ticket_id:
                    _a = approved_tickets_global.get(ticket_id)
                    if _a and _a.get("reason") == "auto_approve" and ticket_id not in _warned_stuck:
                        try: _age = (datetime.datetime.now() - datetime.datetime.fromisoformat(_a["timestamp"])).total_seconds()
                        except Exception: _age = 0
                        if _age > 30:
                            _warned_stuck.add(ticket_id)
                            logger.warning(f"[Scraper/{site_id}] ⚠️ {ticket_id} was auto-approved {int(_age)}s ago but is STILL pending on the site - approve it MANUALLY.")
                    logger.debug(f"[Scraper/{site_id}] skip {ticket_id}: already sent/approved/queued")
                continue
            username = row["username"]
            if username in pending_usernames_copy: continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = row["is_new"]; is_optional = row["is_optional"]; is_big = amount >= cfg.get("min_amount", 2000000)
            bank_str_check = row.get("bank_str", ""); bank_name_check = extract_bank_name(bank_str_check)
            bank_cfg = cfg.get("bank_method_map", {}).get(bank_name_check)
            is_config_manual = False
            # ✅ Check for bank method override (used for hold note tickets)
            if ticket_id in _bank_method_override:
                override_method = _bank_method_override[ticket_id].lower()
                if override_method == "manual":
                    is_config_manual = True
            elif bank_cfg:
                method_val = bank_cfg.get("method", "") if isinstance(bank_cfg, dict) else str(bank_cfg)
                if method_val.lower() == "manual": is_config_manual = True

            always_send_list = [str(b).lower().strip() for b in cfg.get("always_send_banks", [])]
            is_always_send = bank_name_check.lower() in always_send_list

            repeat_channels = _resolve_wd_channels(bank_cfg) if bank_cfg else []
            aa_min, aa_max = _nekatwin_channel_range(cfg, repeat_channels[0] if repeat_channels else "")
            is_repeat_auto_eligible = (
                not is_obscure_note   # HOLD GATE: hold notes are never auto-approved by the scraper
                and cfg.get("auto_approve_enabled", False)
                and not is_new and not is_optional
                and not is_config_manual
                and bool(repeat_channels)
                and (aa_min <= amount <= aa_max)
            )

            if not (is_new or is_optional or is_big or is_config_manual or is_always_send or is_repeat_auto_eligible or is_obscure_note):
                continue

            bank_str = row["bank_str"]; bank_holder_name = extract_bank_holder_name(bank_str)
            account_number = extract_account_number(bank_str, bank_name_check)
            ticket_uuid = row["username_id"].replace("username", "")

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")
            if is_optional: tags.append("OPTIONAL BANK")
            if is_big: tags.append("BIG AMOUNT")
            if is_always_send and "ALWAYS SEND" not in tags: tags.append("ALWAYS SEND")
            if not is_new and not is_optional: tags.append("OTHER")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if is_repeat_auto_eligible and "AUTO APPROVE" not in tags: tags.append("AUTO APPROVE")

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == website_name), None)
            if not gc_name and not is_config_manual and not is_repeat_auto_eligible and not is_obscure_note:
                continue

            is_shared = sum(1 for v in cfg.get("teams_gc_map", {}).values() if v == gc_name) > 1
            site_suffix = ""   # site name is only shown for mystic (shared GC)
            if is_obscure_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, notes=notes_text)
            else:
                message = f"{username} can Withdraw ? {amount_text.strip()}{site_suffix}" if is_big else f"{username} can Withdraw ?{site_suffix}"
                message = _with_ticket_tag(message, raw_ticket_id)
                display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags]
                if display_tags: message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # OBSCURE notes: send to Teams but force MANUAL BOT (never MPay)
            if is_obscure_note:
                _remark_override[ticket_id] = HOLD_NOTE_REMARK
                _bank_method_override[ticket_id] = "manual"
                action = "send"
            elif is_config_manual:
                action = "auto_approve"
            elif is_repeat_auto_eligible:
                action = "auto_approve_repeat"
            else:
                action = "send"

            ticket_data = {"ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "message": message, "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_str, "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name, "account_number": account_number, "website_name": website_name, "site": site_id, "action": action, "obscure_note": is_obscure_note}
            results.append(ticket_data)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    return results

# ─────────────────────────────────────────────────────────────
# LONGANWIN: scraper (Yajra Datatable)
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_longanwin(website_page) -> list:
    site_id = "longanwin"
    try:
        current_url = (website_page.url or "").lower()
        if "login" in current_url or "signin" in current_url:
            logger.error(f"🔒 [Scraper/{site_id}] Not logged in ({current_url}). Log in manually.")
            return []
    except Exception: pass

    refreshed = False
    for selector in ["button:has-text('Search')", "button:has-text('Filter')", ".dt-button:has-text('Reload')", "a.btn-refresh"]:
        try:
            btn = await website_page.query_selector(selector)
            if btn and await asyncio.wait_for(btn.is_visible(), timeout=2):
                await asyncio.wait_for(btn.click(), timeout=5); refreshed = True; break
        except Exception: continue
    if not refreshed:
        try: await website_page.reload(timeout=20000); await asyncio.sleep(3)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    for _ in range(20):
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(website_page.evaluate("() => document.querySelectorAll('#DataTables_Table_0 tbody tr').length > 0"), timeout=3)
            if has_rows: break
        except Exception: pass

    await asyncio.sleep(0.8)
    try: await website_page.wait_for_selector('#DataTables_Table_0_processing', state='hidden', timeout=8000)
    except Exception: pass
    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""() => {
                const table = document.getElementById('DataTables_Table_0');
                if (!table) return [];
                const rows = table.querySelectorAll('tbody tr');
                const results = [];
                for (const row of rows) {
                    try {
                        const rowFullText = (row.textContent || '').replace(/\\s+/g, ' ').trim();
                        const cells = row.querySelectorAll('td');
                        if (cells.length < 16) continue;

                        const statusText = (cells[14]?.textContent || '').trim().toLowerCase();
                        if (statusText !== 'pending') continue;

                        const ticketNo = (cells[1]?.textContent || '').trim();
                        if (!ticketNo) continue;

                        const approveLink = cells[15]?.querySelector('a.btn-success[data-title="Approve"]');
                        if (!approveLink) continue;
                        const dataUrl = approveLink.getAttribute('data-url') || '';
                        const idMatch = dataUrl.match(/approveafterapproved\\/(\\d+)/);
                        const internalId = idMatch ? idMatch[1] : '';
                        if (!internalId) continue;

                        const memberLink = cells[2]?.querySelector('a');
                        const username = (memberLink?.textContent || cells[2]?.textContent || '').trim();

                        const amountText = (cells[5]?.textContent || '').replace(/[^\\d]/g, '');
                        const bankHolder = (cells[6]?.textContent || '').trim();
                        const bankAccountText = (cells[7]?.textContent || '').trim().replace(/^bank\\s+/i, '');

                        const memberGroupText = (cells[10]?.textContent || '').toLowerCase();
                        const isFirstWithdrawal = memberGroupText.includes('first withdrawal') || /new[\\s_-]*member/.test(memberGroupText);

                        results.push({
                            ticket_id: ticketNo, internal_id: internalId,
                            amount_text: amountText, username: username,
                            bank_holder_name: bankHolder, bank_str: bankAccountText,
                            is_new: isFirstWithdrawal, notes_text: rowFullText,
                        });
                    } catch(e) {}
                }
                return results;
            }"""), timeout=15)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                if raw_ticket_id:
                    _a = approved_tickets_global.get(ticket_id)
                    if _a and _a.get("reason") == "auto_approve" and ticket_id not in _warned_stuck:
                        try: _age = (datetime.datetime.now() - datetime.datetime.fromisoformat(_a["timestamp"])).total_seconds()
                        except Exception: _age = 0
                        if _age > 30:
                            _warned_stuck.add(ticket_id)
                            logger.warning(f"[Scraper/{site_id}] ⚠️ {ticket_id} was auto-approved {int(_age)}s ago but is STILL pending on the site - approve it MANUALLY.")
                    logger.debug(f"[Scraper/{site_id}] skip {ticket_id}: already sent/approved/queued")
                continue
            username = row["username"]
            if username in pending_usernames_copy: continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = bool(row.get("is_new", False))
            amount = parse_amount(row["amount_text"])
            is_big = amount >= cfg.get("min_amount", 2000000)
            bank_str = row["bank_str"]
            bank_name_check = extract_bank_name_longanwin(bank_str)
            has_channel_cfg = bank_name_check in {k.lower() for k in cfg.get("bank_method_map", {})}

            always_send_list = [str(b).lower().strip() for b in cfg.get("always_send_banks", [])]
            is_always_send = bank_name_check in always_send_list

            aa_min, aa_max = _nekatwin_channel_range(cfg, _resolve_channel_code_for_site(site_id, cfg, bank_name_check, ticket_id))
            # GAP FIX: a repeat ticket ABOVE the auto-approve ceiling but BELOW min_amount used to match nothing
            # (never auto-approved, never sent to Teams) and just sat there. Treat it as BIG so it goes to Teams.
            if not is_big and cfg.get("auto_approve_enabled", False) and amount > aa_max:
                is_big = True
            # Same rule as nngaming: never auto-approve a FIRST WITHDRAWAL.
            # It must always go through Teams + screenshot check first.
            # ALWAYS SEND banks still override this and always route to Teams.
            is_repeat_auto_eligible = (
                not is_obscure_note   # HOLD GATE: hold notes are never auto-approved by the scraper
                and cfg.get("auto_approve_enabled", False)
                and not is_new
                and not is_always_send
                and has_channel_cfg
                and (aa_min <= amount <= aa_max)
            )

            if not (is_new or is_big or is_always_send or is_repeat_auto_eligible or is_obscure_note):
                _log_once(f"skip|{site_id}|{ticket_id}", f"[Scraper/{site_id}] ⏭️ NOT handled by the bot (repeat ticket; bank '{bank_name_check}' has no channel mapping or amount is outside the auto-approve range) - handle MANUALLY: {username} ({raw_ticket_id}) amount={amount}")
                continue

            bank_holder_name = row["bank_holder_name"]
            account_number = extract_account_number_longanwin(bank_str)

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")
            if is_big: tags.append("BIG AMOUNT")
            if is_always_send: tags.append("ALWAYS SEND")
            if is_repeat_auto_eligible: tags.append("AUTO APPROVE")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if not tags: tags.append("OTHER")

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == site_id), None)
            if not gc_name and not is_repeat_auto_eligible and not is_obscure_note:
                continue

            is_shared = sum(1 for v in cfg.get("teams_gc_map", {}).values() if v == gc_name) > 1
            site_suffix = ""   # site name is only shown for mystic (shared GC)
            if is_obscure_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, notes=notes_text)
                _remark_override[ticket_id] = HOLD_NOTE_REMARK      # HOLD/OBSCURE: always MANUAL BOT, never MPay
                _bank_method_override[ticket_id] = "manual"
            else:
                message = f"{username} can Withdraw ? {row['amount_text'].strip()}{site_suffix}" if is_big else f"{username} can Withdraw ?{site_suffix}"
                message = _with_ticket_tag(message, raw_ticket_id)
                display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags]
                if display_tags: message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # is_new can never be is_repeat_auto_eligible (guarded above), so
            # first withdrawals always resolve to "send" here — which routes
            # through scraper_worker's is_new_or_optional branch: sent to
            # Teams AND queued for a screenshot check, same as nngaming.
            action = "hold_note" if is_obscure_note else ("auto_approve_repeat" if is_repeat_auto_eligible else "send")

            results.append({
                "ticket_id": ticket_id, "ticket_uuid": row["internal_id"], "message": message,
                "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_str,
                "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name,
                "account_number": account_number, "website_name": site_id, "site": site_id, "action": action, "obscure_note": is_obscure_note,
            })
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    return results

async def _type_message(page, text, delay):
    """Types text; every line break is Shift+Enter so a multi-line message is never sent half-way."""
    lines = str(text).split("\n")
    for i, line in enumerate(lines):
        if i:
            await page.keyboard.press("Shift+Enter")
        if line:
            await page.keyboard.type(line, delay=delay)

async def _send_single_ticket(teams_page, ticket):
    try:
        await asyncio.wait_for(teams_page_lock.acquire(), timeout=60)
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Teams page locked for too long ({_teams_lock_holder()}), re-queuing {ticket['username']}")
        with state_lock: queued_tickets_global.add(ticket["ticket_id"])
        send_queue.put(ticket)
        await asyncio.sleep(2)
        return
    _teams_lock_taken(f"send:{ticket['username']}")

    _tsite = ticket.get("site") or _split_ticket(ticket["ticket_id"])[0]

    class _SendAborted(Exception): pass

    def _gate(stage):
        # Site disabled / Agent paused while this ticket was already in flight -> never post it.
        if not is_site_enabled(_tsite):
            raise _SendAborted(stage)

    try:
        gc_name = ticket["gc_name"]
        _gate("before opening chat")

        gc_clicked = False
        for attempt in range(3):
            try:
                _gate("before chat click")
                if attempt == 0:
                    await asyncio.wait_for(teams_page.get_by_text(gc_name, exact=True).first.click(), timeout=5)
                elif attempt == 1:
                    await asyncio.wait_for(teams_page.get_by_text(gc_name).first.click(), timeout=10)
                else:
                    logger.warning(f"⚠️ Teams stuck. Reloading page to find '{gc_name}'...")
                    await teams_page.reload(timeout=20000); await asyncio.sleep(3)
                    await asyncio.wait_for(teams_page.get_by_text(gc_name).first.click(), timeout=10)
                gc_clicked = True
                break
            except _SendAborted:
                raise
            except Exception:
                if attempt == 2:
                    raise Exception(f"Failed to click GC '{gc_name}' after 3 attempts.")
                continue

        await asyncio.sleep(1.5)
        editor = await asyncio.wait_for(teams_page.wait_for_selector("[data-tid='ckeditor']"), timeout=10)
        await asyncio.wait_for(editor.click(), timeout=5)
        await asyncio.sleep(0.3)
        await _flush_leftover_composer(teams_page, editor, ticket["username"])   # send the old leftover message first
        await editor.click(); await asyncio.sleep(0.2)
        await teams_page.keyboard.press("Control+a")
        await teams_page.keyboard.press("Backspace")
        await asyncio.sleep(0.2)

        await _type_message(teams_page, ticket["message"], 10)
        await asyncio.sleep(0.3)

        typed_text = await asyncio.wait_for(editor.inner_text(), timeout=3)
        if _normalize_for_match(ticket["message"]) not in _normalize_for_match(typed_text):
            logger.warning("⚠️ Message not fully typed, retrying...")
            await teams_page.keyboard.press("Control+a"); await asyncio.sleep(0.1)
            await teams_page.keyboard.press("Backspace"); await asyncio.sleep(0.1)
            await _type_message(teams_page, ticket["message"], 15); await asyncio.sleep(0.3)

        await editor.click(); await asyncio.sleep(0.2)

        _gate("right before send")

        send_success = False
        for attempt in range(3):
            try:
                if attempt > 0: _gate("send retry")
                await teams_page.keyboard.press("Control+Enter")
                await asyncio.sleep(0.5)
                after_text = await asyncio.wait_for(editor.inner_text(), timeout=2)
                if not after_text.strip() or _normalize_for_match(ticket["message"]) not in _normalize_for_match(after_text):
                    send_success = True
                    break
            except Exception as e:
                logger.warning(f"⚠️ Send attempt {attempt + 1} failed: {e}")
                await asyncio.sleep(0.5)

        if not send_success:
            raise Exception(f"Failed to send Teams message for {ticket['ticket_id']} after 3 attempts")

        now = datetime.datetime.now()
        with state_lock:
            sent_tickets_global.add(ticket["ticket_id"]); queued_tickets_global.discard(ticket["ticket_id"])
            sent_usernames_global[ticket["username"]] = ticket["ticket_id"]; ticket_sent_time[ticket["ticket_id"]] = now
            pending_approvals[ticket["ticket_id"]] = {"ticket_id": ticket["ticket_id"], "ticket_uuid": ticket["ticket_uuid"], "gc_name": gc_name, "sent_message": ticket["message"], "bank_holder_name": ticket["bank_holder_name"], "bank_str": ticket["bank_str"], "tags": ticket["tags"], "timestamp": now.isoformat(), "amount": ticket["amount"], "username": ticket["username"], "notes": ticket.get("notes", ""), "batch_id": ticket.get("batch_id", "unknown"), "account_number": ticket.get("account_number", ""), "website_name": ticket.get("website_name", ""), "reply_approved": False, "reply_text": "", "replied_by": "", "obscure_note": bool(ticket.get("obscure_note")), "is_hold_note": bool(ticket.get("is_hold_note")), "hold_mode": ticket.get("hold_mode", "manual")}
            if gc_name not in gc_ticket_send_order: gc_ticket_send_order[gc_name] = []
            if ticket["ticket_id"] not in gc_ticket_send_order[gc_name]: gc_ticket_send_order[gc_name].append(ticket["ticket_id"])
        save_tickets(); save_pending(); new_tickets_event.set()

        try:
            await asyncio.wait_for(
                teams_page.wait_for_function("() => { const ed = document.querySelector('[data-tid=\"ckeditor\"]'); return ed && ed.innerText.trim() === ''; }"),
                timeout=5)
        except asyncio.TimeoutError:
            logger.warning("⚠️ Timeout waiting for editor to clear - message likely still sent")
            try: await editor.fill("")
            except Exception: pass
        except Exception as e:
            logger.warning(f"⚠️ Post-send confirmation check failed (message likely still sent): {e}")
        await asyncio.sleep(0.5)
    except _SendAborted as ab:
        logger.info(f"⏸️ [TeamsSend] Site '{_tsite}' is disabled/paused — NOT sending {ticket['ticket_id']} ({ab}); held in queue.")
        try:   # wipe anything already typed so it can't go out later by accident
            await teams_page.keyboard.press("Control+a"); await teams_page.keyboard.press("Backspace")
        except Exception: pass
        send_queue.put(ticket)
    except Exception as e:
        logger.error(f"❌ Failed to send {ticket['ticket_id']}: {e}")
        raise
    finally:
        teams_page_lock.release()

# ═══════════════ CHECKER WORKER ═══════════════
def _resolve_checker_screenshot_rel(raw_file: str) -> str:
    if not raw_file: return ""
    try:
        checker_screenshot_dir = os.path.join(_RUNTIME_DIR, "banks", "screenshots")
        rel_file = os.path.relpath(raw_file, checker_screenshot_dir).replace("\\", "/")
        if rel_file.startswith(".."): rel_file = os.path.basename(raw_file)
        return "banks/screenshots/" + rel_file
    except Exception:
        return os.path.basename(raw_file)

def _checker_should_pause() -> bool:
    return (bot_stop_event.is_set() or _is_paused() or not _any_active_site()
            or not config.get("auto_screenshot_enabled", True)
            or not checker_config.get("enabled", False) or not _checker_devices())

def checker_supervisor():
    """Keeps one checker_worker alive per configured device. Never exits on normal
    Stop: workers simply wait while paused and resume automatically on Start."""
    logger.info("📱 [Checker] Supervisor started (pause/resume aware).")
    while True:
        try:
            if not _checker_should_pause():
                for ip in _checker_devices():
                    t = _checker_worker_threads.get(ip)
                    if t is None or not t.is_alive():
                        t = threading.Thread(target=checker_worker, args=(ip,), daemon=True, name=f"CheckerWorker-{ip}")
                        _checker_worker_threads[ip] = t
                        t.start()
        except Exception as e:
            logger.warning(f"⚠️ [Checker] Supervisor error: {e}")
        time.sleep(3)

def checker_worker(device_ip):
    logger.info(f"📱 [Checker/{device_ip}] Worker started.")
    retry_tracker = _checker_retry_tracker
    _online_ok, _online_checked_at, _offline_logged = False, 0.0, False

    while True:
        if device_ip not in _checker_devices():
            logger.info(f"📱 [Checker/{device_ip}] Device removed from config — worker exiting.")
            return
        if _checker_should_pause():
            time.sleep(1); continue
        # PARALLEL FIX: only take a job when THIS device is free and online.
        # Before, a worker grabbed a job first and then sat on it waiting for its
        # own (busy/offline) device while the other phones were idle.
        if not check_device_available(device_ip):
            time.sleep(2); continue
        if time.time() - _online_checked_at > 10:
            _online_ok = _is_device_actually_online(device_ip)
            _online_checked_at = time.time()
            _cdev_update(device_ip, online=bool(_online_ok))
            if not _online_ok and not _offline_logged:
                logger.warning(f"📱 [Checker/{device_ip}] Offline — not taking jobs until it reconnects (other devices keep working).")
                _offline_logged = True
            elif _online_ok and _offline_logged:
                logger.info(f"📱 [Checker/{device_ip}] Back online — taking jobs again.")
                _offline_logged = False
        if not _online_ok:
            time.sleep(2); continue
        try:
            job = checker_job_queue.get(timeout=2)
        except queue.Empty:
            continue

        if bot_stop_event.is_set() or not config.get("auto_screenshot_enabled", True):
            _requeue_checker_job(job)
            time.sleep(1)
            continue

        ticket_id = job.get("ticket_id")
        if ticket_id in retry_tracker:
            if time.time() < retry_tracker[ticket_id]:
                _requeue_checker_job(job)
                time.sleep(1)
                continue
            else:
                retry_tracker.pop(ticket_id, None)

        if not checker_config.get("enabled") or not _checker_devices():
            _requeue_checker_job(job)
            time.sleep(1)
            continue

        with screenshot_lock:
            ss_info = pending_screenshot_checks.get(ticket_id)
            still_needed = ss_info is not None and not ss_info.get("remark_filled")
        if not still_needed:
            logger.info(f"⏭️ [Checker] Skipping {ticket_id} — dismissed before device check.")
            _checker_active_discard(ticket_id)
            checker_job_queue.task_done()
            continue

        checker_site_id, _ = _split_ticket(ticket_id)
        if _checker_should_pause() or not is_site_enabled(checker_site_id):
            _requeue_checker_job(job)
            time.sleep(1)
            continue

        mark_checker_waiting(device_ip)
        timed_out = False
        requeue_wait = False
        dismissed = False
        wait_count = 0

        try:
            while not check_device_available(device_ip):
                if _checker_should_pause() or not is_site_enabled(checker_site_id):
                    requeue_wait = True
                    break
                with screenshot_lock:
                    ss_info = pending_screenshot_checks.get(ticket_id)
                    still_needed = ss_info is not None and not ss_info.get("remark_filled")
                if not still_needed:
                    dismissed = True
                    break
                time.sleep(2)
                wait_count += 1
                if wait_count > 150:
                    logger.warning(f"⏱️ Timeout waiting for device {device_ip}")
                    checker_result_queue.put({"ticket_id": ticket_id, "status": "SS ERROR", "extracted_name": "", "screenshot_file": ""})
                    timed_out = True
                    break
        finally:
            clear_checker_waiting(device_ip)

        if requeue_wait:
            _requeue_checker_job(job)
            continue
        if dismissed:
            _checker_active_discard(ticket_id)
            checker_job_queue.task_done()
            continue
        if timed_out:
            checker_job_queue.task_done()
            continue

        if _checker_should_pause() or not is_site_enabled(checker_site_id):
            _requeue_checker_job(job)
            continue

        mark_device_busy(device_ip, "screenshot_check")

        if not _is_device_actually_online(device_ip):
            release_device_lock(device_ip)
            adb_offline_retries = job.get("adb_offline_retries", 0) + 1
            if adb_offline_retries >= 20:
                logger.warning(f"❌ [Checker] {device_ip} never came back online after {adb_offline_retries} attempts for {ticket_id} — marking SS ERROR.")
                checker_result_queue.put({"ticket_id": ticket_id, "status": "SS ERROR", "extracted_name": "", "screenshot_file": ""})
                checker_job_queue.task_done()
                continue
            job["adb_offline_retries"] = adb_offline_retries
            _requeue_checker_job(job)
            time.sleep(3)
            continue

        logger.info(f"📱 [Checker/{device_ip}] Took {ticket_id} ({job.get('username','')}) — other devices will NOT touch this ticket.")
        with checker_lock:
            checker_busy_devices.add(device_ip)
        _cdev_update(device_ip, ticket=ticket_id, username=job.get("username", ""))
        _job_failed = False

        _hb_stop = threading.Event()
        def _heartbeat_fn(ip=device_ip, stop=_hb_stop):
            while not stop.wait(timeout=10):
                mark_device_busy(ip, "screenshot_check")
        _hb_thread = threading.Thread(target=_heartbeat_fn, daemon=True, name=f"CheckerHeartbeat-{device_ip}")
        _hb_thread.start()

        try:
            if CHECKER_AVAILABLE:
                result = checker_module.process_check_job({
                    "username": job["username"], "account_number": job["account_number"],
                    "bank": job["bank"], "website": job["website"],
                    "device_ip": device_ip,
                    "enabled_banks": checker_config.get("banks", {}),
                    "interbank_targets": checker_config.get("interbank_targets", [])
                }) or {}

                if result.get("success"):
                    raw_file = result.get("file", "") or ""
                    rel_file = _resolve_checker_screenshot_rel(raw_file)
                    checker_status = result.get("status", "SS ERROR")
                    extracted_name = result.get("name", "")
                    engine = result.get("engine", "")
                    bank_for_job = str(job.get("bank", "")).lower().strip()

                    _ew = ewallet_masked_status(bank_for_job, extracted_name, job.get("bank_holder_name", ""))

                    # 1. Trust checker.py's own INVALID determination
                    if checker_status == "INVALID":
                        status = "INVALID"

                    # 1b. Name is only a bank/e-wallet label or a number (e.g. "dana") -> nothing real to verify
                    elif (is_placeholder_name(extracted_name, bank_for_job, job.get("account_number", ""))
                          or is_placeholder_name(job.get("bank_holder_name", ""), bank_for_job, job.get("account_number", ""))):
                        status = "INVALID"
                        logger.info(f"  ℹ️ [Checker] Placeholder name (bank label/number): extracted='{extracted_name}' holder='{job.get('bank_holder_name','')}' → INVALID")

                    # 1c. E-wallet MASKED name (Fxxxxx Bxxxx): compare the SHAPE with the registered name
                    #     (word count, word lengths, visible letters in position).
                    elif _ew is not None:
                        status = _ew[0]
                        logger.info(f"  ℹ️ [Checker] {bank_for_job.upper()} masked name shape-check: '{extracted_name}' vs '{job.get('bank_holder_name','')}' → {_ew[1]} → {status}")

                    # 2. Special handling for BNI E-Wallets (DANA, OVO, etc.)
                    elif engine == "bni" and bank_for_job in _BNI_EWALLET_BANKS:
                        is_match = bni_ewallet_name_matches(extracted_name, job.get("bank_holder_name", ""))
                        status = "VALID" if is_match else "NO MATCH"
                        logger.info(f"  ℹ️ [Checker] BNI e-wallet ({bank_for_job}) prefix-match: '{extracted_name}' vs '{job.get('bank_holder_name','')}' → {status}")

                    # 3. Standard smart name matching (handles masked names, word order, etc.)
                    else:
                        status = "VALID" if name_matches(extracted_name, job.get("bank_holder_name", "")) else "NO MATCH"
                    checker_result_queue.put({
                        "ticket_id": ticket_id,
                        "status": status,
                        "extracted_name": extracted_name,
                        "screenshot_file": rel_file
                    })
                    logger.info(f"📱 [Checker/{device_ip}] {status} for {ticket_id}")
                    _cdev_update(device_ip, last_status=status, last_ticket=ticket_id, last_at=time.time())
                    _cdev_bump(device_ip, "done")
                else:
                    _job_failed = True
                    _cdev_update(device_ip, last_status="ERROR", last_ticket=ticket_id, last_at=time.time())
                    _cdev_bump(device_ip, "errors")
                    error_retries = job.get("error_retries", 0) + 1
                    if error_retries >= SCREENSHOT_ERROR_MAX_RETRIES:
                        err_raw_file = result.get("file", "") or ""
                        err_rel_file = _resolve_checker_screenshot_rel(err_raw_file)
                        checker_result_queue.put({
                            "ticket_id": ticket_id, "status": "SS ERROR",
                            "extracted_name": result.get("name", "") or "",
                            "screenshot_file": err_rel_file
                        })
                    else:
                        job["error_retries"] = error_retries
                        retry_tracker[ticket_id] = time.time() + 5
                        checker_job_queue.put(job)
            else:
                logger.warning(f"⚠️ Checker module not available. Marking {ticket_id} as SS ERROR")
                checker_result_queue.put({"ticket_id": ticket_id, "status": "SS ERROR", "extracted_name": "", "screenshot_file": ""})
        except Exception as e:
            if _checker_should_pause() or not is_site_enabled(checker_site_id):
                logger.warning(f"⏸️ [Checker/{device_ip}] Worker interrupted by pause during {ticket_id} — requeued for resume: {e}")
                checker_job_queue.put(job)
            else:
                logger.error(f"📱 [Checker/{device_ip}] Worker error: {e}", exc_info=True)
                _job_failed = True
                _cdev_update(device_ip, last_status="ERROR", last_ticket=ticket_id, last_at=time.time())
                _cdev_bump(device_ip, "errors")
                checker_result_queue.put({"ticket_id": ticket_id, "status": "SS ERROR", "extracted_name": "", "screenshot_file": ""})
        finally:
            _hb_stop.set()
            _hb_thread.join(timeout=2)
            with checker_lock:
                checker_busy_devices.discard(device_ip)
            _cdev_update(device_ip, ticket="", username="")
            # Only THIS device's ADB session is reset after a failure; other phones are untouched.
            if _job_failed and CHECKER_AVAILABLE:
                try: checker_module.shutdown_checker(device_ip)
                except Exception: pass
            release_device_lock(device_ip)
            checker_job_queue.task_done()
            time.sleep(2)

def scraper_worker(site_id, website_page, stop_event):
    global loop_count_global, batch_counter
    logger.info(f"🕷️ [Scraper/{site_id}] Worker started.")
    while not stop_event.is_set():
        _heartbeat(f"Scraper-{site_id}")
        if _is_paused():
            if stop_event.wait(0.5): break
            continue
        if not is_site_enabled(site_id):
            # Site disabled — pause scraping for THIS site only, without
            # killing its tab/thread. Resumes automatically once re-enabled.
            if stop_event.wait(1.0): break
            continue
        if is_approving_flag.is_set(site_id):
            deadline = time.monotonic() + 30
            while is_approving_flag.is_set(site_id) and time.monotonic() < deadline:
                if stop_event.wait(0.5): return
            if stop_event.is_set(): break
            continue

        loop_count_global += 1
        cfg = site_cfg(site_id)
        try:
            new_tickets = run_pw(scrape_tickets(site_id, website_page), timeout=90)
            if new_tickets:
                batch_counter += 1; current_batch_id = f"batch_{batch_counter}"
                for ticket in new_tickets:
                    ticket["batch_id"] = current_batch_id
                    is_new_or_optional = any(t in ticket.get("tags", []) for t in ["FIRST WITHDRAWAL", "OPTIONAL BANK"])
                    is_always_send = "ALWAYS SEND" in ticket.get("tags", [])
                    is_obscure = bool(ticket.get("obscure_note"))
                    is_hold = bool(ticket.get("is_hold_note"))
                    is_ask = "ASK NOTE" in ticket.get("tags", [])
                    action = ticket.get("action")
                    tcfg = effective_cfg(site_id, ticket.get("website_name"))   # per-website config

                    is_new_ticket = "FIRST WITHDRAWAL" in ticket.get("tags", [])
                    is_paused_repeat = action == "auto_approve_repeat" and not is_new_ticket and tcfg.get("skip_non_new_auto_approve", False)

                    # ── HOLD GATE (absolute): Notes are checked against the live HOLD / OBSCURE word list BEFORE any
                    # auto-approve decision. A hold ticket NEVER reaches the auto-approve branches below, whatever its
                    # bank / amount / repeat status. It always goes Teams + checker and then follows the
                    # "Hold notes - how to approve" setting (Manual = you click Approve in the Agent).
                    if is_obscure or is_hold or _notes_are_hold_or_obscure(ticket["ticket_id"], ticket.get("notes", ""), ticket.get("username", "")):
                        if "OBSCURE NOTE" not in ticket.get("tags", []):
                            ticket.setdefault("tags", []).append("OBSCURE NOTE")
                            if not (is_obscure or is_hold):     # the scraper already built the message for hold tickets
                                ticket["message"] = _obscure_note_message(ticket["ticket_id"], ticket["username"], notes=ticket.get("notes", ""))
                        ticket["obscure_note"] = True
                        ticket["action"] = "send"
                        _ensure_note_overrides(ticket["ticket_id"], ticket["tags"], ticket.get("notes", ""), ticket.get("username", ""))
                        site_for_ticket = _split_ticket(ticket["ticket_id"])[0]
                        logger.info(f"[Scraper/{site_id}] ⏸️ HOLD GATE: {ticket['username']} ({ticket['ticket_id']}) notes match a HOLD/OBSCURE word - auto-approve skipped, mode={'AUTO' if _note_auto_mode(ticket['ticket_id']) else 'MANUAL'}")
                        if tcfg.get("auto_send_enabled", True):
                            with state_lock: queued_tickets_global.add(ticket["ticket_id"])
                        if _needs_ss_check(ticket.get("tags", [])):
                            _enqueue_ss_check(ticket, site_for_ticket)   # record FIRST, so a fast Teams reply can't beat it
                        if tcfg.get("auto_send_enabled", True):
                            send_queue.put(ticket)
                    elif is_paused_repeat:
                        # Repeat auto-approve is PAUSED for this site — skip entirely.
                        # Does NOT fall back to Teams. Ticket stays unprocessed and
                        # will be re-evaluated next scrape cycle — resumes on its own
                        # (no Teams message, no auto-approve) once un-paused.
                        logger.info(f"[Scraper/{site_id}] ⏸️ Skipped (non-new auto-approve paused, NOT sent to Teams): {ticket['username']} ({ticket['ticket_id']})")
                    elif action == "auto_approve_repeat" and tcfg.get("auto_approve_enabled", True):
                        # Amount + bank-method match already verified in the scraper.
                        # Never true for FIRST WITHDRAWAL tickets (excluded in the
                        # scraper's is_repeat_auto_eligible check) — those always
                        # go through Teams + screenshot check like nngaming.
                        _src_ok, _src_why = _mystic_source_precheck(ticket["ticket_id"], ticket["bank_str"], cfg=tcfg)
                        if not _src_ok:
                            logger.warning(f"[Scraper/{site_id}] ⏳ Auto-approve NOT queued: {ticket['ticket_id']} — {_src_why}. Configure Devices → Payout Source.")
                        else:
                            with state_lock:
                                queued_tickets_global.add(ticket["ticket_id"]); sent_tickets_global.add(ticket["ticket_id"]); sent_usernames_global[ticket["username"]] = ticket["ticket_id"]
                            approve_queue.put({"type": "direct_approve", "ticket_id": ticket["ticket_id"], "ticket_uuid": ticket["ticket_uuid"], "username": ticket["username"], "bank_str": ticket["bank_str"], "amount": ticket["amount"]})
                            logger.info(f"[Scraper/{site_id}] 🤖 Auto-approve queued (no Teams): {ticket['username']} ({ticket['ticket_id']}) amount={ticket['amount']}")
                    elif is_new_or_optional or is_always_send or is_obscure or is_hold or is_ask:
                        site_for_ticket = _split_ticket(ticket["ticket_id"])[0]
                        if False:   # HOLD now behaves exactly like OBSCURE: always Teams + checker, a reply is required
                            _hold_ticket_for_ui(ticket)
                        else:
                            # NEW / OPT / ALWAYS SEND / OBSCURE / HOLD -> Teams + checker, wait for reply
                            if tcfg.get("auto_send_enabled", True):
                                with state_lock: queued_tickets_global.add(ticket["ticket_id"])
                            if _needs_ss_check(ticket.get("tags", [])):   # includes OBSCURE
                                _enqueue_ss_check(ticket, site_for_ticket)   # record FIRST, so a fast Teams reply can't beat it
                            if tcfg.get("auto_send_enabled", True):
                                send_queue.put(ticket)
                    elif action == "auto_approve":
                        if tcfg.get("auto_approve_enabled", True):
                            _src_ok, _src_why = _mystic_source_precheck(ticket["ticket_id"], ticket["bank_str"], cfg=tcfg)
                            if not _src_ok:
                                logger.warning(f"[Scraper/{site_id}] ⏳ Auto-approve NOT queued: {ticket['ticket_id']} — {_src_why}. Configure Devices → Payout Source.")
                            else:
                                with state_lock:
                                    queued_tickets_global.add(ticket["ticket_id"]); sent_tickets_global.add(ticket["ticket_id"]); sent_usernames_global[ticket["username"]] = ticket["ticket_id"]
                                approve_queue.put({"type": "direct_approve", "ticket_id": ticket["ticket_id"], "ticket_uuid": ticket["ticket_uuid"], "username": ticket["username"], "bank_str": ticket["bank_str"], "amount": ticket["amount"]})
                    elif action == "auto_approve_repeat":
                        # Only reachable if auto_approve_enabled (master switch) is OFF —
                        # skip_non_new_auto_approve is already handled above (is_paused_repeat)
                        # and never falls through to here. Falls back to a normal Teams send.
                        if tcfg.get("auto_send_enabled", True):
                            with state_lock: queued_tickets_global.add(ticket["ticket_id"])
                            send_queue.put(ticket)
                    else:
                        if tcfg.get("auto_send_enabled", True):
                            with state_lock: queued_tickets_global.add(ticket["ticket_id"])
                            send_queue.put(ticket)
        except _NeedsReconnect:
            raise
        except Exception as e:
            if _is_browser_closed_error(e) or stop_event.is_set():
                raise
            logger.error(f"[Scraper/{site_id}] Error: {e}", exc_info=True)

        with state_lock: has_pending = bool(pending_approvals)
        if stop_event.wait(random.uniform(4.0, 6.0) if has_pending else random.uniform(6.0, 9.0)):
            break

def teams_send_worker(teams_page, stop_event):
    logger.info("📨 [TeamsSend] Worker started.")
    while not stop_event.is_set():
        _heartbeat("TeamsSend")
        if _is_paused():
            if stop_event.wait(1): break
            continue

        sent_any = False
        deferred = []  # tickets belonging to a currently-disabled site — held, not lost
        while not send_queue.empty():
            _heartbeat("TeamsSend")
            try: ticket = send_queue.get_nowait()
            except queue.Empty: break
            site_id = ticket.get("site") or _split_ticket(ticket["ticket_id"])[0]
            if not is_site_enabled(site_id):
                deferred.append(ticket)
                send_queue.task_done()
                continue
            if not effective_cfg(site_id, ticket.get("website_name")).get("auto_send_enabled", True):
                send_queue.task_done(); continue
            with state_lock: already = ticket["ticket_id"] in sent_tickets_global
            if already:
                send_queue.task_done(); continue
            try:
                run_pw(_send_single_ticket(teams_page, ticket), timeout=120)
                sent_any = True
            except Exception as e:
                if _is_browser_closed_error(e) or stop_event.is_set():
                    with state_lock:
                        already_tracked = ticket["ticket_id"] in sent_tickets_global
                        if not already_tracked: queued_tickets_global.discard(ticket["ticket_id"])
                    for d in deferred: send_queue.put(d)
                    raise
                retry_count = ticket.get("_send_retries", 0) + 1
                if retry_count >= 5:
                    logger.error(f"[TeamsSend] 🗑️ Dropping {ticket['ticket_id']} after {retry_count} attempts.")
                    with state_lock:
                        queued_tickets_global.discard(ticket["ticket_id"]); sent_tickets_global.discard(ticket["ticket_id"])
                else:
                    ticket["_send_retries"] = retry_count
                    with state_lock: queued_tickets_global.discard(ticket["ticket_id"])
                    send_queue.put(ticket)
                if stop_event.wait(2): break
                break
            finally:
                try: send_queue.task_done()
                except ValueError: pass

        for d in deferred:
            send_queue.put(d)

        if stop_event.wait(0.5 if sent_any else 1.0): break

def screenshot_worker(website_pages, teams_page, stop_event):
    """website_pages: dict of site_id -> page. Only used to satisfy the
    process_screenshot_checks(website_page, teams_page) signature; the
    actual site the checker acted on is looked up from the ticket itself,
    so any single page reference works here (it's not used for navigation)."""
    logger.info("📸 [Screenshot] Worker started.")
    any_page = next(iter(website_pages.values()), None) if website_pages else None
    while not stop_event.is_set():
        _heartbeat("Screenshot")
        if _is_paused() or not config.get("auto_screenshot_enabled", True):
            if stop_event.wait(2): break
            continue

        while not checker_result_queue.empty():
            try:
                res = checker_result_queue.get_nowait(); tid = res["ticket_id"]
                _checker_active_discard(tid)
                with screenshot_lock:
                    if tid in pending_screenshot_checks:
                        info = pending_screenshot_checks[tid]
                        info["remark_result"] = res["status"]; info["extracted_name"] = res.get("extracted_name", ""); info["screenshot_file"] = res.get("screenshot_file", ""); info["needs_remark_fill"] = True
                save_screenshot_pending(); checker_result_queue.task_done()
            except queue.Empty:
                break

        try:
            run_pw(process_screenshot_checks(any_page, teams_page), timeout=30)
        except Exception as e:
            if _is_browser_closed_error(e) or stop_event.is_set(): raise
            logger.error(f"[Screenshot] Check error: {e}", exc_info=True)

        if stop_event.wait(2): break

APPROVAL_VERIFY_SECONDS    = 15
APPROVAL_VERIFY_MAX_CHECKS = 10
_approval_retry_lock   = threading.RLock()
_approval_retry_jobs   = {}
_approval_retry_timers = {}

SOURCE_RETRY_SECONDS = 60
SOURCE_RETRY_MAX     = 30    # 30 minutes, then stop and require manual action
_source_retry_lock   = threading.RLock()
_source_retry_jobs   = {}


def _source_retry_path() -> str:
    return _agent_path("source_retry_jobs.json")


def _load_source_retry_jobs() -> dict:
    try:
        with open(_source_retry_path(), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_source_retry_jobs() -> None:
    try:
        with _source_retry_lock:
            data = dict(_source_retry_jobs)
        path = _source_retry_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f"[Approve] Could not persist source retry jobs: {e}")


def _clear_source_retry(ticket_id: str) -> None:
    with _source_retry_lock:
        if _source_retry_jobs.pop(ticket_id, None) is not None:
            _save_source_retry_jobs()


def _approval_retry_path() -> str:
    return _agent_path("approval_retry_jobs.json")


def _load_approval_retry_jobs() -> dict:
    try:
        with open(_approval_retry_path(), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_approval_retry_jobs() -> None:
    try:
        with _approval_retry_lock:
            data = copy.deepcopy(_approval_retry_jobs)
        path = _approval_retry_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f"[Approve] Could not persist approval verification jobs: {e}")


def _clear_approval_verify(ticket_id: str) -> None:
    with _approval_retry_lock:
        removed = _approval_retry_jobs.pop(ticket_id, None)
        timer = _approval_retry_timers.pop(ticket_id, None)
    if timer is not None:
        try: timer.cancel()
        except Exception: pass
    if removed is not None:
        _save_approval_retry_jobs()


def _arm_approval_verify(ticket_id: str, stop_event, delay: float = APPROVAL_VERIFY_SECONDS) -> None:
    holder = {}

    def _fire():
        with _approval_retry_lock:
            if _approval_retry_timers.get(ticket_id) is not holder.get("timer"):
                return
            _approval_retry_timers.pop(ticket_id, None)
            if ticket_id not in _approval_retry_jobs:
                return
        if not stop_event.is_set():
            approve_queue.put({"type": "approval_verify", "ticket_id": ticket_id})

    timer = threading.Timer(max(0.0, delay), _fire)
    timer.daemon = True
    holder["timer"] = timer
    with _approval_retry_lock:
        old = _approval_retry_timers.pop(ticket_id, None)
        _approval_retry_timers[ticket_id] = timer
    if old is not None:
        try: old.cancel()
        except Exception: pass
    timer.start()


def _schedule_approval_verify(job: dict, stop_event) -> bool:
    ticket_id = str(job.get("ticket_id") or "")
    ticket_uuid = str(job.get("ticket_uuid") or "").strip()
    if not ticket_id or not ticket_uuid:
        return False
    site_id, _ = _split_ticket(ticket_id)
    if site_id not in APPROVERS:
        return False
    with _approval_retry_lock:
        if ticket_id in _approval_retry_jobs:
            return False
        rec = dict(job)
        rec["website_name"] = _ticket_website.get(ticket_id, rec.get("website_name", ""))
        rec["_verify_checks"] = 0
        rec["_verify_clicks"] = 0
        rec["_verify_created"] = datetime.datetime.now().isoformat()
        _approval_retry_jobs[ticket_id] = rec
    _save_approval_retry_jobs()
    _arm_approval_verify(ticket_id, stop_event)
    logger.info(
        f"  🔎 [Approve] {ticket_id} ({job.get('username', '')}) queued for verification "
        f"({APPROVAL_VERIFY_MAX_CHECKS} checks, {APPROVAL_VERIFY_SECONDS}s apart)."
    )
    return True


def _approval_uses_script(job: dict) -> bool:
    ticket_id = str(job.get("ticket_id") or "")
    site_id, _ = _split_ticket(ticket_id)
    if site_id not in ("nekatwin", "macantogel"):
        return False
    cfg = ticket_cfg(ticket_id, job.get("website_name"))
    bank = _extract_bank_name_for_site(site_id, job.get("bank_str", ""))
    return _resolve_channel_code_for_site(site_id, cfg, bank).strip().upper() == "SCRIPT"


def _approval_recheck_eligible(job: dict):
    ticket_id = str(job.get("ticket_id") or "")
    site_id, _ = _split_ticket(ticket_id)
    cfg = ticket_cfg(ticket_id, job.get("website_name"))
    if not cfg.get("auto_approve_enabled", False):
        return False, "auto-approve is disabled for this site"
    bank = _extract_bank_name_for_site(site_id, job.get("bank_str", ""))
    if bank not in {str(k).lower() for k in cfg.get("bank_method_map", {})}:
        return False, f"bank '{bank}' is not mapped"
    channel = _resolve_channel_code_for_site(site_id, cfg, bank)
    aa_min, aa_max = _nekatwin_channel_range(cfg, channel)
    amount = float(job.get("amount", 0) or 0)
    if not job.get("skip_range") and not (aa_min <= amount <= aa_max):
        return False, f"amount {amount:g} is outside {aa_min:g}-{aa_max:g}"
    return True, ""


async def _approval_refresh_table(page, site_id: str) -> bool:
    if site_id in ("nngaming", "sepuh", "qqdewa"):
        selectors = ["#withdrawlistSearch", "#withdrawlistCari", "#searchBtn", "#cariBtn",
                     "button.btn-search", "button.btn-cari", "a.btn-refresh", ".reload-table",
                     "text=Cari", "button:has-text('Cari')", "a:has-text('Cari')"]
    elif site_id in ("longanwin", "tongkang"):
        selectors = ["button:has-text('Search')", "button:has-text('Filter')",
                     ".dt-button:has-text('Reload')", "a.btn-refresh"]
    elif site_id in ("mystic", "persikwin"):
        selectors = ["#newwdSearch", "a.btn-refresh", "button[onclick*='search']", ".reload-table"]
    else:
        return False
    for selector in selectors:
        try:
            btn = await page.query_selector(selector)
            if btn and await asyncio.wait_for(btn.is_visible(), timeout=2):
                await asyncio.wait_for(btn.click(), timeout=5)
                return True
        except Exception:
            continue
    return False


async def _approval_probe_nngaming(page, raw_id: str) -> str:
    for _ in range(10):
        try:
            n = await page.evaluate("() => document.querySelectorAll('#TableId tbody tr').length")
            if n: break
        except Exception: pass
        await asyncio.sleep(0.4)
    try:
        return await asyncio.wait_for(page.evaluate(
            """(raw) => {
                const table = document.getElementById('TableId');
                if (!table) return 'unknown';
                for (const a of table.querySelectorAll('a')) {
                    if ((a.getAttribute('value') || '') === raw) return 'pending';
                }
                return (table.innerText || '').includes(raw) ? 'done' : 'gone';
            }""", raw_id), timeout=8)
    except Exception:
        return "unknown"


async def _approval_probe_datatable(page, raw_id: str, ticket_uuid: str) -> str:
    try: await page.wait_for_selector('#DataTables_Table_0', timeout=8000)
    except Exception: pass
    try: await page.wait_for_selector('#DataTables_Table_0_processing', state='hidden', timeout=6000)
    except Exception: pass
    try:
        return await asyncio.wait_for(page.evaluate(
            """(args) => {
                const table = document.getElementById('DataTables_Table_0');
                if (!table) return 'unknown';
                let found = false;
                for (const row of table.querySelectorAll('tbody tr')) {
                    const txt = row.innerText || '';
                    if (txt.includes(args.raw) || (args.uuid && txt.includes(args.uuid))) found = true;
                    for (const a of row.querySelectorAll('a[data-url]')) {
                        const u = a.getAttribute('data-url') || '';
                        if (args.uuid && u.includes('approveafterapproved/' + args.uuid)) return 'pending';
                    }
                }
                return found ? 'done' : 'gone';
            }""", {"raw": raw_id, "uuid": ticket_uuid}), timeout=8)
    except Exception:
        return "unknown"


async def _approval_probe_mystic(page, raw_id: str, ticket_uuid: str) -> str:
    for _ in range(12):
        try:
            n = await page.evaluate("(id) => document.querySelectorAll('#' + id + ' tbody tr').length", _mystic_table()["table_id"])
            if n: break
        except Exception: pass
        await asyncio.sleep(0.4)
    try:
        return await asyncio.wait_for(page.evaluate(
            """(args) => {
                const table = document.getElementById(args.tid);
                if (!table) return 'unknown';
                const marker = document.getElementById('ticketid' + args.uuid);
                if (!marker) {
                    return (table.innerText || '').includes(args.raw) ? 'done' : 'gone';
                }
                const row = marker.closest('tr');
                if (!row) return 'pending';
                const cell = row.querySelector('td:nth-child(' + args.st + ')');
                const status = (cell ? cell.innerText : '').trim().toLowerCase();
                if (!status) return 'pending';
                return status === 'processing' ? 'pending' : 'not_ready';
            }""", {"raw": raw_id, "uuid": ticket_uuid, "tid": _mystic_table()["table_id"], "st": _mystic_table()["status"]}), timeout=8)
    except Exception:
        return "unknown"


async def _approval_probe_nekatwin(page, raw_id: str) -> str:
    try: await page.wait_for_selector('tr[id^="withdrawPending-"]', timeout=6000)
    except Exception: pass
    try:
        return await asyncio.wait_for(page.evaluate(
            """(raw) => {
                if (document.getElementById('withdrawPending-' + raw)) return 'pending';
                if (document.querySelector('tr[id^="withdrawPending-"]')) return 'gone';
                const body = (document.body.innerText || '').toLowerCase();
                if (body.includes('no data') || body.includes('tidak ada')) return 'gone';
                return (document.querySelector('table') && body.includes('withdraw')) ? 'gone' : 'unknown';
            }""", raw_id), timeout=8)
    except Exception:
        return "unknown"


async def _approval_probe_script(page, raw_id: str) -> str:
    for _ in range(10):
        try:
            n = await page.evaluate("() => document.querySelectorAll('tr').length")
            if n: break
        except Exception: pass
        await asyncio.sleep(0.4)
    try:
        return await asyncio.wait_for(page.evaluate(
            """(raw) => {
                if (!(location.pathname || '').includes('/trx/withdrawals')) return 'unknown';
                const needle = 'TICKET: ' + raw;
                const rows = document.querySelectorAll('tr');
                for (const row of rows) {
                    const txt = row.innerText || '';
                    if (!txt.includes(needle)) continue;
                    return txt.toLowerCase().includes('pending manual') ? 'pending' : 'done';
                }
                const body = (document.body.innerText || '').toLowerCase();
                if (body.includes('no data') || body.includes('tidak ada')) return 'gone';
                return rows.length ? 'gone' : 'unknown';
            }""", raw_id), timeout=8)
    except Exception:
        return "unknown"


async def _approval_panel_state(job: dict, website_pages: dict) -> str:
    ticket_id = str(job.get("ticket_id") or "")
    site_id, raw_id = _split_ticket(ticket_id)
    ticket_uuid = str(job.get("ticket_uuid") or "").strip()
    if not raw_id or not ticket_uuid:
        return "unknown"
    use_script = _approval_uses_script(job)
    page = None
    lock = None
    if use_script:
        page = await _get_or_open_script_page(owner_site=site_id)
    else:
        page = website_pages.get(site_id)
    lock = website_page_locks.get(site_id)
    if page is None or lock is None:
        return "unknown"
    try:
        await asyncio.wait_for(lock.acquire(), timeout=30)
    except Exception:
        return "unknown"
    try:
        try:
            if page.is_closed(): return "unknown"
        except Exception:
            return "unknown"
        try:
            url = (page.url or "").lower()
            if "login" in url or "signin" in url:
                ok = await (_ensure_script_logged_in(page, site_id) if use_script else _ensure_site_logged_in(page, site_id))
                if not ok: return "unknown"
        except Exception:
            return "unknown"
        if use_script:
            try: await asyncio.wait_for(page.reload(timeout=20000), timeout=25)
            except Exception: pass
            await asyncio.sleep(1.5)
            if not await _ensure_script_logged_in(page, site_id): return "unknown"
            if not await _navigate_to_script_withdrawals(page, site_id): return "unknown"
            return await _approval_probe_script(page, raw_id)
        if site_id in ("nekatwin", "macantogel"):
            try: await asyncio.wait_for(page.reload(timeout=20000), timeout=25)
            except Exception: pass
            await asyncio.sleep(2)
            if not await _ensure_site_logged_in(page, site_id): return "unknown"
            return await _approval_probe_nekatwin(page, raw_id)
        refreshed = await _approval_refresh_table(page, site_id)
        if not refreshed:
            try: await asyncio.wait_for(page.reload(timeout=20000), timeout=25)
            except Exception: pass
            await asyncio.sleep(2)
        else:
            await asyncio.sleep(1.2)
        try:
            url = (page.url or "").lower()
            if "login" in url or "signin" in url:
                if not await _ensure_site_logged_in(page, site_id): return "unknown"
        except Exception:
            return "unknown"
        if site_id in ("mystic", "persikwin"):
            return await _approval_probe_mystic(page, raw_id, ticket_uuid)
        if site_id in ("longanwin", "tongkang"):
            return await _approval_probe_datatable(page, raw_id, ticket_uuid)
        return await _approval_probe_nngaming(page, raw_id)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.warning(f"[Approve] Verification probe failed for {ticket_id}: {e}")
        return "unknown"
    finally:
        try: lock.release()
        except Exception: pass


def _finish_approval_verify(ticket_id: str) -> None:
    _clear_approval_verify(ticket_id)
    with state_lock:
        queued_tickets_global.discard(ticket_id)


def _schedule_source_retry(job: dict, stop_event) -> None:
    """Retry a Teams-approved ticket whose payout source is not usable yet."""
    ticket_id = job.get("ticket_id", "")
    if not ticket_id:
        return
    n = int(job.get("source_retry", 0)) + 1
    if n > SOURCE_RETRY_MAX:
        _clear_source_retry(ticket_id)
        logger.error(
            f"[Approve] 🛑 {ticket_id} ({job.get('username', '')}) still has no usable payout source "
            f"after {SOURCE_RETRY_MAX} min — configure Devices → Payout Source, then approve it MANUALLY."
        )
        return
    job2 = dict(job); job2["source_retry"] = n
    with _source_retry_lock:
        _source_retry_jobs[ticket_id] = job2
    _save_source_retry_jobs()
    if n == 1:
        logger.info(
            f"  🔁 [Approve] {ticket_id} approved in Teams but payout source unusable — retrying "
            f"every {SOURCE_RETRY_SECONDS}s (up to {SOURCE_RETRY_MAX} min)."
        )

    def _requeue():
        with _source_retry_lock:
            current = _source_retry_jobs.get(ticket_id)
        if not current or stop_event.is_set():
            return
        approve_queue.put(dict(current))
    _t = threading.Timer(SOURCE_RETRY_SECONDS, _requeue)
    _t.daemon = True
    _t.start()


def approve_worker(website_pages, stop_event):
    """website_pages: dict of site_id -> page. Each job resolves its own
    page by the site prefix on its ticket_id."""
    logger.info("🚀 [Approve] Dedicated approve worker started.")
    with _source_retry_lock:
        _source_retry_jobs.update(_load_source_retry_jobs())
        _pending_retries = list(_source_retry_jobs.values())
    for _job in _pending_retries:
        approve_queue.put(dict(_job))
    if _pending_retries:
        logger.info(f"[Approve] Re-queued {len(_pending_retries)} payout-source retry job(s) from disk.")
    with _approval_retry_lock:
        _approval_retry_jobs.update(_load_approval_retry_jobs())
        _pending_verify = list(_approval_retry_jobs.keys())
    for _tid in _pending_verify:
        _arm_approval_verify(_tid, stop_event)
    if _pending_verify:
        logger.info(f"[Approve] Re-armed {len(_pending_verify)} approval verification job(s) from disk.")
    while not stop_event.is_set():
        _heartbeat("Approve")
        if _is_paused():
            if stop_event.wait(1): break
            continue
        if approve_queue.empty():
            if stop_event.wait(0.1): break   # was 0.5s: pick up new approve jobs faster
            continue
        try: job = approve_queue.get_nowait()
        except queue.Empty: continue

        # HOLD/OBSCURE: remember it INSIDE the job (it is saved to approval_retry_jobs.json / source_retry_jobs.json),
        # so MANUAL BOT survives a restart and every retry click.
        if job.get("type") == "direct_approve":
            _jt = job.get("ticket_id", "")
            if _remark_override.get(_jt) == HOLD_NOTE_REMARK:
                job["note_override"] = True
            if job.get("note_override"):
                _remark_override[_jt] = HOLD_NOTE_REMARK
                _bank_method_override[_jt] = "manual"

        if job.get("type") == "direct_approve" and _hold_site_needs_human(job.get("ticket_id", "")):
            _hid = job.get("ticket_id", "")
            logger.warning(f"[Approve] ✋ Dropped click job for {_hid}: HOLD/OBSCURE must be approved MANUALLY on the website (never MPay).")
            with state_lock: queued_tickets_global.discard(_hid)
            continue

        if job.get("type") == "direct_approve" and _hold_auto_blocked(job.get("ticket_id", "")):
            _hid = job.get("ticket_id", "")
            logger.warning(f"[Approve] ✋ HOLD GATE: dropped auto-approve click for {_hid} - Notes are HOLD/OBSCURE and mode is MANUAL. Click Approve in the Agent UI.")
            with state_lock: queued_tickets_global.discard(_hid)
            continue

        if job.get("type") in ("direct_approve", "auto_reject", "approval_verify"):
            job_site_id, _ = _split_ticket(job["ticket_id"])
            if not is_site_enabled(job_site_id):
                # Site paused — put the job back rather than drop it; it
                # resumes automatically the moment the site is re-enabled.
                approve_queue.put(job)
                try: approve_queue.task_done()
                except ValueError: pass
                if stop_event.wait(1.0): break
                continue

        try:
            if job.get("type") == "direct_approve":
                site_id, _ = _split_ticket(job["ticket_id"])
                with _approval_retry_lock:
                    _verify_active = job["ticket_id"] in _approval_retry_jobs
                if _verify_active:
                    logger.info(f"[Approve] {job['ticket_id']} already has an active verification job — skipping duplicate direct click.")
                    continue
                page = website_pages.get(site_id)
                if not page:
                    logger.error(f"[Approve] No page for site '{site_id}' — dropping job {job['ticket_id']}")
                    with state_lock:
                        sent_tickets_global.discard(job["ticket_id"]); queued_tickets_global.discard(job["ticket_id"]); _release_username(job["username"], job["ticket_id"])
                else:
                    success = run_pw(
                        try_direct_auto_approve(job["ticket_id"], job["ticket_uuid"], job["username"], job["bank_str"], job["amount"], page, skip_range=bool(job.get("skip_range", False))),
                        timeout=120
                    )
                    if success == "source_missing":
                        _tid = job["ticket_id"]
                        _clear_approval_verify(_tid)
                        with state_lock:
                            _already_approved = _tid in approved_tickets_global
                            sent_tickets_global.discard(_tid); queued_tickets_global.discard(_tid)
                            _release_username(job["username"], _tid)
                        if _already_approved:
                            _schedule_source_retry(job, stop_event)
                        else:
                            logger.warning(
                                f"[Approve] ⏳ {_tid} NOT approved: payout source missing/ambiguous. "
                                f"Configure Devices → Payout Source — the next scrape will retry."
                            )
                    else:
                        _tid = job["ticket_id"]
                        _clear_source_retry(_tid)
                        _schedule_approval_verify(job, stop_event)
                        with _approval_retry_lock:
                            _will_verify = _tid in _approval_retry_jobs
                        if success == "status_changed":
                            with state_lock:
                                _release_username(job["username"], _tid)
                        elif not success:
                            with state_lock:
                                _release_username(job["username"], _tid)
                            if _will_verify:
                                logger.warning(f"[Approve] ❌ Auto-approve attempt failed for {_tid} — checking the site before retrying.")
                            else:
                                with state_lock:
                                    queued_tickets_global.discard(_tid)
                                logger.error(f"[Approve] 🛑 {_tid} could not be verified after a failed click — approve it MANUALLY.")
                        elif _will_verify:
                            logger.info(f"[Approve] ✅ Click reported success for {_tid} — verifying it left the pending list.")
            elif job.get("type") == "approval_verify":
                _tid = job.get("ticket_id", "")
                with _approval_retry_lock:
                    rec = copy.deepcopy(_approval_retry_jobs.get(_tid) or {})
                if not rec:
                    continue
                if rec.get("note_override"):
                    _remark_override[_tid] = HOLD_NOTE_REMARK
                    _bank_method_override[_tid] = "manual"
                rec["_verify_checks"] = int(rec.get("_verify_checks", 0)) + 1
                checks = rec["_verify_checks"]
                try:
                    state = run_pw(_approval_panel_state(rec, website_pages), timeout=150)
                except Exception as e:
                    if _is_browser_closed_error(e) or stop_event.is_set():
                        raise
                    logger.warning(f"[Approve] Verification error for {_tid}: {e}")
                    state = "unknown"
                if state in ("gone", "done"):
                    if int(rec.get("_verify_clicks", 0)) > 0:
                        logger.info(f"  ✅ [Approve] {_tid} ({rec.get('username', '')}) no longer pending after {checks} check(s).")
                    else:
                        logger.debug(f"[Approve] {_tid} verified gone from the pending list.")
                    _finish_approval_verify(_tid)
                elif checks >= APPROVAL_VERIFY_MAX_CHECKS:
                    _finish_approval_verify(_tid)
                    if state == "pending":
                        logger.error(f"[Approve] 🛑 {_tid} ({rec.get('username', '')}) is still PENDING on the site after {checks} checks — approve it MANUALLY.")
                    elif state == "not_ready":
                        logger.error(f"[Approve] 🛑 {_tid} ({rec.get('username', '')}) is still on the site but never became ready after {checks} checks — approve it MANUALLY.")
                    else:
                        logger.error(f"[Approve] 🛑 {_tid} ({rec.get('username', '')}) could not be verified after {checks} checks — check the site and approve it MANUALLY.")
                elif state == "pending":
                    _ok, _why = _approval_recheck_eligible(rec)
                    site_id, _ = _split_ticket(_tid)
                    page = website_pages.get(site_id)
                    if not _ok:
                        _finish_approval_verify(_tid)
                        logger.warning(f"[Approve] ⚠️ {_tid} still pending but will NOT be retried: {_why}. Approve it MANUALLY.")
                    elif not page:
                        logger.warning(f"[Approve] ⚠️ No page for site '{site_id}' while verifying {_tid}.")
                        with _approval_retry_lock:
                            _approval_retry_jobs[_tid] = rec
                        _save_approval_retry_jobs()
                        _arm_approval_verify(_tid, stop_event)
                    else:
                        note_ticket_website(_tid, rec.get("website_name"))
                        rec["_verify_clicks"] = int(rec.get("_verify_clicks", 0)) + 1
                        logger.warning(f"  🔁 [Approve] {_tid} ({rec.get('username', '')}) still pending — retrying approval (check {checks}/{APPROVAL_VERIFY_MAX_CHECKS}).")
                        try:
                            result = run_pw(
                                try_direct_auto_approve(
                                    _tid, rec.get("ticket_uuid", ""), rec.get("username", ""),
                                    rec.get("bank_str", ""), float(rec.get("amount", 0) or 0),
                                    page, skip_range=bool(rec.get("skip_range", False))
                                ),
                                timeout=120
                            )
                        except Exception as e:
                            if _is_browser_closed_error(e) or stop_event.is_set():
                                raise
                            logger.warning(f"[Approve] Retry click failed for {_tid}: {e}")
                            result = False
                        if result == "source_missing":
                            _finish_approval_verify(_tid)
                            with state_lock:
                                _already_approved = _tid in approved_tickets_global
                                sent_tickets_global.discard(_tid); queued_tickets_global.discard(_tid)
                                _release_username(rec.get("username", ""), _tid)
                            if _already_approved:
                                _src_job = dict(rec)
                                _src_job["type"] = "direct_approve"
                                _schedule_source_retry(_src_job, stop_event)
                            else:
                                logger.warning(f"[Approve] ⏳ {_tid} NOT approved: payout source missing/ambiguous. Configure Devices → Payout Source.")
                        else:
                            with _approval_retry_lock:
                                _approval_retry_jobs[_tid] = rec
                            _save_approval_retry_jobs()
                            _arm_approval_verify(_tid, stop_event)
                else:
                    if checks == 1:
                        logger.warning(f"  ⚠️ [Approve] Could not read the site state for {_tid} (check {checks}/{APPROVAL_VERIFY_MAX_CHECKS}).")
                    with _approval_retry_lock:
                        _approval_retry_jobs[_tid] = rec
                    _save_approval_retry_jobs()
                    _arm_approval_verify(_tid, stop_event)
            elif job.get("type") == "auto_reject":
                site_id, _ = _split_ticket(job["ticket_id"])
                page = website_pages.get(site_id)
                lock = website_page_locks.get(site_id)
                if not page or lock is None:
                    logger.error(f"[Approve] No page for site '{site_id}' — dropping auto-reject {job['ticket_id']}")
                else:
                    res = run_pw(
                        auto_reject_ticket(job["ticket_id"], job["ticket_uuid"], job["username"],
                                           job["remark"], lock, page),
                        timeout=45
                    )
                    if res is True:
                        logger.info(f"[Approve] ✅ Website reject done: {job['username']} ({job['ticket_id']})")
                    else:
                        logger.warning(f"[Approve] ⚠️ Website reject FAILED for {job['username']} "
                                       f"({job['ticket_id']}) result={res} - reject it manually on the site")
        except Exception as e:
            if _is_browser_closed_error(e) or stop_event.is_set():
                approve_queue.task_done(); raise
            logger.error(f"[Approve] Job error: {e}", exc_info=True)
        finally:
            try: approve_queue.task_done()
            except ValueError: pass

        if stop_event.wait(0.3): break

NO_REPLY_EXPIRE_SECS = 3600      # Pending with no reply this long -> "No Reply" list (0 = off)
_gc_checked_at: dict = {}        # chat name -> when its messages were last read

def expire_no_reply_tickets():
    """Move unanswered tickets out of Pending. Never clicks Approve / Reject on the website."""
    if not NO_REPLY_EXPIRE_SECS: return
    limit = datetime.timedelta(seconds=NO_REPLY_EXPIRE_SECS)
    now = datetime.datetime.now()
    with state_lock: snapshot = dict(pending_approvals)
    for tid, info in snapshot.items():
        sent = ticket_sent_time.get(tid)
        gc_name = info.get("gc_name", "")
        if not sent or now - sent < limit or info.get("reply_approved"): continue
        if not is_site_enabled(_split_ticket(tid)[0]): continue
        checked = _gc_checked_at.get(gc_name)
        if not checked or checked < sent + limit: continue        # read the chat once after the hour first
        with screenshot_lock:
            check = pending_screenshot_checks.get(tid)
            if check is not None and not check.get("remark_filled"): continue
        with state_lock:
            if tid not in pending_approvals or pending_approvals[tid].get("reply_approved"): continue
        reject_ticket(info.get("username", ""), tid, gc_name, "no reply", replied_by="NO REPLY", reason="no_reply")
        logger.info(f"⌛ [No Reply] {tid} ({info.get('username','')}) moved out of Pending - handle it manually.")

def reply_worker(teams_page, stop_event):
    logger.info("⚡ [Reply] Worker started.")
    while not stop_event.is_set():
        _heartbeat("Reply")
        if _is_paused() or not config.get("auto_check_reply_enabled", True):
            if stop_event.wait(1): break
            continue
        with state_lock: has_pending = bool(pending_approvals)
        if not has_pending:
            new_tickets_event.wait(timeout=5.0); new_tickets_event.clear()
            if stop_event.is_set(): break
            continue
        try:
            _heartbeat("Reply")
            run_pw(check_replies(teams_page), timeout=90)
            expire_no_reply_tickets()
            _heartbeat("Reply")
        except Exception as e:
            if _is_browser_closed_error(e) or stop_event.is_set(): raise
            logger.error(f"[Reply] Error: {e}", exc_info=True)

        interval = _reply_poll_interval()
        signalled = new_tickets_event.wait(timeout=interval)
        if signalled: new_tickets_event.clear()
        if stop_event.is_set(): break

# ═══════════════ BROWSER SETUP ═══════════════
def _purge_playwright_loop():
    def _cancel_all():
        for task in asyncio.all_tasks(_playwright_loop):
            if not task.done(): task.cancel()
    try:
        _playwright_loop.call_soon_threadsafe(_cancel_all)
    except Exception:
        return   # loop already closed / not started - nothing to cancel
    time.sleep(0.5)

def _kill_chrome_on_debug_port():
    """Kill every Chrome started by the agent (the one with --remote-debugging-port=<CHROME_DEBUG_PORT>),
    including its child processes. Used by the hard stop so nothing is left running."""
    marker = f"--remote-debugging-port={CHROME_DEBUG_PORT}"
    killed = 0
    try:
        import psutil
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cmd = " ".join(p.info.get("cmdline") or [])
                if marker in cmd and "chrome" in (p.info.get("name") or "").lower():
                    for c in p.children(recursive=True):
                        try: c.kill()
                        except Exception: pass
                    p.kill(); killed += 1
            except Exception:
                continue
        return killed
    except ImportError:
        pass
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["wmic", "process", "where", "name='chrome.exe'", "get", "ProcessId,CommandLine", "/format:csv"],
                capture_output=True, text=True, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            for line in out.splitlines():
                if marker in line:
                    pid = line.strip().split(",")[-1]
                    if pid.isdigit():
                        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, timeout=10,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        killed += 1
        except Exception as e:
            logger.warning(f"Could not kill Chrome: {e}")
    else:
        try: subprocess.run(["pkill", "-f", marker], timeout=10)
        except Exception: pass
    return killed

def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("localhost", port)) == 0

def open_browser():
    if is_port_in_use(CHROME_DEBUG_PORT): return
    if not CHROME_PATH or not os.path.exists(CHROME_PATH):
        logger.error("❌ Google Chrome not found. Install Chrome, or hardcode CHROME_PATH.")
        return
    try:
        creation_flag = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        site_urls = [site_cfg(sid)["url"] for sid in SITE_IDS if is_site_enabled(sid) and sid not in SITE_CHROME_PROFILES]
        if not site_urls:
            logger.info("⏸️ No active site — skipping Chrome launch (nothing to open).")
            return
        chrome_args = [CHROME_PATH, f"--remote-debugging-port={CHROME_DEBUG_PORT}", f"--user-data-dir={CHROME_USER_DATA}", "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--disable-hang-monitor", "--no-first-run", "--no-default-browser-check"] + site_urls + [TEAMS_URL]
        subprocess.Popen(chrome_args, creationflags=creation_flag); time.sleep(6)
    except Exception as e:
        logger.error(f"❌ Failed to launch Chrome: {e}")

_dialog_autoaccept_installed_pages = set()

def _install_dialog_autoaccept(page):
    """Some sites (e.g. nekatwin's approveWithdrawPG) trigger native browser
    confirm()/alert() popups after an approve click — sometimes more than one
    in a row, and sometimes slow to appear. page.keyboard.press("Enter") does
    NOT reach these (they're outside the page's DOM) — Playwright's dialog
    event is used instead: every dialog that fires on this page, for as long
    as the page lives, gets auto-accepted (equivalent to pressing Enter/OK),
    no matter how many show up or how long they take."""
    if id(page) in _dialog_autoaccept_installed_pages:
        return
    _dialog_autoaccept_installed_pages.add(id(page))

    def _on_dialog(dialog):
        async def _accept():
            try:
                await dialog.accept()
                logger.info(f"  💬 Auto-accepted popup: {dialog.message[:80] if dialog.message else '(no message)'}")
            except Exception as e:
                logger.warning(f"  ⚠️ Failed to accept popup dialog: {e}")
        asyncio.ensure_future(_accept())

    page.on("dialog", _on_dialog)

async def _setup_browser():
    global browser_global, _playwright_instance
    open_browser()
    if _playwright_instance is not None:
        try: await _playwright_instance.stop()
        except Exception: pass
    _playwright_instance = await async_playwright().start()
    browser = await _playwright_instance.chromium.connect_over_cdp(f"http://localhost:{CHROME_DEBUG_PORT}")
    browser_global = browser; await asyncio.sleep(1)
    context = browser.contexts[0]

    async def _get_or_new(url: str, context=context):
        url_key = url.split("?")[0].rstrip("/").split("://", 1)[-1]
        is_script = "script.flxpy.com" in url
        for pg in context.pages:
            try:
                if url_key in (pg.url or ""):
                    _install_dialog_autoaccept(pg)
                    if is_script: await _ensure_script_logged_in(pg)
                    return pg
            except Exception: pass
        pg = await context.new_page(); await pg.goto(url, timeout=30000); await asyncio.sleep(2)
        # Dismiss announcement/maintenance popups (e.g., Mystic River maintenance notice)
        try:
            await asyncio.wait_for(
                pg.click("#announcementGlobalPopupAckBtn"),
                timeout=2
            )
        except Exception:
            pass  # Popup not present, continue normally
        _install_dialog_autoaccept(pg)
        if is_script: await _ensure_script_logged_in(pg)
        return pg

    website_pages = {}
    for site_id in SITE_IDS:
        if is_site_enabled(site_id):
            try:
                _ctx = await _ensure_site_context(site_id, context)
                website_pages[site_id] = await _get_or_new(site_cfg(site_id)["url"], _ctx)
            except Exception as _e:
                if site_id not in SITE_CHROME_PROFILES: raise
                logger.error(f"❌ [{site_id}] Could not open its own Chrome ({_e}) — skipping this site; the others keep running.")
    teams_page = await _get_or_new(TEAMS_URL)
    _reset_notify_tab()
    return website_pages, teams_page


async def _open_site_page(context, site_id: str):
    context = await _ensure_site_context(site_id, context)
    url = site_cfg(site_id)["url"]
    url_key = url.split("?")[0].rstrip("/").split("://", 1)[-1]
    for pg in context.pages:
        try:
            if url_key in (pg.url or ""):
                _install_dialog_autoaccept(pg)
                if site_id == "script": await _ensure_script_logged_in(pg)
                return pg
        except Exception: pass
    pg = await context.new_page(); await pg.goto(url, timeout=30000); await asyncio.sleep(2)
    # Dismiss announcement/maintenance popups (e.g., Mystic River maintenance notice)
    try:
        await asyncio.wait_for(
            pg.click("#announcementGlobalPopupAckBtn"),
            timeout=2
        )
    except Exception:
        pass  # Popup not present, continue normally
    _install_dialog_autoaccept(pg)
    if site_id == "script": await _ensure_script_logged_in(pg)
    return pg

def open_or_focus_site(site_id: str):
    """Called by the UI's 'Open Site' button — brings that site's tab to the
    front in the bot's browser window. Opens a fresh tab first if one isn't
    already open (mirrors the lookup _spawn_site_worker_if_needed does),
    rather than failing just because the tab hasn't been created yet."""
    if site_id in CONTROL_SITES:
        with _session_state_lock:
            context = _active_browser_context
        if context is None:
            return False, "Bot is not running — press Start Bot first (Indo368's tab opens in the bot's Chrome)."
        try:
            hub_name = CONTROL_SITES[site_id].get("hub_site")
            if _scrape_hub and hub_name:
                page = run_pw(_scrape_hub._own_page(context, hub_name, "WD"), timeout=40)
            else:
                page = run_pw(_open_site_page(context, site_id), timeout=40)
            run_pw(page.bring_to_front(), timeout=10)
            return True, None
        except Exception as e:
            logger.error(f"⚠️ Failed to open/focus control tab '{site_id}': {e}")
            if _is_browser_closed_error(e):
                request_browser_reconnect(str(e))
                return False, "The bot's Chrome connection was lost — reconnecting automatically. Wait ~15 seconds and press Open Site again."
            return False, str(e)
    if site_id not in SITE_IDS:
        return False, f"Unknown site '{site_id}'"
    with _session_state_lock:
        context = _active_browser_context
        pages = _active_website_pages
    if context is None:
        return False, "Bot is not running — start the bot first"
    try:
        page = pages.get(site_id)
        if page is None or page.is_closed():
            page = run_pw(_open_site_page(context, site_id), timeout=30)
            pages[site_id] = page
        run_pw(page.bring_to_front(), timeout=10)
        return True, None
    except Exception as e:
        logger.error(f"⚠️ Failed to open/focus tab for '{site_id}': {e}")
        if _is_browser_closed_error(e):
            request_browser_reconnect(str(e))
            return False, "The bot's Chrome connection was lost — reconnecting automatically. Wait ~15 seconds and press Open Site again."
        return False, str(e)

def open_or_focus_script(owner_site: str = "nekatwin"):
    """Manual 'Open Script Browser' button handler. Opens (or brings to
    front) the script.flxpy.com tab for a given owner_site on demand,
    instead of waiting for a ticket that needs it to trigger it. Works for
    both the shared-browser sites (e.g. nekatwin, opens a tab in the main
    bot Chrome window) and secondary-Chrome-profile sites (e.g. macantogel,
    launches/connects its own separate Chrome process on its own port)."""
    if owner_site not in _SCRIPT_LOGIN_FILES:
        return False, f"Unknown script owner_site '{owner_site}'"

    # Secondary-Chrome sites (macantogel) don't need the main bot running —
    # they connect to their own independent Chrome process/port. Only the
    # shared-browser sites (nekatwin) need an active bot session/context.
    if owner_site not in SECONDARY_CHROME_PROFILES:
        with _session_state_lock:
            context = _active_browser_context
        if context is None:
            return False, "Bot is not running — start the bot first (this site shares the main browser)."

    try:
        page = run_pw(_get_or_open_script_page(owner_site), timeout=30)
        if page is None:
            return False, f"Failed to open script.flxpy.com for '{owner_site}' — check wd_agent.log for the exact error."
        try:
            run_pw(page.bring_to_front(), timeout=10)
        except Exception:
            pass  # non-fatal — tab/window is open even if bring-to-front fails
        return True, None
    except Exception as e:
        logger.error(f"⚠️ [Manual Open] Failed to open script.flxpy.com for '{owner_site}': {e}")
        return False, str(e)

def reset_login_lock(site_id: str, kind: str = "script") -> bool:
    """Manually clears the one-shot 'don't retry a failed login' guard, so the
    next approve/scrape attempt tries logging in again immediately instead of
    requiring a full process restart. kind='script' clears the
    script.flxpy.com guard for this owner_site; kind='site' clears the
    backoffice login guard (nekatwin/macantogel's own site)."""
    if kind == "script":
        if site_id not in _SCRIPT_LOGIN_FILES:
            return False
        cache_key = f"script_{site_id}"
        page = None
        if site_id in SECONDARY_CHROME_PROFILES:
            with _secondary_lock:
                page = _secondary_pages.get(site_id)
        else:
            with _session_state_lock:
                page = _active_website_pages.get(cache_key)
        if page is not None:
            _script_login_attempted_pages.discard(id(page))
        logger.info(f"🔓 [Script Login/{site_id}] Login lock manually reset — will retry on next approve attempt.")
        return True
    elif kind == "site":
        if site_id not in SITE_LOGIN_CONFIG:
            return False
        with _session_state_lock:
            page = _active_website_pages.get(site_id)
        if page is not None:
            _site_login_attempted_pages.discard(id(page))
            _site_last_login_ok.pop(id(page), None)
        logger.info(f"🔓 [Site Login/{site_id}] Login lock manually reset — will retry on next scrape.")
        return True
    return False

def _spawn_site_worker_if_needed(site_id: str):
    """Called when a site is toggled ON. If the running session doesn't yet
    have a tab/thread for it, opens one and starts scraping live."""
    if not _site_cfg_enabled(site_id):
        return
    with _session_state_lock:
        stop_event = _active_session_stop_event
        context = _active_browser_context
        pages = _active_website_pages
        threads = _active_scraper_threads
    if stop_event is None or stop_event.is_set() or context is None:
        return  # bot not running / mid-restart — next full startup picks it up
    existing = threads.get(site_id)
    if existing is not None and existing.is_alive() and site_id in pages:
        return  # already running
    try:
        page = run_pw(_open_site_page(context, site_id), timeout=30)
    except Exception as e:
        logger.error(f"⚠️ Failed to open tab for newly enabled site '{site_id}': {e}")
        return
    pages[site_id] = page  # mutates the SAME dict object approve/screenshot workers already reference
    t = threading.Thread(target=scraper_worker, args=(site_id, page, stop_event), daemon=True, name=f"Scraper-{site_id}")
    with _session_state_lock:
        _active_scraper_threads[site_id] = t
    t.start()
    _heartbeat(t.name)
    logger.info(f"🟢 Site '{site_id}' enabled live — tab opened, scraper started (no restart).")
    
# ═══════════════ MAIN BOT LOOP ═══════════════
def run_bot():
    global browser_global, _active_website_pages, _active_teams_page, _active_session_stop_event, _active_scraper_threads, _active_browser_context
    consecutive_failures = 0
    if bot_stop_event.is_set(): return
    session_stop_event = threading.Event()

    try:
        while not bot_stop_event.is_set():
            session_stop_event = threading.Event()
            try:
                _purge_playwright_loop()
                website_pages, teams_page = run_pw(_setup_browser(), timeout=120)
                consecutive_failures = 0

                if not website_pages:
                    logger.error("⚠️ No sites enabled — nothing to scrape. Enable at least one site in Config.")

                scraper_threads = {}
                workers = []
                for site_id, page in website_pages.items():
                    t = threading.Thread(target=scraper_worker, args=(site_id, page, session_stop_event), daemon=True, name=f"Scraper-{site_id}")
                    workers.append(t); scraper_threads[site_id] = t
                workers += [
                    threading.Thread(target=teams_send_worker, args=(teams_page, session_stop_event), daemon=True, name="TeamsSend"),
                    threading.Thread(target=screenshot_worker, args=(website_pages, teams_page, session_stop_event), daemon=True, name="Screenshot"),
                    threading.Thread(target=approve_worker, args=(website_pages, session_stop_event), daemon=True, name="Approve"),
                    threading.Thread(target=reply_worker, args=(teams_page, session_stop_event), daemon=True, name="Reply"),
                ]

                with _session_state_lock:
                    _active_website_pages = website_pages
                    _active_teams_page = teams_page
                    _active_session_stop_event = session_stop_event
                    _active_scraper_threads = scraper_threads
                    _active_browser_context = browser_global.contexts[0] if browser_global else None

                for w in workers:
                    w.start(); _heartbeat(w.name)
                if _scrape_hub is not None:
                    try:
                        _scrape_hub.start_workers(session_stop_event)
                    except Exception as _he:
                        logger.warning(f"[Hub] could not start shared feed workers: {_he}")
                logger.info(f"🚀 {len(workers)} workers running across {len(website_pages)} site(s): {list(website_pages.keys())}")

                while not session_stop_event.is_set() and not bot_stop_event.is_set():
                    time.sleep(3)
                    if bot_stop_event.is_set(): break
                    now = time.monotonic()
                    dead_workers = [w for w in workers if not w.is_alive()]
                    timed_out = [name for name, ts in _worker_heartbeats.items() if now - ts > _WORKER_TIMEOUT_SECS]
                    if dead_workers or timed_out:
                        names = [w.name for w in dead_workers] + timed_out
                        raise Exception(f"Worker(s) dead/hung: {names} — restarting session.")
            except (asyncio.CancelledError, concurrent.futures.CancelledError):
                logger.info("🛑 Bot task cancelled — exiting gracefully.")
                break
            except Exception as e:
                if bot_stop_event.is_set(): break
                consecutive_failures += 1
                browser_global = None
                logger.error(f"💥 Critical error: {e}", exc_info=True)
                session_stop_event.set()
                with _session_state_lock:
                    _active_website_pages = {}; _active_teams_page = None
                    _active_session_stop_event = None; _active_scraper_threads = {}; _active_browser_context = None
                _purge_playwright_loop()
                _worker_heartbeats.clear()
                time.sleep(0.5)
                if consecutive_failures >= 5:
                    logger.error(f"🛑 {consecutive_failures} consecutive failures — cooling down 5 min.")
                    for _ in range(300):
                        if bot_stop_event.wait(1): break
                    consecutive_failures = 0
                    continue
                logger.info(f"🔁 Reconnecting without killing Chrome (attempt {consecutive_failures}/5)...")
                if bot_stop_event.wait(1.5): break
    finally:
        session_stop_event.set()
        with _session_state_lock:
            _active_website_pages = {}; _active_teams_page = None
            _active_session_stop_event = None; _active_scraper_threads = {}; _active_browser_context = None
        _purge_playwright_loop()
        _worker_heartbeats.clear()
        browser_global = None
        logger.info("✅ Bot fully stopped. Browser still running — ready to reconnect on next Start.")

def start_bot_background(server_ref=None):
    global server_instance
    server_instance = server_ref
    _ensure_playwright_loop_running()
    logger.info("🚀 Starting WD Bot in background...")
    init_agent_state()
    _ensure_agent_supervisors()
    if _any_active_site():
        start_bot()
        logger.info("✅ WD Bot & Checker started successfully")
    else:
        logger.info("⏸️ WD Bot ready — every site is paused until Start is pressed.")

# ─────────────────────────────────────────────────────────────
# MYSTIC: scraper (#newwd table — React table, Swal popup approve flow)
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_mystic(website_page, site_id: str = "mystic") -> list:
    try:
        current_url = (website_page.url or "").lower()
        if "login" in current_url or "signin" in current_url:
            logger.error(f"🔒 [Scraper/{site_id}] Not logged in ({current_url}). Log in manually.")
            return []
    except Exception:
        pass

    # Rate-limit popup check ("Too Many Attempts")
    try:
        rate_limited = await asyncio.wait_for(
            website_page.evaluate(
                """() => {
                    const popup = document.querySelector('.swal2-popup.swal2-icon-error');
                    if (!popup) return false;
                    const text = (popup.innerText || '').toLowerCase();
                    return text.includes('too many attempt');
                }"""
            ), timeout=3
        )
    except Exception:
        rate_limited = False

    if rate_limited:
        logger.warning(f"[Scraper/{site_id}] ⚠️ Too Many Attempts detected — refreshing tab...")
        try:
            await asyncio.wait_for(website_page.click(".swal2-popup.swal2-icon-error button.swal2-confirm"), timeout=3)
        except Exception:
            pass
        try:
            await website_page.reload(timeout=15000)  # OPTIMIZED: 15s instead of 20s
            await asyncio.sleep(1.5)  # OPTIMIZED: 1.5s instead of 2s
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"[Scraper/{site_id}] Reload after rate-limit failed: {e}")
        return []

    # OPTIMIZED: Try primary button first, fall back to others only if needed
    # This saves 2-3 seconds by avoiding sequential selector attempts
    refreshed = False
    primary_selectors = ["#newwdSearch", "a.btn-refresh"]
    for selector in primary_selectors:
        try:
            btn = await website_page.query_selector(selector)
            if btn and await asyncio.wait_for(btn.is_visible(), timeout=1):
                await asyncio.wait_for(btn.click(), timeout=3)
                refreshed = True
                break
        except Exception:
            continue
    
    if not refreshed:
        # Try fallback selectors only if primary ones failed
        for selector in ["button[onclick*='search']", ".reload-table"]:
            try:
                btn = await website_page.query_selector(selector)
                if btn and await asyncio.wait_for(btn.is_visible(), timeout=1):
                    await asyncio.wait_for(btn.click(), timeout=3)
                    refreshed = True
                    break
            except Exception:
                continue
    
    if not refreshed:
        logger.warning(f"[Scraper/{site_id}] Search button not found — reloading tab...")
        try:
            await website_page.reload(timeout=15000)
            await asyncio.sleep(2)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    # OPTIMIZED: Reduced from 10s to 3s max wait (exits immediately when rows found)
    # Saves ~7 seconds per scrape when table loads quickly
    for _ in range(6):  # 6 × 0.5 = 3 seconds max
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(
                website_page.evaluate("(id) => document.querySelectorAll('#' + id + ' tbody tr').length > 0", _mystic_table()["table_id"]), timeout=2
            )
            if has_rows: break
        except Exception:
            pass

    # OPTIMIZED: Reduced timeout from 15s to 8s (table extraction is usually fast)
    # Saves ~7 seconds in timeout scenarios while still giving enough time
    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""(t) => {
                const rows = document.querySelectorAll('#' + t.table_id + ' tbody tr');
                const results = [];
                for (const row of rows) {
                    try {
                        const usernameEl = row.querySelector('[id^="username"]');
                        const bankEl      = row.querySelector('td:nth-child(' + t.bank + ')');
                        const notesEl     = row.querySelector('td:nth-child(' + t.notes + ')');
                        const statusEl    = row.querySelector('td:nth-child(' + t.status + ') span');
                        const ticketEl    = row.querySelector('td:nth-child(' + t.ticket + ') span:first-child');
                        const websiteEl   = row.querySelector('td:nth-child(' + t.website + ') span:first-child');
                        const amountEl    = row.querySelector('[id^="amount"]') ||
                                            row.querySelector('td:nth-child(' + t.amount + ') span');
                        if (!usernameEl || !ticketEl || !websiteEl) continue;
                        const rawAmount = amountEl ? amountEl.innerText.trim() : '';
                        const rowFullText = row.textContent.toLowerCase();
                        results.push({
                            ticket_id:    ticketEl.innerText.trim(),
                            website_name: websiteEl.innerText.trim().toLowerCase(),
                            amount_text:  rawAmount,
                            username:     usernameEl.innerText.trim().split('\\n').pop().trim(),
                            username_id:  usernameEl.id || '',
                            is_new:       usernameEl.innerHTML.includes('new-depo-icon'),
                            is_optional:  (bankEl ? bankEl.textContent.toLowerCase().includes('optional bank') : false) || rowFullText.includes('optional bank'),
                            bank_str:     bankEl ? bankEl.textContent.trim() : '',
                            status_text:  statusEl ? statusEl.textContent.trim() : '',
                            notes_text:   (notesEl ? notesEl.textContent.trim() : '') || (rowFullText.includes('do manual') ? '[DO MANUAL PROCCESS]' : ''),
                        });
                    } catch(e) {}
                }
                return results;
            }""", _mystic_table()), timeout=8
        )
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)

    # Per-website config is currently disabled: every website in the table is processed.
    if site_id in WEBSITE_CFG_SITES:
        allowed_sites = {str(x).lower().strip() for x in (cfg.get("allowed_websites") or []) if str(x).strip()}
        before = len(rows_data)
        rows_data = [r for r in rows_data if str(r.get("website_name", "")).lower().strip() in allowed_sites]
        if not allowed_sites and before:
            _now = time.time()
            if _now - getattr(_scrape_tickets_inner_mystic, "_warned_at", 0) > 60:
                _scrape_tickets_inner_mystic._warned_at = _now
                logger.warning(f"[Scraper/{site_id}] 🎯 No websites selected — ignoring {before} pending row(s).")
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            website_name = row["website_name"]; amount_text = row["amount_text"]
            amount = parse_amount(amount_text)
            wcfg = effective_cfg(site_id, website_name)      # this website's own config (or the site-wide one)
            note_ticket_website(ticket_id, website_name)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                continue
            username = row["username"]
            if username in pending_usernames_copy:
                continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = row["is_new"]; is_optional = row["is_optional"]
            notes_text = row["notes_text"]
            is_manual_note = _note_has(notes_text, wcfg.get("manual_note_keywords", DEFAULT_MANUAL_NOTE_KEYWORDS))
            is_hold_note = _note_has(notes_text, wcfg.get("hold_note_keywords", []))
            is_obscure_note = _note_has(notes_text, wcfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS))
            # HOLD USERS: this username is on the list -> behaves exactly like a Hold note (reason = editable text)
            user_reason = _user_hold_reason(site_id, username)
            if user_reason is not None:
                is_hold_note = True
            # ASK NOTES: only when it is NOT a hold ticket (HOLD always wins). Asks Teams, then approves normally.
            is_ask_note = (site_id in ASK_NOTE_SITES and not (is_hold_note or is_obscure_note)
                           and _note_has(notes_text, wcfg.get("ask_note_keywords", [])))
            big_threshold = int(wcfg.get("big_amount", 1000000) or 1000000)
            is_big = amount >= big_threshold and (
                (is_new and wcfg.get("big_for_new", True))
                or (is_optional and wcfg.get("big_for_optional", True))
                or (is_manual_note and wcfg.get("big_for_manual", True))
            )
            bank_str_check = row.get("bank_str", "")

            bank_name_check = extract_bank_name(bank_str_check)
            bank_cfg = wcfg.get("bank_method_map", {}).get(bank_name_check)
            is_config_manual = False
            # ✅ Check for bank method override (used for hold note tickets)
            if ticket_id in _bank_method_override:
                override_method = _bank_method_override[ticket_id].lower()
                if override_method == "manual":
                    is_config_manual = True
            elif bank_cfg:
                method_val = bank_cfg.get("method", "") if isinstance(bank_cfg, dict) else str(bank_cfg)
                if method_val.lower() == "manual":
                    is_config_manual = True
            always_send_list = [str(b).lower().strip() for b in wcfg.get("always_send_banks", [])]
            is_always_send = bank_name_check.lower() in always_send_list

            if is_config_manual and not (is_new or is_optional or is_manual_note or is_big or is_hold_note or is_obscure_note or is_ask_note) and not is_always_send:
                if not wcfg.get("auto_approve_enabled", False):
                    continue
                aa_min = wcfg.get("auto_approve_min_amount", 0)
                aa_max = wcfg.get("auto_approve_max_amount", 1000000)
                if not (aa_min <= amount <= aa_max):
                    continue

            if not (is_new or is_optional or is_big or is_manual_note or is_config_manual or is_always_send or is_hold_note or is_obscure_note or is_ask_note):
                continue

            bank_str = row["bank_str"]
            bank_holder_name = extract_bank_holder_name(bank_str)
            account_number = extract_account_number(bank_str, bank_name_check)
            ticket_uuid = row["username_id"].replace("username", "")

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")   # renamed from legacy "NEW" for multi-site SS gate
            if is_optional: tags.append("OPTIONAL BANK")
            if is_big: tags.append("BIG AMOUNT")
            if is_manual_note: tags.append("MANUAL PROCESS")
            if is_hold_note: tags.append("NOTE HOLD")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if is_ask_note: tags.append("ASK NOTE")    # Teams question only: no screenshot check, normal MPAY after "can"
            if is_always_send and "ALWAYS SEND" not in tags:
                tags.append("ALWAYS SEND")

            is_pure_manual = (
                is_config_manual and not (is_new or is_optional or is_manual_note or is_big or is_hold_note or is_obscure_note or is_ask_note)
                and not is_always_send
            )
            display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags if t not in ("MANUAL PROCESS", "ALWAYS SEND", "ASK NOTE")]

            clean_amount = amount_text.strip()
            if clean_amount.endswith(".00"): clean_amount = clean_amount[:-3]
            elif clean_amount.endswith(",00"): clean_amount = clean_amount[:-3]

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == website_name), None)
            if not gc_name and not is_pure_manual and not is_hold_note and not is_obscure_note:
                continue

            is_shared = sum(1 for v in cfg.get("teams_gc_map", {}).values() if v == gc_name) > 1
            site_suffix = f" {website_name}" if is_shared else ""
            if is_obscure_note or is_hold_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, website_name if is_shared else "",
                                                notes=notes_text, reason=user_reason or "")
            elif is_ask_note:
                message = _ask_note_message(ticket_id, username, website_name if is_shared else "", notes_text)
                if display_tags:      # keep NEW / OPT / BIG-A info when the ticket also has those tags
                    message += f" ( {' | '.join(_short_tags(display_tags))} )"
            else:
                message = (
                    f"{username} can Withdraw ? {clean_amount}{site_suffix}" if is_big
                    else f"{username} can Withdraw ?{site_suffix}"
                )
                message = _with_ticket_tag(message, raw_ticket_id)
                if display_tags:
                    message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # OBSCURE and HOLD notes: send to Teams but force MANUAL BOT (never MPay)
            if is_obscure_note or is_hold_note:
                _remark_override[ticket_id] = HOLD_NOTE_REMARK
                _bank_method_override[ticket_id] = "manual"

            results.append({
                "ticket_id": ticket_id, "ticket_uuid": ticket_uuid, "message": message,
                "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_str,
                "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name,
                "account_number": account_number, "website_name": website_name, "site": site_id,
                "action": "send" if (is_obscure_note or is_hold_note) else ("auto_approve" if is_pure_manual else "send"),
                "obscure_note": is_obscure_note,
                "is_hold_note": is_hold_note,
                "hold_mode": str(wcfg.get("hold_note_mode", "manual")).lower(),
            })
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    
    return results

# ─────────────────────────────────────────────────────────────
# MYSTIC: approve flow (remark fill + withdrawAction(1..) + Swal popups)
# ─────────────────────────────────────────────────────────────
async def _mystic_get_row_status_text(website_page, ticket_uuid: str) -> str:
    try:
        status = await asyncio.wait_for(
            website_page.evaluate(
                """(a) => {
                    const marker = document.getElementById('ticketid' + a.uuid);
                    if (!marker) return '';
                    const row = marker.closest('tr');
                    if (!row) return '';
                    const statusCell = row.querySelector('td:nth-child(' + a.st + ')');
                    return statusCell ? statusCell.innerText.trim() : '';
                }""", {"uuid": ticket_uuid, "st": _mystic_table()["status"]}
            ), timeout=8
        )
        return (status or "").strip()
    except Exception as e:
        logger.warning(f"  ⚠️ [WEB CLICK/mystic] Failed to read row status for {ticket_uuid}: {e}")
        return ""

# ═══════════════ BANK SOURCE (DEVICE PAYOUT ACCOUNT) ═══════════════
_SOURCE_SLOT_BANKS = ("BCA", "BNI", "BRI", "MDR", "DNM")
_SOURCE_BANK_ALIASES = {
    "bca": "BCA", "bca digital": "BCA", "bca digi": "BCA", "bcadigi": "BCA", "bca digital (digi)": "BCA",
    "bni": "BNI", "bri": "BRI",
    "mandiri": "MDR", "mdr": "MDR",
    "danamon": "DNM", "dnm": "DNM",
}
_source_slot_rr = {}
_source_slot_rr_lock = threading.Lock()

# When the Bank Source (payout account) can't be found / isn't configured / can't be
# selected on the website row, DON'T block the ticket: fill the remark (MANUAL BOT)
# and approve anyway. No device hint is written, so Mpobot will not auto-pay it —
# it is left for manual payout. Set to False to restore the old strict behaviour.
SOURCE_MISSING_FALLBACK_APPROVE = True


def _phone_ips_path() -> str:
    """Same file Mpobot uses for device/bank config (config/ in dev, APPDATA when frozen)."""
    return get_shared_config_path("phone_ips.json")


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _load_device_source_slots() -> list:
    """All enabled device/bank slots that have a payout source configured."""
    try:
        with open(_phone_ips_path(), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Could not read {_phone_ips_path()}: {e}")
        return []
    if not isinstance(data, dict):
        return []
    slots = []
    for i in range(1, 7):
        dname = f"Device{i}"
        ip = str(data.get(f"{dname}_IP") or "").strip()
        if not ip:
            continue
        for bank in _SOURCE_SLOT_BANKS:
            if not _as_bool(data.get(f"{dname}_{bank}_Enabled")):
                continue
            slots.append({
                "device": dname,
                "bank": bank,
                "ip": ip,
                "source": str(data.get(f"{dname}_{bank}_Source") or "").strip(),
                "ewallet": _as_bool(data.get(f"{dname}_{bank}_Ewallet")),
                "interbank": _as_bool(data.get(f"{dname}_{bank}_Interbank")),
            })
    return slots


def _source_bank_code(label: str) -> str:
    s = re.sub(r"\[[^\]]*\]", " ", str(label or "")).strip().lower()
    for alias in sorted(_SOURCE_BANK_ALIASES, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", s):
            return _SOURCE_BANK_ALIASES[alias]
    return ""


def _source_holder(label: str) -> str:
    s = re.sub(r"\[[^\]]*\]", " ", str(label or ""))
    parens = re.findall(r"\(([^()]*)\)", s)
    if parens:
        return parens[-1].strip()
    parts = [p.strip() for p in re.split(r"\s+-\s+", s) if p.strip()]
    if len(parts) >= 2:
        return parts[-1]
    return ""


def _norm_source_text(text: str) -> str:
    s = re.sub(r"\[[^\]]*\]", " ", str(text or "")).lower()
    s = re.sub(r"[^a-z0-9*]+", " ", s)
    return " ".join(s.split())


def _source_holder_matches(want_tokens: list, option_text: str) -> bool:
    if not want_tokens:
        return True
    opt_holder = _source_holder(option_text)
    if not opt_holder:
        return True  # nothing to contradict the account match
    oh = _norm_source_text(opt_holder)
    if "*" in opt_holder:
        words = [re.sub(r"[^a-z]", "", w) for w in opt_holder.lower().split()]
        words = [w for w in words if w]
        for t in want_tokens:
            if not any(w[:2] == t[:2] or w.startswith(t[:3]) or t.startswith(w[:3]) for w in words if len(w) >= 2):
                return False
        return True
    return all(t in oh for t in want_tokens)


def _match_source_option(desired: str, options: list) -> list:
    """Indices of options that match the configured source (account + holder + bank)."""
    desired = str(desired or "").strip()
    if not desired:
        return []
    want_digits = re.findall(r"\d{5,}", desired)
    want_account = max(want_digits, key=len) if want_digits else ""
    want_holder = _source_holder(desired)
    want_tokens = [t for t in _norm_source_text(want_holder).replace("*", " ").split() if len(t) >= 3]
    want_bank = _source_bank_code(desired)
    matches = []
    for opt in options or []:
        text = " ".join(
            str(part or "").strip()
            for part in (
                opt.get("title"),
                opt.get("text"),
                opt.get("account"),
                opt.get("payment"),
                opt.get("name"),
            )
            if str(part or "").strip()
        )
        if not text:
            continue
        if want_account:
            opt_digits = re.findall(r"\d{5,}", text)
            opt_account = normalize_id_phone(str(opt.get("account") or ""))
            if not opt_digits and not opt_account:
                continue
            norm_want = normalize_id_phone(want_account)
            if want_account not in opt_digits and not any(
                normalize_id_phone(d) == norm_want for d in opt_digits
            ) and opt_account != norm_want:
                continue
        if want_bank:
            opt_bank = _source_bank_code(text)
            if opt_bank and opt_bank != want_bank:
                continue
        if not _source_holder_matches(want_tokens, text):
            continue
        matches.append(int(opt.get("index")))
    return matches


def _mystic_payout_flow(bank_name: str) -> str:
    """Mirror Mpobot's is_ewallet/is_interbank/own routing for this bank."""
    bl = (bank_name or "").lower()
    if "danamon" in bl or "dnm" in bl:
        return "own"
    if any(w in bl for w in _EWALLET_BANKS_FOR_PHONE_NORMALIZE):
        return "ewallet"
    if any(w in bl for w in ("bca", "bni", "bri", "mandiri", "mdr")):
        return "own"
    return "interbank"


def _mystic_slot_bank(bank_name: str) -> str:
    bl = (bank_name or "").lower()
    if "bca" in bl: return "BCA"
    if "bni" in bl: return "BNI"
    if "bri" in bl: return "BRI"
    if "mandiri" in bl or "mdr" in bl: return "MDR"
    if "danamon" in bl or "dnm" in bl: return "DNM"
    return ""


def _source_candidates(bank_name: str):
    flow = _mystic_payout_flow(bank_name)
    slots = _load_device_source_slots()
    if flow == "own":
        target = _mystic_slot_bank(bank_name)
        return flow, [s for s in slots if s["bank"] == target and s["source"]]
    if flow == "ewallet":
        return flow, [s for s in slots if s["ewallet"] and s["source"]]
    return flow, [s for s in slots if s["interbank"] and s["source"]]


def _mystic_remark_for_bank(cfg: dict, bank_name: str, ticket_id: str = ""):
    bank_cfg = (cfg or {}).get("bank_method_map", {}).get(bank_name)
    if not bank_cfg:
        return "", ""
    if isinstance(bank_cfg, dict):
        method = str(bank_cfg.get("method", "") or "")
        remark = str(bank_cfg.get("remark", method.upper()) or "")
    else:
        method = str(bank_cfg)
        remark = method.upper()
        if method.lower() == "manual":
            remark = "MANUAL BOT"
    if ticket_id:
        remark = _resolve_hold_remark(ticket_id, _remark_override.get(ticket_id, remark))
    return method, remark


def _mystic_source_precheck(ticket_id: str, bank_str: str, cfg: dict = None, bank_name: str = None):
    """True when the ticket needs a payout source and at least one is configured."""
    site_id, _ = _split_ticket(ticket_id)
    if site_id not in ("mystic", "persikwin"):
        return True, ""
    cfg = cfg or ticket_cfg(ticket_id)
    bank_name = (bank_name or _extract_bank_name_for_site(site_id, bank_str)).lower()
    _, remark = _mystic_remark_for_bank(cfg, bank_name, ticket_id)
    if str(remark).strip().upper() != "MANUAL BOT":
        return True, ""
    flow, cands = _source_candidates(bank_name)
    if not cands:
        if SOURCE_MISSING_FALLBACK_APPROVE:
            return True, ""   # approve anyway with the MANUAL BOT remark
        return False, f"no device slot has a Payout Source configured for {bank_name} ({flow})"
    return True, ""


_MYSTIC_FIND_SOURCE_SELECT_JS = """
(uuid) => {
    const marker = document.getElementById('ticketid' + uuid);
    const row = marker ? marker.closest('tr') : null;
    let sel = document.getElementById('bankSelect' + uuid);
    if (!sel && row) {
        sel = row.querySelector('select.bank-account-selector')
           || row.querySelector('select[id^="bankSelect"]');
    }
    return sel || null;
}
"""


def _mystic_source_search_selector(ticket_uuid: str) -> str:
    return f'input.select2-search__field[aria-controls*="bankSelect{ticket_uuid}"]'


async def _mystic_ensure_source_options_loaded(website_page, ticket_uuid: str, timeout: float = 12.0) -> bool:
    """The site lazy-loads the payout account list when the row select is focused."""
    started = time.time()
    deadline = started + timeout
    last_state = None
    while time.time() < deadline:
        try:
            state = await asyncio.wait_for(
                website_page.evaluate(
                    """(args) => {
                        const marker = document.getElementById('ticketid' + args.uuid);
                        const row = marker ? marker.closest('tr') : null;
                        let sel = document.getElementById('bankSelect' + args.uuid);
                        if (!sel && row) {
                            sel = row.querySelector('select.bank-account-selector')
                                || row.querySelector('select[id^="bankSelect"]');
                        }
                        if (!sel) return null;
                        const count = sel.options.length;
                        const realCount = [...sel.options].filter(o => {
                            const a = (o.getAttribute('data-account') || '').trim();
                            return !!a;
                        }).length;
                        const firstText = count && sel.options[0] ? (sel.options[0].textContent || '') : '';
                        const loading = /loading/i.test(firstText);
                        if (count <= 1 || loading || realCount === 0) {
                            try { sel.focus(); } catch (e) {}
                            try { sel.dispatchEvent(new FocusEvent('focusin', { bubbles: true })); } catch (e) {}
                            try {
                                if (typeof loadAccountOptions === 'function' && window.jQuery) {
                                    loadAccountOptions(
                                        window.jQuery(sel),
                                        (sel.dataset && sel.dataset.uuid) || args.uuid,
                                        sel.dataset ? sel.dataset.branch : '',
                                        sel.dataset ? sel.dataset.currency : ''
                                    );
                                }
                            } catch (e) {}
                        }
                        return {
                            count: count,
                            realCount: realCount,
                            disabled: !!sel.disabled,
                            loading: loading,
                            value: sel.value,
                            branch: sel.dataset ? sel.dataset.branch : '',
                            currency: sel.dataset ? sel.dataset.currency : '',
                            first: firstText.slice(0, 100)
                        };
                    }""",
                    {"uuid": ticket_uuid},
                ),
                timeout=8,
            )
        except Exception as e:
            last_state = f"read error: {e}"
        else:
            last_state = state
            if (
                state
                and state.get("realCount", 0) > 0
                and not state.get("disabled")
                and not state.get("loading")
            ):
                return True
            if state is None and time.time() - started > 4:
                break
        await asyncio.sleep(0.15)
    logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: account options never loaded (state={last_state}).")
    return False


async def _mystic_source_dropdown_open(website_page, ticket_uuid: str) -> bool:
    """Open the row's Bank Source select2. The site needs a double-click to show its search box."""
    search_sel = _mystic_source_search_selector(ticket_uuid)
    try:
        existing = await website_page.query_selector(search_sel)
        if existing and await existing.is_visible():
            return True
    except Exception:
        pass

    pos = None
    try:
        pos = await asyncio.wait_for(
            website_page.evaluate(
                """(uuid) => {
                    const marker = document.getElementById('ticketid' + uuid);
                    const row = marker ? marker.closest('tr') : null;
                    let sel = document.getElementById('bankSelect' + uuid);
                    if (!sel && row) {
                        sel = row.querySelector('select.bank-account-selector')
                            || row.querySelector('select[id^="bankSelect"]');
                    }
                    if (!sel) return null;
                    const holder = sel.nextElementSibling;
                    const box = (holder && holder.querySelector)
                        ? (holder.querySelector('.select2-selection') || holder) : sel;
                    try { (box || sel).scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                    const r = (box || sel).getBoundingClientRect();
                    return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
                }""",
                ticket_uuid,
            ),
            timeout=8,
        )
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Could not locate the Bank Source select: {e}")

    if pos and pos.get("w") and pos.get("h"):
        try:
            await website_page.mouse.dblclick(pos["x"], pos["y"])
            await website_page.wait_for_selector(search_sel, state="visible", timeout=2500)
            return True
        except Exception:
            pass

    try:
        opened = await asyncio.wait_for(
            website_page.evaluate(
                """(uuid) => {
                    const marker = document.getElementById('ticketid' + uuid);
                    const row = marker ? marker.closest('tr') : null;
                    let sel = document.getElementById('bankSelect' + uuid);
                    if (!sel && row) {
                        sel = row.querySelector('select.bank-account-selector')
                            || row.querySelector('select[id^="bankSelect"]');
                    }
                    if (!sel || !window.jQuery) return false;
                    try {
                        const $sel = window.jQuery(sel);
                        if ($sel.data('select2')) {
                            $sel.select2('open');
                            return true;
                        }
                    } catch (e) {}
                    return false;
                }""",
                ticket_uuid,
            ),
            timeout=8,
        )
        if opened:
            await website_page.wait_for_selector(search_sel, state="visible", timeout=2500)
            return True
    except Exception:
        pass
    return False


async def _mystic_read_source_options(website_page, ticket_uuid: str):
    try:
        return await asyncio.wait_for(
            website_page.evaluate(
                """(uuid) => {
                    const marker = document.getElementById('ticketid' + uuid);
                    const row = marker ? marker.closest('tr') : null;
                    let sel = document.getElementById('bankSelect' + uuid);
                    if (!sel && row) {
                        sel = row.querySelector('select.bank-account-selector')
                            || row.querySelector('select[id^="bankSelect"]');
                    }
                    if (!sel) return null;
                    return [...sel.options].map((o, idx) => ({
                        index: idx,
                        value: o.value,
                        text: (o.textContent || '').trim(),
                        title: (o.title || '').trim(),
                        payment: (o.dataset && o.dataset.payment) || (o.getAttribute('data-payment') || ''),
                        account: (o.dataset && o.dataset.account) || (o.getAttribute('data-account') || ''),
                        name: (o.dataset && o.dataset.name) || (o.getAttribute('data-name') || ''),
                        selected: o.selected
                    }));
                }""", ticket_uuid
            ), timeout=10
        )
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Failed to read bank source options: {e}")
        return None


async def _mystic_verify_source_selected(website_page, ticket_uuid: str, option: dict) -> bool:
    try:
        state = await asyncio.wait_for(
            website_page.evaluate(
                """(uuid) => {
                    const marker = document.getElementById('ticketid' + uuid);
                    const row = marker ? marker.closest('tr') : null;
                    let sel = document.getElementById('bankSelect' + uuid);
                    if (!sel && row) {
                        sel = row.querySelector('select.bank-account-selector')
                            || row.querySelector('select[id^="bankSelect"]');
                    }
                    if (!sel) return null;
                    const o = sel.options[sel.selectedIndex] || {};
                    let rendered = '';
                    const holder = sel.nextElementSibling;
                    const r = holder && holder.querySelector
                        ? holder.querySelector('.select2-selection__rendered') : null;
                    if (r) rendered = (r.getAttribute('title') || r.textContent || '').trim();
                    const fa = document.getElementById('fromaccountNumber' + uuid);
                    const fp = document.getElementById('frompaymentname' + uuid);
                    const fu = document.getElementById('frompaymentuuid' + uuid);
                    const fn = document.getElementById('fromaccountName' + uuid);
                    return {
                        index: sel.selectedIndex,
                        value: sel.value,
                        text: (o.textContent || '').trim(),
                        title: (o.title || '').trim(),
                        data_account: (o.dataset && o.dataset.account) || (o.getAttribute('data-account') || ''),
                        data_payment: (o.dataset && o.dataset.payment) || (o.getAttribute('data-payment') || ''),
                        data_name: (o.dataset && o.dataset.name) || (o.getAttribute('data-name') || ''),
                        from_present: !!fa,
                        from_account: fa ? (fa.textContent || '').trim() : '',
                        from_payment: fp ? (fp.textContent || '').trim() : '',
                        from_uuid: fu ? (fu.textContent || '').trim() : '',
                        from_name: fn ? (fn.textContent || '').trim() : '',
                        rendered: rendered
                    };
                }""", ticket_uuid
            ), timeout=6
        )
    except Exception:
        return False
    if not isinstance(state, dict):
        return False
    want_value = str(option.get("value") or "").strip()
    want_acct = normalize_id_phone(option.get("account") or "")
    if not want_acct:
        digits = re.findall(r"\d{5,}", option.get("title") or option.get("text") or "")
        want_acct = normalize_id_phone(max(digits, key=len)) if digits else ""
    got_value = str(state.get("value") or "").strip()
    got_uuid = str(state.get("from_uuid") or "").strip()
    got_acct = normalize_id_phone(state.get("data_account") or "")
    got_from_acct = normalize_id_phone(state.get("from_account") or "")
    value_ok = bool(want_value and want_value in (got_value, got_uuid))
    acct_ok = bool(want_acct and want_acct == (got_acct or got_from_acct))
    if not (value_ok or acct_ok):
        want = _norm_source_text(option.get("title") or option.get("text") or "")
        got = _norm_source_text(state.get("title") or state.get("text") or state.get("rendered") or "")
        if want and got:
            return want == got or want in got or got in want
        return state.get("index") == option.get("index")
    if want_acct and got_acct and want_acct != got_acct:
        return False
    if state.get("from_present") and want_acct:
        return got_from_acct == want_acct
    return True


async def _mystic_ui_pick_source(website_page, ticket_uuid: str, option: dict) -> bool:
    """Open Bank Source, type the account number in its search box, then press Enter."""
    label = option.get("title") or option.get("text") or ""
    account = str(option.get("account") or "").strip()
    if not account:
        digits = re.findall(r"\d{5,}", label)
        account = max(digits, key=len) if digits else ""
    if not account:
        logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: no account number to search for.")
        return False
    if not await _mystic_ensure_source_options_loaded(website_page, ticket_uuid):
        return False
    if not await _mystic_source_dropdown_open(website_page, ticket_uuid):
        logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: could not open the Bank Source dropdown.")
        return False
    search_sel = _mystic_source_search_selector(ticket_uuid)
    search = await website_page.query_selector(search_sel)
    if not search:
        return False
    try:
        await search.fill(account)
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: could not type in the source search box: {e}")
        try:
            await website_page.evaluate(
                """(args) => {
                    const sf = [...document.querySelectorAll('.select2-search__field')]
                        .find(i => (i.getAttribute('aria-controls') || '').includes('bankSelect' + args.uuid));
                    if (!sf) return false;
                    sf.value = args.text;
                    sf.dispatchEvent(new Event('input', { bubbles: true }));
                    return true;
                }""",
                {"uuid": ticket_uuid, "text": account},
            )
        except Exception:
            return False
    await asyncio.sleep(0.1)

    hits = []
    for _ in range(20):
        try:
            rows = await asyncio.wait_for(
                website_page.evaluate(
                    """(uuid) => {
                        const sf = [...document.querySelectorAll('.select2-search__field')]
                            .find(i => (i.getAttribute('aria-controls') || '').includes('bankSelect' + uuid));
                        const list = sf ? document.getElementById(sf.getAttribute('aria-controls')) : null;
                        if (!list) return [];
                        return [...list.querySelectorAll('.select2-results__option')].map((o, i) => ({
                            index: i,
                            text: (o.textContent || '').trim(),
                            title: (o.getAttribute('title') || '').trim(),
                            selected: o.getAttribute('aria-selected')
                        }));
                    }""",
                    ticket_uuid,
                ),
                timeout=5,
            )
        except Exception:
            rows = []
        hits = [
            r for r in rows
            if account in str(r.get("title") or r.get("text") or "")
        ]
        # Enter picks the HIGHLIGHTED row, so wait until the list is filtered down
        # to the single matching row (instead of a blind fixed sleep) before pressing it.
        if hits and len(rows) <= 1:
            break
        await asyncio.sleep(0.1)
    if len(hits) != 1:
        logger.warning(
            f"  ⚠️ [SOURCE] {ticket_uuid}: search '{account}' produced {len(hits)} usable "
            f"result(s); not selecting."
        )
        return False

    try:
        await search.press("Enter")
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: Enter on the source search failed: {e}")
    # Verify as soon as the selection lands (poll) instead of a blind 0.5s sleep.
    for _ in range(6):
        if await _mystic_verify_source_selected(website_page, ticket_uuid, option):
            return True
        await asyncio.sleep(0.1)

    try:
        clicked = await website_page.evaluate(
            """(args) => {
                const sf = [...document.querySelectorAll('.select2-search__field')]
                    .find(i => (i.getAttribute('aria-controls') || '').includes('bankSelect' + args.uuid));
                const list = sf ? document.getElementById(sf.getAttribute('aria-controls')) : null;
                if (!list) return false;
                const hits = [...list.querySelectorAll('.select2-results__option')].filter(o => {
                    const t = (o.getAttribute('title') || o.textContent || '').trim();
                    return args.text && t.includes(args.text);
                });
                if (hits.length !== 1) return false;
                const li = hits[0];
                for (const ev of ['mouseenter', 'mouseover', 'mousedown', 'mouseup', 'click']) {
                    li.dispatchEvent(new MouseEvent(ev, { bubbles: true, cancelable: true, view: window }));
                }
                return true;
            }""",
            {"uuid": ticket_uuid, "text": account},
        )
        if clicked:
            for _ in range(5):
                if await _mystic_verify_source_selected(website_page, ticket_uuid, option):
                    return True
                await asyncio.sleep(0.1)
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] {ticket_uuid}: result click fallback failed: {e}")
    return await _mystic_verify_source_selected(website_page, ticket_uuid, option)


async def _mystic_apply_source_option(website_page, ticket_uuid: str, options: list, index: int) -> bool:
    option = options[index]
    await _mystic_ensure_source_options_loaded(website_page, ticket_uuid)
    try:
        if await _mystic_ui_pick_source(website_page, ticket_uuid, option):
            if await _mystic_verify_source_selected(website_page, ticket_uuid, option):
                return True
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Bank Source search selection failed: {e}")

    sel_css = f"select#bankSelect{ticket_uuid}"
    if option.get("value"):
        try:
            await asyncio.wait_for(
                website_page.select_option(sel_css, value=str(option["value"]), force=True), timeout=8
            )
            if await _mystic_verify_source_selected(website_page, ticket_uuid, option):
                return True
        except Exception as e:
            logger.warning(f"  ⚠️ [SOURCE] Direct select by value failed ({e}).")
    try:
        await asyncio.wait_for(
            website_page.select_option(sel_css, index=index, force=True), timeout=8
        )
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Direct select failed ({e}); trying the raw select fallback.")
    if await _mystic_verify_source_selected(website_page, ticket_uuid, option):
        return True
    try:
        await website_page.evaluate(
            """(args) => {
                const marker = document.getElementById('ticketid' + args.uuid);
                const row = marker ? marker.closest('tr') : null;
                let sel = document.getElementById('bankSelect' + args.uuid);
                if (!sel && row) {
                    sel = row.querySelector('select.bank-account-selector')
                        || row.querySelector('select[id^="bankSelect"]');
                }
                if (!sel) return false;
                sel.selectedIndex = args.index;
                sel.dispatchEvent(new Event('input', {bubbles: true}));
                sel.dispatchEvent(new Event('change', {bubbles: true}));
                return true;
            }""", {"uuid": ticket_uuid, "index": index}
        )
    except Exception:
        pass
    return await _mystic_verify_source_selected(website_page, ticket_uuid, option)


async def _mystic_prepare_payout_source(website_page, ticket_id: str, ticket_uuid: str, bank_str: str):
    """Choose the configured device/bank slot and select its account on the row.

    Returns (slot_info, error). Never guesses: unconfigured / ambiguous sources
    return an error so the ticket is NOT approved.
    """
    site_id, _ = _split_ticket(ticket_id)
    bank_name = _extract_bank_name_for_site(site_id, bank_str).lower()
    flow, cands = _source_candidates(bank_name)
    if not cands:
        return None, f"no device slot has a Payout Source configured for {bank_name} ({flow})"

    key = (bank_name, flow)
    with _source_slot_rr_lock:
        start = _source_slot_rr.get(key, 0) % len(cands)
        _source_slot_rr[key] = start + 1
    ordered = cands[start:] + cands[:start]

    last_error = ""
    for slot in ordered:
        await _mystic_ensure_source_options_loaded(website_page, ticket_uuid)
        options = await _mystic_read_source_options(website_page, ticket_uuid)
        if options is None:
            return None, f"payout source select not found on row {ticket_uuid}"
        if not options:
            return None, "payout source select has no options after loading"
        matches = _match_source_option(slot["source"], options)
        if len(matches) > 1:
            last_error = f"source '{slot['source']}' is ambiguous on the website ({len(matches)} options match)"
            logger.warning(f"  ⚠️ [SOURCE] {ticket_id}: {last_error} — trying next configured slot.")
            continue
        if not matches:
            last_error = f"source '{slot['source']}' ({slot['device']}/{slot['bank']}) is not in the website's bank list"
            sample = "; ".join(
                (str(o.get("title") or o.get("text") or "")[:60]) for o in options[:5]
            )
            logger.warning(
                f"  ⚠️ [SOURCE] {ticket_id}: {last_error} — trying next configured slot. "
                f"Loaded {len(options)} option(s), sample: {sample}"
            )
            continue
        if not await _mystic_apply_source_option(website_page, ticket_uuid, options, matches[0]):
            return None, f"could not set source '{slot['source']}' on the website row"

        digits = re.findall(r"\d{5,}", slot["source"])
        info = {
            "device": slot["device"],
            "bank": slot["bank"],
            "source": slot["source"],
            "account": max(digits, key=len) if digits else "",
            "option_value": str(options[matches[0]].get("value") or ""),
            "flow": flow,
        }
        logger.info(
            f"  🏦 [SOURCE] {ticket_id}: selected '{slot['source']}' on the website → "
            f"{slot['device']}/{slot['bank']} ({flow})."
        )
        return info, ""
    return None, last_error or f"no configured Payout Source matched the website's list for {bank_name}"


def _hint_key(ticket_id: str) -> str:
    """Mpobot keys hints by the raw ticket number (no 'mystic:' prefix)."""
    try:
        return _split_ticket(ticket_id)[1] or str(ticket_id or "")
    except Exception:
        return str(ticket_id or "")


def _write_source_hint(ticket_id: str, info: dict) -> bool:
    if not device_hints or not info:
        return False
    try:
        return bool(device_hints.set_hint(_hint_key(ticket_id), info))
    except Exception as e:
        logger.warning(f"  ⚠️ [SOURCE] Failed to write device hint for {ticket_id}: {e}")
        return False


async def auto_approve_ticket_mystic(ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock, site_id: str = "mystic"):
    await website_page_lock.acquire()
    is_approving_flag.set(site_id)
    hint_written = False
    approved_ok = False
    logger.info(f"  🚀 [WEB CLICK/mystic] STARTED: {username} ({ticket_id})")
    try:
        await _dismiss_announcement(website_page, site_id)   # an announcement popup would block the Approve click
        cfg = ticket_cfg(ticket_id)
        bank_name = extract_bank_name(bank_str)
        bank_cfg = cfg.get("bank_method_map", {}).get(bank_name)
        if not bank_cfg:
            logger.error(f"  ❌ [WEB CLICK/mystic] No bank config for '{bank_name}' — skipping.")
            return False

        if isinstance(bank_cfg, dict):
            method = bank_cfg.get("method", "")
            remark_text = bank_cfg.get("remark", method.upper())
        else:
            method = str(bank_cfg)
            remark_text = method.upper()
            if method.lower() == "manual":
                remark_text = "MANUAL BOT"
        remark_text = _resolve_hold_remark(ticket_id, _remark_override.get(ticket_id, remark_text))
        if _bank_method_override.get(ticket_id, "").lower() == "manual":
            method = "manual"

        # LAST LINE OF DEFENSE: read the LIVE Notes cell for this row. The in-memory overrides are only set at
        # scrape time, so a note added later (or a lost override) would otherwise approve as MPAY.
        try:
            live_notes = await website_page.evaluate(
                """(a) => { const u = document.getElementById('username' + a.uuid);
                              const tr = u ? u.closest('tr') : null;
                              const td = tr ? tr.querySelector('td:nth-child(' + a.nt + ')') : null;
                              return td ? td.textContent.trim() : ''; }""", {"uuid": ticket_uuid, "nt": _mystic_table()["notes"]})
        except Exception as _ln_err:
            if _is_browser_closed_error(_ln_err): raise
            live_notes = ""
        if _notes_are_hold_or_obscure(ticket_id, live_notes, username):
            _remark_override[ticket_id] = HOLD_NOTE_REMARK
            _bank_method_override[ticket_id] = "manual"
            remark_text, method = _resolve_hold_remark(ticket_id, HOLD_NOTE_REMARK), "manual"
            logger.info(f"  ✋ [WEB CLICK/mystic] {ticket_id} ({username}) live note is OBSCURE/HOLD -> remark {remark_text} forced (never MPay).")

        _, raw_id = _split_ticket(ticket_id)

        if method.lower() == "mpay":
            status_text = await _mystic_get_row_status_text(website_page, ticket_uuid)
            if status_text.lower() != "processing":
                logger.info(f"  ⏳ [WEB CLICK/mystic] {ticket_id} ({username}) status='{status_text or 'not found'}' — not Processing yet.")
                return "status_changed"

        # Device-paid tickets must pick the payout account BEFORE approving;
        # Mpobot will only pay from the device/bank slot recorded in the hint.
        source_info = None
        if remark_text.strip().upper() == "MANUAL BOT":
            source_info, source_err = await _mystic_prepare_payout_source(
                website_page, ticket_id, ticket_uuid, bank_str
            )
            if not source_info:
                if SOURCE_MISSING_FALLBACK_APPROVE:
                    logger.warning(
                        f"  ⚠️ [WEB CLICK/mystic] {ticket_id} ({username}) payout source unavailable: "
                        f"{source_err}. Skipping Bank Source — approving with remark '{remark_text}' "
                        f"(no device hint → needs manual payout)."
                    )
                else:
                    logger.error(
                        f"  ❌ [WEB CLICK/mystic] {ticket_id} ({username}) payout source unavailable: "
                        f"{source_err}. NOT approving — fix Devices → Payout Source."
                    )
                    return "source_missing"

        remark_filled = await asyncio.wait_for(
            website_page.evaluate(
                """(args) => {
                    const input = document.getElementById('remark' + args.uuid);
                    if (!input) return false;
                    input.value = args.remarkText;
                    input.dispatchEvent(new Event('input',  { bubbles: true }));
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                    return true;
                }""", {"uuid": ticket_uuid, "remarkText": remark_text}
            ), timeout=10
        )
        if not remark_filled:
            logger.warning(f"  ⚠️ [WEB CLICK/mystic] Remark input not found for {ticket_uuid}")

        if source_info:
            if not _write_source_hint(ticket_id, source_info):
                logger.error(
                    f"  ❌ [WEB CLICK/mystic] {ticket_id} ({username}) could not write the device hint "
                    f"— NOT approving (a payout could go to the wrong account)."
                )
                return "source_missing"
            hint_written = True

        clicked = await asyncio.wait_for(
            website_page.evaluate(
                """(uuid) => {
                    for (const link of document.querySelectorAll('a.btn')) {
                        const oc = link.getAttribute('onclick') || '';
                        if (oc.includes('withdrawAction(1') && oc.includes(uuid)) {
                            link.click(); return true;
                        }
                    }
                    return false;
                }""", ticket_uuid
            ), timeout=10
        )
        if not clicked:
            logger.warning(f"  ⚠️ [WEB CLICK/mystic] Approve link not found for {ticket_uuid} — treating as already done.")
            return True

        try:
            await asyncio.wait_for(website_page.wait_for_selector(".swal2-popup.swal2-show", state="visible"), timeout=5)
            # was a blind sleep(1): poll for the method <select> and move on the moment it is visible
            # (still waits up to ~1s if the popup has no select, same as before).
            select_element = None
            for _ in range(10):
                select_element = await website_page.query_selector(".swal2-popup.swal2-show select.swal2-select")
                if select_element and await select_element.is_visible():
                    break
                await asyncio.sleep(0.1)
            if select_element and await select_element.is_visible():
                # Read the REAL options and match method case-insensitively against value / label.
                # Options can render late, so poll up to ~8s instead of blocking 30s on an exact match.
                sel_css = ".swal2-popup.swal2-show select.swal2-select"
                want = str(method).strip().lower()
                picked, opts = None, []
                for _ in range(40):
                    opts = await website_page.evaluate(
                        """(css) => { const s = document.querySelector(css); if (!s) return [];
                            return [...s.options].map(o => ({value: o.value, label: (o.textContent||'').trim(), disabled: o.disabled})); }""",
                        sel_css)
                    usable = [o for o in opts if not o.get("disabled") and (o["value"] or o["label"])]
                    for o in usable:
                        if want and (o["value"].strip().lower() == want or o["label"].strip().lower() == want):
                            picked = o["value"]; break
                    if not picked:
                        for o in usable:
                            if want and (want in o["value"].strip().lower() or want in o["label"].strip().lower()):
                                picked = o["value"]; break
                    if picked is not None: break
                    await asyncio.sleep(0.2)
                if picked is None:
                    logger.error(f"  ❌ [WEB CLICK/mystic] Swal select has no option matching method '{method}' for {username}. "
                                 f"Available options: {opts} — fix bank_method_map for '{bank_name}'.")
                    try: await website_page.click(".swal2-popup.swal2-show button.swal2-cancel", timeout=2000)
                    except Exception: pass
                    return False
                await asyncio.wait_for(website_page.select_option(sel_css, value=picked), timeout=5)
            await asyncio.wait_for(website_page.click(".swal2-popup.swal2-show button.swal2-confirm"), timeout=5)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.error(f"  ❌ [WEB CLICK/mystic] First Swal popup failed for {username}: {e}")
            return False

        try:
            await asyncio.wait_for(website_page.wait_for_selector(".swal2-icon-success.swal2-show", state="visible"), timeout=6)
            try:
                await asyncio.wait_for(website_page.click(".swal2-icon-success.swal2-show button.swal2-confirm"), timeout=4)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(website_page.click(".swal2-container"), timeout=3)
                except Exception:
                    pass
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"  ⚠️ [WEB CLICK/mystic] Success popup issue for {username}: {e}")
            return False

        logger.info(f"  🎉 [WEB CLICK/mystic] AUTO-APPROVE SUCCESS: {username} ({ticket_id}) | Method: {method} | Remark: {remark_text}")
        approved_ok = True
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/mystic] CRASH for {ticket_id}: {e}", exc_info=True)
        return False
    finally:
        if hint_written and not approved_ok and device_hints:
            try:
                device_hints.clear_hint(_hint_key(ticket_id))
            except Exception:
                pass
        is_approving_flag.clear(site_id)
        website_page_lock.release()

async def _scrape_tickets_inner_script(website_page) -> list:
    """'script' is an auxiliary approval target, not a real ticket source —
    nothing is ever scraped from its own tab. See auto_approve_ticket_nekatwin."""
    return []


def _parse_channel_map(text: str) -> dict:
    """Turns a simple 'bank = channel' text block into a bank_method_map dict.
    One mapping per line, in the order you'd naturally type them.

        bca = mvp
        dana = mpay
        # comments and blank lines are ignored
        gopay = banktransfer | BANK BCA - BANK BCA    <- optional account-text after '|'

    'channel' values go through _CHANNEL_ALIASES (mpay/mvp/banktransfer),
    so you never touch the real PgAuto/MVPQris/BankTransfer option values.
    """
    result = {}
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        bank, rest = line.split("=", 1)
        bank = bank.strip().lower()
        rest = rest.strip()
        if "|" in rest:
            channel_part, acc_part = rest.split("|", 1)
            result[bank] = {"channel": channel_part.strip(), "bankacc_text": acc_part.strip()}
        else:
            result[bank] = rest
    return result

def _resolve_channel_code_for_site(site_id: str, cfg: dict, bank_name: str, ticket_id: str = None) -> str:
    """Best-effort extraction of the channel code a bank maps to, so
    per-channel amount ranges (channel_amount_ranges) apply consistently
    regardless of how a site's bank_method_map values are shaped.
    
    UPDATED: Now checks _bank_method_override for held tickets to force "manual" method."""
    # ✅ Check for bank method override (used for hold note tickets)
    if ticket_id and ticket_id in _bank_method_override:
        override_method = _bank_method_override[ticket_id]
        logger.debug(f"[Bank Method Override] {ticket_id} forced to '{override_method}' (held ticket)")
        return str(override_method).strip().upper()
    
    bank_cfg = cfg.get("bank_method_map", {}).get(bank_name)
    if not bank_cfg:
        return ""
    if site_id == "nngaming":
        channels = _resolve_wd_channels(bank_cfg)
        return channels[0] if channels else ""
    if isinstance(bank_cfg, dict):
        return str(bank_cfg.get("method", "")).strip().upper()
    return str(bank_cfg).strip().upper()

def _nekatwin_channel_range(cfg: dict, channel_code: str):
    """Returns (min, max) IDR for a nekatwin payment-gateway channel
    (HSPAY/LNPAY/CSPAY). Falls back to the site-wide auto_approve_min/max
    if the channel has no entry in channel_amount_ranges."""
    ranges = cfg.get("channel_amount_ranges", {}) or {}
    for k, v in ranges.items():
        if k.strip().upper() == (channel_code or "").strip().upper():
            try:
                return float(v.get("min", 0) or 0), float(v.get("max", 1000000) or 1000000)
            except Exception:
                break
    return (float(cfg.get("auto_approve_min_amount", 0) or 0),
            float(cfg.get("auto_approve_max_amount", 1000000) or 1000000))

# ─────────────────────────────────────────────────────────────
# NEKATWIN: scraper (custom admin panel — NEW tickets go to Teams;
# repeat withdrawals with a known bank/channel can auto-approve.)
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_nekatwin(website_page) -> list:
    site_id = "nekatwin"
    if not await _ensure_site_logged_in(website_page, site_id):
        logger.error(f"🔒 [Scraper/{site_id}] Not logged in and auto-login unavailable/failed. Log in manually.")
        return []

    # No confirmed refresh/search button selector for this site yet —
    # reload each cycle. Swap in a real button selector here once known,
    # matching the pattern used in the other scrapers.
    try:
        await website_page.reload(timeout=20000)
        await asyncio.sleep(2)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    for _ in range(20):
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(
                website_page.evaluate("() => document.querySelectorAll('tr[id^=\"withdrawPending-\"]').length > 0"),
                timeout=3
            )
            if has_rows: break
        except Exception:
            pass

    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""() => {
                const rows = document.querySelectorAll('tr[id^="withdrawPending-"]');
                const results = [];
                for (const row of rows) {
                    try {
                        const rowFullText = (row.textContent || '').replace(/\\s+/g, ' ').trim();
                        const idMatch = row.id.match(/withdrawPending-(\\d+)/);
                        if (!idMatch) continue;
                        const internalId = idMatch[1];

                        const usernameEl = row.querySelector('strong.text-danger[class*="rowWDPendingUsername"]');
                        if (!usernameEl) continue;
                        const username = usernameEl.textContent.trim();

                        const flagInput = row.querySelector('input[type="hidden"][class*="flag"]');
                        const isNew = flagInput ? flagInput.value.trim() === '1' : false;

                        const cells = row.querySelectorAll('td');
                        if (cells.length < 8) continue;

                        // "Bank Tujuan" cell (5th column, 0-indexed 4) — user's own account
                        const bankTujuanTd = cells[4];
                        const nameInputs = bankTujuanTd ? bankTujuanTd.querySelectorAll('input.form-control') : [];
                        const holderName = nameInputs[0] ? nameInputs[0].value.trim() : '';
                        const accountNumber = nameInputs[1] ? nameInputs[1].value.trim() : '';
                        const bankImg = bankTujuanTd ? bankTujuanTd.querySelector('img') : null;
                        let bankCode = '';
                        if (bankImg && bankImg.src) {
                            const m = bankImg.src.match(/logo-([A-Za-z0-9]+)\\.png/i);
                            if (m) bankCode = m[1].toLowerCase();
                        }

                        // Amount — try hidden plain-digit input first (tied to this
                        // exact row's id, not a loose substring match), then fall back
                        // to the visible formatted input, then the jumlah="" attribute
                        // on the bonus <td> as a last resort.
                        let amountRaw = '';
                        const hiddenAmountEl = row.querySelector('.jumlahwd' + internalId);
                        if (hiddenAmountEl) amountRaw = (hiddenAmountEl.value || '').trim();
                        if (!amountRaw) {
                            const visibleAmountEl = row.querySelector('.jumlah' + internalId);
                            if (visibleAmountEl) amountRaw = (visibleAmountEl.value || '').trim();
                        }
                        if (!amountRaw) {
                            const bonusTd = row.querySelector('td[class*="bonuswd"]');
                            if (bonusTd) amountRaw = (bonusTd.getAttribute('jumlah') || '').trim();
                        }

                        results.push({
                            ticket_id: internalId, username: username, is_new: isNew,
                            bank_code: bankCode, holder_name: holderName,
                            account_number: accountNumber, amount_text: amountRaw, notes_text: rowFullText,
                        });
                    } catch (e) {}
                }
                return results;
            }"""), timeout=15
        )
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                continue
            username = row["username"]
            if username in pending_usernames_copy:
                continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = bool(row.get("is_new", False))

            amount = parse_amount(row.get("amount_text", ""))
            bank_name_check = (row.get("bank_code") or "").lower()
            bank_holder_name = row.get("holder_name", "")
            account_number = row.get("account_number", "")

            is_big = amount >= cfg.get("min_amount", 2000000)

            always_send_list = [str(b).lower().strip() for b in cfg.get("always_send_banks", [])]
            is_always_send = bank_name_check in always_send_list

            # Once a bank_method_map entry + auto_approve_ticket_nekatwin (see
            # APPROVERS below) are filled in, repeat withdrawals within the
            # configured amount range and a known bank will auto-approve
            # without going to Teams — same rule as longanwin: a FIRST
            # WITHDRAWAL is NEVER auto-approved, it always goes to Teams.
            channel_code = _resolve_channel_code_for_site(site_id, cfg, bank_name_check, ticket_id)
            has_channel_cfg = bool(channel_code)
            aa_min, aa_max = _nekatwin_channel_range(cfg, channel_code)
            is_repeat_auto_eligible = (
                not is_obscure_note   # HOLD GATE: hold notes are never auto-approved by the scraper
                and cfg.get("auto_approve_enabled", False)
                and not cfg.get("skip_non_new_auto_approve", False)
                and not is_new
                and not is_always_send
                and has_channel_cfg
                and (aa_min <= amount <= aa_max)
            )

            # For now (no auto-approve flow written yet) only NEW tickets are
            # sent to Teams — same behavior as before this change. Once
            # auto_approve_ticket_nekatwin exists and bank_method_map has
            # entries, is_repeat_auto_eligible tickets will also flow through.
            if not (is_new or is_big or is_always_send or is_repeat_auto_eligible or is_obscure_note):
                continue

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")
            if is_big: tags.append("BIG AMOUNT")
            if is_always_send: tags.append("ALWAYS SEND")
            if is_repeat_auto_eligible: tags.append("AUTO APPROVE")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if not tags: tags.append("OTHER")

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == site_id), None)
            if not gc_name and not is_repeat_auto_eligible and not is_obscure_note:
                continue

            if is_obscure_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, notes=notes_text)
            else:
                message = f"{username} can Withdraw ? {row.get('amount_text','').strip()}" if is_big else f"{username} can Withdraw ?"
                message = _with_ticket_tag(message, raw_ticket_id)
                display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags if t != "ALWAYS SEND"]
                if display_tags: message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # OBSCURE notes: send to Teams but force MANUAL BOT (never MPay)
            if is_obscure_note:
                _remark_override[ticket_id] = HOLD_NOTE_REMARK
                _bank_method_override[ticket_id] = "manual"
            
            action = "hold_note" if is_obscure_note else ("auto_approve_repeat" if is_repeat_auto_eligible else "send")

            results.append({
                "ticket_id": ticket_id, "ticket_uuid": raw_ticket_id, "message": message,
                "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_name_check,
                "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name,
                "account_number": account_number, "website_name": site_id, "site": site_id, "action": action, "obscure_note": is_obscure_note,
            })
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    return results

# ─────────────────────────────────────────────────────────────
# NEKATWIN: approve flow — PLACEHOLDER. Fill in the real click-through
# steps here later (open Approve modal/link, pick bank/channel using
# bank_method_map, submit). Until then this safely no-ops so enabling
# auto-approve for Nekatwin won't crash a worker — it just logs and
# leaves the ticket for manual approval.
# ─────────────────────────────────────────────────────────────
async def auto_approve_ticket_nekatwin(ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock):
    """nekatwin approve flow:
      1) Select the target channel (HSPAY/LNPAY/CSPAY) in the row's
         <select class="pgwd{id}"> — native <option value="">Pilih</option>
         is just the empty placeholder, never selected on purpose.
      2) Confirm the select's value actually stuck (native <select>s can
         silently fail to fire the page's own onchange handler if set too
         fast) — retry once with a manual dispatchEvent if it didn't.
      3) Wait for #pgwdBtn{id} (Approve Payment Gateway) to go from
         disabled -> enabled, which only happens after step 1/2 succeed.
      4) Click it. Never touches the separate "Approve" button
         (approveWithdraw) — that one is reserved for manual approval.a
    """
    site_id = "nekatwin"
    await website_page_lock.acquire()
    is_approving_flag.set(site_id)
    logger.info(f"  🚀 [WEB CLICK/{site_id}] STARTED: {username} ({ticket_id}) internal_id={ticket_uuid}")
    try:
        cfg = site_cfg(site_id)
        bank_name = (bank_str or "").strip().lower()  # nekatwin's scraper stores the raw bank_code here
        channel = cfg.get("bank_method_map", {}).get(bank_name)
        if not channel:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] No channel configured for bank '{bank_name}' — skipping.")
            return False
        channel = str(channel).strip().upper()
        rid = str(ticket_uuid).strip()

        # ─── SCRIPT METHOD: approve on script.flxpy.com instead of nekatwin's
        # own site. Only map a bank to "script" for FIRST WITHDRAWAL (new
        # player) tickets in bank_method_map — everything else below (Steps
        # 1-4, nekatwin's own pgwd select + Approve PG button) is unaffected. ───
        if channel == "SCRIPT":
            script_page = await _get_or_open_script_page(owner_site=site_id)
            if not script_page:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] 'script' method configured for bank '{bank_name}' but script.flxpy.com could not be opened — check SCRIPT_URL and script_login_nekatwin.json.")
                return False
            return await auto_approve_via_script_with_retry(
                ticket_id, ticket_uuid, username, bank_str, script_page, website_page_locks.get(f"script_{site_id}"), owner_site=site_id
            )

        # STEP 1: locate the row's payment-gateway select and confirm the
        # channel we want is actually one of its options (never assume).
        select_el = website_page.locator(f'select.pgwd{rid}')
        try:
            await select_el.wait_for(state="attached", timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 1 FAILED: pgwd select never appeared for {ticket_id}: {e}")
            return False

        try:
            options = await select_el.evaluate("(s) => Array.from(s.options).map(o => o.value)")
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 1 FAILED: could not read options: {e}")
            return False

        match_value = next((o for o in options if o.strip().upper() == channel), None)
        if not match_value:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Channel '{channel}' not in dropdown options {options} for {ticket_id} — aborting.")
            return False

        # STEP 2: select it, then VERIFY it stuck — native <select> updates
        # can occasionally not fire the page's own onchange listener if set
        # too fast right after the row renders. If it didn't stick, retry
        # once with an explicit change-event dispatch before giving up.
        async def _select_and_verify():
            await select_el.select_option(value=match_value, force=True)
            await asyncio.sleep(0.4)
            return (await select_el.evaluate("(s) => s.value")).strip().upper()

        actual = await _select_and_verify()
        if actual != channel:
            logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Select didn't stick on first try "
                            f"(expected {channel}, got '{actual}') for {ticket_id} — retrying with manual dispatch.")
            try:
                await select_el.evaluate(
                    "(s, val) => { s.value = val; s.dispatchEvent(new Event('input', {bubbles:true})); "
                    "s.dispatchEvent(new Event('change', {bubbles:true})); }",
                    match_value
                )
                await asyncio.sleep(0.5)
                actual = (await select_el.evaluate("(s) => s.value")).strip().upper()
            except Exception as e:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 manual-dispatch retry FAILED: {e}")
                return False
            if actual != channel:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 FAILED after retry: select still shows "
                             f"'{actual}' instead of '{channel}' for {ticket_id} — aborting, nothing clicked.")
                return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 2 SUCCESS: Channel confirmed set to '{channel}'.")

        # STEP 3: wait for the Approve PG button to actually enable — it
        # starts disabled="" until step 1/2 fully register with the page's
        # own logic (updateApprovalWD / equivalent onchange handler).
        pg_btn = website_page.locator(f'#pgwdBtn{rid}')
        try:
            await pg_btn.wait_for(state="attached", timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: Approve PG button never appeared for {ticket_id}: {e}")
            return False

        button_enabled = False
        for _ in range(20):
            try:
                still_disabled = await pg_btn.evaluate("(b) => b.disabled")
            except Exception:
                still_disabled = True
            if not still_disabled:
                button_enabled = True
                break
            await asyncio.sleep(0.3)

        if not button_enabled:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: Approve PG button still disabled after "
                         f"6s for {ticket_id} — channel selection likely didn't register. Aborting, nothing clicked.")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 3 SUCCESS: Approve PG button enabled.")

        # STEP 4: click it. approveWithdrawPG() may pop up to two native
        # confirm() dialogs afterward — _install_dialog_autoaccept (attached
        # to this page when it was opened) handles those automatically.
        try:
            await pg_btn.click(force=True, timeout=5000)
            await asyncio.sleep(4.0)  # room for popups to appear + get auto-accepted
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: click Approve PG: {e}")
            return False

        logger.info(f"  🎉 [WEB CLICK/{site_id}] AUTO-APPROVE COMPLETE: {username} ({ticket_id}) | Channel: {channel}")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/{site_id}] CRASH: {e}", exc_info=True)
        return False
    finally:
        is_approving_flag.clear(site_id)
        website_page_lock.release()
        

# ─────────────────────────────────────────────────────────────
# NEKATWIN "SCRIPT" METHOD: approve via script.flxpy.com instead of
# nekatwin's own site. Only reached for tickets whose bank is mapped to
# "script" in nekatwin's bank_method_map — see auto_approve_ticket_nekatwin.
#
# Row lookup matches on the "TICKET: <n>" text shown per-row, assumed to
# be the SAME raw ticket number nekatwin itself uses (ticket_uuid). Flow:
# find row -> confirm still "Pending Manual" -> click row to expand ->
# click "Approve Manual" -> verify confirm dialog references OUR ticket
# number -> click "Approve" in the dialog.
# ─────────────────────────────────────────────────────────────
async def _navigate_to_script_withdrawals(page, owner_site: str = "nekatwin") -> bool:
    """Ensures the script.flxpy.com tab is actually showing the Withdrawals
    table before we go looking for a row in it. A reload can land back on
    the dashboard (or wherever the SPA's router defaults to) rather than
    /trx/withdrawals, so this walks the sidebar the same way a person would:
    click the 'Withdrawals' link directly if it's already visible, otherwise
    expand the 'Transaction' dropdown first, then click it."""
    try:
        if "/trx/withdrawals" in (page.url or ""):
            return True
    except Exception:
        pass

    wd_link = page.locator('a[href="/trx/withdrawals"]')
    try:
        await wd_link.wait_for(state="visible", timeout=3000)
    except Exception:
        # Submenu is likely collapsed — expand the "Transaction" dropdown first.
        try:
            trx_btn = page.get_by_role("button", name="Transaction")
            await trx_btn.click(timeout=5000)
            await asyncio.sleep(0.3)
            await wd_link.wait_for(state="visible", timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Could not expand 'Transaction' nav to reach Withdrawals: {e}")
            return False

    try:
        await wd_link.click(timeout=5000)
        await asyncio.sleep(1.0)
    except Exception as e:
        logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Could not click 'Withdrawals' nav link: {e}")
        return False

    try:
        await page.wait_for_url("**/trx/withdrawals**", timeout=8000)
    except Exception:
        logger.warning(f"  ⚠️ [WEB CLICK/{owner_site}-script] URL didn't confirm /trx/withdrawals after nav click — proceeding anyway (page.url={page.url!r}).")
    return True

async def auto_approve_ticket_nekatwin_via_script(ticket_id, ticket_uuid, username, bank_str, script_page, script_page_lock, owner_site: str = "nekatwin"):
    if script_page_lock:
        await script_page_lock.acquire()
    is_approving_flag.set()
    raw_id = str(ticket_uuid).strip()
    logger.info(f"  🚀 [WEB CLICK/{owner_site}-script] STARTED: {username} ({ticket_id}) via script.flxpy.com, matching TICKET: {raw_id}")
    try:
        try:
            await script_page.reload(timeout=20000)
            await asyncio.sleep(2)
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.warning(f"  ⚠️ [WEB CLICK/{owner_site}-script] Reload failed: {e}")

        if not await _ensure_script_logged_in(script_page, owner_site):
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Not logged in and auto-login unavailable/failed — aborting {ticket_id} ({username}).")
            return False

        # STEP 0: make sure we're actually on the Withdrawals page (nav:
        # Transaction -> Withdrawals) before hunting for the ticket's row.
        if not await _navigate_to_script_withdrawals(script_page, owner_site):
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 0 FAILED: could not reach the Withdrawals page — aborting {ticket_id} ({username}).")
            return False

        # STEP 1: locate the row by its "TICKET: <raw_id>" text
        row = script_page.locator(f'tr:has-text("TICKET: {raw_id}")').first
        try:
            await row.wait_for(state="visible", timeout=10000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 1 FAILED: row for TICKET {raw_id} not found: {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{owner_site}-script] Step 1 SUCCESS: found row for TICKET {raw_id}.")

        row_text = (await row.inner_text()).lower()
        if "pending manual" not in row_text:
            logger.warning(f"  ⚠️ [WEB CLICK/{owner_site}-script] Row for TICKET {raw_id} isn't 'Pending Manual' "
                            f"(status snippet: {row_text[-60:]!r}) — treating as already handled.")
            return "already_done"

        # STEP 2: click the row to expand it and reveal "Approve Manual"
        try:
            await row.click()
            await asyncio.sleep(0.6)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 2 FAILED: could not click row: {e}")
            return False

        # STEP 3: find the "Approve Manual" button tied to this row. Try a
        # DOM-proximity match first (button appearing right after our row —
        # the common expand-in-place pattern); fall back to a page-wide
        # lookup if the expand renders elsewhere.
        approve_manual_btn = None
        try:
            candidate = row.locator('xpath=following::button[contains(., "Approve Manual")][1]')
            await candidate.wait_for(state="visible", timeout=5000)
            approve_manual_btn = candidate
        except Exception:
            try:
                candidate = script_page.get_by_role("button", name="Approve Manual").first
                await candidate.wait_for(state="visible", timeout=5000)
                approve_manual_btn = candidate
            except Exception as e:
                logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 3 FAILED: 'Approve Manual' button never appeared for TICKET {raw_id}: {e}")
                return False

        try:
            await approve_manual_btn.click()
            await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 3 FAILED: could not click 'Approve Manual': {e}")
            return False
        logger.info(f"  ✅ [WEB CLICK/{owner_site}-script] Step 3 SUCCESS: clicked 'Approve Manual' for TICKET {raw_id}.")

        # STEP 4: confirmation dialog — verify it references OUR ticket
        # number before confirming, so a stray/queued dialog for a different
        # ticket never gets accidentally approved.
        try:
            dialog = script_page.locator('[role="alertdialog"]')
            await dialog.wait_for(state="visible", timeout=7000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 4 FAILED: confirmation dialog never appeared: {e}")
            return False

        dialog_text = await dialog.inner_text()
        if raw_id not in dialog_text:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 4 FAILED: dialog doesn't reference TICKET {raw_id} "
                         f"(saw: {dialog_text[:150]!r}) — aborting to avoid approving the wrong ticket.")
            try:
                await dialog.get_by_role("button", name="Cancel").click()
            except Exception:
                pass
            return False
        logger.info(f"  ✅ [WEB CLICK/{owner_site}-script] Step 4 SUCCESS: dialog confirmed for TICKET {raw_id}: {dialog_text[:120]!r}")

        # STEP 5: click the dialog's "Approve" button (not "Cancel")
        try:
            confirm_btn = dialog.get_by_role("button", name="Approve", exact=True)
            await confirm_btn.click(timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Step 5 FAILED: could not click 'Approve' in dialog: {e}")
            return False

        try:
            await dialog.wait_for(state="hidden", timeout=8000)
        except Exception:
            logger.warning(f"  ⚠️ [WEB CLICK/{owner_site}-script] Dialog didn't confirm-close within 8s for TICKET {raw_id} — assuming success, verify manually if unsure.")

        logger.info(f"  🎉 [WEB CLICK/{owner_site}-script] AUTO-APPROVE COMPLETE: {username} ({ticket_id}) via TICKET {raw_id}")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] CRASH: {e}", exc_info=True)
        return False
    finally:
        is_approving_flag.clear()
        if script_page_lock:
            script_page_lock.release()

async def auto_approve_via_script_with_retry(ticket_id, ticket_uuid, username, bank_str, script_page, script_page_lock, owner_site: str = "nekatwin", max_retries: int = SCRIPT_APPROVE_MAX_RETRIES):
    """Robust wrapper around auto_approve_ticket_nekatwin_via_script.

    auto_approve_ticket_nekatwin_via_script already reloads the tab and
    re-checks login at the START of every call, so each retry here gets a
    fresh page automatically. This wrapper adds:
      - Multiple full attempts (default 3) instead of one, with a short
        delay between them, for transient failures (slow DOM, a dropped
        dialog, a stale row reference, etc).
      - A SCOPED exception to the global 'never auto-retry a failed login'
        rule: if the tab comes back showing the login form on a RETRY (i.e.
        the session genuinely got logged out mid-operation, not that the
        credentials are simply wrong), the login guard for this page is
        cleared so the next attempt's own login check gets one more real
        try. This is bounded to this one ticket's retry loop — it does NOT
        reopen the door to repeated automatic retries across unrelated
        tickets/calls, which is what the original guard was protecting
        against (lockout risk from hammering bad credentials).
      - "status_changed" is passed straight through immediately, without
        consuming a retry — that means the ticket legitimately isn't ready
        yet, not that anything failed.
    """
    last_result = False
    for attempt in range(1, max_retries + 1):
        if attempt > 1:
            logger.warning(f"  🔁 [WEB CLICK/{owner_site}-script] Retry {attempt}/{max_retries} for {ticket_id} ({username})...")
            await asyncio.sleep(SCRIPT_APPROVE_RETRY_DELAY_SECS)
            # Allow one fresh login attempt this retry, in case the session
            # dropped between attempts (the inner function's own reload +
            # login check will pick this up right after).
            _script_login_attempted_pages.discard(id(script_page))

        try:
            result = await auto_approve_ticket_nekatwin_via_script(
                ticket_id, ticket_uuid, username, bank_str, script_page, script_page_lock, owner_site=owner_site
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if _is_browser_closed_error(e): raise
            logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] Attempt {attempt}/{max_retries} crashed for {ticket_id}: {e}")
            result = False

        if result in (True, "already_done"):
            if attempt > 1:
                logger.info(f"  ✅ [WEB CLICK/{owner_site}-script] Succeeded on retry {attempt}/{max_retries} for {ticket_id} ({username}).")
            return result
        if result == "status_changed":
            return result  # ticket not ready yet — not a failure, don't burn retries on it

        last_result = result

    logger.error(f"  ❌ [WEB CLICK/{owner_site}-script] All {max_retries} attempts failed for {ticket_id} ({username}) — giving up, left for manual approval.")
    return last_result

# ─────────────────────────────────────────────────────────────
# MACANTOGEL: identical admin panel to nekatwin — scraper/approver
# duplicated with site_id swapped. Fill in bank_method_map once confirmed.
# ─────────────────────────────────────────────────────────────
async def _scrape_tickets_inner_macantogel(website_page) -> list:
    site_id = "macantogel"
    if not await _ensure_site_logged_in(website_page, site_id):
        logger.error(f"🔒 [Scraper/{site_id}] Not logged in and auto-login unavailable/failed. Log in manually.")
        return []

    try:
        await website_page.reload(timeout=20000)
        await asyncio.sleep(2)
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.warning(f"[Scraper/{site_id}] Reload failed: {e}")

    for _ in range(20):
        await asyncio.sleep(0.5)
        try:
            has_rows = await asyncio.wait_for(
                website_page.evaluate("() => document.querySelectorAll('tr[id^=\"withdrawPending-\"]').length > 0"),
                timeout=3
            )
            if has_rows: break
        except Exception:
            pass

    try:
        rows_data = await asyncio.wait_for(
            website_page.evaluate("""() => {
                const rows = document.querySelectorAll('tr[id^="withdrawPending-"]');
                const results = [];
                for (const row of rows) {
                    try {
                        const rowFullText = (row.textContent || '').replace(/\\s+/g, ' ').trim();
                        const idMatch = row.id.match(/withdrawPending-(\\d+)/);
                        if (!idMatch) continue;
                        const internalId = idMatch[1];

                        const usernameEl = row.querySelector('strong.text-danger[class*="rowWDPendingUsername"]');
                        if (!usernameEl) continue;
                        const username = usernameEl.textContent.trim();

                        const flagInput = row.querySelector('input[type="hidden"][class*="flag"]');
                        const isNew = flagInput ? flagInput.value.trim() === '1' : false;

                        const cells = row.querySelectorAll('td');
                        if (cells.length < 8) continue;

                        const bankTujuanTd = cells[4];
                        const nameInputs = bankTujuanTd ? bankTujuanTd.querySelectorAll('input.form-control') : [];
                        const holderName = nameInputs[0] ? nameInputs[0].value.trim() : '';
                        const accountNumber = nameInputs[1] ? nameInputs[1].value.trim() : '';
                        const bankImg = bankTujuanTd ? bankTujuanTd.querySelector('img') : null;
                        let bankCode = '';
                        if (bankImg && bankImg.src) {
                            const m = bankImg.src.match(/logo-([A-Za-z0-9]+)\\.png/i);
                            if (m) bankCode = m[1].toLowerCase();
                        }

                        let amountRaw = '';
                        const hiddenAmountEl = row.querySelector('.jumlahwd' + internalId);
                        if (hiddenAmountEl) amountRaw = (hiddenAmountEl.value || '').trim();
                        if (!amountRaw) {
                            const visibleAmountEl = row.querySelector('.jumlah' + internalId);
                            if (visibleAmountEl) amountRaw = (visibleAmountEl.value || '').trim();
                        }
                        if (!amountRaw) {
                            const bonusTd = row.querySelector('td[class*="bonuswd"]');
                            if (bonusTd) amountRaw = (bonusTd.getAttribute('jumlah') || '').trim();
                        }

                        results.push({
                            ticket_id: internalId, username: username, is_new: isNew,
                            bank_code: bankCode, holder_name: holderName,
                            account_number: accountNumber, amount_text: amountRaw, notes_text: rowFullText,
                        });
                    } catch (e) {}
                }
                return results;
            }"""), timeout=15
        )
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"[Scraper/{site_id}] JS evaluate failed: {e}")
        return []

    logger.debug(f"[Scraper/{site_id}] {len(rows_data)} pending row(s) read from table")
    results = []
    cfg = site_cfg(site_id)
    with state_lock:
        sent_copy = set(sent_tickets_global); approved_copy = set(approved_tickets_global.keys())
        queued_copy = set(queued_tickets_global); pending_usernames_copy = _username_lock_snapshot()

    for row in rows_data:
        try:
            raw_ticket_id = row["ticket_id"]
            ticket_id = _ns_ticket(site_id, raw_ticket_id)
            if not raw_ticket_id or ticket_id in sent_copy or ticket_id in approved_copy or ticket_id in queued_copy:
                continue
            username = row["username"]
            if username in pending_usernames_copy:
                continue
            notes_text = row.get("notes_text", "")
            is_obscure_note = (_note_has(notes_text, cfg.get("obscure_note_keywords", DEFAULT_OBSCURE_NOTE_KEYWORDS)) or _note_has(notes_text, cfg.get("hold_note_keywords", [])))   # HOLD words count like OBSCURE: never auto-MPay

            is_new = bool(row.get("is_new", False))
            amount = parse_amount(row.get("amount_text", ""))
            bank_name_check = (row.get("bank_code") or "").lower()
            bank_holder_name = row.get("holder_name", "")
            account_number = row.get("account_number", "")

            is_big = amount >= cfg.get("min_amount", 2000000)
            always_send_list = [str(b).lower().strip() for b in cfg.get("always_send_banks", [])]
            is_always_send = bank_name_check in always_send_list

            channel_code = _resolve_channel_code_for_site(site_id, cfg, bank_name_check, ticket_id)
            has_channel_cfg = bool(channel_code)
            aa_min, aa_max = _nekatwin_channel_range(cfg, channel_code)
            is_repeat_auto_eligible = (
                not is_obscure_note   # HOLD GATE: hold notes are never auto-approved by the scraper
                and cfg.get("auto_approve_enabled", False)
                and not cfg.get("skip_non_new_auto_approve", False)
                and not is_new
                and not is_always_send
                and has_channel_cfg
                and (aa_min <= amount <= aa_max)
            )

            if not (is_new or is_big or is_always_send or is_repeat_auto_eligible or is_obscure_note):
                continue

            tags = []
            if is_new: tags.append("FIRST WITHDRAWAL")
            if is_big: tags.append("BIG AMOUNT")
            if is_always_send: tags.append("ALWAYS SEND")
            if is_repeat_auto_eligible: tags.append("AUTO APPROVE")
            if is_obscure_note: tags.append("OBSCURE NOTE")
            if not tags: tags.append("OTHER")

            gc_name = next((v for k, v in cfg.get("teams_gc_map", {}).items() if k.lower() == site_id), None)
            if not gc_name and not is_repeat_auto_eligible and not is_obscure_note:
                continue

            if is_obscure_note:
                display_tags = []
                message = _obscure_note_message(ticket_id, username, notes=notes_text)
            else:
                message = f"{username} can Withdraw ? {row.get('amount_text','').strip()}" if is_big else f"{username} can Withdraw ?"
                message = _with_ticket_tag(message, raw_ticket_id)
                display_tags = ["NEW" if t == "FIRST WITHDRAWAL" else t for t in tags if t != "ALWAYS SEND"]
                if display_tags: message += f" ( {' | '.join(_short_tags(display_tags))} )"

            # OBSCURE notes: send to Teams but force MANUAL BOT (never MPay)
            if is_obscure_note:
                _remark_override[ticket_id] = HOLD_NOTE_REMARK
                _bank_method_override[ticket_id] = "manual"
            
            action = "hold_note" if is_obscure_note else ("auto_approve_repeat" if is_repeat_auto_eligible else "send")

            results.append({
                "ticket_id": ticket_id, "ticket_uuid": raw_ticket_id, "message": message,
                "username": username, "bank_holder_name": bank_holder_name, "bank_str": bank_name_check,
                "tags": tags, "amount": amount, "notes": notes_text, "gc_name": gc_name,
                "account_number": account_number, "website_name": site_id, "site": site_id, "action": action, "obscure_note": is_obscure_note,
            })
        except Exception as e:
            if _is_browser_closed_error(e): raise
            continue
    return results


async def auto_approve_ticket_macantogel(ticket_id, ticket_uuid, username, bank_str, website_page, website_page_lock):
    site_id = "macantogel"
    await website_page_lock.acquire()
    is_approving_flag.set(site_id)
    logger.info(f"  🚀 [WEB CLICK/{site_id}] STARTED: {username} ({ticket_id}) internal_id={ticket_uuid}")
    try:
        cfg = site_cfg(site_id)
        bank_name = (bank_str or "").strip().lower()
        channel = cfg.get("bank_method_map", {}).get(bank_name)
        if not channel:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] No channel configured for bank '{bank_name}' — skipping.")
            return False
        channel = str(channel).strip().upper()
        rid = str(ticket_uuid).strip()

        if channel == "SCRIPT":
            script_page = await _get_or_open_script_page(owner_site=site_id)
            if not script_page:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] 'script' method configured for bank '{bank_name}' but script.flxpy.com could not be opened — check script_login_macantogel.json.")
                return False
            return await auto_approve_via_script_with_retry(
                ticket_id, ticket_uuid, username, bank_str, script_page, website_page_locks.get(f"script_{site_id}"), owner_site=site_id
            )

        select_el = website_page.locator(f'select.pgwd{rid}')
        try:
            await select_el.wait_for(state="attached", timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 1 FAILED: pgwd select never appeared for {ticket_id}: {e}")
            return False

        try:
            options = await select_el.evaluate("(s) => Array.from(s.options).map(o => o.value)")
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 1 FAILED: could not read options: {e}")
            return False

        match_value = next((o for o in options if o.strip().upper() == channel), None)
        if not match_value:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Channel '{channel}' not in dropdown options {options} for {ticket_id} — aborting.")
            return False

        async def _select_and_verify():
            await select_el.select_option(value=match_value, force=True)
            await asyncio.sleep(0.4)
            return (await select_el.evaluate("(s) => s.value")).strip().upper()

        actual = await _select_and_verify()
        if actual != channel:
            logger.warning(f"  ⚠️ [WEB CLICK/{site_id}] Select didn't stick on first try (expected {channel}, got '{actual}') for {ticket_id} — retrying with manual dispatch.")
            try:
                await select_el.evaluate(
                    "(s, val) => { s.value = val; s.dispatchEvent(new Event('input', {bubbles:true})); "
                    "s.dispatchEvent(new Event('change', {bubbles:true})); }",
                    match_value
                )
                await asyncio.sleep(0.5)
                actual = (await select_el.evaluate("(s) => s.value")).strip().upper()
            except Exception as e:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 manual-dispatch retry FAILED: {e}")
                return False
            if actual != channel:
                logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 2 FAILED after retry: select still shows '{actual}' instead of '{channel}' for {ticket_id} — aborting, nothing clicked.")
                return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 2 SUCCESS: Channel confirmed set to '{channel}'.")

        pg_btn = website_page.locator(f'#pgwdBtn{rid}')
        try:
            await pg_btn.wait_for(state="attached", timeout=5000)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: Approve PG button never appeared for {ticket_id}: {e}")
            return False

        button_enabled = False
        for _ in range(20):
            try:
                still_disabled = await pg_btn.evaluate("(b) => b.disabled")
            except Exception:
                still_disabled = True
            if not still_disabled:
                button_enabled = True
                break
            await asyncio.sleep(0.3)

        if not button_enabled:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 3 FAILED: Approve PG button still disabled after 6s for {ticket_id} — aborting, nothing clicked.")
            return False
        logger.info(f"  ✅ [WEB CLICK/{site_id}] Step 3 SUCCESS: Approve PG button enabled.")

        try:
            await pg_btn.click(force=True, timeout=5000)
            await asyncio.sleep(4.0)
        except Exception as e:
            logger.error(f"  ❌ [WEB CLICK/{site_id}] Step 4 FAILED: click Approve PG: {e}")
            return False

        logger.info(f"  🎉 [WEB CLICK/{site_id}] AUTO-APPROVE COMPLETE: {username} ({ticket_id}) | Channel: {channel}")
        return True

    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_browser_closed_error(e): raise
        logger.error(f"  ❌ [WEB CLICK/{site_id}] CRASH: {e}", exc_info=True)
        return False
    finally:
        is_approving_flag.clear(site_id)
        website_page_lock.release()

async def _scrape_tickets_inner_persikwin(website_page) -> list:
    return await _scrape_tickets_inner_mystic(website_page, "persikwin")
async def auto_approve_ticket_persikwin(*a, **k):
    return await auto_approve_ticket_mystic(*a, site_id="persikwin", **k)

async def auto_approve_ticket_longanwin(*a, **k): return await _approve_modal_site("longanwin", *a, **k)
async def auto_approve_ticket_tongkang(*a, **k):  return await _approve_modal_site("tongkang", *a, **k)

# ═══════════════ SCRAPER / APPROVER REGISTRY ═══════════════
# Registered here at the bottom, once every referenced function above is
# actually defined — doing this at module-top (before the functions exist)
# is what caused the original NameError-on-import crash.
SCRAPERS  = {
    "nngaming":    _scrape_tickets_inner_nngaming,
    "longanwin":   _scrape_tickets_inner_longanwin,
    "tongkang":    _scrape_tickets_inner_tongkang,
    "mystic":      _scrape_tickets_inner_mystic,
    "persikwin":   _scrape_tickets_inner_persikwin,
    "nekatwin":    _scrape_tickets_inner_nekatwin,
    "macantogel":  _scrape_tickets_inner_macantogel,
    "sepuh":       _scrape_tickets_inner_nngaming,  # Reuse nngaming scraper for sepuh
    "qqdewa":      _scrape_tickets_inner_nngaming,  # Placeholder - TODO: Create qqdewa scraper
    "script":      _scrape_tickets_inner_script,
}
APPROVERS = {
    "nngaming":    auto_approve_ticket_nngaming,
    "longanwin":   auto_approve_ticket_longanwin,
    "tongkang":    auto_approve_ticket_tongkang,
    "mystic":      auto_approve_ticket_mystic,
    "persikwin":   auto_approve_ticket_persikwin,
    "nekatwin":    auto_approve_ticket_nekatwin,   # placeholder — see function above
    "macantogel":  auto_approve_ticket_macantogel,
    "sepuh":       auto_approve_ticket_nngaming,   # Reuse nngaming approver for sepuh
    "qqdewa":      auto_approve_ticket_nngaming,   # Placeholder - TODO: Create qqdewa approver
}

# ═══════════════ SHARED SCRAPE FEED (scrape_hub.py) ═══════════════
# One scrape feeds BOTH this agent and Team Management (see scrape_hub.py).
# Optional: if scrape_hub.py is missing the agent runs exactly as before.
_scrape_hub = None
class _LiveModuleView:
    """Gives scrape_hub live access to this module's globals (run_pw, locks, flags...)."""
    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name)
try:
    _hub_dir = os.path.dirname(os.path.abspath(__file__))
    if _hub_dir not in sys.path:
        sys.path.insert(0, _hub_dir)
    import scrape_hub as _scrape_hub
    _scrape_hub.attach(_LiveModuleView())
    logger.info("📡 Shared scrape feed loaded (scrape_hub.py).")
except Exception as _hub_err:
    _scrape_hub = None
    logger.warning(f"📡 Shared scrape feed NOT loaded ({_hub_err}) — agent runs without it.")

def hub_set_monitored(sites):
    if _scrape_hub is not None:
        _scrape_hub.set_monitored(sites)

def hub_get_snapshot(site=None):
    if _scrape_hub is None:
        return {"server_time": time.time(), "hub_enabled": False, "error": "scrape_hub not loaded"}
    return _scrape_hub.get_snapshot(site)

if __name__ == "__main__":
    _ensure_playwright_loop_running()
    start_bot_background()
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        safe_shutdown("KeyboardInterrupt")