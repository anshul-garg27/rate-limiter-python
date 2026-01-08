"""
Metrics and observability for the rate limiter.

Provides Prometheus metrics for monitoring rate limiting decisions, performance, and health.
"""
import time
from typing import Dict, Optional, Any, List
from prometheus_client import Counter, Histogram, Gauge, Info, generate_latest, CONTENT_TYPE_LATEST
from contextlib import contextmanager
import asyncio
from utils import get_time_source


class RateLimiterMetrics:
    """
    Prometheus metrics for rate limiting operations.
    
    Tracks requests, decisions, latencies, and storage health.
    """
    
    def __init__(self, prefix: str = "rl_"):
        """
        Initialize metrics with optional prefix.
        
        Args:
            prefix: Prefix for all metric names
        """
        self.prefix = prefix
        
        # Request metrics
        self.requests_total = Counter(
            f"{prefix}requests_total",
            "Total rate limit checks",
            ["route", "decision", "algo", "backend"]
        )
        
        self.tokens_remaining = Gauge(
            f"{prefix}tokens_remaining",
            "Current tokens remaining in bucket",
            ["route", "algo"]
        )
        
        self.retry_after_seconds = Histogram(
            f"{prefix}retry_after_seconds",
            "Retry-After header values in seconds",
            ["route", "algo"],
            buckets=[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 300.0, float("inf")]
        )
        
        # Shadow mode metrics
        self.shadow_would_block_total = Counter(
            f"{prefix}shadow_would_block_total",
            "Requests that would have been blocked in shadow mode",
            ["route", "algo"]
        )
        
        # Penalty box metrics
        self.penalty_box_total = Counter(
            f"{prefix}penalty_box_total",
            "Penalty box activations",
            ["route", "action"]  # action: enter, exit
        )
        
        # Storage metrics
        self.storage_latency_seconds = Histogram(
            f"{prefix}storage_latency_seconds",
            "Storage operation latency",
            ["backend", "operation"],
            buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, float("inf")]
        )
        
        self.active_keys = Gauge(
            f"{prefix}active_keys",
            "Number of active rate limiting keys",
            ["route"]
        )
        
        # Backend health metrics
        self.backend_health = Gauge(
            f"{prefix}backend_health",
            "Backend health status (1=healthy, 0=unhealthy)",
            ["backend"]
        )
        
        self.storage_errors_total = Counter(
            f"{prefix}storage_errors_total",
            "Storage operation errors",
            ["backend", "operation", "error_type"]
        )
        
        # Policy metrics
        self.policy_reloads_total = Counter(
            f"{prefix}policy_reloads_total",
            "Policy reload attempts",
            ["status"]  # status: success, error
        )
        
        # Rate limiter info
        self.info = Info(
            f"{prefix}info",
            "Rate limiter build and configuration info"
        )
        
        # Performance metrics
        self.request_latency_seconds = Histogram(
            f"{prefix}request_latency_seconds",
            "End-to-end request processing latency",
            ["route", "decision"],
            buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, float("inf")]
        )
        
        # Hot key detection
        self.hot_keys_detected = Counter(
            f"{prefix}hot_keys_detected_total",
            "Hot keys detected",
            ["route", "threshold"]
        )
        
        # Initialize info metric
        self.info.info({
            "version": "1.0.0",
            "algorithms": "token,leaky",
            "backends": "memory,redis"
        })
    
    def record_request(self, route: str, decision: str, algo: str, backend: str,
                      remaining: Optional[int] = None, retry_after_ms: Optional[int] = None):
        """
        Record a rate limit request.
        
        Args:
            route: Route identifier
            decision: "allow" or "block"
            algo: Algorithm used ("token" or "leaky")
            backend: Storage backend ("memory" or "redis")
            remaining: Remaining tokens/capacity
            retry_after_ms: Retry-after time in milliseconds
        """
        self.requests_total.labels(
            route=route,
            decision=decision,
            algo=algo,
            backend=backend
        ).inc()
        
        if remaining is not None:
            self.tokens_remaining.labels(route=route, algo=algo).set(remaining)
        
        if retry_after_ms is not None and retry_after_ms > 0:
            retry_after_seconds = retry_after_ms / 1000.0
            self.retry_after_seconds.labels(route=route, algo=algo).observe(retry_after_seconds)
    
    def record_shadow_block(self, route: str, algo: str):
        """Record a request that would have been blocked in shadow mode."""
        self.shadow_would_block_total.labels(route=route, algo=algo).inc()
    
    def record_penalty_box(self, route: str, action: str):
        """
        Record penalty box activity.
        
        Args:
            route: Route identifier
            action: "enter" or "exit"
        """
        self.penalty_box_total.labels(route=route, action=action).inc()
    
    @contextmanager
    def time_storage_operation(self, backend: str, operation: str):
        """
        Context manager to time storage operations.
        
        Args:
            backend: Storage backend name
            operation: Operation name (get, set, eval, etc.)
        """
        start_time = time.perf_counter()
        try:
            yield
        finally:
            duration = time.perf_counter() - start_time
            self.storage_latency_seconds.labels(
                backend=backend,
                operation=operation
            ).observe(duration)
    
    def record_storage_error(self, backend: str, operation: str, error_type: str):
        """
        Record storage operation error.
        
        Args:
            backend: Storage backend name
            operation: Operation that failed
            error_type: Type of error (timeout, connection, etc.)
        """
        self.storage_errors_total.labels(
            backend=backend,
            operation=operation,
            error_type=error_type
        ).inc()
    
    def update_backend_health(self, backend: str, healthy: bool):
        """
        Update backend health status.
        
        Args:
            backend: Backend name
            healthy: Whether backend is healthy
        """
        self.backend_health.labels(backend=backend).set(1 if healthy else 0)
    
    def update_active_keys(self, route: str, count: int):
        """
        Update active keys count for a route.
        
        Args:
            route: Route identifier
            count: Number of active keys
        """
        self.active_keys.labels(route=route).set(count)
    
    def record_policy_reload(self, success: bool):
        """
        Record policy reload attempt.
        
        Args:
            success: Whether reload was successful
        """
        status = "success" if success else "error"
        self.policy_reloads_total.labels(status=status).inc()
    
    @contextmanager
    def time_request(self, route: str, decision: str):
        """
        Context manager to time end-to-end request processing.
        
        Args:
            route: Route identifier
            decision: Request decision ("allow" or "block")
        """
        start_time = time.perf_counter()
        try:
            yield
        finally:
            duration = time.perf_counter() - start_time
            self.request_latency_seconds.labels(
                route=route,
                decision=decision
            ).observe(duration)
    
    def record_hot_key(self, route: str, threshold: str):
        """
        Record hot key detection.
        
        Args:
            route: Route identifier
            threshold: Threshold level ("high", "critical")
        """
        self.hot_keys_detected.labels(route=route, threshold=threshold).inc()
    
    def get_metrics_data(self) -> bytes:
        """
        Get Prometheus metrics data.
        
        Returns:
            Prometheus-formatted metrics data
        """
        return generate_latest()
    
    def get_content_type(self) -> str:
        """Get the content type for metrics endpoint."""
        return CONTENT_TYPE_LATEST


class MetricsCollector:
    """
    Collects and aggregates metrics from various components.
    """
    
    def __init__(self, metrics: RateLimiterMetrics):
        """
        Initialize metrics collector.
        
        Args:
            metrics: RateLimiterMetrics instance
        """
        self.metrics = metrics
        self._collectors: List[callable] = []
    
    def register_collector(self, collector_func: callable):
        """
        Register a custom metrics collector function.
        
        Args:
            collector_func: Function that returns metrics data
        """
        self._collectors.append(collector_func)
    
    async def collect_all(self) -> Dict[str, Any]:
        """
        Collect metrics from all registered collectors.
        
        Returns:
            Dictionary of collected metrics
        """
        collected = {}
        
        for collector in self._collectors:
            try:
                if asyncio.iscoroutinefunction(collector):
                    result = await collector()
                else:
                    result = collector()
                
                if isinstance(result, dict):
                    collected.update(result)
            except Exception as e:
                # Log error but don't fail metrics collection
                collected[f"collector_error_{id(collector)}"] = str(e)
        
        return collected


class HealthChecker:
    """
    Monitors health of rate limiter components.
    """
    
    def __init__(self, metrics: RateLimiterMetrics):
        """
        Initialize health checker.
        
        Args:
            metrics: RateLimiterMetrics instance
        """
        self.metrics = metrics
        self._health_checks: Dict[str, callable] = {}
    
    def register_health_check(self, name: str, check_func: callable):
        """
        Register a health check function.
        
        Args:
            name: Name of the health check
            check_func: Function that returns bool (healthy/unhealthy)
        """
        self._health_checks[name] = check_func
    
    async def check_all(self) -> Dict[str, bool]:
        """
        Run all registered health checks.
        
        Returns:
            Dictionary of health check results
        """
        results = {}
        
        for name, check_func in self._health_checks.items():
            try:
                if asyncio.iscoroutinefunction(check_func):
                    healthy = await check_func()
                else:
                    healthy = check_func()
                
                results[name] = bool(healthy)
                self.metrics.update_backend_health(name, healthy)
                
            except Exception:
                results[name] = False
                self.metrics.update_backend_health(name, False)
        
        return results


# Global metrics instance
_global_metrics: Optional[RateLimiterMetrics] = None


def get_metrics() -> RateLimiterMetrics:
    """Get the global metrics instance."""
    global _global_metrics
    if _global_metrics is None:
        _global_metrics = RateLimiterMetrics()
    return _global_metrics


def setup_metrics(prefix: str = "rl_") -> RateLimiterMetrics:
    """
    Setup and configure global metrics.
    
    Args:
        prefix: Metric name prefix
        
    Returns:
        Configured metrics instance
    """
    global _global_metrics
    _global_metrics = RateLimiterMetrics(prefix)
    return _global_metrics