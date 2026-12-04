"""
File Operations Utilities
Atomic JSON read/write operations for safe concurrent access
"""
import json
import os
import tempfile


def atomic_write_json(filepath: str, data: dict) -> None:
    """Write JSON atomically to prevent torn reads.
    
    Uses temp file + os.replace pattern for atomic operation.
    
    Args:
        filepath: Path to JSON file
        data: Dictionary to write
    """
    dir_name = os.path.dirname(os.path.abspath(filepath)) or "."
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", 
            dir=dir_name, 
            delete=False, 
            encoding="utf-8", 
            suffix=".tmp"
        ) as f:
            json.dump(data, f, indent=2)
            temp_path = f.name
        os.replace(temp_path, filepath)
        temp_path = None
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass


def atomic_read_json(filepath: str, default=None) -> dict:
    """Read JSON file safely with fallback.
    
    Args:
        filepath: Path to JSON file
        default: Default value if file missing or corrupt
        
    Returns:
        Parsed JSON data or default
    """
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default if default is not None else {}


def ensure_file_exists(filepath: str, default_content: str = "") -> None:
    """Create file with default content if it doesn't exist.
    
    Args:
        filepath: Path to file
        default_content: Content to write if file doesn't exist
    """
    if not os.path.exists(filepath):
        os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(default_content)
