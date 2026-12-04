# bni_bank.py - v6: SPEED OPTIMIZED + RESTORED LANJUT LOGIC + NAME VERIFICATION
#
# KEY UPGRADES MERGED:
#   1. HOME-MENU PARKING: Returns to home screen after every transaction.
#   2. AUTO-RELOGIN (SOFT REFRESH): Pull-down refresh catches silent logouts instantly.
#   3. BALANCE SCRAPING: Auto-reveals "Saldo", scrapes it, and saves to 'Bscreenshots'.
#   4. PYINSTALLER-SAFE SCREENSHOTS: Inherited from BankBase.
#   5. PRESERVED: Char-by-char input engine, Resource ID targeting, and loading grace fixes.
#   6. HUMANIZED TYPING: Absolute speed (not multiplied by device grace) + digit-only verification.
#   7. RESTORED: _wait_for_lanjut for amount screens + 0.5s validation delay.
#   8. NAME VERIFICATION: Extracts the beneficiary name shown on the "Detail transfer"
#      screen (after account number entry, before amount) and fuzzy-matches it against
#      the expected player_name before the flow is allowed to continue toward PIN entry.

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
from BCABank import BankBase, DeviceProfile, ewallet_name_matches


class UserStopException(Exception):
    pass


def run_hidden(cmd: list, **kwargs):
    si, cf = None, 0
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        cf = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, startupinfo=si, creationflags=cf, **kwargs)


class BNIBank(BankBase):

    def __init__(self, manager, device_ip=None, bank_variant="BNI 1"):
        self.manager = manager
        self.bank_name = bank_variant
        self.device_ip = device_ip
        self.package_name = "id.bni.wondr"
        self.operation_count = 0
        self.d = None
        self.timeout = 20

        self.profile = DeviceProfile()
        self.profile.is_wifi = bool(device_ip)

        self.default_password = os.getenv("BNI_PASSWORD", "Bb789789")
        self.default_pin = os.getenv("BNI_PIN", "789789")

        self.last_screenshot = None
        self.last_balance = None
        self.last_balance_screenshot = None

        self._setup_logging()
        self.hide_console()

    def _setup_logging(self):
        tag = self.device_ip or "usb"
        self.logger = logging.getLogger(f"BNIBank.{tag}")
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
                if hwnd:
                    u32.ShowWindow(hwnd, 0)
            except Exception:
                pass

    def check_stop(self):
        if not getattr(self.manager, "is_running", True):
            raise UserStopException("Operation stopped by user")

    # -----------------------------------------------------------------------
    # Smart wait engine
    # -----------------------------------------------------------------------

    def _smart_wait(self, conditions, timeout=20, description="element"):
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            for fn, label in conditions:
                try:
                    if fn():
                        self.logger.debug(f"✅ smart_wait: '{label}' ({description})")
                        return True, label
                except Exception as exc:
                    self.logger.debug(f"probe [{label}]: {exc}")
            time.sleep(interval)
        self.logger.warning(f"⏰ timeout {timeout}s ({description})")
        return False, ""

    def _wait_for_button_enabled(self, button_text, timeout=10, resource_id=None, next_indicator=None):
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if next_indicator is not None:
                try:
                    if next_indicator.exists(timeout=0):
                        self.logger.debug("⚡ next screen — skipping button wait")
                        return None
                except Exception:
                    pass
            if resource_id:
                try:
                    btn = self.d(resourceId=resource_id)
                    if btn.exists(timeout=0) and btn.info.get("enabled", False):
                        return btn
                except Exception:
                    pass
            try:
                elem = self.d(text=button_text)
                if elem.exists(timeout=0):
                    node = elem
                    while node and not node.info.get("clickable", False):
                        node = node.parent()
                    if node and node.info.get("enabled", False):
                        return node
            except Exception:
                pass
            time.sleep(interval)
        return None

    # ✅ RESTORED: Original working logic for "Lanjut" after amount entry
    def _wait_for_lanjut(self, button_text, timeout=10, resource_id=None):
        start = time.time()
        while time.time() - start < timeout:
            if resource_id:
                btn = self.d(resourceId=resource_id)
                if btn.exists(timeout=0) and btn.info.get('enabled', False):
                    return btn
            text_elem = self.d(text=button_text)
            if text_elem.exists(timeout=0):
                elem = text_elem
                while elem and not elem.info.get('clickable', False):
                    try:
                        elem = elem.parent()
                    except Exception:
                        break
                if elem and elem.info.get('enabled', False):
                    return elem
            time.sleep(0.12)
        return None

    # -----------------------------------------------------------------------
    # ⚡ SPEED-OPTIMIZED: Human Jitter without Device Grace Multipliers
    # -----------------------------------------------------------------------

    def _type_char_by_char(self, element, text: str, delay_base: float = 0.035,
                           clear_first: bool = True, verify: bool = True) -> bool:
        try:
            if not text:
                return True
            clean_text = str(text).strip()
            element.click()
            time.sleep(0.2) 

            if clear_first:
                element.clear_text()
                time.sleep(0.1)
                self.d.press("backspace")
                self.d.press("backspace")
                time.sleep(0.1)

            for char in clean_text:
                self.d.send_keys(char, clear=False)
                human_delay = delay_base + random.uniform(0.01, 0.04)  # was 0.07 + 0.02-0.08
                time.sleep(human_delay)

            time.sleep(0.2)

            if verify:
                entered = element.get_text() or ""
                entered_digits = re.sub(r"\D", "", entered)
                expected_digits = re.sub(r"\D", "", clean_text)

                if entered_digits != expected_digits:
                    self.logger.warning(f"[!] Input mismatch: expected '{expected_digits}', got '{entered_digits}' (raw: '{entered}')")
                    if clear_first:
                        element.clear_text()
                        time.sleep(0.1)
                    for char in clean_text:
                        safe_char = char.replace("'", "'\\''")
                        self.run_adb(["shell", f"input text '{safe_char}'"], wait=0.08 + random.uniform(0.02, 0.06))
                    time.sleep(0.2)
            return True
        except Exception as e:
            self.logger.error(f"[!] Char-by-char typing failed: {e}")
            return False

    def _type_via_adb_char(self, text: str, delay: float = 0.08) -> bool:
        try:
            for char in str(text).strip():
                safe_char = char.replace("'", "'\\''")
                human_delay = delay + random.uniform(0.02, 0.06)
                self.run_adb(["shell", f"input text '{safe_char}'"], wait=human_delay)
            return True
        except Exception as e:
            self.logger.error(f"[!] ADB char typing failed: {e}")
            return False

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def _find_clickable_parent(self, element):
        try:
            parent = element.parent()
            while parent and not parent.info.get("clickable", False):
                parent = parent.parent()
            return parent
        except Exception as e:
            self.logger.debug(f"Error finding clickable parent: {e}")
            return None

    def get_current_xml(self):
        try:
            raw = self.d.dump_hierarchy(compressed=True)
            if raw:
                return raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
        except Exception as e:
            self.logger.debug(f"XML dump failed: {e}")
        return None

    def _find_element_by_dump(self, text: str) -> Tuple[Optional[int], Optional[int]]:
        try:
            xml = self.get_current_xml()
            if not xml:
                return None, None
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

    # -----------------------------------------------------------------------
    # 👤 NAME VERIFICATION (Regex XML Parsing + Fuzzy Match)
    # -----------------------------------------------------------------------

    def _extract_name_by_regex(self, flow_type: str = "bank") -> Optional[str]:
        """
        Extract the beneficiary name shown on BNI's "Detail transfer" (bank/interbank)
        or "Top-up <wallet>" (ewallet) screen. Tries known resource IDs first (fast,
        reliable), then falls back to regex/XML bounds scanning.
        """
        try:
            # === STEP 1: Resource-ID lookup first ===
            res_ids_to_check = {
                "ewallet": ["EWalletTopUpGatherBeneficiaryAccountName"],
                "bank": ["TransferGatherBeneficiaryAccountName",
                        "MaverickTextFieldBasicTextFieldNewAccountDestinationName"],
                "interbank": ["TransferGatherBeneficiaryAccountName",
                            "MaverickTextFieldBasicTextFieldNewAccountDestinationName"],
            }
            target_ids = res_ids_to_check.get(flow_type, [])
            for res_id in target_ids:
                try:
                    elem = self.d(resourceId=res_id)
                    if elem.exists(timeout=0.5):
                        name = elem.get_text().strip()
                        if name and len(name) > 2:
                            return name
                except Exception as e:
                    self.logger.debug(f"resourceId lookup [{res_id}] failed: {e}")

            # === STEP 2: XML fallback ===
            xml_content = self.get_current_xml()
            if not xml_content:
                return None

            excluded = {
                "TRANSFER KE PENERIMA BARU", "DETAIL TRANSFER", "PENERIMA BARU",
                "SUMBER DANA", "JUMLAH TRANSFER", "METODE TRANSFER", "CATATAN",
                "IMMEDIATE", "SCHEDULED", "RECURRING", "LANJUT", "IDR", "RP",
                "TRANSFER SEKARANG", "TOP-UP SEKARANG", "TOP-UP PENERIMA BARU",
                "DANA", "OVO", "GOPAY", "LINKAJA", "SHOPEEPAY", "SAKUKU",
                "PILIH BANK", "BNI", "WONDR", "BERANDA", "MENU UTAMA",
                "MASUKIN PIN WONDR", "PIN"
            }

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

                min_y = int(screen_height * 0.10)
                max_y = int(screen_height * 0.45)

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

            # === STEP 3: Last-resort generic regex scan (original fallback) ===
            name_pattern = r'text="([A-Z]{2,}(?:\s+[A-Z]+)*)"'
            name_matches = re.findall(name_pattern, xml_content)
            excluded_flat = [
                "Transfer ke penerima baru", "Detail transfer", "Penerima Baru",
                "Sumber Dana", "Jumlah Transfer", "Metode Transfer", "Catatan",
                "IMMEDIATE", "SCHEDULED", "RECURRING", "Lanjut", "IDR", "Rp",
                "Transfer Sekarang", "Top-up Sekarang", "Top-up penerima baru",
                "DANA", "OVO", "GoPay", "LinkAja", "ShopeePay", "sakuku",
                "Pilih bank", "BNI", "wondr", "Beranda", "Menu Utama",
                "Masukin PIN wondr", "PIN"
            ]
            for name in name_matches:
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
        

    def verify_account_name_u2(self, expected_name: str, flow_type: str = "bank",
                            threshold: float = 85.0) -> Tuple[Optional[bool], Optional[str]]:
        try:
            extracted = self._extract_name_by_regex(flow_type=flow_type)
            if not extracted:
                return None, None

            # 💳 E-wallet screens show masked / labelled names ("Da******D",
            # "DANA - Dxxx"), so use the masked-aware matcher first. If it
            # doesn't match we fall through to the normal check.
            if flow_type == "ewallet" and ewallet_name_matches(extracted, expected_name):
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
                                  flow_type: str = "bank") -> None:
        """
        Shared name-check helper used by bank_transfer_flow, ewallet_transfer_flow,
        and interbank_transfer_flow. Raises UserStopException if the user declines
        to proceed after a failed/unclear match.
        """
        if not player_name:
            return
        self.manager.update_status(f"🔍 Verifying beneficiary name ({transfer_label})...")
        result, extracted = self.verify_account_name_u2(player_name, flow_type=flow_type, threshold=85.0)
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

    def check_transfer_success(self, timeout=25):
        success_texts = ["sukses", "Transaksi berhasil", "Transfer Successful",
                         "Transaction Successful", "success", "Done", "berhasil"]
        fail_texts = ["gagal", "failed"]
        all_conds = (
            [(lambda t=t: self.d(textContains=t).exists(timeout=0), t) for t in success_texts] +
            [(lambda t=t: self.d(textContains=t).exists(timeout=0), t) for t in fail_texts]
        )
        ok, label = self._smart_wait(all_conds, timeout, "transfer result")
        if not ok:
            return False, "Timeout waiting for result"
        is_ok = label in success_texts
        return is_ok, "Transfer berhasil" if is_ok else "Transfer gagal"

    def run_adb(self, cmd, wait=1.2, retries=0):
        if not self.d:
            self.setup_device()
        if cmd[0] != "shell":
            cmd = ["shell"] + cmd
        full_cmd = " ".join(cmd[1:])
        for attempt in range(max(1, retries + 1)):
            try:
                self.d.shell(full_cmd)
                if wait:
                    time.sleep(wait)
                return True
            except Exception as exc:
                self.logger.warning(f"ADB attempt {attempt+1}: {exc}")
                if attempt >= retries:
                    raise
                time.sleep(0.8 * (attempt + 1))
        return False

    def kill_uiautomator_server(self):
        try:
            if self.d:
                self.d.shell("am force-stop com.wetest.uia2")
            else:
                base = ["adb"] + (["-s", self.device_ip] if self.device_ip else [])
                run_hidden(base + ["shell", "am", "force-stop", "com.wetest.uia2"], capture_output=True)
            time.sleep(0.8)
        except Exception as e:
            self.logger.debug(f"Failed to kill uia2 server: {e}")

    def setup_device(self):
        self.kill_uiautomator_server()
        self.d = u2.connect(self.device_ip) if self.device_ip else u2.connect()
        self.d.implicitly_wait(1)
        self.d.shell("svc power stayon true")
        info = self.d.info
        self.profile.width = info.get("displayWidth", 720)
        self.profile.height = info.get("displayHeight", 1600)
        try:
            brand = self.d.shell("getprop ro.product.brand").output.strip().lower()
            anim = self.d.shell("settings get global window_animation_scale").output.strip()
            if any(x in brand for x in ["xiaomi", "redmi", "poco"]):
                self.profile.oem = "miui"; self.profile.anim_factor = 1.1
            elif "samsung" in brand:
                self.profile.oem = "oneui"; self.profile.anim_factor = 1.05
            elif any(x in brand for x in ["huawei", "honor"]):
                self.profile.oem = "emui"; self.profile.anim_factor = 1.05
            else:
                self.profile.oem = "stock"; self.profile.anim_factor = 1.0
            try:
                mem = self.d.shell("cat /proc/meminfo | grep MemTotal").output
                mb = int(re.search(r'\d+', mem).group()) // 1024
                if mb < 3000:
                    self.profile.is_slow_device = True
            except Exception:
                pass
            try:
                scale = float(anim)
                if scale > 1.0:
                    self.profile.anim_factor *= scale
            except (ValueError, TypeError):
                pass
        except Exception:
            pass
        self.logger.info(f"📱 {self.profile.width}x{self.profile.height} OEM={self.profile.oem}")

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

    def cleanup_resources(self, intensity="light"):
        try:
            self.run_adb(["shell", "rm", "-rf", f"/data/data/{self.package_name}/cache/"], 0.3)
            return True
        except Exception:
            return False

    # -----------------------------------------------------------------------
    # ✅ v5: BALANCE SCRAPING & HOME PARKING
    # -----------------------------------------------------------------------

    def _reveal_and_scrape_balance(self, ticket_number: Optional[str] = None, timeout: int = 6) -> Optional[str]:
        self.last_balance = None
        self.last_balance_screenshot = None
        try:
            self.logger.debug("👁️ Attempting to reveal and scrape BNI balance...")

            def _read_balance():
                try:
                    raw = self.d.dump_hierarchy(compressed=True)
                    xml = raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore")
                    
                    for mm in re.finditer(r'text="(Rp[\s\d.,]+)"', xml, re.IGNORECASE):
                        t = mm.group(1)
                        if any(c.isdigit() for c in t) and "•" not in t and "*" not in t and "Saldo" not in t:
                            return t.strip()
                            
                    for mm in re.finditer(r'text="(IDR[\s\d.,]+)"', xml, re.IGNORECASE):
                        t = mm.group(1)
                        if any(c.isdigit() for c in t) and "•" not in t and "*" not in t:
                            return t.strip()
                            
                except Exception as e:
                    self.logger.debug(f"Balance dump parse: {e}")
                return None

            balance_text = _read_balance()

            if not balance_text:
                clicked = False
                
                for desc_hint in ["eye", "lihat", "show", "mata", "saldo", "balance"]:
                    try:
                        eye = self.d(descriptionContains=desc_hint)
                        if eye.exists(timeout=0.5):
                            p = self._find_clickable_parent(eye)
                            (p or eye).click()
                            clicked = True
                            self.logger.debug(f"✅ Eye clicked via descContains='{desc_hint}'")
                            break
                    except Exception: pass
                    
                if not clicked:
                    try:
                        xp_eye = self.d.xpath("//*[contains(@text, 'Saldo')]/..//*[contains(@class, 'Image') or @clickable='true']")
                        if xp_eye.wait(timeout=1.5):
                            xp_eye.click()
                            clicked = True
                            self.logger.debug("✅ Eye clicked via XPath near Saldo")
                    except Exception: pass
                    
                if not clicked:
                    try:
                        saldo_txt = self.d(textContains="Saldo")
                        if saldo_txt.exists(timeout=1):
                            p = self._find_clickable_parent(saldo_txt)
                            (p or saldo_txt).click()
                            clicked = True
                            self.logger.debug("✅ Clicked 'Saldo' text to toggle")
                    except Exception: pass
                    
                if not clicked:
                    self.d.click(*self.profile.coord(0.85, 0.28))
                    self.logger.debug("✅ Eye clicked via coordinate fallback")
                    
                time.sleep(0.4)

                deadline = time.time() + timeout
                while time.time() < deadline:
                    balance_text = _read_balance()
                    if balance_text:
                        break
                    time.sleep(0.2)

            if balance_text:
                self.logger.info(f"✅ BNI Balance scraped successfully: {balance_text}")
                safe_amt = balance_text.replace(".", "_").replace(",", "_").replace(" ", "").replace("Rp", "").replace("IDR", "")
                ss_path = self.take_screenshot(ticket_number, reason=f"balance-{safe_amt}", folder="Bscreenshots", set_as_last=False)
                self.last_balance = balance_text
                self.last_balance_screenshot = ss_path
                return balance_text
            else:
                self.logger.warning("⚠️ BNI Balance text did not reveal in time.")
                self.take_screenshot(ticket_number, reason="balance-reveal-failed", folder="Bscreenshots_Failed", set_as_last=False)
                return None
        except Exception as exc:
            self.logger.debug(f"_reveal_and_scrape_balance skipped: {exc}")
            return None

    def _return_to_main_menu(self, ticket_number: Optional[str] = None, timeout: int = 15) -> bool:
        try:
            ok, who = self._smart_wait([
                (lambda: self.d(textContains="Beranda").exists(timeout=0), "Beranda"),
                (lambda: self.d(textContains="Menu Utama").exists(timeout=0), "Menu Utama"),
                (lambda: self.d(resourceId="MavIconButtonButtonBeranda").exists(timeout=0), "Beranda rid"),
            ], timeout=5, description="Return to home button")

            if ok:
                if who == "Beranda rid":
                    self.d(resourceId="MavIconButtonButtonBeranda").click()
                else:
                    btn = self.d(textContains=who)
                    if btn.exists(timeout=0):
                        btn.click()
                    else:
                        x, y = self._find_element_by_dump(who)
                        if x and y:
                            self.d.click(x, y)
                time.sleep(self.profile.grace(0.55))
            else:
                self.logger.debug("⚠️ Home button not found, pressing back...")
                for _ in range(3):
                    self.d.press("back")
                    time.sleep(self.profile.grace(0.2))
                    if self.d(text="Transfer").exists(timeout=0) or self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=0):
                        break

            ok2, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=0), "Transfer rid"),
            ], timeout=timeout, description="Home menu Transfer button")

            if ok2:
                self.logger.debug("✅ Parked on BNI home menu — no relogin needed next time")
                self._reveal_and_scrape_balance(ticket_number=ticket_number)
            else:
                self.logger.warning("⚠️ 'Transfer' not visible after return — session may be broken")
            return ok2
        except Exception as exc:
            self.logger.debug(f"_return_to_main_menu: {exc}")
            return False

    # -----------------------------------------------------------------------
    # PIN entry
    # -----------------------------------------------------------------------

    def _enter_pin(self, pin):
        digits_found = True
        for digit in str(pin):
            btn = self.d(text=digit)
            if btn.wait(timeout=1):
                btn.click()
                time.sleep(0.2)
            else:
                digits_found = False
                break
        if digits_found:
            self.logger.debug("PIN entered via digit buttons")
            return

        self.logger.warning("Digit buttons not found, using fallback coordinates")
        base_y = int(self.profile.height * 0.635)
        x_positions = [
            int(self.profile.width * 0.271),
            int(self.profile.width * 0.497),
            int(self.profile.width * 0.742),
        ]
        for _ in range(2):
            for x in x_positions:
                self.d.click(x, base_y)
                time.sleep(0.3)

    # -----------------------------------------------------------------------
    # ✅ v5: LOGIN WITH SOFT REFRESH & FAST PATH
    # -----------------------------------------------------------------------

    def ensure_logged_in(self, ticket_number: Optional[str] = None) -> bool:
        self.check_stop()
        if not self.ensure_session_alive():
            self.logger.warning("⚠️ Device session dead. Reconnecting...")
            self.setup_device()

        if self.d and (self.d(text="Login").exists(timeout=1) or self.d(text="Masuk").exists(timeout=1)):
            self.logger.info("🔄 Detected login screen. Triggering full relogin...")
            self.login_sequence(ticket_number=ticket_number)
            return True

        is_on_home_screen = self.d(text="Transfer").exists(timeout=1) or self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=1)
        
        if is_on_home_screen:
            try:
                self.logger.debug("🔄 Performing soft refresh (pull-down) to validate session...")
                cx = self.profile.width // 2
                start_y = int(self.profile.height * 0.25)
                end_y = int(self.profile.height * 0.75)
                self.d.swipe(cx, start_y, cx, end_y, duration=0.15)
                time.sleep(self.profile.grace(0.3))
            except Exception as exc:
                self.logger.debug(f"Soft refresh swipe skipped: {exc}")

            session_expired_texts = ["Sesi Anda telah berakhir", "Session expired", "Anda telah logout", "Login"]
            for txt in session_expired_texts:
                if self.d(textContains=txt).exists(timeout=1):
                    self.logger.info(f"🔄 Detected '{txt}'. Triggering full relogin...")
                    for ok_txt in ["OK", "Tutup", "Ya"]:
                        if self.d(text=ok_txt).exists(timeout=1):
                            self.d(text=ok_txt).click()
                            time.sleep(0.3)
                            break
                    self.login_sequence(ticket_number=ticket_number)
                    break
            return True

        self.logger.warning("⚠️ Not on home menu. Letting login_sequence handle it...")
        self.login_sequence(ticket_number=ticket_number)
        return True

    def login_sequence(self, password=None, ticket_number=None):
        self.check_stop()
        pwd = password or self.default_password

        if self.d is not None and self._own_app_in_front() and self.d(text="Transfer").exists(timeout=2):
            self.manager.update_status("✅ Fast-path: Already on home menu — skipping restart")
            return

        self.manager.update_status("Setting up device connection...")
        self.setup_device()
        self.run_adb(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], 0.1)
        self.run_adb(["shell", "input", "keyevent", "KEYCODE_MENU"], 0.1)

        try:
            self.manager.update_status("Step 1: Closing app...")
            self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            self.check_stop()

            self.manager.update_status("Step 2: Opening app...")
            self.run_adb(["shell", "am", "start", "-n", f"{self.package_name}/id.bni.maverick.MainActivity"], wait=0)
            time.sleep(self.profile.grace(2.0))
            
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Login").exists(timeout=0), "Login btn"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "pwd field"),
            ], timeout=self.profile.adapt(10, "login"), description="app launch")

            if not ok:
                x = int(self.profile.width * 0.49)
                y = int(self.profile.height * 0.85)
                self.d.click(x, y)
            self.check_stop()

            self.manager.update_status("Step 3: Clicking login button...")
            login_btn = self.d(text="Login")
            if login_btn.wait(timeout=3):
                parent = self._find_clickable_parent(login_btn)
                (parent if parent else login_btn).click()
            else:
                x = int(self.profile.width * 0.49)
                y = int(self.profile.height * 0.85)
                self.d.click(x, y)
            time.sleep(self.profile.grace(0.3))
            self.check_stop()

            self.manager.update_status("Step 4: Entering password...")
            ok, _ = self._smart_wait([
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(8, "login"), description="password field")

            if ok:
                pwd_field = self.d(className="android.widget.EditText")
                pwd_field.click()
                time.sleep(0.2)
                for char in pwd:
                    safe_char = char.replace("'", "'\\''")
                    self.run_adb(["shell", f"input text '{safe_char}'"], wait=0.08 + random.uniform(0.02, 0.06))
                self.run_adb(["shell", "input", "keyevent", "18"], wait=0.2)  # Down key with delay
                time.sleep(0.15)  # Extra delay after down key
            else:
                for char in pwd:
                    safe_char = char.replace("'", "'\\''")
                    self.run_adb(["shell", f"input text '{safe_char}'"], wait=0.08 + random.uniform(0.02, 0.06))
            time.sleep(self.profile.grace(0.3))
            self.check_stop()

            self.manager.update_status("Step 5: Submitting login...")
            final_login = self.d(text="Login")
            if final_login.wait(timeout=3):
                parent = self._find_clickable_parent(final_login)
                (parent if parent else final_login).click()
            else:
                self.run_adb(["shell", "input", "keyevent", "66"], wait=1.2)  # Enter with increased delay
                time.sleep(0.2)  # Extra delay after enter
            self.check_stop()

            self.manager.update_status("Step 6: Waiting for home screen...")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=0), "Transfer rid"),
                (lambda: self.d(textContains="gagal").exists(timeout=0), "error"),
            ], timeout=self.profile.adapt(15, "login"), description="home screen")

            if self.d(textContains="gagal").wait(timeout=1):
                raise RuntimeError("Login error detected")
            if not ok:
                self.logger.warning("⚠️ Home screen not confirmed — assuming login OK")

            self.manager.update_status(f"✅ {self.bank_name} logged in — parked on home menu")

        except Exception as e:
            self.manager.update_status(f"Login failed: {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-login-{type(e).__name__}")
            self.quit_device()
            raise

    # -----------------------------------------------------------------------
    # BANK TRANSFER 
    # -----------------------------------------------------------------------

    def bank_transfer_flow(self, accnum, amount, player_name: Optional[str] = None, ticket_number=None):
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        self.manager.update_status(f"Starting {self.bank_name} transfer: {accnum}")

        try:
            self.manager.update_status("Waiting for home screen...")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=0), "Transfer rid"),
            ], timeout=self.profile.adapt(15), description="home screen")
            if not ok:
                raise Exception("Transfer button not found")

            clicked = False
            transfer_btn = self.d(resourceId="MavIconButtonButtonTransfer")
            if transfer_btn.exists(timeout=0) and transfer_btn.info.get("enabled", False):
                transfer_btn.click(); clicked = True
            if not clicked:
                transfer_tv = self.d(text="Transfer")
                if transfer_tv.exists(timeout=0):
                    bounds = transfer_tv.info.get("bounds", {})
                    top = bounds.get("top", 0) if bounds else 0
                    if top >= self.profile.height * 0.25:
                        parent = self._find_clickable_parent(transfer_tv)
                        if parent and parent.info.get("enabled", False):
                            parent.click(); clicked = True
            if not clicked:
                x = int(self.profile.width * 0.161)
                y = int(self.profile.height * 0.592)
                self.d.click(x, y); clicked = True
            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            self.manager.update_status("Step 2: Selecting new beneficiary...")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(timeout=0), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(timeout=0), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok:
                raise Exception("Penerima Baru button not found")

            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1):
                penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False):
                penerima_btn.click()
            else:
                parent = self._find_clickable_parent(penerima_btn)
                (parent if parent else penerima_btn).click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop(); self.ensure_session_alive()

            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer ke penerima baru").exists(timeout=0), "screen"),
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput").exists(timeout=0), "acc field"),
            ], timeout=self.profile.adapt(15), description="Transfer ke penerima baru")
            if not ok:
                raise Exception("Transfer ke penerima baru screen not loaded")

            self.manager.update_status("Step 3: Entering account number...")
            acc_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput")
            if not acc_field.wait(timeout=3):
                acc_field = self.d(className="android.widget.EditText")
            if acc_field.exists(timeout=0):
                if not self._type_char_by_char(acc_field, accnum):
                    self.logger.warning("[!] Char typing failed, falling back to ADB")
                    acc_field.click(); acc_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(accnum)
            else:
                self._type_via_adb_char(accnum)
            time.sleep(self.profile.grace(0.4))
            self.check_stop(); self.ensure_session_alive()
            self.d.press("back")  # Hide keyboard
            time.sleep(0.25)  # Delay after back press

            self.manager.update_status("Waiting for Lanjut button after account number...")
            lanjut_btn = self._wait_for_button_enabled(
                button_text="Lanjut", timeout=self.profile.adapt(15),
                resource_id="NewAccountDestinationContinueButton",
                next_indicator=self.d(text="Detail transfer")
            )
            if lanjut_btn:
                lanjut_btn.click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            ok, _ = self._smart_wait([(lambda: self.d(text="Detail transfer").exists(timeout=0), "Detail transfer")], timeout=self.profile.adapt(15), description="Detail transfer")
            if not ok:
                raise Exception("Detail transfer screen not loaded")

            # ✅ NAME VERIFICATION — beneficiary name is now resolved on the
            # "Detail transfer" screen. Must pass before amount entry / PIN.
            self._verify_beneficiary_name(player_name, "BNI Transfer", flow_type="bank")

            self.manager.update_status("Step 7: Entering amount...")
            amount_field = self.d(className="android.widget.EditText")
            if amount_field.wait(timeout=5):
                if not self._type_char_by_char(amount_field, amount, clear_first=True):
                    amount_field.click(); amount_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(amount)
                self.d.press("back")  # Hide keyboard
                time.sleep(0.3)  # Delay after back press
                time.sleep(0.5)  # ✅ Give BNI time to validate amount and enable button
            else:
                self._type_via_adb_char(amount)
                time.sleep(0.5)
            self.check_stop()

            self.manager.update_status("Waiting for Lanjut button after amount...")
            lanjut_btn = self._wait_for_lanjut("Lanjut", timeout=10) # ✅ Restored working method
            if not lanjut_btn:
                raise Exception("Lanjut button not enabled after entering amount")
            lanjut_btn.click()
            time.sleep(self.profile.grace(0.4))
            self.check_stop()

            ok, _ = self._smart_wait([(lambda: self.d(text="Transfer Sekarang").exists(timeout=0), "Transfer Sekarang")], timeout=self.profile.adapt(10), description="Transfer Sekarang")
            if not ok:
                raise Exception("Transfer Sekarang button not found")
            
            self.manager.update_status("Step 10: Confirming transfer...")
            ts = self.d(text="Transfer Sekarang")
            cp = self._find_clickable_parent(ts)
            (cp if cp else ts).click()
            time.sleep(self.profile.grace(0.55))

            ok, _ = self._smart_wait([
                (lambda: self.d(text="Masukin PIN wondr").exists(timeout=0), "PIN wondr"),
                (lambda: self.d(textContains="PIN").exists(timeout=0), "PIN any"),
            ], timeout=self.profile.adapt(10, "pin"), description="PIN screen")
            
            self.manager.update_status("Entering PIN...")
            self._enter_pin(self.default_pin)

            success, message = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"Transfer {'SUCCESS' if success else 'FAILED'}: {message}")
            
            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            
            time.sleep(self.profile.grace(0.3))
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

        except UserStopException as e:
            self.manager.update_status(f"🛑 {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            try:
                self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            except Exception as exc:
                self.logger.debug(f"force-stop after cancel skipped: {exc}")
            raise

        except Exception as e:
            self.manager.update_status(f"Bank transfer failed: {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-bank-{type(e).__name__}")
            raise

    # -----------------------------------------------------------------------
    # E-WALLET TRANSFER 
    # -----------------------------------------------------------------------

    def ewallet_transfer_flow(self, accnum, amount, ewallet_type="dana",
                              player_name: Optional[str] = None, ticket_number=None):
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        ewallet_names = {"dana": "DANA", "ovo": "OVO", "gopay": "GoPay", "linkaja": "LinkAja", "shopeepay": "ShopeePay", "sakuku": "sakuku"}
        ewallet_display = ewallet_names.get(ewallet_type.lower(), ewallet_type)
        self.manager.update_status(f"Starting {self.bank_name} {ewallet_display} transfer: {accnum} / {amount}")

        try:
            self.manager.update_status("Step 1: Clicking E-Wallet shortcut...")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonE-Wallet").exists(timeout=0), "rid"),
                (lambda: self.d(text="E-Wallet").exists(timeout=0), "text"),
            ], timeout=self.profile.adapt(10), description="E-Wallet button")
            if not ok:
                raise Exception("E-Wallet shortcut not found on home screen")

            ewallet_btn = self.d(resourceId="MavIconButtonButtonE-Wallet")
            if not ewallet_btn.wait(timeout=1):
                ewallet_btn = self.d(text="E-Wallet")
            if ewallet_btn.info.get("enabled", False) and ewallet_btn.info.get("clickable", False):
                ewallet_btn.click()
            else:
                parent = self._find_clickable_parent(ewallet_btn)
                (parent if parent and parent.info.get("enabled", False) else ewallet_btn).click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop(); self.ensure_session_alive()

            self.manager.update_status("Step 2: Selecting new beneficiary...")
            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(timeout=0), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(timeout=0), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok:
                raise Exception("Penerima Baru button not found")

            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1):
                penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False):
                penerima_btn.click()
            else:
                parent = self._find_clickable_parent(penerima_btn)
                (parent if parent else penerima_btn).click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop(); self.ensure_session_alive()

            self.manager.update_status(f"Step 3: Selecting {ewallet_display}...")
            ok, _ = self._smart_wait([(lambda: self.d(text=ewallet_display).exists(timeout=0), ewallet_display)], timeout=self.profile.adapt(10), description="e-wallet provider")
            if not ok:
                self.d.swipe(360, 600, 360, 300, duration=0.5)
                time.sleep(0.3)

            wallet_elem = self.d(text=ewallet_display)
            if not wallet_elem.wait(timeout=5):
                raise Exception(f"E-wallet '{ewallet_display}' not found")
            if wallet_elem.info.get("clickable", False):
                wallet_elem.click()
            else:
                parent = self._find_clickable_parent(wallet_elem)
                (parent if parent else wallet_elem).click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop(); self.ensure_session_alive()

            self.manager.update_status("Step 4: Waiting for phone number entry screen...")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Top-up penerima baru").exists(timeout=0), "screen title"),
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldEWalletNewBeneficiaryPhoneNumberInput").exists(timeout=0), "phone rid"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(15), description="phone entry screen")
            if not ok:
                raise Exception("Top-up penerima baru screen not loaded")

            self.manager.update_status("Step 5: Entering phone number...")
            phone_field = self.d(resourceId="MaverickTextFieldBasicTextFieldEWalletNewBeneficiaryPhoneNumberInput")
            if not phone_field.wait(timeout=3):
                phone_field = self.d(className="android.widget.EditText")
            if phone_field.exists(timeout=0):
                if not self._type_char_by_char(phone_field, accnum):
                    phone_field.click(); phone_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(accnum)
            else:
                self._type_via_adb_char(accnum)
            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            self.manager.update_status("Waiting for Lanjut button to become enabled...")
            lanjut_btn = self._wait_for_lanjut(button_text="Lanjut", timeout=10, resource_id="EWalletNewBeneficiaryContinueButton") # ✅ Restored
            if not lanjut_btn:
                raise Exception("Lanjut button not enabled after entering phone number")
            lanjut_btn.click()
            time.sleep(self.profile.grace(0.4))
            self.check_stop()
            self.ensure_session_alive()

            # ✅ NAME VERIFICATION — beneficiary name should now resolve after
            # the phone number Lanjut click, before the amount screen loads.
            self._verify_beneficiary_name(player_name, f"E-wallet ({ewallet_display})", flow_type="ewallet")


            self.manager.update_status("Step 7: Entering amount...")
            amount_field = self.d(className="android.widget.EditText")
            if amount_field.wait(timeout=5):
                if not self._type_char_by_char(amount_field, amount, clear_first=True):
                    amount_field.click(); amount_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(amount)
                self.d.press("back")  # Hide keyboard
                time.sleep(0.3)  # Delay after back press
                time.sleep(0.5)  # ✅ Give BNI time to validate amount and enable button
            else:
                self._type_via_adb_char(amount)
                time.sleep(0.5)
            self.check_stop()

            self.manager.update_status("Waiting for Lanjut button after amount...")
            lanjut_btn = self._wait_for_lanjut("Lanjut", timeout=10) # ✅ Restored
            if not lanjut_btn:
                raise Exception("Lanjut button not enabled after entering amount")
            lanjut_btn.click()
            time.sleep(self.profile.grace(0.4))
            self.check_stop()

            ok, _ = self._smart_wait([(lambda: self.d(text="Top-up Sekarang").exists(timeout=0), "Top-up Sekarang")], timeout=self.profile.adapt(10), description="Top-up Sekarang")
            if not ok:
                raise Exception("Top-up Sekarang button not found")
            
            self.manager.update_status("Step 10: Confirming transfer...")
            ts = self.d(text="Top-up Sekarang")
            cp = self._find_clickable_parent(ts)
            (cp if cp else ts).click()
            time.sleep(self.profile.grace(0.55))

            ok, _ = self._smart_wait([
                (lambda: self.d(text="Masukin PIN wondr").exists(timeout=0), "PIN wondr"),
                (lambda: self.d(textContains="PIN").exists(timeout=0), "PIN any"),
            ], timeout=self.profile.adapt(10, "pin"), description="PIN screen")
            
            self.manager.update_status("Entering PIN...")
            self._enter_pin(self.default_pin)

            success, message = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"Transfer {'SUCCESS' if success else 'FAILED'}: {message}")
            
            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            
            time.sleep(self.profile.grace(0.3))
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

        except UserStopException as e:
            self.manager.update_status(f"🛑 {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            try:
                self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            except Exception as exc:
                self.logger.debug(f"force-stop after cancel skipped: {exc}")
            raise

        except Exception as e:
            self.manager.update_status(f"E-wallet transfer failed: {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-ewallet-{type(e).__name__}")
            raise

    # -----------------------------------------------------------------------
    # INTERBANK TRANSFER 
    # -----------------------------------------------------------------------

    def interbank_transfer_flow(self, accnum, amount, bank_name,
                                player_name: Optional[str] = None, ticket_number=None):
        self.ensure_logged_in(ticket_number=ticket_number)
        self.check_stop()

        self.manager.update_status(f"Starting {self.bank_name} interbank transfer: {accnum} / {amount} to {bank_name}")

        try:
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(timeout=0), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=0), "Transfer rid"),
            ], timeout=self.profile.adapt(15), description="home Transfer")
            if not ok:
                raise Exception("Transfer button not found")

            transfer_btn = self.d(resourceId="MavIconButtonButtonTransfer")
            if transfer_btn.exists(timeout=0) and transfer_btn.info.get("enabled", False):
                transfer_btn.click()
            else:
                transfer_tv = self.d(text="Transfer")
                bounds = transfer_tv.info.get("bounds", {}) if transfer_tv.exists(timeout=0) else {}
                top = bounds.get("top", 0) if bounds else 0
                if transfer_tv.exists(timeout=0) and top >= self.profile.height * 0.25:
                    parent = self._find_clickable_parent(transfer_tv)
                    (parent if parent and parent.info.get("enabled", False) else transfer_tv).click()
                else:
                    x = int(self.profile.width * 0.161)
                    y = int(self.profile.height * 0.592)
                    self.d.click(x, y)
            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(timeout=0), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(timeout=0), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok:
                raise Exception("Penerima Baru not found")
            
            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1):
                penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False):
                penerima_btn.click()
            else:
                parent = self._find_clickable_parent(penerima_btn)
                if parent:
                    parent.click()
                else:
                    x = int(self.profile.width * 0.161)
                    y = int(self.profile.height * 0.5375)
                    self.d.click(x, y)
            time.sleep(self.profile.grace(0.55))
            self.check_stop(); self.ensure_session_alive()

            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer ke penerima baru").exists(timeout=0), "screen"),
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationIBankNameDropdown").exists(timeout=0), "bank dropdown"),
            ], timeout=self.profile.adapt(15), description="Transfer ke penerima baru")
            if not ok:
                raise Exception("Transfer ke penerima baru screen not loaded")

            self.manager.update_status("Step: Opening bank list...")
            bank_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationIBankNameDropdown")
            if bank_field.exists(timeout=0) and bank_field.info.get("enabled", True):
                bank_field.click()
            else:
                container = self.d(resourceId="NewAccountDestinationIBankNameDropdown")
                if container.exists(timeout=0) and container.info.get("clickable", False):
                    container.click()
                else:
                    bounds = (container.info.get("bounds") if container.exists(timeout=0) else bank_field.info.get("bounds"))
                    if bounds:
                        self.d.click((bounds["left"]+bounds["right"])//2, (bounds["top"]+bounds["bottom"])//2)
                    else:
                        raise Exception("Bank name field not found")
            time.sleep(self.profile.grace(0.55))

            ok, _ = self._smart_wait([(lambda: self.d(text="Pilih bank").exists(timeout=0), "Pilih bank")], timeout=self.profile.adapt(10), description="bank selection screen")
            if not ok:
                raise Exception("Bank selection screen not loaded")

            self.manager.update_status(f"Selecting bank: {bank_name}")
            search_field = self.d(resourceId="searchBarComponent")
            if not search_field.wait(timeout=8):
                raise Exception("Search field not found")
            search_field.click(); search_field.clear_text()
            search_field.set_text(bank_name)
            time.sleep(self.profile.grace(0.55))

            # ✅ OPTIMIZED: Tab and Enter with proper delays
            self.d.shell("input keyevent 61")  # Tab
            time.sleep(0.3)  # Delay after first tab
            time.sleep(self.profile.grace(0.55))
            
            self.d.shell("input keyevent 61")  # Tab
            time.sleep(0.3)  # Delay after second tab
            time.sleep(self.profile.grace(0.55))
            
            self.d.shell("input keyevent 61")  # Tab
            time.sleep(0.3)  # Delay after third tab
            time.sleep(self.profile.grace(0.55))
            
            self.d.shell("input keyevent 66")  # Enter
            time.sleep(0.3)  # Delay after enter

            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            ok, _ = self._smart_wait([
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput").exists(timeout=0), "acc rid"),
                (lambda: self.d(className="android.widget.EditText").exists(timeout=0), "EditText"),
            ], timeout=self.profile.adapt(10), description="account number field")
            if not ok:
                raise Exception("Account number field not found")
            time.sleep(0.5)
            
            self.manager.update_status("Step: Entering account number...")
            acc_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput")
            if not acc_field.wait(timeout=1):
                acc_field = self.d(className="android.widget.EditText")
            if acc_field.exists(timeout=0):
                if not self._type_char_by_char(acc_field, accnum):
                    acc_field.click(); acc_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(accnum)
                time.sleep(self.profile.grace(0.55))
            else:
                self._type_via_adb_char(accnum)
            time.sleep(self.profile.grace(0.2))
            self.check_stop(); self.ensure_session_alive()
            
            time.sleep(0.25)  # Delay after back press
            

            self.manager.update_status("Waiting for Lanjut button...")
            lanjut_btn = self._wait_for_button_enabled(
                button_text="Lanjut", timeout=self.profile.adapt(15),
                resource_id="NewAccountDestinationContinueButton",
                next_indicator=self.d(text="Detail transfer")
            )
            if lanjut_btn:
                lanjut_btn.click()
            time.sleep(self.profile.grace(0.55))
            self.check_stop()

            ok, _ = self._smart_wait([(lambda: self.d(text="Detail transfer").exists(timeout=0), "Detail transfer")], timeout=self.profile.adapt(15), description="Detail transfer")
            if not ok:
                raise Exception("Detail transfer screen not loaded")

            # ✅ NAME VERIFICATION — beneficiary name is now resolved on the
            # "Detail transfer" screen. Must pass before amount entry / PIN.
            self._verify_beneficiary_name(player_name, f"Interbank ({bank_name})", flow_type="interbank")

            self.manager.update_status("Step: Entering amount...")
            amount_field = self.d(className="android.widget.EditText")
            if amount_field.wait(timeout=5):
                if not self._type_char_by_char(amount_field, amount, clear_first=True):
                    amount_field.click(); amount_field.clear_text()
                    time.sleep(0.1)
                    self._type_via_adb_char(amount)
                self.d.press("back")  # Hide keyboard
                time.sleep(0.3)  # Delay after back press
                time.sleep(0.5)  # ✅ Give BNI time to validate amount and enable button
            else:
                self._type_via_adb_char(amount)
                time.sleep(0.5)
            self.check_stop()

            self.manager.update_status("Waiting for Lanjut button after amount...")
            lanjut_btn = self._wait_for_lanjut("Lanjut", timeout=10) # ✅ Restored
            if not lanjut_btn:
                raise Exception("Lanjut button not enabled after amount")
            lanjut_btn.click()
            time.sleep(self.profile.grace(0.4))
            self.check_stop()

            ok, _ = self._smart_wait([(lambda: self.d(text="Transfer Sekarang").exists(timeout=0), "Transfer Sekarang")], timeout=self.profile.adapt(10), description="Transfer Sekarang")
            if not ok:
                raise Exception("Transfer Sekarang button not found")
            
            self.manager.update_status("Step: Confirming transfer...")
            ts = self.d(text="Transfer Sekarang")
            cp = self._find_clickable_parent(ts)
            (cp if cp else ts).click()
            time.sleep(self.profile.grace(0.55))

            ok, _ = self._smart_wait([
                (lambda: self.d(text="Masukin PIN wondr").exists(timeout=0), "PIN wondr"),
                (lambda: self.d(textContains="PIN").exists(timeout=0), "PIN any"),
            ], timeout=self.profile.adapt(10, "pin"), description="PIN screen")
            
            self._enter_pin(self.default_pin)

            success, message = self.check_transfer_success(timeout=25)
            self.manager.update_status(f"Transfer {'SUCCESS' if success else 'FAILED'}: {message}")
            
            self.operation_count += 1
            if self.operation_count % 3 == 0:
                self.cleanup_resources()
            
            time.sleep(self.profile.grace(0.3))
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

        except UserStopException as e:
            self.manager.update_status(f"🛑 {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason="user-cancelled-name-mismatch")
            try:
                self.run_adb(["shell", "am", "force-stop", self.package_name], wait=1.0)
            except Exception as exc:
                self.logger.debug(f"force-stop after cancel skipped: {exc}")
            raise

        except Exception as e:
            self.manager.update_status(f"Bank transfer failed: {e}")
            time.sleep(self.profile.grace(1))
            self.take_screenshot(ticket_number, reason=f"ERR-interbank-{type(e).__name__}")
            raise

    def reset_operation_counter(self):
        self.operation_count = 0

    def get_operation_count(self):
        return self.operation_count