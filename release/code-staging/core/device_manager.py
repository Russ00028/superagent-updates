"""
Device Lock Coordination
Manages device availability and prevents conflicts between WD Agent and server
"""
import os
import json
import datetime
from typing import Optional
from utils.file_ops import atomic_write_json


class DeviceManager:
    """Manages device locks for coordinating access between processes."""
    
    def __init__(self, base_path: str):
        """Initialize device manager.
        
        Args:
            base_path: Base directory containing device_locks.json
        """
        self.lock_file = os.path.join(base_path, 'device_locks.json')
        self.stale_timeout = 45  # seconds - matches wd_agent threshold
    
    def check_device_available(self, device_ip: str) -> bool:
        """Check if device is available (not locked).
        
        Args:
            device_ip: IP address of device
            
        Returns:
            True if device is available, False if busy
        """
        if not device_ip:
            return True
        
        try:
            if not os.path.exists(self.lock_file):
                return True
            
            try:
                with open(self.lock_file, 'r', encoding='utf-8') as f:
                    locks = json.load(f)
            except (json.JSONDecodeError, ValueError) as e:
                print(f"⚠️ Corrupted lock file, resetting: {e}", flush=True)
                locks = {}
            
            if device_ip not in locks:
                return True
            
            lock_data = locks[device_ip]
            
            if not lock_data.get('busy'):
                return True
            
            # Check if lock is stale
            ts_str = lock_data.get('timestamp', '')
            if ts_str:
                try:
                    lock_time = datetime.datetime.fromisoformat(ts_str)
                    age_secs = (datetime.datetime.now() - lock_time).total_seconds()
                    
                    if age_secs > self.stale_timeout:
                        print(
                            f"⚠️ Lock for {device_ip} stale for {int(age_secs)}s — "
                            f"treating as crashed, force-releasing", 
                            flush=True
                        )
                        return True  # Stale lock - treat as available
                except (ValueError, AttributeError):
                    pass
            
            return False  # Device is locked
            
        except Exception as e:
            # Fail safe: assume busy on read error
            print(f"⚠️ check_device_available read failed for {device_ip}, assuming busy: {e}", flush=True)
            return False
    
    def mark_device_locked(self, device_ip: str, task_type: str = "server_transaction") -> None:
        """Mark device as locked/busy.
        
        Args:
            device_ip: IP address of device
            task_type: Type of task locking the device
        """
        try:
            locks = {}
            if os.path.exists(self.lock_file):
                try:
                    with open(self.lock_file, 'r', encoding='utf-8') as f:
                        locks = json.load(f)
                except (json.JSONDecodeError, ValueError) as e:
                    print(f"⚠️ Corrupted lock file during mark, resetting: {e}", flush=True)
                    locks = {}
            
            locks[device_ip] = {
                'busy': True,
                'task': task_type,
                'timestamp': datetime.datetime.now().isoformat()
            }
            
            atomic_write_json(self.lock_file, locks)
            
        except Exception as e:
            print(f"⚠️ Failed to mark device locked: {e}", flush=True)
    
    def release_device_lock(self, device_ip: str) -> None:
        """Release device lock.
        
        Args:
            device_ip: IP address of device
        """
        try:
            locks = {}
            if os.path.exists(self.lock_file):
                try:
                    with open(self.lock_file, 'r', encoding='utf-8') as f:
                        locks = json.load(f)
                except (json.JSONDecodeError, ValueError) as e:
                    print(f"⚠️ Corrupted lock file during mark, resetting: {e}", flush=True)
                    locks = {}
            
            if device_ip in locks:
                del locks[device_ip]
                atomic_write_json(self.lock_file, locks)
                
        except Exception as e:
            print(f"⚠️ Failed to release device lock: {e}", flush=True)
    
    def refresh_device_lock(self, device_ip: str, task_type: str = "server_transaction") -> None:
        """Refresh device lock timestamp (heartbeat).
        
        Args:
            device_ip: IP address of device
            task_type: Type of task
        """
        self.mark_device_locked(device_ip, task_type)


# Singleton instance
_device_manager: Optional[DeviceManager] = None


def get_device_manager(base_path: str = None) -> DeviceManager:
    """Get or create device manager singleton.
    
    Args:
        base_path: Base directory path
        
    Returns:
        DeviceManager instance
    """
    global _device_manager
    
    if _device_manager is None:
        if base_path is None:
            from core.config import get_base_path
            base_path = get_base_path()
        _device_manager = DeviceManager(base_path)
    
    return _device_manager


# Convenience functions for backward compatibility
def check_device_lock(device_ip: str) -> bool:
    """Check if device is available.
    
    Args:
        device_ip: IP address
        
    Returns:
        True if available
    """
    return get_device_manager().check_device_available(device_ip)


def mark_device_locked(device_ip: str, task_type: str = "server_transaction") -> None:
    """Mark device as locked.
    
    Args:
        device_ip: IP address
        task_type: Task description
    """
    get_device_manager().mark_device_locked(device_ip, task_type)


def release_device_lock(device_ip: str) -> None:
    """Release device lock.
    
    Args:
        device_ip: IP address
    """
    get_device_manager().release_device_lock(device_ip)
