"""
╔══════════════════════════════════════════════════════════════════════════════╗
║          REMOTE CONFIG SYNC — GitHub Raw File Updater                       ║
║  Pulls bot_config.json, bank_methods.txt, bank_aliases.txt from GitHub      ║
║  Updates are MANUAL only — triggered by button click on the web panel       ║
╚══════════════════════════════════════════════════════════════════════════════╝

HOW TO SET UP (one-time):
  1. Create a FREE GitHub account at https://github.com
  2. Create a NEW PRIVATE (or public) repository, e.g. "mpobot-config"
  3. Upload these files to the repo:
       - bot_config.json
       - bank_methods.txt
       - bank_aliases.txt
  4. Get the Raw URL for each file:
       Open the file on GitHub → click "Raw" → copy the URL
       Example: https://raw.githubusercontent.com/YOUR_USERNAME/mpobot-config/main/bot_config.json
  5. Edit REMOTE_CONFIG_URLS below with your actual URLs
  6. If repo is PRIVATE, generate a Personal Access Token:
       GitHub → Settings → Developer Settings → Personal Access Tokens → Tokens (classic)
       → Generate new token → check "repo" scope → copy token
       Paste it in GITHUB_TOKEN below
  7. Push this updated remote_config.py to your repo too
  8. Done! Click "🔄 Sync Config" in the web panel to update all PCs instantly.
"""

import json
import os
import shutil
import datetime
import threading

try:
    import urllib.request as _urllib_request
    URLLIB_AVAILABLE = True
except ImportError:
    URLLIB_AVAILABLE = False

# ══════════════════════════════════════════════════════════════════════════════
# ✏️  EDIT THESE — put your GitHub Raw URLs here
# ══════════════════════════════════════════════════════════════════════════════

# Your GitHub Personal Access Token (leave empty "" for public repos)
GITHUB_TOKEN = ""

# Raw file URLs from your GitHub repo
# Format: https://raw.githubusercontent.com/USERNAME/REPO/BRANCH/FILENAME
REMOTE_CONFIG_URLS = {
    "bot_config.json":    "",   # e.g. "https://raw.githubusercontent.com/john/mpobot-config/main/bot_config.json"
    "bank_methods.txt":   "",   # e.g. "https://raw.githubusercontent.com/john/mpobot-config/main/bank_methods.txt"
    "bank_aliases.txt":   "",   # e.g. "https://raw.githubusercontent.com/john/mpobot-config/main/bank_aliases.txt"
}

# ══════════════════════════════════════════════════════════════════════════════
# INTERNAL CONFIG — no need to edit below
# ══════════════════════════════════════════════════════════════════════════════

REMOTE_CFG_FILE = "remote_config_settings.json"   # stores your URLs so you can also edit via web panel
_sync_lock = threading.Lock()


def _safe_print(msg: str) -> None:
    """Print safely on Windows terminals that don't support Unicode/emoji."""
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        safe = msg.encode('ascii', errors='replace').decode('ascii')
        print(safe, flush=True)


def _get_base_path() -> str:
    """Get the directory where Mpobot.py / the exe lives."""
    import sys
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        # When imported by Mpobot.py, __file__ refers to remote_config.py
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


def load_settings() -> dict:
    """Load remote config settings (URLs + token) from remote_config_settings.json."""
    path = os.path.join(_get_base_path(), REMOTE_CFG_FILE)
    defaults = {
        "github_token": GITHUB_TOKEN,
        "urls": dict(REMOTE_CONFIG_URLS),
    }
    if not os.path.exists(path):
        return defaults
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Merge with defaults so new keys always appear
        merged = dict(defaults)
        if "github_token" in data:
            merged["github_token"] = data["github_token"]
        if "urls" in data and isinstance(data["urls"], dict):
            for k in defaults["urls"]:
                if k in data["urls"]:
                    merged["urls"][k] = data["urls"][k]
        return merged
    except Exception as e:
        _safe_print(f"[RemoteCfg] WARNING: Failed to load settings: {e}")
        return defaults


def save_settings(settings: dict) -> None:
    """Save updated URLs/token to remote_config_settings.json."""
    path = os.path.join(_get_base_path(), REMOTE_CFG_FILE)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        _safe_print(f"[RemoteCfg] Settings saved to {path}")
    except Exception as e:
        _safe_print(f"[RemoteCfg] ERROR: Failed to save settings: {e}")


def _fetch_url(url: str, token: str = "") -> bytes:
    """Download raw bytes from a URL. Supports GitHub token for private repos."""
    if not url or not url.startswith("http"):
        raise ValueError(f"Invalid URL: {url!r}")
    req = _urllib_request.Request(url)
    req.add_header("User-Agent", "MpoBotRemoteConfig/1.0")
    if token:
        req.add_header("Authorization", f"token {token}")
    with _urllib_request.urlopen(req, timeout=15) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} for {url}")
        return resp.read()


def _backup_file(filepath: str) -> str:
    """Create a timestamped backup of a file before overwriting it."""
    if not os.path.exists(filepath):
        return ""
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = os.path.join(os.path.dirname(filepath), "backup")
    os.makedirs(backup_dir, exist_ok=True)
    basename = os.path.basename(filepath)
    backup_path = os.path.join(backup_dir, f"{basename}.bak_{ts}")
    shutil.copy2(filepath, backup_path)
    return backup_path


def sync_all(log_fn=None) -> dict:
    """
    Pull all configured remote files and overwrite local copies.
    Returns a result dict:
      {
        "success": True/False,
        "updated": ["bot_config.json", ...],
        "skipped": ["bank_aliases.txt", ...],   # URL not set
        "errors":  {"bank_methods.txt": "HTTP 404"},
        "timestamp": "2026-11-06 12:34:56",
      }
    """
    def _log(msg):
        _safe_print(f"[RemoteCfg] {msg}")
        if log_fn:
            log_fn(msg)

    with _sync_lock:
        settings = load_settings()
        token = settings.get("github_token", "")
        urls = settings.get("urls", {})

        result = {
            "success": False,
            "updated": [],
            "skipped": [],
            "errors": {},
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        base = _get_base_path()
        any_error = False

        for filename, url in urls.items():
            if not url or not url.strip():
                _log(f"⏭️  Skipped {filename} — URL not configured")
                result["skipped"].append(filename)
                continue

            _log(f"⬇️  Fetching {filename} from GitHub...")
            try:
                raw_bytes = _fetch_url(url.strip(), token)

                # Validate JSON files before saving
                if filename.endswith(".json"):
                    try:
                        json.loads(raw_bytes.decode("utf-8"))
                    except json.JSONDecodeError as je:
                        raise ValueError(f"Invalid JSON received: {je}")

                local_path = os.path.join(base, filename)
                if filename.endswith(".json"):
                    config_dir = os.path.join(base, "config")
                    os.makedirs(config_dir, exist_ok=True)
                    local_path = os.path.join(config_dir, filename)

                # Backup existing file
                backup = _backup_file(local_path)
                if backup:
                    _log(f"   📦 Backed up old {filename} → backup/{os.path.basename(backup)}")

                # Write new file atomically
                tmp_path = local_path + ".tmp"
                with open(tmp_path, "wb") as f:
                    f.write(raw_bytes)
                os.replace(tmp_path, local_path)

                _log(f"   ✅ Updated {filename} ({len(raw_bytes):,} bytes)")
                result["updated"].append(filename)

            except Exception as e:
                _log(f"   ❌ Failed to update {filename}: {e}")
                result["errors"][filename] = str(e)
                any_error = True

        result["success"] = not any_error and len(result["updated"]) > 0

        if result["updated"]:
            _log(f"🎉 Sync complete — updated: {', '.join(result['updated'])}")
        else:
            _log("⚠️ Sync finished but no files were updated.")

        return result


def get_status() -> dict:
    """Return current settings (without exposing the full token) for the web panel."""
    settings = load_settings()
    token = settings.get("github_token", "")
    return {
        "configured": bool(token or any(v for v in settings.get("urls", {}).values())),
        "has_token": bool(token),
        "token_hint": f"{token[:4]}…{token[-4:]}" if len(token) > 8 else ("set" if token else ""),
        "urls": settings.get("urls", {}),
        "files": list(settings.get("urls", {}).keys()),
    }
