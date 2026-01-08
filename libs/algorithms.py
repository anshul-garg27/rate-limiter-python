"""
Core rate limiting algorithms: Token Bucket and Leaky Bucket.

Both algorithms use monotonic time for accuracy and support configurable parameters.
"""
from dataclasses import dataclass
from typing import Tuple, Optional
import math
from utils import TimeSource, get_time_source


@dataclass
class RateLimitResult:
    """Result of a rate limit check."""
    allowed: bool
    remaining: int
    reset_time_ms: int
    retry_after_ms: Optional[int] = None
    cost_applied: int = 1


@dataclass
class BucketState:
    """Current state of a rate limiting bucket."""
    tokens: float
    last_update_time: float
    
    def to_dict(self) -> dict:
        return {
            'tokens': self.tokens,
            'last_update_time': self.last_update_time
        }
    
    @classmethod
    def from_dict(cls, data: dict) -> 'BucketState':
        return cls(
            tokens=data.get('tokens', 0.0),
            last_update_time=data.get('last_update_time', 0.0)
        )


class TokenBucket:
    """
    Token Bucket algorithm implementation.
    
    Tokens are added at a constant rate up to a maximum capacity (burst).
    Each request consumes tokens. If insufficient tokens are available, the request is blocked.
    """
    
    def __init__(self, rate_per_sec: float, capacity: int, time_source: Optional[TimeSource] = None):
        """
        Initialize a token bucket.
        
        Args:
            rate_per_sec: Tokens added per second
            capacity: Maximum tokens (burst capacity)
            time_source: Time source for testing
        """
        self.rate_per_sec = rate_per_sec
        self.capacity = capacity
        self.time_source = time_source or get_time_source()
    
    def check_and_consume(self, state: BucketState, cost: int = 1) -> Tuple[RateLimitResult, BucketState]:
        """
        Check if request is allowed and consume tokens if so.
        
        Args:
            state: Current bucket state
            cost: Number of tokens to consume
            
        Returns:
            Tuple of (result, new_state)
        """
        now = self.time_source.now()
        
        # Calculate tokens to add based on time elapsed
        time_elapsed = max(0, now - state.last_update_time)
        tokens_to_add = time_elapsed * self.rate_per_sec
        
        # Update token count (capped at capacity)
        new_tokens = min(self.capacity, state.tokens + tokens_to_add)
        
        # Check if we have enough tokens
        if new_tokens >= cost:
            # Allow request and consume tokens
            final_tokens = new_tokens - cost
            new_state = BucketState(final_tokens, now)
            
            # Calculate when bucket will be full again
            tokens_until_full = self.capacity - final_tokens
            seconds_until_full = tokens_until_full / self.rate_per_sec if self.rate_per_sec > 0 else 0
            reset_time_ms = int((now + seconds_until_full) * 1000)
            
            result = RateLimitResult(
                allowed=True,
                remaining=int(final_tokens),
                reset_time_ms=reset_time_ms,
                cost_applied=cost
            )
        else:
            # Deny request - not enough tokens
            new_state = BucketState(new_tokens, now)
            
            # Calculate when enough tokens will be available
            tokens_needed = cost - new_tokens
            seconds_until_available = tokens_needed / self.rate_per_sec if self.rate_per_sec > 0 else 0
            retry_after_ms = int(seconds_until_available * 1000)
            
            # Reset time is when bucket will be full
            tokens_until_full = self.capacity - new_tokens
            seconds_until_full = tokens_until_full / self.rate_per_sec if self.rate_per_sec > 0 else 0
            reset_time_ms = int((now + seconds_until_full) * 1000)
            
            result = RateLimitResult(
                allowed=False,
                remaining=int(new_tokens),
                reset_time_ms=reset_time_ms,
                retry_after_ms=retry_after_ms,
                cost_applied=cost
            )
        
        return result, new_state
    
    def create_initial_state(self) -> BucketState:
        """Create initial bucket state with full capacity."""
        return BucketState(
            tokens=float(self.capacity),
            last_update_time=self.time_source.now()
        )


class LeakyBucket:
    """
    Leaky Bucket algorithm implementation (pace variant, non-queueing).
    
    Maintains a virtual queue that "leaks" at a constant rate.
    Requests are allowed if the queue is not full.
    """
    
    def __init__(self, leak_rate_per_sec: float, capacity: int, time_source: Optional[TimeSource] = None):
        """
        Initialize a leaky bucket.
        
        Args:
            leak_rate_per_sec: Rate at which the bucket "leaks" (requests per second)
            capacity: Maximum queue depth
            time_source: Time source for testing
        """
        self.leak_rate_per_sec = leak_rate_per_sec
        self.capacity = capacity
        self.time_source = time_source or get_time_source()
    
    def check_and_consume(self, state: BucketState, cost: int = 1) -> Tuple[RateLimitResult, BucketState]:
        """
        Check if request is allowed in the leaky bucket.
        
        Args:
            state: Current bucket state (uses tokens as queue depth)
            cost: Number of queue slots to consume
            
        Returns:
            Tuple of (result, new_state)
        """
        now = self.time_source.now()
        
        # Calculate queue depth after leakage
        time_elapsed = max(0, now - state.last_update_time)
        leaked_requests = time_elapsed * self.leak_rate_per_sec
        
        # Current queue depth after leakage (cannot go below 0)
        current_queue_depth = max(0, state.tokens - leaked_requests)
        
        # Check if request can be added to queue
        if current_queue_depth + cost <= self.capacity:
            # Allow request - add to queue
            new_queue_depth = current_queue_depth + cost
            new_state = BucketState(new_queue_depth, now)
            
            # Calculate when queue will be empty
            seconds_until_empty = new_queue_depth / self.leak_rate_per_sec if self.leak_rate_per_sec > 0 else 0
            reset_time_ms = int((now + seconds_until_empty) * 1000)
            
            result = RateLimitResult(
                allowed=True,
                remaining=int(self.capacity - new_queue_depth),
                reset_time_ms=reset_time_ms,
                cost_applied=cost
            )
        else:
            # Deny request - queue would overflow
            new_state = BucketState(current_queue_depth, now)
            
            # Calculate when enough space will be available
            space_needed = (current_queue_depth + cost) - self.capacity
            seconds_until_space = space_needed / self.leak_rate_per_sec if self.leak_rate_per_sec > 0 else 0
            retry_after_ms = int(seconds_until_space * 1000)
            
            # Reset time is when queue will be empty
            seconds_until_empty = current_queue_depth / self.leak_rate_per_sec if self.leak_rate_per_sec > 0 else 0
            reset_time_ms = int((now + seconds_until_empty) * 1000)
            
            result = RateLimitResult(
                allowed=False,
                remaining=int(self.capacity - current_queue_depth),
                reset_time_ms=reset_time_ms,
                retry_after_ms=retry_after_ms,
                cost_applied=cost
            )
        
        return result, new_state
    
    def create_initial_state(self) -> BucketState:
        """Create initial bucket state with empty queue."""
        return BucketState(
            tokens=0.0,  # Queue starts empty
            last_update_time=self.time_source.now()
        )


def create_algorithm(algo_type: str, rate_per_sec: float, capacity: int, 
                    time_source: Optional[TimeSource] = None):
    """
    Factory function to create rate limiting algorithms.
    
    Args:
        algo_type: "token" or "leaky"
        rate_per_sec: Rate limit (tokens/sec for token bucket, leak rate for leaky bucket)
        capacity: Burst capacity for token bucket, queue capacity for leaky bucket
        time_source: Optional time source for testing
        
    Returns:
        Algorithm instance
    """
    if algo_type.lower() == "token":
        return TokenBucket(rate_per_sec, capacity, time_source)
    elif algo_type.lower() == "leaky":
        return LeakyBucket(rate_per_sec, capacity, time_source)
    else:
        raise ValueError(f"Unknown algorithm type: {algo_type}")