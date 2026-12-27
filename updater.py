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
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import zipfile
from datetime import datetime

# Fix SSL certificate verification issues in corporate/restricted environments
# This sets up a fallback SSL context that can be used when certificate verification fails
try:
    import certifi  # used by _open(); certificate checking stays ON
except ImportError:
    certifi = None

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
_last_apply = {}
_pending_full = False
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
    "rejected_tickets.json", "sent_tickets.json", "processed_tickets.txt",
    "processing_times_map.json", "withdrawal_monitoring.csv", "phone_ips.json",
    "transactions.db", "transactions.db-wal", "transactions.db-shm",
    "updater_settings.json", "master_updater_settings.json",
    "remote_config_settings.json", "users.json", "audit.log", "secret.key",
    "_apply_update.bat", "node_config.json", "master_config.json",
    "auth_data", "master_data", "config", "configs", "data", "data_files",
    "manual_transactions", "logs", "screenshots", "thumbnails", "backup",
    "archive", "bankup", "updates", "source", "sites", "__pycache__",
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
        if _pending_full:
            path += ".new"   # promoted by the restart script only after the files were really copied
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
        # Keep legacy config/version.json in sync so stale copies don't misreport version.
        if not _pending_full:
            cfg_version = os.path.join(_base_path(), "config", "version.json")
            if os.path.exists(cfg_version):
                cfg_tmp = cfg_version + ".tmp"
                with open(cfg_tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                os.replace(cfg_tmp, cfg_version)
        if (not _pending_full) and isinstance(_last_check, dict) and _last_check:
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
    ctx = None
    if certifi is not None:
        try:
            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            ctx = None
    try:
        if ctx is not None:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            # Last resort for restricted networks/proxies only.
            fallback = ssl.create_default_context()
            fallback.check_hostname = False
            fallback.verify_mode = ssl.CERT_NONE
            return urllib.request.urlopen(req, timeout=timeout, context=fallback)
        raise


def _nocache(url):
    """raw.githubusercontent.com caches files for minutes; a changing query string skips that cache."""
    if "raw.githubusercontent.com" in url:
        return url + ("&" if "?" in url else "?") + f"t={int(time.time())}"
    return url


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
        "code_available": False,
        "full_available": False,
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
        manifest = _fetch_json(_nocache(url), settings.get("github_token", ""))
        if not isinstance(manifest, dict):
            raise ValueError("version.json is not a JSON object")

        remote_version = str(manifest.get("version", "0.0.0"))
        code_url = _entry_url(manifest, "code") or _asset_url(settings, "code")
        # Full updates are only offered when the manifest explicitly lists a
        # full package. Never guess a release asset URL here: older/code-only
        # releases do not publish superagentv2-full.zip, which caused a raw 404.
        full_url = _entry_url(manifest, "full")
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
            "code_available": bool(code_url),
            "full_available": bool(full_url),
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
        # A single top-level folder is a wrapper ONLY if it is not one of the app's own folders;
        # a zip holding just "assets/" must keep its assets/ prefix or the files land in the wrong place.
        if os.path.isdir(only) and not os.path.isdir(os.path.join(_base_path(), entries[0])):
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

    entry_url = _entry_url(manifest, kind)
    if kind == "full":
        if not entry_url:
            raise RuntimeError(
                "Full update package is not available for this release "
                "(the update manifest has no 'full' entry). Use 'Update Now' "
                "for the code update, or publish superagentv2-full.zip and add "
                "it to version.json."
            )
        url = entry_url
    else:
        url = entry_url or _asset_url(settings, kind)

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
    timeout = 600 if kind == "full" else 180
    try:
        resp = _open(url, settings.get("github_token", ""), timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            filename = _url_filename(url) or kind
            raise RuntimeError(
                f"Update file not found on GitHub (404): {filename}. "
                "The release is missing this asset — publish it on the GitHub "
                "release or check the URL in version.json."
            ) from e
        raise RuntimeError(f"Could not download the {kind} update (HTTP {e.code}: {e.reason})") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach the update server: {e.reason}") from e
    with resp, open(zip_path, "wb") as out:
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


_VER_RE = re.compile(rb'\?v=[^"\'&\s>]*')


def _sha256_file(path, rel=""):
    """SHA-256 of a file. For .html the cache-buster (?v=...) is ignored so a re-stamped page still compares equal."""
    h = hashlib.sha256()
    if str(rel).lower().endswith(".html"):
        with open(path, "rb") as f:
            h.update(_VER_RE.sub(b"", f.read()))
        return h.hexdigest()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect_files(src_dir, rel_prefix=""):
    out = []
    for name in sorted(os.listdir(src_dir)):
        src = os.path.join(src_dir, name)
        rel = os.path.join(rel_prefix, name) if rel_prefix else name
        if _is_protected(rel):
            continue
        if os.path.isdir(src):
            out.extend(_collect_files(src, rel))
        else:
            out.append((src, rel.replace("\\", "/")))
    return out


def _bust_asset_versions(base, applied, log_fn=None):
    """The panel loads assets/panel.js?v=N and the server lets browsers cache them for a day.
    After files change, stamp a fresh ?v= into the pages so every browser fetches the new files."""
    if not any(r.startswith("assets/") or r.lower().endswith(".html") for r in applied):
        return []
    token = str(int(time.time()))
    pattern = re.compile(r'(assets/[A-Za-z0-9_\-./]+\.(?:js|css))\?v=[^"\'&\s>]*')
    touched = []
    for folder in (os.path.join(base, "ui"), base):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if not name.lower().endswith(".html"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, "r", encoding="utf-8", newline="") as f:
                    text = f.read()
                new = pattern.sub(lambda m: f"{m.group(1)}?v={token}", text)
                if new != text:
                    with open(path, "w", encoding="utf-8", newline="") as f:
                        f.write(new)
                    touched.append(os.path.relpath(path, base).replace("\\", "/"))
            except Exception as e:
                _log(log_fn, f"⚠️ Could not refresh asset version in {name}: {e}")
    if touched:
        _log(log_fn, f"🔄 Browser cache refreshed in: {', '.join(touched)}")
    return touched


def _prune_backups(keep=5):
    root = _updates_dir()
    try:
        dirs = sorted(
            [os.path.join(root, n) for n in os.listdir(root)
             if n.startswith("backup-") and os.path.isdir(os.path.join(root, n))],
            key=os.path.getmtime, reverse=True)
    except Exception:
        return
    for path in dirs[keep:]:
        shutil.rmtree(path, ignore_errors=True)


def apply_code_update(staging, log_fn=None):
    """Install a code package. Every file is copied atomically, VERIFIED by checksum, and backed up first;
    any failure rolls everything back and raises, so the version is never recorded for a half/no update."""
    global _last_apply
    if not os.path.isdir(staging):
        raise RuntimeError("Update staging folder is missing — download it first")
    base = _base_path()
    files = _collect_files(staging)
    if not files:
        raise RuntimeError("The update package contains no installable files "
                           "(empty zip, or everything in it is a protected file).")

    changed = []
    for src, rel in files:
        dst = os.path.join(base, rel)
        try:
            same = os.path.isfile(dst) and _sha256_file(src, rel) == _sha256_file(dst, rel)
        except Exception:
            same = False
        if not same:
            changed.append((src, rel))
    if not changed:
        raise RuntimeError(
            f"The update was downloaded but none of its {len(files)} file(s) differ from what is already "
            "installed. The release zip is identical to your current files — upload the NEW code-update.zip "
            "(and check its folder layout: it must mirror the install folders, e.g. wd_agent.py, assets/, ui/).")

    backup_root = os.path.join(_updates_dir(), "backup-" + time.strftime("%Y%m%d-%H%M%S"))
    done, tmp = [], None
    try:
        for src, rel in changed:
            dst = os.path.join(base, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            existed = os.path.isfile(dst)
            if existed:
                bdst = os.path.join(backup_root, rel)
                os.makedirs(os.path.dirname(bdst), exist_ok=True)
                shutil.copy2(dst, bdst)
            tmp = dst + ".updnew"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            tmp = None
            done.append((rel, existed))
            if _sha256_file(dst, rel) != _sha256_file(src, rel):
                raise RuntimeError(f"verification failed for {rel}")
    except Exception as e:
        if tmp:
            try: os.remove(tmp)
            except Exception: pass
        for rel, existed in reversed(done):
            dst = os.path.join(base, rel)
            try:
                if existed:
                    shutil.copy2(os.path.join(backup_root, rel), dst)
                else:
                    os.remove(dst)
            except Exception:
                pass
        _log(log_fn, f"❌ Code update rolled back: {e}")
        raise RuntimeError(f"Update NOT installed (rolled back to your previous files): {e}")

    applied = [rel for rel, _ in done]
    _log(log_fn, f"✅ Code update installed and verified: {len(applied)} file(s) changed, "
                 f"{len(files) - len(applied)} already identical")
    for rel in applied[:40]:
        _log(log_fn, f"   • {rel}")
    refreshed = _bust_asset_versions(base, applied, log_fn)
    _prune_backups()
    _last_apply = {"at": _now(), "install_dir": base, "changed": applied,
                   "identical": len(files) - len(applied), "pages_refreshed": refreshed,
                   "backup": backup_root}
    try:
        with open(os.path.join(_updates_dir(), "last_apply.json"), "w", encoding="utf-8") as f:
            json.dump(_last_apply, f, indent=2)
    except Exception:
        pass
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
    log_path = os.path.join(_updates_dir(), "last_full_update.log")
    fail_path = os.path.join(_updates_dir(), "last_full_update_FAILED.txt")
    ver_path = os.path.join(base, _local_version_file())
    ver_new = ver_path + ".new"
    for stale in (fail_path, ver_new):
        try:
            if os.path.exists(stale): os.remove(stale)
        except Exception:
            pass

    # The app was renamed (superagentv2.exe -> SuperAgent.exe). Start the exe
    # that matches the running executable first, then SuperAgent.exe, then any exe.
    new_exe = ""
    try:
        exe_entries = [n for n in os.listdir(staging_abs) if n.lower().endswith(".exe")]
        running_name = os.path.basename(exe).lower()
        same_name = [n for n in exe_entries if n.lower() == running_name]
        preferred = [n for n in exe_entries if n.lower() == f"{APP_NAME.lower()}.exe"]
        if same_name:
            new_exe = sorted(same_name)[0]
        elif preferred:
            new_exe = sorted(preferred)[0]
        elif exe_entries:
            new_exe = sorted(exe_entries)[0]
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
        f"robocopy \"{staging_abs}\" \"%~dp0.\" /E /IS /IT /R:15 /W:2{exclude} /NP /LOG:\"{log_path}\"\r\n"
        "set RC=%errorlevel%\r\n"
        f"if %RC% LSS 8 if exist \"{ver_new}\" move /y \"{ver_new}\" \"{ver_path}\" >nul\r\n"
        f"if %RC% GEQ 8 del /f /q \"{ver_new}\" >nul 2>nul\r\n"
        f"if %RC% GEQ 8 echo Full update FAILED - robocopy exit code %RC% - see last_full_update.log > \"{fail_path}\"\r\n"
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
    global _pending_full
    _pending_full = True   # record_installed_version() now writes version.json.new; the script promotes it only on success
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
        "last_apply": _last_apply,
        "frozen": bool(getattr(sys, "frozen", False)),
        "install_dir": _base_path(),
        "background_started": _started,
    }