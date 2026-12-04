"""
Advanced Caching Manager
Multi-level caching with TTL and invalidation strategies
"""
import time
import threading
import functools
from typing import Any, Callable, Optional, Dict
from collections import OrderedDict


class LRUCache:
    """Thread-safe LRU (Least Recently Used) Cache with TTL."""
    
    def __init__(self, max_size: int = 1000, default_ttl: int = 300):
        """
        Initialize LRU cache.
        
        Args:
            max_size: Maximum number of items to cache
            default_ttl: Default time-to-live in seconds
        """
        self.max_size = max_size
        self.default_ttl = default_ttl
        self.cache = OrderedDict()
        self.timestamps = {}
        self.hits = 0
        self.misses = 0
        self.lock = threading.Lock()
    
    def get(self, key: str) -> Optional[Any]:
        """
        Get value from cache.
        
        Args:
            key: Cache key
            
        Returns:
            Cached value or None if not found/expired
        """
        with self.lock:
            if key not in self.cache:
                self.misses += 1
                return None
            
            # Check if expired
            if self._is_expired(key):
                del self.cache[key]
                del self.timestamps[key]
                self.misses += 1
                return None
            
            # Move to end (most recently used)
            self.cache.move_to_end(key)
            self.hits += 1
            return self.cache[key]
    
    def set(self, key: str, value: Any, ttl: Optional[int] = None):
        """
        Set value in cache.
        
        Args:
            key: Cache key
            value: Value to cache
            ttl: Optional time-to-live in seconds
        """
        with self.lock:
            if key in self.cache:
                del self.cache[key]
            
            self.cache[key] = value
            self.cache.move_to_end(key)
            self.timestamps[key] = (time.time(), ttl or self.default_ttl)
            
            # Evict oldest if over max size
            if len(self.cache) > self.max_size:
                oldest = next(iter(self.cache))
                del self.cache[oldest]
                del self.timestamps[oldest]
    
    def delete(self, key: str):
        """Delete key from cache."""
        with self.lock:
            if key in self.cache:
                del self.cache[key]
                del self.timestamps[key]
    
    def clear(self):
        """Clear all cached items."""
        with self.lock:
            self.cache.clear()
            self.timestamps.clear()
            self.hits = 0
            self.misses = 0
    
    def _is_expired(self, key: str) -> bool:
        """Check if cached item is expired."""
        if key not in self.timestamps:
            return True
        
        timestamp, ttl = self.timestamps[key]
        return time.time() - timestamp > ttl
    
    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        with self.lock:
            total = self.hits + self.misses
            hit_rate = (self.hits / total * 100) if total > 0 else 0
            
            return {
                'size': len(self.cache),
                'max_size': self.max_size,
                'hits': self.hits,
                'misses': self.misses,
                'hit_rate': hit_rate,
                'usage_percent': len(self.cache) / self.max_size * 100
            }
    
    def cleanup_expired(self) -> int:
        """Remove expired items from cache."""
        with self.lock:
            expired_keys = [
                key for key in self.cache.keys()
                if self._is_expired(key)
            ]
            
            for key in expired_keys:
                del self.cache[key]
                del self.timestamps[key]
            
            return len(expired_keys)


class CacheManager:
    """
    Multi-level cache manager.
    
    Provides different caches for different data types:
    - Config cache: Long TTL, small size
    - Query cache: Medium TTL, medium size
    - Session cache: Short TTL, medium size
    """
    
    def __init__(self):
        """Initialize cache manager with multiple cache levels."""
        self.config_cache = LRUCache(max_size=100, default_ttl=3600)  # 1 hour
        self.query_cache = LRUCache(max_size=500, default_ttl=300)   # 5 minutes
        self.session_cache = LRUCache(max_size=200, default_ttl=60)  # 1 minute
        self.lock = threading.Lock()
        
        # Start cleanup thread
        self._start_cleanup_thread()
    
    def _start_cleanup_thread(self):
        """Start background thread to clean up expired items."""
        def cleanup_loop():
            while True:
                time.sleep(60)  # Run every minute
                try:
                    config_expired = self.config_cache.cleanup_expired()
                    query_expired = self.query_cache.cleanup_expired()
                    session_expired = self.session_cache.cleanup_expired()
                    
                    total_expired = config_expired + query_expired + session_expired
                    if total_expired > 0:
                        print(f"🧹 Cache cleanup: {total_expired} expired items removed", flush=True)
                except Exception as e:
                    print(f"⚠️ Cache cleanup error: {e}", flush=True)
        
        cleanup_thread = threading.Thread(target=cleanup_loop, daemon=True)
        cleanup_thread.start()
    
    def cache_config(self, key: str = None, ttl: int = 3600):
        """
        Decorator to cache config values.
        
        Usage:
            @cache_manager.cache_config("my_config")
            def get_config():
                return expensive_config_load()
        """
        def decorator(func: Callable) -> Callable:
            cache_key = key or f"config:{func.__name__}"
            
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                # Check cache
                cached = self.config_cache.get(cache_key)
                if cached is not None:
                    return cached
                
                # Compute and cache
                result = func(*args, **kwargs)
                self.config_cache.set(cache_key, result, ttl)
                return result
            
            # Add cache control methods
            wrapper.cache_key = cache_key
            wrapper.invalidate = lambda: self.config_cache.delete(cache_key)
            
            return wrapper
        return decorator
    
    def cache_query(self, key: str = None, ttl: int = 300):
        """
        Decorator to cache query results.
        
        Usage:
            @cache_manager.cache_query("user_list")
            def get_users():
                return db.query_users()
        """
        def decorator(func: Callable) -> Callable:
            cache_key = key or f"query:{func.__name__}"
            
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                # Build cache key with args
                full_key = f"{cache_key}:{str(args)}:{str(kwargs)}"
                
                # Check cache
                cached = self.query_cache.get(full_key)
                if cached is not None:
                    return cached
                
                # Compute and cache
                result = func(*args, **kwargs)
                self.query_cache.set(full_key, result, ttl)
                return result
            
            # Add cache control methods
            wrapper.cache_key = cache_key
            wrapper.invalidate = lambda: self.invalidate_pattern(cache_key)
            
            return wrapper
        return decorator
    
    def cache_session(self, key: str = None, ttl: int = 60):
        """
        Decorator to cache session data.
        
        Usage:
            @cache_manager.cache_session("user_session")
            def get_session_data(user_id):
                return expensive_session_lookup(user_id)
        """
        def decorator(func: Callable) -> Callable:
            cache_key = key or f"session:{func.__name__}"
            
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                # Build cache key with args
                full_key = f"{cache_key}:{str(args)}"
                
                # Check cache
                cached = self.session_cache.get(full_key)
                if cached is not None:
                    return cached
                
                # Compute and cache
                result = func(*args, **kwargs)
                self.session_cache.set(full_key, result, ttl)
                return result
            
            return wrapper
        return decorator
    
    def invalidate_pattern(self, pattern: str):
        """Invalidate all cache keys matching pattern."""
        for cache in [self.config_cache, self.query_cache, self.session_cache]:
            with cache.lock:
                keys_to_delete = [
                    key for key in cache.cache.keys()
                    if pattern in key
                ]
                for key in keys_to_delete:
                    cache.delete(key)
    
    def clear_all(self):
        """Clear all caches."""
        self.config_cache.clear()
        self.query_cache.clear()
        self.session_cache.clear()
        print("✅ All caches cleared", flush=True)
    
    def get_stats(self) -> Dict[str, Any]:
        """Get statistics for all caches."""
        return {
            'config_cache': self.config_cache.get_stats(),
            'query_cache': self.query_cache.get_stats(),
            'session_cache': self.session_cache.get_stats(),
            'total_hits': (
                self.config_cache.hits + 
                self.query_cache.hits + 
                self.session_cache.hits
            ),
            'total_misses': (
                self.config_cache.misses + 
                self.query_cache.misses + 
                self.session_cache.misses
            )
        }
    
    def get_report(self) -> str:
        """Generate cache performance report."""
        stats = self.get_stats()
        
        report = []
        report.append("=" * 60)
        report.append("CACHE PERFORMANCE REPORT")
        report.append("=" * 60)
        
        total_hits = stats['total_hits']
        total_misses = stats['total_misses']
        total_requests = total_hits + total_misses
        
        if total_requests > 0:
            overall_hit_rate = total_hits / total_requests * 100
            report.append(f"\nOverall: {total_requests} requests, {overall_hit_rate:.1f}% hit rate")
        
        for cache_name in ['config_cache', 'query_cache', 'session_cache']:
            cache_stats = stats[cache_name]
            report.append(f"\n{cache_name.replace('_', ' ').title()}:")
            report.append(f"  Size: {cache_stats['size']}/{cache_stats['max_size']} ({cache_stats['usage_percent']:.1f}%)")
            report.append(f"  Hit Rate: {cache_stats['hit_rate']:.1f}%")
            report.append(f"  Hits: {cache_stats['hits']}, Misses: {cache_stats['misses']}")
        
        report.append("=" * 60)
        
        return "\n".join(report)


# Global cache manager instance
_cache_manager = None
_cache_lock = threading.Lock()


def get_cache_manager() -> CacheManager:
    """Get global cache manager instance."""
    global _cache_manager
    if _cache_manager is None:
        with _cache_lock:
            if _cache_manager is None:
                _cache_manager = CacheManager()
    return _cache_manager
