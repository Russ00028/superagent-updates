# bca_bank.py - BCA Mobile Automation (Full Rewrite v6 - adds NAME VERIFICATION)
#
# ⚡ THIS FILE IS BASED ON THE v5 "IDENTICAL TO BCA_BANK2" VERSION, PLUS:
#   • Beneficiary NAME VERIFICATION (regex XML parse + fuzzy match), ported
#     from the reference file, is now run BEFORE the flow proceeds past the
#     account-number step — same placement/behavior as the reference file.
#   • Class name is BCABank (Device 1 mapping in Mpobot.py)
#   • Interbank flow SKIPS the "Transaction Purpose" step (S9) —
#     Device 1's BCA app does NOT show that screen.
#
# KEY SPEED & RELIABILITY FEATURES (same as BCABank2):
#   1. HOME-MENU PARKING: Device stays on the home screen ("Transfer" visible,
#      NOT clicked) between tickets — never left sitting inside BCA Account /
#      Virtual Account / Other Banks submenu.
#   2. AUTO-RELOGIN (SOFT REFRESH): Pull-down refresh on home screen catches
#      silent logouts instantly without restarting the app.
#   3. FAST-PATH LOGIN: Skips app restart if already on home menu ("Transfer" visible).
#   4. ZERO-CASCADING DELAYS: .exists(timeout=0) inside click strategies.
#   5. KEYBOARD DISMISS: Auto-hides soft keyboard before clicking "Continue".
#   6. CHAINED ADB KEYEVENTS: Interbank TAB/ENTER in a single shell call.
#   7. BALANCE SCRAPING: Auto-clicks eye icon, scrapes revealed balance, and saves
#      screenshot to dedicated 'Bscreenshots' subfolder for Web Panel auditing.
#   8. NAME VERIFICATION: Extracts the beneficiary name shown on the app after
#      account entry and fuzzy-matches it against the expected player_name
#      before the flow is allowed to continue toward PIN entry.

import ctypes
import sys
import time
import os
import subprocess
import re
import difflib
import logging
import xml.etree.ElementTree as ET
from typing import Callable, Dict, List, Optional, Tuple, Any
import uiautomator2 as u2


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------

class UserStopException(Exception):
    """Raised when the user cancels a transfer during name verification."""
    pass


# ---------------------------------------------------------------------------
# Subprocess helper
# ---------------------------------------------------------------------------

def run_hidden(cmd: list, **kwargs):
    si, cf = None, 0
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        cf = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, startupinfo=si, creationflags=cf, **kwargs)


# ---------------------------------------------------------------------------
# 💳 E-WALLET NAME MATCHING (masked names + brand labels)
# ---------------------------------------------------------------------------
# E-wallet screens rarely show a clean full name. Typical shapes:
#   "Dxxx"            (BCA, trailing x-mask)        vs real "Dani"
#   "DANA - Dxxx"     (brand label + mask)          vs real "Dani"
#   "E-Wallet - DXXX" (generic label + mask)        vs real "Dani"
#   "Da******D"       (BNI, star-mask)              vs real "Dani"
# A plain whole-string similarity check scores these far below 85%, so the
# mismatch popup fires even though the account is right. This mirrors the
# checker's masked-name logic (wd_agent.name_matches / bni_ewallet_name_matches).

_EW_BRAND = (r"(?:E[\s\-]?WALLET|DANA|OVO|GO[\s\-]?PAY|LINK[\s\-]?AJA|"
             r"SHOPEE[\s\-]?PAY|SAKUKU|SAQU)")
_EW_SEP = r"[\-\u2013\u2014:|/]"


def _ew_variants(extracted: str) -> List[str]:
    """Raw text plus versions with a leading/trailing wallet label removed."""
    raw = re.sub(r"^\s*DNID\s+", "", extracted.strip(), flags=re.I)
    out = [raw]
    no_label = re.sub(rf"^\s*{_EW_BRAND}\s*{_EW_SEP}\s*", "", raw, flags=re.I)
    no_label = re.sub(rf"\s*{_EW_SEP}\s*{_EW_BRAND}\s*$", "", no_label, flags=re.I)
    out.append(no_label)
    # "DANA Dxxx" (label with no separator) - only when something remains
    out.append(re.sub(rf"^\s*{_EW_BRAND}\s+(?=\S)", "", no_label, flags=re.I))
    seen, uniq = set(), []
    for v in out:
        v = v.strip()
        if v and v.upper() not in seen:
            seen.add(v.upper())
            uniq.append(v)
    return uniq


def _ew_tokens(text: str) -> List[str]:
    return re.findall(r"[A-Za-z0-9*\u2022\u25CF\u00B7#_]+", text)


def _ew_parse_token(tok: str):
    """-> (visible_prefix_lower, total_len, is_masked, is_star_style)"""
    t = tok.strip()
    m = re.match(r"^([^*\u2022\u25CF\u00B7#_]*)[*\u2022\u25CF\u00B7#_]+", t)
    if m:  # star-style mask, e.g. Da******D (trailing char is unreliable)
        return m.group(1).lower(), len(t), True, True
    m = re.match(r"^(.*?[^xX])[xX]+$", t)
    if m:  # x-style mask, e.g. Dxxx
        return m.group(1).lower(), len(t), True, False
    return t.lower(), len(t), False, False


def _ew_token_matches_word(tok: str, real: str) -> bool:
    prefix, total, masked, star = _ew_parse_token(tok)
    real = real.lower()
    if not prefix or not real:
        return False
    if not masked:
        return prefix == real or difflib.SequenceMatcher(None, prefix, real).ratio() >= 0.85
    if not real.startswith(prefix):
        return False
    # star masks: only the leading prefix is trustworthy; x masks keep length
    return len(real) > len(prefix) if star else len(real) >= total


def ewallet_name_matches(extracted: Optional[str], expected: Optional[str]) -> bool:
    """True if an e-wallet beneficiary label plausibly belongs to `expected`."""
    if not extracted or not expected:
        return False
    real_words = [w for w in re.sub(r"[\.\,\-]+", " ", expected).split() if w]
    if not real_words:
        return False
    for variant in _ew_variants(extracted):
        toks = [t for t in _ew_tokens(variant) if _ew_parse_token(t)[0]]
        if not toks:
            continue
        used, matched_tokens = set(), 0
        for tok in toks:
            for i, rw in enumerate(real_words):
                if i not in used and _ew_token_matches_word(tok, rw):
                    used.add(i)
                    matched_tokens += 1
                    break
        # every shown token explains a real word (checker's BCA rule)...
        if matched_tokens / len(toks) >= 0.8:
            return True
        # ...or most real words are explained (tolerates a stray token)
        if len(used) / len(real_words) >= 0.7:
            return True
    return False


# ---------------------------------------------------------------------------
# UI text constants — English + Indonesian
# ---------------------------------------------------------------------------

_TEXT_NEW_BEN  = ["Transfer to new beneficiary", "Transfer ke Rekening Baru"]
_TEXT_CONTINUE = ["Continue", "Lanjut"]
_TEXT_TRANSFER = ["Transfer"]
_TEXT_BCA_ACC  = ["BCA Account"]
_TEXT_VA       = ["Virtual Account"]
_TEXT_OTHER_BK = ["Other Banks", "Transfer ke Bank Lain"]
_TEXT_SUCCESS  = ["sukses", "Transaksi berhasil", "Transfer Successful",
                  "Transaction Successful", "success", "berhasil", "Done"]
_TEXT_FAIL     = ["gagal", "failed", "Gagal", "Failed", "Error"]

def _xpath_or(*texts: str) -> str:
    conds = " or ".join(f'@text="{t}"' for t in texts)
    return f'//*[{conds}]'


# ---------------------------------------------------------------------------
# Device profile
# ---------------------------------------------------------------------------

# Speed knob for fixed waits after taps. 0.8 = 20% shorter waits (default).
# Set env BANK_SPEED=1.0 to go back to the old timing, or 0.6 for faster (riskier).
# Slow devices are never sped up.
try:
    _BANK_SPEED = max(0.5, min(1.0, float(os.getenv("BANK_SPEED", "0.8"))))
except ValueError:
    _BANK_SPEED = 0.8

# How long a direct .click()/.text on a MISSING element blocks before failing.
# Was 3s; BRI uses 0.5s. 1.0 is a safe middle. Env BANK_IMPLICIT_WAIT=3 restores the old value.
try:
    _BANK_IMPLICIT_WAIT = max(0.3, min(5.0, float(os.getenv("BANK_IMPLICIT_WAIT", "1.0"))))
except ValueError:
    _BANK_IMPLICIT_WAIT = 1.0


class DeviceProfile:
    def __init__(self):
        self.width:   int   = 720
        self.height:  int   = 1600
        self.oem:     str   = "stock"
        self.android_version: int = 10
        self.anim_factor: float = 1.0
        self.is_wifi: bool  = False
        self.is_slow_device = False

    def poll_interval(self) -> float:
        # same screen-check rate as BRI (0.04 usb / 0.08 wifi); slow phones stay a bit slower
        if self.is_slow_device:
            return 0.10 if self.is_wifi else 0.06
        return 0.08 if self.is_wifi else 0.04

    def grace(self, base: float = 0.35) -> float:
        # BRI-style: wifi +20% (was +50%), animation scale capped at 1.25x,
        # slow phones get +0.15s (was x2), and never more than 2x the base.
        # _BANK_SPEED then trims normal phones a little more.
        net_adj = 1.2 if self.is_wifi else 1.0
        anim_adj = min(self.anim_factor, 1.25)
        slow_extra = 0.15 if self.is_slow_device else 0.0
        result = min(base * net_adj * anim_adj + slow_extra, base * 2.0)
        if not self.is_slow_device:
            result *= _BANK_SPEED
        return max(result, min(base, 0.08))

    def adapt(self, base: int, op: str = "generic") -> int:
        op_m = {"xml_dump": 2.5, "login": 2.0, "transfer": 2.2,
                "pin": 1.6, "generic": 1.0}.get(op, 1.0)
        wifi_m = 2.2 if self.is_wifi else 1.0
        slow_m = 1.5 if self.is_slow_device else 1.0
        return int(base * op_m * wifi_m * slow_m)

    def coord(self, rx: float, ry: float) -> Tuple[int, int]:
        return int(self.width * rx), int(self.height * ry)


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

class BankBase:
    def __init__(self, manager):
        self.manager = manager

    def take_screenshot(self, ticket_number: str = "", reason: str = "",
                        folder: str = "", set_as_last: bool = True) -> str:
        """
        Take screenshot using fast exec-out method (bypasses FLAG_SECURE).
        `folder` = optional subfolder (e.g. "Rscreenshots", "Bscreenshots").
        `set_as_last` controls whether this call updates self.last_screenshot.
        """
        import io, subprocess, time
        from PIL import Image

        safe = "".join(c for c in str(ticket_number) if c.isalnum() or c in "-_")
        safe_reason = "".join(c for c in str(reason) if c.isalnum() or c in "-_")
        tag = f"_{safe_reason}" if safe_reason else ""
        fname = f"{safe or 'tx'}{tag}_{int(time.time())}.png"

        target_folder = os.path.join("screenshots", folder) if folder else "screenshots"
        path = os.path.join(target_folder, fname)
        os.makedirs(target_folder, exist_ok=True)

        if not self.d:
            logging.debug("📸 Screenshot failed: no device connected")
            return ""

        adb_path = "adb"
        device_id = self.device_ip if hasattr(self, 'device_ip') else None

        cmd = [adb_path]
        if device_id:
            cmd += ["-s", device_id]
        cmd += ["exec-out", "screencap", "-p"]

        startupinfo = None
        creationflags = 0
        if sys.platform == "win32":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            creationflags = subprocess.CREATE_NO_WINDOW

        for attempt in range(3):
            try:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     timeout=10, startupinfo=startupinfo, creationflags=creationflags)
                data = res.stdout
                if res.returncode != 0 or not data or len(data) < 1_000:
                    raise RuntimeError(f"Bad screencap ({len(data)} bytes)")
                img = Image.open(io.BytesIO(data))
                img.save(path, "PNG", optimize=True)
                if os.path.exists(path) and os.path.getsize(path) > 3_000:
                    if set_as_last:
                        self.last_screenshot = path
                    logging.debug(f"📸 Fast screenshot saved: {path}")
                    return path
            except Exception as e:
                logging.debug(f"⚠️ Attempt {attempt+1} failed: {e}")
                if attempt < 2:
                    time.sleep(0.4)

        try:
            self.d.screenshot(path)
            if os.path.exists(path) and os.path.getsize(path) > 3_000:
                if set_as_last:
                    self.last_screenshot = path
                return path
        except Exception:
            pass

        logging.warning(f"⚠️ All screenshot methods failed")
        return ""

    def check_stop(self):
        if not getattr(self.manager, "is_running", True):
            raise Exception("Operation stopped by user")


# ---------------------------------------------------------------------------
# BCABank  (v5 base + NAME VERIFICATION ported from reference file)
# ---------------------------------------------------------------------------

class BCABank(BankBase):

    # -----------------------------------------------------------------------
    # Init
    # -----------------------------------------------------------------------

    def __init__(self, manager, device_ip: Optional[str] = None,
                 bank_variant: str = "BCA 1"):
        super().__init__(manager)

        self.bank_name    = bank_variant
        self.device_ip    = device_ip
        self.package_name = "com.bca.mybca.omni.android"
        self.operation_count = 0
        self.d: Optional[u2.Device] = None

        self.profile         = DeviceProfile()
        self.profile.is_wifi = bool(device_ip)

        self.default_password = os.getenv("BCA_PASSWORD", "Bb789789")
        self.default_pin      = os.getenv("BCA_PIN",      "789789")

        # Balance scrape results — Mpobot.py reads these two directly off
        # this instance after the transfer flow returns.
        self.last_balance = None
        self.last_balance_screenshot = None

        self._setup_logging()
        self._hide_console()

    def _setup_logging(self):
        tag = self.device_ip or "usb"
        self.logger = logging.getLogger(f"BCABank.{tag}")
        self.logger.setLevel(logging.DEBUG)
        if not self.logger.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            self.logger.addHandler(h)

    def _hide_console(self):
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32")
                u32 = ctypes.WinDLL("user32")
                hwnd = k32.GetConsoleWindow()
                if hwnd:
                    u32.ShowWindow(hwnd, 0)
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # ⚡ CORE: Smart multi-condition poller
    # -----------------------------------------------------------------------

    def _smart_wait(
        self,
        conditions: List[Tuple[Callable[[], bool], str]],
        timeout: int = 20,
        description: str = "element",
    ) -> Tuple[bool, str]:
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            for fn, label in conditions:
                try:
                    if fn():
                        self.logger.debug(f"✅ smart_wait hit: '{label}' ({description})")
                        return True, label
                except Exception as exc:
                    self.logger.debug(f"smart_wait probe [{label}]: {exc}")
            time.sleep(interval)
        self.logger.warning(f"⏰ smart_wait timeout {timeout}s ({description})")
        return False, ""

    # -----------------------------------------------------------------------
    # Continue-button helpers (OPTIMIZED: Zero cascading delays)
    # -----------------------------------------------------------------------

    def _continue_conditions(self) -> List[Tuple[Callable[[], bool], str]]:
        conds: List[Tuple[Callable[[], bool], str]] = []
        for txt in _TEXT_CONTINUE:
            conds.append((lambda t=txt: self.d(text=t, className="android.widget.Button").exists(timeout=0), f"Button:{txt}"))
            conds.append((lambda t=txt: self.d(text=t, className="android.view.View").exists(timeout=0), f"View:{txt}"))
            conds.append((lambda t=txt: self.d(clickable=True).child(text=t).exists(timeout=0), f"Parent:{txt}"))
        conds.append((lambda: self.d.xpath(_xpath_or(*_TEXT_CONTINUE)).exists, "xpath-continue"))
        return conds

    def _wait_for_continue(self, timeout: int = 20) -> bool:
        ok, _ = self._smart_wait(self._continue_conditions(), timeout, "Continue button")
        return ok

    def _wait_for_continue_exists(self) -> bool:
        for txt in _TEXT_CONTINUE:
            if (self.d(text=txt, className="android.widget.Button").exists(timeout=0) or
                    self.d(text=txt, className="android.view.View").exists(timeout=0) or
                    self.d(clickable=True).child(text=txt).exists(timeout=0)):
                return True
        return False

    def _click_continue(self, timeout: int = 20) -> bool:
        ok, _ = self._smart_wait(self._continue_conditions(), timeout, "Continue pre-click")
        if not ok:
            return False

        grace = self.profile.grace(0.15)

        # S1: android.view.View
        for txt in _TEXT_CONTINUE:
            try:
                v = self.d(text=txt, className="android.view.View")
                if v.exists(timeout=0):
                    v.click()
                    time.sleep(grace)
                    return True
            except Exception: pass

        # S2: Clickable parent
        for txt in _TEXT_CONTINUE:
            try:
                p = self.d(clickable=True).child(text=txt)
                if p.exists(timeout=0):
                    p.click()
                    time.sleep(grace)
                    return True
            except Exception: pass

        # S3: Button
        for txt in _TEXT_CONTINUE:
            try:
                b = self.d(text=txt, className="android.widget.Button")
                if b.exists(timeout=0):
                    b.click()
                    time.sleep(grace)
                    return True
            except Exception: pass

        # S4: XPath
        try:
            xp = self.d.xpath(_xpath_or(*_TEXT_CONTINUE))
            if xp.exists:
                xp.click()
                time.sleep(grace)
                return True
        except Exception: pass

        # S5: XML dump coordinate fallback
        for txt in _TEXT_CONTINUE:
            x, y = self._find_element_by_dump(txt)
            if x and y:
                self.d.click(x, y)
                time.sleep(grace)
                return True

        return False

    # -----------------------------------------------------------------------
    # "Confirmation" page detector
    # -----------------------------------------------------------------------

    def _is_confirmation_page(self) -> bool:
        try:
            return self.d(text="Confirmation").exists(timeout=0)
        except Exception:
            return False

    # -----------------------------------------------------------------------
    # Generic text-click helper
    # -----------------------------------------------------------------------

    def _click_text(self, texts: List[str],
                    coords_ratio: Optional[Tuple[float, float]] = None,
                    timeout: int = 10) -> bool:
        try:
            xp = self.d.xpath(_xpath_or(*texts))
            if xp.wait(timeout=timeout):
                xp.click()
                time.sleep(self.profile.grace())
                return True
        except Exception as exc:
            self.logger.debug(f"_click_text XPath: {exc}")

        if coords_ratio:
            ax, ay = self.profile.coord(*coords_ratio)
            self.d.click(ax, ay)
            time.sleep(self.profile.grace())
            return True
        return False

    def _click_new_beneficiary(self, timeout: int = 20) -> bool:
        return self._click_text(_TEXT_NEW_BEN, timeout=timeout)

    # -----------------------------------------------------------------------
    # Wait helpers
    # -----------------------------------------------------------------------

    def _wait_for_edittext(self, hint_text: Optional[str] = None, timeout: int = 15) -> bool:
        if hint_text:
            if self.d(text=hint_text, className="android.widget.EditText").wait(timeout=timeout):
                return True
        return self.d(className="android.widget.EditText").wait(timeout=timeout)

    def _wait_for_new_ben_list(self, timeout: int = 15) -> bool:
        try:
            xp = self.d.xpath(_xpath_or(*_TEXT_NEW_BEN))
            return xp.wait(timeout=timeout)
        except Exception:
            return False

    # -----------------------------------------------------------------------
    # Device setup & session management
    # -----------------------------------------------------------------------

    def setup_device(self):
        self._kill_uia_server()
        try:
            self.d = u2.connect(self.device_ip) if self.device_ip else u2.connect()
            self.d.implicitly_wait(_BANK_IMPLICIT_WAIT)
            self.d.shell("svc power stayon true")
            info = self.d.info
            self.profile.width  = info.get("displayWidth",  720)
            self.profile.height = info.get("displayHeight", 1600)
            self._detect_device_profile()
            self.manager.log_message(
                f"📱 Connected {self.bank_name}: "
                f"{self.profile.width}×{self.profile.height} "
                f"OEM={self.profile.oem} wifi={self.profile.is_wifi}", "info"
            )
        except Exception as exc:
            raise RuntimeError(f"Device connection failed: {exc}") from exc

    def _detect_device_profile(self):
        try:
            brand = self.d.shell("getprop ro.product.brand").output.strip().lower()
            ver   = self.d.shell("getprop ro.build.version.release").output.strip()
            anim  = self.d.shell("settings get global window_animation_scale").output.strip()
            self.profile.android_version = int(ver.split(".")[0]) if ver else 10

            hardware = self.d.shell("getprop ro.hardware").output.strip().lower()
            board = self.d.shell("getprop ro.product.board").output.strip().lower()
            slow_chipsets = ["mt6765", "mt6762", "mt6739", "sc9863", "qcs404"]

            if any(x in brand for x in ["xiaomi", "redmi", "poco"]):
                self.profile.oem = "miui";   self.profile.anim_factor = 1.2
            elif "samsung" in brand:
                self.profile.oem = "oneui";  self.profile.anim_factor = 1.15
            elif any(x in brand for x in ["huawei", "honor"]):
                self.profile.oem = "emui";   self.profile.anim_factor = 1.1
            elif any(x in brand for x in ["realme", "oppo", "vivo"]):
                self.profile.oem = "realme"; self.profile.anim_factor = 1.1
            else:
                self.profile.oem = "stock";  self.profile.anim_factor = 1.0

            try:
                mem = self.d.shell("cat /proc/meminfo | grep MemTotal").output
                mb  = int(re.search(r'\d+', mem).group()) // 1024
                if mb < 3000 or any(chip in hardware or chip in board for chip in slow_chipsets):
                    self.profile.is_slow_device = True
            except Exception:
                pass

            try:
                scale = float(anim)
                if scale > 1.0:
                    self.profile.anim_factor *= scale
            except (ValueError, TypeError):
                pass
        except Exception as exc:
            self.logger.debug(f"Profile detection skipped: {exc}")

    def _kill_uia_server(self):
        try:
            base = ["adb"] + (["-s", self.device_ip] if self.device_ip else [])
            run_hidden(base + ["shell", "am", "force-stop", "com.wetest.uia2"], capture_output=True)
            time.sleep(0.5)
        except Exception:
            pass

    def _own_app_in_front(self) -> bool:
        """True only when THIS bank's app is the foreground app.
        The home-menu fast-path looks for the text "Transfer", which BCA, BNI and
        BRI all show. On a shared device another bank's app can be parked on its
        home menu, so the text alone is not proof this app is open.
        Any error -> False -> full restart (the safe choice)."""
        try:
            if not self.d:
                return False
            cur = self.d.app_current() or {}
            return cur.get("package") == self.package_name
        except Exception:
            return False

    def ensure_session_alive(self) -> bool:
        try:
            if not self.d:
                return False
            self.d.app_current()
            return True
        except Exception:
            return False

    def quit_device(self):
        if self.d:
            try:
                self.d.service.stop()
            except Exception:
                pass
            self.d = None
            time.sleep(0.4)

    def quit_appium_driver(self):
        self.quit_device()

    def check_stop(self):
        if not getattr(self.manager, "is_running", True):
            raise RuntimeError("Operation stopped by user")

    # -----------------------------------------------------------------------
    # ADB shell wrapper
    # -----------------------------------------------------------------------

    def run_adb(self, cmd: list, wait: float = 0.15, retries: int = 1) -> bool:
        if not self.d:
            self.setup_device()
        shell_cmd = " ".join(cmd[1:] if cmd and cmd[0] == "shell" else cmd)
        for attempt in range(max(1, retries + 1)):
            try:
                self.d.shell(shell_cmd)
                if wait:
                    time.sleep(wait)
                return True
            except Exception as exc:
                self.logger.warning(f"ADB attempt {attempt+1} failed: {exc}")
                if attempt >= retries:
                    raise
                time.sleep(0.3 * (attempt + 1))
        return False

    # -----------------------------------------------------------------------
    # XML / UI helpers
    # -----------------------------------------------------------------------

    def get_current_xml(self) -> str:
        try:
            raw = self.d.dump_hierarchy(compressed=True)
            if raw:
                return raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
        except Exception:
            pass
        try:
            self.d.shell("uiautomator dump /sdcard/window_dump.xml")
            time.sleep(0.2)
            return self.d.shell("cat /sdcard/window_dump.xml").output or ""
        except Exception as exc:
            self.logger.debug(f"XML dump fallback: {exc}")
            return ""

    def _find_element_by_dump(self, text: str) -> Tuple[Optional[int], Optional[int]]:
        try:
            xml = self.get_current_xml()
            if not xml:
                return None, None
            root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
            for node in root.iter():
                if node.get("text") == text:
                    b = node.get("bounds", "")
                    nums = list(map(int, re.findall(r"\d+", b)))
                    if len(nums) == 4:
                        return (nums[0] + nums[2]) // 2, (nums[1] + nums[3]) // 2
        except Exception as exc:
            self.logger.debug(f"Dump parse: {exc}")
        return None, None

    def _find_clickable_parent(self, element):
        try:
            p = element.parent()
            while p and not p.info.get("clickable", False):
                p = p.parent()
            return p
        except Exception:
            return None

    # -----------------------------------------------------------------------
    # 👤 NAME VERIFICATION (Regex XML Parsing + Fuzzy Match)
    # -----------------------------------------------------------------------

    def _extract_name_by_regex(self, transfer_type: str = "bca") -> Optional[str]:
        """
        Extract beneficiary name using resource-ID lookup first (fast + reliable),
        falling back to regex/XML bounds scanning. Merged from checker.py's
        stronger e-wallet + resolution-relative approach.
        """
        try:
            # === STEP 1: Try known resource IDs first (fastest, most reliable) ===
            res_ids_to_check = {
                "interbank": [
                    "com.bca.mybca.omni.android:id/2131367773",
                    "com.bca.mybca.omni.android:id/2131367767",
                    "com.bca.mybca.omni.android:id/2131367882",
                ],
                "ewallet": [
                    "com.bca.mybca.omni.android:id/2131367283",
                    "com.bca.mybca.omni.android:id/2131367288",
                    "com.bca.mybca.omni.android:id/2131367339",
                    "com.bca.mybca.omni.android:id/2131367394",
                ],
                "bca": [
                    "com.bca.mybca.omni.android:id/2131367773",
                    "com.bca.mybca.omni.android:id/2131367767",
                ],
            }

            target_ids = res_ids_to_check.get(transfer_type, [])
            for res_id in target_ids:
                try:
                    elem = self.d(resourceId=res_id)
                    if elem.exists(timeout=0.5):
                        name = elem.get_text().strip()
                        if name and 3 <= len(name) <= 50:
                            if name.upper().startswith("DNID "):
                                name = name[5:]
                            return name
                except Exception as e:
                    self.logger.debug(f"resourceId lookup [{res_id}] failed: {e}")

            # === STEP 2: XML fallback ===
            xml_content = self.get_current_xml()
            if not xml_content:
                return None

            # --- Interbank-specific bounds pattern (kept from original v6) ---
            if transfer_type == "interbank":
                pattern_bounds = r'text="([^"]+)"[^>]*bounds="\[\d+,(199|200|209)\]\[\d+,(234|236|245)\]"'
                match_bounds = re.search(pattern_bounds, xml_content)
                if match_bounds:
                    name = match_bounds.group(1).strip()
                    if name.upper().startswith("DNID "):
                        name = name[5:]
                    if name and 3 <= len(name) <= 50:
                        return name

            # --- Proper XML node parsing (resolution-relative, title-case ranked) ---
            try:
                root = ET.fromstring(xml_content.encode("utf-8", errors="ignore"))
            except ET.ParseError:
                root = None

            if root is not None:
                try:
                    screen_height = self.d.info.get("displayHeight", self.profile.height)
                except Exception:
                    screen_height = self.profile.height

                min_y = int(screen_height * 0.08)
                max_y = int(screen_height * 0.45)

                excluded = {
                    "TRANSFER TO BCA ACCOUNT", "TRANSFER TO OTHER BANKS", "VIRTUAL ACCOUNT",
                    "SOURCE OF FUND", "AMOUNT", "REMARKS", "CONTINUE", "IDR", "TAHAPAN",
                    "SAVE TO BENEFICIARY LIST", "BACK", "TRANSFER CURRENCY", "TRANSACTION TYPE",
                    "IMMEDIATE", "SCHEDULED", "RECURRING", "TOTAL PAYMENT", "PAY AMOUNT",
                    "TRANSFER METHOD", "NOTE(S)", "CURRENCY", "SELECT ACCOUNT NUMBER",
                    "SEABANK", "BCA", "BNI", "BRI", "MANDIRI", "CIMB", "DANA", "OVO", "GOPAY",
                    "LINKAJA", "SHOPEEPAY", "SAKUKU", "BSI", "PERMATA", "PANIN", "OCBC",
                    "MAYBANK", "DANAMON", "JAGO", "BTN", "BTPN", "ALLO", "SAQU", "SMBC",
                    "HANA", "SUMUT", "NAMA PENERIMA", "BENEFICIARY NAME", "REKENING TUJUAN",
                    "TRANSFER KE REKENING BCA", "TRANSFER KE BANK LAIN", "KEMBALI",
                    "SIMPAN KE DAFTAR TRANSFER", "DARI REKENING", "MATA UANG TUJUAN",
                    "NOMINAL", "BERITA", "JENIS TRANSAKSI", "SEKARANG", "ATUR TANGGAL",
                    "BERKALA", "LANJUT", "CATATAN", "LAYANAN TRANSFER", "TOTAL BAYAR",
                    "NOMINAL BAYAR", "MATA UANG", "PILIH NOMOR REKENING", "JENIS TRANSFER",
                }

                candidates = []
                for node in root.iter():
                    if node.tag != "node":
                        continue
                    text = (node.get("text") or "").strip()
                    class_name = node.get("class", "")
                    bounds = node.get("bounds", "")

                    if class_name != "android.widget.TextView" or not text:
                        continue
                    if text.upper() in excluded:
                        continue
                    if not re.search(r"[A-Za-z]", text):
                        continue
                    if text.isdigit():
                        continue
                    if not (3 <= len(text) <= 50):
                        continue

                    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
                    if m:
                        top = int(m.group(2))
                        if min_y <= top <= max_y:
                            clean_text = text
                            if clean_text.upper().startswith("DNID "):
                                clean_text = clean_text[5:]
                            is_title_case = clean_text.istitle() or clean_text.isupper()
                            candidates.append((top, is_title_case, clean_text.strip()))

                if candidates:
                    candidates.sort(key=lambda x: (not x[1], x[0]))
                    return candidates[0][2]

            # === STEP 3: Last-resort generic regex scan (original v6 fallback) ===
            name_pattern = r'text="([A-Z]{2,}(?:\s+[A-Z]+)?)"'
            name_matches = re.findall(name_pattern, xml_content)
            excluded_flat = [
                "Transfer to BCA Account", "Transfer to Other Banks", "Source of Fund",
                "Transfer Currency", "Amount", "Remarks", "Transaction Type",
                "IMMEDIATE", "SCHEDULED", "RECURRING", "Continue", "IDR", "TAHAPAN",
                "Save to Beneficiary List", "Back", "DANA", "OVO", "GoPay", "LinkAja",
                "ShopeePay", "Sakuku", "Select Account Number", "Currency",
                "Transfer Method", "Transfer Type", "Note(s)", "BSI", "BCA"
            ]
            for name in name_matches:
                name = name.strip()
                if (3 <= len(name) <= 50 and
                    name not in excluded_flat and
                    not any(ex in name for ex in excluded_flat) and
                    not name.isdigit() and
                    not re.match(r'^\d+[\s\-]+\d+[\s\-]+\d+', name)):
                    if name.upper().startswith("DNID "):
                        name = name[5:]
                    return name

            return None
        except Exception as e:
            self.logger.debug(f"Regex name extraction failed: {e}")
            return None
    

    def verify_account_name_u2(self, expected_name: str, transfer_type: str = "bca",
                            threshold: float = 85.0) -> Tuple[Optional[bool], Optional[str]]:
        """
        Verify name using resource-ID lookup + regex XML fallback + fuzzy matching.
        Returns (success, extracted_name).
        """
        try:
            extracted = self._extract_name_by_regex(transfer_type=transfer_type)

            if not extracted:
                return None, None

            # 💳 E-wallet screens show masked / labelled names ("Dxxx",
            # "DANA - Dxxx", "Da******D"), so use the masked-aware matcher
            # first. If it doesn't match we fall through to the normal check.
            if transfer_type == "ewallet" and ewallet_name_matches(extracted, expected_name):
                self.logger.debug(f"✅ E-wallet masked-name match: '{extracted}' ~ '{expected_name}'")
                return True, extracted

            exp = re.sub(r'[\s\.\,\-]+', ' ', expected_name.strip().upper())
            ext = re.sub(r'[\s\.\,\-]+', ' ', extracted.strip().upper())

            if exp == ext:
                self.logger.debug(f"✅ Name exact match: '{extracted}'")
                return True, extracted

            similarity = difflib.SequenceMatcher(None, exp, ext).ratio() * 100
            if similarity >= threshold:
                self.logger.debug(f"✅ Name fuzzy match: '{extracted}' ({similarity:.1f}%)")
                return True, extracted
            else:
                self.logger.warning(f"⚠ Name mismatch: expected='{expected_name}', got='{extracted}' ({similarity:.1f}%)")
                return False, extracted
        except Exception as e:
            self.logger.error(f"Verification error: {e}")
            return None, None
        

    def show_name_verification_popup(self, expected: str,
                                      extracted: Optional[str],
                                      transfer_type: str) -> bool:
        """Shows a local GUI popup to confirm or cancel the transfer."""
        if hasattr(self.manager, 'request_name_verification'):
            return self.manager.request_name_verification(expected, extracted, transfer_type)
        try:
            import tkinter as tk
            from tkinter import messagebox
            
            root = tk.Tk()
            root.withdraw()  # Hide the main window
            root.attributes('-topmost', True)
            
            msg = f"Transfer Type: {transfer_type}\n"
            msg += f"Expected Name: {expected}\n"
            msg += f"Extracted Name: {extracted if extracted else 'NOT FOUND'}\n\n"
            
            if extracted is None:
                msg += "⚠️ Could not extract the beneficiary name.\nDo you want to proceed anyway?"
                title = "Name Not Found - Confirm Transfer"
            else:
                msg += "⚠️ Name mismatch detected!\nDo you want to proceed with the transfer?"
                title = "Name Mismatch - Confirm Transfer"
                
            proceed = messagebox.askyesno(title, msg)
            root.destroy()
            return proceed
        except Exception as e:
            self.logger.error(f"Failed to show verification popup: {e}")
            # Fallback to console input if GUI fails
            try:
                ans = input(f"⚠️ Name issue. Expected: '{expected}', Got: '{extracted}'. Proceed? (y/n): ").strip().lower()
                return ans in ['y', 'yes']
            except Exception:
                return False

    def _verify_beneficiary_name(self, player_name: Optional[str],
                              transfer_label: str,
                              transfer_type: str = "bca") -> None:
        """
        Shared name-check helper used by bank_transfer_flow, ewallet_transfer_flow,
        and interbank_transfer_flow. Raises UserStopException if the user declines
        to proceed after a failed/unclear match.
        """
        if not player_name:
            return
        self.manager.update_status(f"🔍 Verifying beneficiary name ({transfer_label})...")
        result, extracted = self.verify_account_name_u2(player_name, transfer_type=transfer_type, threshold=85.0)
        self.logger.debug(
            f"🔍 Name check [{transfer_label}]: expected='{player_name}', "
            f"extracted='{extracted}', result={result}"
        )
        if result is None:
            self.manager.update_status("⚠ Could not auto-verify name")
            if not self.show_name_verification_popup(player_name, None, transfer_label):
                raise UserStopException(f"{transfer_label} cancelled: name unverifiable")
        elif result is False:
            self.manager.update_status("⚠ Name mismatch detected!")
            if not self.show_name_verification_popup(player_name, extracted, transfer_label):
                raise UserStopException(f"{transfer_label} cancelled: name mismatch")
        else:
            self.manager.update_status(f"✅ Name verified: {extracted}")
    # -----------------------------------------------------------------------
    # ✅ Success checker
    # -----------------------------------------------------------------------

    def check_transfer_success(self, timeout: int = 25) -> Tuple[bool, str]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for t in _TEXT_SUCCESS:
                if self.d(textContains=t).exists(timeout=0): return True, t
            for t in _TEXT_FAIL:
                if self.d(textContains=t).exists(timeout=0): return False, t
            time.sleep(0.25)
        return False, "Timeout waiting for result"

    # -----------------------------------------------------------------------
    # 🔐 LOGIN SEQUENCE (Ends on HOME MENU — does NOT enter submenu)
    # -----------------------------------------------------------------------

    def login_sequence(self, password: Optional[str] = None, ticket_number: Optional[str] = None):
        self.check_stop()
        pwd = password or self.default_password

        # ⚡ FAST PATH: Skip restart if already on home menu ("Transfer" visible)
        if self.d and self._own_app_in_front() and self.d(text="Transfer").exists(timeout=1):
            self.manager.update_status("✅ Fast-path: Already on home menu — skipping restart")
            return

        self.manager.update_status("Setting up device…")
        self.setup_device()

        try:
            self.manager.update_status("Closing app…")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            self.check_stop()

            self.manager.update_status("Opening BCA app…")
            self.run_adb([
                "shell", "am", "start", "-n",
                f"{self.package_name}/.presentation.splashscreenrevamp.SplashScreenActivity"
            ], wait=0)
            time.sleep(self.profile.grace(1.0))

            ok, who = self._smart_wait([
                (lambda: self.d(text="Login").exists(timeout=0), "Login btn"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "pwd field"),
            ], timeout=self.profile.adapt(12, "login"), description="app launch")

            if not ok:
                x, y = self._find_element_by_dump("Login")
                if not (x and y):
                    raise RuntimeError("App did not reach Login screen in time")
                self.d.click(x, y)
            self.check_stop()

            if who == "Login btn" or not self.d(className="android.widget.EditText").exists(timeout=0):
                self.manager.update_status("Tapping Login…")
                self.d(text="Login").click()
                time.sleep(self.profile.grace(0.5))

            self.manager.update_status("Waiting for password field…")
            ok, _ = self._smart_wait([
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
                (lambda: self.d(text="Login", className="android.widget.Button").exists(timeout=0), "Login btn"),
            ], timeout=self.profile.adapt(10, "login"), description="password field")
            if not ok:
                raise RuntimeError("Password field did not appear")
            self.check_stop()

            self.manager.update_status("Entering password…")
            fld = self.d(className="android.widget.EditText")
            fld.click()
            time.sleep(self.profile.grace(0.3))
            fld.clear_text()
            fld.set_text(pwd)
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            self.manager.update_status("Submitting login…")
            if not self._click_final_login():
                raise RuntimeError("Could not click final Login button")

            self.manager.update_status("Waiting for home menu…")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                (lambda: self.d(text="Error").exists(timeout=0), "Error"),
            ], timeout=self.profile.adapt(15, "login"), description="post-login home menu")

            if self.d(text="Error").exists(timeout=0):
                raise RuntimeError("Login error screen detected")
            if not ok:
                self.logger.warning("⚠️ Home menu not confirmed — assuming login OK")

            self.manager.update_status(f"✅ {self.bank_name} logged in — parked on home menu")

        except Exception as exc:
            self.manager.update_status(f"❌ Login failed: {exc}")
            self.take_screenshot(ticket_number, reason=f"ERR-login-{type(exc).__name__}")
            self.quit_device()
            time.sleep(self.profile.grace(1))
            raise

    def _click_final_login(self) -> bool:
        try:
            sel = self.d(className="android.widget.TextView", text="Login")
            cnt = sel.count
            target = sel[1] if cnt >= 2 else (sel[0] if cnt == 1 else None)
            if target:
                p = self._find_clickable_parent(target)
                (p or target).click()
                return True
        except Exception: pass

        try:
            cont = self.d(clickable=True).child(text="Login")
            if cont.exists(timeout=0):
                cont.click()
                return True
        except Exception: pass

        try:
            ax, ay = self.profile.coord(0.44, 0.334)
            self.d.click(ax, ay)
            return True
        except Exception: pass

        try:
            x, y = self._find_element_by_dump("Login")
            if x and y:
                self.d.click(x, y)
                return True
        except Exception: pass

        return False

    # -----------------------------------------------------------------------
    # 🔙 Post-transaction navigation (Done → confirm home menu, STOP THERE)
    # -----------------------------------------------------------------------

    def _return_to_main_menu(self, ticket_number: Optional[str] = None, timeout: int = 15) -> bool:
        try:
            ok, who = self._smart_wait([
                (lambda: self.d(text="Done").exists(timeout=0), "Done"),
                (lambda: self.d(text="Close").exists(timeout=0), "Close"),
            ], timeout=timeout, description="Done/Close button")

            if ok:
                btn = self.d(text=who)
                if btn.exists(timeout=0):
                    btn.click()
                else:
                    x, y = self._find_element_by_dump(who)
                    if x and y:
                        self.d.click(x, y)
                time.sleep(self.profile.grace(0.6))
            else:
                self.logger.warning("⚠️ Done/Close not found — falling back to back-press")
                self.d.press("back")
                time.sleep(0.3)  # Delay after back press
                time.sleep(self.profile.grace(0.4))

            ok2, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
            ], timeout=timeout, description="Home menu Transfer button")

            if ok2:
                self.logger.debug("✅ Parked on home menu — no relogin needed next time")
                # ✅ Reveal, scrape, and screenshot the balance
                self._reveal_and_scrape_balance(ticket_number=ticket_number)
            else:
                self.logger.warning("⚠️ 'Transfer' not visible after Done — session may be broken")
            return ok2

        except Exception as exc:
            self.logger.debug(f"_return_to_main_menu: {exc}")
            return False

    def _reveal_and_scrape_balance(self, ticket_number: Optional[str] = None, timeout: int = 5) -> Optional[str]:
        """
        Clicks the 'eye' icon to reveal the balance, waits for the actual amount
        to appear, takes a screenshot in the 'Bscreenshots' folder, and returns
        the scraped balance. Result stashed on self.last_balance /
        self.last_balance_screenshot — Mpobot.py reads them directly.
        """
        self.last_balance = None
        self.last_balance_screenshot = None
        try:
            self.logger.debug("👁️ Attempting to reveal and scrape balance...")

            # 1. Click the eye icon (or its parent container)
            xp_eye = self.d.xpath("//android.widget.TextView[contains(@text, 'Active Balance')]/parent::*/android.widget.ImageView[@clickable='true']")
            if xp_eye.wait(timeout=3):
                xp_eye.click()
                time.sleep(self.profile.grace(0.5))
            else:
                xp_parent = self.d.xpath("//android.widget.TextView[contains(@text, 'Active Balance')]/parent::*[@clickable='true']")
                if xp_parent.wait(timeout=2):
                    xp_parent.click()
                    time.sleep(self.profile.grace(0.5))

            # 2. Wait for the balance text to update (should NOT contain '•' bullets)
            deadline = time.time() + timeout
            balance_text = None

            while time.time() < deadline:
                xp_balance = self.d.xpath("//android.widget.TextView[@text='IDR']/following-sibling::android.widget.TextView[1]")
                if xp_balance.exists:
                    txt = xp_balance.info.get("text", "")
                    if txt and "•" not in txt and txt.strip() != "":
                        balance_text = txt.strip()
                        break

                xp_fallback = self.d.xpath("//android.widget.TextView[contains(@text, 'Active Balance')]/parent::*//android.widget.TextView")
                for node in xp_fallback.all():
                    txt = node.info.get("text", "")
                    if txt and any(char.isdigit() for char in txt) and "•" not in txt and "Active Balance" not in txt and "IDR" not in txt:
                        balance_text = txt.strip()
                        break

                if balance_text:
                    break

                time.sleep(0.3)

            # 3. Process result and save to dedicated folder
            if balance_text:
                self.logger.info(f"✅ Balance scraped successfully: {balance_text}")
                safe_amt = balance_text.replace(".", "_").replace(",", "_").replace(" ", "")
                ss_path = self.take_screenshot(ticket_number, reason=f"balance-{safe_amt}", folder="Bscreenshots", set_as_last=False)
                self.last_balance = balance_text
                self.last_balance_screenshot = ss_path
                return balance_text
            else:
                self.logger.warning("⚠️ Balance text did not reveal in time (still masked or not found).")
                self.take_screenshot(ticket_number, reason="balance-reveal-failed", folder="Bscreenshots_Failed", set_as_last=False)
                return None

        except Exception as exc:
            self.logger.debug(f"_reveal_and_scrape_balance skipped: {exc}")
            return None

    # -----------------------------------------------------------------------
    # 🔐 SESSION VALIDATION (Soft Refresh + Smart Relogin + Enter Submenu)
    # -----------------------------------------------------------------------

    def ensure_logged_in(self, ticket_number: Optional[str] = None) -> bool:
        self.check_stop()

        if not self.ensure_session_alive():
            self.logger.warning("⚠️ Device session dead. Reconnecting...")
            self.setup_device()

        # 1. Blatant check: are we staring at the login screen?
        if self.d and (self.d(text="Login").exists(timeout=1) or self.d(text="Masuk").exists(timeout=1)):
            self.logger.info("🔄 Detected login screen. Triggering full relogin...")
            self.login_sequence(ticket_number=ticket_number)

        is_on_home_screen = self.d(text="Transfer").exists(timeout=1) and not self.d(text="BCA Account").exists(timeout=0)
        is_in_submenu = self.d(text="BCA Account").exists(timeout=1) or self.d(text="Virtual Account").exists(timeout=1) or self.d(text="Other Banks").exists(timeout=1)

        if is_in_submenu:
            self.logger.debug("✅ Already in transfer submenu.")
            return True

        if is_on_home_screen:
            session_expired_texts = ["Sesi Anda telah berakhir", "Session expired", "Anda telah logout", "Login"]
            who = ""
            try:
                self.logger.debug("🔄 Performing soft refresh (pull-down) to validate session...")
                cx = self.profile.width // 2
                start_y = int(self.profile.height * 0.25)
                end_y = int(self.profile.height * 0.75)
                self.d.swipe(cx, start_y, cx, end_y, duration=0.15)

                conditions = [(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer")]
                for txt in session_expired_texts:
                    conditions.append((lambda t=txt: self.d(textContains=t).exists(timeout=0), t))

                _, who = self._smart_wait(conditions, timeout=1.5, description="soft refresh settle")
            except Exception as exc:
                self.logger.debug(f"Soft refresh swipe skipped: {exc}")

            if who in session_expired_texts:
                self.logger.info(f"🔄 Detected '{who}'. Triggering full relogin...")
                for ok_txt in ["OK", "Tutup", "Ya"]:
                    if self.d(text=ok_txt).exists(timeout=0):
                        self.d(text=ok_txt).click()
                        time.sleep(0.3)
                        break
                self.login_sequence(ticket_number=ticket_number)
                who = "Transfer" if self.d(text="Transfer").exists(timeout=0) else who

            if who == "Transfer" or self.d(text="Transfer").exists(timeout=0):
                self.logger.debug("🔄 Clicking 'Transfer' to enter the transfer submenu...")
                self.d(text="Transfer").click()
                self._smart_wait([
                    (lambda: self.d(text="BCA Account").exists(timeout=0), "BCA Account"),
                    (lambda: self.d(text="Virtual Account").exists(timeout=0), "Virtual Account"),
                    (lambda: self.d(text="Other Banks").exists(timeout=0), "Other Banks"),
                ], timeout=8, description="Transfer submenu to load")

            self.logger.debug("✅ Session validated and submenu entered.")
            return True

        self.logger.warning("⚠️ Not on home menu or submenu. Letting login_sequence handle it...")
        self.login_sequence(ticket_number=ticket_number)
        if self.d(text="Transfer").exists(timeout=1):
            self.d(text="Transfer").click()
            self._smart_wait([
                (lambda: self.d(text="BCA Account").exists(timeout=0), "BCA Account"),
                (lambda: self.d(text="Virtual Account").exists(timeout=0), "Virtual Account"),
                (lambda: self.d(text="Other Banks").exists(timeout=0), "Other Banks"),
            ], timeout=8, description="Transfer submenu to load (fallback)")
        return True

    # -----------------------------------------------------------------------
    # 🏦 BANK TRANSFER FLOW
    # -----------------------------------------------------------------------

    def bank_transfer_flow(self, accnum: Any, amount: Any,
                            player_name: Optional[str] = None,
                            ticket_number: Optional[str] = None) -> bool:
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        self.manager.update_status(f"Bank transfer → {accnum} / Rp{amount}")

        try:
            # S1: BCA Account
            self.manager.update_status("S1: BCA Account…")
            if not self._click_text(_TEXT_BCA_ACC, coords_ratio=(0.5, 0.15)):
                raise RuntimeError("BCA Account button not found")
            if not self._wait_for_new_ben_list(self.profile.adapt(12, "transfer")):
                raise RuntimeError("New beneficiary list not shown")
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S2: New beneficiary
            self.manager.update_status("S2: New beneficiary…")
            if not self._click_new_beneficiary():
                raise RuntimeError("Could not click new beneficiary")
            if not self._wait_for_edittext(timeout=self.profile.adapt(15)):
                raise RuntimeError("Account number field not found")
            self.check_stop(); self.ensure_session_alive()

            # S3: Account number
            self.manager.update_status("S3: Entering account number…")
            fld = self.d(className="android.widget.EditText")
            fld.clear_text(); fld.set_text(str(accnum))
            self.check_stop(); self.ensure_session_alive()

            # S4: Continue → amount page
            self.manager.update_status("S4: Continue…")
            if not self.d(text="Continue").wait(timeout=self.profile.adapt(15)):
                raise Exception("Continue btn not found")
            self.d(text="Continue").click()
            if not self._wait_for_edittext(timeout=self.profile.adapt(15)):
                raise RuntimeError("Amount field not found")
            self.check_stop(); self.ensure_session_alive()

            # S4b: NAME VERIFICATION — beneficiary name is now on screen.
            # Must pass before we're allowed to proceed toward PIN entry.
            self._verify_beneficiary_name(player_name, "BCA Transfer", transfer_type="bca")

            # S5: Amount
            self.manager.update_status("S5: Entering amount…")
            fld = self.d(className="android.widget.EditText")
            fld.clear_text(); fld.set_text(str(amount))
            self.d.press("back")  # ⚡ Dismiss keyboard to prevent overlaying Continue button
            time.sleep(0.25)  # Delay after back press
            if not self._wait_for_continue(self.profile.adapt(15)):
                raise RuntimeError("Continue not found after amount entry")
            self.check_stop(); self.ensure_session_alive()

            # S6: Continue → Confirmation page
            self.manager.update_status("S6: Continue → Confirmation page…")
            if not self._click_continue():
                raise RuntimeError("Continue click failed (amount → confirmation)")

            ok, _ = self._smart_wait([
                (lambda: self._is_confirmation_page(), "Confirmation header"),
                (lambda: self._wait_for_continue_exists(), "Continue visible"),
                (lambda: any(self.d(textContains=t).exists(timeout=0) for t in _TEXT_SUCCESS), "success early"),
            ], timeout=self.profile.adapt(15, "transfer"), description="Confirmation page")
            if not ok:
                raise RuntimeError("Confirmation page did not appear after S6")
            self.check_stop(); self.ensure_session_alive()

            # S7: Click the Continue on the Confirmation page → goes to PIN screen
            self.manager.update_status("S7: Confirmation page → Continue (to PIN)…")
            if not self._click_continue(timeout=self.profile.adapt(15)):
                raise RuntimeError("Continue click failed on Confirmation page")
            self.check_stop()
            time.sleep(self.profile.grace(0.5))  # small settle delay before PIN entry

            # S8: PIN
            self.manager.update_status("S8: Entering PIN…")
            self._enter_pin_press(self.default_pin)

            # S9: Result
            success, msg = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"{'✅ SUCCESS' if success else '❌ FAILED'}: {msg}")

            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            time.sleep(self.profile.grace(0.5))
            self.take_screenshot(ticket_number, folder="Rscreenshots")

            if success:
                self._return_to_main_menu(ticket_number=ticket_number)
            else:
                self.manager.update_status("❌ Transfer failed — force-closing app for clean restart")
                try:
                    self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
                except Exception as exc:
                    self.logger.debug(f"force-stop after failure skipped: {exc}")

            return success

        except UserStopException as exc:
            self.manager.update_status(f"🛑 {exc}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

        except Exception as exc:
            self.manager.update_status(f"Bank transfer failed: {exc}")
            self.take_screenshot(ticket_number, reason=f"ERR-bank-{type(exc).__name__}")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

    # -----------------------------------------------------------------------
    # 💳 E-WALLET TRANSFER FLOW
    # -----------------------------------------------------------------------

    EWALLET_PREFIX: Dict[str, str] = {
        "dana": "3901", "ovo": "39358", "gopay": "70001",
        "linkaja": "09110", "shopeepay": "122", "sakuku": "88000",
    }

    def ewallet_transfer_flow(self, accnum: Any, amount: Any,
                          ewallet_type: str = "dana",
                          player_name: Optional[str] = None,
                          ticket_number: Optional[str] = None) -> bool:
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        prefix   = self.EWALLET_PREFIX.get(ewallet_type.lower(), "")
        full_acc = f"{prefix}{accnum}"
        self.manager.update_status(f"E-wallet [{ewallet_type}] → {full_acc} / Rp{amount}")

        try:
            # S1: Virtual Account
            self.manager.update_status("S1: Virtual Account…")
            if not self._click_text(_TEXT_VA, coords_ratio=(0.5, 0.55)):
                raise RuntimeError("Virtual Account button not found")
            if not self._wait_for_new_ben_list(self.profile.adapt(12)):
                raise RuntimeError("New beneficiary list (VA) not shown")
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S2: New beneficiary
            self.manager.update_status("S2: New beneficiary…")
            if not self._click_new_beneficiary():
                raise RuntimeError("Could not click new beneficiary (VA)")
            if not self._wait_for_edittext(timeout=self.profile.adapt(15)):
                raise RuntimeError("Account field not found (VA)")
            self.check_stop(); self.ensure_session_alive()

            # S3: Account number
            self.manager.update_status(f"S3: Account {full_acc}…")
            fld = self.d(className="android.widget.EditText")
            fld.clear_text(); fld.set_text(full_acc)
            self.check_stop(); self.ensure_session_alive()

            # S4: Continue → amount page
            if not self._click_continue():
                raise RuntimeError("Continue click failed (VA account)")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Pay Amount", className="android.widget.EditText").exists(timeout=0), "Pay Amount"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(15), description="VA amount field")
            if not ok:
                raise RuntimeError("Amount field not found (VA)")
            self.check_stop(); self.ensure_session_alive()

            # S4b: NAME VERIFICATION — beneficiary name resolves on this screen
            time.sleep(self.profile.grace(0.8))  # small settle delay before reading name
            self._verify_beneficiary_name(player_name, f"E-wallet ({ewallet_type})", transfer_type="ewallet")

            # S5: Amount
            self.manager.update_status(f"S5: Amount Rp{amount}…")
            fld = (self.d(text="Pay Amount", className="android.widget.EditText")
                if self.d(text="Pay Amount", className="android.widget.EditText").exists(timeout=0)
                else self.d(className="android.widget.EditText"))
            fld.click(); fld.clear_text(); fld.set_text(str(amount))
            self.d.press("back")  # ⚡ Dismiss keyboard
            time.sleep(0.25)  # Delay after back press
            self.check_stop(); self.ensure_session_alive()

            # S6: Continue → Confirmation page
            self.manager.update_status("S6: Continue → Confirmation page…")
            if not self._click_continue():
                raise RuntimeError("Continue click failed (VA review)")
            ok, _ = self._smart_wait([
                (lambda: self._is_confirmation_page(), "Confirmation header"),
                (lambda: self._wait_for_continue_exists(), "Continue visible"),
            ], timeout=self.profile.adapt(12), description="VA confirmation page")
            if not ok:
                raise RuntimeError("VA Confirmation page not found")
            self.check_stop(); self.ensure_session_alive()

            # S7: Final confirm
            self.manager.update_status("S7: Confirmation → Continue (to PIN)…")
            if not self._click_continue():
                raise RuntimeError("VA final Continue click failed")
            self.check_stop(); self.ensure_session_alive()

            # S8: PIN via ADB
            self.manager.update_status("S8: PIN via ADB…")
            self.run_adb(["shell", "input", "text", self.default_pin], wait=1.5)
            self.ensure_session_alive()

            # S9: Result
            success, msg = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"{'✅ SUCCESS' if success else '❌ FAILED'}: {msg}")

            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            time.sleep(self.profile.grace(0.5))
            self.take_screenshot(ticket_number, folder="Rscreenshots")

            if success:
                self._return_to_main_menu(ticket_number=ticket_number)
            else:
                self.manager.update_status("❌ Transfer failed — force-closing app for clean restart")
                try:
                    self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
                except Exception as exc:
                    self.logger.debug(f"force-stop after failure skipped: {exc}")

            return success

        except UserStopException as exc:
            self.manager.update_status(f"🛑 {exc}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

        except Exception as exc:
            self.manager.update_status(f"E-wallet transfer failed: {exc}")
            self.take_screenshot(ticket_number, reason=f"ERR-ewallet-{type(exc).__name__}")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

    # -----------------------------------------------------------------------
    # 🏛️ INTERBANK TRANSFER FLOW
    # ⚠️ DEVICE 1 DIFFERENCE: NO "Transaction Purpose" step (S9 skipped)
    # -----------------------------------------------------------------------

    _BANKS_3TAB = {"dmn", "danamon", "ocbc", "ocbc nisp", "permata", "sumut"}

    def interbank_transfer_flow(self, accnum: Any, amount: Any,
                                bank_name: str,
                                player_name: Optional[str] = None,
                                ticket_number: Optional[str] = None) -> bool:
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        self.manager.update_status(f"Interbank → {bank_name} / {accnum} / Rp{amount}")

        try:
            # S1: Other Banks
            self.manager.update_status("S1: Other Banks…")
            if not self._click_text(_TEXT_OTHER_BK, coords_ratio=(0.5, 0.25)):
                raise RuntimeError("Other Banks button not found")
            if not self._wait_for_new_ben_list(self.profile.adapt(12)):
                raise RuntimeError("New beneficiary list (interbank) not shown")
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S2: New beneficiary
            self.manager.update_status("S2: New beneficiary…")
            if not self._click_new_beneficiary():
                raise RuntimeError("Could not click new beneficiary (interbank)")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Search Bank", className="android.widget.EditText").exists(timeout=0), "Search Bank"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(12), description="Search Bank field")
            if not ok:
                raise RuntimeError("Search Bank field not found")
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S3: Search bank name
            self.manager.update_status(f"S3: Searching '{bank_name}'…")
            sf = (self.d(text="Search Bank", className="android.widget.EditText")
                  if self.d(text="Search Bank", className="android.widget.EditText").exists(timeout=0)
                  else self.d(className="android.widget.EditText"))
            sf.click(); sf.clear_text(); sf.set_text(bank_name)
            time.sleep(self.profile.grace(1.0))
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S4: Select bank (OPTIMIZED: Tab/Enter with delays)
            self.manager.update_status("S4: Selecting bank…")
            tabs = 3 if bank_name.lower() in self._BANKS_3TAB else 2
            
            # Add delays between each tab
            for i in range(tabs):
                self.d.shell("input keyevent 61")  # Tab
                time.sleep(0.3)  # Delay after each tab
            
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "66"], wait=1.4)  # Enter with increased delay
            time.sleep(0.3)  # Extra delay after enter
            time.sleep(0.2)
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))
            # S5: Beneficiary account
            self.manager.update_status("S5: Account number…")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Beneficiary Account No.", className="android.widget.EditText").exists(timeout=0), "ben acc"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(15), description="beneficiary account field")
            if not ok:
                raise RuntimeError("Beneficiary account field not found")
            af = (self.d(text="Beneficiary Account No.", className="android.widget.EditText")
                  if self.d(text="Beneficiary Account No.", className="android.widget.EditText").exists(timeout=0)
                  else self.d(className="android.widget.EditText"))
            af.click(); af.clear_text(); af.set_text(str(accnum))
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S6: Continue → amount page
            self.manager.update_status("S6: Continue…")
            if not self.d(text="Continue").wait(timeout=self.profile.adapt(15)):
                raise Exception("Continue btn not found")
            self.d(text="Continue").click()
            time.sleep(self.profile.grace(1.5))
            
            # S5b: NAME VERIFICATION — beneficiary name should now resolve
            # on screen after the account number is entered.
            self._verify_beneficiary_name(player_name, f"Interbank ({bank_name})", transfer_type="interbank")

            
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Amount", className="android.widget.EditText").exists(timeout=0), "Amount"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(15), description="amount field")
            if not ok:
                raise RuntimeError("Amount field not found")
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S7: Amount
            self.manager.update_status(f"S7: Amount Rp{amount}…")
            amf = (self.d(text="Amount", className="android.widget.EditText")
                   if self.d(text="Amount", className="android.widget.EditText").exists(timeout=0)
                   else self.d(className="android.widget.EditText"))
            amf.click(); amf.clear_text(); amf.set_text(str(amount))
            self.d.press("back")  # ⚡ Dismiss keyboard
            time.sleep(0.25)  # Delay after back press
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.0))

            # S8: Transfer Method (optional)
            self.manager.update_status("S8: Transfer Method (if present)…")
            ok, who = self._smart_wait(
                [(lambda: self.d(text="Transfer Method", className="android.widget.EditText").exists(timeout=0), "Transfer Method")] + self._continue_conditions(),
                timeout=self.profile.adapt(12), description="Transfer Method or Continue"
            )
            if who == "Transfer Method":
                mf = self.d(text="Transfer Method", className="android.widget.EditText")
                mf.click()
                self.run_adb(["shell", "input", "keyevent", "61"], wait=0.8)  # Tab with increased delay
                time.sleep(0.2)  # Extra delay after tab
                self.run_adb(["shell", "input", "keyevent", "61"], wait=0.8)  # Tab with increased delay
                time.sleep(0.2)  # Extra delay after tab
                self.run_adb(["shell", "input", "keyevent", "66"], wait=1.0)  # Enter with increased delay
                time.sleep(0.2)  # Extra delay after enter
                time.sleep(0.2)
                self.d.hide_keyboard()
            self.check_stop(); self.ensure_session_alive()
            time.sleep(self.profile.grace(1.5))
            # ⚠️ NO S9 "Transaction Purpose" HERE — Device 1's BCA app
            # does not show that screen. Goes straight to Review Continue.

            # S10: Review Continue
            self.manager.update_status("S10: Review → Continue…")
            if not self._wait_for_continue(self.profile.adapt(15)):
                raise RuntimeError("Review Continue not found")
            if not self._click_continue():
                raise RuntimeError("Review Continue click failed")
            time.sleep(self.profile.grace(1.5))

            # S11: Confirmation page → final Continue
            self.manager.update_status("S11: Confirmation → Continue (to PIN)…")
            ok, _ = self._smart_wait([
                (lambda: self._is_confirmation_page(), "Confirmation header"),
                (lambda: self._wait_for_continue_exists(), "Continue visible"),
            ], timeout=self.profile.adapt(12), description="interbank confirm page")
            if not ok:
                raise RuntimeError("Interbank Confirmation page not found")
            if not self._click_continue():
                raise RuntimeError("Interbank final Continue click failed")
            self.check_stop()
            time.sleep(self.profile.grace(0.5))  # small settle delay before PIN entry

            # S12: PIN
            self.manager.update_status("S12: PIN via ADB…")
            self.run_adb(["shell", "input", "text", self.default_pin], wait=1.5)

            # S13: Result
            success, msg = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"{'✅ SUCCESS' if success else '❌ FAILED'}: {msg}")

            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            time.sleep(self.profile.grace(0.5))
            self.take_screenshot(ticket_number, folder="Rscreenshots")

            if success:
                self._return_to_main_menu(ticket_number=ticket_number)
            else:
                self.manager.update_status("❌ Transfer failed — force-closing app for clean restart")
                try:
                    self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
                except Exception as exc:
                    self.logger.debug(f"force-stop after failure skipped: {exc}")

            return success

        except UserStopException as exc:
            self.manager.update_status(f"🛑 {exc}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

        except Exception as exc:
            self.manager.update_status(f"Interbank transfer failed: {exc}")
            self.take_screenshot(ticket_number, reason=f"ERR-interbank-{type(exc).__name__}")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            time.sleep(self.profile.grace(1))
            raise

    # -----------------------------------------------------------------------
    # 🔢 PIN entry
    # -----------------------------------------------------------------------

    def _enter_pin_press(self, pin: str):
        """BCA bank-transfer PIN: PRESS the on-screen number buttons one by one
        (same method as BNI). Never types the PIN with `adb input text`.
        If a button cannot be read, the remaining digits are tapped by screen
        position, always in PIN order and never restarting from the first digit."""
        pin = str(pin)
        for i, digit in enumerate(pin):
            btn = self.d(text=digit)
            # first digit: give the PIN screen a moment to finish loading
            if btn.wait(timeout=3 if i == 0 else 1):
                btn.click()
                time.sleep(0.2)
            else:
                self.logger.warning(f"⚠️ PIN button '{digit}' not found, tapping remaining digits by position")
                self._tap_pin_by_position(pin[i:])
                return
        self.logger.debug("✅ PIN entered by pressing digit buttons")

    def _tap_pin_by_position(self, digits: str):
        layout = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], ["*", "0", "#"]]
        pos = {d: (ri, ci) for ri, row in enumerate(layout) for ci, d in enumerate(row)}
        col_ratios = [0.174, 0.501, 0.836]
        base_y_r, row_h_r = 0.78, 0.09
        for digit in digits:
            if digit not in pos:
                self.logger.error(f"❌ PIN digit '{digit}' not on keypad")
                return
            ri, ci = pos[digit]
            x = self.profile.coord(col_ratios[ci], 0)[0]
            y = int(self.profile.height * (base_y_r + ri * row_h_r))
            self.d.click(x, y)
            time.sleep(0.25)

    def _enter_pin(self, pin: str):
        pin = str(pin)

        # S1: Digit buttons (INSTANT CHECK)
        try:
            for digit in pin:
                btn = self.d(text=digit)
                if btn.exists(timeout=0):
                    btn.click()
                    time.sleep(0.15)
                else:
                    raise ValueError(f"Digit '{digit}' not found instantly")
            self.logger.debug("✅ PIN via digit buttons")
            return
        except Exception as exc:
            self.logger.debug(f"PIN S1 (UI Buttons) skipped: {exc}")

        # S2: Scaled coordinate numpad
        self.logger.warning("⚠️ PIN: scaled coordinate numpad")
        try:
            base_y_r   = 0.78
            row_h_r    = 0.09
            col_ratios = [0.174, 0.501, 0.836]
            layout     = [["1","2","3"],["4","5","6"],["7","8","9"],["*","0","#"]]
            remaining  = list(pin)
            for ri, row in enumerate(layout):
                for ci, digit in enumerate(row):
                    count = remaining.count(digit)
                    if count:
                        x = self.profile.coord(col_ratios[ci], 0)[0]
                        y = int(self.profile.height * (base_y_r + ri * row_h_r))
                        for _ in range(count):
                            self.d.click(x, y)
                            time.sleep(0.15)
                        remaining = [c for c in remaining if c != digit]
            if not remaining:
                self.logger.debug("✅ PIN via coordinate grid")
                return
        except Exception as exc:
            self.logger.debug(f"PIN S2 (Coordinates) skipped: {exc}")

        # S3: ADB fallback
        self.logger.warning("⚠️ PIN: ADB input fallback")
        self.run_adb(["shell", "input", "text", pin], wait=1.5)

    # -----------------------------------------------------------------------
    # Cleanup / counters
    # -----------------------------------------------------------------------

    def cleanup_resources(self, intensity: str = "light") -> bool:
        try:
            self.run_adb(["shell", "rm", "-rf", f"/data/data/{self.package_name}/cache/"], wait=0.2)
            return True
        except Exception:
            return False

    def reset_operation_counter(self):
        self.operation_count = 0

    def get_operation_count(self) -> int:
        return self.operation_count