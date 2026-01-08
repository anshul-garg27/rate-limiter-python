"""
In-memory storage backend for rate limiting state.

Uses asyncio locks for thread safety and implements TTL-based cleanup.
"""
import asyncio
import time
from typing import Dict, Optional, Tuple, Any, Set
from dataclasses import dataclass
from algorithms import BucketState, RateLimitResult
from utils import AsyncKeyLockManager, get_time_source, TimeSource


@dataclass
class StoredState:
    """State stored in memory with TTL."""
    state: BucketState
    ttl_timestamp: float
    last_access: float


class MemoryStorage:
    """
    In-memory storage backend for rate limiting state.
    
    Features:
    - Per-key asyncio locks for thread safety
    - TTL-based cleanup of idle keys
    - Lock-free reads for hot paths where possible
    """
    
    def __init__(self, default_ttl_seconds: int = 3600, cleanup_interval: int = 300,
                 time_source: Optional[TimeSource] = None):
        """
        Initialize memory storage.
        
        Args:
            default_ttl_seconds: Default TTL for stored states
            cleanup_interval: Interval between cleanup runs (seconds)
            time_source: Time source for testing
        """
        self.default_ttl_seconds = default_ttl_seconds
        self.cleanup_interval = cleanup_interval
        self.time_source = time_source or get_time_source()
        
        self._data: Dict[str, StoredState] = {}
        self._lock_manager = AsyncKeyLockManager()
        self._global_lock = asyncio.Lock()
        self._last_cleanup = self.time_source.now()
        
        # Metrics tracking
        self._stats = {
            'hits': 0,
            'misses': 0,
            'sets': 0,
            'cleanups': 0,
            'active_keys': 0
        }
    
    async def get(self, key: str) -> Optional[BucketState]:
        """
        Get stored state for a key.
        
        Args:
            key: Storage key
            
        Returns:
            BucketState if found and not expired, None otherwise
        """
        now = self.time_source.now()
        
        # Fast path: read without lock if key exists
        if key in self._data:
            stored = self._data[key]
            if stored.ttl_timestamp > now:
                stored.last_access = now
                self._stats['hits'] += 1
                return stored.state
        
        # Key not found or expired
        self._stats['misses'] += 1
        
        # Clean up expired key if it exists
        async with self._global_lock:
            if key in self._data and self._data[key].ttl_timestamp <= now:
                del self._data[key]
        
        return None
    
    async def set(self, key: str, state: BucketState, ttl_seconds: Optional[int] = None) -> None:
        """
        Store state for a key with TTL.
        
        Args:
            key: Storage key
            state: State to store
            ttl_seconds: TTL in seconds (uses default if None)
        """
        now = self.time_source.now()
        ttl = ttl_seconds or self.default_ttl_seconds
        ttl_timestamp = now + ttl
        
        stored_state = StoredState(
            state=state,
            ttl_timestamp=ttl_timestamp,
            last_access=now
        )
        
        async with self._global_lock:
            self._data[key] = stored_state
            self._stats['sets'] += 1
            self._stats['active_keys'] = len(self._data)
        
        # Periodic cleanup
        if now - self._last_cleanup > self.cleanup_interval:
            asyncio.create_task(self._cleanup_expired())
    
    async def delete(self, key: str) -> bool:
        """
        Delete a key from storage.
        
        Args:
            key: Storage key
            
        Returns:
            True if key was deleted, False if not found
        """
        async with self._global_lock:
            if key in self._data:
                del self._data[key]
                self._stats['active_keys'] = len(self._data)
                return True
            return False
    
    async def exists(self, key: str) -> bool:
        """Check if a key exists and is not expired."""
        state = await self.get(key)
        return state is not None
    
    async def get_hot_keys(self, limit: int = 10) -> list:
        """
        Get the most frequently accessed keys.
        
        Args:
            limit: Maximum number of keys to return
            
        Returns:
            List of (key, last_access_time) tuples
        """
        now = self.time_source.now()
        
        async with self._global_lock:
            # Filter out expired keys and sort by last access
            active_keys = [
                (key, stored.last_access)
                for key, stored in self._data.items()
                if stored.ttl_timestamp > now
            ]
            
            # Sort by last access time (most recent first)
            active_keys.sort(key=lambda x: x[1], reverse=True)
            
            return active_keys[:limit]
    
    async def get_stats(self) -> Dict[str, Any]:
        """Get storage statistics."""
        now = self.time_source.now()
        
        async with self._global_lock:
            # Count active (non-expired) keys
            active_count = sum(
                1 for stored in self._data.values()
                if stored.ttl_timestamp > now
            )
            
            stats = self._stats.copy()
            stats['active_keys'] = active_count
            stats['total_keys'] = len(self._data)
            stats['cleanup_due'] = (now - self._last_cleanup) > self.cleanup_interval
            
            return stats
    
    async def _cleanup_expired(self) -> None:
        """Clean up expired keys."""
        now = self.time_source.now()
        
        async with self._global_lock:
            expired_keys = [
                key for key, stored in self._data.items()
                if stored.ttl_timestamp <= now
            ]
            
            for key in expired_keys:
                del self._data[key]
            
            self._stats['cleanups'] += 1
            self._stats['active_keys'] = len(self._data)
            self._last_cleanup = now
            
            # Also cleanup unused locks
            active_keys = set(self._data.keys())
            await self._lock_manager.cleanup_unused_locks(active_keys)
    
    async def force_cleanup(self) -> int:
        """Force cleanup of expired keys and return count cleaned."""
        initial_count = len(self._data)
        await self._cleanup_expired()
        return initial_count - len(self._data)
    
    async def clear_all(self) -> None:
        """Clear all data (for testing)."""
        async with self._global_lock:
            self._data.clear()
            self._stats = {
                'hits': 0,
                'misses': 0,
                'sets': 0,
                'cleanups': 0,
                'active_keys': 0
            }
    
    async def atomic_update(self, key: str, update_func, ttl_seconds: Optional[int] = None) -> Any:
        """
        Atomically update a key's state.
        
        Args:
            key: Storage key
            update_func: Function that takes current state and returns (new_state, result)
            ttl_seconds: TTL for the updated state
            
        Returns:
            Result from update_func
        """
        # Get key-specific lock for atomic operations
        key_lock = await self._lock_manager.get_lock(key)
        
        async with key_lock:
            current_state = await self.get(key)
            new_state, result = update_func(current_state)
            
            if new_state is not None:
                await self.set(key, new_state, ttl_seconds)
            
            return result


class AsyncMemoryStorage(MemoryStorage):
    """
    Async-optimized memory storage with background cleanup.
    """
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleanup_task: Optional[asyncio.Task] = None
    
    async def start_background_cleanup(self):
        """Start background cleanup task."""
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._background_cleanup())
    
    async def stop_background_cleanup(self):
        """Stop background cleanup task."""
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
    
    async def _background_cleanup(self):
        """Background task for periodic cleanup."""
        try:
            while True:
                await asyncio.sleep(self.cleanup_interval)
                await self._cleanup_expired()
        except asyncio.CancelledError:
            pass  # Clean shutdown