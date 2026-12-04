"""
Health Check System - Monitors application health
Provides comprehensive health status for monitoring and alerting
"""
import os
import time
import psutil
import sqlite3
from datetime import datetime
from typing import Dict, List, Tuple


class HealthChecker:
    """
    Monitors application health across multiple dimensions.
    
    Checks:
    - Database connectivity
    - File system access
    - Memory usage
    - Disk space
    - Process health
    - Service dependencies
    """
    
    def __init__(self):
        self.last_check_time = 0
        self.health_history = []
        self.max_history = 100
    
    def check_database(self, db_path: str) -> Tuple[bool, str]:
        """
        Check database health.
        
        Returns:
            (is_healthy, message)
        """
        if not db_path or not os.path.exists(db_path):
            return False, f"Database not found: {db_path}"
        
        try:
            conn = sqlite3.connect(db_path, timeout=5)
            cursor = conn.cursor()
            
            # Test query
            cursor.execute("SELECT 1")
            cursor.fetchone()
            
            # Check database size
            size_mb = os.path.getsize(db_path) / (1024 * 1024)
            
            # Check WAL mode
            cursor.execute("PRAGMA journal_mode")
            journal_mode = cursor.fetchone()[0]
            
            conn.close()
            
            return True, f"OK (size: {size_mb:.1f}MB, mode: {journal_mode})"
            
        except sqlite3.Error as e:
            return False, f"Database error: {e}"
        except Exception as e:
            return False, f"Unexpected error: {e}"
    
    def check_file_access(self, paths: List[str]) -> Tuple[bool, str]:
        """
        Check file system access to critical paths.
        
        Returns:
            (is_healthy, message)
        """
        missing = []
        unreadable = []
        
        for path in paths:
            if not os.path.exists(path):
                missing.append(path)
            elif not os.access(path, os.R_OK):
                unreadable.append(path)
        
        if missing:
            return False, f"Missing files: {', '.join(missing)}"
        elif unreadable:
            return False, f"Unreadable files: {', '.join(unreadable)}"
        else:
            return True, f"All {len(paths)} files accessible"
    
    def check_memory_usage(self, warn_percent: int = 80, critical_percent: int = 90) -> Tuple[bool, str]:
        """
        Check system memory usage.
        
        Returns:
            (is_healthy, message)
        """
        try:
            memory = psutil.virtual_memory()
            percent_used = memory.percent
            
            if percent_used >= critical_percent:
                return False, f"CRITICAL: {percent_used:.1f}% memory used ({memory.used / 1024**3:.1f}GB / {memory.total / 1024**3:.1f}GB)"
            elif percent_used >= warn_percent:
                return True, f"WARNING: {percent_used:.1f}% memory used ({memory.used / 1024**3:.1f}GB / {memory.total / 1024**3:.1f}GB)"
            else:
                return True, f"OK: {percent_used:.1f}% memory used ({memory.used / 1024**3:.1f}GB / {memory.total / 1024**3:.1f}GB)"
                
        except Exception as e:
            return False, f"Memory check failed: {e}"
    
    def check_disk_space(self, path: str = ".", warn_gb: int = 5, critical_gb: int = 1) -> Tuple[bool, str]:
        """
        Check available disk space.
        
        Returns:
            (is_healthy, message)
        """
        try:
            usage = psutil.disk_usage(path)
            free_gb = usage.free / (1024**3)
            percent_used = usage.percent
            
            if free_gb < critical_gb:
                return False, f"CRITICAL: Only {free_gb:.1f}GB free ({percent_used:.1f}% used)"
            elif free_gb < warn_gb:
                return True, f"WARNING: Only {free_gb:.1f}GB free ({percent_used:.1f}% used)"
            else:
                return True, f"OK: {free_gb:.1f}GB free ({percent_used:.1f}% used)"
                
        except Exception as e:
            return False, f"Disk check failed: {e}"
    
    def check_process_health(self) -> Tuple[bool, str]:
        """
        Check current process health.
        
        Returns:
            (is_healthy, message)
        """
        try:
            process = psutil.Process()
            
            # Memory usage of this process
            memory_mb = process.memory_info().rss / (1024 * 1024)
            
            # CPU usage
            cpu_percent = process.cpu_percent(interval=0.1)
            
            # Thread count
            num_threads = process.num_threads()
            
            # Check for issues
            issues = []
            if memory_mb > 1024:  # Over 1GB
                issues.append(f"high memory: {memory_mb:.0f}MB")
            if cpu_percent > 80:
                issues.append(f"high CPU: {cpu_percent:.1f}%")
            if num_threads > 100:
                issues.append(f"many threads: {num_threads}")
            
            if issues:
                return True, f"WARNING: {', '.join(issues)}"
            else:
                return True, f"OK (mem: {memory_mb:.0f}MB, CPU: {cpu_percent:.1f}%, threads: {num_threads})"
                
        except Exception as e:
            return False, f"Process check failed: {e}"
    
    def check_encryption_key(self, key_path: str = 'auth_data/encryption.key') -> Tuple[bool, str]:
        """
        Check if encryption key exists and is accessible.
        
        Returns:
            (is_healthy, message)
        """
        if not os.path.exists(key_path):
            return False, "Encryption key not found - CRITICAL!"
        
        try:
            with open(key_path, 'rb') as f:
                key_data = f.read()
            
            if len(key_data) < 32:
                return False, "Encryption key too short - corrupted?"
            
            return True, f"OK (key size: {len(key_data)} bytes)"
            
        except Exception as e:
            return False, f"Cannot read encryption key: {e}"
    
    def check_backup_system(self, backup_dir: str = 'backup') -> Tuple[bool, str]:
        """
        Check backup system health.
        
        Returns:
            (is_healthy, message)
        """
        if not os.path.exists(backup_dir):
            return False, "Backup directory not found"
        
        try:
            # Count backups
            backup_files = [f for f in os.listdir(backup_dir) 
                           if f.endswith('.db') or f.endswith('.backup')]
            
            if not backup_files:
                return False, "No backups found - backup system may not be running"
            
            # Check latest backup age
            latest_mtime = max(os.path.getmtime(os.path.join(backup_dir, f)) 
                              for f in backup_files)
            age_hours = (time.time() - latest_mtime) / 3600
            
            if age_hours > 24:
                return True, f"WARNING: Latest backup is {age_hours:.1f} hours old"
            else:
                return True, f"OK ({len(backup_files)} backups, latest: {age_hours:.1f}h ago)"
                
        except Exception as e:
            return False, f"Backup check failed: {e}"
    
    def perform_full_check(self, config: dict = None) -> Dict:
        """
        Perform comprehensive health check.
        
        Args:
            config: Optional configuration with paths to check
            
        Returns:
            Dictionary with health status
        """
        if config is None:
            config = {}
        
        result = {
            'timestamp': datetime.now().isoformat(),
            'overall_healthy': True,
            'checks': {},
            'warnings': [],
            'errors': []
        }
        
        # Database check
        db_path = config.get('database_path', 'data/transactions.db')
        if os.path.exists(db_path):
            is_healthy, msg = self.check_database(db_path)
            result['checks']['database'] = {'healthy': is_healthy, 'message': msg}
            if not is_healthy:
                result['overall_healthy'] = False
                result['errors'].append(f"Database: {msg}")
        
        # File access check
        critical_files = config.get('critical_files', [
            'phone_ips.json',
            'sheet_config.json',
            'bot_config.json'
        ])
        existing_files = [f for f in critical_files if os.path.exists(f)]
        if existing_files:
            is_healthy, msg = self.check_file_access(existing_files)
            result['checks']['file_access'] = {'healthy': is_healthy, 'message': msg}
            if not is_healthy:
                result['overall_healthy'] = False
                result['errors'].append(f"File access: {msg}")
        
        # Memory check
        is_healthy, msg = self.check_memory_usage()
        result['checks']['memory'] = {'healthy': is_healthy, 'message': msg}
        if not is_healthy:
            result['overall_healthy'] = False
            result['errors'].append(f"Memory: {msg}")
        elif 'WARNING' in msg:
            result['warnings'].append(f"Memory: {msg}")
        
        # Disk space check
        is_healthy, msg = self.check_disk_space()
        result['checks']['disk_space'] = {'healthy': is_healthy, 'message': msg}
        if not is_healthy:
            result['overall_healthy'] = False
            result['errors'].append(f"Disk: {msg}")
        elif 'WARNING' in msg:
            result['warnings'].append(f"Disk: {msg}")
        
        # Process health check
        is_healthy, msg = self.check_process_health()
        result['checks']['process'] = {'healthy': is_healthy, 'message': msg}
        if not is_healthy:
            result['overall_healthy'] = False
            result['errors'].append(f"Process: {msg}")
        elif 'WARNING' in msg:
            result['warnings'].append(f"Process: {msg}")
        
        # Encryption key check
        is_healthy, msg = self.check_encryption_key()
        result['checks']['encryption_key'] = {'healthy': is_healthy, 'message': msg}
        if not is_healthy:
            result['overall_healthy'] = False
            result['errors'].append(f"Encryption key: {msg}")
        
        # Backup system check
        is_healthy, msg = self.check_backup_system()
        result['checks']['backup_system'] = {'healthy': is_healthy, 'message': msg}
        if not is_healthy:
            result['warnings'].append(f"Backup system: {msg}")
        elif 'WARNING' in msg:
            result['warnings'].append(f"Backup: {msg}")
        
        # Update history
        self.health_history.append({
            'timestamp': result['timestamp'],
            'overall_healthy': result['overall_healthy'],
            'error_count': len(result['errors']),
            'warning_count': len(result['warnings'])
        })
        
        # Keep only recent history
        if len(self.health_history) > self.max_history:
            self.health_history = self.health_history[-self.max_history:]
        
        self.last_check_time = time.time()
        
        return result
    
    def get_health_summary(self) -> str:
        """Get human-readable health summary."""
        if not self.health_history:
            return "No health checks performed yet"
        
        latest = self.health_history[-1]
        
        if latest['overall_healthy']:
            status = "✅ HEALTHY"
        else:
            status = "❌ UNHEALTHY"
        
        errors = latest['error_count']
        warnings = latest['warning_count']
        
        return f"{status} - {errors} errors, {warnings} warnings (checked: {latest['timestamp']})"


# Global health checker instance
_health_checker = None


def get_health_checker():
    """Get global health checker instance."""
    global _health_checker
    if _health_checker is None:
        _health_checker = HealthChecker()
    return _health_checker
