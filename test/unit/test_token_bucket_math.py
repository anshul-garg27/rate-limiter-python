"""
Unit tests for Token Bucket algorithm math and behavior.
"""
import pytest
import asyncio
import sys
import os

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'libs'))

from algorithms import TokenBucket, BucketState, RateLimitResult
from utils import MockTimeSource


class TestTokenBucketMath:
    """Test token bucket mathematical correctness."""
    
    def test_initial_state_full_capacity(self):
        """Test that bucket starts with full capacity."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        initial_state = bucket.create_initial_state()
        
        assert initial_state.tokens == 10.0
        assert initial_state.last_update_time == 100.0
    
    def test_token_consumption_sufficient_tokens(self):
        """Test token consumption when sufficient tokens are available."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=8.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=3)
        
        assert result.allowed is True
        assert result.remaining == 5
        assert result.cost_applied == 3
        assert new_state.tokens == 5.0
        assert new_state.last_update_time == 100.0
    
    def test_token_consumption_insufficient_tokens(self):
        """Test token consumption when insufficient tokens are available."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=2.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=5)
        
        assert result.allowed is False
        assert result.remaining == 2
        assert result.cost_applied == 5
        assert result.retry_after_ms is not None
        assert new_state.tokens == 2.0  # No tokens consumed on failure
        assert new_state.last_update_time == 100.0
    
    def test_token_accrual_over_time(self):
        """Test that tokens are added over time at the correct rate."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        # Start with empty bucket
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        # Advance time by 2 seconds
        time_source.advance(2.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Should have accrued 5 tokens/sec * 2 sec = 10 tokens
        assert result.allowed is True
        assert new_state.tokens == 9.0  # 10 accrued - 1 consumed
        assert new_state.last_update_time == 102.0
    
    def test_token_accrual_capped_at_capacity(self):
        """Test that token accrual is capped at bucket capacity."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        # Start with some tokens
        state = BucketState(tokens=8.0, last_update_time=100.0)
        
        # Advance time by 10 seconds (would add 50 tokens without cap)
        time_source.advance(10.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Should be capped at capacity (10), then 1 consumed = 9
        assert result.allowed is True
        assert new_state.tokens == 9.0
        assert new_state.last_update_time == 110.0
    
    def test_partial_token_accrual(self):
        """Test fractional token accrual."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=2.5, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        # Advance by 0.4 seconds -> 2.5 * 0.4 = 1.0 tokens
        time_source.advance(0.4)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        assert result.allowed is True
        assert new_state.tokens == 0.0  # 1.0 accrued - 1 consumed
    
    def test_zero_time_elapsed(self):
        """Test behavior when no time has elapsed."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=3.0, last_update_time=100.0)
        
        # No time advance
        result, new_state = bucket.check_and_consume(state, cost=2)
        
        assert result.allowed is True
        assert new_state.tokens == 1.0
        assert new_state.last_update_time == 100.0
    
    def test_backward_time_handling(self):
        """Test handling of backward time movement (clock adjustments)."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=5.0, last_update_time=100.0)
        
        # Move time backward
        time_source.set_time(95.0)
        
        result, new_state = bucket.check_and_consume(state, cost=1)
        
        # Should not add tokens for negative time
        assert result.allowed is True
        assert new_state.tokens == 4.0  # 5 - 1 consumed
        assert new_state.last_update_time == 95.0


class TestTokenBucketCosts:
    """Test token bucket with different request costs."""
    
    def test_different_request_costs(self):
        """Test requests with different token costs."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = bucket.create_initial_state()
        
        # Low cost request
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
        assert state.tokens == 9.0
        
        # High cost request
        result, state = bucket.check_and_consume(state, cost=5)
        assert result.allowed is True
        assert state.tokens == 4.0
        
        # Request that would exceed remaining tokens
        result, state = bucket.check_and_consume(state, cost=6)
        assert result.allowed is False
        assert state.tokens == 4.0  # Unchanged
    
    def test_zero_cost_requests(self):
        """Test zero-cost requests (should always be allowed)."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=0)
        
        assert result.allowed is True
        assert new_state.tokens == 0.0  # No change
        assert result.cost_applied == 0


class TestTokenBucketTiming:
    """Test token bucket timing calculations."""
    
    def test_reset_time_calculation(self):
        """Test reset time calculation for headers."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=2.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=4.0, last_update_time=100.0)
        
        result, _ = bucket.check_and_consume(state, cost=1)
        
        # After consuming 1, we have 3 tokens
        # Need 7 more to reach capacity of 10
        # At rate of 2/sec, that's 3.5 seconds
        expected_reset_ms = int((100.0 + 3.5) * 1000)
        
        assert result.reset_time_ms == expected_reset_ms
    
    def test_retry_after_calculation(self):
        """Test retry-after calculation for blocked requests."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=4.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=2.0, last_update_time=100.0)
        
        result, _ = bucket.check_and_consume(state, cost=5)
        
        # Need 3 more tokens (5 - 2)
        # At rate of 4/sec, that's 0.75 seconds = 750ms
        assert result.allowed is False
        assert result.retry_after_ms == 750
    
    def test_edge_case_exact_capacity(self):
        """Test edge case where cost exactly equals available tokens."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=5.0, capacity=10, time_source=time_source)
        
        state = BucketState(tokens=7.0, last_update_time=100.0)
        
        result, new_state = bucket.check_and_consume(state, cost=7)
        
        assert result.allowed is True
        assert new_state.tokens == 0.0
        assert result.remaining == 0


class TestTokenBucketEdgeCases:
    """Test edge cases and boundary conditions."""
    
    def test_very_small_rate(self):
        """Test with very small rate (less than 1 token per second)."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=0.1, capacity=5, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        # Advance 20 seconds -> 0.1 * 20 = 2 tokens
        time_source.advance(20.0)
        
        result, new_state = bucket.check_and_consume(state, cost=2)
        
        assert result.allowed is True
        assert new_state.tokens == 0.0
    
    def test_very_high_rate(self):
        """Test with very high rate."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=1000.0, capacity=500, time_source=time_source)
        
        state = BucketState(tokens=0.0, last_update_time=100.0)
        
        # Advance 0.1 seconds -> 1000 * 0.1 = 100 tokens (capped at 500)
        time_source.advance(0.1)
        
        result, new_state = bucket.check_and_consume(state, cost=100)
        
        assert result.allowed is True
        assert new_state.tokens == 400.0  # 500 - 100
    
    def test_capacity_one(self):
        """Test bucket with capacity of 1."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=2.0, capacity=1, time_source=time_source)
        
        state = bucket.create_initial_state()
        
        # First request should succeed
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
        assert state.tokens == 0.0
        
        # Second immediate request should fail
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is False
        
        # After 0.5 seconds, should have 1 token again
        time_source.advance(0.5)
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is True
    
    def test_zero_rate(self):
        """Test bucket with zero rate (no token accrual)."""
        time_source = MockTimeSource(100.0)
        bucket = TokenBucket(rate_per_sec=0.0, capacity=5, time_source=time_source)
        
        state = bucket.create_initial_state()
        
        # Should start with full capacity
        assert state.tokens == 5.0
        
        # Consume all tokens
        for i in range(5):
            result, state = bucket.check_and_consume(state, cost=1)
            assert result.allowed is True
        
        # No more tokens should be available, even after time passes
        time_source.advance(1000.0)
        result, state = bucket.check_and_consume(state, cost=1)
        assert result.allowed is False


if __name__ == "__main__":
    pytest.main([__file__])