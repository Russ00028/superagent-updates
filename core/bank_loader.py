"""
Bank Module Loader
Hot-reload capable bank module loading system
"""
import os
import sys
import threading
import importlib.util
from typing import Optional


class BankModuleLoader:
    """Loads and hot-reloads bank modules from the banks/ directory."""
    
    def __init__(self, base_path: str = None):
        """Initialize bank loader.
        
        Args:
            base_path: Base directory containing banks/ folder
        """
        if base_path is None:
            from core.config import get_base_path
            base_path = get_base_path()
        
        self.banks_dir = os.path.join(base_path, 'banks')
        self._lock = threading.Lock()
        self._log(f"📂 BankModuleLoader: banks dir = {self.banks_dir}")
        
        if not os.path.isdir(self.banks_dir):
            self._log(f"⚠️ WARNING: banks/ folder NOT FOUND at: {self.banks_dir}")
    
    def _log(self, msg: str) -> None:
        """Log message to console.

        Args:
            msg: Message to log
        """
        try:
            print(f"[BankLoader] {msg}", flush=True)
        except UnicodeEncodeError:
            # Windows consoles often default to cp1252 and cannot render emoji.
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            safe = msg.encode(enc, errors="replace").decode(enc, errors="replace")
            print(f"[BankLoader] {safe}", flush=True)
    
    def _load_fresh(self, class_name: str, filepath: str):
        """Load module from file.
        
        Args:
            class_name: Name of bank class
            filepath: Path to .py file
            
        Returns:
            Loaded module
        """
        module_name = f"_bank_{class_name}"
        spec = importlib.util.spec_from_file_location(module_name, filepath)
        
        if spec is None:
            raise ImportError(f"Cannot create spec for {filepath}")
        
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        
        # Store modification time for hot-reload detection
        module._file_mtime = os.path.getmtime(filepath)
        return module
    
    def get_bank_class(self, class_name: str):
        """Get bank class, with hot-reload support.
        
        Args:
            class_name: Name of bank class (e.g., 'BCABank')
            
        Returns:
            Bank class object
            
        Raises:
            FileNotFoundError: If bank module file not found
        """
        filepath = os.path.join(self.banks_dir, f"{class_name}.py")
        
        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Bank module not found: {filepath}")
        
        module_name = f"_bank_{class_name}"
        
        with self._lock:
            current_mtime = os.path.getmtime(filepath)
            existing = sys.modules.get(module_name)
            
            if existing is not None:
                cached_mtime = getattr(existing, '_file_mtime', 0)
                
                if cached_mtime == current_mtime:
                    # No changes, return cached
                    return getattr(existing, class_name)
                
                # File changed - hot reload
                self._log(f"🔄 Hot-reloading {class_name}")
                sys.modules.pop(module_name, None)
                
                try:
                    module = self._load_fresh(class_name, filepath)
                    self._log(f"✅ Hot-reload OK: {class_name}")
                    return getattr(module, class_name)
                
                except Exception as e:
                    self._log(f"❌ Hot-reload FAILED for {class_name}: {e}")
                    raise
            
            # First load
            self._log(f"📦 Loading {class_name} from {filepath}")
            module = self._load_fresh(class_name, filepath)
            self._log(f"✅ Loaded {class_name}")
            return getattr(module, class_name)
    
    def get_banks_dir(self) -> str:
        """Get path to banks directory.
        
        Returns:
            Path to banks/ folder
        """
        return self.banks_dir
    
    def list_available_banks(self) -> list:
        """List all available bank modules.
        
        Returns:
            List of bank class names
        """
        if not os.path.isdir(self.banks_dir):
            return []
        
        banks = []
        for filename in os.listdir(self.banks_dir):
            if filename.endswith('.py') and filename not in ('__init__.py', 'checker.py'):
                banks.append(filename[:-3])  # Remove .py extension
        
        return banks
    
    def force_reload_all(self) -> None:
        """Force reload all bank modules on next access."""
        with self._lock:
            to_remove = [k for k in sys.modules if k.startswith('_bank_')]
            for key in to_remove:
                del sys.modules[key]
            self._log("♻️ All bank modules cleared — will reload on next use")


# Singleton instance
_bank_loader: Optional[BankModuleLoader] = None


def get_bank_loader(base_path: str = None) -> BankModuleLoader:
    """Get or create bank loader singleton.
    
    Args:
        base_path: Base directory path
        
    Returns:
        BankModuleLoader instance
    """
    global _bank_loader
    
    if _bank_loader is None:
        _bank_loader = BankModuleLoader(base_path)
    
    return _bank_loader
