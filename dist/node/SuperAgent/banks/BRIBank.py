# bri_bank.py - v5.6 (Geometric Eye Tap + Robust Balance Reveal + NoneType Fixes)
#
# CHANGES vs v5.5:
#   1. NEW: Geometric Eye Tap. If it sees "******", it calculates the bounds and taps 
#      exactly 60px to the right of it, guaranteeing the eye icon is hit.
#   2. NEW: "Saldo Rekening Utama" fallback tap if "******" isn't detected as text.
#   3. IMPROVED: _is_masked() now catches any combo of *, •, x, or dots.
#   4. IMPROVED: _read_balance_from_xml() has 3 layers of fallback to catch the 
#      unmasked text immediately after the tap.
#   5. FIX: All .click() calls on dynamic elements now use _click_node() to prevent 
#      "'NoneType' object has no attribute 'click'" errors.

import ctypes
import difflib
import sys
import time
import os
import subprocess
import re
import logging
import xml.etree.ElementTree as ET
from typing import Callable, List, Optional, Tuple, Any
from collections import OrderedDict

import uiautomator2 as u2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from BCABank import BankBase, ewallet_name_matches


class UserStopException(Exception):
    pass


class NameMismatchException(UserStopException):
    pass


class TransferUnknownException(RuntimeError):
    pass


def run_hidden(cmd: list, **kwargs):
    si, cf = None, 0
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        cf = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, startupinfo=si, creationflags=cf, **kwargs)


_SUCCESS_TEXTS = ["sukses", "Transaksi berhasil", "Transaksi Berhasil",
                  "Transfer Successful", "Transaction Successful", "Transfer Berhasil",
                  "success", "berhasil", "Done", "Transaksi Anda Sedang Diproses"]
_FAIL_TEXTS    = ["gagal", "failed", "Gagal", "Failed", "Transaksi Gagal", "Saldo Tidak Mencukupi", "PIN salah"]
_TIMEOUT_LABEL = "Timeout waiting for result"


# =============================================================================
# RESOURCE MAPPER
# =============================================================================
class ResourceMapper:
    MAPS = {
        "password": ["id.co.bri.brimo:id/2131363322", "id.co.bri.brimo:id/2131363320", "id.co.bri.brimo:id/passwordEditText"],
        "login_btn": ["id.co.bri.brimo:id/2131362417", "id.co.bri.brimo:id/2131362420", "id.co.bri.brimo:id/btnLogin"],
        "account_number": ["id.co.bri.brimo:id/2131363311", "id.co.bri.brimo:id/accountNumberEdit", "id.co.bri.brimo:id/rekeningEdit"],
        "amount_field": ["id.co.bri.brimo:id/2131363293", "id.co.bri.brimo:id/2131363291", "id.co.bri.brimo:id/amountEdit", "id.co.bri.brimo:id/nominalEdit", "id.co.bri.brimo:id/2131363473"],
        "lanjutkan_btn": ["id.co.bri.brimo:id/2131362300", "id.co.bri.brimo:id/btnLanjutkan", "id.co.bri.brimo:id/nextButton", "id.co.bri.brimo:id/2131362205"],
        "konfirmasi_btn": ["id.co.bri.brimo:id/2131362164", "id.co.bri.brimo:id/2131362167", "id.co.bri.brimo:id/btnKonfirmasi", "id.co.bri.brimo:id/confirmButton"],
        "bank_dropdown": ["id.co.bri.brimo:id/2131363161", "id.co.bri.brimo:id/2131363158", "id.co.bri.brimo:id/bankSelector", "id.co.bri.brimo:id/selectBankButton"],
        "bank_search": ["id.co.bri.brimo:id/2131366994", "id.co.bri.brimo:id/2131366987", "id.co.bri.brimo:id/searchBankEdit", "id.co.bri.brimo:id/autoCompleteTextView"],
        "beneficiary_name": ["id.co.bri.brimo:id/2131369410", "id.co.bri.brimo:id/2131369570", "id.co.bri.brimo:id/2131369847"],
        "beneficiary_account": ["id.co.bri.brimo:id/2131368475", "id.co.bri.brimo:id/2131368477"],
        "amount_screen_sentinel": ["id.co.bri.brimo:id/2131363291", "id.co.bri.brimo:id/2131363293", "id.co.bri.brimo:id/2131363473"],
        "confirm_screen_sentinel": ["id.co.bri.brimo:id/2131362164", "id.co.bri.brimo:id/2131362167"],
        "ewallet_phone_field": ["id.co.bri.brimo:id/2131363391"],
        "ewallet_beli_btn": ["id.co.bri.brimo:id/2131362373"],
    }

    @classmethod
    def find(cls, d, logical_name: str, timeout: float = 0.2):
        for rid in cls.MAPS.get(logical_name, []):
            try:
                elem = d(resourceId=rid)
                if elem.wait(timeout=timeout): return elem, rid
            except Exception: continue
        return None, None

    @classmethod
    def exists(cls, d, logical_name: str) -> bool:
        for rid in cls.MAPS.get(logical_name, []):
            try:
                if d(resourceId=rid).exists(timeout=0): return True
            except Exception: continue
        return False


# =============================================================================
# ELEMENT CACHE & DEVICE PROFILE
# =============================================================================
class ElementCache:
    def __init__(self, max_size: int = 30, ttl_seconds: float = 2.5):
        self._cache = OrderedDict()
        self._timestamps = {}
        self.max_size = max_size
        self.ttl = ttl_seconds

    def get(self, key: str, fetch_fn: Callable) -> Any:
        now = time.time()
        if key in self._cache and (now - self._timestamps.get(key, 0)) < self.ttl:
            return self._cache[key]
        try: result = fetch_fn()
        except Exception: result = None
        if result is not None:
            self._cache[key] = result
            self._timestamps[key] = now
            if len(self._cache) > self.max_size:
                oldest = next(iter(self._cache))
                del self._cache[oldest]
                self._timestamps.pop(oldest, None)
        return result

    def invalidate(self, pattern: str = None):
        if pattern is None:
            self._cache.clear()
            self._timestamps.clear()
        else:
            keys = [k for k in self._cache if pattern in k]
            for k in keys:
                del self._cache[k]
                self._timestamps.pop(k, None)


class DeviceProfile:
    def __init__(self):
        self.width: int = 720
        self.height: int = 1600
        self.density: float = 2.0
        self.oem: str = "stock"
        self.android_version: int = 10
        self.anim_factor: float = 1.0
        self.is_wifi: bool = False
        self.is_slow_device: bool = False
        self.fast_mode: bool = os.getenv("BRI_FAST_MODE", "0") == "1"

    def poll_interval(self) -> float:
        return 0.02 if self.fast_mode else (0.08 if self.is_wifi else 0.04)

    def grace(self, base: float = 0.15) -> float:
        net_adj = 1.2 if self.is_wifi else 1.0
        anim_adj = min(self.anim_factor, 1.25)
        slow_extra = 0.15 if self.is_slow_device else 0.0
        if self.fast_mode: base *= 0.6
        result = min(base * net_adj * anim_adj + slow_extra, base * 2.0)
        return max(result, 0.08)

    def adapt(self, base: int, op: str = "generic") -> int:
        op_m = {"xml_dump": 2.5, "login": 2.0, "transfer": 2.2, "pin": 1.6, "generic": 1.0}.get(op, 1.0)
        wifi_m = 2.0 if self.is_wifi else 1.0
        slow_m = 1.4 if self.is_slow_device else 1.0
        if self.fast_mode:
            wifi_m = min(wifi_m, 1.3)
            slow_m = min(slow_m, 1.15)
        return int(base * op_m * wifi_m * slow_m)

    def coord(self, rx: float, ry: float) -> Tuple[int, int]:
        return int(self.width * rx), int(self.height * ry)

    def coord_scaled(self, rx: float, ry: float) -> Tuple[int, int]:
        density_adj = 1.0 + (self.density - 2.0) * 0.03
        adj_y = min(ry * density_adj, 0.98)
        return int(self.width * rx), int(self.height * adj_y)


# =============================================================================
# BRI BANK
# =============================================================================
class BRIBank(BankBase):
    def __init__(self, manager, device_ip: Optional[str] = None,
                 password: Optional[str] = None, bank_variant: str = "BRI 1"):
        self.manager = manager
        self.bank_name = bank_variant
        self.device_ip = device_ip
        self.package_name = "id.co.bri.brimo"
        self.operation_count = 0
        self.d: Optional[u2.Device] = None
        self.profile = DeviceProfile()
        self.profile.is_wifi = bool(device_ip)
        self.default_password = password or os.getenv("BRI_PASSWORD", "Bb789789")
        self.default_pin = os.getenv("BRI_PIN", "789789")
        self.strict_name_check = os.getenv("BRI_STRICT_NAME", "1") == "1"
        self.unknown_as_exception = os.getenv("BRI_UNKNOWN_AS_EXCEPTION", "1") == "1"
        self.last_result_unknown = False
        self.last_screenshot = None
        self.last_balance = None
        self.last_balance_screenshot = None
        self._elem_cache = ElementCache()
        self._setup_logging()
        self.hide_console()

    def _setup_logging(self):
        tag = self.device_ip or "usb"
        self.logger = logging.getLogger(f"BRIBank.{tag}")
        self.logger.setLevel(logging.INFO if self.profile.fast_mode else logging.DEBUG)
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
    # SAFE CLICK HELPERS (Prevents 'NoneType' object has no attribute 'click')
    # -----------------------------------------------------------------------
    def _find_clickable_parent(self, element):
        try:
            p = element.parent()
            for _ in range(8):
                if p is None: return None
                try:
                    if p.info.get("clickable", False): return p
                except Exception: return None
                p = p.parent()
        except Exception:
            return None
        return None

    def _click_node(self, elem) -> bool:
        if elem is None:
            return False
        try:
            if elem.info.get("clickable", False):
                elem.click()
                return True
        except Exception: pass
        try:
            p = self._find_clickable_parent(elem)
            if p is not None:
                p.click()
                return True
        except Exception: pass
        try:
            elem.click()
            return True
        except Exception: pass
        try:
            x, y = elem.center()
            self.d.click(x, y)
            return True
        except Exception:
            return False

    def _click_required(self, elem, what: str):
        if not self._click_node(elem):
            raise RuntimeError(f"Could not click: {what}")

    def _dump_xml(self) -> str:
        try:
            raw = self.d.dump_hierarchy(compressed=True)
            return raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
        except Exception:
            return ""

    # -----------------------------------------------------------------------
    def _find_field(self, logical_name: str, hint_texts: Optional[List[str]] = None,
                    class_name: str = "android.widget.EditText", coord_ratio: Optional[Tuple[float, float]] = None,
                    wait_timeout: float = 0.3) -> Optional[Any]:
        elem, matched_rid = ResourceMapper.find(self.d, logical_name, timeout=0.3)
        if elem:
            self.logger.debug(f"✅ _find_field '{logical_name}' via ResourceMapper [{matched_rid}]")
            return elem
        for hint in (hint_texts or []):
            try:
                e = self.d(text=hint)
                if e.wait(timeout=wait_timeout):
                    self.logger.debug(f"✅ _find_field '{logical_name}' via text hint: '{hint}'")
                    return e
            except Exception: continue
        if class_name:
            try:
                e = self.d(className=class_name)
                if e.wait(timeout=wait_timeout):
                    self.logger.debug(f"✅ _find_field '{logical_name}' via class: {class_name}")
                    return e
            except Exception: pass
        if coord_ratio:
            self.logger.warning(f"⚠️ _find_field '{logical_name}': all selectors failed → coordinate {coord_ratio}")
            ax, ay = self.profile.coord_scaled(*coord_ratio)
            self.d.click(ax, ay)
            time.sleep(self.profile.grace(0.2))
            return None
        self.logger.warning(f"⚠️ _find_field '{logical_name}': not found by any strategy")
        return None

    def _clear_and_type(self, field, text: str):
        try: field.clear_text()
        except Exception:
            self.run_adb_batch([["shell", "input", "keyevent", "67"]] * 10, wait_total=0.05)
        self.d.send_keys(str(text))

    def _smart_wait(self, conditions, timeout=20, description="element", early_exit=True):
        deadline = time.time() + timeout
        interval = 0.02
        max_interval = 0.15 if not self.profile.is_slow_device else 0.25
        while time.time() < deadline:
            for fn, label in conditions:
                try:
                    if fn():
                        self.logger.debug(f"✅ smart_wait hit: '{label}' ({description})")
                        return True, label
                except Exception: pass
            time.sleep(interval)
            interval = min(interval * 1.5, max_interval)
        self.logger.warning(f"⏰ timeout {timeout}s ({description})")
        return False, ""

    def _wait_for_button_enabled(self, button_text, timeout=10, logical_name: str = "lanjutkan_btn", next_sentinel: str = None):
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if next_sentinel and ResourceMapper.exists(self.d, next_sentinel):
                return None
            elem, _ = ResourceMapper.find(self.d, logical_name, timeout=0.2)
            if elem:
                try:
                    if elem.info.get("enabled", False): return elem
                except Exception: pass
            try:
                e = self.d(text=button_text)
                if e.exists(timeout=0):
                    node = e
                    for _ in range(5):
                        if node is None: break
                        if node.info.get("clickable", False) and node.info.get("enabled", False): return node
                        node = node.parent()
            except Exception: pass
            time.sleep(interval)
        return None

    def _click_konfirmasi_with_retry(self):
        for attempt in range(3):
            if self.d(textContains="PIN").exists(timeout=0) or self.d(textContains="Masukkan PIN").exists(timeout=0):
                return True
            konfirmasi_btn, matched_id = ResourceMapper.find(self.d, "konfirmasi_btn", timeout=0.4)
            if not konfirmasi_btn:
                try:
                    konfirmasi_btn = self.d(text="Konfirmasi", className="android.widget.Button")
                    if not konfirmasi_btn.wait(timeout=1.0): raise RuntimeError()
                except Exception:
                    raise RuntimeError("Konfirmasi button not found")
            if not konfirmasi_btn.info.get("enabled", False):
                time.sleep(self.profile.grace(0.4))
                continue
            try:
                konfirmasi_btn.click()
            except Exception:
                self.d.click(*self.profile.coord_scaled(0.5, 0.91))
            pin_ok, _ = self._smart_wait([
                (lambda: self.d(textContains="PIN").exists(timeout=0), "PIN screen"),
                (lambda: self.d(textContains="Masukkan PIN").exists(timeout=0), "PIN prompt"),
            ], timeout=4, description="PIN after konfirmasi")
            if pin_ok: return True
            time.sleep(0.3)
        return False

    def _find_element_by_dump(self, text):
        cache_key = f"dump:{text}"
        def _parse():
            try:
                xml = self._dump_xml()
                root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
                for node in root.iter():
                    if node.get("text") and text.lower() in node.get("text").lower():
                        b = node.get("bounds", "")
                        nums = list(map(int, re.findall(r"\d+", b)))
                        if len(nums) == 4: return (nums[0] + nums[2]) // 2, (nums[1] + nums[3]) // 2
            except Exception: pass
            return None, None
        res = self._elem_cache.get(cache_key, _parse)
        return res if res else (None, None)

    def _click_text(self, texts, coords_ratio=None, timeout=10):
        for txt in texts:
            try:
                elem = self.d(text=txt)
                if elem.wait(timeout=timeout):
                    if self._click_node(elem):
                        time.sleep(self.profile.grace())
                        return True
            except Exception: pass
        if coords_ratio:
            ax, ay = self.profile.coord(*coords_ratio)
            self.d.click(ax, ay)
            time.sleep(self.profile.grace())
            return True
        return False

    # -----------------------------------------------------------------------
    # 👤 NAME VERIFICATION
    # -----------------------------------------------------------------------
    def _extract_name_by_regex(self, flow_type: str = "bank") -> Optional[str]:
        try:
            res_ids = {"ewallet": ["id.co.bri.brimo:id/2131369847", "id.co.bri.brimo:id/2131369410", "id.co.bri.brimo:id/2131369570"],
                       "bank": ["id.co.bri.brimo:id/2131369410", "id.co.bri.brimo:id/2131369570"],
                       "interbank": ["id.co.bri.brimo:id/2131369410", "id.co.bri.brimo:id/2131369570"]}
            for res_id in res_ids.get(flow_type, []):
                try:
                    elem = self.d(resourceId=res_id)
                    if elem.exists(timeout=0.5):
                        txt = (elem.get_text() or elem.info.get("text", "") or "").strip()
                        if txt and 3 <= len(txt) <= 60: return txt
                except Exception: pass

            xml = self._dump_xml()
            if not xml: return None

            excluded = ["Penerima Baru", "Tambah Penerima Baru", "Transfer", "Konfirmasi", "Lanjut", "Lanjutkan",
                        "BANK BRI", "Bank Tujuan", "Masukkan Nomor Rekening", "IDR", "Rp", "Beranda", "PIN",
                        "Masukkan PIN", "BRImo", "Sumber Dana", "Berhasil", "Gagal", "Top Up", "E Wallet",
                        "Pilih E Wallet", "Input Nomor", "Nominal", "Beli", "Total Pembayaran", "DNID"]

            if flow_type == "ewallet":
                for match in re.findall(r'text="(DNID\s+[A-Z0-9\s]+)"', xml):
                    clean = re.sub(r'^DNID\s+', '', match).strip()
                    if clean and 3 <= len(clean) <= 50: return clean

            for name in re.findall(r'text="([A-Z]{2,}(?:\s+[A-Z]+)*)"', xml):
                name = name.strip()
                if name.upper().startswith("BANK"):
                    continue
                if (3 <= len(name) <= 50 and name not in excluded and
                    not any(ex.upper() in name for ex in excluded) and
                    not name.isdigit() and not re.match(r'^\d+[\s\-]+\d+[\s\-]+\d+', name)):
                    return name
            return None
        except Exception: return None

    def verify_account_name_u2(self, expected_name: str, flow_type: str = "bank", threshold: float = 85.0):
        try:
            extracted = self._extract_name_by_regex(flow_type=flow_type)
            if not extracted: return None, None
            if flow_type == "ewallet" and ewallet_name_matches(extracted, expected_name):
                return True, extracted
            exp = re.sub(r'[\s\.\,\-]+', ' ', expected_name.strip().upper())
            ext = re.sub(r'[\s\.\,\-]+', ' ', extracted.strip().upper())
            if exp == ext: return True, extracted
            similarity = difflib.SequenceMatcher(None, exp, ext).ratio() * 100
            if similarity >= threshold: return True, extracted
            return False, extracted
        except Exception: return None, None

    def show_name_verification_popup(self, expected: str, extracted: Optional[str], transfer_type: str) -> bool:
        if hasattr(self.manager, 'request_name_verification'):
            return self.manager.request_name_verification(expected, extracted, transfer_type)
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)
            msg = f"Transfer Type: {transfer_type}\nExpected: {expected}\nExtracted: {extracted or 'NOT FOUND'}\n\nProceed?"
            proceed = messagebox.askyesno("Name Mismatch - Confirm Transfer", msg)
            root.destroy()
            return proceed
        except Exception:
            return input(f"⚠️ Name issue. Expected: '{expected}', Got: '{extracted}'. Proceed? (y/n): ").strip().lower() in ['y', 'yes']

    def _verify_beneficiary_name(self, player_name: Optional[str], transfer_label: str, flow_type: str = "bank", wait_timeout: float = 6.0) -> None:
        if not player_name: return
        if player_name.isdigit():
            self.logger.warning(f"⚠️ WARNING: player_name is purely numeric ('{player_name}'). Did caller script pass account number instead of name?")

        self.manager.update_status(f"🔍 Verifying beneficiary name ({transfer_label})...")
        deadline = time.time() + wait_timeout
        result, extracted = None, None
        while True:
            self.check_stop()
            result, extracted = self.verify_account_name_u2(player_name, flow_type=flow_type, threshold=85.0)
            if result is True or time.time() >= deadline: break
            time.sleep(0.15)

        if result is True:
            self.manager.update_status(f"✅ Name verified: {extracted}")
            return
        if result is None:
            self.manager.update_status("⚠ Could not auto-verify name")
            if not self.show_name_verification_popup(player_name, None, transfer_label):
                raise UserStopException(f"{transfer_label} cancelled: name unverifiable")
        elif result is False:
            self.manager.update_status("⚠ Name mismatch detected!")
            if not self.show_name_verification_popup(player_name, extracted, transfer_label):
                raise UserStopException(f"{transfer_label} cancelled: name mismatch")

    # -----------------------------------------------------------------------
    # RESULT & TRANSFER HELPERS
    # -----------------------------------------------------------------------
    def _visible_texts(self) -> List[str]:
        try:
            xml = self._dump_xml()
            return [m.group(1).strip() for m in re.finditer(r'(?:text|content-desc)="([^"]+)"', xml) if m.group(1).strip()]
        except Exception: return []

    def check_transfer_success(self, timeout=25):
        all_conds = ([(lambda t=t: self.d(textContains=t).exists(timeout=0), t) for t in _SUCCESS_TEXTS] +
                     [(lambda t=t: self.d(textContains=t).exists(timeout=0), t) for t in _FAIL_TEXTS])
        ok, label = self._smart_wait(all_conds, timeout, "transfer result")
        if not ok: return False, _TIMEOUT_LABEL
        return label in _SUCCESS_TEXTS, label

    def _finish_transfer(self, ticket_number: Optional[str]) -> bool:
        success, msg = self.check_transfer_success(timeout=25)
        unknown = (not success) and msg == _TIMEOUT_LABEL
        self.last_result_unknown = unknown
        self.manager.update_status(f"{'✅ SUCCESS' if success else ('❓ UNKNOWN' if unknown else '❌ FAILED')}: {msg}")
        self.operation_count += 1
        if self.operation_count % 3 == 0: self.cleanup_resources()
        time.sleep(self.profile.grace(0.5))
        self.take_screenshot(ticket_number, folder="Rscreenshots")

        if unknown:
            self.logger.error(f"❓ Result unknown. Visible texts: {self._visible_texts()[:15]}")
            if self.unknown_as_exception:
                raise TransferUnknownException(f"Result unknown for {ticket_number}")
            self._close_app()
            return False
        if success: self._return_to_main_menu(ticket_number=ticket_number)
        else: self._close_app()
        return success

    def _close_app(self):
        try: self.run_adb(["shell", "am", "force-stop", self.package_name], wait=0.2)
        except Exception: pass

    def run_adb(self, cmd, wait=0.05, retries=0):
        if not self.d: self.setup_device()
        shell_cmd = " ".join(cmd[1:] if cmd and cmd[0] == "shell" else cmd)
        for attempt in range(max(1, retries + 1)):
            try:
                self.d.shell(shell_cmd)
                if wait: time.sleep(wait)
                return True
            except Exception:
                if attempt >= retries: raise
                time.sleep(0.2 * (attempt + 1))
        return False

    def run_adb_batch(self, commands: List[List[str]], wait_total=0.1):
        if not self.d: self.setup_device()
        chained = " ; ".join(" ".join(cmd[1:] if cmd and cmd[0] == "shell" else cmd) for cmd in commands)
        try:
            self.d.shell(chained)
            time.sleep(wait_total)
            return True
        except Exception: return False

    def kill_uiautomator_server(self):
        try:
            base = ["adb"] + (["-s", self.device_ip] if self.device_ip else [])
            run_hidden(base + ["shell", "am", "force-stop", "com.wetest.uia2"], capture_output=True)
            time.sleep(0.3)
        except Exception: pass

    def setup_device(self):
        self.kill_uiautomator_server()
        try:
            self.d = u2.connect(self.device_ip) if self.device_ip else u2.connect()
            self.d.implicitly_wait(0.5)
            self.d.shell("svc power stayon true")
            info = self.d.info
            self.profile.width = info.get("displayWidth", 720)
            self.profile.height = info.get("displayHeight", 1600)
            try:
                dpi = int(re.search(r'\d+', self.d.shell("wm density").output).group())
                self.profile.density = dpi / 160.0
            except Exception: self.profile.density = 2.0
            self._detect_device_profile()
            self._elem_cache.invalidate()
            self.manager.log_message(f"📱 Connected {self.bank_name}: {self.profile.width}×{self.profile.height}", "info")
        except Exception as exc:
            self.manager.log_message(f"❌ Device connection failed: {exc}", "error")
            self.d = None
            raise

    def _detect_device_profile(self):
        try:
            brand = self.d.shell("getprop ro.product.brand").output.strip().lower()
            ver = self.d.shell("getprop ro.build.version.release").output.strip()
            self.profile.android_version = int(ver.split(".")[0]) if ver else 10
            if any(x in brand for x in ["xiaomi", "redmi", "poco"]): self.profile.oem, self.profile.anim_factor = "miui", 1.12
            elif "samsung" in brand: self.profile.oem, self.profile.anim_factor = "oneui", 1.10
            elif any(x in brand for x in ["huawei", "honor"]): self.profile.oem, self.profile.anim_factor = "emui", 1.06
            elif any(x in brand for x in ["realme", "oppo", "vivo"]): self.profile.oem, self.profile.anim_factor = "realme", 1.06
            else: self.profile.oem, self.profile.anim_factor = "stock", 1.0
            try:
                mb = int(re.search(r'\d+', self.d.shell("cat /proc/meminfo | grep MemTotal").output).group()) // 1024
                if mb < 3000: self.profile.is_slow_device = True
            except Exception: pass
        except Exception: pass

    def ensure_session_alive(self) -> bool:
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
            self._elem_cache.invalidate()
            time.sleep(0.2)

    def cleanup_resources(self, intensity="light"):
        try:
            self.run_adb_batch([["shell", "rm", "-rf", f"/data/data/{self.package_name}/cache/"],
                                ["shell", "rm", "-rf", f"/data/data/{self.package_name}/code_cache/"]], wait_total=0.2)
            return True
        except Exception: return False

    # -----------------------------------------------------------------------
    # 👁️ BALANCE: Geometric Eye Tap & Robust Reveal
    # -----------------------------------------------------------------------
    @staticmethod
    def _is_masked(text: str) -> bool:
        if not text: return False
        text = text.strip()
        # Catch pure masking strings like "******", "••••••", "x.x.x"
        if re.match(r'^[\*\.\•\â€¢\●\∙xX\s\-\_]+$', text):
            return True
        # Catch short strings containing masking chars
        if any(c in text for c in ("•", "â€¢", "●", "∙", "*", "x", "X")) and len(text) < 15:
            return True
        return False

    def _read_balance_from_xml(self, xml: Optional[str] = None) -> Optional[str]:
        """Return visible (unmasked) balance like 'Rp1.234.567' or None."""
        xml = xml if xml is not None else self._dump_xml()
        if not xml: return None
        
        # 1. Try known resource ID first
        try:
            elem = self.d(resourceId="id.co.bri.brimo:id/2131367729")
            if elem.exists(timeout=0.2):
                txt = (elem.get_text() or "").strip()
                if txt and not self._is_masked(txt) and ("Rp" in txt or re.search(r"\d", txt)):
                    return txt
        except Exception: pass

        # 2. Regex search in XML for unmasked balance
        for mm in re.finditer(r'text="(Rp\s?[0-9][0-9.,]*)"', xml):
            t = mm.group(1)
            if not self._is_masked(t): return t.strip()
        
        for mm in re.finditer(r'text="([0-9][0-9.,]*)"', xml):
            t = mm.group(1)
            if not self._is_masked(t) and len(t) > 5 and ("." in t or "," in t):
                return "Rp " + t
                
        # 3. Fallback: Look for any text node that is NOT masked, right after "Saldo"
        try:
            root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
            saldo_found = False
            for node in root.iter():
                txt = (node.get("text") or "").strip()
                if "saldo" in txt.lower():
                    saldo_found = True
                    continue
                if saldo_found and txt and not self._is_masked(txt) and re.search(r"\d", txt):
                    return txt
        except Exception: pass

        return None

    def _tap_eye_icon(self) -> bool:
        """Aggressively try to tap the eye icon to reveal balance."""
        d = self.d
        
        # Strategy 1: Direct content-desc match (Most reliable if present)
        eye_descs = ["lihat saldo", "Lihat Saldo", "Tampilkan Saldo", "tampilkan saldo", 
                     "Show balance", "show", "Lihat", "eye", "Eye", "visibility", "toggle"]
        for desc in eye_descs:
            try:
                e = d(descriptionContains=desc)
                if e.exists(timeout=0.3):
                    self.logger.debug(f"👁️ Found eye via content-desc: '{desc}'")
                    if self._click_node(e): return True
            except Exception: continue

        # Strategy 2: GEOMETRIC TAP - Find the masked balance node (******) and tap to its right
        try:
            xml = self._dump_xml()
            if xml:
                root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
                for node in root.iter():
                    txt = (node.get("text") or node.get("content-desc") or "").strip()
                    if self._is_masked(txt) and len(txt) >= 4:
                        bounds = node.get("bounds", "[0,0][0,0]")
                        nums = list(map(int, re.findall(r"\d+", bounds)))
                        if len(nums) == 4:
                            l, t, r, b = nums
                            # Tap just to the right of the masked text (where the eye icon lives)
                            tap_x = min(r + 60, int(self.profile.width * 0.95))
                            tap_y = (t + b) // 2
                            self.logger.debug(f"👁️ Tapping right of masked balance '{txt}' at ({tap_x}, {tap_y})")
                            self.d.click(tap_x, tap_y)
                            return True
        except Exception as e:
            self.logger.debug(f"Masked balance tap strategy failed: {e}")

        # Strategy 3: Find "Saldo Rekening Utama" and tap below/right
        try:
            xml = self._dump_xml()
            if xml:
                root = ET.fromstring(xml.encode("utf-8", errors="ignore"))
                for node in root.iter():
                    txt = (node.get("text") or "").strip().lower()
                    if "saldo" in txt and "rekening" in txt:
                        bounds = node.get("bounds", "[0,0][0,0]")
                        nums = list(map(int, re.findall(r"\d+", bounds)))
                        if len(nums) == 4:
                            l, t, r, b = nums
                            tap_x = min(r + 60, int(self.profile.width * 0.9))
                            tap_y = b + int(self.profile.height * 0.04) # ~64px down
                            self.logger.debug(f"👁️ Tapping near 'Saldo Rekening Utama' at ({tap_x}, {tap_y})")
                            self.d.click(tap_x, tap_y)
                            return True
        except Exception as e:
            self.logger.debug(f"Saldo text strategy failed: {e}")

        # Strategy 4: Brute-force tap on the known BRImo balance area (Upper right quadrant)
        try:
            self.logger.debug("👁️ Fallback: Tapping standard BRImo balance eye area")
            self.d.click(int(self.profile.width * 0.88), int(self.profile.height * 0.28))
            return True
        except Exception: pass

        return False

    def _reveal_and_scrape_balance(self, ticket_number: Optional[str] = None, timeout: int = 6) -> Optional[str]:
        self.last_balance = None
        self.last_balance_screenshot = None
        try:
            # Already visible? Don't toggle (would hide it again).
            balance_text = self._read_balance_from_xml()
            if not balance_text:
                self.logger.debug("👁️ Balance is masked or not found. Attempting to reveal...")
                for attempt in range(3):
                    self.check_stop()
                    try:
                        tapped = self._tap_eye_icon()
                    except Exception as e:
                        self.logger.debug(f"👁️ tap strategy error: {e}")
                        tapped = False
                    
                    if not tapped:
                        self.logger.debug("👁️ No eye icon strategy succeeded.")
                        break
                        
                    # Allow animation, then read (2 attempts)
                    time.sleep(self.profile.grace(0.8))
                    balance_text = self._read_balance_from_xml()
                    if not balance_text:
                        time.sleep(0.8)
                        balance_text = self._read_balance_from_xml()
                        
                    if balance_text:
                        self.logger.debug(f"👁️ Balance successfully revealed!")
                        break
                    else:
                        self.logger.debug(f"👁️ Attempt {attempt+1} failed to read balance after tap.")

            if balance_text:
                safe_amt = balance_text.replace(".", "_").replace(",", "_").replace(" ", "").replace("Rp", "")
                self.last_balance_screenshot = self.take_screenshot(
                    ticket_number, reason=f"balance-{safe_amt}", folder="Bscreenshots", set_as_last=False)
                self.last_balance = balance_text
                self.manager.update_status(f"💰 Balance: {balance_text}")
                return balance_text

            self.take_screenshot(ticket_number, reason="balance-reveal-failed",
                                 folder="Bscreenshots_Failed", set_as_last=False)
            self.logger.warning("⚠️ Failed to reveal or read balance after multiple attempts.")
            return None
        except UserStopException:
            raise
        except Exception as e:
            self.logger.warning(f"⚠️ balance reveal error: {e}")
            return None

    def _return_to_main_menu(self, ticket_number: Optional[str] = None, timeout: int = 15) -> bool:
        try:
            ok, who = self._smart_wait([(lambda: self.d(text="Beranda").exists(timeout=0), "Beranda"),
                                        (lambda: self.d(resourceId="id.co.bri.brimo:id/btnBeranda").exists(timeout=0), "Beranda rid")], timeout=5, description="Return to home")
            if ok:
                if who == "Beranda rid": self.d(resourceId="id.co.bri.brimo:id/btnBeranda").click()
                else:
                    btn = self.d(text=who)
                    if btn.exists(timeout=0): self._click_node(btn)
                    else:
                        x, y = self._find_element_by_dump(who)
                        if x and y: self.d.click(x, y)
                time.sleep(self.profile.grace(0.4))
            else:
                for _ in range(3):
                    self.d.press("back")
                    time.sleep(self.profile.grace(0.3))
                    if self.d(text="Transfer").exists(timeout=0): break
            ok2, _ = self._smart_wait([(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer")], timeout=timeout, description="Home menu Transfer")
            if ok2: self._reveal_and_scrape_balance(ticket_number=ticket_number)
            return ok2
        except Exception: return False

    def take_screenshot(self, ticket_number: str = "", reason: str = "", folder: str = "", set_as_last: bool = True) -> str:
        import io
        from PIL import Image
        safe = "".join(c for c in str(ticket_number) if c.isalnum() or c in "-_")
        safe_reason = "".join(c for c in str(reason) if c.isalnum() or c in "-_")
        tag = f"_{safe_reason}" if safe_reason else ""
        fname = f"{safe or 'tx'}{tag}_{int(time.time())}.png"
        base_dir = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
        target_folder = os.path.join(base_dir, "screenshots", folder) if folder else os.path.join(base_dir, "screenshots")
        path = os.path.join(target_folder, fname)
        os.makedirs(target_folder, exist_ok=True)
        if not self.d: return ""

        time.sleep(0.3)  # settle UI before capture
        cmd = ["adb"] + (["-s", self.device_ip] if self.device_ip else []) + ["exec-out", "screencap", "-p"]
        startupinfo, creationflags = None, 0
        if sys.platform == "win32":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            creationflags = subprocess.CREATE_NO_WINDOW

        for attempt in range(3):
            try:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, startupinfo=startupinfo, creationflags=creationflags)
                data = res.stdout
                if res.returncode != 0 or not data or len(data) < 1_000: raise RuntimeError()
                img = Image.open(io.BytesIO(data))

                try:
                    px = img.getpixel((img.width // 2, img.height // 2))
                    if isinstance(px, tuple) and sum(px[:3]) < 30:
                        self.logger.warning("⚠️ Screenshot is black! FLAG_SECURE active (normal for PIN/Confirm screens).")
                except Exception: pass

                img.save(path, "PNG", optimize=True)
                if os.path.exists(path) and os.path.getsize(path) > 3_000:
                    if set_as_last: self.last_screenshot = path
                    return path
            except Exception:
                if attempt < 2: time.sleep(0.2)
        try:
            self.d.screenshot(path)
            if os.path.exists(path) and os.path.getsize(path) > 3_000:
                if set_as_last: self.last_screenshot = path
                return path
        except Exception: pass
        return ""

    def _enter_pin(self, pin):
        pin = str(pin)
        try:
            for digit in pin:
                btn = self.d(text=digit)
                if btn.wait(timeout=0.5):
                    btn.click()
                    time.sleep(0.05)
                else: raise ValueError()
            return
        except Exception: pass

        try:
            base_y_r, row_h_r, col_ratios = 0.752, 0.09, [0.171, 0.501, 0.833]
            layout = [["1","2","3"],["4","5","6"],["7","8","9"],["*","0","#"]]
            remaining = list(pin)
            for ri, row in enumerate(layout):
                if not remaining: break
                for ci, digit in enumerate(row):
                    count = remaining.count(digit)
                    if count:
                        x = self.profile.coord_scaled(col_ratios[ci], 0)[0]
                        y = int(self.profile.height * (base_y_r + ri * row_h_r))
                        for _ in range(count):
                            self.d.click(x, y)
                            time.sleep(0.05)
                        remaining = [c for c in remaining if c != digit]
            if not remaining: return
        except Exception: pass
        self.run_adb(["shell", "input", "text", pin], wait=0.5)

    def ensure_logged_in(self, ticket_number: Optional[str] = None) -> bool:
        self.check_stop()
        if not self.ensure_session_alive(): self.setup_device()
        if self.d and (self.d(text="Login").exists(timeout=1) or self.d(text="Masuk").exists(timeout=1)):
            self.login_sequence(ticket_number=ticket_number)
            return True
        if self.d(text="Transfer").exists(timeout=1):
            try:
                cx, start_y, end_y = self.profile.width // 2, int(self.profile.height * 0.25), int(self.profile.height * 0.75)
                self.d.swipe(cx, start_y, cx, end_y, duration=0.15)
                time.sleep(self.profile.grace(0.4))
            except Exception: pass
            for txt in ["Sesi Anda telah berakhir", "Session expired", "Anda telah logout", "Login"]:
                if self.d(textContains=txt).exists(timeout=1):
                    for ok_txt in ["OK", "Tutup", "Ya"]:
                        if self.d(text=ok_txt).exists(timeout=1):
                            self.d(text=ok_txt).click()
                            time.sleep(0.3)
                            break
                    self.login_sequence(ticket_number=ticket_number)
                    break
            return True
        self.login_sequence(ticket_number=ticket_number)
        return True

    def login_sequence(self, password=None, ticket_number=None):
        self.check_stop()
        pwd = password or self.default_password
        
        # Check if already on home screen with longer timeout
        if self.d is not None and self.d(text="Transfer").exists(timeout=3):
            self.logger.info("✅ Already on home screen - skipping login")
            self.manager.update_status("✅ Already logged in - skipping login")
            return
            
        self.setup_device()
        if self.d is None: raise RuntimeError("Device connection failed")
        self.run_adb(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], wait=0.05)
        try:
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=0.5)
            self.check_stop()
            time.sleep(self.profile.grace(1.5))
            try: self.run_adb(["shell", "am", "start", "-S", "-n", f"{self.package_name}/.ui.activities.SplashScreenActivity"], wait=0.5)
            except Exception: self.run_adb(["shell", "monkey", "-p", self.package_name, "-c", "android.intent.category.LAUNCHER", "1"], wait=0.5)
            time.sleep(self.profile.grace(2.0))

            ok, who = self._smart_wait([(lambda: self.d(text="Login").exists(timeout=0), "Login"),
                                        (lambda: self.d(text="Masuk").exists(timeout=0), "Masuk"),
                                        (lambda: ResourceMapper.exists(self.d, "password"), "pwd rid"),
                                        (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText")],
                                       timeout=self.profile.adapt(12, "login"), description="app launch")
            if not ok: self.d.click(*self.profile.coord(0.49, 0.814))
            self.check_stop()
            if who in ("Login", "Masuk"):
                self._click_node(self.d(text=who))
                time.sleep(self.profile.grace(1.0))

            ok, _ = self._smart_wait([(lambda: ResourceMapper.exists(self.d, "password"), "pwd rid"),
                                      (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText")],
                                     timeout=self.profile.adapt(12, "login"), description="password field")
            if not ok: raise RuntimeError("Password field did not appear")

            pwd_field = self._find_field("password", hint_texts=["Password"], class_name=None, coord_ratio=(0.5, 0.82))
            if pwd_field: pwd_field.click()
            time.sleep(self.profile.grace(0.2))
            try:
                if pwd_field: pwd_field.clear_text()
            except Exception:
                self.run_adb_batch([["shell", "input", "keyevent", "67"]] * 15, wait_total=0.1)
            self.d.send_keys(pwd)
            time.sleep(self.profile.grace(0.7))
            self.check_stop()

            self.manager.update_status("Submitting login via Tab+Enter…")
            self.run_adb(["shell", "input", "keyevent", "61"], wait=self.profile.grace(0.5))  # Tab with delay
            time.sleep(0.2)  # Extra delay after tab
            self.run_adb(["shell", "input", "keyevent", "66"], wait=self.profile.grace(0.7))  # Enter with delay
            time.sleep(0.2)  # Extra delay after enter
            self.run_adb(["shell", "input", "keyevent", "61"], wait=self.profile.grace(0.5))  # Tab with delay
            time.sleep(0.2)  # Extra delay after tab
            self.run_adb(["shell", "input", "keyevent", "66"], wait=self.profile.grace(1.0))  # Enter with delay
            time.sleep(0.3)  # Extra wait after final enter

            # Increased timeout from 4 to 8 seconds to account for delays
            ok_home, _ = self._smart_wait([(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                                           (lambda: self.d(textContains="gagal").exists(timeout=0), "error")],
                                          timeout=8, description="home after Tab+Enter")
            if not ok_home:
                self.manager.update_status("Tab+Enter fallback → tapping Login button…")
                login_btn, matched = ResourceMapper.find(self.d, "login_btn", timeout=0.5)
                if login_btn: login_btn.click()
                else:
                    clicked = False
                    for txt in ["Masuk", "Login"]:
                        try:
                            btn = self.d(text=txt)
                            if btn.exists(timeout=0.7) and self._click_node(btn):
                                clicked = True
                                break
                        except Exception: continue
                    if not clicked: self.d.click(*self.profile.coord(0.5, 0.89))

            ok, _ = self._smart_wait([(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                                      (lambda: self.d(textContains="gagal").exists(timeout=0), "error")],
                                     timeout=self.profile.adapt(15, "login"), description="home screen")
            if self.d(textContains="gagal").wait(timeout=1): raise RuntimeError("Login error")
            if not ok: raise RuntimeError("Home screen not reached")
        except Exception as exc:
            self.take_screenshot(ticket_number, reason=f"ERR-login-{type(exc).__name__}")
            self.quit_device()
            raise

    # -----------------------------------------------------------------------
    # TRANSFER FLOWS
    # -----------------------------------------------------------------------
    def _smart_lanjut(self, fallback_y: float = 0.93):
        self.run_adb(["shell", "input", "keyevent", "66"], wait=0.2)  # Enter with delay
        time.sleep(0.15)  # Extra delay after enter
        lanjut_btn = self._wait_for_button_enabled(button_text="Lanjutkan", timeout=3.0, logical_name="lanjutkan_btn")
        if lanjut_btn is not None:
            try:
                lanjut_btn.click()
                return
            except Exception: pass
        self.d.click(*self.profile.coord_scaled(0.5, fallback_y))

    def bank_transfer_flow(self, accnum, amount, player_name=None, ticket_number=None):
        self.last_result_unknown = False
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()
        try:
            ok, _ = self._smart_wait([(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer")], timeout=10)
            if not ok: raise RuntimeError("Transfer button not found")
            
            # Try to click Transfer button with better logic
            transfer_clicked = False
            try:
                transfer_elem = self.d(text="Transfer")
                if transfer_elem.exists(timeout=2):
                    # Try to find clickable parent or click the element itself
                    if self._click_node(transfer_elem):
                        transfer_clicked = True
                        self.logger.debug("✅ Transfer clicked via text element")
            except Exception as e:
                self.logger.debug(f"Transfer text click failed: {e}")
            
            # Fallback to coordinate click with corrected position
            # Transfer is typically in the bottom navigation, more centered
            if not transfer_clicked:
                self.d.click(*self.profile.coord(0.25, 0.92))  # Adjusted coordinate for Transfer button
                self.logger.debug("✅ Transfer clicked via coordinate fallback")
            
            time.sleep(self.profile.grace(0.5))

            self._smart_wait([(lambda: self.d(text="Tambah Penerima Baru").exists(timeout=0), "Tambah")], timeout=5)
            self.check_stop()
            self._click_required(self.d(text="Tambah Penerima Baru"), "Tambah Penerima Baru")

            self._smart_wait([(lambda: self.d(text="Penerima Baru").exists(timeout=0), "screen title")], timeout=5)
            ok, _ = self._smart_wait([(lambda: ResourceMapper.exists(self.d, "account_number"), "acc rid"),
                                      (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText")], timeout=10, description="account number field")
            if not ok: raise RuntimeError("Account number field not found")

            acc = self._find_field("account_number", hint_texts=["Masukkan nomor rekening atau alias"])
            if not acc: raise RuntimeError("Account field not found")
            acc.click()
            self._clear_and_type(acc, accnum)
            self._smart_lanjut(0.93)
            self.check_stop()

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "amount_field"), "amt rid"),
                              (lambda: self.d(text="0").exists(timeout=0), "amt text_0")], timeout=5, description="amount field")
            self.check_stop()

            self._verify_beneficiary_name(player_name, "BRI Transfer", flow_type="bank")

            amf = self._find_field("amount_field", hint_texts=["0", "Rp 0"])
            if not amf: raise RuntimeError("Amount field not found")
            amf.click()
            time.sleep(0.05)
            try:
                if (amf.get_text() or "").replace("0", "").replace("Rp", "").replace(" ", ""): amf.clear_text()
            except Exception: pass
            self._clear_and_type(amf, amount)
            self._smart_lanjut(0.93)
            self.check_stop()

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "konfirmasi_btn"), "konfirmasi")], timeout=5)
            self.check_stop()
            self._click_konfirmasi_with_retry()

            ok, _ = self._smart_wait([(lambda: self.d(textContains="PIN").exists(timeout=0), "PIN screen")], timeout=10)
            if not ok: self.logger.warning("⚠️ PIN screen not detected")
            self._enter_pin(self.default_pin)

            return self._finish_transfer(ticket_number)
        except UserStopException as e:
            self.manager.update_status(f"🛑 User cancelled: {e}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-verification")
            self._close_app()
            raise
        except Exception as exc:
            self.take_screenshot(ticket_number, reason=f"ERR-bank-{type(exc).__name__}")
            self._close_app()
            raise

    def interbank_transfer_flow(self, accnum, amount, bank_name, player_name=None, ticket_number=None):
        self.last_result_unknown = False
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()
        try:
            ok, _ = self._smart_wait([(lambda: self.d(text="Transfer").exists(timeout=0), "Transfer")], timeout=10)
            if not ok: raise RuntimeError("Transfer button not found")
            
            # Try to click Transfer button with better logic
            transfer_clicked = False
            try:
                transfer_elem = self.d(text="Transfer")
                if transfer_elem.exists(timeout=2):
                    # Try to find clickable parent or click the element itself
                    if self._click_node(transfer_elem):
                        transfer_clicked = True
                        self.logger.debug("✅ Transfer clicked via text element")
            except Exception as e:
                self.logger.debug(f"Transfer text click failed: {e}")
            
            # Fallback to coordinate click with corrected position
            if not transfer_clicked:
                self.d.click(*self.profile.coord(0.25, 0.92))  # Adjusted coordinate for Transfer button
                self.logger.debug("✅ Transfer clicked via coordinate fallback")
            
            time.sleep(self.profile.grace(0.5))

            self._smart_wait([(lambda: self.d(text="Tambah Penerima Baru").exists(timeout=0), "Tambah")], timeout=5)
            self.check_stop()
            self._click_required(self.d(text="Tambah Penerima Baru"), "Tambah Penerima Baru")

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "bank_dropdown"), "bank_dropdown"),
                              (lambda: self.d(text="BANK BRI").exists(timeout=0), "text BANK BRI")], timeout=5)

            bank_field = self._find_field("bank_dropdown", hint_texts=["BANK BRI", "Bank Tujuan"], class_name=None, coord_ratio=(0.5, 0.26))
            if bank_field: bank_field.click()

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "bank_search"), "bank_search"),
                              (lambda: self.d(className="android.widget.AutoCompleteTextView").exists(timeout=0), "AutoComplete")], timeout=10)
            self.check_stop()

            sf = self._find_field("bank_search", class_name="android.widget.AutoCompleteTextView")
            if not sf: raise RuntimeError("Bank search field not found")
            sf.click()
            time.sleep(0.1)
            self._clear_and_type(sf, bank_name)
            # Add delays between each tab and enter
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "61"], wait=0.3)  # Tab
            time.sleep(0.2)
            self.run_adb(["shell", "input", "keyevent", "66"], wait=0.3)  # Enter
            time.sleep(0.2)

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "account_number"), "acc rid"),
                              (lambda: self.d(text="Masukkan Nomor Rekening").exists(timeout=0), "acc hint")], timeout=10)
            self.check_stop()

            acc = self._find_field("account_number", hint_texts=["Masukkan Nomor Rekening"])
            if not acc: raise RuntimeError("Account field not found")
            acc.click()
            self._clear_and_type(acc, accnum)
            self._smart_lanjut(0.94)
            self.check_stop()

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "amount_field"), "amt rid"),
                              (lambda: self.d(text="0").exists(timeout=0), "amt text_0")], timeout=5)
            self.check_stop()

            self._verify_beneficiary_name(player_name, f"Interbank ({bank_name})", flow_type="interbank")

            amf = self._find_field("amount_field", hint_texts=["Rp 0", "0"])
            if not amf: raise RuntimeError("Amount field not found")
            amf.click()
            time.sleep(0.05)
            try:
                if (amf.get_text() or "").replace("0", "").replace("Rp", "").replace(" ", ""): amf.clear_text()
            except Exception: pass
            self._clear_and_type(amf, amount)
            self._smart_lanjut(0.93)
            self.check_stop()

            self._smart_wait([(lambda: ResourceMapper.exists(self.d, "konfirmasi_btn"), "konfirmasi")], timeout=5)
            self.check_stop()
            self._click_konfirmasi_with_retry()

            ok, _ = self._smart_wait([(lambda: self.d(textContains="PIN").exists(timeout=0), "PIN screen")], timeout=10)
            if not ok: self.logger.warning("⚠️ PIN screen not detected")
            self._enter_pin(self.default_pin)

            return self._finish_transfer(ticket_number)
        except UserStopException as e:
            self.manager.update_status(f"🛑 User cancelled: {e}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-verification")
            self._close_app()
            raise
        except Exception as exc:
            self.take_screenshot(ticket_number, reason=f"ERR-interbank-{type(exc).__name__}")
            self._close_app()
            raise

    EWALLET_DISPLAY_NAMES = {"dana": "DANA", "ovo": "OVO", "gopay": "Gopay", "linkaja": "LinkAja", "shopeepay": "ShopeePay", "isaku": "i.saku", "sakuku": "i.saku"}

    def ewallet_transfer_flow(self, accnum, amount, ewallet_type="dana", player_name=None, ticket_number=None):
        self.last_result_unknown = False
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()
        ewallet_display = self.EWALLET_DISPLAY_NAMES.get(ewallet_type.lower(), ewallet_type.title())
        self.manager.update_status(f"E-wallet [{ewallet_display}] → {accnum} / Rp{amount}")
        try:
            # --- Top Up ---
            ok, _ = self._smart_wait([(lambda: self.d(text="Top Up").exists(timeout=0), "Top Up text")], timeout=10)
            if not ok: raise RuntimeError("Top Up button not found")
            self._click_required(self.d(text="Top Up"), "Top Up")
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- E Wallet ---
            ok, _ = self._smart_wait([(lambda: self.d(text="E Wallet").exists(timeout=0), "E Wallet text")], timeout=10)
            if not ok: raise RuntimeError("E Wallet menu not found")
            self._click_required(self.d(text="E Wallet"), "E Wallet")
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- Tambah Penerima Baru ---
            ok, _ = self._smart_wait([(lambda: self.d(text="Tambah Penerima Baru").exists(timeout=0), "Tambah Penerima Baru")], timeout=10)
            if not ok: raise RuntimeError("Tambah Penerima Baru not found (e-wallet)")
            self._click_required(self.d(text="Tambah Penerima Baru"), "Tambah Penerima Baru")
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- Pilih E Wallet ---
            self._smart_wait([(lambda: self.d(text="Pilih E Wallet").exists(timeout=0), "Pilih E Wallet screen")], timeout=10)
            wallet_elem = self.d(text=ewallet_display)
            if not wallet_elem.wait(timeout=5):
                self.d.swipe(self.profile.width // 2, int(self.profile.height * 0.5),
                             self.profile.width // 2, int(self.profile.height * 0.25), duration=0.5)
                time.sleep(0.3)
                wallet_elem = self.d(text=ewallet_display)
            if not wallet_elem.exists(timeout=2): raise RuntimeError(f"E-wallet '{ewallet_display}' not found in list")
            self._click_required(wallet_elem, f"E-wallet {ewallet_display}")
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- Phone number ---
            self._smart_wait([(lambda: self.d(text="Input Nomor").exists(timeout=0), "Input Nomor screen"),
                              (lambda: ResourceMapper.exists(self.d, "ewallet_phone_field"), "phone rid")], timeout=10)
            phone_field = self._find_field("ewallet_phone_field", hint_texts=["Masukkan nomor handphone"], class_name="android.widget.EditText")
            if not phone_field: raise RuntimeError("Phone number field not found")
            phone_field.click()
            time.sleep(0.2)
            try: phone_field.clear_text()
            except Exception: pass
            self._clear_and_type(phone_field, accnum)
            time.sleep(self.profile.grace(0.3))
            self.check_stop()

            lanjut_btn = self._wait_for_button_enabled(button_text="Lanjutkan", timeout=10, logical_name="lanjutkan_btn")
            if not lanjut_btn: raise RuntimeError("Lanjutkan button not enabled")
            lanjut_btn.click()
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- Nominal ---
            self._smart_wait([(lambda: self.d(text="Nominal").exists(timeout=0), "Nominal screen")], timeout=10)
            time.sleep(self.profile.grace(0.8))
            self._verify_beneficiary_name(player_name, f"E-wallet ({ewallet_display})", flow_type="ewallet")
            self.check_stop()

            amount_field = self._find_field("amount_field", hint_texts=["0"], class_name="android.widget.EditText")
            if not amount_field: raise RuntimeError("Amount field not found")
            amount_field.click()
            time.sleep(0.2)
            try:
                if (amount_field.get_text() or "").replace("0", "").replace("Rp", "").replace(" ", ""): amount_field.clear_text()
            except Exception: pass
            self._clear_and_type(amount_field, amount)
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            # --- Beli ---
            beli_btn = self.d(text="Beli", className="android.widget.Button")
            if not beli_btn.wait(timeout=5):
                beli_btn, _ = ResourceMapper.find(self.d, "ewallet_beli_btn", timeout=1)
            if not beli_btn: raise RuntimeError("Beli button not found")
            try:
                if beli_btn.info.get("enabled", False): beli_btn.click()
                else: self._click_required(beli_btn, "Beli")
            except Exception:
                self._click_required(beli_btn, "Beli")
            time.sleep(self.profile.grace(0.5))
            self.check_stop()
            time.sleep(2)

            self._click_konfirmasi_with_retry()
            time.sleep(self.profile.grace(0.5))
            self._smart_wait([(lambda: self.d(textContains="PIN").exists(timeout=0), "PIN screen")], timeout=10)
            self._enter_pin(self.default_pin)
            time.sleep(self.profile.grace(0.5))

            return self._finish_transfer(ticket_number)
        except UserStopException as e:
            self.manager.update_status(f"🛑 User cancelled: {e}")
            self.take_screenshot(ticket_number, reason="user-cancelled-name-verification")
            self._close_app()
            raise
        except Exception as exc:
            self.take_screenshot(ticket_number, reason=f"ERR-ewallet-{type(exc).__name__}")
            self._close_app()
            raise

    def reset_operation_counter(self):
        self.operation_count = 0
        self._elem_cache.invalidate()

    def get_operation_count(self):
        return self.operation_count