"""
Unit tests for shadow mode functionality (log-only, no blocking).
"""
import pytest
import asyncio
import sys
import os
from unittest.mock import Mock, patch

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'libs'))

from middleware import RateLimiter, RateLimiterConfig, PenaltyBox
from algorithms import TokenBucket, BucketState
from storage_memory import MemoryStorage
from headers import HeaderStyle
from utils import MockTimeSource
from metrics import RateLimiterMetrics


class TestShadowModeBasics:
    """Test basic shadow mode functionality."""
    
    @pytest.fixture
    async def setup_shadow_rate_limiter(self):
        """Setup rate limiter with shadow mode configuration."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 5,
                "burst": 10,
                "headers_style": "x-ratelimit",
                "shadow": False
            },
            "routes": [
                {
                    "id": "shadow-route",
                    "match": {"path_prefix": "/api/shadow"},
                    "algo": "token",
                    "rate_per_sec": 2,
                    "burst": 3,
                    "shadow": True
                },
                {
                    "id": "normal-route", 
                    "match": {"path_prefix": "/api/normal"},
                    "algo": "token",
                    "rate_per_sec": 2,
                    "burst": 3,
                    "shadow": False
                }
            ]
        }
        
        # Mock config
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        
        rate_limiter = RateLimiter(config, storage, metrics)
        
        return rate_limiter
    
    @pytest.mark.asyncio
    async def test_shadow_mode_never_blocks(self, setup_shadow_rate_limiter):
        """Test that shadow mode never blocks requests."""
        rate_limiter = await setup_shadow_rate_limiter
        
        # Exhaust rate limit with multiple requests
        for i in range(10):  # Much more than burst capacity of 3
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/shadow/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            # All requests should be allowed in shadow mode
            assert allowed is True
            assert route_config["shadow"] is True
    
    @pytest.mark.asyncio
    async def test_shadow_mode_headers_present(self, setup_shadow_rate_limiter):
        """Test that shadow mode adds appropriate headers when would block."""
        rate_limiter = await setup_shadow_rate_limiter
        
        # Exhaust rate limit first
        for i in range(5):
            await rate_limiter.check_rate_limit(
                path="/api/shadow/test",
                method="GET", 
                ip="192.168.1.100",
                headers={}
            )
        
        # Next request should trigger shadow block
        allowed, headers, route_config = await rate_limiter.check_rate_limit(
            path="/api/shadow/test",
            method="GET",
            ip="192.168.1.100", 
            headers={}
        )
        
        assert allowed is True  # Still allowed in shadow mode
        assert "X-RateLimit-Shadow-Block" in headers
        assert headers["X-RateLimit-Shadow-Block"] == "true"
    
    @pytest.mark.asyncio
    async def test_normal_mode_blocks_requests(self, setup_shadow_rate_limiter):
        """Test that normal mode still blocks requests."""
        rate_limiter = await setup_shadow_rate_limiter
        
        # Exhaust rate limit
        for i in range(4):  # Burst capacity is 3, so 4th should be blocked
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/normal/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            if i < 3:
                assert allowed is True
            else:
                assert allowed is False  # Should be blocked in normal mode
                assert route_config["shadow"] is False
    
    @pytest.mark.asyncio
    async def test_shadow_mode_metrics_recorded(self, setup_shadow_rate_limiter):
        """Test that shadow mode records would-block metrics."""
        rate_limiter = await setup_shadow_rate_limiter
        
        # Clear any existing metrics
        rate_limiter.metrics.shadow_would_block_total._value._value = 0
        
        # Exhaust rate limit
        for i in range(5):
            await rate_limiter.check_rate_limit(
                path="/api/shadow/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
        
        # Check metrics - should have recorded would-block events
        shadow_metric = rate_limiter.metrics.shadow_would_block_total
        
        # Get metric value for our route
        labels = {"route": "shadow-route", "algo": "token"}
        metric_value = shadow_metric.labels(**labels)._value._value
        
        assert metric_value > 0  # Should have recorded shadow blocks


class TestShadowModeConfiguration:
    """Test shadow mode configuration scenarios."""
    
    @pytest.mark.asyncio
    async def test_global_shadow_mode(self):
        """Test global shadow mode configuration."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 2,
                "burst": 3,
                "shadow": True  # Global shadow mode
            },
            "routes": [
                {
                    "id": "test-route",
                    "match": {"path_prefix": "/api/test"},
                    "algo": "token",
                    "rate_per_sec": 1,
                    "burst": 2
                    # No explicit shadow setting, should inherit from defaults
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Exhaust rate limit
        for i in range(5):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/test/endpoint",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            # Should never block due to global shadow mode
            assert allowed is True
    
    @pytest.mark.asyncio
    async def test_route_overrides_global_shadow(self):
        """Test that route-level shadow setting overrides global."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 2,
                "burst": 3,
                "shadow": True  # Global shadow mode
            },
            "routes": [
                {
                    "id": "non-shadow-route",
                    "match": {"path_prefix": "/api/critical"},
                    "algo": "token", 
                    "rate_per_sec": 1,
                    "burst": 2,
                    "shadow": False  # Override global shadow mode
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Exhaust rate limit
        for i in range(4):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/critical/endpoint",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            if i < 2:  # Burst capacity
                assert allowed is True
            else:
                assert allowed is False  # Should block despite global shadow mode
                assert route_config["shadow"] is False


class TestShadowModeWithDifferentAlgorithms:
    """Test shadow mode with different rate limiting algorithms."""
    
    @pytest.mark.asyncio
    async def test_shadow_mode_with_leaky_bucket(self):
        """Test shadow mode with leaky bucket algorithm."""
        config_data = {
            "defaults": {
                "algo": "leaky",
                "rate_per_sec": 2,
                "burst": 3,
                "shadow": False
            },
            "routes": [
                {
                    "id": "leaky-shadow",
                    "match": {"path_prefix": "/api/leaky"},
                    "algo": "leaky",
                    "leak_per_sec": 1,
                    "capacity": 2,
                    "shadow": True
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Submit requests rapidly to fill leaky bucket
        for i in range(5):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/leaky/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            # All should be allowed in shadow mode
            assert allowed is True
            
            # Later requests should have shadow-block header
            if i >= 2:  # After capacity is exceeded
                assert "X-RateLimit-Shadow-Block" in headers
    
    @pytest.mark.asyncio
    async def test_shadow_mode_with_different_costs(self):
        """Test shadow mode with different request costs."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 5,
                "burst": 10,
                "shadow": False
            },
            "routes": [
                {
                    "id": "cost-shadow",
                    "match": {"path_prefix": "/api/cost"},
                    "algo": "token",
                    "rate_per_sec": 2,
                    "burst": 6,
                    "shadow": True,
                    "method_costs": {
                        "GET": 1,
                        "POST": 3,
                        "DELETE": 5
                    }
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Use up tokens with expensive operations
        for i in range(3):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/cost/delete",
                method="DELETE",  # Cost 5 each
                ip="192.168.1.100",
                headers={}
            )
            
            # All should be allowed in shadow mode
            assert allowed is True
            
            # Should eventually show shadow block
            if i >= 1:  # After first DELETE (cost 5), second would exceed capacity 6
                assert "X-RateLimit-Shadow-Block" in headers


class TestShadowModeLogging:
    """Test shadow mode logging behavior."""
    
    @pytest.mark.asyncio
    async def test_shadow_mode_logs_would_block_events(self):
        """Test that shadow mode logs would-block events."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 1,
                "burst": 2,
                "shadow": False
            },
            "routes": [
                {
                    "id": "logged-shadow",
                    "match": {"path_prefix": "/api/logged"},
                    "algo": "token",
                    "rate_per_sec": 1,
                    "burst": 1,
                    "shadow": True
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        with patch('middleware.logger') as mock_logger:
            # Exhaust rate limit
            for i in range(3):
                await rate_limiter.check_rate_limit(
                    path="/api/logged/test",
                    method="GET",
                    ip="192.168.1.100",
                    headers={}
                )
            
            # Should have logged shadow mode blocks
            mock_logger.info.assert_called()
            
            # Check that log message contains shadow mode information
            log_calls = mock_logger.info.call_args_list
            shadow_logs = [call for call in log_calls if 'Shadow mode' in str(call)]
            assert len(shadow_logs) > 0


class TestShadowModeWithPenaltyBox:
    """Test shadow mode interaction with penalty box."""
    
    @pytest.mark.asyncio
    async def test_shadow_mode_with_penalty_box(self):
        """Test that shadow mode doesn't trigger penalty box."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 1,
                "burst": 1,
                "shadow": False
            },
            "routes": [
                {
                    "id": "shadow-penalty",
                    "match": {"path_prefix": "/api/shadow"},
                    "algo": "token",
                    "rate_per_sec": 1,
                    "burst": 1,
                    "shadow": True,
                    "penalty_box": {
                        "enabled": True,
                        "fail_threshold": 3,
                        "ttl_sec": 60
                    }
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Make many requests that would normally trigger penalty box
        for i in range(10):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/shadow/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            # Should always be allowed, never enter penalty box
            assert allowed is True
            assert "X-RateLimit-Penalty-Until" not in headers


class TestShadowModeHeaderStyles:
    """Test shadow mode with different header styles."""
    
    @pytest.mark.asyncio
    async def test_shadow_mode_ietf_headers(self):
        """Test shadow mode with IETF header style."""
        config_data = {
            "defaults": {
                "algo": "token",
                "rate_per_sec": 1,
                "burst": 2,
                "headers_style": "ietf",
                "shadow": False
            },
            "routes": [
                {
                    "id": "ietf-shadow",
                    "match": {"path_prefix": "/api/ietf"},
                    "algo": "token",
                    "rate_per_sec": 1,
                    "burst": 1,
                    "shadow": True
                }
            ]
        }
        
        config = Mock(spec=RateLimiterConfig)
        config.defaults = config_data["defaults"]
        config.routes = config_data["routes"]
        
        storage = MemoryStorage()
        metrics = RateLimiterMetrics()
        rate_limiter = RateLimiter(config, storage, metrics)
        
        # Exhaust rate limit
        for i in range(3):
            allowed, headers, route_config = await rate_limiter.check_rate_limit(
                path="/api/ietf/test",
                method="GET",
                ip="192.168.1.100",
                headers={}
            )
            
            assert allowed is True
            
            # Should use IETF style shadow headers
            if i >= 1:  # After capacity exceeded
                assert "RateLimit-Shadow-Block" in headers
                assert headers["RateLimit-Shadow-Block"] == "true"


if __name__ == "__main__":
    pytest.main([__file__])