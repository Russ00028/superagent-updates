"""
Automated Backup Manager - Ensures data safety
Handles database backups, config backups, and retention policies
"""
import os
import shutil
import sqlite3
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
import threading


class BackupManager:
    """
    Manages automated backups of database and critical config files.
    
    Features:
    - Automatic SQLite database backups
    - Config file versioning
    - Retention policy (keeps last N backups)
    - Integrity verification
    - Background backup thread
    """
    
    def __init__(self, backup_dir='backup', retention_days=7, auto_backup_interval=21600):
        """
        Initialize backup manager.
        
        Args:
            backup_dir: Directory to store backups
            retention_days: How many days to keep old backups
            auto_backup_interval: Seconds between auto backups (default: 6 hours)
        """
        self.backup_dir = backup_dir
        self.retention_days = retention_days
        self.auto_backup_interval = auto_backup_interval
        self.backup_thread = None
        self.stop_event = threading.Event()
        
        # Create backup directory
        os.makedirs(self.backup_dir, exist_ok=True)
        
        # Track last backup time
        self.last_backup_time = 0
    
    def backup_database(self, db_path: str, backup_name: str = None) -> str:
        """
        Create a backup of SQLite database using VACUUM INTO.
        
        Args:
            db_path: Path to the database file
            backup_name: Optional custom backup name
            
        Returns:
            Path to backup file
        """
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"Database not found: {db_path}")
        
        # Generate backup filename
        if backup_name is None:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            db_basename = os.path.basename(db_path).replace('.db', '')
            backup_name = f"{db_basename}_{timestamp}.db"
        
        backup_path = os.path.join(self.backup_dir, backup_name)
        
        try:
            # Use SQLite VACUUM INTO for consistent backup
            conn = sqlite3.connect(db_path)
            conn.execute(f"VACUUM INTO '{backup_path}'")
            conn.close()
            
            # Verify backup
            if os.path.exists(backup_path) and os.path.getsize(backup_path) > 0:
                print(f"✅ Database backup created: {backup_path}")
                return backup_path
            else:
                raise Exception("Backup file empty or not created")
                
        except sqlite3.OperationalError:
            # Fallback to file copy if VACUUM INTO not supported
            shutil.copy2(db_path, backup_path)
            print(f"✅ Database backup created (copy): {backup_path}")
            return backup_path
    
    def backup_config_file(self, config_path: str, backup_name: str = None) -> str:
        """
        Backup a configuration file.
        
        Args:
            config_path: Path to config file
            backup_name: Optional custom backup name
            
        Returns:
            Path to backup file
        """
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        # Generate backup filename
        if backup_name is None:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            config_basename = os.path.basename(config_path)
            backup_name = f"{config_basename}.{timestamp}.backup"
        
        backup_path = os.path.join(self.backup_dir, backup_name)
        
        # Copy file
        shutil.copy2(config_path, backup_path)
        
        # Verify backup
        if os.path.exists(backup_path):
            print(f"✅ Config backup created: {backup_path}")
            return backup_path
        else:
            raise Exception("Backup file not created")
    
    def backup_all(self, db_paths: list, config_paths: list) -> dict:
        """
        Backup multiple databases and config files.
        
        Args:
            db_paths: List of database file paths
            config_paths: List of config file paths
            
        Returns:
            Dictionary with backup results
        """
        results = {
            'timestamp': datetime.now().isoformat(),
            'databases': {},
            'configs': {},
            'success': True,
            'errors': []
        }
        
        # Backup databases
        for db_path in db_paths:
            try:
                if os.path.exists(db_path):
                    backup_path = self.backup_database(db_path)
                    results['databases'][db_path] = backup_path
            except Exception as e:
                results['success'] = False
                results['errors'].append(f"DB backup failed {db_path}: {e}")
                print(f"❌ Database backup failed {db_path}: {e}")
        
        # Backup configs
        for config_path in config_paths:
            try:
                if os.path.exists(config_path):
                    backup_path = self.backup_config_file(config_path)
                    results['configs'][config_path] = backup_path
            except Exception as e:
                results['success'] = False
                results['errors'].append(f"Config backup failed {config_path}: {e}")
                print(f"❌ Config backup failed {config_path}: {e}")
        
        # Save backup manifest
        self._save_backup_manifest(results)
        
        self.last_backup_time = time.time()
        return results
    
    def cleanup_old_backups(self):
        """Remove backups older than retention_days."""
        cutoff_time = time.time() - (self.retention_days * 86400)
        deleted_count = 0
        
        try:
            for filename in os.listdir(self.backup_dir):
                filepath = os.path.join(self.backup_dir, filename)
                
                # Skip manifest and recent files
                if filename == 'backup_manifest.json':
                    continue
                
                # Check file age
                if os.path.isfile(filepath):
                    file_mtime = os.path.getmtime(filepath)
                    if file_mtime < cutoff_time:
                        os.remove(filepath)
                        deleted_count += 1
                        print(f"🗑️  Deleted old backup: {filename}")
            
            if deleted_count > 0:
                print(f"✅ Cleaned up {deleted_count} old backups")
                
        except Exception as e:
            print(f"⚠️  Backup cleanup error: {e}")
    
    def _save_backup_manifest(self, results: dict):
        """Save backup manifest for tracking."""
        manifest_path = os.path.join(self.backup_dir, 'backup_manifest.json')
        
        try:
            # Load existing manifest
            if os.path.exists(manifest_path):
                with open(manifest_path, 'r') as f:
                    manifest = json.load(f)
            else:
                manifest = {'backups': []}
            
            # Add new backup record
            manifest['backups'].append(results)
            
            # Keep only last 100 records
            manifest['backups'] = manifest['backups'][-100:]
            
            # Save manifest
            with open(manifest_path, 'w') as f:
                json.dump(manifest, f, indent=2)
                
        except Exception as e:
            print(f"⚠️  Manifest save error: {e}")
    
    def restore_database(self, backup_path: str, target_path: str) -> bool:
        """
        Restore database from backup.
        
        Args:
            backup_path: Path to backup file
            target_path: Path to restore to
            
        Returns:
            True if successful
        """
        if not os.path.exists(backup_path):
            raise FileNotFoundError(f"Backup not found: {backup_path}")
        
        try:
            # Create backup of current database
            if os.path.exists(target_path):
                current_backup = f"{target_path}.before_restore"
                shutil.copy2(target_path, current_backup)
                print(f"📦 Current database backed up to: {current_backup}")
            
            # Restore from backup
            shutil.copy2(backup_path, target_path)
            
            # Verify restored database
            conn = sqlite3.connect(target_path)
            conn.execute("SELECT 1")
            conn.close()
            
            print(f"✅ Database restored from: {backup_path}")
            return True
            
        except Exception as e:
            print(f"❌ Restore failed: {e}")
            return False
    
    def get_backup_list(self) -> list:
        """Get list of available backups."""
        backups = []
        
        try:
            for filename in sorted(os.listdir(self.backup_dir), reverse=True):
                if filename == 'backup_manifest.json':
                    continue
                    
                filepath = os.path.join(self.backup_dir, filename)
                if os.path.isfile(filepath):
                    stat = os.stat(filepath)
                    backups.append({
                        'filename': filename,
                        'path': filepath,
                        'size': stat.st_size,
                        'created': datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        'age_days': (time.time() - stat.st_mtime) / 86400
                    })
        except Exception as e:
            print(f"⚠️  Error listing backups: {e}")
        
        return backups
    
    def start_auto_backup(self, db_paths: list, config_paths: list):
        """Start automatic backup thread."""
        if self.backup_thread and self.backup_thread.is_alive():
            print("⚠️  Auto backup already running")
            return
        
        def backup_loop():
            print(f"🔄 Auto backup started (every {self.auto_backup_interval/3600:.1f} hours)")
            
            while not self.stop_event.is_set():
                try:
                    # Perform backup
                    results = self.backup_all(db_paths, config_paths)
                    
                    if results['success']:
                        print(f"✅ Auto backup completed: {len(results['databases'])} DBs, {len(results['configs'])} configs")
                    
                    # Cleanup old backups
                    self.cleanup_old_backups()
                    
                except Exception as e:
                    print(f"❌ Auto backup error: {e}")
                
                # Wait for next backup (check every 60 seconds for stop signal)
                for _ in range(int(self.auto_backup_interval / 60)):
                    if self.stop_event.is_set():
                        break
                    self.stop_event.wait(60)
        
        self.stop_event.clear()
        self.backup_thread = threading.Thread(target=backup_loop, daemon=True)
        self.backup_thread.start()
    
    def stop_auto_backup(self):
        """Stop automatic backup thread."""
        if self.backup_thread and self.backup_thread.is_alive():
            print("🛑 Stopping auto backup...")
            self.stop_event.set()
            self.backup_thread.join(timeout=5)
            print("✅ Auto backup stopped")


# Global backup manager instance
_backup_manager = None


def get_backup_manager():
    """Get global backup manager instance."""
    global _backup_manager
    if _backup_manager is None:
        _backup_manager = BackupManager()
    return _backup_manager
