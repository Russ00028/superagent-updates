"""
Transaction Database Module
High-performance SQLite-based transaction storage with connection pooling
"""
import sqlite3
import threading
import os
from typing import List, Dict, Optional, Tuple
from contextlib import contextmanager
from datetime import datetime


class TransactionDB:
    """Thread-safe SQLite database for withdrawal transactions."""
    
    def __init__(self, db_path: str = None):
        """Initialize database connection.
        
        Args:
            db_path: Path to SQLite database file
        """
        if db_path is None:
            from core.config import get_base_path
            base_path = get_base_path()
            db_path = os.path.join(base_path, 'config', 'transactions.db')
        
        db_dir = os.path.dirname(os.path.abspath(db_path))
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.db_path = db_path
        self._local = threading.local()
        self._lock = threading.Lock()
        
        # Initialize database schema
        self._init_database()
    
    def _get_connection(self) -> sqlite3.Connection:
        """Get thread-local database connection."""
        if not hasattr(self._local, 'connection'):
            self._local.connection = sqlite3.connect(
                self.db_path,
                timeout=30.0
            )
            self._local.connection.row_factory = sqlite3.Row
            # Enable WAL mode for better concurrency
            self._local.connection.execute('PRAGMA journal_mode=WAL')
            self._local.connection.execute('PRAGMA synchronous=NORMAL')
            self._local.connection.execute('PRAGMA cache_size=10000')
        return self._local.connection
    
    @contextmanager
    def _get_cursor(self):
        """Context manager for database cursor."""
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            yield cursor
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()
    
    def _init_database(self):
        """Initialize database schema with indexes."""
        with self._lock:
            with self._get_cursor() as cursor:
                # Main transactions table
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS transactions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        no TEXT,
                        ticket_id TEXT UNIQUE NOT NULL,
                        website TEXT,
                        username TEXT,
                        bank TEXT,
                        account_number TEXT,
                        account_name TEXT,
                        currency TEXT,
                        wallet TEXT,
                        amount TEXT,
                        created_time TEXT,
                        status TEXT,
                        processed_time TEXT,
                        admin TEXT,
                        notes TEXT,
                        remark TEXT,
                        collection_time TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                ''')
                
                # Create indexes for fast queries
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_ticket_id 
                    ON transactions(ticket_id)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_status 
                    ON transactions(status)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_website 
                    ON transactions(website)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_created_time 
                    ON transactions(created_time)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_status_created 
                    ON transactions(status, created_time)
                ''')
                
                # Additional composite indexes for common queries
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_website_status 
                    ON transactions(website, status)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_bank_status 
                    ON transactions(bank, status)
                ''')
                
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_updated_at 
                    ON transactions(updated_at DESC)
                ''')
                
                # Analyze tables for query optimizer
                cursor.execute('ANALYZE transactions')
                
                print(f"✅ Database initialized with optimized indexes: {self.db_path}", flush=True)
    
    def insert_transaction(self, transaction: List[str]) -> bool:
        """Insert a new transaction.
        
        Args:
            transaction: List of 17 values matching the schema
            
        Returns:
            True if successful, False otherwise
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('''
                    INSERT OR REPLACE INTO transactions (
                        no, ticket_id, website, username, bank,
                        account_number, account_name, currency, wallet, amount,
                        created_time, status, processed_time, admin, notes,
                        remark, collection_time, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''', tuple(transaction))
            return True
        except Exception as e:
            print(f"❌ Failed to insert transaction: {e}", flush=True)
            return False
    
    def insert_transactions_batch(self, transactions: List[List[str]]) -> int:
        """Insert multiple transactions in a batch.
        
        Args:
            transactions: List of transaction lists
            
        Returns:
            Number of transactions inserted
        """
        try:
            with self._get_cursor() as cursor:
                data = [tuple(t) for t in transactions]
                cursor.executemany('''
                    INSERT OR REPLACE INTO transactions (
                        no, ticket_id, website, username, bank,
                        account_number, account_name, currency, wallet, amount,
                        created_time, status, processed_time, admin, notes,
                        remark, collection_time, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''', data)
            return len(transactions)
        except Exception as e:
            print(f"❌ Failed to insert batch: {e}", flush=True)
            return 0
    
    def get_all_transactions(self) -> List[List[str]]:
        """Get all transactions.
        
        Returns:
            List of transaction lists
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('''
                    SELECT no, ticket_id, website, username, bank,
                           account_number, account_name, currency, wallet, amount,
                           created_time, status, processed_time, admin, notes,
                           remark, collection_time
                    FROM transactions
                    ORDER BY created_time DESC
                ''')
                rows = cursor.fetchall()
                return [[str(val) if val is not None else '' for val in row] for row in rows]
        except Exception as e:
            print(f"❌ Failed to get transactions: {e}", flush=True)
            return []
    
    def get_transaction_by_ticket(self, ticket_id: str) -> Optional[List[str]]:
        """Get transaction by ticket ID.
        
        Args:
            ticket_id: Ticket ID to search for
            
        Returns:
            Transaction list or None if not found
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('''
                    SELECT no, ticket_id, website, username, bank,
                           account_number, account_name, currency, wallet, amount,
                           created_time, status, processed_time, admin, notes,
                           remark, collection_time
                    FROM transactions
                    WHERE ticket_id = ?
                ''', (ticket_id,))
                row = cursor.fetchone()
                if row:
                    return [str(val) if val is not None else '' for val in row]
                return None
        except Exception as e:
            print(f"❌ Failed to get transaction {ticket_id}: {e}", flush=True)
            return None
    
    def update_transaction_status(self, ticket_id: str, status: str) -> bool:
        """Update transaction status.
        
        Args:
            ticket_id: Ticket ID to update
            status: New status
            
        Returns:
            True if successful
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('''
                    UPDATE transactions
                    SET status = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE ticket_id = ?
                ''', (status, ticket_id))
            return True
        except Exception as e:
            print(f"❌ Failed to update status: {e}", flush=True)
            return False
    
    def delete_transaction(self, ticket_id: str) -> bool:
        """Delete transaction by ticket ID.
        
        Args:
            ticket_id: Ticket ID to delete
            
        Returns:
            True if successful
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('DELETE FROM transactions WHERE ticket_id = ?', (ticket_id,))
            return True
        except Exception as e:
            print(f"❌ Failed to delete transaction: {e}", flush=True)
            return False
    
    def delete_transactions_batch(self, ticket_ids: List[str]) -> int:
        """Delete multiple transactions.
        
        Args:
            ticket_ids: List of ticket IDs to delete
            
        Returns:
            Number of transactions deleted
        """
        try:
            with self._get_cursor() as cursor:
                placeholders = ','.join('?' * len(ticket_ids))
                cursor.execute(f'DELETE FROM transactions WHERE ticket_id IN ({placeholders})', ticket_ids)
                return cursor.rowcount
        except Exception as e:
            print(f"❌ Failed to delete batch: {e}", flush=True)
            return 0
    
    def get_transaction_count(self) -> int:
        """Get total transaction count.
        
        Returns:
            Number of transactions
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('SELECT COUNT(*) FROM transactions')
                return cursor.fetchone()[0]
        except Exception as e:
            print(f"❌ Failed to get count: {e}", flush=True)
            return 0
    
    def get_transactions_by_status(self, status: str) -> List[List[str]]:
        """Get transactions by status.
        
        Args:
            status: Status to filter by
            
        Returns:
            List of transaction lists
        """
        try:
            with self._get_cursor() as cursor:
                cursor.execute('''
                    SELECT no, ticket_id, website, username, bank,
                           account_number, account_name, currency, wallet, amount,
                           created_time, status, processed_time, admin, notes,
                           remark, collection_time
                    FROM transactions
                    WHERE status = ?
                    ORDER BY created_time DESC
                ''', (status,))
                rows = cursor.fetchall()
                return [[str(val) if val is not None else '' for val in row] for row in rows]
        except Exception as e:
            print(f"❌ Failed to get transactions by status: {e}", flush=True)
            return []
    
    def archive_old_transactions(self, days_old: int) -> Tuple[int, List[List[str]]]:
        """Get old terminal transactions for archiving.
        
        Args:
            days_old: Number of days old
            
        Returns:
            Tuple of (count, transactions list)
        """
        try:
            terminal_statuses = ['completed', 'rejected', 'cancelled', 'failed']
            date_threshold = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            date_threshold = date_threshold.replace(day=date_threshold.day - days_old)
            date_str = date_threshold.strftime('%Y-%m-%d')
            
            with self._get_cursor() as cursor:
                placeholders = ','.join('?' * len(terminal_statuses))
                cursor.execute(f'''
                    SELECT no, ticket_id, website, username, bank,
                           account_number, account_name, currency, wallet, amount,
                           created_time, status, processed_time, admin, notes,
                           remark, collection_time
                    FROM transactions
                    WHERE status IN ({placeholders})
                      AND created_time < ?
                    ORDER BY created_time
                ''', terminal_statuses + [date_str])
                rows = cursor.fetchall()
                result = [[str(val) if val is not None else '' for val in row] for row in rows]
                return len(result), result
        except Exception as e:
            print(f"❌ Failed to get old transactions: {e}", flush=True)
            return 0, []
    
    def vacuum(self):
        """Optimize database by reclaiming space."""
        try:
            conn = self._get_connection()
            conn.execute('VACUUM')
            print("✅ Database optimized (VACUUM completed)", flush=True)
        except Exception as e:
            print(f"❌ Failed to vacuum database: {e}", flush=True)
    
    def close(self):
        """Close database connection."""
        if hasattr(self._local, 'connection'):
            self._local.connection.close()
            del self._local.connection


# Singleton instance
_db_instance = None
_db_lock = threading.Lock()


def get_transaction_db(db_path: str = None) -> TransactionDB:
    """Get singleton database instance.
    
    Args:
        db_path: Optional database path
        
    Returns:
        TransactionDB instance
    """
    global _db_instance
    if _db_instance is None:
        with _db_lock:
            if _db_instance is None:
                _db_instance = TransactionDB(db_path)
    return _db_instance
