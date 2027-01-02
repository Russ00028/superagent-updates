import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime

try:
    import certifi
except ImportError:
    certifi = None

OFFICIAL_MANIFEST_URL = "https://raw.githubusercontent.com/Russ00028/superagent-updates/main/version.json"
HELPER_NAME = "LegacyBootstrap.exe"
BOOTSTRAP_MARKER = "/api/master/legacy/bootstrap/"
VERSION_FILES = {"version.json", "master_version.json", "version.json.new", "master_version.json.new"}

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
    "_apply_update.bat", "_restart_app.bat", "node_config.json", "master_config.json",
    "auth_data", "master_data", "config", "configs", "data", "data_files",
    "manual_transactions", "logs", "screenshots", "thumbnails", "backup",
    "archive", "bankup", "updates", "source", "sites", "__pycache__",
}


def _base_path():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _log(base, message):
    try:
        updates = os.path.join(base, "updates")
        os.makedirs(updates, exist_ok=True)
        with open(os.path.join(updates, "legacy_bootstrap.log"), "a", encoding="utf-8") as f:
            f.write(f"[{_now()}] {message}\n")
    except Exception:
        pass


def _set_status(base, state, **fields):
    data = {"state": state, "updated_at": _now()}
    data.update(fields)
    try:
        _write_json(os.path.join(base, "updates", "legacy_bootstrap_status.json"), data)
    except Exception:
        pass


def _open_url(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "SuperAgent-LegacyBootstrap/1.0"})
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
            fallback = ssl.create_default_context()
            fallback.check_hostname = False
            fallback.verify_mode = ssl.CERT_NONE
            return urllib.request.urlopen(req, timeout=timeout, context=fallback)
        raise


def _fetch_manifest(url=None):
    target = (url or OFFICIAL_MANIFEST_URL).strip()
    if "raw.githubusercontent.com" in target:
        target += ("&" if "?" in target else "?") + f"t={int(time.time())}"
    with _open_url(target, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("Update manifest is not a JSON object")
    return data


def _full_entry(manifest):
    entry = manifest.get("full") if isinstance(manifest, dict) else None
    if isinstance(entry, str):
        url, sha = entry.strip(), ""
    elif isinstance(entry, dict):
        url = str(entry.get("url") or "").strip()
        sha = str(entry.get("sha256") or "").strip()
    else:
        url, sha = "", ""
    if not url:
        raise RuntimeError("The official manifest has no full update package URL")
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise RuntimeError("The official manifest has no version")
    return url, sha, version


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_extract(zip_path, dest_dir):
    dest_dir = os.path.abspath(dest_dir)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            target = os.path.abspath(os.path.join(dest_dir, member.filename))
            if target != dest_dir and not target.startswith(dest_dir + os.sep):
                raise RuntimeError(f"Unsafe path in zip: {member.filename}")
        zf.extractall(dest_dir)


def _download_file(url, dest, base):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    try:
        with _open_url(url, timeout=600) as resp, open(tmp, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_report = 0
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if done - last_report >= 5 * 1024 * 1024:
                    last_report = done
                    _log(base, f"downloading {done // (1024 * 1024)} MB"
                              + (f" / {total // (1024 * 1024)} MB" if total else ""))
        os.replace(tmp, dest)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def _is_protected(rel):
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    return any(p in PROTECTED_NAMES for p in parts) or any(p.lower().endswith(".log") for p in parts)


def _collect_install_files(staging):
    out = []
    for root, dirs, files in os.walk(staging):
        dirs[:] = sorted(d for d in dirs if d not in PROTECTED_NAMES)
        for name in sorted(files):
            src = os.path.join(root, name)
            rel = os.path.relpath(src, staging).replace("\\", "/")
            if rel in VERSION_FILES or _is_protected(rel):
                continue
            if "/" not in rel and name.lower() == HELPER_NAME.lower():
                continue
            out.append((src, rel))
    return out


def _reset_bootstrap_settings(base):
    path = os.path.join(base, "updater_settings.json")
    data = _read_json(path)
    if not isinstance(data, dict):
        return
    manifest = str(data.get("manifest_url") or "")
    if BOOTSTRAP_MARKER in manifest or "127.0.0.1" in manifest and "legacy" in manifest:
        data["manifest_url"] = ""
        try:
            _write_json(path, data)
        except Exception:
            pass


def _cleanup_stale(base):
    for name in ("version.json.new", "master_version.json.new", "_apply_update.bat",
                 "_restart_app.bat", "legacy_bootstrap_token.txt"):
        try:
            path = os.path.join(base, name)
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def _wait_for_app_exit(base, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        busy = False
        try:
            names = [n for n in os.listdir(base) if n.lower().endswith(".exe")
                     and n.lower() != HELPER_NAME.lower()]
        except Exception:
            names = []
        for name in names:
            path = os.path.join(base, name)
            try:
                fd = os.open(path, os.O_RDWR)
                os.close(fd)
            except PermissionError:
                busy = True
            except OSError:
                pass
        if not busy:
            time.sleep(1.0)
            return True
        time.sleep(0.5)
    return False


def _install_staging(base, staging, version, released="", notes="", log_fn=None):
    files = _collect_install_files(staging)
    if not files:
        raise RuntimeError("The full update package contains no installable files")
    installed = []
    for src, rel in files:
        dst = os.path.join(base, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".lbnew"
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        installed.append(rel)
        if log_fn and len(installed) % 100 == 0:
            log_fn(f"installed {len(installed)} / {len(files)} files")
    local = {
        "version": str(version),
        "released": str(released or ""),
        "notes": str(notes or ""),
        "full_version": str(version),
    }
    _write_json(os.path.join(base, "version.json"), local)
    cfg_dir = os.path.join(base, "config")
    if os.path.isdir(cfg_dir):
        _write_json(os.path.join(cfg_dir, "version.json"), local)
    try:
        _write_json(os.path.join(base, "updates", "last_apply.json"), {
            "at": _now(), "changed": installed, "source": "legacy-bootstrap",
            "already_current": False,
        })
    except Exception:
        pass
    return installed


def _choose_app_exe(base):
    candidates = []
    try:
        candidates = [n for n in os.listdir(base) if n.lower().endswith(".exe")
                      and n.lower() != HELPER_NAME.lower()]
    except Exception:
        candidates = []
    preferred = ["superagent.exe", "superagentv2.exe", "superagentv1.exe"]
    for want in preferred:
        for name in candidates:
            if name.lower() == want:
                return os.path.join(base, name)
    return os.path.join(base, sorted(candidates)[0]) if candidates else ""


def _start_app(base):
    exe = _choose_app_exe(base)
    if not exe or not os.path.isfile(exe):
        return False
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen([exe], cwd=base, close_fds=True, creationflags=flags)
        return True
    except Exception:
        return False


def _schedule_self_delete(base):
    helper = os.path.join(base, HELPER_NAME)
    if not os.path.isfile(helper):
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", f'timeout /t 3 /nobreak >nul & del /f /q "{helper}"'],
            cwd=base, close_fds=True, creationflags=flags,
        )
    except Exception:
        pass


def _install_work_dir(base):
    return os.path.join(base, "updates", "legacy-bootstrap")


def run(base=None):
    base = os.path.abspath(base or _base_path())
    work = _install_work_dir(base)
    os.makedirs(work, exist_ok=True)
    _log(base, "legacy bootstrap started")
    _set_status(base, "preparing")
    _reset_bootstrap_settings(base)
    _cleanup_stale(base)
    last_error = ""
    attempts = 6
    for attempt in range(1, attempts + 1):
        try:
            _set_status(base, "checking", attempt=attempt)
            manifest = _fetch_manifest()
            url, sha, version = _full_entry(manifest)
            zip_path = os.path.join(work, "full.zip")
            staging = os.path.join(work, "staging")
            if os.path.isdir(staging):
                shutil.rmtree(staging, ignore_errors=True)
            os.makedirs(staging, exist_ok=True)
            _set_status(base, "downloading", attempt=attempt, version=version)
            _log(base, f"downloading official full package v{version}")
            _download_file(url, zip_path, base)
            if sha and _sha256_file(zip_path).lower() != sha.lower():
                raise RuntimeError("Checksum mismatch for the official full package")
            _safe_extract(zip_path, staging)
            _log(base, f"extracted {version}; waiting for old app to exit")
            _set_status(base, "waiting", version=version)
            app_exe = _choose_app_exe(base)
            if not app_exe:
                time.sleep(3.0)
            _wait_for_app_exit(base, timeout=90)
            _set_status(base, "applying", version=version)
            installed = _install_staging(
                base, staging, version,
                released=str(manifest.get("released") or ""),
                notes=str(manifest.get("notes") or ""),
                log_fn=lambda msg: _log(base, msg),
            )
            _cleanup_stale(base)
            _set_status(base, "done", version=version, installed_files=len(installed))
            _log(base, f"installed v{version} ({len(installed)} files); starting app")
            _start_app(base)
            _schedule_self_delete(base)
            return 0
        except Exception as e:
            last_error = str(e)
            _log(base, f"attempt {attempt} failed: {last_error}")
            _set_status(base, "retrying" if attempt < attempts else "error",
                        attempt=attempt, error=last_error)
            if attempt < attempts:
                time.sleep(min(15, 2 * attempt))
    fallback = _start_app(base)
    _log(base, f"bootstrap failed; fallback app started={fallback}: {last_error}")
    return 1


def main():
    sys.exit(run())


if __name__ == "__main__":
    main()
