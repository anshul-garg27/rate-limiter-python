"""
Utility functions for the rate limiter including time management and parsing helpers.
"""
import time
import os
from typing import Union, Dict, Any
import asyncio


class TimeSource:
    """Abstract time source for testability."""
    
    def now(self) -> float:
        """Return current time in seconds since epoch."""
        return time.monotonic()
    
    def now_ms(self) -> int:
        """Return current time in milliseconds."""
        return int(self.now() * 1000)


class SystemTimeSource(TimeSource):
    """Production time source using system monotonic clock."""
    
    def __init__(self, clock_skew_ms: int = 0):
        self.clock_skew_ms = clock_skew_ms
    
    def now(self) -> float:
        return time.monotonic() + (self.clock_skew_ms / 1000.0)


class MockTimeSource(TimeSource):
    """Mock time source for testing."""
    
    def __init__(self, initial_time: float = 0):
        self._time = initial_time
    
    def now(self) -> float:
        return self._time
    
    def advance(self, seconds: float):
        """Advance the mock time by the given seconds."""
        self._time += seconds
    
    def set_time(self, time_val: float):
        """Set the absolute time."""
        self._time = time_val


def get_time_source() -> TimeSource:
    """Get the appropriate time source based on environment."""
    clock_skew = int(os.getenv('CLOCK_SKEW_MS', 0))
    return SystemTimeSource(clock_skew)


def parse_env_bool(key: str, default: bool = False) -> bool:
    """Parse environment variable as boolean."""
    value = os.getenv(key, '').lower()
    if value in ('true', '1', 'yes', 'on'):
        return True
    elif value in ('false', '0', 'no', 'off'):
        return False
    return default


def parse_env_int(key: str, default: int = 0) -> int:
    """Parse environment variable as integer."""
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


def parse_env_float(key: str, default: float = 0.0) -> float:
    """Parse environment variable as float."""
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


class AsyncKeyLockManager:
    """Manages per-key locks for thread-safe operations."""
    
    def __init__(self):
        self._locks: Dict[str, asyncio.Lock] = {}
        self._lock = asyncio.Lock()
    
    async def get_lock(self, key: str) -> asyncio.Lock:
        """Get or create a lock for the given key."""
        async with self._lock:
            if key not in self._locks:
                self._locks[key] = asyncio.Lock()
            return self._locks[key]
    
    async def cleanup_unused_locks(self, active_keys: set):
        """Remove locks for keys that are no longer active."""
        async with self._lock:
            unused_keys = set(self._locks.keys()) - active_keys
            for key in unused_keys:
                del self._locks[key]


def jitter(base_value: float, jitter_pct: float = 0.1) -> float:
    """Add jitter to a base value for load balancing."""
    import random
    jitter_amount = base_value * jitter_pct * (random.random() - 0.5)
    return max(0, base_value + jitter_amount)


def safe_divide(numerator: float, denominator: float, default: float = 0.0) -> float:
    """Safely divide two numbers, returning default if denominator is zero."""
    if denominator == 0:
        return default
    return numerator / denominator


def format_rate_limit_value(value: Union[int, float]) -> str:
    """Format rate limit values for headers (remove unnecessary decimals)."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def parse_method_costs(costs_config: Union[Dict[str, int], None]) -> Dict[str, int]:
    """Parse method costs configuration with defaults."""
    if not costs_config:
        return {}
    
    # Normalize method names to uppercase
    return {method.upper(): cost for method, cost in costs_config.items()}


def calculate_retry_after(reset_time_ms: int, now_ms: int) -> int:
    """Calculate retry-after in seconds from reset time."""
    retry_after_ms = max(0, reset_time_ms - now_ms)
    return max(1, int(retry_after_ms / 1000))  # At least 1 second