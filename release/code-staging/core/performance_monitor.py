"""
Performance Monitoring Module
Tracks response times, memory usage, and identifies bottlenecks
"""
import time
import functools
import threading
import psutil
from collections import deque
from datetime import datetime
from typing import Dict, List, Callable, Any


class PerformanceMonitor:
    """
    Monitors application performance metrics.
    
    Features:
    - Function execution timing
    - Memory usage tracking
    - Slow query detection
    - Performance statistics
    - Bottleneck identification
    """
    
    def __init__(self, max_history: int = 1000):
        """
        Initialize performance monitor.
        
        Args:
            max_history: Maximum number of metrics to keep in history
        """
        self.max_history = max_history
        self.metrics = {
            'timings': deque(maxlen=max_history),
            'memory_snapshots': deque(maxlen=100),
            'slow_queries': deque(maxlen=100)
        }
        self.lock = threading.Lock()
        self.slow_threshold_ms = 1000  # 1 second
        
    def timer(self, operation_name: str = None):
        """
        Decorator to measure function execution time.
        
        Usage:
            @perf_monitor.timer("database_query")
            def my_function():
                pass
        """
        def decorator(func: Callable) -> Callable:
            op_name = operation_name or func.__name__
            
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                start_time = time.time()
                start_memory = psutil.Process().memory_info().rss / (1024 * 1024)  # MB
                
                try:
                    result = func(*args, **kwargs)
                    return result
                finally:
                    end_time = time.time()
                    end_memory = psutil.Process().memory_info().rss / (1024 * 1024)
                    
                    duration_ms = (end_time - start_time) * 1000
                    memory_delta = end_memory - start_memory
                    
                    # Record metric
                    metric = {
                        'operation': op_name,
                        'duration_ms': duration_ms,
                        'memory_delta_mb': memory_delta,
                        'timestamp': datetime.now().isoformat(),
                        'thread': threading.current_thread().name
                    }
                    
                    with self.lock:
                        self.metrics['timings'].append(metric)
                        
                        # Flag slow operations
                        if duration_ms > self.slow_threshold_ms:
                            self.metrics['slow_queries'].append(metric)
                            print(f"⚠️ SLOW: {op_name} took {duration_ms:.0f}ms", flush=True)
            
            return wrapper
        return decorator
    
    def record_memory_snapshot(self, label: str = ""):
        """Record current memory usage snapshot."""
        try:
            process = psutil.Process()
            memory_info = process.memory_info()
            
            snapshot = {
                'label': label,
                'timestamp': datetime.now().isoformat(),
                'rss_mb': memory_info.rss / (1024 * 1024),
                'vms_mb': memory_info.vms / (1024 * 1024),
                'percent': process.memory_percent(),
                'thread_count': process.num_threads()
            }
            
            with self.lock:
                self.metrics['memory_snapshots'].append(snapshot)
                
        except Exception as e:
            print(f"⚠️ Memory snapshot failed: {e}", flush=True)
    
    def get_statistics(self) -> Dict[str, Any]:
        """
        Get performance statistics.
        
        Returns:
            Dictionary with performance stats
        """
        with self.lock:
            timings = list(self.metrics['timings'])
            slow_queries = list(self.metrics['slow_queries'])
            memory_snapshots = list(self.metrics['memory_snapshots'])
        
        if not timings:
            return {
                'total_operations': 0,
                'message': 'No performance data collected yet'
            }
        
        # Calculate timing statistics
        durations = [t['duration_ms'] for t in timings]
        durations_sorted = sorted(durations)
        
        # Group by operation
        operations = {}
        for timing in timings:
            op = timing['operation']
            if op not in operations:
                operations[op] = []
            operations[op].append(timing['duration_ms'])
        
        # Calculate per-operation stats
        operation_stats = {}
        for op, durs in operations.items():
            operation_stats[op] = {
                'count': len(durs),
                'avg_ms': sum(durs) / len(durs),
                'min_ms': min(durs),
                'max_ms': max(durs),
                'p50_ms': self._percentile(durs, 50),
                'p95_ms': self._percentile(durs, 95),
                'p99_ms': self._percentile(durs, 99)
            }
        
        # Memory statistics
        memory_stats = {}
        if memory_snapshots:
            latest = memory_snapshots[-1]
            memory_stats = {
                'current_rss_mb': latest['rss_mb'],
                'current_percent': latest['percent'],
                'thread_count': latest['thread_count']
            }
        
        return {
            'total_operations': len(timings),
            'slow_operations': len(slow_queries),
            'overall': {
                'avg_ms': sum(durations) / len(durations),
                'min_ms': min(durations),
                'max_ms': max(durations),
                'p50_ms': self._percentile(durations, 50),
                'p95_ms': self._percentile(durations, 95),
                'p99_ms': self._percentile(durations, 99)
            },
            'by_operation': operation_stats,
            'memory': memory_stats,
            'top_slow_operations': sorted(
                slow_queries,
                key=lambda x: x['duration_ms'],
                reverse=True
            )[:10]
        }
    
    def _percentile(self, data: List[float], percentile: int) -> float:
        """Calculate percentile value."""
        if not data:
            return 0.0
        sorted_data = sorted(data)
        index = int(len(sorted_data) * percentile / 100)
        return sorted_data[min(index, len(sorted_data) - 1)]
    
    def get_bottlenecks(self, top_n: int = 5) -> List[Dict]:
        """
        Identify performance bottlenecks.
        
        Args:
            top_n: Number of top bottlenecks to return
            
        Returns:
            List of bottleneck operations
        """
        stats = self.get_statistics()
        
        if 'by_operation' not in stats:
            return []
        
        # Sort operations by p95 latency
        operations = []
        for op, data in stats['by_operation'].items():
            operations.append({
                'operation': op,
                'avg_ms': data['avg_ms'],
                'p95_ms': data['p95_ms'],
                'count': data['count'],
                'total_time_ms': data['avg_ms'] * data['count']
            })
        
        # Sort by total time spent (biggest impact)
        operations.sort(key=lambda x: x['total_time_ms'], reverse=True)
        
        return operations[:top_n]
    
    def reset(self):
        """Reset all performance metrics."""
        with self.lock:
            self.metrics = {
                'timings': deque(maxlen=self.max_history),
                'memory_snapshots': deque(maxlen=100),
                'slow_queries': deque(maxlen=100)
            }
        print("✅ Performance metrics reset", flush=True)
    
    def get_report(self) -> str:
        """
        Generate human-readable performance report.
        
        Returns:
            Formatted performance report
        """
        stats = self.get_statistics()
        
        if stats.get('total_operations', 0) == 0:
            return "No performance data available yet"
        
        report = []
        report.append("=" * 60)
        report.append("PERFORMANCE REPORT")
        report.append("=" * 60)
        
        # Overall stats
        report.append(f"\nTotal Operations: {stats['total_operations']}")
        report.append(f"Slow Operations: {stats['slow_operations']}")
        
        if 'overall' in stats:
            overall = stats['overall']
            report.append(f"\nOverall Performance:")
            report.append(f"  Average: {overall['avg_ms']:.2f}ms")
            report.append(f"  P50: {overall['p50_ms']:.2f}ms")
            report.append(f"  P95: {overall['p95_ms']:.2f}ms")
            report.append(f"  P99: {overall['p99_ms']:.2f}ms")
        
        # Memory stats
        if 'memory' in stats:
            mem = stats['memory']
            report.append(f"\nMemory Usage:")
            report.append(f"  RSS: {mem['current_rss_mb']:.1f}MB")
            report.append(f"  Percent: {mem['current_percent']:.1f}%")
            report.append(f"  Threads: {mem['thread_count']}")
        
        # Top bottlenecks
        bottlenecks = self.get_bottlenecks(5)
        if bottlenecks:
            report.append(f"\nTop Bottlenecks (by total impact):")
            for i, bn in enumerate(bottlenecks, 1):
                report.append(f"  {i}. {bn['operation']}")
                report.append(f"     Avg: {bn['avg_ms']:.2f}ms, P95: {bn['p95_ms']:.2f}ms")
                report.append(f"     Count: {bn['count']}, Total: {bn['total_time_ms']:.0f}ms")
        
        # Slow operations
        if stats.get('top_slow_operations'):
            report.append(f"\nSlowest Operations:")
            for i, op in enumerate(stats['top_slow_operations'][:5], 1):
                report.append(f"  {i}. {op['operation']}: {op['duration_ms']:.0f}ms")
        
        report.append("=" * 60)
        
        return "\n".join(report)


# Global performance monitor instance
_perf_monitor = None
_perf_lock = threading.Lock()


def get_performance_monitor() -> PerformanceMonitor:
    """Get global performance monitor instance."""
    global _perf_monitor
    if _perf_monitor is None:
        with _perf_lock:
            if _perf_monitor is None:
                _perf_monitor = PerformanceMonitor()
    return _perf_monitor


# Convenience decorator for easy use
def monitor_performance(operation_name: str = None):
    """
    Convenience decorator for performance monitoring.
    
    Usage:
        @monitor_performance("my_operation")
        def my_function():
            pass
    """
    perf = get_performance_monitor()
    return perf.timer(operation_name)
