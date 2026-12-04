"""
Memory Optimization Utilities
Helps reduce memory footprint and prevent memory leaks
"""
import gc
import sys
import weakref
import threading
import psutil
from typing import List, Dict, Any
from datetime import datetime


class MemoryOptimizer:
    """
    Memory optimization and leak detection.
    
    Features:
    - Automatic garbage collection
    - Memory leak detection
    - Large object tracking
    - Memory usage reporting
    """
    
    def __init__(self):
        """Initialize memory optimizer."""
        self.object_registry = weakref.WeakValueDictionary()
        self.memory_history = []
        self.lock = threading.Lock()
        self.gc_threshold = 100 * 1024 * 1024  # 100MB
        self.last_gc_time = datetime.now()
    
    def register_object(self, name: str, obj: Any):
        """Register object for tracking (uses weak reference)."""
        try:
            self.object_registry[name] = obj
        except TypeError:
            # Object doesn't support weak references
            pass
    
    def force_garbage_collection(self) -> Dict[str, int]:
        """
        Force garbage collection and return stats.
        
        Returns:
            Dictionary with collection statistics
        """
        before_memory = psutil.Process().memory_info().rss / (1024 * 1024)
        
        # Force collection of all generations
        collected = {}
        collected['gen0'] = gc.collect(0)
        collected['gen1'] = gc.collect(1)
        collected['gen2'] = gc.collect(2)
        collected['total'] = sum(collected.values())
        
        after_memory = psutil.Process().memory_info().rss / (1024 * 1024)
        collected['freed_mb'] = before_memory - after_memory
        
        self.last_gc_time = datetime.now()
        
        print(f"🧹 GC: Collected {collected['total']} objects, freed {collected['freed_mb']:.1f}MB", flush=True)
        
        return collected
    
    def auto_gc_if_needed(self):
        """Automatically trigger GC if memory usage is high."""
        try:
            process = psutil.Process()
            memory_mb = process.memory_info().rss / (1024 * 1024)
            memory_percent = process.memory_percent()
            
            # Trigger GC if using > 500MB or > 50% of system memory
            if memory_mb > 500 or memory_percent > 50:
                print(f"⚠️ High memory usage: {memory_mb:.0f}MB ({memory_percent:.1f}%)", flush=True)
                self.force_garbage_collection()
                
        except Exception as e:
            print(f"⚠️ Auto GC check failed: {e}", flush=True)
    
    def get_memory_usage(self) -> Dict[str, Any]:
        """
        Get current memory usage statistics.
        
        Returns:
            Dictionary with memory stats
        """
        try:
            process = psutil.Process()
            memory_info = process.memory_info()
            
            return {
                'rss_mb': memory_info.rss / (1024 * 1024),
                'vms_mb': memory_info.vms / (1024 * 1024),
                'percent': process.memory_percent(),
                'available_mb': psutil.virtual_memory().available / (1024 * 1024),
                'total_mb': psutil.virtual_memory().total / (1024 * 1024),
                'gc_stats': {
                    'gen0_count': gc.get_count()[0],
                    'gen1_count': gc.get_count()[1],
                    'gen2_count': gc.get_count()[2],
                    'threshold': gc.get_threshold()
                }
            }
        except Exception as e:
            print(f"⚠️ Memory usage check failed: {e}", flush=True)
            return {}
    
    def take_memory_snapshot(self, label: str = ""):
        """Take a snapshot of current memory usage."""
        usage = self.get_memory_usage()
        
        snapshot = {
            'timestamp': datetime.now().isoformat(),
            'label': label,
            'rss_mb': usage.get('rss_mb', 0),
            'percent': usage.get('percent', 0)
        }
        
        with self.lock:
            self.memory_history.append(snapshot)
            # Keep only last 100 snapshots
            if len(self.memory_history) > 100:
                self.memory_history = self.memory_history[-100:]
    
    def detect_memory_leak(self, threshold_mb: float = 50.0) -> bool:
        """
        Detect potential memory leak by analyzing memory growth.
        
        Args:
            threshold_mb: Memory growth threshold in MB
            
        Returns:
            True if potential leak detected
        """
        with self.lock:
            if len(self.memory_history) < 10:
                return False  # Not enough data
            
            # Check if memory is consistently growing
            recent = self.memory_history[-10:]
            first_usage = recent[0]['rss_mb']
            last_usage = recent[-1]['rss_mb']
            growth = last_usage - first_usage
            
            if growth > threshold_mb:
                print(f"⚠️ POTENTIAL MEMORY LEAK: {growth:.1f}MB growth detected", flush=True)
                return True
            
            return False
    
    def get_large_objects(self, min_size_kb: int = 100, limit: int = 10) -> List[Dict]:
        """
        Find large objects in memory.
        
        Args:
            min_size_kb: Minimum object size in KB
            limit: Maximum number of objects to return
            
        Returns:
            List of large objects with their sizes
        """
        try:
            large_objects = []
            
            # Get all objects
            all_objects = gc.get_objects()
            
            for obj in all_objects:
                try:
                    size = sys.getsizeof(obj)
                    if size > min_size_kb * 1024:
                        large_objects.append({
                            'type': type(obj).__name__,
                            'size_kb': size / 1024,
                            'repr': str(obj)[:100]  # First 100 chars
                        })
                except Exception:
                    continue
            
            # Sort by size and return top N
            large_objects.sort(key=lambda x: x['size_kb'], reverse=True)
            return large_objects[:limit]
            
        except Exception as e:
            print(f"⚠️ Large object detection failed: {e}", flush=True)
            return []
    
    def optimize_memory(self):
        """
        Run comprehensive memory optimization.
        
        Performs:
        - Garbage collection
        - Memory snapshot
        - Leak detection
        """
        print("🔧 Running memory optimization...", flush=True)
        
        # Take snapshot before
        before = self.get_memory_usage()
        before_mb = before.get('rss_mb', 0)
        
        # Force GC
        gc_stats = self.force_garbage_collection()
        
        # Take snapshot after
        after = self.get_memory_usage()
        after_mb = after.get('rss_mb', 0)
        
        # Check for leaks
        leak_detected = self.detect_memory_leak()
        
        # Report
        freed_mb = before_mb - after_mb
        print(f"✅ Memory optimized: {freed_mb:.1f}MB freed", flush=True)
        
        if leak_detected:
            print("⚠️ Potential memory leak detected - monitor carefully", flush=True)
        
        return {
            'before_mb': before_mb,
            'after_mb': after_mb,
            'freed_mb': freed_mb,
            'gc_collected': gc_stats['total'],
            'leak_detected': leak_detected
        }
    
    def get_report(self) -> str:
        """Generate memory usage report."""
        usage = self.get_memory_usage()
        
        report = []
        report.append("=" * 60)
        report.append("MEMORY USAGE REPORT")
        report.append("=" * 60)
        
        report.append(f"\nCurrent Usage:")
        report.append(f"  RSS: {usage.get('rss_mb', 0):.1f}MB")
        report.append(f"  VMS: {usage.get('vms_mb', 0):.1f}MB")
        report.append(f"  Percent: {usage.get('percent', 0):.1f}%")
        
        report.append(f"\nSystem Memory:")
        report.append(f"  Available: {usage.get('available_mb', 0):.1f}MB")
        report.append(f"  Total: {usage.get('total_mb', 0):.1f}MB")
        
        if 'gc_stats' in usage:
            gc_stats = usage['gc_stats']
            report.append(f"\nGarbage Collection:")
            report.append(f"  Gen0: {gc_stats['gen0_count']} objects")
            report.append(f"  Gen1: {gc_stats['gen1_count']} objects")
            report.append(f"  Gen2: {gc_stats['gen2_count']} objects")
        
        # Large objects
        large_objects = self.get_large_objects(min_size_kb=100, limit=5)
        if large_objects:
            report.append(f"\nLargest Objects:")
            for i, obj in enumerate(large_objects, 1):
                report.append(f"  {i}. {obj['type']}: {obj['size_kb']:.1f}KB")
        
        # Memory history
        with self.lock:
            if len(self.memory_history) >= 2:
                first = self.memory_history[0]
                last = self.memory_history[-1]
                growth = last['rss_mb'] - first['rss_mb']
                report.append(f"\nMemory Growth (since {first['timestamp']}):")
                report.append(f"  Total: {growth:+.1f}MB")
        
        report.append("=" * 60)
        
        return "\n".join(report)
    
    def start_monitoring(self, interval_seconds: int = 300):
        """
        Start background memory monitoring.
        
        Args:
            interval_seconds: Monitoring interval in seconds
        """
        def monitor_loop():
            while True:
                try:
                    self.take_memory_snapshot("auto")
                    self.auto_gc_if_needed()
                    
                    # Check for leaks every 10 snapshots
                    with self.lock:
                        if len(self.memory_history) % 10 == 0:
                            self.detect_memory_leak()
                    
                except Exception as e:
                    print(f"⚠️ Memory monitoring error: {e}", flush=True)
                
                import time
                time.sleep(interval_seconds)
        
        monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        monitor_thread.start()
        print(f"✅ Memory monitoring started (every {interval_seconds}s)", flush=True)


# Global memory optimizer instance
_memory_optimizer = None
_optimizer_lock = threading.Lock()


def get_memory_optimizer() -> MemoryOptimizer:
    """Get global memory optimizer instance."""
    global _memory_optimizer
    if _memory_optimizer is None:
        with _optimizer_lock:
            if _memory_optimizer is None:
                _memory_optimizer = MemoryOptimizer()
    return _memory_optimizer
