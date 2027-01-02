# checker.py
# Handles ADB interactions, beneficiary name extraction, and screenshot capturing for WD Bot.
# ✅ UPDATED: Supports BOTH BCA and BNI (Bank, Interbank, E-Wallet) via Smart Routing!
# ✅ BNI Engine: Persistent Manager, Smart Wait (DeviceProfile), Char-by-Char input.
# ✅ BCA Engine: SOLID "Continue" flow (Keyboard dismiss + Direct Resource ID click + Chained ADB keyevents).
# ✅ CHECKER MODE: Truncated flow. Stops after "Continue" + Screenshot. No amount/PIN entry.
# ✅ SMART NAME EXTRACTION: Multi-ID fallback + Device-Agnostic Regex scanning for cross-phone compatibility.
# ✅ BILINGUAL SUPPORT: Fully supports both English and Indonesian (Bahasa) UI layouts for BCA.
# ✅ ERROR HANDLING FIX: Separated "System/UI Errors" (SS ERROR/Retry) from "Invalid Accounts" (INVALID).
#   - App glitches (Terjadi kesalahan, Gagal memuat) now trigger SS ERROR retries instead of falsely marking as INVALID.
#   - Page freezes (Name = UNKNOWN) now trigger SS ERROR retries instead of falsely marking as INVALID.

import os
import re
import sys
import time
import subprocess
import io
import threading
import xml.etree.ElementTree as ET
from typing import Optional

import uiautomator2 as u2
from PIL import Image

# ═══════════════ EXE-SAFE PATH HELPER ═══════════════
def _get_base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    
    current_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(current_dir).lower() == 'banks':
        return os.path.dirname(current_dir)
    return current_dir

# ═══════════════ GLOBAL CONFIGURATION ═══════════════
SCREENSHOT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
os.makedirs(SCREENSHOT_DIR, exist_ok=True)

_screenshot_lock = threading.Lock()
_screenshot_counters = {}

def _get_next_sequence(website_name: str) -> int:
    clean_site = re.sub(r"[-\s]+", "_", re.sub(r"[^\w\s-]", "", website_name.strip()))
    with _screenshot_lock:
        if clean_site not in _screenshot_counters:
            _screenshot_counters[clean_site] = 1
        seq = _screenshot_counters[clean_site]
        _screenshot_counters[clean_site] += 1
        return seq

# ═══════════════ FAST SCREENSHOT HELPER ═══════════════
def fast_screenshot(adb_path: str, device_id: Optional[str], filepath: str, retries: int = 3) -> Optional[str]:
    """Pull PNG bytes via ADB exec-out; no temp file on device. ~50% faster."""
    to_jpg = filepath.lower().endswith(".jpg")
    for attempt in range(retries):
        try:
            cmd = [adb_path]
            if device_id:
                cmd += ["-s", device_id]
            cmd += ["exec-out", "screencap", "-p"]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            data = res.stdout
            if res.returncode != 0 or not data or len(data) < 1_000:
                raise RuntimeError(f"Bad screencap ({len(data)} bytes)")
            
            img = Image.open(io.BytesIO(data))
            if to_jpg:
                img = img.convert("RGB")
                img.save(filepath, "JPEG", quality=85, optimize=True)
            else:
                img.save(filepath, "PNG", optimize=True)
            return filepath
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.6)
    return None

# ═══════════════ SHARED WAIT HELPERS ═══════════════
def wait_for_any(device, selectors: list, timeout: float = 12):
    """Poll until ANY selector exists. Returns (index, element) or (None, None)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for i, sel in enumerate(selectors):
            elem = device(**sel)
            if elem.exists(timeout=0):
                return i, elem
        time.sleep(0.25)
    return None, None


class BCAADBLogin:
    """Handles BCA app login via uiautomator2, with fast-path app-state checks."""
    PKG = "com.bca.mybca.omni.android"
    ACTIVITY = ".presentation.splashscreenrevamp.SplashScreenActivity"

    def __init__(self, manager, device_id: Optional[str] = None, password: str = "Bb789789"):
        self.manager = manager
        self.device_id = device_id
        self.password = password
        self.username = None
        self.is_logged_in = False
        self.login_strategy = "one_time"
        self.transaction_count = 0
        self.login_count = 0
        self.d = manager.device
        self.TIMEOUT = 30

        try:
            info = self.d.info
            self.W = info["displayWidth"]
            self.H = info["displayHeight"]
        except Exception:
            self.W, self.H = 1080, 1920

    def set_login_strategy(self, s): self.login_strategy = s
    def set_credentials(self, user, pwd=None):
        self.username = user
        if pwd: self.password = pwd

    def should_login(self):
        if self.login_strategy == "one_time": return not self.is_logged_in
        if self.login_strategy == "every_20_transactions": return not self.is_logged_in or self.transaction_count % 20 == 0
        return True

    def check_stop(self):
        if not self.manager.is_running: raise Exception("Stopped by user")

    def _app_in_foreground(self):
        try: return self.PKG in self.d.app_current().get("package", "")
        except Exception: return False

    def _on_transfer_menu(self): 
        return self.d(text="Transfer").exists(timeout=1)

    def _click_final_login(self):
        try:
            sel = self.d(className="android.widget.TextView", text="Login")
            count = sel.count
            target = sel[1] if count >= 2 else (sel[0] if count == 1 else None)
            if target:
                parent = target.parent()
                if parent and parent.info.get("clickable", False): parent.click()
                else: target.click()
                return True
        except Exception: pass
        try:
            container = self.d(clickable=True).child(text="Login")
            if container.exists(timeout=3): container.click(); return True
        except Exception: pass
        try:
            self.d.click(int(self.W * 0.44), int(self.H * 0.334)); return True
        except Exception: return False

    def _wake_and_unlock(self):
        self.d.press("wakeup"); time.sleep(0.3)
        self.d.swipe(500, 1500, 500, 500); time.sleep(0.2)

    def ensure_session_alive(self):
        if not self.is_logged_in: self.login_sequence(); return
        if not self._app_in_foreground():
            self.manager.log_message("BCA: App not in foreground — reopening")
            self.is_logged_in = False; self.login_sequence(); return
        if not self._on_transfer_menu():
            self.manager.log_message("BCA: Not on Transfer menu — restarting session")
            self.is_logged_in = False; self.logout(); self.login_sequence()

    def login_sequence(self, password: Optional[str] = None):
        if not self.manager.is_running:
            raise Exception("Stopped by user")
        if self.is_logged_in:
            return True

        pwd = password or self.password
        self._wake_and_unlock()

        if self._app_in_foreground() and self._on_transfer_menu():
            self.manager.log_message("BCA: already on Transfer menu ✅")
            self.is_logged_in = True
            return True

        self.manager.log_message("BCA: force-stop & reopen…")
        self.d.app_stop(self.PKG)
        self.d.app_start(self.PKG, self.ACTIVITY)
        
        if not self.d(text="Login").wait(timeout=self.TIMEOUT):
            raise Exception("Login button not found after app start")
        self.check_stop()

        self.manager.log_message("BCA: Login button found, tapping")
        self.d(text="Login").click()
        if not self.d(className="android.widget.EditText").wait(timeout=self.TIMEOUT):
            raise Exception("Password field not found")
        self.check_stop()

        pwd_field = self.d(className="android.widget.EditText")
        self.manager.log_message("BCA: password field found, typing")
        pwd_field.click()
        pwd_field.set_text(pwd)
        time.sleep(0.8)
        self.check_stop()

        if not self._click_final_login():
            raise Exception("Final login button not found")

        if not self.d(text="Transfer").wait(timeout=self.TIMEOUT * 2.5):
            raise Exception("Transfer menu not reached — login failed")

        self.manager.log_message("BCA: Transfer menu found")
        self.d(text="Transfer").click()
        self.is_logged_in = True
        self.login_count += 1
        self.manager.log_message(f"BCA login #{self.login_count} ✅")
        return True

    def increment_transaction(self):
        self.transaction_count += 1

    def logout(self):
        self.d.app_stop(self.PKG)
        self.is_logged_in = False


class ADBBankManager:
    TIMEOUT = 4
    def __init__(self, log_callback=None, login_strategy: str = "one_time", device_id: Optional[str] = None, bca_password: str = "Bb789789"):
        self.is_running = True
        self.adb_path = "adb.exe" if os.name == 'nt' else "adb"
        self.device_id = device_id
        self.log_callback = log_callback
        self.device_prefix = f"[{device_id}]" if device_id else ""
        self.device = u2.connect(device_id) if device_id else u2.connect()
        self.login_manager = BCAADBLogin(self, device_id=device_id, password=bca_password)
        self.login_manager.set_login_strategy(login_strategy)
        try:
            info = self.device.info
            self.W = info["displayWidth"]; self.H = info["displayHeight"]
        except Exception: self.W, self.H = 1080, 1920

    def log_message(self, msg: str):
        if self.log_callback: self.log_callback(f"📱 Checker{self.device_prefix}: {msg}")
        else: print(f"📱 Checker{self.device_prefix}: {msg}")

    def run_adb(self, args: list, wait: float = 0.4, retries: int = 2):
        for attempt in range(retries):
            try:
                cmd = [self.adb_path] + (["-s", self.device_id] if self.device_id else []) + args
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=6, encoding="utf-8", errors="ignore")
                time.sleep(wait)
                if res.returncode == 0: return res
            except subprocess.TimeoutExpired: self.log_message(f"⚠️ ADB timeout (attempt {attempt+1})")
            except Exception as e: self.log_message(f"⚠️ ADB error: {e}")
            time.sleep(0.5)
        return None

    def check_device_connected(self) -> bool:
        r = self.run_adb(["get-state"], 0, retries=1)
        return bool(r and r.returncode == 0 and "device" in r.stdout.lower())

    def ensure_device_connected(self, retries: int = 3) -> bool:
        for i in range(retries):
            if self.check_device_connected(): return True
            self.log_message(f"⚠️ Device offline, retry {i+1}/{retries}…"); time.sleep(1.5)
        return False

    def _screenshot_dir_for(self, website_name: str) -> str:
        clean = re.sub(r"[-\s]+", "_", re.sub(r"[^\w\s-]", "", website_name.strip()))
        d = os.path.join(SCREENSHOT_DIR, clean); os.makedirs(d, exist_ok=True); return d

    def take_screenshot(self, filename: str, website_name: Optional[str] = None, retries: int = 3) -> Optional[str]:
        if not website_name or not website_name.strip(): website_name = "unknown"
        save_dir = self._screenshot_dir_for(website_name)
        seq = _get_next_sequence(website_name)
        name, ext = os.path.splitext(filename)
        filename = f"{seq:03d}_{name}{ext}"
        path = os.path.join(save_dir, filename)
        if not self.ensure_device_connected(): return None
        result = fast_screenshot(self.adb_path, self.device_id, path, retries)
        if result: self.log_message(f"📸 Saved: {filename}")
        else: self.log_message(f"❌ Screenshot FAILED for {filename}.")
        return result
    
    _EWALLET = {"gopay", "dana", "ovo", "linkaja", "shopeepay", "sakuku"}
    _INTERBANK = {
         "danamon": "danamon", "bca": "bca", "bni": "bni", "bri": "bri",
            "mandiri": "mandiri", "cimb": "cimb", "permata": "permata",
            "maybank": "maybank", "panin": "panin",
            "ocbc": "ocbc", "bsi": "bsi", "seabank": "seabank", "sumut": "sumut", "btn": "btn",
            "btpn": "btpn", "jago": "jago", "allo": "allo",
            "spb": "superbank", "superbank": "spb",
            "line": "keb hana",
            "bcadigi": "digital",
            "bnc": "NEO",
            "nobu": "nobu",
            "jenius": "SMBC",
            "uob": "uob",
            "kaltimtara": "kaltimtara"
    }

    def determine_bank_type(self, bank_name: str, force_interbank: bool = False):
        if not bank_name: return None, None
        bl = bank_name.lower().strip()
        if force_interbank:
            if bl in self._INTERBANK: return "interbank", self._INTERBANK[bl]
            for word in bl.split():
                if word in self._INTERBANK: return "interbank", self._INTERBANK[word]
            return "interbank", bank_name
        if bl in self._EWALLET: return "ewallet", bl
        if bl in ("bca", "bank central asia"): return "bca", "bca"
        if bl in self._INTERBANK: return "interbank", self._INTERBANK[bl]
        for word in bl.split():
            if word in self._INTERBANK: return "interbank", self._INTERBANK[word]
        return "interbank", bank_name

    def execute_bank_transfer(self, username: str, bank_name: str, account_number: str, amount: str = "100000", website_name: Optional[str] = None, bca_password: str = "Bb789789", force_interbank: bool = False) -> dict:
        try:
            self.login_manager.set_credentials(username, bca_password)
            if not self.ensure_device_connected(): return {"success": False, "error": "Device offline"}
            bank_type, specific = self.determine_bank_type(bank_name, force_interbank=force_interbank)
            if bank_type is None: return {"success": False, "error": "Unknown bank type"}
            self.log_message(f"Starting BCA {bank_type}/{specific} check for {username}")
            flow = {"ewallet": self.ewallet_transfer_flow, "bca": self.bank_transfer_flow, "interbank": self.interbank_transfer_flow}.get(bank_type)
            if not flow: return {"success": False, "error": "No flow defined"}
            result = flow(account_number, amount, username, website_name, specific if bank_type == "ewallet" else specific)
            if result["success"]: self.login_manager.increment_transaction()
            return result
        except Exception as e:
            self.log_message(f"❌ BCA Transfer check error: {e}")
            return {"success": False, "error": str(e)}

    def _back(self, n: int = 3, delay: float = 0.08):
        for _ in range(n): self.device.press("back"); time.sleep(delay)

    def ensure_transfer_menu(self):
        d = self.device; lm = self.login_manager
        needed = ["BCA Account", "Virtual Account", "Other Banks", "Rekening BCA", "Bank Lain"]
        def visible(): return sum(1 for t in needed if d(text=t).exists(timeout=0.4)) >= 2
        if visible(): return True
        self.log_message("⚠️ BCA Transfer menu missing — relogin…")
        lm.is_logged_in = False; lm.logout()
        if not lm.login_sequence(): return False
        time.sleep(0.8)
        if visible(): return True
        lm.logout()
        if not lm.login_sequence(): return False
        time.sleep(1); return visible()

    def get_current_xml(self) -> Optional[str]:
        try: return self.device.dump_hierarchy()
        except Exception as e: self.log_message(f"⚠️ XML dump failed: {e}"); return None

    # ═══════════════ ERROR DETECTION (SPLIT FOR ACCURACY) ═══════════════
    
    # Phrases are matched against ALL on-screen text (text + content-desc) taken from ONE hierarchy dump.
    # The old code used  self.device(textContains=kw, caseSensitive=False)  -> `caseSensitive` is NOT a valid
    # uiautomator2 selector argument (raises ReferenceError), the surrounding try/except swallowed it, so BOTH
    # detectors silently returned False on every screen.
    _INVALID_STRONG = (
        "tidak ditemukan", "not found", "account not found", "beneficiary not found",
        "tidak terdaftar", "rekening tidak valid", "invalid account", "nomor rekening salah",
    )
    _INVALID_WEAK = ("mohon periksa kembali", "data tidak sesuai")   # also appear inside generic error texts
    _SYSTEM_ERROR_PHRASES = (
        "terjadi kesalahan", "gagal memuat", "gagal melakukan", "silakan coba lagi", "silahkan coba lagi",
        "mohon coba lagi", "coba lagi nanti", "system error", "network error", "something went wrong",
        "try again", "tidak dapat diproses", "tidak ada koneksi", "koneksi internet", "no internet",
        "sesi berakhir", "session expired", "timeout", "timed out",
    )
    # A node whose WHOLE text is one of these is an error title (bare words are too common inside normal text).
    _SYSTEM_ERROR_EXACT = {"error", "gagal", "failed", "transaksi gagal", "transaction failed"}

    def _screen_texts(self) -> list:
        xml = self.get_current_xml()
        if not xml: return []
        try: root = ET.fromstring(xml)
        except ET.ParseError: return []
        out = []
        for node in root.iter('node'):
            for attr in ('text', 'content-desc'):
                v = (node.get(attr) or '').strip().lower()
                if v: out.append(v)
        return out

    def _check_for_invalid_account(self) -> bool:
        """Bank explicitly rejected the account number (e.g., Not Found)."""
        texts = self._screen_texts()
        if not texts: return False
        blob = " | ".join(texts)
        if any(k in blob for k in self._INVALID_STRONG): return True
        if any(k in blob for k in self._INVALID_WEAK):
            # weak phrases only count when nothing on screen says it is a system/network problem
            return not (any(k in blob for k in self._SYSTEM_ERROR_PHRASES) or any(x in self._SYSTEM_ERROR_EXACT for x in texts))
        return False

    def _check_for_system_error(self) -> bool:
        """Generic app/network error (needs retry -> SS ERROR)."""
        texts = self._screen_texts()
        if not texts: return False
        blob = " | ".join(texts)
        # A genuine 'account not found' popup may also contain 'gagal' - that is INVALID, not a system error.
        if any(k in blob for k in self._INVALID_STRONG): return False
        return any(k in blob for k in self._SYSTEM_ERROR_PHRASES) or any(x in self._SYSTEM_ERROR_EXACT for x in texts)

    def _extract_name_by_regex(self, transfer_type: str = "bca") -> Optional[str]:
        try:
            d = self.device
            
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
                ]
            }

            target_ids = res_ids_to_check.get(transfer_type, [])
            for res_id in target_ids:
                elem = d(resourceId=res_id)
                if elem.exists(timeout=0.5):
                    name = elem.get_text().strip()
                    if name and 3 <= len(name) <= 50:
                        if name.upper().startswith("DNID "): name = name[5:]
                        return name

            xml_content = self.get_current_xml()
            if not xml_content: return None
            try: root = ET.fromstring(xml_content)
            except ET.ParseError: return None
            
            try: screen_height = d.info.get('displayHeight', 2408)
            except Exception: screen_height = 2408
            
            min_y = int(screen_height * 0.08)
            max_y = int(screen_height * 0.45) 
            
            excluded = {
                "TRANSFER TO BCA ACCOUNT", "TRANSFER TO OTHER BANKS", "VIRTUAL ACCOUNT", 
                "SOURCE OF FUND", "AMOUNT", "REMARKS", "CONTINUE", "IDR", "TAHAPAN", 
                "SAVE TO BENEFICIARY LIST", "BACK", "TRANSFER CURRENCY", "TRANSACTION TYPE", 
                "IMMEDIATE", "SCHEDULED", "RECURRING", "TOTAL PAYMENT", "PAY AMOUNT", 
                "TRANSFER METHOD", "NOTE(S)", "CURRENCY", "SELECT ACCOUNT NUMBER", 
                "BCA IS NOT RESPONSIBLE FOR ALL THE CONSEQUENCES ARISING FROM ANY INCORRECT DATA PROVIDED.", 
                "SEABANK", "BCA", "BNI", "BRI", "MANDIRI", "CIMB", "DANA", "OVO", "GOPAY", 
                "LINKAJA", "SHOPEEPAY", "SAKUKU", "BSI", "PERMATA", "PANIN", "OCBC", 
                "MAYBANK", "DANAMON", "JAGO", "BTN", "BTPN", "ALLO", "SAQU", "SMBC", "HANA", "SUMUT",
                "NAMA PENERIMA", "BENEFICIARY NAME", "REKENING TUJUAN",
                "TRANSFER KE REKENING BCA", "TRANSFER KE BANK LAIN", "KEMBALI",
                "SIMPAN KE DAFTAR TRANSFER", "DARI REKENING", "MATA UANG TUJUAN", 
                "NOMINAL", "BERITA", "JENIS TRANSAKSI", "SEKARANG", "ATUR TANGGAL", 
                "BERKALA", "LANJUT", "CATATAN", "LAYANAN TRANSFER", "TOTAL BAYAR", 
                "NOMINAL BAYAR", "MATA UANG", "PILIH NOMOR REKENING", "JENIS TRANSFER",
                "BCA TIDAK BERTANGGUNG JAWAB ATAS SEGALA AKIBAT DARI KETIDAKBENARAN PENGISIAN DATA INI."
            }
            
            candidates = []
            for node in root.iter('node'):
                text = node.get('text', '').strip()
                class_name = node.get('class', '')
                bounds = node.get('bounds', '')
                
                if class_name != 'android.widget.TextView' or not text: continue
                if text.upper() in excluded: continue
                
                if not re.search(r'[A-Za-z]', text): continue
                if text.isdigit(): continue
                if not (3 <= len(text) <= 50): continue
                
                if bounds:
                    m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', bounds)
                    if m:
                        top = int(m.group(2))
                        if min_y <= top <= max_y:
                            clean_text = text
                            if clean_text.upper().startswith("DNID "): clean_text = clean_text[5:]
                            is_title_case = clean_text.istitle() or clean_text.isupper()
                            candidates.append((top, is_title_case, clean_text.strip()))
            
            if candidates:
                candidates.sort(key=lambda x: (not x[1], x[0]))
                return candidates[0][2]
                
            return None
        except Exception as e: 
            self.log_message(f"⚠️ BCA Name extraction error: {e}")
            return None

    # ═══════════════════════════════════════════════════════════
    # ✅ BCA CHECKER FLOWS
    # ═══════════════════════════════════════════════════════════

    def bank_transfer_flow(self, accnum, amount, username, website_name, _extra=None):
        d = self.device; T = self.TIMEOUT; filename = f"{username}_error.jpg"
        try:
            if not self.ensure_transfer_menu(): raise Exception("Cannot reach transfer menu")
            
            idx, btn = wait_for_any(d, [{"text": "BCA Account"}, {"text": "Rekening BCA"}], timeout=T)
            if idx is None: raise Exception("BCA Account btn not found")
            btn.click(); time.sleep(1.5)
            
            idx, _ = wait_for_any(d, [{"text": "Transfer to new beneficiary"}, {"text": "Transfer ke Rekening Baru"}], timeout=T)
            if idx is None: raise Exception("New beneficiary option not found")
            (d(text="Transfer to new beneficiary") if idx == 0 else d(text="Transfer ke Rekening Baru")).click()
            time.sleep(1.0)
            
            idx, f = wait_for_any(d, [
                {"resourceId": "com.bca.mybca.omni.android:id/2131366508"}, 
                {"className": "android.widget.EditText"}
            ], timeout=T)
            if idx is None: raise Exception("Account field not found")
            f.click(); f.clear_text(); f.set_text(str(accnum))
            time.sleep(0.5)
            
            self.device.press("back") 
            time.sleep(0.2)
            
            cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131362821")
            if not cont_btn.exists: cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131362819")
            if not cont_btn.exists: cont_btn = d(text="Continue")
            if not cont_btn.exists: cont_btn = d(text="Lanjut")
            
            if cont_btn.exists:
                cont_btn.click()
            else:
                raise Exception("Continue/Lanjut btn not found")
            
            time.sleep(4.5)  # ✅ Increased delay to let bank app finish loading the name
            
            # ✅ NEW LOGIC: Check for System Error FIRST (Triggers SS ERROR / Retry)
            if self._check_for_system_error():
                saved_path = self.take_screenshot(f"{username}_SYS_ERROR.jpg", website_name)
                self._back(3)
                return {"success": False, "error": "System/UI Error encountered", "file": saved_path}

            # ✅ NEW LOGIC: Check for genuine Invalid Account (Triggers INVALID)
            if self._check_for_invalid_account():
                saved_path = self.take_screenshot(f"{username}_INVALID.jpg", website_name)
                self._back(3)
                return {"success": True, "name": "INVALID", "file": saved_path, "status": "INVALID"}
                
            name = self._extract_name_by_regex("bca") or "UNKNOWN"
            
            # ✅ NEW LOGIC: If page froze and name is UNKNOWN, trigger SS ERROR / Retry
            if name == "UNKNOWN":
                saved_path = self.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                self._back(3)
                return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}
                
            clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            saved_path = self.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            self._back(3)
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}
            
        except Exception as e:
            saved_path = self.take_screenshot(filename, website_name)
            self.log_message(f"BCA flow error: {e}")
            self._back(3)
            return {"success": False, "error": str(e), "file": saved_path}

    def ewallet_transfer_flow(self, accnum, amount, username, website_name, ewallet_type):
        d = self.device; T = self.TIMEOUT; filename = f"{username}_error.jpg"
        _PREFIX = {"dana": "3901", "ovo": "39358", "gopay": "70001", "linkaja": "09110", "shopeepay": "122", "sakuku": "88000"}
        full_acc = _PREFIX.get(ewallet_type, "") + str(accnum)
        try:
            if not self.ensure_transfer_menu(): raise Exception("Cannot reach transfer menu")
            
            idx, btn = wait_for_any(d, [{"text": "Virtual Account"}], timeout=T)
            if idx is None: raise Exception("Virtual Account btn not found")
            btn.click(); time.sleep(1.5)
            
            idx, _ = wait_for_any(d, [{"text": "Transfer to new beneficiary"}, {"text": "Transfer ke Rekening Baru"}], timeout=T)
            if idx is None: raise Exception("New beneficiary option not found")
            (d(text="Transfer to new beneficiary") if idx == 0 else d(text="Transfer ke Rekening Baru")).click()
            time.sleep(1.0)
            
            f = d(className="android.widget.EditText")
            if not f.wait(timeout=T): raise Exception("Account field not found")
            f.click(); f.clear_text(); f.set_text(full_acc)
            time.sleep(0.5)
            
            self.device.press("back")
            time.sleep(0.2)
            
            cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131362821")
            if not cont_btn.exists: cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131367709")
            if not cont_btn.exists: cont_btn = d(text="Continue")
            if not cont_btn.exists: cont_btn = d(text="Lanjut")
            
            if cont_btn.exists:
                cont_btn.click()
            else:
                raise Exception("Continue/Lanjut btn not found")
            
            time.sleep(4.5)  # ✅ Increased delay to let bank app finish loading the name
            
            if self._check_for_system_error():
                saved_path = self.take_screenshot(f"{username}_SYS_ERROR.jpg", website_name)
                self._back(3)
                return {"success": False, "error": "System/UI Error encountered", "file": saved_path}

            if self._check_for_invalid_account():
                saved_path = self.take_screenshot(f"{username}_INVALID.jpg", website_name)
                self._back(3)
                return {"success": True, "name": "INVALID", "file": saved_path, "status": "INVALID"}
                
            name = self._extract_name_by_regex("ewallet") or "UNKNOWN"
            
            if name == "UNKNOWN":
                saved_path = self.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                self._back(3)
                return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}
                
            clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            saved_path = self.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            self._back(3)
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}
            
        except Exception as e:
            saved_path = self.take_screenshot(filename, website_name)
            self.log_message(f"E-Wallet flow error: {e}")
            self._back(3)
            return {"success": False, "error": str(e), "file": saved_path}

    def interbank_transfer_flow(self, accnum, amount, username, website_name, bank_name):
        d = self.device; T = self.TIMEOUT; filename = f"{username}_error.jpg"
        _EXTRA_TAB_BANKS = {"dmn", "danamon", "ocbc", "ocbc nisp", "permata", "sumut", "dana"}
        try:
            if not self.ensure_transfer_menu(): raise Exception("Cannot reach transfer menu")
            
            idx, btn = wait_for_any(d, [{"text": "Other Banks"}, {"text": "Bank Lain"}], timeout=T)
            if idx is None: raise Exception("Other Banks btn not found")
            btn.click(); time.sleep(1.5)
            
            idx, _ = wait_for_any(d, [{"text": "Transfer to new beneficiary"}, {"text": "Transfer ke Rekening Baru"}], timeout=T)
            if idx is None: raise Exception("New beneficiary option not found")
            (d(text="Transfer to new beneficiary") if idx == 0 else d(text="Transfer ke Rekening Baru")).click()
            time.sleep(1.0)
            
            idx2, search_field = wait_for_any(d, [{"text": "Search Bank"}, {"text": "Cari Bank"}, {"className": "android.widget.EditText"}], timeout=T)
            if search_field is None: raise Exception("Search Bank field not found")
            search_field.click(); search_field.clear_text(); time.sleep(0.5); search_field.set_text(bank_name)
            time.sleep(0.8)
            
            tabs = 3 if bank_name.lower().strip() in _EXTRA_TAB_BANKS else 2

            time.sleep(1.2)

            for _ in range(tabs):
                self.device.shell("input keyevent 61")  # TAB
                time.sleep(0.5)  # delay between each TAB

            time.sleep(1.2)

            self.run_adb(["shell", "input", "keyevent", "66"], wait=1.2)
            time.sleep(1.2)
            idx3, acc_field = wait_for_any(d, [
                {"text": "Beneficiary Account No.", "className": "android.widget.EditText"},
                {"text": "Nomor Rekening Penerima", "className": "android.widget.EditText"},
                {"resourceId": "com.bca.mybca.omni.android:id/2131366508"},
                {"className": "android.widget.EditText"},
            ], timeout=T)
            if acc_field is None: raise Exception("Beneficiary account field not found")
            acc_field.click(); acc_field.clear_text(); acc_field.set_text(str(accnum))
            time.sleep(0.5)

            self.device.press("back")
            time.sleep(0.2)
            
            cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131362821")
            if not cont_btn.exists: cont_btn = d(resourceId="com.bca.mybca.omni.android:id/2131362819")
            if not cont_btn.exists: cont_btn = d(text="Continue")
            if not cont_btn.exists: cont_btn = d(text="Lanjut")

            if cont_btn.exists:
                cont_btn.click()
            else:
                raise Exception("Continue/Lanjut btn not found")

            time.sleep(3.0)
            
            if self._check_for_system_error():
                saved_path = self.take_screenshot(f"{username}_SYS_ERROR.jpg", website_name)
                self._back(4)
                return {"success": False, "error": "System/UI Error encountered", "file": saved_path}

            if self._check_for_invalid_account():
                saved_path = self.take_screenshot(f"{username}_INVALID.jpg", website_name)
                self._back(4)
                return {"success": True, "name": "INVALID", "file": saved_path, "status": "INVALID"}
                
            name = self._extract_name_by_regex("interbank") or "UNKNOWN"
            
            if name == "UNKNOWN":
                saved_path = self.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                self._back(4)
                return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}
                
            clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            saved_path = self.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            self._back(4)
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}
            
        except Exception as e:
            saved_path = self.take_screenshot(filename, website_name)
            self.log_message(f"Interbank ({bank_name}) error: {e}")
            self._back(4)
            return {"success": False, "error": str(e), "file": saved_path}

    def stop(self):
        self.is_running = False; self.login_manager.logout(); self.log_message("ADB stopped")


# ═══════════════════════════════════════════════════════════
# BNI ENGINE (Unchanged, already handles timeouts as Exceptions -> SS ERROR)
# ═══════════════════════════════════════════════════════════

class DeviceProfile:
    def __init__(self):
        self.width = 720; self.height = 1600; self.oem = "stock"
        self.anim_factor = 1.0; self.is_wifi = False; self.is_slow_device = False

    def poll_interval(self) -> float: return 0.25 if self.is_wifi else 0.12
    def grace(self, base: float = 0.35) -> float:
        slow_extra = 2.0 if self.is_slow_device else 1.0
        wifi_extra = 1.5 if self.is_wifi else 1.0
        return base * self.anim_factor * wifi_extra * slow_extra
    def adapt(self, base: int, op: str = "generic") -> int:
        op_m = {"xml_dump": 2.5, "login": 2.0, "transfer": 2.2, "pin": 1.6, "generic": 1.0}.get(op, 1.0)
        wifi_m = 2.2 if self.is_wifi else 1.0; slow_m = 1.5 if self.is_slow_device else 1.0
        return int(base * op_m * wifi_m * slow_m)

class BNIADBLogin:
    PKG = "id.bni.wondr"
    ACTIVITY = "id.bni.maverick.MainActivity"

    def __init__(self, manager, device_id: Optional[str] = None, password: str = "Bb789789"):
        self.manager = manager
        self.device_id = device_id
        self.password = password
        self.is_logged_in = False
        self.login_count = 0
        self.d = manager.device
        self.profile = DeviceProfile()
        self.profile.is_wifi = bool(device_id)
        self.TIMEOUT = 15

        try:
            info = self.d.info
            self.W, self.H = info["displayWidth"], info["displayHeight"]
            self.profile.width, self.profile.height = self.W, self.H
            mem = self.d.shell("cat /proc/meminfo | grep MemTotal").output
            mb = int(re.search(r'\d+', mem).group()) // 1024
            if mb < 3000: self.profile.is_slow_device = True
        except Exception:
            self.W, self.H = 1080, 1920

    def check_stop(self):
        if not self.manager.is_running: raise Exception("Stopped by user")

    def _find_clickable_parent(self, element):
        try:
            parent = element.parent()
            while parent and not parent.info.get("clickable", False):
                parent = parent.parent()
            return parent
        except Exception:
            return None

    def _smart_wait(self, conditions, timeout=20, description="element"):
        interval = self.profile.poll_interval()
        deadline = time.time() + timeout
        while time.time() < deadline:
            for fn, label in conditions:
                try:
                    if fn():
                        self.manager.log_message(f"✅ smart_wait: '{label}' ({description})")
                        return True, label
                except Exception:
                    pass
            time.sleep(interval)
        self.manager.log_message(f"⏰ timeout {timeout}s ({description})")
        return False, ""

    def _app_in_foreground(self):
        try:
            return self.PKG in self.d.app_current().get("package", "")
        except Exception:
            return False

    def _on_transfer_menu(self):
        return self.d(text="Transfer").exists(timeout=1) or self.d(resourceId="MavIconButtonButtonTransfer").exists(timeout=1)

    def ensure_session_alive(self):
        if not self.is_logged_in: self.login_sequence(); return
        if not self._app_in_foreground():
            self.manager.log_message("BNI: App not in foreground — reopening")
            self.is_logged_in = False; self.login_sequence(); return
        if not self._on_transfer_menu():
            self.manager.log_message("BNI: Not on Transfer menu — restarting session")
            self.is_logged_in = False; self.logout(); self.login_sequence()

    def login_sequence(self, password=None, ticket_number=None):
        if not self.manager.is_running: raise Exception("Operation stopped by user")
        pwd = password or self.password

        if self.d is not None and self.d(text="Transfer").wait(timeout=2):
            self.manager.log_message("Already logged in, skipping login."); return

        self.manager.log_message("Setting up device connection...")
        self.d.press("wakeup"); time.sleep(0.3)
        self.d.press("menu"); time.sleep(0.1)

        try:
            self.manager.log_message("Step 1: Closing app...")
            self.d.app_stop(self.PKG); time.sleep(self.profile.grace(1.5))
            self.check_stop()

            self.manager.log_message("Step 2: Opening app...")
            self.d.app_start(self.PKG, self.ACTIVITY)
            time.sleep(self.profile.grace(2.8))
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Login").exists(), "Login btn"),
                (lambda: self.d(className="android.widget.EditText").exists(), "pwd field"),
            ], timeout=self.profile.adapt(10, "login"), description="app launch")

            if not ok:
                self.d.click(int(self.W * 0.49), int(self.H * 0.85))
            self.check_stop()

            self.manager.log_message("Step 3: Clicking login button...")
            login_btn = self.d(text="Login")
            if login_btn.wait(timeout=3):
                parent = self._find_clickable_parent(login_btn)
                (parent if parent else login_btn).click()
            else:
                self.d.click(int(self.W * 0.49), int(self.H * 0.85))
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            self.manager.log_message("Step 4: Entering password...")
            ok, _ = self._smart_wait([
                (lambda: self.d(className="android.widget.EditText").exists(), "EditText"),
            ], timeout=self.profile.adapt(8, "login"), description="password field")

            if ok:
                pwd_field = self.d(className="android.widget.EditText")
                pwd_field.click(); time.sleep(self.profile.grace(0.3))
                for char in pwd:
                    safe_char = char.replace("'", "'\\''")
                    self.d.shell(f"input text '{safe_char}'"); time.sleep(self.profile.grace(0.08))
                self.d.shell("input keyevent 18"); time.sleep(self.profile.grace(0.1))
            else:
                for char in pwd:
                    safe_char = char.replace("'", "'\\''")
                    self.d.shell(f"input text '{safe_char}'"); time.sleep(self.profile.grace(0.08))
            time.sleep(self.profile.grace(0.5))
            self.check_stop()

            self.manager.log_message("Step 5: Submitting login...")
            final_login = self.d(text="Login")
            if final_login.wait(timeout=3):
                parent = self._find_clickable_parent(final_login)
                (parent if parent else final_login).click()
            else:
                self.d.shell("input keyevent 66"); time.sleep(self.profile.grace(1.0))
            self.check_stop()

            self.manager.log_message("Step 6: Waiting for home screen...")
            ok, _ = self._smart_wait([
                (lambda: self.d(text="Transfer").exists(), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(), "Transfer rid"),
                (lambda: self.d(textContains="gagal").exists(), "error"),
            ], timeout=self.profile.adapt(15, "login"), description="home screen")

            if self.d(textContains="gagal").wait(timeout=1):
                raise RuntimeError("Login error detected")
            if not ok:
                self.manager.log_message("⚠️ Home screen not confirmed — assuming login OK")

            self.is_logged_in = True
            self.login_count += 1
            self.manager.log_message(f"✅ {self.PKG.split('.')[-1].upper()} logged in")

        except Exception as e:
            self.manager.log_message(f"Login failed: {e}")
            time.sleep(self.profile.grace(1))
            self.manager.take_screenshot("bni_login_error.jpg", "BNI")
            raise

    def logout(self):
        self.d.app_stop(self.PKG)
        self.is_logged_in = False
        

class BNICheckerFlow:
    _EWALLET_NAMES = {"dana": "DANA", "ovo": "OVO", "gopay": "GoPay", "linkaja": "LinkAja", "shopeepay": "ShopeePay", "sakuku": "sakuku"}

    def __init__(self, manager, login_manager: BNIADBLogin):
        self.manager = manager; self.lm = login_manager
        self.d = manager.device; self.profile = login_manager.profile

    def _type_char_by_char(self, element, text: str, delay_base: float = 0.035) -> bool:
        try:
            element.click(); time.sleep(self.profile.grace(0.3))
            element.clear_text(); time.sleep(self.profile.grace(0.15))
            for _ in range(5): self.d.press("backspace"); time.sleep(self.profile.grace(0.02))
            for char in str(text).strip():
                safe_char = char.replace("'", "'\\''")
                self.d.shell(f"input text '{safe_char}'"); time.sleep(self.profile.grace(delay_base))
            return True
        except Exception as e: self.manager.log_message(f"⚠️ Char typing failed: {e}"); return False

    def _extract_name(self, flow_type: str) -> Optional[str]:
        try:
            res_ids_to_check = {
                "ewallet": ["EWalletTopUpGatherBeneficiaryAccountName"],
                "bank": ["TransferGatherBeneficiaryAccountName", "MaverickTextFieldBasicTextFieldNewAccountDestinationName"],
                "interbank": ["TransferGatherBeneficiaryAccountName", "MaverickTextFieldBasicTextFieldNewAccountDestinationName"]
            }
            
            target_ids = res_ids_to_check.get(flow_type, [])
            for res_id in target_ids:
                elem = self.d(resourceId=res_id)
                if elem.exists(timeout=0.5):
                    name = elem.get_text().strip()
                    if name and len(name) > 2: 
                        return name

            xml_content = self.manager.get_current_xml()
            if not xml_content: return None
            try: root = ET.fromstring(xml_content)
            except ET.ParseError: return None
            
            try: screen_height = self.d.info.get('displayHeight', 2408)
            except Exception: screen_height = 2408
            
            min_y = int(screen_height * 0.10)
            max_y = int(screen_height * 0.45)
            
            excluded = {
                "NAMA PENERIMA", "BENEFICIARY NAME", "REKENING TUJUAN", "JUMLAH TRANSFER",
                "BERITA TRANSFER", "LANJUT", "BATAL", "TRANSFER", "DETAIL TRANSFER",
                "TOP-UP", "PENERIMA BARU", "DANA", "OVO", "GOPAY", "LINKAJA", "SHOPEEPAY", "SAKUKU"
            }
            
            candidates = []
            for node in root.iter('node'):
                text = node.get('text', '').strip()
                class_name = node.get('class', '')
                bounds = node.get('bounds', '')
                
                if class_name != 'android.widget.TextView' or not text: continue
                if text.upper() in excluded: continue
                
                if not re.search(r'[A-Za-z]', text): continue
                if text.isdigit(): continue
                if not (3 <= len(text) <= 50): continue
                
                if bounds:
                    m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', bounds)
                    if m:
                        top = int(m.group(2))
                        if min_y <= top <= max_y:
                            is_title_case = text.istitle() or text.isupper()
                            candidates.append((top, is_title_case, text.strip()))
            
            if candidates:
                candidates.sort(key=lambda x: (not x[1], x[0]))
                return candidates[0][2]
                
            return None
        except Exception as e: 
            self.manager.log_message(f"⚠️ BNI Name extraction error: {e}")
            return None

    def _extract_ewallet_masked_name(self) -> Optional[str]:
        """OVO only: finds names like 'OV*******D FAI S' (masked by the app)."""
        try:
            for rid in ["EWalletTopUpGatherBeneficiaryAccountName",
                        "MaverickTextFieldBasicTextFieldEWalletBeneficiaryName"]:
                elem = self.d(resourceId=rid)
                if elem.exists(timeout=0.5):
                    info = elem.info
                    val = (info.get("text") or info.get("contentDescription") or "").strip()
                    if len(val) > 2:
                        return val

            xml_content = self.manager.get_current_xml()
            if not xml_content: return None
            try: root = ET.fromstring(xml_content)
            except ET.ParseError: return None

            found = []
            for node in root.iter('node'):
                for attr in ('text', 'content-desc'):
                    val = node.get(attr, '').strip()
                    if '*' in val and re.search(r'[A-Za-z]', val) and 3 <= len(val) <= 60:
                        m = re.match(r'\[(\d+),(\d+)\]', node.get('bounds', ''))
                        top = int(m.group(2)) if m else 0
                        found.append((top, val))
            if found:
                found.sort(key=lambda x: x[0])
                self.manager.log_message(f"🔎 OVO masked candidates: {found}")
                return found[0][1]

            return self._extract_name("ewallet")
        except Exception as e:
            self.manager.log_message(f"⚠️ OVO masked name extraction error: {e}")
            return None

    def _back_to_menu(self, presses: int = 5):
        for _ in range(presses): self.d.press("back"); time.sleep(self.profile.grace(0.2))

    def _click_parent(self, elem):
        parent = elem.parent()
        while parent and not parent.info.get("clickable", False): parent = parent.parent()
        (parent if parent else elem).click()

    def _invalid_result_or_raise(self, username: str, website_name: str, err: str) -> dict:
        """The expected BNI screen never loaded. If the bank's own 'account not found' wording is on screen
        that is an INVALID account; otherwise keep the old behaviour (raise -> SS ERROR / retry)."""
        texts = self.manager._screen_texts()
        blob = " | ".join(texts)
        if blob and any(k in blob for k in ADBBankManager._INVALID_STRONG):
            self.manager.log_message("❌ BNI: bank says account not found -> INVALID")
            saved_path = self.manager.take_screenshot(f"{username}_INVALID.jpg", website_name)
            self._back_to_menu()
            return {"success": True, "name": "INVALID", "file": saved_path, "status": "INVALID"}
        raise Exception(err)

    def bank_transfer_flow(self, accnum: str, username: str, website_name: str) -> dict:
        try:
            self.lm.ensure_session_alive()
            self.manager.log_message(f"Starting BNI -> BNI check: {accnum}")

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Transfer").exists(), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(), "Transfer rid"),
            ], timeout=self.profile.adapt(15), description="home screen")
            if not ok: raise Exception("Transfer button not found")

            clicked = False
            transfer_btn = self.d(resourceId="MavIconButtonButtonTransfer")
            if transfer_btn.exists and transfer_btn.info.get("enabled", False):
                transfer_btn.click(); clicked = True
            if not clicked:
                transfer_tv = self.d(text="Transfer")
                if transfer_tv.exists:
                    bounds = transfer_tv.info.get("bounds", {})
                    top = bounds.get("top", 0) if bounds else 0
                    if top >= self.profile.height * 0.25:
                        parent = self.lm._find_clickable_parent(transfer_tv)
                        if parent and parent.info.get("enabled", False):
                            parent.click(); clicked = True
            if not clicked:
                self.d.click(int(self.profile.width * 0.161), int(self.profile.height * 0.592))
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok: raise Exception("Penerima Baru button not found")

            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1): penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False): penerima_btn.click()
            else:
                parent = self.lm._find_clickable_parent(penerima_btn)
                (parent if parent else penerima_btn).click()
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput").exists(), "acc field"),
            ], timeout=self.profile.adapt(15), description="Account field")
            if not ok: raise Exception("Account field not found")

            acc_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput")
            if not acc_field.wait(timeout=3): acc_field = self.d(className="android.widget.EditText")
            
            self._type_char_by_char(acc_field, accnum, delay_base=0.035)
            time.sleep(self.profile.grace(1.4))
            self.d.press("back"); time.sleep(self.profile.grace(0.6))

            lanjut_btn = self.d(text="Lanjut")
            if lanjut_btn.wait(timeout=self.profile.adapt(15)):
                parent = self.lm._find_clickable_parent(lanjut_btn)
                (parent if parent else lanjut_btn).click()
            time.sleep(self.profile.grace(1.5))  # ✅ Increased delay for BNI to load

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Detail transfer").exists(), "Detail transfer"),
            ], timeout=self.profile.adapt(15), description="Detail transfer")
            if not ok: return self._invalid_result_or_raise(username, website_name, "Detail transfer screen not loaded")
            self.manager.log_message("✅ Reached Detail transfer screen")

            time.sleep(self.profile.grace(2.0))  # ✅ Extra delay before name extraction
            name = self._extract_name("bank") or "UNKNOWN"
            
            if name == "UNKNOWN":
                saved_path = self.manager.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                self._back_to_menu()
                return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}

            clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            saved_path = self.manager.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            
            self._back_to_menu()
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}

        except Exception as e:
            self.manager.log_message(f"❌ BNI Bank flow error: {e}")
            saved_path = self.manager.take_screenshot(f"{username}_error.jpg", website_name)
            self._back_to_menu()
            return {"success": False, "error": str(e), "file": saved_path}

    def ewallet_transfer_flow(self, accnum: str, username: str, website_name: str, ewallet_type: str) -> dict:
        try:
            self.lm.ensure_session_alive()
            name_display = self._EWALLET_NAMES.get(ewallet_type.lower(), ewallet_type)
            self.manager.log_message(f"Starting BNI {name_display} E-Wallet check: {accnum}")

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonE-Wallet").exists(), "rid"),
                (lambda: self.d(text="E-Wallet").exists(), "text"),
            ], timeout=self.profile.adapt(10), description="E-Wallet button")
            if not ok: raise Exception("E-Wallet shortcut not found")

            ewallet_btn = self.d(resourceId="MavIconButtonButtonE-Wallet")
            if not ewallet_btn.wait(timeout=1): ewallet_btn = self.d(text="E-Wallet")
            if ewallet_btn.info.get("clickable", False): ewallet_btn.click()
            else:
                parent = self.lm._find_clickable_parent(ewallet_btn)
                (parent if parent else ewallet_btn).click()
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok: raise Exception("Penerima Baru button not found")

            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1): penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False): penerima_btn.click()
            else:
                parent = self.lm._find_clickable_parent(penerima_btn)
                (parent if parent else penerima_btn).click()
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text=name_display).exists(), name_display),
            ], timeout=self.profile.adapt(10), description="e-wallet provider")
            if not ok:
                self.d.swipe(360, 600, 360, 300, duration=0.5)
                time.sleep(0.5)

            wallet_elem = self.d(text=name_display)
            if not wallet_elem.wait(timeout=5): raise Exception(f"E-wallet '{name_display}' not found")
            if wallet_elem.info.get("clickable", False): wallet_elem.click()
            else:
                parent = self.lm._find_clickable_parent(wallet_elem)
                (parent if parent else wallet_elem).click()
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Top-up penerima baru").exists(), "screen title"),
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldEWalletNewBeneficiaryPhoneNumberInput").exists(), "phone rid"),
            ], timeout=self.profile.adapt(15), description="phone entry screen")
            if not ok: raise Exception("Top-up penerima baru screen not loaded")

            phone_field = self.d(resourceId="MaverickTextFieldBasicTextFieldEWalletNewBeneficiaryPhoneNumberInput")
            if not phone_field.wait(timeout=3): phone_field = self.d(className="android.widget.EditText")
            if not phone_field.exists: raise Exception("Phone field not found")
            
            self._type_char_by_char(phone_field, accnum, delay_base=0.035)
            time.sleep(self.profile.grace(0.5))

            lanjut_btn = self.d(text="Lanjut")
            if lanjut_btn.wait(timeout=self.profile.adapt(10)):
                parent = self.lm._find_clickable_parent(lanjut_btn)
                (parent if parent else lanjut_btn).click()
            else:
                raise Exception("Lanjut button not found after phone number")
            time.sleep(self.profile.grace(1.5))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text=f"Top-up {name_display}").exists(), f"Top-up {name_display}"),
                (lambda: self.d(resourceId="EWalletTopUpGatherBeneficiaryAccountName").exists(), "name rid"),
            ], timeout=self.profile.adapt(15), description="Top-up screen")
            if not ok: return self._invalid_result_or_raise(username, website_name, "Top-up screen not loaded")
            self.manager.log_message(f"✅ Reached Top-up {name_display} screen")

            time.sleep(self.profile.grace(2.0))  # ✅ Extra delay before name extraction
            is_ovo = ewallet_type.lower() == "ovo"

            if is_ovo:
                name = self._extract_ewallet_masked_name() or "UNKNOWN"
            else:
                name = self._extract_name("ewallet") or "UNKNOWN"
                if name == "UNKNOWN":
                    # the name may just be slow to render - look once more before concluding INVALID
                    time.sleep(self.profile.grace(2.5))
                    name = self._extract_name("ewallet") or "UNKNOWN"

            if name == "UNKNOWN":
                if is_ovo:
                    # OVO: retry as SS ERROR instead of falsely marking INVALID
                    saved_path = self.manager.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                    self._back_to_menu()
                    return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}
                # Other e-wallets: unchanged old behavior
                saved_path = self.manager.take_screenshot(f"{username}_INVALID.jpg", website_name)
                self._back_to_menu()
                return {"success": True, "name": "INVALID", "file": saved_path, "status": "INVALID"}

            if is_ovo:
                clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            else:
                clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name).strip().replace(' ', '_')
            saved_path = self.manager.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            
            self._back_to_menu()
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}

        except Exception as e:
            self.manager.log_message(f"❌ BNI E-Wallet flow error: {e}")
            saved_path = self.manager.take_screenshot(f"{username}_error.jpg", website_name)
            self._back_to_menu()
            return {"success": False, "error": str(e), "file": saved_path}
        
    def interbank_transfer_flow(self, accnum: str, username: str, website_name: str, bank_name: str) -> dict:
        try:
            self.lm.ensure_session_alive()
            self.manager.log_message(f"Starting BNI Interbank check: {accnum} to {bank_name}")

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Transfer").exists(), "Transfer"),
                (lambda: self.d(resourceId="MavIconButtonButtonTransfer").exists(), "Transfer rid"),
            ], timeout=self.profile.adapt(15), description="home Transfer")
            if not ok: raise Exception("Transfer button not found")

            transfer_btn = self.d(resourceId="MavIconButtonButtonTransfer")
            if transfer_btn.exists and transfer_btn.info.get("enabled", False):
                transfer_btn.click()
            else:
                transfer_tv = self.d(text="Transfer")
                bounds = transfer_tv.info.get("bounds", {}) if transfer_tv.exists else {}
                top = bounds.get("top", 0) if bounds else 0
                if transfer_tv.exists and top >= self.profile.height * 0.25:
                    parent = self.lm._find_clickable_parent(transfer_tv)
                    if parent and parent.info.get("enabled", False): parent.click()
                    else: transfer_tv.click()
                else:
                    self.d.click(int(self.profile.width * 0.161), int(self.profile.height * 0.592))
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MavIconButtonButtonPenerima Baru").exists(), "rid"),
                (lambda: self.d(text="Penerima Baru").exists(), "text"),
            ], timeout=self.profile.adapt(10), description="Penerima Baru")
            if not ok: raise Exception("Penerima Baru not found")
            
            penerima_btn = self.d(resourceId="MavIconButtonButtonPenerima Baru")
            if not penerima_btn.wait(timeout=1): penerima_btn = self.d(text="Penerima Baru")
            if penerima_btn.info.get("clickable", False): penerima_btn.click()
            else:
                parent = self.lm._find_clickable_parent(penerima_btn)
                if parent: parent.click()
                else: self.d.click(int(self.profile.width * 0.161), int(self.profile.height * 0.5375))
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Transfer ke penerima baru").exists(), "screen"),
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationIBankNameDropdown").exists(), "bank dropdown"),
            ], timeout=self.profile.adapt(15), description="Transfer ke penerima baru")
            if not ok: raise Exception("Transfer ke penerima baru screen not loaded")

            bank_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationIBankNameDropdown")
            if bank_field.exists and bank_field.info.get("enabled", True):
                bank_field.click()
            else:
                container = self.d(resourceId="NewAccountDestinationIBankNameDropdown")
                if container.exists and container.info.get("clickable", False):
                    container.click()
                else:
                    bounds = (container.info.get("bounds") if container.exists else bank_field.info.get("bounds"))
                    if bounds:
                        self.d.click((bounds["left"]+bounds["right"])//2, (bounds["top"]+bounds["bottom"])//2)
                    else:
                        raise Exception("Bank name field not found")
            time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Pilih bank").exists(), "Pilih bank"),
            ], timeout=self.profile.adapt(10), description="bank selection screen")
            if not ok: raise Exception("Bank selection screen not loaded")

            search_field = self.d(resourceId="searchBarComponent")
            if not search_field.wait(timeout=8): raise Exception("Search field not found")
            search_field.click()
            search_field.clear_text()
            search_field.set_text(bank_name)
            time.sleep(self.profile.grace(0.8))

            self.d.shell("input keyevent 61"); time.sleep(self.profile.grace(0.4))
            self.d.shell("input keyevent 61"); time.sleep(self.profile.grace(0.4))
            self.d.shell("input keyevent 61"); time.sleep(self.profile.grace(0.4))
            self.d.shell("input keyevent 66"); time.sleep(self.profile.grace(0.6))

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput").exists(), "acc rid"),
                (lambda: self.d(className="android.widget.EditText").exists(), "EditText"),
            ], timeout=self.profile.adapt(10), description="account number field")
            if not ok: raise Exception("Account number field not found")

            acc_field = self.d(resourceId="MaverickTextFieldBasicTextFieldNewAccountDestinationNumberInput")
            if not acc_field.wait(timeout=1): acc_field = self.d(className="android.widget.EditText")
            if not acc_field.exists: raise Exception("Account field missing")
            
            self._type_char_by_char(acc_field, accnum, delay_base=0.035)
            time.sleep(self.profile.grace(0.5))
            self.d.press("back"); time.sleep(self.profile.grace(0.6))
            
            lanjut_btn = self.d(text="Lanjut")
            if lanjut_btn.wait(timeout=self.profile.adapt(15)):
                parent = self.lm._find_clickable_parent(lanjut_btn)
                (parent if parent else lanjut_btn).click()
            time.sleep(self.profile.grace(1.5))  # ✅ Increased delay for BNI to load

            ok, _ = self.lm._smart_wait([
                (lambda: self.d(text="Detail transfer").exists(), "Detail transfer"),
            ], timeout=self.profile.adapt(15), description="Detail transfer")
            if not ok: return self._invalid_result_or_raise(username, website_name, "Detail transfer screen not loaded")
            self.manager.log_message("✅ Reached Detail transfer screen (Interbank)")

            time.sleep(self.profile.grace(2.0))  # ✅ Extra delay before name extraction
            name = self._extract_name("interbank") or "UNKNOWN"
            
            if name == "UNKNOWN":
                saved_path = self.manager.take_screenshot(f"{username}_UNKNOWN_NAME.jpg", website_name)
                self._back_to_menu()
                return {"success": False, "error": "Name extraction failed / Page stuck", "file": saved_path}

            clean_name = re.sub(r'[^\w\s\.,\'\-]', '', name.replace('*', 'x')).strip().replace(' ', '_')
            saved_path = self.manager.take_screenshot(f"{username}_{clean_name}.jpg", website_name)
            
            self._back_to_menu()
            return {"success": True, "name": name, "file": saved_path, "status": "VALID"}

        except Exception as e:
            self.manager.log_message(f"❌ BNI Interbank flow error: {e}")
            saved_path = self.manager.take_screenshot(f"{username}_error.jpg", website_name)
            self._back_to_menu()
            return {"success": False, "error": str(e), "file": saved_path}
        

# ═══════════════ PERSISTENT MANAGERS ═══════════════
_persistent_manager: Optional[ADBBankManager] = None
_manager_lock = threading.Lock()

def _get_or_create_manager(device_ip: str, password: str, log_callback) -> ADBBankManager:
    global _persistent_manager
    with _manager_lock:
        if _persistent_manager is None or not _persistent_manager.is_running or _persistent_manager.device_id != device_ip:
            if _persistent_manager is not None:
                try:
                    _persistent_manager.stop()
                except Exception:
                    pass
            _persistent_manager = ADBBankManager(device_id=device_ip, bca_password=password, log_callback=log_callback)
            _persistent_manager.login_manager.set_login_strategy("one_time")
        return _persistent_manager

_bni_persistent_manager: Optional[ADBBankManager] = None
_bni_manager_lock = threading.Lock()

def _get_or_create_bni_manager(device_ip: str, password: str, log_callback) -> ADBBankManager:
    global _bni_persistent_manager
    with _bni_manager_lock:
        if _bni_persistent_manager is None or not _bni_persistent_manager.is_running or _bni_persistent_manager.device_id != device_ip:
            if _bni_persistent_manager is not None:
                try:
                    _bni_persistent_manager.stop()
                except Exception:
                    pass
            _bni_persistent_manager = ADBBankManager(device_id=device_ip, bca_password=password, log_callback=log_callback)
            _bni_persistent_manager.login_manager = BNIADBLogin(_bni_persistent_manager, device_id=device_ip, password=password)
            _bni_persistent_manager.bni_flow = BNICheckerFlow(_bni_persistent_manager, _bni_persistent_manager.login_manager)
        return _bni_persistent_manager
    
def shutdown_checker():
    global _persistent_manager, _bni_persistent_manager
    with _manager_lock:
        if _persistent_manager is not None:
            try:
                _persistent_manager.stop()
            except Exception:
                pass
            _persistent_manager = None
    with _bni_manager_lock:
        if _bni_persistent_manager is not None:
            try:
                _bni_persistent_manager.stop()
            except Exception:
                pass
            _bni_persistent_manager = None

# ═══════════════ PUBLIC API ROUTER (SMART CROSS-BANK ROUTING) ═══════════════
def _matches_interbank_target(target: str, interbank_targets) -> bool:
    """True when target is listed in interbank_targets (exact/token match, so
    'dana' never matches 'danamon')."""
    t = str(target or "").lower().strip()
    if not t:
        return False
    if isinstance(interbank_targets, str):
        interbank_targets = re.split(r"[,\n]+", interbank_targets)
    words = {w for w in re.split(r"[^a-z0-9]+", t) if w}
    for raw in interbank_targets or []:
        name = str(raw or "").lower().strip()
        if not name:
            continue
        name_words = {w for w in re.split(r"[^a-z0-9]+", name) if w}
        if t == name or name in words or t in name_words:
            return True
    return False

def process_check_job(job_data: dict, log_callback=None) -> dict:
    device_ip = job_data.get("device_ip")
    password = job_data.get("password", "Bb789789")
    target_bank = str(job_data.get("bank", "")).lower().strip()
    interbank_targets = job_data.get("interbank_targets", []) or []
    force_interbank = _matches_interbank_target(target_bank, interbank_targets)
    
    enabled_banks = job_data.get("enabled_banks", {"bca": False, "bni": False})
    bca_enabled = enabled_banks.get("bca", False)
    bni_enabled = enabled_banks.get("bni", False)

    def _log(msg):
        if log_callback: log_callback(f"📱 [Checker] {msg}")
        else: print(f"📱 [Checker] {msg}")
            
    _log(f"🔍 Target: {target_bank.upper()} | BCA Enabled: {bca_enabled} | BNI Enabled: {bni_enabled}")
    if force_interbank:
        _log(f"🔀 Interbank override active for {target_bank.upper()}")

    app_to_use = None
    if target_bank in ["bca", "bank central asia"]:
        if bca_enabled: app_to_use = "bca"
        elif bni_enabled: app_to_use = "bni"
        else: return {"success": False, "error": "No checker app enabled for BCA"}
    elif target_bank in ["bni", "bank negara indonesia"]:
        if bni_enabled: app_to_use = "bni"
        elif bca_enabled: app_to_use = "bca"
        else: return {"success": False, "error": "No checker app enabled for BNI"}
    else:
        if bni_enabled: app_to_use = "bni"
        elif bca_enabled: app_to_use = "bca"
        else: return {"success": False, "error": "No checker app enabled at all"}

    _log(f"👉 ROUTING: Using {app_to_use.upper()} app to check {target_bank.upper()} ticket")

    if app_to_use == "bca":
        manager = _get_or_create_manager(device_ip, password, _log)
        if not manager.ensure_device_connected(): return {"success": False, "error": "Device offline", "engine": "bca"}
        try:
            manager.login_manager.ensure_session_alive()
            result = manager.execute_bank_transfer(
                username=job_data["username"], bank_name=job_data["bank"],
                account_number=job_data["account_number"], amount="100000", 
                website_name=job_data["website"], force_interbank=force_interbank
            )
            result["engine"] = "bca"
            return result
        except Exception as e:
            _log(f"❌ BCA error: {type(e).__name__}: {e}")
            return {"success": False, "error": str(e), "engine": "bca"}

    elif app_to_use == "bni":
        manager = _get_or_create_bni_manager(device_ip, password, _log)
        if not manager.ensure_device_connected(): return {"success": False, "error": "Device offline", "engine": "bni"}
        try:
            manager.login_manager.ensure_session_alive()
            flow = manager.bni_flow
            
            if target_bank in ["dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku"] and not force_interbank:
                _log(f"🔀 Executing BNI E-Wallet flow ({target_bank})")
                result = flow.ewallet_transfer_flow(
                    accnum=job_data["account_number"], username=job_data["username"],
                    website_name=job_data["website"], ewallet_type=target_bank
                )
            elif target_bank in ["bni"]:
                _log("🔀 Executing BNI -> BNI Bank flow")
                result = flow.bank_transfer_flow(
                    accnum=job_data["account_number"], username=job_data["username"],
                    website_name=job_data["website"]
                )
            else:
                _log(f"🔀 Executing BNI Interbank flow ({target_bank})")
                result = flow.interbank_transfer_flow(
                    accnum=job_data["account_number"], username=job_data["username"],
                    website_name=job_data["website"], bank_name=target_bank
                )

            result["engine"] = "bni"
            if result.get("success"): _log(f"✅ Success! Name: {result['name']} | File: {result['file']}")
            else: _log(f"❌ Failed: {result.get('error')}")
            return result
        except Exception as e:
            _log(f"❌ Critical Error: {e}")
            return {"success": False, "error": str(e), "engine": "bni"}