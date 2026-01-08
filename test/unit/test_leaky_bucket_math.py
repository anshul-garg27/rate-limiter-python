"""
Unit tests for Leaky Bucket algorithm math and behavior.
"""
import pytest
import asyncio
import sys
import os

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'libs'))

from algorithms import LeakyBucket, BucketState, RateLimitResult
from utils import MockTimeSource


class TestLeakyBucketMath:
    """Test leaky bucket mathematical correctness."""
    
    def test_initial_state_empty_queue(self):
        """Test that bucket starts with empty queue."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        initial_state = bucket.create_initial_state()
        
        assert initial_state.tokens == 0.0  # Queue starts empty
        assert initial_state.last_update_time == 100.0
    
    def test_request_accepted_empty_queue(self):
        """Test request acceptance when queue is empty."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        assert result.allowed is True
        assert result.remaining == 9  # capacity - queue_depth
        assert result.cost_applied == 1
        assert new_state.tokens == 1.0  # One request in queue
        assert new_state.last_update_time == 100.0
    
    def test_request_rejected_full_queue(self):
        """Test request rejection when queue is full."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=5, time_source=time_source)
        
        # Queue is full
        state = BucketState(tokens=5.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        assert result.allowed is False
        assert result.remaining == 0
        assert result.cost_applied == 1
        assert result.retry_after_ms is not None
        assert new_state.tokens == 5.0  # Queue unchanged on rejection
    
    def test_queue_leakage_over_time(self):
        """Test that queue leaks at the correct rate over time."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=4.0, capacity=10, time_source=time_source)
        
        # Start with partially full queue
        state = BucketState(tokens=8.0, last_update_time=100.0)
        
        # Advance time by 1.5 seconds
        time_source.advance(1.5)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Should have leaked 4 * 1.5 = 6 requests
        # Queue depth: 8 - 6 = 2, then +1 for new request = 3
        assert result.allowed is True
        assert new_state.tokens == 3.0
        assert new_state.last_update_time == 101.5
    
    def test_queue_cannot_leak_below_zero(self):
        """Test that queue depth cannot go below zero."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        # Start with small queue
        state = BucketState(tokens=2.0, last_update_time=100.0)
        
        # Advance time enough to leak more than current queue
        time_source.advance(2.0)  # Would leak 10, but only 2 in queue
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Queue should have emptied completely, then added 1
        assert result.allowed is True
        assert new_state.tokens == 1.0
    
    def test_multiple_request_cost(self):
        """Test requests with different costs (queue slots)."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        # Add request with cost 3
        result, state = bucket.check_and_consume(state, cost=3)
        assert result.allowed is True
        assert state.tokens == 3.0
        
        # Add another request with cost 2
        result, state = bucket.check_and_consume(state, cost=2)
        assert result.allowed is True
        assert state.tokens == 5.0
        
        # Try to add request with cost 6 (would exceed capacity)
        result, state = bucket.check_and_consume(state, cost=6)
        assert result.allowed is False
        assert state.tokens == 5.0  # Unchanged


class TestLeakyBucketTiming:
    """Test leaky bucket timing calculations."""
    
    def test_reset_time_calculation(self):
        """Test reset time calculation (when queue will be empty)."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=3.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=6.0, last_update_time=100.0)
        
        result, _ = bucket.check_and_consume(state, cost=1)
        
        # After adding 1, queue depth is 7
        # At leak rate of 3/sec, takes 7/3 = 2.33 seconds to empty
        expected_reset_ms = int((100.0 + 7.0/3.0) * 1000)
        
        assert result.reset_time_ms == expected_reset_ms
    
    def test_retry_after_calculation(self):
        """Test retry-after calculation for rejected requests."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=8, time_source=time_source)
        
        # Queue at capacity
        state = BucketState(tokens=8.0, last_update_time=100.0)
        
        result, _ = bucket.check_and_consume(state, cost=3)
        
        # Would need 3 spaces, but queue is full
        # Need to leak 3 requests at rate of 2/sec = 1.5 seconds = 1500ms
        assert result.allowed is False
        assert result.retry_after_ms == 1500
    
    def test_zero_leak_rate(self):
        """Test behavior with zero leak rate (queue never empties)."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=0.0, capacity=5, time_source=time_source)
        
        state = bucket.create_initial_state()
        
        # Fill the bucket
        for i in range(5):
            result, state = bucket.check_and_consume(state, cost=1)
            assert result.allowed is True
        
        # Next request should be rejected
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is False
        
        # Even after time passes, no leakage occurs
        time_source.advance(1000.0)
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is False


class TestLeakyBucketEdgeCases:
    """Test edge cases and boundary conditions."""
    
    def test_fractional_leakage(self):
        """Test fractional leakage rates."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=1.5, capacity=10, time_source=time_source)
        
        # Start with queue of 3
        state = BucketState(tokens=3.0, last_update_time=100.0)
        
        # Advance by 1 second -> leak 1.5 requests
        time_source.advance(1.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Queue: 3 - 1.5 = 1.5, then +1 = 2.5
        assert result.allowed is True
        assert new_state.tokens == 2.5
    
    def test_capacity_one(self):
        """Test bucket with capacity of 1."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=1, time_source=time_source)
        
        state = bucket.create_initial_state()
        
        # First request should succeed
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
        assert state.tokens == 1.0
        
        # Second immediate request should fail
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is False
        
        # After 0.5 seconds, should have leaked 1 request
        time_source.advance(0.5)
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
    
    def test_very_high_leak_rate(self):
        """Test with very high leak rate."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=1000.0, capacity=500, time_source=time_source)
        
        # Fill bucket completely
        state = BucketState(tokens=500.0, last_update_time=100.0)
        
        # Advance by 0.1 seconds -> leak 100 requests
        time_source.advance(0.1)
        
        result, new_state = bucket.check_and_consume(state, cost=50)
        
        # Queue: 500 - 100 = 400, then +50 = 450
        assert result.allowed is True
        assert new_state.tokens == 450.0
    
    def test_backward_time_handling(self):
        """Test handling of backward time movement."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=5.0, last_update_time=100.0)
        
        # Move time backward
        time_source.set_time(95.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Should not leak for negative time
        assert result.allowed is True
        assert new_state.tokens == 6.0  # 5 + 1 added
        assert new_state.last_update_time == 95.0
    
    def test_exact_capacity_request(self):
        """Test request that exactly fills remaining capacity."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=7.0, last_update_time=100.0)
        
        # Request that exactly fills remaining capacity
        result, new_state = bucket.check_and_consume(state, cost=3)
        
        assert result.allowed is True
        assert new_state.tokens == 10.0
        assert result.remaining == 0


class TestLeakyBucketPacing:
    """Test leaky bucket pacing behavior."""
    
    def test_consistent_pacing(self):
        """Test that leaky bucket provides consistent request pacing."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=1.0, capacity=3, time_source=time_source)
        
        state = bucket.create_initial_state()
        results = []
        
        # Submit requests rapidly
        for i in range(5):
            result, state = bucket.check_and_consume(state, cost=1)
            results.append(result.allowed)
            time_source.advance(0.1)  # 100ms between requests
        
        # First 3 should be allowed (filling queue), rest rejected
        assert results == [True, True, True, False, False]
        
        # After queue drains (3 seconds), new requests should be allowed
        time_source.advance(3.0)
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
    
    def test_sustained_rate_limiting(self):
        """Test sustained rate limiting at leak rate."""
        time_source = MockTimeSource(100.0)
        bucket = LeakyBucket(leak_rate_per_sec=2.0, capacity=1, time_source=time_source)
        
        state = bucket.create_initial_state()
        allowed_count = 0
        
        # Submit requests at exactly the leak rate
        for i in range(10):
            result, state = bucket.check_and_consume(state, cost=1)
            if result.allowed:
                allowed_count += 1
            time_source.advance(0.5)  # 2 requests per second
        
        # All requests should be allowed at this rate
        assert allowed_count == 10


if __name__ == "__main__":
    pytest.main([__file__])