"""
sheet_logger.py - sends every finished withdrawal to your Google Sheet (via Apps Script web app).
Free, no Google API / OAuth. Uses only the Python standard library.
Never blocks or crashes the bot: runs in a background thread, retries, and saves to a local
file (sheet_pending.jsonl) if the internet / Google is down, then re-sends later.

v3.1: status is normalized ("Success ", "sukses", "berhasil", True ... all become "success"),
      and the raw status value is written to the bot log so you can see what the bot really sends.
"""
import json, os, threading, queue, time, urllib.request, urllib.error

_q = queue.Queue()
_started = False
_start_lock = threading.Lock()
_cfg_cache = {"path": None, "mtime": 0, "data": {}}

_SUCCESS_WORDS = ("success", "sukses", "berhasil", "ok", "done", "complete", "true")


def _normalize_status(status):
    """Returns 'success' or 'failed'."""
    if status is True:
        return "success"
    st = str(status if status is not None else "").strip().lower()
    return "success" if st.startswith(_SUCCESS_WORDS) else "failed"


def _load_cfg(path):
    try:
        mt = os.path.getmtime(path)
        if _cfg_cache["path"] != path or _cfg_cache["mtime"] != mt:
            with open(path, "r", encoding="utf-8") as f:
                _cfg_cache.update(path=path, mtime=mt, data=json.load(f))
        return _cfg_cache["data"]
    except Exception:
        return {}


def _int(v, default):
    try:
        return int(float(str(v).replace(",", "").strip()))
    except Exception:
        return default


def _post(url, payload, timeout=40):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:      # follows Google's redirect
        return json.loads(r.read().decode("utf-8", "replace"))


def _worker(cfg_path, log):
    pending_file = os.path.join(os.path.dirname(cfg_path) or ".", "sheet_pending.jsonl")
    while True:
        item = _q.get()
        cfg = _load_cfg(cfg_path)
        ok = False
        for attempt in range(4):
            try:
                res = _post(cfg["web_app_url"], item)
                if res.get("ok"):
                    log(f"📊 Sheet OK ticket={item.get('ticket')} status={item.get('status')} "
                        f"row={res.get('row')} col={res.get('column')}"
                        + (" (duplicate ignored)" if res.get("duplicate") else ""))
                    ok = True
                else:
                    log(f"⚠️ Sheet rejected ticket={item.get('ticket')}: {res.get('error')}")
                    ok = True if res.get("error", "").startswith(("bad token", "no column")) else False
                break
            except Exception as e:
                log(f"⚠️ Sheet send attempt {attempt+1}/4 failed: {e}")
                time.sleep(2 * (attempt + 1))
        if not ok:
            try:
                with open(pending_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(item) + "\n")
                log(f"💾 Saved ticket={item.get('ticket')} to sheet_pending.jsonl (will retry on next start)")
            except Exception:
                pass
        _q.task_done()


def _resend_pending(cfg_path):
    pending_file = os.path.join(os.path.dirname(cfg_path) or ".", "sheet_pending.jsonl")
    if not os.path.exists(pending_file):
        return
    try:
        with open(pending_file, "r", encoding="utf-8") as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        os.remove(pending_file)
        for l in lines:
            _q.put(json.loads(l))
    except Exception:
        pass


def log_withdrawal(config_path, ticket, status, user, name, amount, device_label, device_name,
                   bank_type, message="", log=print, is_interbank=False,
                   is_ewallet=False, bank_name="", device1_flow=False):
    """Call after a withdrawal finishes. status = 'success' or 'failed' (other spellings are normalized)."""
    global _started
    try:
        cfg = _load_cfg(config_path)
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
                # Device 1, or a Device 2-6 BCA that is set to "use Device1 interbank flow" -> Device 1 fee
                if device1_flow or str(device_name).strip().lower().replace(" ", "") == "device1":
                    fee = max(0, _int(cfg.get("fee_device1", 6500), 6500))
            log(f"💸 Fee check: fee={fee} interbank={is_interbank} ewallet={is_ewallet} bank='{bank_name}' device='{device_name}' dev1_flow={device1_flow}")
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
                _resend_pending(config_path)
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
    _cfg_cache["mtime"] = 0          # force reload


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