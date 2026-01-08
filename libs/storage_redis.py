"""
Redis storage backend for rate limiting state.

Uses Lua scripts for atomic operations and handles clock skew tolerance.
"""
import asyncio
import json
import time
from typing import Dict, Optional, Tuple, Any, List
import redis.asyncio as redis
from redis.asyncio import Redis
from algorithms import BucketState, RateLimitResult
from utils import get_time_source, TimeSource, parse_env_int


# Lua script for atomic token bucket evaluation
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate_per_sec = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local ttl_seconds = tonumber(ARGV[4])
local now_ms = tonumber(ARGV[5])
local clock_skew_tolerance_ms = tonumber(ARGV[6])

-- Get current state
local state_json = redis.call('GET', key)
local tokens, last_update_ms

if state_json then
    local state = cjson.decode(state_json)
    tokens = state.tokens
    last_update_ms = state.last_update_ms
    
    -- Clock skew protection
    if last_update_ms > now_ms + clock_skew_tolerance_ms then
        last_update_ms = now_ms
    end
else
    -- Initialize with full capacity
    tokens = capacity
    last_update_ms = now_ms
end

-- Calculate tokens to add
local time_elapsed_ms = math.max(0, now_ms - last_update_ms)
local tokens_to_add = (time_elapsed_ms / 1000.0) * rate_per_sec
local new_tokens = math.min(capacity, tokens + tokens_to_add)

-- Check if request is allowed
local allowed = 0
local remaining = new_tokens
local retry_after_ms = 0

if new_tokens >= cost then
    -- Allow request
    allowed = 1
    remaining = new_tokens - cost
else
    -- Deny request
    local tokens_needed = cost - new_tokens
    retry_after_ms = (tokens_needed / rate_per_sec) * 1000
end

-- Calculate reset time (when bucket will be full)
local tokens_until_full = capacity - remaining
local reset_offset_ms = (tokens_until_full / rate_per_sec) * 1000
local reset_time_ms = now_ms + reset_offset_ms

-- Update state
local new_state = {
    tokens = remaining,
    last_update_ms = now_ms
}

redis.call('SET', key, cjson.encode(new_state), 'EX', ttl_seconds)

-- Return result
return {allowed, math.floor(remaining), math.floor(reset_time_ms), math.floor(retry_after_ms), now_ms}
"""

# Lua script for atomic leaky bucket evaluation
LEAKY_BUCKET_LUA = """
local key = KEYS[1]
local leak_rate_per_sec = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local ttl_seconds = tonumber(ARGV[4])
local now_ms = tonumber(ARGV[5])
local clock_skew_tolerance_ms = tonumber(ARGV[6])

-- Get current state
local state_json = redis.call('GET', key)
local queue_depth, last_update_ms

if state_json then
    local state = cjson.decode(state_json)
    queue_depth = state.queue_depth
    last_update_ms = state.last_update_ms
    
    -- Clock skew protection
    if last_update_ms > now_ms + clock_skew_tolerance_ms then
        last_update_ms = now_ms
    end
else
    -- Initialize with empty queue
    queue_depth = 0
    last_update_ms = now_ms
end

-- Calculate leakage
local time_elapsed_ms = math.max(0, now_ms - last_update_ms)
local leaked_requests = (time_elapsed_ms / 1000.0) * leak_rate_per_sec
local current_queue_depth = math.max(0, queue_depth - leaked_requests)

-- Check if request is allowed
local allowed = 0
local remaining = capacity - current_queue_depth
local retry_after_ms = 0
local new_queue_depth = current_queue_depth

if current_queue_depth + cost <= capacity then
    -- Allow request
    allowed = 1
    new_queue_depth = current_queue_depth + cost
    remaining = capacity - new_queue_depth
else
    -- Deny request
    local space_needed = (current_queue_depth + cost) - capacity
    retry_after_ms = (space_needed / leak_rate_per_sec) * 1000
end

-- Calculate reset time (when queue will be empty)
local reset_offset_ms = (new_queue_depth / leak_rate_per_sec) * 1000
local reset_time_ms = now_ms + reset_offset_ms

-- Update state
local new_state = {
    queue_depth = new_queue_depth,
    last_update_ms = now_ms
}

redis.call('SET', key, cjson.encode(new_state), 'EX', ttl_seconds)

-- Return result
return {allowed, math.floor(remaining), math.floor(reset_time_ms), math.floor(retry_after_ms), now_ms}
"""

# Lua script for key cleanup and hot key detection
ADMIN_LUA = """
local operation = ARGV[1]

if operation == "hot_keys" then
    local limit = tonumber(ARGV[2]) or 10
    local pattern = ARGV[3] or "rl:*"
    
    local keys = redis.call('KEYS', pattern)
    local key_info = {}
    
    for i, key in ipairs(keys) do
        local ttl = redis.call('TTL', key)
        if ttl > 0 then
            table.insert(key_info, {key, ttl})
        end
    end
    
    -- Sort by TTL (shorter TTL = more active)
    table.sort(key_info, function(a, b) return a[2] < b[2] end)
    
    local result = {}
    for i = 1, math.min(limit, #key_info) do
        table.insert(result, key_info[i][1])
    end
    
    return result

elseif operation == "cleanup" then
    local pattern = ARGV[2] or "rl:*"
    local keys = redis.call('KEYS', pattern)
    local expired_count = 0
    
    for i, key in ipairs(keys) do
        local ttl = redis.call('TTL', key)
        if ttl < 0 then  -- Key exists but has no TTL (shouldn't happen) or expired
            redis.call('DEL', key)
            expired_count = expired_count + 1
        end
    end
    
    return expired_count

elseif operation == "reset_key" then
    local key = ARGV[2]
    return redis.call('DEL', key)

else
    return {err = "Unknown operation: " .. operation}
end
"""


class RedisStorage:
    """
    Redis storage backend for rate limiting state.
    
    Features:
    - Atomic Lua script evaluation
    - Clock skew tolerance
    - TTL-based key expiration
    - Hot key detection and admin operations
    """
    
    def __init__(self, redis_url: str = "redis://localhost:6379", 
                 clock_skew_tolerance_ms: int = 1000,
                 key_prefix: str = "rl:",
                 default_ttl_seconds: int = 3600,
                 time_source: Optional[TimeSource] = None):
        """
        Initialize Redis storage.
        
        Args:
            redis_url: Redis connection URL
            clock_skew_tolerance_ms: Tolerance for clock skew between servers
            key_prefix: Prefix for all rate limiting keys
            default_ttl_seconds: Default TTL for keys
            time_source: Time source for testing
        """
        self.redis_url = redis_url
        self.clock_skew_tolerance_ms = clock_skew_tolerance_ms
        self.key_prefix = key_prefix
        self.default_ttl_seconds = default_ttl_seconds
        self.time_source = time_source or get_time_source()
        
        self._redis: Optional[Redis] = None
        self._token_bucket_sha: Optional[str] = None
        self._leaky_bucket_sha: Optional[str] = None
        self._admin_sha: Optional[str] = None
        
        # Connection pool settings
        self._max_connections = parse_env_int('REDIS_MAX_CONNECTIONS', 10)
        self._connect_timeout = parse_env_int('REDIS_CONNECT_TIMEOUT', 5)
        
        # Metrics
        self._stats = {
            'evaluations': 0,
            'errors': 0,
            'script_cache_hits': 0,
            'script_cache_misses': 0
        }
    
    async def connect(self) -> None:
        """Establish Redis connection and load Lua scripts."""
        if self._redis is None:
            self._redis = redis.from_url(
                self.redis_url,
                max_connections=self._max_connections,
                socket_connect_timeout=self._connect_timeout,
                socket_keepalive=True,
                health_check_interval=30
            )
            
            # Load Lua scripts
            await self._load_scripts()
    
    async def disconnect(self) -> None:
        """Close Redis connection."""
        if self._redis:
            await self._redis.close()
            self._redis = None
    
    async def _load_scripts(self) -> None:
        """Load Lua scripts into Redis."""
        if not self._redis:
            raise RuntimeError("Redis not connected")
        
        try:
            self._token_bucket_sha = await self._redis.script_load(TOKEN_BUCKET_LUA)
            self._leaky_bucket_sha = await self._redis.script_load(LEAKY_BUCKET_LUA)
            self._admin_sha = await self._redis.script_load(ADMIN_LUA)
        except Exception as e:
            raise RuntimeError(f"Failed to load Lua scripts: {e}")
    
    def _make_key(self, key: str) -> str:
        """Create full Redis key with prefix."""
        return f"{self.key_prefix}{key}"
    
    async def evaluate_token_bucket(self, key: str, rate_per_sec: float, capacity: int, 
                                  cost: int = 1, ttl_seconds: Optional[int] = None) -> RateLimitResult:
        """
        Evaluate token bucket algorithm atomically in Redis.
        
        Args:
            key: Storage key
            rate_per_sec: Tokens per second
            capacity: Bucket capacity
            cost: Tokens to consume
            ttl_seconds: TTL for the key
            
        Returns:
            RateLimitResult
        """
        if not self._redis or not self._token_bucket_sha:
            raise RuntimeError("Redis not connected or scripts not loaded")
        
        redis_key = self._make_key(key)
        ttl = ttl_seconds or self.default_ttl_seconds
        now_ms = self.time_source.now_ms()
        
        try:
            result = await self._redis.evalsha(
                self._token_bucket_sha,
                1,  # number of keys
                redis_key,
                rate_per_sec,
                capacity,
                cost,
                ttl,
                now_ms,
                self.clock_skew_tolerance_ms
            )
            
            self._stats['evaluations'] += 1
            
            # Parse result: [allowed, remaining, reset_time_ms, retry_after_ms, server_now_ms]
            allowed, remaining, reset_time_ms, retry_after_ms, server_now_ms = result
            
            return RateLimitResult(
                allowed=bool(allowed),
                remaining=int(remaining),
                reset_time_ms=int(reset_time_ms),
                retry_after_ms=int(retry_after_ms) if retry_after_ms > 0 else None,
                cost_applied=cost
            )
            
        except Exception as e:
            self._stats['errors'] += 1
            raise RuntimeError(f"Redis token bucket evaluation failed: {e}")
    
    async def evaluate_leaky_bucket(self, key: str, leak_rate_per_sec: float, capacity: int,
                                  cost: int = 1, ttl_seconds: Optional[int] = None) -> RateLimitResult:
        """
        Evaluate leaky bucket algorithm atomically in Redis.
        
        Args:
            key: Storage key
            leak_rate_per_sec: Leak rate per second
            capacity: Queue capacity
            cost: Queue slots to consume
            ttl_seconds: TTL for the key
            
        Returns:
            RateLimitResult
        """
        if not self._redis or not self._leaky_bucket_sha:
            raise RuntimeError("Redis not connected or scripts not loaded")
        
        redis_key = self._make_key(key)
        ttl = ttl_seconds or self.default_ttl_seconds
        now_ms = self.time_source.now_ms()
        
        try:
            result = await self._redis.evalsha(
                self._leaky_bucket_sha,
                1,  # number of keys
                redis_key,
                leak_rate_per_sec,
                capacity,
                cost,
                ttl,
                now_ms,
                self.clock_skew_tolerance_ms
            )
            
            self._stats['evaluations'] += 1
            
            # Parse result: [allowed, remaining, reset_time_ms, retry_after_ms, server_now_ms]
            allowed, remaining, reset_time_ms, retry_after_ms, server_now_ms = result
            
            return RateLimitResult(
                allowed=bool(allowed),
                remaining=int(remaining),
                reset_time_ms=int(reset_time_ms),
                retry_after_ms=int(retry_after_ms) if retry_after_ms > 0 else None,
                cost_applied=cost
            )
            
        except Exception as e:
            self._stats['errors'] += 1
            raise RuntimeError(f"Redis leaky bucket evaluation failed: {e}")
    
    async def get_hot_keys(self, limit: int = 10) -> List[str]:
        """Get hot keys (keys with shorter TTL = more active)."""
        if not self._redis or not self._admin_sha:
            raise RuntimeError("Redis not connected or scripts not loaded")
        
        try:
            result = await self._redis.evalsha(
                self._admin_sha,
                0,  # number of keys
                "hot_keys",
                limit,
                f"{self.key_prefix}*"
            )
            
            # Remove prefix from keys
            return [key.replace(self.key_prefix, '') for key in result if isinstance(key, str)]
            
        except Exception as e:
            raise RuntimeError(f"Failed to get hot keys: {e}")
    
    async def reset_key(self, key: str) -> bool:
        """Reset (delete) a specific key."""
        if not self._redis or not self._admin_sha:
            raise RuntimeError("Redis not connected or scripts not loaded")
        
        try:
            redis_key = self._make_key(key)
            result = await self._redis.evalsha(
                self._admin_sha,
                0,  # number of keys
                "reset_key",
                redis_key
            )
            
            return bool(result)
            
        except Exception as e:
            raise RuntimeError(f"Failed to reset key {key}: {e}")
    
    async def cleanup_expired(self) -> int:
        """Cleanup expired keys and return count."""
        if not self._redis or not self._admin_sha:
            raise RuntimeError("Redis not connected or scripts not loaded")
        
        try:
            result = await self._redis.evalsha(
                self._admin_sha,
                0,  # number of keys  
                "cleanup",
                f"{self.key_prefix}*"
            )
            
            return int(result)
            
        except Exception as e:
            raise RuntimeError(f"Failed to cleanup expired keys: {e}")
    
    async def get_stats(self) -> Dict[str, Any]:
        """Get storage statistics."""
        if not self._redis:
            return {'error': 'Redis not connected'}
        
        try:
            # Get Redis info
            redis_info = await self._redis.info()
            
            # Count our keys
            pattern = f"{self.key_prefix}*"
            keys = await self._redis.keys(pattern)
            active_keys = len(keys)
            
            stats = self._stats.copy()
            stats.update({
                'active_keys': active_keys,
                'redis_memory_used': redis_info.get('used_memory', 0),
                'redis_connected_clients': redis_info.get('connected_clients', 0),
                'redis_commands_processed': redis_info.get('total_commands_processed', 0)
            })
            
            return stats
            
        except Exception as e:
            return {'error': f'Failed to get stats: {e}'}
    
    async def health_check(self) -> bool:
        """Check if Redis is healthy."""
        if not self._redis:
            return False
        
        try:
            await self._redis.ping()
            return True
        except Exception:
            return False
    
    async def __aenter__(self):
        """Async context manager entry."""
        await self.connect()
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.disconnect()