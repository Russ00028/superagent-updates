"""
Configuration Management
Handles all config file loading with caching
"""
import os
import sys
from functools import lru_cache


def get_base_path() -> str:
    """Get the base path for the application.
    
    Returns path to executable directory if frozen,
    otherwise returns project root directory.
    """
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    try:
        # Return parent directory of core/ (the project root)
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError:
        return os.getcwd()


# Bank module files that must exist for a folder to be the real banks/ dir.
_BANK_MODULE_FILES = (
    'BCABank.py', 'BCABank2.py', 'BNIBank.py', 'BRIBank.py',
    'MandiriBank.py', 'DNMbank.py',
)


def _has_bank_modules(path: str) -> bool:
    """True when path is a banks/ folder that actually contains bank modules."""
    return os.path.isdir(path) and any(
        os.path.isfile(os.path.join(path, name)) for name in _BANK_MODULE_FILES
    )


def find_banks_dir(base_path: str = None) -> str:
    """Locate the shared banks/ folder (the one holding the bank modules).

    The project keeps a single banks/ folder at the project root, next to
    Mpobot.py, while the flow servers live in flows/. An empty flows/banks/
    stub must never shadow the real folder, so candidates are validated by
    checking for the actual bank module files.
    """
    candidates = []
    if base_path:
        candidates.append(os.path.join(base_path, 'banks'))
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), 'banks'))
        _meipass = getattr(sys, '_MEIPASS', None)
        if _meipass:
            candidates.append(os.path.join(_meipass, 'banks'))
    root = get_base_path()
    candidates.append(os.path.join(root, 'banks'))
    candidates.append(os.path.join(os.path.dirname(root), 'banks'))
    candidates.append(os.path.join(os.getcwd(), 'banks'))

    seen = set()
    for candidate in candidates:
        candidate = os.path.abspath(candidate)
        if candidate in seen:
            continue
        seen.add(candidate)
        if _has_bank_modules(candidate):
            return candidate

    return os.path.join(root, 'banks')


def get_shared_config_path(filename: str) -> str:
    """Path to a config file shared by every flow.

    Source runs keep them in <project>/config/. Frozen runs keep the
    long-standing %APPDATA%/MPOPLAY_AUTO_WD/ location so existing nodes
    retain their devices, checker and sheet settings after an update.
    """
    if getattr(sys, 'frozen', False):
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
        folder = os.path.join(base, 'MPOPLAY_AUTO_WD')
    else:
        folder = os.path.join(get_base_path(), 'config')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, filename)


# ══════════════════════════════════════════════════════════════════════════════
# BANK METHODS CONFIGURATION (Manual vs MPay)
# ══════════════════════════════════════════════════════════════════════════════

def load_bank_methods(base_path: str = None) -> dict:
    """Load bank methods from simple text file.
    
    Args:
        base_path: Base directory path (auto-detected if None)
        
    Returns:
        Dictionary mapping bank names to methods ('mpay' or 'manual')
    """
    if base_path is None:
        base_path = get_base_path()
    
    bank_methods_file = os.path.join(base_path, 'bank_methods.txt')
    bank_methods = {}
    
    if not os.path.exists(bank_methods_file):
        create_default_bank_methods(bank_methods_file)
        return load_bank_methods(base_path)
    
    current_category = None
    
    try:
        with open(bank_methods_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                
                if not line or line.startswith('#'):
                    continue
                
                if line.startswith('[') and line.endswith(']'):
                    current_category = line[1:-1].strip().lower()
                    continue
                
                if current_category and line:
                    bank_name = line.lower().strip()
                    bank_methods[bank_name] = current_category
                    
        print(f"✅ Loaded {len(bank_methods)} bank methods from {bank_methods_file}", flush=True)
        return bank_methods
        
    except Exception as e:
        print(f"❌ Failed to load bank methods: {e}", flush=True)
        return {}


def create_default_bank_methods(filepath: str) -> None:
    """Create default bank_methods.txt file."""
    default_content = """# ============================================
# BANK PAYMENT METHODS CONFIGURATION
# ============================================
# Just add bank names under the appropriate category
# Lines starting with # are comments
# ============================================

[mpay]
bca
bni
bri
mandiri
cimb
dana
ovo
gopay
shopeepay

[manual]
# Add banks that need manual processing here
# Example:
# seabank
# jago
"""
    
    try:
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(default_content)
        print(f"📝 Created default bank config: {filepath}", flush=True)
    except Exception as e:
        print(f"❌ Failed to create bank config: {e}", flush=True)


def save_bank_methods(bank_methods: dict, base_path: str = None) -> None:
    """Save bank methods back to text file."""
    if base_path is None:
        base_path = get_base_path()
    
    bank_methods_file = os.path.join(base_path, 'bank_methods.txt')
    methods = {'mpay': [], 'manual': []}
    
    for bank, method in bank_methods.items():
        method = method.lower()
        if method in methods:
            methods[method].append(bank)
    
    try:
        with open(bank_methods_file, 'w', encoding='utf-8') as f:
            f.write("# ============================================\n")
            f.write("# BANK PAYMENT METHODS CONFIGURATION\n")
            f.write("# ============================================\n\n")
            
            for method in ['mpay', 'manual']:
                f.write(f"[{method}]\n")
                for bank in sorted(methods[method]):
                    f.write(f"{bank}\n")
                f.write("\n")
                
        print(f"💾 Saved {len(bank_methods)} bank methods", flush=True)
    except Exception as e:
        print(f"❌ Failed to save bank methods: {e}", flush=True)


# ══════════════════════════════════════════════════════════════════════════════
# BANK ALIASES CONFIGURATION (Name normalization)
# ══════════════════════════════════════════════════════════════════════════════

def load_bank_aliases(base_path: str = None) -> dict:
    """Load bank name aliases from configuration file.
    
    Args:
        base_path: Base directory path
        
    Returns:
        Dictionary mapping find_text to replace_code
    """
    if base_path is None:
        base_path = get_base_path()
    
    bank_aliases_file = os.path.join(base_path, 'bank_aliases.txt')
    aliases = {}
    
    if not os.path.exists(bank_aliases_file):
        create_default_bank_aliases(bank_aliases_file)
        return load_bank_aliases(base_path)
    
    try:
        with open(bank_aliases_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                find_text, replace_code = line.split('=', 1)
                find_text = find_text.strip().lower()
                replace_code = replace_code.strip().lower()
                if find_text and replace_code:
                    aliases[find_text] = replace_code
        
        print(f"✅ Loaded {len(aliases)} bank aliases from {bank_aliases_file}", flush=True)
        
        if not aliases:
            # Auto-heal corrupted file
            import shutil
            import datetime
            backup = bank_aliases_file + f".bak_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
            shutil.copy2(bank_aliases_file, backup)
            print(f"⚠️ bank_aliases.txt empty — backed up and restoring default", flush=True)
            create_default_bank_aliases(bank_aliases_file)
            return load_bank_aliases(base_path)
        
        return aliases
    except Exception as e:
        print(f"❌ Failed to load bank aliases: {e}", flush=True)
        return {}


def create_default_bank_aliases(filepath: str) -> None:
    """Create default bank_aliases.txt file."""
    default_content = """# ============================================
# BANK NAME FIND-AND-REPLACE MAP
# ============================================
# format: find_text = replace_code
# ORDER MATTERS — first match wins top to bottom
# ============================================

bcadigi = digital
danamon = danamon
bca syariah = bca syariah
bcasyariah = bca syariah
bca = bca
bni = bni
bri = bri
mandiri = mandiri
cimb = cimb
permata = permata
maybank = maybank
panin = panin
ocbc = ocbc
bsi = bsi
seabank = seabank
dana = dana
ovo = ovo
gopay = gopay
linkaja = linkaja
shopeepay = shopeepay
"""
    
    try:
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(default_content)
        print(f"📝 Created default bank alias map: {filepath}", flush=True)
    except Exception as e:
        print(f"❌ Failed to create bank alias file: {e}", flush=True)


def save_bank_aliases(aliases: dict, base_path: str = None) -> None:
    """Save bank aliases to file."""
    if base_path is None:
        base_path = get_base_path()
    
    bank_aliases_file = os.path.join(base_path, 'bank_aliases.txt')
    
    try:
        with open(bank_aliases_file, 'w', encoding='utf-8') as f:
            f.write("# ============================================\n")
            f.write("# BANK NAME FIND-AND-REPLACE MAP\n")
            f.write("# format: find_text = replace_code\n")
            f.write("# ============================================\n\n")
            for find_text, replace_code in aliases.items():
                f.write(f"{find_text} = {replace_code}\n")
        print(f"💾 Saved {len(aliases)} bank aliases", flush=True)
    except Exception as e:
        print(f"❌ Failed to save bank aliases: {e}", flush=True)


# ══════════════════════════════════════════════════════════════════════════════
# CACHED CONFIG ACCESS (Performance Optimization)
# ══════════════════════════════════════════════════════════════════════════════

@lru_cache(maxsize=256)
def get_bank_method_cached(bank_name: str, bank_methods: tuple) -> str:
    """Cached bank method lookup.
    
    Args:
        bank_name: Bank name to lookup
        bank_methods: Tuple of (name, method) pairs for caching
        
    Returns:
        'mpay' or 'manual'
    """
    methods_dict = dict(bank_methods)
    return methods_dict.get(bank_name.lower(), 'manual')


@lru_cache(maxsize=512)
def get_bank_alias_cached(bank_name: str, aliases: tuple) -> str:
    """Cached bank alias resolution.
    
    Args:
        bank_name: Bank name to resolve
        aliases: Tuple of (find, replace) pairs for caching
        
    Returns:
        Normalized bank code
    """
    bank_lower = bank_name.lower().strip()
    aliases_dict = dict(aliases)
    
    for find_text, replace_code in aliases_dict.items():
        if find_text in bank_lower:
            return replace_code
    
    return bank_name.lower()


def clear_config_cache():
    """Clear all config caches."""
    get_bank_method_cached.cache_clear()
    get_bank_alias_cached.cache_clear()
    print("🔄 Config cache cleared", flush=True)
