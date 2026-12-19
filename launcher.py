"""
launcher.py - entry point frozen into SuperAgent.exe. Replaces server.py.

Two roles in one file:

  SUPERVISOR (default, `SuperAgent.exe`)
      Starts the app in a child process and keeps it alive:
        - child exits with code 0  -> normal stop, supervisor exits too
        - child exits with code 3  -> RESTART requested (web panel / update) -> start again
        - child crashes (any other) -> restart after a short delay (backs off if it keeps crashing)
        - Ctrl+C                   -> graceful stop of the child, then exit

  CHILD (`SuperAgent.exe --child`)
      Loads Mpobot.py from the folder next to the exe and runs Mpobot.main().

All app .py files stay loose next to the exe, so after editing them you only
restart (or press Restart in the panel). Rebuild only for new pip packages or
when this file changes.
"""
import os
import sys
import time
import subprocess
import importlib.util
import traceback

RESTART_CODE = 3          # exit code the app uses to ask for a restart
FULL_UPDATE_CODE = 4      # exit code for full update - supervisor must exit so .exe can be replaced
SUPERVISOR_PROTOCOL = "2"  # passed to child; lets new Mpobot use FULL_UPDATE_CODE only on new exes
MIN_HEALTHY_SECS = 30     # a run shorter than this counts as a "fast crash"
MAX_FAST_CRASHES = 8      # give up after this many fast crashes in a row


def _base_path():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


BASE = _base_path()


def _bundle_hints():
    """Never called. PyInstaller reads these imports so the libraries the loose
    .py files need are packed inside the exe. If you add a NEW pip package to
    any loose file, add its import here and rebuild once."""
    import asyncio, atexit, base64, collections, concurrent.futures, copy, csv  # noqa
    import ctypes, datetime, difflib, functools, glob, hashlib, heapq, hmac  # noqa
    import importlib, importlib.util, ipaddress, json, logging, logging.handlers  # noqa
    import mimetypes, multiprocessing, os, platform, queue, random, re, secrets  # noqa
    import shutil, signal, socket, sqlite3, ssl, subprocess, tempfile, threading  # noqa
    import time, traceback, unicodedata, urllib.request, urllib.error, uuid  # noqa
    import webbrowser, zipfile, getpass, string, struct, textwrap  # noqa
    import http.server, http.client, email, xml.etree.ElementTree  # noqa
    try:
        import winreg  # noqa
    except Exception:
        pass
    import flask, flask_caching, flask_compress, flask_limiter, werkzeug  # noqa
    import jinja2, certifi, idna, charset_normalizer  # noqa
    import selenium, urllib3, uiautomator2, adbutils  # noqa
    import pandas, numpy, openpyxl, PIL, PIL.Image  # noqa
    import playwright, playwright.async_api  # noqa
    import cryptography  # noqa
    try:
        import psutil, requests, flask_cors  # noqa
    except Exception:
        pass


# ───────────────────────── CHILD: run the app ─────────────────────────
def run_child():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import multiprocessing
        multiprocessing.freeze_support()

    if BASE not in sys.path:
        sys.path.insert(0, BASE)

    mpobot_path = os.path.join(BASE, "Mpobot.py")
    if not os.path.isfile(mpobot_path):
        print(f"[LAUNCHER] Mpobot.py not found next to the exe: {mpobot_path}", flush=True)
        sys.exit(0)   # nothing to supervise -> stop, don't loop forever

    try:
        spec = importlib.util.spec_from_file_location("Mpobot", mpobot_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["Mpobot"] = module
        spec.loader.exec_module(module)
        module.main()
    except SystemExit:
        raise
    except Exception:
        print("[LAUNCHER] Mpobot crashed:", flush=True)
        traceback.print_exc()
        sys.exit(1)   # crash -> supervisor restarts it


# ───────────────────────── SUPERVISOR ─────────────────────────
def _child_cmd():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--child"]
    return [sys.executable, os.path.abspath(__file__), "--child"]


def _stop_child(proc, wait=20):
    """Graceful stop (Ctrl+C style), then terminate, then kill."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            import signal
            proc.send_signal(signal.CTRL_C_EVENT)
        else:
            proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=wait)
        return
    except Exception:
        pass
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_supervisor():
    print(f"[LAUNCHER] Supervisor started (base: {BASE})", flush=True)
    fast_crashes = 0
    run_no = 0
    while True:
        run_no += 1
        started = time.monotonic()
        print(f"[LAUNCHER] Starting app (run #{run_no})...", flush=True)
        try:
            child_env = os.environ.copy()
            child_env["SUPERVISOR_PROTOCOL"] = SUPERVISOR_PROTOCOL
            proc = subprocess.Popen(_child_cmd(), cwd=os.getcwd(), env=child_env)
        except Exception as e:
            print(f"[LAUNCHER] Could not start the app: {e}", flush=True)
            time.sleep(5)
            continue

        try:
            code = proc.wait()
        except KeyboardInterrupt:
            print("\n[LAUNCHER] Ctrl+C - stopping app...", flush=True)
            _stop_child(proc)
            print("[LAUNCHER] Stopped.", flush=True)
            return

        ran = time.monotonic() - started

        if code == 0:
            print("[LAUNCHER] App exited normally - stopping.", flush=True)
            return

        if code == FULL_UPDATE_CODE:
            print("[LAUNCHER] Full update pending - supervisor exiting so .exe can be replaced...", flush=True)
            return

        if code == RESTART_CODE:
            print("[LAUNCHER] Restart requested - starting again in 2s...", flush=True)
            fast_crashes = 0
            time.sleep(2)
            continue

        # crash
        if ran < MIN_HEALTHY_SECS:
            fast_crashes += 1
        else:
            fast_crashes = 0
        if fast_crashes >= MAX_FAST_CRASHES:
            print(f"[LAUNCHER] App crashed {fast_crashes} times in a row right after start (last code {code}). "
                  f"Giving up - fix the error above, then start SuperAgent.exe again.", flush=True)
            try:
                if sys.stdin and sys.stdin.isatty():
                    input("Press Enter to close...")
            except Exception:
                pass
            return
        delay = min(30, 3 * (fast_crashes or 1))
        print(f"[LAUNCHER] App crashed (code {code}, ran {ran:.0f}s) - restarting in {delay}s "
              f"(fast crashes: {fast_crashes}/{MAX_FAST_CRASHES})...", flush=True)
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            print("\n[LAUNCHER] Ctrl+C - exiting.", flush=True)
            return


def main():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import multiprocessing
        multiprocessing.freeze_support()
    if "--child" in sys.argv:
        run_child()
    else:
        run_supervisor()


if __name__ == "__main__":
    main()