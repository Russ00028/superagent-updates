import importlib.util
import os
import sys
import traceback


def _base_path():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def main():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import multiprocessing
        multiprocessing.freeze_support()
    base = _base_path()
    if base not in sys.path:
        sys.path.insert(0, base)
    path = os.path.join(base, "MasterDashboard.py")
    if not os.path.isfile(path):
        print(f"[MASTER LAUNCHER] MasterDashboard.py not found next to the exe: {path}", flush=True)
        sys.exit(1)
    try:
        spec = importlib.util.spec_from_file_location("MasterDashboard", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["MasterDashboard"] = module
        spec.loader.exec_module(module)
        module.main()
    except SystemExit:
        raise
    except Exception:
        print("[MASTER LAUNCHER] MasterDashboard failed:", flush=True)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
