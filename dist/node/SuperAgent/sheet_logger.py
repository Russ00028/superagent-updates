"""
sheet_logger.py - sends every finished withdrawal to your Google Sheet (via Apps Script web app).
Free, no Google API / OAuth. Uses only the Python standard library.
Never blocks or crashes the bot: runs in a background thread, retries, and saves to a local
file (sheet_pending.jsonl) if the internet / Google is down, then re-sends later.

v4.0: - Config is loaded FRESH on every transaction (no caching) to prevent stale settings on retries.
      - Detailed logging for every step (before send, attempt N, response, decision).
      - Deduplication check before retrying pending items.
      - Improved pending queue cleanup and monitoring.
      - Health check on startup to validate sheet configuration.
      - Status is normalized ("Success ", "sukses", "berhasil", True ... all become "success"),
        and the raw status value is written to the bot log so you can see what the bot really sends.
"""
import json, os, threading, queue, time, urllib.request, urllib.error

_q = queue.Queue()
_started = False
_start_lock = threading.Lock()
_pending_stats = {"total_sent": 0, "total_failed": 0, "max_pending": 0}

_SUCCESS_WORDS = ("success", "sukses", "berhasil", "ok", "done", "complete", "true")


def _normalize_status(status):
    """Returns 'success' or 'failed'."""
    if status is True:
        return "success"
    st = str(status if status is not None else "").strip().lower()
    return "success" if st.startswith(_SUCCESS_WORDS) else "failed"


def _load_cfg(path):
    """Load config from disk FRESH every time (no caching to prevent stale settings on retries)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        return {}


def _int(v, default):
    try:
        return int(float(str(v).replace(",", "").strip()))
    except Exception:
        return default


def validate_connection(config_path, log=print):
    """Health check: validate sheet configuration on startup. Returns (ok, message)."""
    try:
        cfg = _load_cfg(config_path)
        if not cfg.get("web_app_url"):
            msg = "⚠️ Sheet URL not configured - check Settings > Google Sheet tab"
            return False, msg
        
        result = check_connection(cfg)
        if result.get("ok"):
            headers = result.get("headers", [])
            msg = f"✅ Google Sheet connection OK (found {len(headers)} bank columns in '{result.get('sheet', '?')}')"
            log(msg)
            return True, msg
        else:
            msg = f"❌ Sheet connection failed: {result.get('error', 'unknown error')}"
            log(msg)
            return False, msg
    except Exception as e:
        msg = f"❌ Sheet health check error: {e}"
        log(msg)
        return False, msg


def get_pending_status(config_path):
    """Return (pending_count, max_pending_ever, total_sent, total_failed)."""
    pending_file = os.path.join(os.path.dirname(config_path) or ".", "sheet_pending.jsonl")
    pending_count = 0
    if os.path.exists(pending_file):
        try:
            with open(pending_file, "r", encoding="utf-8") as f:
                pending_count = sum(1 for _ in f if _.strip())
        except Exception:
            pass
    return (pending_count, _pending_stats["max_pending"], 
            _pending_stats["total_sent"], _pending_stats["total_failed"])


def _post(url, payload, timeout=40, log=None):
    """POST to Google Apps Script with detailed logging."""
    try:
        if log:
            log(f"📤 Sheet sending: ticket={payload.get('ticket')} amount={payload.get('amount')} "
                f"column={payload.get('column')} to {url[:60]}...")
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            response = json.loads(r.read().decode("utf-8", "replace"))
            if log:
                log(f"📥 Sheet response: {response}")
            return response
    except urllib.error.HTTPError as e:
        if log:
            log(f"❌ Sheet HTTP error {e.code}: {e.reason}")
        raise
    except urllib.error.URLError as e:
        if log:
            log(f"❌ Sheet connection error: {e.reason}")
        raise
    except Exception as e:
        if log:
            log(f"❌ Sheet error: {e}")
        raise


def _worker(cfg_path, log):
    """Background worker: send items to sheet with retries and pending queue management."""
    pending_file = os.path.join(os.path.dirname(cfg_path) or ".", "sheet_pending.jsonl")
    while True:
        item = _q.get()
        try:
            cfg = _load_cfg(cfg_path)  # Fresh load every time
            ok = False
            ticket = item.get('ticket', '')
            
            if not cfg.get("enabled", False):
                log(f"⏭️ Sheet disabled (ticket={ticket}), skipping")
                ok = True
                _q.task_done()
                continue
                
            if not cfg.get("web_app_url"):
                log(f"⚠️ Sheet URL not configured (ticket={ticket}), will retry later")
                ok = False
            else:
                for attempt in range(1, 5):
                    try:
                        res = _post(cfg["web_app_url"], item, timeout=40, log=log)
                        if res.get("ok"):
                            log(f"✅ Sheet OK: ticket={ticket} status={item.get('status')} "
                                f"row={res.get('row')} col={res.get('column')}"
                                + (" (duplicate)" if res.get("duplicate") else ""))
                            _pending_stats["total_sent"] += 1
                            ok = True
                        elif res.get("duplicate"):
                            log(f"⏭️ Sheet duplicate (already logged): ticket={ticket}")
                            _pending_stats["total_sent"] += 1
                            ok = True
                        else:
                            error_msg = res.get('error', 'unknown error')
                            log(f"⚠️ Sheet rejected: ticket={ticket} error='{error_msg}'")
                            # Non-retriable errors (bad token, no column)
                            ok = error_msg.startswith(("bad token", "no column"))
                        break
                    except Exception as e:
                        log(f"⚠️ Sheet send attempt {attempt}/4 failed for ticket={ticket}: {e}")
                        if attempt < 4:
                            time.sleep(2 * attempt)  # exponential backoff: 2s, 4s, 6s, 8s
            
            if not ok:
                try:
                    with open(pending_file, "a", encoding="utf-8") as f:
                        f.write(json.dumps(item) + "\n")
                    _pending_stats["total_failed"] += 1
                    _update_pending_stats(pending_file, log)
                    log(f"💾 Saved ticket={ticket} to sheet_pending.jsonl (will retry on next start)")
                except Exception as e:
                    log(f"❌ Failed to save pending item: {e}")
        except Exception as e:
            log(f"❌ Worker error: {e}")
        finally:
            _q.task_done()


def _update_pending_stats(pending_file, log):
    """Track pending queue size and log warning if too many items pending."""
    try:
        if os.path.exists(pending_file):
            with open(pending_file, "r", encoding="utf-8") as f:
                count = sum(1 for _ in f if _.strip())
            _pending_stats["max_pending"] = max(_pending_stats["max_pending"], count)
            if count > 20:
                log(f"⚠️ WARNING: {count} items pending in sheet queue - check Google Sheets connection/token")
            elif count > 0:
                log(f"ℹ️ {count} items in pending queue (will retry on next bot start)")
    except Exception:
        pass


def _resend_pending(cfg_path, log=None):
    """On bot startup: resend pending items, skipping any that are already in the sheet."""
    pending_file = os.path.join(os.path.dirname(cfg_path) or ".", "sheet_pending.jsonl")
    if not os.path.exists(pending_file):
        return
    
    try:
        with open(pending_file, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f.readlines() if l.strip()]
        
        if not lines:
            os.remove(pending_file)
            return
        
        cfg = _load_cfg(cfg_path)
        if log:
            log(f"🔄 Checking {len(lines)} pending items for duplicates...")
        
        # Check which tickets already exist in the sheet (via Apps Script)
        duplicates = set()
        for item_line in lines:
            try:
                item = json.loads(item_line)
                ticket = item.get('ticket', '')
                if ticket and _ticket_exists_in_sheet(cfg["web_app_url"], ticket, cfg.get("token", ""), log):
                    duplicates.add(ticket)
            except Exception as e:
                if log:
                    log(f"⚠️ Error checking duplicate for item: {e}")
        
        # Keep only non-duplicate items
        new_lines = []
        for item_line in lines:
            try:
                item = json.loads(item_line)
                ticket = item.get('ticket', '')
                if ticket not in duplicates:
                    new_lines.append(item_line)
                    _q.put(item)
                elif log:
                    log(f"⏭️ Skipped duplicate ticket={ticket} (already in sheet)")
            except Exception:
                new_lines.append(item_line)  # Keep unparseable lines
        
        # Update pending file
        if new_lines:
            tmp = pending_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for l in new_lines:
                    f.write(l + "\n")
            os.replace(tmp, pending_file)
            if log:
                log(f"💾 Pending file updated: {len(new_lines)} items to retry (skipped {len(duplicates)} duplicates)")
        else:
            os.remove(pending_file)
            if log:
                log(f"✅ All pending items were duplicates - cleared sheet_pending.jsonl")
    except Exception as e:
        if log:
            log(f"⚠️ Error resending pending items: {e}")


def _ticket_exists_in_sheet(web_app_url, ticket, token, log=None):
    """Query Apps Script to check if ticket already exists in _BOTLOG."""
    try:
        payload = {"token": token, "action": "find_ticket", "ticket": ticket}
        res = _post(web_app_url, payload, timeout=10, log=None)  # silent check
        return res.get("found", False)
    except Exception as e:
        if log:
            log(f"⚠️ Could not check for duplicate ticket={ticket}: {e}")
        return False  # Assume not duplicate if we can't verify


def log_withdrawal(config_path, ticket, status, user, name, amount, device_label, device_name,
                   bank_type, message="", log=print, is_interbank=False,
                   is_ewallet=False, bank_name=""):
    """Call after a withdrawal finishes. status = 'success' or 'failed' (other spellings are normalized)."""
    global _started
    try:
        cfg = _load_cfg(config_path)  # Fresh load every time
        if not cfg.get("enabled", False) or not cfg.get("web_app_url"):
            return

        raw_status = status
        status = _normalize_status(status)
        if str(raw_status) != status:
            log(f"ℹ️ Sheet: status '{raw_status}' normalized to '{status}' (ticket={ticket})")

        device_key = f"{device_label}|{bank_type}"
        col_map = cfg.get("column_map", {})
        column = col_map.get(device_key) or col_map.get(f"{device_name}|{bank_type}") or ""
        if not column:
            log(f"⚠️ Sheet: no column_map entry for '{device_key}' - add it to sheet_config.json")
        fee = 0                                   # BIAYA row: only successful interbank / GoPay / LinkAja
        if status == "success":
            bl = str(bank_name or "").lower()
            if is_ewallet:
                if any(w in bl for w in ("gopay", "go-pay", "linkaja", "link aja")):
                    fee = max(0, _int(cfg.get("fee_ewallet", 1000), 1000))
                elif str(bank_type).strip().upper().startswith("BRI") and any(w in bl for w in ("dana", "ovo", "shopeepay", "shopee pay")):
                    fee = max(0, _int(cfg.get("fee_bri_ewallet", 250), 250))
                # DANA / OVO / ShopeePay from other banks, and Sakuku: no fee
            elif is_interbank:
                fee = max(0, _int(cfg.get("fee_interbank", 2500), 2500))
                if str(device_name).strip().lower().replace(" ", "") == "device1":
                    fee = max(0, _int(cfg.get("fee_device1", 6500), 6500))
            log(f"💸 Fee: {fee} (interbank={is_interbank}, ewallet={is_ewallet}, bank='{bank_name}', device='{device_name}')")
        item = {"token": cfg.get("token", ""), "ticket": str(ticket), "status": status, "fee": fee,
                "user": str(user or "").strip() or "-", "name": str(name or ""), "amount": str(amount),
                "device_key": device_key, "device_label": str(device_label), "column": column,
                "message": str(message or "")[:80],
                "settings": {"sheet_name": cfg.get("sheet_name", "WD"), "start_row": cfg.get("start_row", 21),
                             "default_staff": cfg.get("default_staff", "BOT"),
                             "success_negative": bool(cfg.get("success_negative", True)),
                             "failed_note": cfg.get("failed_note", "-{amount}-")}}
        with _start_lock:
            if not _started:
                _started = True
                threading.Thread(target=_worker, args=(config_path, log), daemon=True, name="sheet-writer").start()
                _resend_pending(config_path, log)
        # The fee travels inside the same request (item["fee"]). The Apps Script writes the BIAYA row
        # directly under the withdrawal row, only when the status is success, and never twice.
        _q.put(item)
    except Exception as e:
        try: log(f"⚠️ sheet_logger error: {e}")
        except Exception: pass


# ───────────── helpers for the bot's "Google Sheet" web page ─────────────
DEFAULT_CFG = {"enabled": False, "web_app_url": "", "token": "", "sheet_name": "WD",
               "start_row": 21, "default_staff": "BOT",
               "success_negative": True, "failed_note": "-{amount}-", "column_map": {},
               "fee_interbank": 2500, "fee_device1": 6500, "fee_ewallet": 1000, "fee_bri_ewallet": 250}


def read_config(path):
    cfg = dict(DEFAULT_CFG)
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if not isinstance(cfg.get("column_map"), dict):
        cfg["column_map"] = {}
    return cfg


def write_config(path, cfg):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def check_connection(cfg):
    """Asks the Apps Script to check the tab + token and list the bank columns. Writes nothing."""
    if not cfg.get("web_app_url"):
        return {"ok": False, "error": "Web App URL is empty"}
    try:
        return _post(cfg["web_app_url"], {"token": cfg.get("token", ""), "action": "check",
                     "settings": {"sheet_name": cfg.get("sheet_name", "WD"), "start_row": cfg.get("start_row", 21),
                                  "default_staff": cfg.get("default_staff", "BOT"),
                                  "success_negative": bool(cfg.get("success_negative", True)),
                                  "failed_note": cfg.get("failed_note", "-{amount}-")}}, timeout=40)
    except urllib.error.HTTPError as e:
        hint = " - in Apps Script set 'Who has access' to Anyone and redeploy (New version)." if e.code in (401, 403) else ""
        return {"ok": False, "error": f"HTTP {e.code}{hint}"}
    except Exception as e:
        return {"ok": False, "error": f"Could not reach Google: {e}"}


if __name__ == "__main__":      # python sheet_logger.py  -> sends one TEST row
    here = os.path.dirname(os.path.abspath(__file__))
    cfg_path = os.path.join(here, "sheet_config.json")
    log_withdrawal(cfg_path, f"TEST{int(time.time())}", "success", "testuser", "TEST NAME", "60000",
                   "TEST", "Device1", "BNI")
    _q.join()