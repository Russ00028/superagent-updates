# =============================================================================
# device_registry.py - Device Registry Management Module
#
# Purpose: Manage a registry of physical devices with custom aliases
# Storage: Stored in phone_ips.json under "device_registry" key
# Usage: Shared across all flows (MPOPLAY, Markisa, MACAN, QQDEWA, Sepuh)
# =============================================================================

import json
import os
import threading
from datetime import datetime
from typing import Dict, Optional, List, Tuple

# Thread-safe lock for registry operations
_registry_lock = threading.RLock()


def _get_phone_ips_path() -> str:
    """Get the path to phone_ips.json using the shared config system."""
    try:
        from core.config import get_shared_config_path
        return get_shared_config_path('phone_ips.json')
    except ImportError:
        # Fallback for standalone usage
        return os.path.join('config', 'phone_ips.json')


def _read_phone_ips() -> dict:
    """Read the entire phone_ips.json file."""
    path = _get_phone_ips_path()
    
    # Try shared config path first, then local config folder
    if not os.path.exists(path):
        path = os.path.join('config', 'phone_ips.json')
    
    if not os.path.exists(path):
        return {}
    
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"⚠️ Failed to read phone_ips.json: {e}", flush=True)
        return {}


def _write_phone_ips(data: dict) -> bool:
    """Write the entire phone_ips.json file atomically."""
    path = _get_phone_ips_path()
    
    # Ensure config directory exists
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    
    try:
        # Atomic write using temporary file
        import tempfile
        dir_name = os.path.dirname(os.path.abspath(path)) or "."
        temp_path = None
        
        with tempfile.NamedTemporaryFile(
            mode="w", dir=dir_name, delete=False, 
            encoding="utf-8", suffix=".tmp"
        ) as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            temp_path = f.name
        
        os.replace(temp_path, path)
        return True
        
    except Exception as e:
        print(f"❌ Failed to write phone_ips.json: {e}", flush=True)
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        return False


def load_device_registry() -> Dict[str, dict]:
    """Load the device registry from phone_ips.json.
    
    Returns:
        Dictionary mapping device IDs to their registry entries.
        Each entry contains: alias, last_seen
        
    Example:
        {
            "14940255AM016752": {
                "alias": "YUSUF PHONE",
                "last_seen": "2024-01-15 10:30:00"
            }
        }
    """
    with _registry_lock:
        data = _read_phone_ips()
        
        # Initialize empty registry if it doesn't exist
        if 'device_registry' not in data:
            return {}
        
        registry = data.get('device_registry', {})
        
        # Validate registry structure
        if not isinstance(registry, dict):
            print("⚠️ Invalid device_registry structure, initializing empty", flush=True)
            return {}
        
        return dict(registry)


def save_device_registry(registry: Dict[str, dict]) -> bool:
    """Save the device registry to phone_ips.json.
    
    Args:
        registry: Dictionary mapping device IDs to registry entries
        
    Returns:
        True if save was successful, False otherwise
    """
    with _registry_lock:
        data = _read_phone_ips()
        data['device_registry'] = registry
        return _write_phone_ips(data)


def get_device_alias(device_id: str) -> Optional[str]:
    """Get the alias for a device ID.
    
    Args:
        device_id: Device IP or serial number
        
    Returns:
        Device alias if found, None otherwise
    """
    if not device_id or not isinstance(device_id, str):
        return None
    
    registry = load_device_registry()
    entry = registry.get(device_id, {})
    return entry.get('alias')


def set_device_alias(device_id: str, alias: str) -> bool:
    """Set the alias for a device ID.
    
    Args:
        device_id: Device IP or serial number
        alias: Custom name for the device
        
    Returns:
        True if save was successful, False otherwise
    """
    if not device_id or not isinstance(device_id, str):
        return False
    
    if not alias or not isinstance(alias, str):
        return False
    
    alias = alias.strip()
    if not alias or len(alias) > 50:
        return False
    
    with _registry_lock:
        registry = load_device_registry()
        
        # Create or update entry
        if device_id not in registry:
            registry[device_id] = {}
        
        registry[device_id]['alias'] = alias
        registry[device_id]['last_seen'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        return save_device_registry(registry)


def update_last_seen(device_id: str) -> bool:
    """Update the last_seen timestamp for a device.
    
    Args:
        device_id: Device IP or serial number
        
    Returns:
        True if update was successful, False otherwise
    """
    if not device_id or not isinstance(device_id, str):
        return False
    
    with _registry_lock:
        registry = load_device_registry()
        
        if device_id not in registry:
            # Create new entry with no alias
            registry[device_id] = {
                'alias': '',
                'last_seen': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }
        else:
            registry[device_id]['last_seen'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        return save_device_registry(registry)


def update_multiple_aliases(devices: List[Dict[str, str]]) -> Tuple[bool, str]:
    """Update aliases for multiple devices at once.
    
    Args:
        devices: List of dicts with 'id' and 'alias' keys
        
    Returns:
        Tuple of (success: bool, message: str)
    """
    if not devices or not isinstance(devices, list):
        return False, "Invalid devices list"
    
    with _registry_lock:
        registry = load_device_registry()
        updated_count = 0
        
        for device in devices:
            device_id = device.get('id', '').strip()
            alias = device.get('alias', '').strip()
            
            if not device_id:
                continue
            
            # Validate alias length
            if alias and len(alias) > 50:
                continue
            
            # Create or update entry
            if device_id not in registry:
                registry[device_id] = {}
            
            registry[device_id]['alias'] = alias
            registry[device_id]['last_seen'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            updated_count += 1
        
        if updated_count == 0:
            return False, "No valid devices to update"
        
        success = save_device_registry(registry)
        
        if success:
            return True, f"Updated {updated_count} device(s)"
        else:
            return False, "Failed to save registry"


def remove_device(device_id: str) -> bool:
    """Remove a device from the registry.
    
    Args:
        device_id: Device IP or serial number
        
    Returns:
        True if removal was successful, False otherwise
    """
    if not device_id or not isinstance(device_id, str):
        return False
    
    with _registry_lock:
        registry = load_device_registry()
        
        if device_id not in registry:
            return True  # Already removed
        
        del registry[device_id]
        return save_device_registry(registry)


def get_registry_stats() -> dict:
    """Get statistics about the device registry.
    
    Returns:
        Dictionary with registry statistics
    """
    registry = load_device_registry()
    
    total = len(registry)
    with_alias = sum(1 for entry in registry.values() if entry.get('alias'))
    without_alias = total - with_alias
    
    # Check for devices seen in last 24 hours
    now = datetime.now()
    recent = 0
    
    for entry in registry.values():
        last_seen = entry.get('last_seen', '')
        if last_seen:
            try:
                last_seen_dt = datetime.strptime(last_seen, '%Y-%m-%d %H:%M:%S')
                hours_ago = (now - last_seen_dt).total_seconds() / 3600
                if hours_ago <= 24:
                    recent += 1
            except Exception:
                pass
    
    return {
        'total_devices': total,
        'with_alias': with_alias,
        'without_alias': without_alias,
        'recent_24h': recent
    }


def validate_registry() -> List[str]:
    """Validate the registry and return any warnings.
    
    Returns:
        List of warning messages
    """
    warnings = []
    registry = load_device_registry()
    
    # Check for duplicate aliases
    aliases = {}
    for device_id, entry in registry.items():
        alias = entry.get('alias', '').strip()
        if alias:
            if alias in aliases:
                warnings.append(f"Duplicate alias '{alias}' for devices {aliases[alias]} and {device_id}")
            else:
                aliases[alias] = device_id
    
    # Check for invalid device IDs
    for device_id in registry.keys():
        if not device_id or len(device_id) < 3:
            warnings.append(f"Invalid device ID: '{device_id}'")
    
    return warnings


# Initialization log
print("[DeviceRegistry] Module loaded - device alias management ready", flush=True)
