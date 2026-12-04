"""
Database Adapter
Provides a drop-in replacement for CSV operations with SQLite backend
"""
from typing import List, Set
import threading


class DatabaseAdapter:
    """Adapter that mimics the CSV-based all_data list interface."""
    
    def __init__(self, db):
        """Initialize adapter with database instance.
        
        Args:
            db: TransactionDB instance
        """
        self.db = db
        self._cache = []
        self._cache_lock = threading.Lock()
        self._dirty = True
    
    def _refresh_cache(self):
        """Refresh cache from database."""
        if self._dirty:
            with self._cache_lock:
                if self._dirty:
                    self._cache = self.db.get_all_transactions()
                    self._dirty = False
    
    def get_all(self) -> List[List[str]]:
        """Get all transactions (list interface).
        
        Returns:
            List of transaction lists
        """
        self._refresh_cache()
        return self._cache.copy()
    
    def append(self, transaction: List[str]):
        """Add a transaction (list interface)."""
        self.db.insert_transaction(transaction)
        self._dirty = True

    def extend(self, transactions):
        """Add multiple transactions; matches the list interface used by callers."""
        batch = list(transactions or [])
        if not batch:
            return
        if hasattr(self.db, "insert_transactions_batch"):
            self.db.insert_transactions_batch(batch)
        else:
            for transaction in batch:
                self.db.insert_transaction(transaction)
        self._dirty = True
    
    def remove(self, transaction: List[str]):
        """Remove a transaction (list interface).
        
        Args:
            transaction: Transaction list to remove
        """
        if len(transaction) > 1:
            ticket_id = transaction[1]  # Ticket ID is at index 1
            self.db.delete_transaction(ticket_id)
            self._dirty = True
    
    def clear(self):
        """Clear all transactions."""
        # Not recommended, but provided for compatibility
        pass
    
    def __len__(self) -> int:
        """Get transaction count."""
        return self.db.get_transaction_count()
    
    def __iter__(self):
        """Iterate over transactions."""
        self._refresh_cache()
        return iter(self._cache)
    
    def __getitem__(self, index):
        """Get transaction by index."""
        self._refresh_cache()
        return self._cache[index]
    
    def __setitem__(self, index, value):
        """Set transaction by index (updates database)."""
        self._refresh_cache()
        if 0 <= index < len(self._cache):
            old_transaction = self._cache[index]
            if len(old_transaction) > 1 and len(value) > 1:
                # Update transaction
                self.db.insert_transaction(value)  # INSERT OR REPLACE
                self._dirty = True


def create_db_adapter(db):
    """Create database adapter instance.
    
    Args:
        db: TransactionDB instance
        
    Returns:
        DatabaseAdapter instance
    """
    return DatabaseAdapter(db)
