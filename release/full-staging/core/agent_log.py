"""Forward new wd_agent.log entries into a server's log buffer.

The Agent (wd_agent.py) writes its own rotating log file. The web UIs only
poll their server's log buffer (/api/log, or the SSE feed), so agent activity
never showed up in the Activity Log tab. This tailer bridges that gap without
touching the UI: every new agent line is pushed through the server's own
logging function, prefixed with an "Agent" tag.
"""

import os
import sys
import threading
import time

_LEVEL_MAP = {
    "DEBUG": "debug",
    "INFO": "info",
    "WARNING": "warning",
    "WARN": "warning",
    "ERROR": "error",
    "CRITICAL": "error",
}

_started = set()
_started_lock = threading.Lock()


def _base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def agent_log_path() -> str:
    return os.path.join(_base_dir(), "data", "wd_agent_data", "wd_agent.log")


def start_agent_log_tailer(add_log, name: str = "default",
                           tag: str = "🤖 [Agent]", poll_seconds: float = 2.0) -> bool:
    """Start (at most once per `name`) a daemon thread that forwards new
    wd_agent.log lines to `add_log(msg, level)`.

    Tail starts at the current end of file so old history is not replayed.
    Returns True when a new tailer was started, False when already running.
    """
    with _started_lock:
        if name in _started:
            return False
        _started.add(name)

    path = agent_log_path()
    try:
        pos = os.path.getsize(path) if os.path.exists(path) else 0
    except OSError:
        pos = 0

    def _worker():
        nonlocal pos
        while True:
            time.sleep(poll_seconds)
            try:
                if not os.path.exists(path):
                    continue
                size = os.path.getsize(path)
                if size < pos:          # file rotated or truncated
                    pos = 0
                if size == pos:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for line in chunk.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split(" | ", 2)
                    if len(parts) == 3:
                        _ts, level, msg = parts
                    else:
                        level, msg = "INFO", line
                    level = _LEVEL_MAP.get(level.strip().upper(), "info")
                    msg = msg.strip()
                    if msg:
                        add_log(f"{tag} {msg}", level)
            except Exception:
                continue

    threading.Thread(target=_worker, name=f"agent-log-tailer-{name}", daemon=True).start()
    return True
