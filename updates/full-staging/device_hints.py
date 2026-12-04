"""Shared ticket -> device hint store.

wd_agent writes a hint after it selects the payout source on the website and
before it clicks Approve. Mpobot reads the hint so the payout is executed by the
exact device/bank slot whose account was selected.

The file lives next to phone_ips.json (cwd in dev, APPDATA when frozen) so both
programs always resolve the same path.
"""

import datetime
import json
import os
import sys
import threading

_LOCK = threading.RLock()
_FILENAME = "device_hints.json"


def _data_dir() -> str:
    if getattr(sys, "frozen", False):
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        data_dir = os.path.join(base, "MPOPLAY_AUTO_WD")
    else:
        data_dir = os.getcwd()
    try:
        os.makedirs(data_dir, exist_ok=True)
    except Exception:
        pass
    return data_dir


def _path() -> str:
    return os.path.join(_data_dir(), _FILENAME)


def _load() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    path = _path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass


def source_key(text: str) -> str:
    """Normalise a source label for equality checks across modules."""
    s = str(text or "").lower()
    s = s.replace("[", " ").replace("]", " ")
    for junk in ("new player", "newplayer", "new"):
        s = s.replace(junk, " ")
    return " ".join(s.split())


def set_hint(ticket_id: str, info: dict) -> bool:
    ticket_id = str(ticket_id or "").strip()
    if not ticket_id or not isinstance(info, dict):
        return False
    record = dict(info)
    record["created_at"] = datetime.datetime.now().isoformat()
    with _LOCK:
        data = _load()
        data[ticket_id] = record
        _save(data)
    return True


def get_hint(ticket_id: str, max_age_hours: float = 12):
    ticket_id = str(ticket_id or "").strip()
    if not ticket_id:
        return None
    with _LOCK:
        record = _load().get(ticket_id)
    if not isinstance(record, dict):
        return None
    if max_age_hours:
        try:
            created = datetime.datetime.fromisoformat(str(record.get("created_at") or ""))
            age_hours = (datetime.datetime.now() - created).total_seconds() / 3600.0
            if age_hours > float(max_age_hours):
                clear_hint(ticket_id)
                return None
        except Exception:
            pass
    return record


def clear_hint(ticket_id: str) -> None:
    ticket_id = str(ticket_id or "").strip()
    if not ticket_id:
        return
    with _LOCK:
        data = _load()
        if ticket_id in data:
            data.pop(ticket_id, None)
            _save(data)


def clear_hints(ticket_ids) -> None:
    ids = {str(t or "").strip() for t in (ticket_ids or []) if str(t or "").strip()}
    if not ids:
        return
    with _LOCK:
        data = _load()
        changed = False
        for ticket_id in ids:
            if ticket_id in data:
                data.pop(ticket_id, None)
                changed = True
        if changed:
            _save(data)


def get_all(max_age_hours: float = 12) -> dict:
    with _LOCK:
        data = _load()
    out = {}
    for ticket_id in list(data):
        record = get_hint(ticket_id, max_age_hours)
        if record:
            out[ticket_id] = record
    return out
