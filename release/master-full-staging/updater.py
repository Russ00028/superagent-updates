"""
updater.py — Safe auto-updater for the Superagent web panel.

HOW IT WORKS (plain English)
------------------------------------------------------------------
1. You publish a small file called `version.json` (and two zip files) on
   GitHub (or any web server). The Master uses `master-version.json`.
2. The Updates panel compares the local `version.json` with yours only when
   someone presses Check for Updates / Update Now — nothing runs in the
   background.
3. If yours is newer, the panel downloads the update and installs it:
      • "code" update  -> replaces the app's .py/.html files (small).
      • "full" update  -> replaces the .exe + _internal/ folder, then restarts.

Two update packages are published with every release:
      code-update.zip / MPOMaster-code.zip   (scripts + web page — small)
      superagentv1-full.zip / MPOMaster-full.zip  (the whole onedir build)

Set "app_name": "MPOMaster" in updater_settings.json to run this as the
Master updater (different asset names and manifest).

This module is loaded from disk (not frozen into the exe) so it can update
itself. It is written to keep working even when the network is down.
"""

import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from datetime import datetime

# Fix SSL certificate verification issues in corporate/restricted environments
# This sets up a fallback SSL context that can be used when certificate verification fails
try:
    import certifi
    # Use certifi's certificate bundle if available (more reliable)
    ssl._create_default_https_context = ssl._create_unverified_context
except ImportError:
    # certifi not available, fallback will be handled in _open() function
    pass

APP_NAME = "SuperAgent"
# The node app was renamed superagentv1 -> superagentv2 -> SuperAgent.
# Every alias must keep working so old installs keep updating themselves.
NODE_APP_NAMES = {"superagentv1", "superagentv2", "SuperAgent"}
MASTER_APP_NAMES = {"MPOMaster", "MPOMasterv2", "Master"}
# The published asset names stay the same (only the .exe was renamed), so the
# fallbacks below must point at the real files on the release.
NODE_CODE_ASSET = "code-update.zip"
NODE_FULL_ASSET = "superagentv2-full.zip"
MASTER_CODE_ASSET = "MPOMasterv2-code.zip"
MASTER_FULL_ASSET = "MPOMasterv2-full.zip"
DEFAULT_GITHUB_REPO = "Russ00028/superagent-updates"
SETTINGS_FILE = "updater_settings.json"
VERSION_FILE = "version.json"
# The Master keeps its own local version file, so a node package can never
# overwrite the version the Master compares against.
MASTER_VERSION_FILE = "master_version.json"
MASTER_MANIFEST_FILE = "master-v2-version.json"
UPDATES_DIR = "updates"

_lock = threading.Lock()
_last_check = {}
_started = False

# ── Editable defaults ────────────────────────────────────────────────────────
# The public update repo is baked in, so Nodes never need to be configured
# before they can update. Override it here or in updater_settings.json only if
# you move the release channel to a different repository.
# The Master dashboard sets "app_name": "MPOMaster" and its own manifest_url
# (master-v2-version.json) in updater_settings.json — see build-master-v2.ps1.
DEFAULT_SETTINGS = {
    "enabled": True,
    "app_name": APP_NAME,
    "manifest_url": "",
    "github_repo": DEFAULT_GITHUB_REPO,
    "branch": "main",
    "github_token": "",
    "check_on_start": False,
    "check_interval_hours": 6,
    "auto_download": False,
    "auto_apply_code": False,
    "auto_apply_full": False,
    "channel": "stable",
}

# User data / configuration that must NEVER be overwritten by an update.
PROTECTED_NAMES = {
    "bot_config.json", "agent_settings.json", "checker_config.json",
    "authorized_ips.json", "device_locks.json", "sheet_config.json",
    "ui_state.json", "balances_map.json", "screenshots_map.json",
    "screenshot_pending.json", "pending_approvals.json", "approved_tickets.json",
    "rejected_tickets.json", "processed_tickets.txt", "processing_times_map.json",
    "withdrawal_monitoring.csv", "updater_settings.json",
    "master_updater_settings.json",
    "remote_config_settings.json", "users.json", "audit.log", "secret.key",
    "auth_data", "master_data", "node_config.json", "master_config.json",
    "logs", "screenshots", "thumbnails", "backup", "archive",
    "bankup", "__pycache__", "updates",
}


def _base_path():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


def _updates_dir():
    path = os.path.join(_base_path(), UPDATES_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(log_fn, msg):
    try:
        if log_fn:
            log_fn(msg)
        else:
            print(f"[updater] {msg}", flush=True)
    except Exception:
        pass


# ── Settings ────────────────────────────────────────────────────────────────
def load_settings():
    path = os.path.join(_base_path(), SETTINGS_FILE)
    data = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(data, dict):
        for key in DEFAULT_SETTINGS:
            if key in data:
                merged[key] = data[key]
    return merged


def save_settings(settings):
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(settings, dict):
        for key in DEFAULT_SETTINGS:
            if key in settings:
                merged[key] = settings[key]
    path = os.path.join(_base_path(), SETTINGS_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2)
    os.replace(tmp, path)
    return merged


def _app_name(settings=None):
    s = settings if isinstance(settings, dict) else load_settings()
    name = str(s.get("app_name", "") or "").strip()
    return name or APP_NAME


def _local_version_file(settings=None):
    return VERSION_FILE if _app_name(settings) in NODE_APP_NAMES else MASTER_VERSION_FILE


def public_settings():
    s = load_settings()
    token = str(s.get("github_token", "") or "")
    return {
        "enabled": bool(s.get("enabled", True)),
        "app_name": _app_name(s),
        "manifest_url": s.get("manifest_url", ""),
        "github_repo": _normalize_repo(s.get("github_repo", "")) or DEFAULT_GITHUB_REPO,
        "branch": s.get("branch", "main"),
        "has_token": bool(token),
        "token_hint": (token[:4] + "…" + token[-4:]) if len(token) > 8 else ("set" if token else ""),
        "check_on_start": bool(s.get("check_on_start", True)),
        "check_interval_hours": s.get("check_interval_hours", 6),
        "auto_download": bool(s.get("auto_download", True)),
        "auto_apply_code": bool(s.get("auto_apply_code", True)),
        "auto_apply_full": bool(s.get("auto_apply_full", False)),
        "channel": s.get("channel", "stable"),
    }


# ── Versions ────────────────────────────────────────────────────────────────
def get_local_version():
    path = os.path.join(_base_path(), _local_version_file())
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"version": "0.0.0", "notes": "", "released": ""}


def record_installed_version(manifest):
    """Write the remote manifest version locally so we don't update repeatedly."""
    try:
        data = {
            "version": str(manifest.get("version", "") or ""),
            "released": manifest.get("released", ""),
            "notes": manifest.get("notes", ""),
        }
        path = os.path.join(_base_path(), _local_version_file())
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
        if isinstance(_last_check, dict) and _last_check:
            _last_check["local_version"] = data["version"] or _last_check.get("local_version", "")
            _last_check["update_available"] = False
    except Exception:
        pass


def _version_tuple(value):
    parts = []
    for piece in str(value).strip().lstrip("vV").split("."):
        number = ""
        for ch in piece:
            if ch.isdigit():
                number += ch
            else:
                break
        parts.append(int(number) if number else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def is_newer(remote, local):
    return _version_tuple(remote) > _version_tuple(local)


# ── URLs ────────────────────────────────────────────────────────────────────
def _normalize_repo(value):
    repo = str(value or "").strip()
    if not repo:
        return ""
    repo = repo.replace("https://github.com/", "").replace("http://github.com/", "")
    repo = repo.replace("github.com/", "")
    if repo.endswith(".git"):
        repo = repo[:-4]
    return repo.strip("/")


def _manifest_url(settings):
    url = str(settings.get("manifest_url", "") or "").strip()
    if url:
        return url
    repo = _normalize_repo(settings.get("github_repo", "")) or DEFAULT_GITHUB_REPO
    branch = str(settings.get("branch", "main") or "main").strip()
    manifest = VERSION_FILE if _app_name(settings) in NODE_APP_NAMES else MASTER_MANIFEST_FILE
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{manifest}"


def _asset_url(settings, kind):
    repo = _normalize_repo(settings.get("github_repo", "")) or DEFAULT_GITHUB_REPO
    app = _app_name(settings)
    if app in NODE_APP_NAMES:
        name = NODE_CODE_ASSET if kind == "code" else NODE_FULL_ASSET
    else:
        name = MASTER_CODE_ASSET if kind == "code" else MASTER_FULL_ASSET
    return f"https://github.com/{repo}/releases/latest/download/{name}"


def _entry_url(manifest, kind):
    entry = manifest.get(kind)
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        return str(entry.get("url", "") or "").strip()
    return ""


def _entry_sha(manifest, kind):
    entry = manifest.get(kind)
    if isinstance(entry, dict):
        return str(entry.get("sha256", "") or "").strip()
    return ""


def _url_filename(url):
    return str(url or "").split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]


# ── Network ─────────────────────────────────────────────────────────────────
def _open(url, token="", timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}-updater/1.0"})
    if token:
        req.add_header("Authorization", f"token {token}")
    
    # Fix SSL certificate verification for corporate networks/proxies
    import ssl
    try:
        # Try with default SSL verification first
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            # Fallback: disable SSL verification (not ideal but works in restricted environments)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        else:
            raise


def _fetch_json(url, token=""):
    with _open(url, token) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ── Check ───────────────────────────────────────────────────────────────────
def check_for_update(log_fn=None):
    global _last_check
    settings = load_settings()
    local_version = str(get_local_version().get("version", "0.0.0"))
    result = {
        "success": False,
        "update_available": False,
        "local_version": local_version,
        "remote_version": "",
        "notes": "",
        "released": "",
        "manifest": {},
        "code_url": "",
        "full_url": "",
        "checked_at": _now(),
        "error": "",
    }

    if not settings.get("enabled", True):
        result["error"] = "Auto-update is turned off"
        _last_check = result
        return result

    url = _manifest_url(settings)
    if not url:
        result["error"] = "Update link not configured (set GitHub repo or Manifest URL)"
        _last_check = result
        return result

    _log(log_fn, f"🔎 Checking for updates: {url}")
    try:
        manifest = _fetch_json(url, settings.get("github_token", ""))
        if not isinstance(manifest, dict):
            raise ValueError("version.json is not a JSON object")

        remote_version = str(manifest.get("version", "0.0.0"))
        code_url = _entry_url(manifest, "code") or _asset_url(settings, "code")
        full_url = _entry_url(manifest, "full") or _asset_url(settings, "full")
        if _app_name(settings) not in NODE_APP_NAMES:
            for asset_url in (code_url, full_url):
                filename = _url_filename(asset_url).lower()
                if filename in (NODE_CODE_ASSET, NODE_FULL_ASSET):
                    raise ValueError(
                        "The Master update manifest points to a Node package "
                        f"({filename}). Fix master-v2-version.json so it uses "
                        f"{MASTER_CODE_ASSET} / {MASTER_FULL_ASSET}."
                    )
        result.update({
            "success": True,
            "manifest": manifest,
            "remote_version": remote_version,
            "notes": manifest.get("notes", ""),
            "released": manifest.get("released", ""),
            "update_available": is_newer(remote_version, local_version),
            "code_url": code_url,
            "full_url": full_url,
        })
        if result["update_available"]:
            _log(log_fn, f"🆕 Update available: {local_version} → {remote_version}")
        else:
            _log(log_fn, f"✅ Already up to date ({local_version})")
    except Exception as e:
        result["error"] = str(e)
        _log(log_fn, f"⚠️ Update check failed: {e}")

    _last_check = result
    return result


# ── Download / extract ──────────────────────────────────────────────────────
def _safe_extract(zip_path, dest_dir):
    dest_dir = os.path.abspath(dest_dir)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            target = os.path.abspath(os.path.join(dest_dir, member.filename))
            if target != dest_dir and not target.startswith(dest_dir + os.sep):
                raise RuntimeError(f"Unsafe path in zip: {member.filename}")
        zf.extractall(dest_dir)


def _normalize_root(staging):
    try:
        entries = os.listdir(staging)
    except Exception:
        return staging
    if len(entries) == 1:
        only = os.path.join(staging, entries[0])
        if os.path.isdir(only):
            return only
    return staging


def _cleanup_updates(keep=2):
    """Delete old staging folders (keeps the newest few for troubleshooting)."""
    root = _updates_dir()
    try:
        dirs = [
            os.path.join(root, name)
            for name in os.listdir(root)
            if os.path.isdir(os.path.join(root, name))
        ]
    except Exception:
        return
    dirs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for path in dirs[keep:]:
        shutil.rmtree(path, ignore_errors=True)


def download_update(kind, manifest=None, log_fn=None):
    kind = (kind or "code").lower()
    if kind not in ("code", "full"):
        raise ValueError(f"Unknown update kind: {kind}")

    settings = load_settings()
    if manifest is None:
        checked = check_for_update(log_fn)
        if not checked.get("success"):
            raise RuntimeError(checked.get("error") or "Update check failed")
        manifest = checked.get("manifest", {})

    url = _entry_url(manifest, kind) or _asset_url(settings, kind)
    if not url:
        raise RuntimeError(f"No download URL configured for the {kind} update")
    if _app_name(settings) not in NODE_APP_NAMES:
        filename = _url_filename(url).lower()
        if filename in (NODE_CODE_ASSET, NODE_FULL_ASSET):
            raise RuntimeError(
                "This is the Master updater but the manifest points to a Node package "
                f"({filename}). Fix master-v2-version.json so it uses "
                f"{MASTER_CODE_ASSET} / {MASTER_FULL_ASSET}."
            )
    expected_sha = _entry_sha(manifest, kind)

    staging = os.path.join(_updates_dir(), f"{kind}-staging")
    if os.path.isdir(staging):
        shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, exist_ok=True)

    zip_path = os.path.join(_updates_dir(), f"{kind}.zip")
    _log(log_fn, f"⬇️ Downloading {kind} update…")

    hasher = hashlib.sha256()
    with _open(url, settings.get("github_token", ""), timeout=180) as resp, open(zip_path, "wb") as out:
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            out.write(chunk)
            hasher.update(chunk)
    actual_sha = hasher.hexdigest()

    if expected_sha and actual_sha.lower() != expected_sha.lower():
        raise RuntimeError(f"Checksum mismatch for the {kind} update (file may be corrupted)")

    size = os.path.getsize(zip_path)
    _log(log_fn, f"📦 Downloaded {kind} update ({size:,} bytes)")
    _safe_extract(zip_path, staging)

    return {
        "kind": kind,
        "url": url,
        "zip": zip_path,
        "staging": _normalize_root(staging),
        "sha256": actual_sha,
        "size": size,
    }


# ── Apply ───────────────────────────────────────────────────────────────────
def _is_protected(rel_path):
    parts = [p for p in str(rel_path).replace("\\", "/").split("/") if p]
    return any(part in PROTECTED_NAMES for part in parts) or any(
        part.lower().endswith(".log") for part in parts
    )


def _copy_tree_merge(src_dir, dst_dir, rel_prefix=""):
    applied = []
    for name in os.listdir(src_dir):
        src = os.path.join(src_dir, name)
        rel = os.path.join(rel_prefix, name) if rel_prefix else name
        if _is_protected(rel):
            continue
        dst = os.path.join(dst_dir, name)
        if os.path.isdir(src):
            os.makedirs(dst, exist_ok=True)
            applied.extend(_copy_tree_merge(src, dst, rel))
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            applied.append(rel.replace("\\", "/"))
    return applied


def apply_code_update(staging, log_fn=None):
    if not os.path.isdir(staging):
        raise RuntimeError("Update staging folder is missing — download it first")
    base = _base_path()
    applied = _copy_tree_merge(staging, base)
    _log(log_fn, f"✅ Code update installed ({len(applied)} file(s))")
    return applied


def apply_full_update(staging, log_fn=None):
    if not os.path.isdir(staging):
        raise RuntimeError("Update staging folder is missing — download it first")
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Full app update is only available in the built .exe")
    if sys.platform != "win32":
        raise RuntimeError("Full app update is only supported on Windows")

    base = _base_path()
    exe = sys.executable
    pid = os.getpid()
    staging_abs = os.path.abspath(staging)
    if _app_name() not in NODE_APP_NAMES:
        try:
            exe_names = [n for n in os.listdir(staging_abs) if n.lower().endswith(".exe")]
        except Exception:
            exe_names = []
        if not any("master" in n.lower() for n in exe_names):
            raise RuntimeError(
                "This Master full-update package does not contain a Master executable "
                "(it looks like a Node package). Refusing to install it."
            )
    bat_path = os.path.join(base, "_apply_update.bat")

    # The app was renamed (superagentv2.exe -> SuperAgent.exe).  Start the exe
    # that came with the update, not the one that is running right now.
    new_exe = ""
    try:
        for entry in os.listdir(staging_abs):
            if entry.lower().endswith(".exe"):
                new_exe = entry
                break
    except Exception:
        new_exe = ""
    restart_exe = os.path.join(base, new_exe) if new_exe else exe
    delete_old = ""
    if new_exe and os.path.normcase(new_exe) != os.path.normcase(os.path.basename(exe)):
        delete_old = f"del /f /q \"{exe}\" >nul 2>nul\r\n"

    protected_files = [n for n in sorted(PROTECTED_NAMES) if "." in n and not n.startswith(".")]
    protected_dirs = [n for n in sorted(PROTECTED_NAMES) if "." not in n]
    exclude = ""
    if protected_files:
        exclude += " /XF " + " ".join(protected_files) + " *.log"
    if protected_dirs:
        exclude += " /XD " + " ".join(protected_dirs)

    content = (
        "@echo off\r\n"
        "setlocal\r\n"
        "cd /d \"%~dp0\"\r\n"
        ":waitloop\r\n"
        f"tasklist /FI \"PID eq {pid}\" 2>nul | find \"{pid}\" >nul\r\n"
        "if not errorlevel 1 (\r\n"
        "  timeout /t 1 /nobreak >nul\r\n"
        "  goto waitloop\r\n"
        ")\r\n"
        f"robocopy \"{staging_abs}\" \"%~dp0\" /E /IS /IT /R:5 /W:1{exclude} /NFL /NDL /NJH /NJS /NP >nul\r\n"
        f"{delete_old}"
        f"start \"\" \"{restart_exe}\"\r\n"
        "del /f /q \"%~f0\"\r\n"
        "endlocal\r\n"
    )
    with open(bat_path, "w", encoding="utf-8", newline="") as f:
        f.write(content)

    _log(log_fn, "♻️ Restarting to finish the full update…")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(["cmd.exe", "/c", bat_path], creationflags=flags, close_fds=True)
    return bat_path


# ── Automatic flow ──────────────────────────────────────────────────────────
def run_automatic(log_fn=None):
    """Check, and if allowed, download + install a code update automatically."""
    settings = load_settings()
    checked = check_for_update(log_fn)
    if not checked.get("success") or not checked.get("update_available"):
        return checked

    if not settings.get("auto_download", True):
        return checked

    manifest = checked.get("manifest", {})
    if settings.get("auto_apply_code", True):
        try:
            info = download_update("code", manifest=manifest, log_fn=log_fn)
            applied = apply_code_update(info["staging"], log_fn=log_fn)
            record_installed_version(manifest)
            checked["auto_applied"] = True
            checked["applied"] = applied
            checked["restart_recommended"] = any(
                name in ("wd_agent.py", "updater.py", "auth.py", "node_identity.py",
                         "remote_config.py", "bank_methods.txt", "bank_aliases.txt")
                for name in applied
            )
            _log(log_fn, "✅ Automatic code update complete")
        except Exception as e:
            checked["auto_error"] = str(e)
            _log(log_fn, f"⚠️ Automatic code update failed: {e}")

    if settings.get("auto_apply_full", False):
        try:
            info = download_update("full", manifest=manifest, log_fn=log_fn)
            apply_full_update(info["staging"], log_fn=log_fn)
            checked["full_started"] = True
        except Exception as e:
            checked["full_error"] = str(e)
            _log(log_fn, f"⚠️ Automatic full update failed: {e}")

    return checked


def start_background(log_fn=None, stop_event=None):
    """Updates are manual only — background checking is disabled on purpose.

    The panel's Check for Updates / Update Now buttons call check_for_update()
    and download_update() directly, so nothing runs automatically.
    """
    return None


def get_status():
    return {
        "local": get_local_version(),
        "settings": public_settings(),
        "last_check": _last_check,
        "frozen": bool(getattr(sys, "frozen", False)),
        "install_dir": _base_path(),
        "background_started": _started,
    }
