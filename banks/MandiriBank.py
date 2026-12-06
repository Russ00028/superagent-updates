# mandiri_bank.py - v6 UPGRADED: SMART WAITS + HUMAN-LIKE + HOME PARKING + BALANCE SCRAPING + NAME VERIFICATION
# KEY UPGRADES MERGED:
# 1. HOME-MENU PARKING: Returns to home screen after every transaction.
# 2. AUTO-RELOGIN (SOFT REFRESH): Pull-down refresh catches silent logouts instantly.
# 3. BALANCE SCRAPING: Auto-reveals "Saldo", scrapes it, and saves to 'Bscreenshots'.
# 4. PYINSTALLER-SAFE SCREENSHOTS: Paths anchored to script dir, supports subfolders (Bscreenshots/Rscreenshots).
# 5. PRESERVED: Human-like jitter, native typing, NO ADB for PIN, and exact XML fixes.
# 6. NAME VERIFICATION: Extracts the beneficiary name shown on the screen after account
#    number entry and fuzzy-matches it against the expected player_name before the flow
#    is allowed to continue toward amount entry / PIN.
import ctypes
import sys
import time
import os
import subprocess
import re
import difflib
import logging
import random
import xml.etree.ElementTree as ET
from typing import Callable, List, Optional, Tuple, Any
import uiautomator2 as u2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from BCABank import BankBase

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------
class UserStopException(Exception):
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
# UI text / resource-id constants
# ---------------------------------------------------------------------------
_SUCCESS_TEXTS = ["sukses", "Transaksi berhasil", "Transaksi Berhasil",
                  "Transfer Successful", "Transaction Successful", "Transfer Berhasil",
                  "success", "berhasil", "Done"]
_FAIL_TEXTS    = ["gagal", "failed", "Gagal", "Failed"]
_RID = {
    "acc_field":     "id.bmri.livin:id/tf_acc_number",
    "acc_input":     "id.bmri.livin:id/textInputEditText",
    "bank_field":    "id.bmri.livin:id/tf_bank",
    "search_field":  "id.bmri.livin:id/et_search",
    "btn_next":      "id.bmri.livin:id/btn_next",
    "btn_done":      "id.bmri.livin:id/btn_done",
    "new_dest":      "id.bmri.livin:id/btn_new_destination",
    "amt_field":     "id.bmri.livin:id/tf_amount",
    "btn_confirm":   "id.bmri.livin:id/btn_confirmation_total",
    "transfer_menu": "id.bmri.livin:id/tv_title_menu_item_core_ui",
}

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
        self.width: int = 720
        self.height: int = 1600
        self.oem: str = "stock"
        self.android_version: int = 10
        self.anim_factor: float = 1.0
        self.is_wifi: bool = False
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
        op_m = {"xml_dump": 2.5, "login": 2.0, "transfer": 2.2, "pin": 1.6, "generic": 1.0}.get(op, 1.0)
        wifi_m = 2.2 if self.is_wifi else 1.0
        slow_m = 1.5 if self.is_slow_device else 1.0
        return int(base * op_m * wifi_m * slow_m)

    def coord(self, rx: float, ry: float) -> Tuple[int, int]:
        return int(self.width * rx), int(self.height * ry)

# ---------------------------------------------------------------------------
# MandiriBank
# ---------------------------------------------------------------------------
class MandiriBank(BankBase):
    def __init__(self, manager, device_ip: Optional[str] = None, bank_variant: str = "Mandiri 1"):
        self.manager = manager
        self.bank_name = bank_variant
        self.device_ip = device_ip
        self.package_name = "id.bmri.livin"
        self.operation_count = 0
        self.d: Optional[u2.Device] = None
        self.profile = DeviceProfile()
        self.profile.is_wifi = bool(device_ip)
        self.default_password = os.getenv("MANDIRI_PASSWORD", "Bb778899")
        self.default_pin = os.getenv("MANDIRI_PIN", "789789")
        # ✅ v5: State sharing for Mpobot.py
        self.last_screenshot = None
        self.last_balance = None
        self.last_balance_screenshot = None
        self._setup_logging()
        self.hide_console()

    def _setup_logging(self):
        tag = self.device_ip or "usb"
        self.logger = logging.getLogger(f"MandiriBank.{tag}")
        self.logger.setLevel(logging.DEBUG)
        if not self.logger.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            self.logger.addHandler(h)

    def hide_console(self):
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32")
                u32 = ctypes.WinDLL("user32")
                hwnd = k32.GetConsoleWindow()
                if hwnd: u32.ShowWindow(hwnd, 0)
            except Exception: pass

    def check_stop(self):
        if not getattr(self.manager, "is_running", True):
            raise UserStopException("Operation stopped by user")

    # -----------------------------------------------------------------------
    # 🤖 HUMAN-LIKE ENGINE (Anti-Bot / Anti-Freeze)
    # -----------------------------------------------------------------------
    def _human_click(self, element):
        """Clicks an element with slight random coordinate jitter to bypass bot detection."""
        try:
            bounds = element.info.get("bounds", {})
            if bounds:
                center_x = (bounds["left"] + bounds["right"]) // 2
                center_y = (bounds["top"] + bounds["bottom"]) // 2
                jitter_x = center_x + random.randint(-8, 8)
                jitter_y = center_y + random.randint(-8, 8)
                self.d.click(jitter_x, jitter_y)
            else:
                element.click()
            time.sleep(random.uniform(0.25, 0.45))  # Human reaction time
            return True
        except Exception:
            return False

    def _type_human(self, element, text: str, clear_first: bool = True) -> bool:
        """Types text like a human: Clicks, waits for keyboard, uses native set_text."""
        try:
            if not text: return True
            clean_text = str(text).strip()
            self._human_click(element)
            time.sleep(random.uniform(0.3, 0.6))  # Wait for soft keyboard
            if clear_first:
                try: element.clear_text()
                except Exception: pass
                time.sleep(random.uniform(0.15, 0.3))
            # Native typing (Safe from ADB security flags)
            try:
                element.set_text(clean_text)
            except Exception:
                self.d.send_keys(clean_text, clear=False)
            time.sleep(random.uniform(0.3, 0.6))  # Human pause after typing
            return True
        except Exception as e:
            self.logger.error(f"[!] Human typing failed: {e}")
            return False

    def _enter_pin_human(self, pin: str):
        """Enters PIN using UI buttons with human-like randomized delays. NO ADB."""
        pin = str(pin)
        try:
            for digit in pin:
                btn = self.d(text=digit)
                if btn.exists(timeout=0):
                    self._human_click(btn)
                    time.sleep(random.uniform(0.2, 0.4))  # Human pause between digits
                else:
                    raise ValueError(f"Digit '{digit}' not found")
            self.logger.debug("✅ PIN entered via human-like digit buttons")
            return
        except Exception as exc:
            self.logger.debug(f"PIN S1 skipped: {exc}")

        self.logger.warning("⚠️ PIN: falling back to coordinate grid")
        try:
            base_y_r = 0.807
            row_h_r = 0.09
            col_ratios = [0.171, 0.501, 0.834]
            layout = [["1","2","3"],["4","5","6"],["7","8","9"],["*","0","#"]]
            remaining = list(pin)
            for ri, row in enumerate(layout):
                for ci, digit in enumerate(row):
                    count = remaining.count(digit)
                    if count:
                        x = self.profile.coord(col_ratios[ci], 0)[0]
                        y = int(self.profile.height * (base_y_r + ri * row_h_r))
                        for _ in range(count):
                            jitter_x = x + random.randint(-10, 10)
                            jitter_y = y + random.randint(-10, 10)
                            self.d.click(jitter_x, jitter_y)
                            time.sleep(random.uniform(0.2, 0.4))
                        remaining = [c for c in remaining if c != digit]
            if not remaining:
                self.logger.debug("✅ PIN via human-like coordinate grid")
                return
        except Exception as exc:
            self.logger.debug(f"PIN S2 skipped: {exc}")

        self.logger.error("❌ PIN entry failed. Do not use ADB for PINs on Mandiri.")

    # -----------------------------------------------------------------------
    # ⚡ CORE: Smart multi-condition poller
    # -----------------------------------------------------------------------
    def _smart_wait(self, conditions: List[Tuple[Callable[[], bool], str]], timeout: int = 20, description: str = "element") -> Tuple[bool, str]:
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

    def _wait_for_button_enabled(self, button_text: str, timeout: int = 10, resource_id: Optional[str] = None, next_indicator: Optional[Any] = None) -> Optional[Any]:
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if next_indicator is not None:
                try:
                    if next_indicator.exists(timeout=0): return None
                except Exception: pass
            if resource_id:
                try:
                    btn = self.d(resourceId=resource_id)
                    if btn.exists(timeout=0) and btn.info.get("enabled", False): return btn
                except Exception: pass
            try:
                elem = self.d(text=button_text)
                if elem.exists(timeout=0):
                    node = elem
                    while node and not node.info.get("clickable", False): node = node.parent()
                    if node and node.info.get("enabled", False): return node
            except Exception: pass
            time.sleep(interval)
        return None

    def _get_child_field(self, parent_rid: str, child_rid: str = _RID["acc_input"], timeout: int = 10) -> Optional[Any]:
        container = self.d(resourceId=parent_rid)
        if container.exists(timeout=0):
            child = container.child(resourceId=child_rid)
            if child.exists(timeout=0): return child
        generic = self.d(className="android.widget.EditText")
        if generic.exists(timeout=0): return generic
        return None

    def _find_clickable_parent(self, element):
        try:
            p = element.parent()
            while p and not p.info.get("clickable", False): p = p.parent()
            return p
        except Exception: return None

    def _find_element_by_dump(self, text: str) -> Tuple[Optional[int], Optional[int]]:
        try:
            raw = self.d.dump_hierarchy(compressed=True)
            xml = raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
            root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
            for node in root.iter():
                if node.get("text") and text.lower() in node.get("text").lower():
                    b = node.get("bounds", "")
                    nums = list(map(int, re.findall(r"\d+", b)))
                    if len(nums) == 4:
                        return (nums[0] + nums[2]) // 2, (nums[1] + nums[3]) // 2
        except Exception as exc:
            self.logger.debug(f"Dump parse: {exc}")
        return None, None

    def _click_text(self, texts: List[str], coords_ratio: Optional[Tuple[float, float]] = None, timeout: int = 10) -> bool:
        for txt in texts:
            try:
                elem = self.d(text=txt)
                if elem.exists(timeout=0):
                    self._human_click(elem)
                    return True
            except Exception as exc:
                self.logger.debug(f"_click_text [{txt}]: {exc}")
        if coords_ratio:
            ax, ay = self.profile.coord(*coords_ratio)
            self.d.click(ax + random.randint(-5, 5), ay + random.randint(-5, 5))
            time.sleep(random.uniform(0.25, 0.45))
            return True
        return False

    def _click_rid(self, rid: str, timeout: int = 10) -> bool:
        try:
            elem = self.d(resourceId=rid)
            if elem.exists(timeout=0):
                self._human_click(elem)
                return True
        except Exception as exc:
            self.logger.debug(f"_click_rid [{rid}]: {exc}")
        return False

    def check_transfer_success(self, timeout: int = 25) -> Tuple[bool, str]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for t in _SUCCESS_TEXTS:
                if self.d(textContains=t).exists(timeout=0): return True, t
            for t in _FAIL_TEXTS:
                if self.d(textContains=t).exists(timeout=0): return False, t
            time.sleep(0.25)
        return False, "Timeout waiting for result"

    def run_adb(self, cmd: list, wait: float = 0.2, retries: int = 1) -> bool:
        if not self.d: self.setup_device()
        shell_cmd = " ".join(cmd[1:] if cmd and cmd[0] == "shell" else cmd)
        for attempt in range(max(1, retries + 1)):
            try:
                self.d.shell(shell_cmd)
                if wait: time.sleep(wait)
                return True
            except Exception as exc:
                self.logger.warning(f"ADB attempt {attempt+1}: {exc}")
                if attempt >= retries: raise
                time.sleep(0.3 * (attempt + 1))
        return False

    def kill_uiautomator_server(self):
        try:
            base = ["adb"] + (["-s", self.device_ip] if self.device_ip else [])
            run_hidden(base + ["shell", "am", "force-stop", "com.wetest.uia2"], capture_output=True)
            time.sleep(0.5)
        except Exception: pass

    def setup_device(self):
        self.kill_uiautomator_server()
        try:
            self.d = u2.connect(self.device_ip) if self.device_ip else u2.connect()
            self.d.implicitly_wait(_BANK_IMPLICIT_WAIT)
            self.d.shell("svc power stayon true")
            info = self.d.info
            self.profile.width = info.get("displayWidth", 720)
            self.profile.height = info.get("displayHeight", 1600)
            self._detect_device_profile()
            self.manager.log_message(f"📱 Connected {self.bank_name}: {self.profile.width}×{self.profile.height} OEM={self.profile.oem} wifi={self.profile.is_wifi}", "info")
        except Exception as exc:
            self.manager.log_message(f"❌ Device connection failed: {exc}", "error")
            self.d = None
            raise

    def _detect_device_profile(self):
        try:
            brand = self.d.shell("getprop ro.product.brand").output.strip().lower()
            ver = self.d.shell("getprop ro.build.version.release").output.strip()
            anim = self.d.shell("settings get global window_animation_scale").output.strip()
            self.profile.android_version = int(ver.split(".")[0]) if ver else 10
            hardware = self.d.shell("getprop ro.hardware").output.strip().lower()
            board = self.d.shell("getprop ro.product.board").output.strip().lower()
            slow_chipsets = ["mt6765", "mt6762", "mt6739", "sc9863", "qcs404"]
            if any(x in brand for x in ["xiaomi", "redmi", "poco"]): self.profile.oem = "miui"; self.profile.anim_factor = 1.2
            elif "samsung" in brand: self.profile.oem = "oneui"; self.profile.anim_factor = 1.15
            elif any(x in brand for x in ["huawei", "honor"]): self.profile.oem = "emui"; self.profile.anim_factor = 1.1
            elif any(x in brand for x in ["realme", "oppo", "vivo"]): self.profile.oem = "realme"; self.profile.anim_factor = 1.1
            else: self.profile.oem = "stock"; self.profile.anim_factor = 1.0
            try:
                mem = self.d.shell("cat /proc/meminfo | grep MemTotal").output
                mb = int(re.search(r'\d+', mem).group()) // 1024
                if mb < 3000 or any(chip in hardware or chip in board for chip in slow_chipsets):
                    self.profile.is_slow_device = True
            except Exception: pass
            try:
                scale = float(anim)
                if scale > 1.0: self.profile.anim_factor *= scale
            except (ValueError, TypeError): pass
        except Exception as exc:
            self.logger.debug(f"Profile detection skipped: {exc}")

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

    def ensure_session_alive(self, max_retries: int = 0) -> bool:
        try:
            if not self.d: return False
            self.d.app_current()
            return True
        except Exception: return False

    def quit_device(self):
        if self.d:
            try: self.d.service.stop()
            except Exception: pass
            self.d = None
            time.sleep(0.4)

    def cleanup_resources(self, intensity: str = "light") -> bool:
        try:
            self.run_adb(["shell", "rm", "-rf", f"/data/data/{self.package_name}/cache/"], wait=0.2)
            return True
        except Exception: return False

    # -----------------------------------------------------------------------
    # 👤 NAME VERIFICATION (Regex XML Parsing + Fuzzy Match)
    # -----------------------------------------------------------------------
    def _extract_name_by_regex(self) -> Optional[str]:
        """
        Extract the beneficiary name shown on Mandiri Livin's transfer screen.
        Tries known resource IDs first, then falls back to regex/XML scanning.
        """
        try:
            # === STEP 1: Resource-ID lookup ===
            res_ids = [
                "id.bmri.livin:id/tf_beneficiary_name",
                "id.bmri.livin:id/tv_beneficiary_name",
                "id.bmri.livin:id/tv_account_name",
                "id.bmri.livin:id/tf_account_name",
            ]
            for res_id in res_ids:
                try:
                    elem = self.d(resourceId=res_id)
                    if elem.exists(timeout=0.5):
                        name = (elem.get_text() or "").strip()
                        if name and 3 <= len(name) <= 50:
                            return name
                except Exception:
                    pass

            # === STEP 2: XML fallback ===
            try:
                raw = self.d.dump_hierarchy(compressed=True)
                xml_content = raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
            except Exception:
                return None

            if not xml_content:
                return None

            excluded = {
                "TRANSFER KE PENERIMA BARU", "PENERIMA BARU", "SUMBER DANA",
                "JUMLAH TRANSFER", "METODE TRANSFER", "CATATAN", "LANJUTKAN",
                "IDR", "RP", "TRANSFER SEKARANG", "DANA", "OVO", "GOPAY",
                "LINKAJA", "SHOPEEPAY", "SAKUKU", "PILIH BANK", "MANDIRI",
                "LIVIN", "BERANDA", "PIN", "MASUKKAN PIN", "TRANSFER RUPIAH",
                "KONFIRMASI", "LANJUT TRANSFER", "SELESAI", "BANK MANDIRI",
                "NOMOR REKENING", "NAMA PENERIMA", "REKENING TUJUAN",
            }

            try:
                root = ET.fromstring(xml_content.encode("utf-8", errors="ignore"))
            except ET.ParseError:
                root = None

            if root is not None:
                try:
                    screen_height = self.d.info.get("displayHeight", self.profile.height)
                except Exception:
                    screen_height = self.profile.height
                min_y = int(screen_height * 0.10)
                max_y = int(screen_height * 0.50)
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
                            is_title_case = text.istitle() or text.isupper()
                            candidates.append((top, is_title_case, text.strip()))
                if candidates:
                    candidates.sort(key=lambda x: (not x[1], x[0]))
                    return candidates[0][2]

            # === STEP 3: Last-resort regex ===
            name_pattern = r'text="([A-Z]{2,}(?:\s+[A-Z]+)*)"'
            excluded_flat = list(excluded)
            for name in re.findall(name_pattern, xml_content):
                name = name.strip()
                if (3 <= len(name) <= 50 and
                    name not in excluded_flat and
                    not any(ex in name for ex in excluded_flat) and
                    not name.isdigit() and
                    not re.match(r'^\d+[\s\-]+\d+[\s\-]+\d+', name)):
                    return name
            return None
        except Exception as e:
            self.logger.debug(f"Regex name extraction failed: {e}")
            return None

    def verify_account_name_u2(self, expected_name: str, threshold: float = 85.0) -> Tuple[Optional[bool], Optional[str]]:
        try:
            extracted = self._extract_name_by_regex()
            if not extracted:
                return None, None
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
            root.withdraw()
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
            try:
                ans = input(f"⚠️ Name issue. Expected: '{expected}', Got: '{extracted}'. Proceed? (y/n): ").strip().lower()
                return ans in ['y', 'yes']
            except Exception:
                return False

    def _verify_beneficiary_name(self, player_name: Optional[str],
                                  transfer_label: str) -> None:
        if not player_name:
            return
        self.manager.update_status(f"🔍 Verifying beneficiary name ({transfer_label})...")
        result, extracted = self.verify_account_name_u2(player_name, threshold=85.0)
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
    # ✅ v5: BALANCE SCRAPING & HOME PARKING
    # -----------------------------------------------------------------------
    def _reveal_and_scrape_balance(self, ticket_number: Optional[str] = None, timeout: int = 5) -> Optional[str]:
        self.last_balance = None
        self.last_balance_screenshot = None
        try:
            self.logger.debug("👁️ Attempting to reveal and scrape Mandiri balance...")
            xp_eye = self.d.xpath("//android.widget.TextView[contains(@text, 'Saldo')]/parent::*//android.widget.ImageView[@clickable='true' or contains(@content-desc, 'lihat') or contains(@content-desc, 'eye')]")
            if xp_eye.wait(timeout=3):
                xp_eye.click()
                time.sleep(self.profile.grace(0.5))
            else:
                xp_saldo = self.d.xpath("//android.widget.TextView[contains(@text, 'Saldo')]")
                if xp_saldo.wait(timeout=2):
                    xp_saldo.click()
                    time.sleep(self.profile.grace(0.5))
            deadline = time.time() + timeout
            balance_text = None
            while time.time() < deadline:
                xp_balance = self.d.xpath("//android.widget.TextView[contains(@text, 'Rp') or contains(@text, 'IDR') or matches(@text, '^[\\d.,]+$')]")
                for node in xp_balance.all():
                    txt = node.info.get("text", "")
                    if txt and any(char.isdigit() for char in txt) and "•" not in txt and "Saldo" not in txt:
                        balance_text = txt.strip()
                        break
                if balance_text:
                    break
                time.sleep(0.3)
            if balance_text:
                self.logger.info(f"✅ Mandiri Balance scraped successfully: {balance_text}")
                safe_amt = balance_text.replace(".", "_").replace(",", "_").replace(" ", "").replace("Rp", "")
                ss_path = self.take_screenshot(ticket_number, reason=f"balance-{safe_amt}", folder="Bscreenshots", set_as_last=False)
                self.last_balance = balance_text
                self.last_balance_screenshot = ss_path
                return balance_text
            else:
                self.logger.warning("⚠️ Mandiri Balance text did not reveal in time.")
                self.take_screenshot(ticket_number, reason="balance-reveal-failed", folder="Bscreenshots_Failed", set_as_last=False)
                return None
        except Exception as exc:
            self.logger.debug(f"_reveal_and_scrape_balance skipped: {exc}")
            return None

    def _return_to_main_menu(self, ticket_number: Optional[str] = None, timeout: int = 15) -> bool:
        try:
            ok, who = self._smart_wait([
                (lambda: self.d(text="Beranda").exists(timeout=0), "Beranda"),
                (lambda: self.d(resourceId="id.bmri.livin:id/bottom_nav_home").exists(timeout=0), "Beranda rid"),
            ], timeout=5, description="Return to home button")
            if ok:
                if who == "Beranda rid":
                    self.d(resourceId="id.bmri.livin:id/bottom_nav_home").click()
                else:
                    btn = self.d(text=who)
                    if btn.exists(timeout=0):
                        btn.click()
                    else:
                        x, y = self._find_element_by_dump(who)
                        if x and y:
                            self.d.click(x, y)
                time.sleep(self.profile.grace(0.6))
            else:
                self.logger.debug("⚠️ Home button not found, pressing back...")
                for _ in range(3):
                    self.d.press("back")
                    time.sleep(self.profile.grace(0.4))
                    if self.d(text="Transfer\nRupiah").exists(timeout=0):
                        break
            ok2, _ = self._smart_wait([
                (lambda: self.d(text="Transfer\nRupiah").exists(timeout=0), "Transfer Rupiah"),
            ], timeout=timeout, description="Home menu Transfer button")
            if ok2:
                self.logger.debug("✅ Parked on Mandiri home menu — no relogin needed next time")
                self._reveal_and_scrape_balance(ticket_number=ticket_number)
            else:
                self.logger.warning("⚠️ 'Transfer Rupiah' not visible after return — session may be broken")
            return ok2
        except Exception as exc:
            self.logger.debug(f"_return_to_main_menu: {exc}")
            return False

    # -----------------------------------------------------------------------
    # ✅ v5: PYINSTALLER-SAFE SCREENSHOTS WITH SUBFOLDERS
    # -----------------------------------------------------------------------
    def take_screenshot(self, ticket_number: str = "", reason: str = "", folder: str = "", set_as_last: bool = True) -> str:
        import io
        from PIL import Image
        safe = "".join(c for c in str(ticket_number) if c.isalnum() or c in "-_")
        safe_reason = "".join(c for c in str(reason) if c.isalnum() or c in "-_")
        tag = f"_{safe_reason}" if safe_reason else ""
        fname = f"{safe or 'tx'}{tag}_{int(time.time())}.png"
        base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
        target_folder = os.path.join(base_dir, "screenshots", folder) if folder else os.path.join(base_dir, "screenshots")
        path = os.path.join(target_folder, fname)
        os.makedirs(target_folder, exist_ok=True)
        if not self.d:
            logging.debug("📸 Screenshot failed: no device connected")
            return ""
        cmd = ["adb"]
        if self.device_ip:
            cmd += ["-s", self.device_ip]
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
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                                     startupinfo=startupinfo, creationflags=creationflags)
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

    # -----------------------------------------------------------------------
    # ✅ v5: LOGIN WITH SOFT REFRESH & FAST PATH
    # -----------------------------------------------------------------------
    def ensure_logged_in(self, ticket_number: Optional[str] = None) -> bool:
        self.check_stop()
        if not self.ensure_session_alive():
            self.logger.warning("⚠️ Device session dead. Reconnecting...")
            self.setup_device()
        if self.d and (self.d(text="Login").exists(timeout=0) or self.d(text="Masuk").exists(timeout=0)):
            self.logger.info("🔄 Detected login screen. Triggering full relogin...")
            self.login_sequence(ticket_number=ticket_number)
            return True
        is_on_home_screen = self.d(text="Transfer\nRupiah").exists(timeout=0)
        if is_on_home_screen:
            try:
                self.logger.debug("🔄 Performing soft refresh (pull-down) to validate session...")
                cx = self.profile.width // 2
                start_y = int(self.profile.height * 0.25)
                end_y = int(self.profile.height * 0.75)
                self.d.swipe(cx, start_y, cx, end_y, duration=0.15)
                time.sleep(self.profile.grace(0.5))
            except Exception as exc:
                self.logger.debug(f"Soft refresh swipe skipped: {exc}")
            session_expired_texts = ["Sesi Anda telah berakhir", "Session expired", "Anda telah logout", "Login"]
            for txt in session_expired_texts:
                if self.d(textContains=txt).exists(timeout=1):
                    self.logger.info(f"🔄 Detected '{txt}'. Triggering full relogin...")
                    for ok_txt in ["OK", "Tutup", "Ya"]:
                        if self.d(text=ok_txt).exists(timeout=1):
                            self.d(text=ok_txt).click()
                            time.sleep(0.5)
                            break
                    self.login_sequence(ticket_number=ticket_number)
                    break
            return True
        self.logger.warning("⚠️ Not on home menu. Letting login_sequence handle it...")
        self.login_sequence(ticket_number=ticket_number)
        return True

    def login_sequence(self, password: Optional[str] = None, ticket_number: Optional[str] = None):
        self.check_stop()
        pwd = password or self.default_password
        # ⚡ FAST PATH: Skip restart if already on Transfer menu
        if self.d and self._own_app_in_front():
            try:
                is_on_home = (
                    self.d(text="Transfer\nRupiah").exists or
                    self.d(resourceId="id.bmri.livin:id/tv_title_menu_item_core_ui", text="Transfer\nRupiah").exists
                )
                if is_on_home:
                    self.manager.update_status("✅ Fast-path: Already logged in — skipping restart")
                    return
            except Exception as e:
                self.logger.debug(f"Fast-path check skipped due to: {e}")
        self.manager.update_status("Setting up device…")
        self.setup_device()
        if self.d is None:
            raise RuntimeError("Device connection failed")
        self.run_adb(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], wait=0.1)
        self.run_adb(["shell", "input", "keyevent", "KEYCODE_MENU"], wait=0.1)
        try:
            self.manager.update_status("Closing app…")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            self.check_stop()
            self.manager.update_status("Opening Mandiri Livin'…")
            self.run_adb(["shell", "am", "start", "-n", f"{self.package_name}/com.bankmandiri.md.presentation.ui.MainActivity"], wait=0)
            time.sleep(self.profile.grace(1.5))
            ok, who = self._smart_wait([
                (lambda: self.d(text="Login").exists, "Login"),
                (lambda: self.d(text="Masuk").exists, "Masuk"),
                (lambda: self.d(className="android.widget.EditText").exists, "EditText"),
            ], timeout=self.profile.adapt(12, "login"), description="app launch")
            if not ok:
                ax, ay = self.profile.coord(0.49, 0.875)
                self.d.click(ax, ay)
            self.check_stop()
            if who in ("Login", "Masuk"):
                self.manager.update_status(f"Tapping {who}…")
                btn = self.d(text=who)
                p = self._find_clickable_parent(btn)
                (p or btn).click()
                time.sleep(self.profile.grace(0.4))
            time.sleep(self.profile.grace(0.8))
            self.manager.update_status("Waiting for password field…")
            ok, _ = self._smart_wait([
                (lambda: self.d(className="android.widget.EditText").exists, "EditText"),
            ], timeout=self.profile.adapt(12, "login"), description="password field")
            if not ok:
                raise RuntimeError("Password field did not appear")
            self.check_stop()
            self.manager.update_status("Entering password…")
            fld = self.d(className="android.widget.EditText")
            fld.click()
            safe_pwd = pwd.replace("'", "'\\''")
            self.run_adb(["shell", f"input text '{safe_pwd}'"], wait=0.15)
            time.sleep(self.profile.grace(0.4))
            self.check_stop()
            self.manager.update_status("Submitting login…")
            ok, who = self._smart_wait([
                (lambda: self.d(text="Login").exists, "Login"),
                (lambda: self.d(text="Masuk").exists, "Masuk"),
                (lambda: self.d(text="Transfer\nRupiah").exists, "home"),
            ], timeout=self.profile.adapt(10, "login"), description="submit login")
            if who in ("Login", "Masuk"):
                btn = self.d(text=who)
                p = self._find_clickable_parent(btn)
                (p or btn).click()
                time.sleep(self.profile.grace(0.4))
            elif who == "home":
                self.logger.debug("⚡ Already on home after password — skipping login click")
            else:
                self.run_adb(["shell", "input", "keyevent", "66"], wait=0.3)  # Enter with delay
                time.sleep(0.2)  # Extra delay after enter
            self.check_stop()
            time.sleep(self.profile.grace(1.0))
            self.manager.update_status("Waiting for home screen…")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer\nRupiah").exists, "Transfer Rupiah"),
                (lambda: self.d(textContains="gagal").exists, "error"),
            ], timeout=self.profile.adapt(18, "login"), description="home screen")
            if self.d(textContains="gagal").exists:
                raise RuntimeError("Login error detected")
            if not ok:
                raise RuntimeError("Home screen not reached after login")
            self.manager.update_status(f"✅ {self.bank_name} logged in — parked on home menu")
        except Exception as exc:
            self.manager.update_status(f"❌ Login failed: {exc}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-login-{type(exc).__name__}")
            self.quit_device()
            raise

    # -----------------------------------------------------------------------
    # Shared: open Transfer Rupiah → new beneficiary
    # -----------------------------------------------------------------------
    def _open_transfer_new_beneficiary(self):
        self.manager.update_status("Opening Transfer Rupiah…")
        ok, _ = self._smart_wait([
            (lambda: self.d(text="Transfer\nRupiah").exists, "Transfer Rupiah"),
        ], timeout=15, description="Transfer Rupiah button")
        if not ok:
            raise RuntimeError("Transfer Rupiah not found on home screen")
        elem = self.d(text="Transfer\nRupiah")
        if not elem.exists:
            elem = self.d(resourceId=_RID["transfer_menu"], text="Transfer\nRupiah")
        elem.click()
        self.manager.update_status("Waiting for Transfer menu to load…")
        ok, _ = self._smart_wait([
            (lambda: self.d(resourceId=_RID["new_dest"]).exists, "new_dest rid"),
            (lambda: self.d(text="Transfer ke Penerima Baru").exists, "Exact XML Text"),
            (lambda: self.d(textContains="Penerima Baru").exists, "Contains Penerima Baru"),
        ], timeout=15, description="Penerima Baru button")
        if not ok:
            self.logger.warning("⚠️ Button not found via text/ID in 15s. Using XML coordinate fallback.")
            self.d.click(*self.profile.coord(0.5, 0.92))
            time.sleep(self.profile.grace(0.5))
            self.check_stop()
            return
        self.manager.update_status("Selecting new beneficiary…")
        btn = self.d(resourceId=_RID["new_dest"])
        if not btn.exists:
            btn = self.d(text="Transfer ke Penerima Baru")
        btn.click()
        time.sleep(self.profile.grace(0.4))
        self.check_stop()

    # -----------------------------------------------------------------------
    # Shared: enter amount → Selesai → Lanjutkan
    # -----------------------------------------------------------------------
    def _enter_amount_and_continue(self, amount: Any):
        self.manager.update_status(f"Entering amount Rp{amount}…")
        ok, _ = self._smart_wait([
            (lambda: self.d(resourceId=_RID["amt_field"]).exists(timeout=0), "amt container"),
            (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
        ], timeout=self.profile.adapt(15), description="amount field")
        if not ok: raise RuntimeError("Amount field not found")
        amf = self._get_child_field(_RID["amt_field"])
        if not amf: amf = self.d(className="android.widget.EditText")
        self._type_human(amf, amount, clear_first=True)
        self.check_stop()
        ok, _ = self._smart_wait([
            (lambda: self.d(resourceId=_RID["btn_done"]).exists(timeout=0), "btn_done"),
        ], timeout=5, description="Selesai button")
        if ok:
            self._click_rid(_RID["btn_done"])
        else:
            self.d.press("back")
        time.sleep(self.profile.grace(0.4))
        self.check_stop()
        self.manager.update_status("Lanjutkan (after amount)…")
        btn = self._wait_for_button_enabled(
            "Lanjutkan", timeout=self.profile.adapt(15),
            resource_id=_RID["btn_next"],
            next_indicator=self.d(resourceId=_RID["btn_confirm"])
        )
        if btn: self._human_click(btn)
        time.sleep(self.profile.grace(0.4))
        self.check_stop()

    # -----------------------------------------------------------------------
    # Shared: confirm → PIN → result
    # -----------------------------------------------------------------------
    def _confirm_and_pin(self, ticket_number=None) -> bool:
        self.manager.update_status("Lanjut Transfer…")
        ok, _ = self._smart_wait([
            (lambda: self.d(resourceId=_RID["btn_confirm"]).exists(timeout=0), "btn_confirm"),
            (lambda: self.d(text="Lanjut Transfer").exists(timeout=0), "Lanjut Transfer text"),
        ], timeout=self.profile.adapt(12), description="Lanjut Transfer button")
        if not ok: raise RuntimeError("Lanjut Transfer / btn_confirmation_total not found")
        if self.d(resourceId=_RID["btn_confirm"]).exists(timeout=0):
            self._click_rid(_RID["btn_confirm"])
        else:
            self._click_text(["Lanjut Transfer"])
        time.sleep(self.profile.grace(0.4))
        self.manager.update_status("Waiting for PIN screen…")
        ok, _ = self._smart_wait([
            (lambda: self.d(textContains="PIN").exists(timeout=0), "PIN screen"),
        ], timeout=self.profile.adapt(12, "pin"), description="PIN screen")
        if not ok: self.logger.warning("⚠️ PIN screen not detected — entering PIN anyway")
        self.manager.update_status("Entering PIN…")
        self._enter_pin_human(self.default_pin)
        self.ensure_session_alive()
        success, msg = self.check_transfer_success(timeout=25)
        self.manager.update_status(f"{'✅ SUCCESS' if success else '❌ FAILED'}: {msg}")
        self.operation_count += 1
        if self.operation_count % 3 == 0: self.cleanup_resources()
        time.sleep(self.profile.grace(0.5))
        return success

    # -----------------------------------------------------------------------
    # 🏦 BANK TRANSFER FLOW (Upgraded with Home Parking, Rscreenshots & Name Verification)
    # -----------------------------------------------------------------------
    def bank_transfer_flow(self, accnum: Any, amount: Any, player_name: Optional[str] = None, ticket_number=None) -> bool:
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()
        self.manager.update_status(f"Bank transfer → {accnum} / Rp{amount}")
        try:
            self._open_transfer_new_beneficiary()
            self.ensure_session_alive()
            self.manager.update_status("Waiting for account number screen…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["acc_field"]).exists(timeout=0), "acc container"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(12), description="account number field")
            if not ok: raise RuntimeError("Account number screen not loaded")
            self.manager.update_status("Entering account number…")
            acc = self._get_child_field(_RID["acc_field"])
            if not acc: acc = self.d(className="android.widget.EditText")
            self._type_human(acc, accnum, clear_first=True)
            self.check_stop()
            self.manager.update_status("Lanjutkan (account)…")
            btn = self._wait_for_button_enabled(
                "Lanjutkan", timeout=self.profile.adapt(12),
                resource_id=_RID["btn_next"],
                next_indicator=self.d(resourceId=_RID["amt_field"])
            )
            if btn: self._human_click(btn)
            time.sleep(self.profile.grace(0.4))
            self.check_stop(); self.ensure_session_alive()
            self.manager.update_status("Verifying beneficiary…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["btn_next"]).exists(timeout=0), "btn_next"),
                (lambda: self.d(text="Lanjutkan").exists(timeout=0), "Lanjutkan text"),
                (lambda: self.d(resourceId=_RID["amt_field"]).exists(timeout=0), "amt field"),
            ], timeout=self.profile.adapt(15), description="beneficiary bottom sheet")
            if not self.d(resourceId=_RID["amt_field"]).exists(timeout=0):
                if self.d(resourceId=_RID["btn_next"]).exists(timeout=0): self._click_rid(_RID["btn_next"])
                else: self._click_text(["Lanjutkan"])
                time.sleep(self.profile.grace(0.4))
            self.check_stop(); self.ensure_session_alive()
            # ✅ NAME VERIFICATION — beneficiary name is now resolved on screen.
            # Must pass before amount entry / PIN.
            self._verify_beneficiary_name(player_name, "Mandiri Transfer")
            self._enter_amount_and_continue(amount)
            self.ensure_session_alive()
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["btn_confirm"]).exists(timeout=0), "btn_confirm"),
                (lambda: self.d(text="Lanjut Transfer").exists(timeout=0), "Lanjut Transfer"),
                (lambda: self.d(resourceId=_RID["btn_next"]).exists(timeout=0), "btn_next extra"),
            ], timeout=self.profile.adapt(15), description="confirm or extra lanjutkan")
            if not (self.d(resourceId=_RID["btn_confirm"]).exists(timeout=0) or self.d(text="Lanjut Transfer").exists(timeout=0)):
                self._click_rid(_RID["btn_next"])
                time.sleep(self.profile.grace(0.4))
            success = self._confirm_and_pin(ticket_number)
            # ✅ v5: Save to Rscreenshots and return to home menu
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
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            try:
                self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            except Exception as exc:
                self.logger.debug(f"force-stop after cancel skipped: {exc}")
            raise
        except Exception as exc:
            self.manager.update_status(f"Bank transfer failed: {exc}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-bank-{type(exc).__name__}")
            raise

    # -----------------------------------------------------------------------
    # 🏛️ INTERBANK TRANSFER FLOW (Upgraded similarly)
    # -----------------------------------------------------------------------
    def interbank_transfer_flow(self, accnum: Any, amount: Any, bank_name: str, player_name: Optional[str] = None, ticket_number=None) -> bool:
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()
        self.manager.update_status(f"Interbank → {bank_name} / {accnum} / Rp{amount}")
        try:
            self._open_transfer_new_beneficiary()
            self.ensure_session_alive()
            self.manager.update_status("Opening bank dropdown…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["bank_field"]).exists(timeout=0), "bank field"),
                (lambda: self.d(text="Bank Mandiri").exists(timeout=0), "Bank Mandiri text"),
            ], timeout=self.profile.adapt(15), description="bank dropdown")
            if ok:
                bf = (self.d(resourceId=_RID["bank_field"]) if self.d(resourceId=_RID["bank_field"]).exists(timeout=0) else self.d(text="Bank Mandiri"))
                child = bf.child(resourceId=_RID["acc_input"]) if bf.exists(timeout=0) else bf
                target = child if child.exists(timeout=0) else bf
                self._human_click(target)
                time.sleep(self.profile.grace(0.4))
            self.check_stop()
            self.manager.update_status(f"Searching '{bank_name}'…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["search_field"]).exists(timeout=0), "search field"),
            ], timeout=self.profile.adapt(15), description="bank search field")
            if not ok: raise RuntimeError("Bank search field not found")
            sf = self.d(resourceId=_RID["search_field"])
            self._type_human(sf, bank_name, clear_first=True)
            # TAB/ENTER to select with delays
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "66"], wait=0.3)  # Enter
            time.sleep(0.2)
            self.check_stop(); self.ensure_session_alive()
            self.manager.update_status("Entering account number…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["acc_field"]).exists(timeout=0), "acc container"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(12), description="account number field")
            if not ok: raise RuntimeError("Account number field not found")
            acc = self._get_child_field(_RID["acc_field"])
            if not acc: acc = self.d(className="android.widget.EditText")
            self._type_human(acc, accnum, clear_first=True)
            self.d.press("back")
            time.sleep(self.profile.grace(0.3))
            self.check_stop()
            self.manager.update_status("Lanjutkan (account)…")
            btn = self._wait_for_button_enabled(
                "Lanjutkan", timeout=self.profile.adapt(12),
                resource_id=_RID["btn_next"],
                next_indicator=self.d(resourceId=_RID["amt_field"])
            )
            if btn: self._human_click(btn)
            time.sleep(self.profile.grace(0.4))
            self.check_stop(); self.ensure_session_alive()
            self.manager.update_status("Verifying beneficiary…")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId=_RID["btn_next"]).exists(timeout=0), "btn_next"),
                (lambda: self.d(text="Lanjutkan").exists(timeout=0), "Lanjutkan text"),
                (lambda: self.d(resourceId=_RID["amt_field"]).exists(timeout=0), "amt field"),
            ], timeout=self.profile.adapt(15), description="beneficiary bottom sheet")
            if not self.d(resourceId=_RID["amt_field"]).exists(timeout=0):
                if self.d(resourceId=_RID["btn_next"]).exists(timeout=0): self._click_rid(_RID["btn_next"])
                else: self._click_text(["Lanjutkan"])
                time.sleep(self.profile.grace(0.4))
            self.check_stop(); self.ensure_session_alive()
            # ✅ NAME VERIFICATION — beneficiary name is now resolved on screen.
            # Must pass before amount entry / PIN.
            self._verify_beneficiary_name(player_name, f"Interbank ({bank_name})")
            self._enter_amount_and_continue(amount)
            self.ensure_session_alive()
            # Tab/Enter with delays
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "66"], wait=0.3)  # Enter
            time.sleep(0.2)
            ok, who = self._smart_wait([
                (lambda: self.d(resourceId=_RID["btn_confirm"]).exists(timeout=0), "btn_confirm"),
                (lambda: self.d(text="Lanjut Transfer").exists(timeout=0), "Lanjut Transfer"),
                (lambda: self.d(resourceId=_RID["btn_next"]).exists(timeout=0), "btn_next extra"),
            ], timeout=self.profile.adapt(15), description="confirm or extra lanjutkan")
            if who == "btn_next extra":
                # Tab/Enter with delays
                self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
                time.sleep(0.2)
                self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
                time.sleep(0.2)
                self.run_adb(["shell", "input", "keyevent", "66"], wait=0.3)  # Enter
                time.sleep(0.2)
                time.sleep(self.profile.grace(0.4))
                btn = self._wait_for_button_enabled(
                    "Lanjutkan", timeout=self.profile.adapt(15),
                    resource_id=_RID["btn_next"],
                    next_indicator=self.d(resourceId=_RID["btn_confirm"])
                )
                if btn: self._human_click(btn)
                time.sleep(self.profile.grace(0.4))
            success = self._confirm_and_pin(ticket_number)
            # ✅ v5: Save to Rscreenshots and return to home menu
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
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            try:
                self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            except Exception as exc:
                self.logger.debug(f"force-stop after cancel skipped: {exc}")
            raise
        except Exception as exc:
            self.manager.update_status(f"Interbank transfer failed: {exc}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-interbank-{type(exc).__name__}")
            raise

    # -----------------------------------------------------------------------
    # 💳 E-WALLET (not implemented)
    # -----------------------------------------------------------------------
    def ewallet_transfer_flow(self, accnum: Any, amount: Any, ewallet_type: str = "dana", player_name=None, ticket_number=None):
        raise NotImplementedError("E-wallet transfers are not implemented for Mandiri Livin' yet.")

    # -----------------------------------------------------------------------
    # Counters
    # -----------------------------------------------------------------------
    def reset_operation_counter(self):
        self.operation_count = 0

    def get_operation_count(self) -> int:
        return self.operation_count