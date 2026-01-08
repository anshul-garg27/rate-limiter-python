"""
Unit tests for rate limit header formatting and styles.
"""
import pytest
import sys
import os

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'libs'))

from headers import RateLimitHeaders, HeaderStyle, parse_rate_limit_headers, create_rate_limit_response_headers
from algorithms import RateLimitResult


class TestRateLimitHeadersXStyle:
    """Test X-RateLimit-* style headers."""
    
    def test_x_ratelimit_allowed_request(self):
        """Test X-RateLimit headers for allowed request."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=True,
            remaining=15,
            reset_time_ms=1640995800000,  # 2022-01-01 12:30:00 UTC
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=20)
        
        expected = {
            "X-RateLimit-Limit": "20",
            "X-RateLimit-Remaining": "15",
            "X-RateLimit-Reset": "1640995800"
        }
        
        assert headers == expected
    
    def test_x_ratelimit_blocked_request(self):
        """Test X-RateLimit headers for blocked request."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=False,
            remaining=0,
            reset_time_ms=1640995800000,
            retry_after_ms=5000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10)
        
        expected = {
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": "1640995800",
            "Retry-After": "5"
        }
        
        assert headers == expected
    
    def test_x_ratelimit_with_policy_name(self):
        """Test X-RateLimit headers with policy name."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=True,
            remaining=8,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10, policy_name="api-orders")
        
        assert headers["X-RateLimit-Policy"] == "api-orders"
    
    def test_x_ratelimit_with_window_size(self):
        """Test X-RateLimit headers with window size."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=True,
            remaining=8,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10, window_size=60)
        
        assert headers["X-RateLimit-Window"] == "60"
    
    def test_x_ratelimit_with_cost(self):
        """Test X-RateLimit headers with non-default cost."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=True,
            remaining=5,
            reset_time_ms=1640995800000,
            cost_applied=3
        )
        
        headers = formatter.format_headers(result, limit=10)
        
        assert headers["X-RateLimit-Cost"] == "3"
    
    def test_x_ratelimit_no_cost_header_for_default(self):
        """Test that cost header is omitted for default cost of 1."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        result = RateLimitResult(
            allowed=True,
            remaining=5,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10)
        
        assert "X-RateLimit-Cost" not in headers


class TestRateLimitHeadersIETFStyle:
    """Test IETF RateLimit-* style headers."""
    
    def test_ietf_ratelimit_allowed_request(self):
        """Test IETF RateLimit headers for allowed request."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        result = RateLimitResult(
            allowed=True,
            remaining=15,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=20)
        
        expected = {
            "RateLimit-Limit": "20",
            "RateLimit-Remaining": "15",
            "RateLimit-Reset": "0"  # Should be calculated based on time until reset
        }
        
        assert headers["RateLimit-Limit"] == expected["RateLimit-Limit"]
        assert headers["RateLimit-Remaining"] == expected["RateLimit-Remaining"]
        assert "RateLimit-Reset" in headers
    
    def test_ietf_ratelimit_with_window(self):
        """Test IETF RateLimit headers with window size."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        result = RateLimitResult(
            allowed=True,
            remaining=15,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=20, window_size=60)
        
        assert headers["RateLimit-Limit"] == "20;w=60"
    
    def test_ietf_ratelimit_blocked_request(self):
        """Test IETF RateLimit headers for blocked request."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        result = RateLimitResult(
            allowed=False,
            remaining=0,
            reset_time_ms=1640995800000,
            retry_after_ms=5000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10)
        
        expected = {
            "RateLimit-Limit": "10",
            "RateLimit-Remaining": "0",
            "Retry-After": "5"
        }
        
        assert headers["RateLimit-Limit"] == expected["RateLimit-Limit"]
        assert headers["RateLimit-Remaining"] == expected["RateLimit-Remaining"]
        assert headers["Retry-After"] == expected["Retry-After"]
        assert "RateLimit-Reset" in headers
    
    def test_ietf_ratelimit_with_policy_name(self):
        """Test IETF RateLimit headers with policy name."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        result = RateLimitResult(
            allowed=True,
            remaining=8,
            reset_time_ms=1640995800000,
            cost_applied=1
        )
        
        headers = formatter.format_headers(result, limit=10, policy_name="api-orders")
        
        assert headers["RateLimit-Policy"] == "api-orders"


class TestQuotaHeaders:
    """Test quota header formatting."""
    
    def test_x_ratelimit_quota_headers(self):
        """Test X-RateLimit quota headers."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        headers = formatter.format_quota_headers(
            quota_limit=1000,
            quota_remaining=750,
            quota_reset_timestamp=1640999400
        )
        
        expected = {
            "X-RateLimit-Quota-Limit": "1000",
            "X-RateLimit-Quota-Remaining": "750",
            "X-RateLimit-Quota-Reset": "1640999400"
        }
        
        assert headers == expected
    
    def test_ietf_quota_headers(self):
        """Test IETF quota headers."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        headers = formatter.format_quota_headers(
            quota_limit=500,
            quota_remaining=200,
            quota_reset_timestamp=1640999400
        )
        
        expected = {
            "RateLimit-Quota-Limit": "500",
            "RateLimit-Quota-Remaining": "200",
            "RateLimit-Quota-Reset": "1640999400"
        }
        
        assert headers == expected


class TestPenaltyHeaders:
    """Test penalty box header formatting."""
    
    def test_x_ratelimit_penalty_headers(self):
        """Test X-RateLimit penalty headers."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        headers = formatter.format_penalty_headers(1640995860)
        
        assert headers == {"X-RateLimit-Penalty-Until": "1640995860"}
    
    def test_ietf_penalty_headers(self):
        """Test IETF penalty headers."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        headers = formatter.format_penalty_headers(1640995860)
        
        assert headers == {"RateLimit-Penalty-Until": "1640995860"}


class TestShadowHeaders:
    """Test shadow mode header formatting."""
    
    def test_x_ratelimit_shadow_headers_blocked(self):
        """Test X-RateLimit shadow headers for would-block scenario."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        headers = formatter.format_shadow_headers(would_block=True)
        
        assert headers == {"X-RateLimit-Shadow-Block": "true"}
    
    def test_x_ratelimit_shadow_headers_allowed(self):
        """Test X-RateLimit shadow headers for allowed scenario."""
        formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        
        headers = formatter.format_shadow_headers(would_block=False)
        
        assert headers == {}
    
    def test_ietf_shadow_headers_blocked(self):
        """Test IETF shadow headers for would-block scenario."""
        formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        headers = formatter.format_shadow_headers(would_block=True)
        
        assert headers == {"RateLimit-Shadow-Block": "true"}


class TestHeaderParsing:
    """Test header parsing functionality."""
    
    def test_parse_x_ratelimit_headers(self):
        """Test parsing X-RateLimit-* headers."""
        headers = {
            "X-RateLimit-Limit": "100",
            "X-RateLimit-Remaining": "75",
            "X-RateLimit-Reset": "1640995800",
            "Retry-After": "30"
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        expected = {
            "limit": 100,
            "remaining": 75,
            "reset": 1640995800,
            "retry_after": 30
        }
        
        assert parsed == expected
    
    def test_parse_ietf_headers(self):
        """Test parsing IETF RateLimit-* headers."""
        headers = {
            "RateLimit-Limit": "50;w=60",
            "RateLimit-Remaining": "25",
            "RateLimit-Reset": "45",
            "Retry-After": "15"
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        expected = {
            "limit": 50,
            "remaining": 25,
            "reset": 45,
            "retry_after": 15
        }
        
        assert parsed == expected
    
    def test_parse_case_insensitive_headers(self):
        """Test case-insensitive header parsing."""
        headers = {
            "x-ratelimit-limit": "200",
            "X-RATELIMIT-REMAINING": "150",
            "retry-after": "10"
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        expected = {
            "limit": 200,
            "remaining": 150,
            "retry_after": 10
        }
        
        assert parsed == expected
    
    def test_parse_missing_headers(self):
        """Test parsing with missing headers."""
        headers = {
            "Content-Type": "application/json"
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        assert parsed is None
    
    def test_parse_invalid_values(self):
        """Test parsing with invalid header values."""
        headers = {
            "X-RateLimit-Limit": "invalid",
            "X-RateLimit-Remaining": "50",
            "X-RateLimit-Reset": "not-a-number"
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        # Should only include valid values
        assert parsed == {"remaining": 50}
    
    def test_parse_ietf_limit_with_window(self):
        """Test parsing IETF limit header with window parameter."""
        headers = {
            "RateLimit-Limit": "100;w=3600;comment=\"hourly limit\""
        }
        
        parsed = parse_rate_limit_headers(headers)
        
        assert parsed == {"limit": 100}


class TestConvenienceFunctions:
    """Test convenience functions."""
    
    def test_create_rate_limit_response_headers_allowed(self):
        """Test convenience function for allowed request."""
        headers = create_rate_limit_response_headers(
            allowed=True,
            limit=100,
            remaining=75,
            reset_time_ms=1640995800000,
            style=HeaderStyle.X_RATELIMIT
        )
        
        expected = {
            "X-RateLimit-Limit": "100",
            "X-RateLimit-Remaining": "75",
            "X-RateLimit-Reset": "1640995800"
        }
        
        assert headers == expected
    
    def test_create_rate_limit_response_headers_blocked(self):
        """Test convenience function for blocked request."""
        headers = create_rate_limit_response_headers(
            allowed=False,
            limit=50,
            remaining=0,
            reset_time_ms=1640995800000,
            retry_after_ms=3000,
            style=HeaderStyle.IETF,
            policy_name="test-policy"
        )
        
        assert headers["RateLimit-Limit"] == "50"
        assert headers["RateLimit-Remaining"] == "0"
        assert headers["Retry-After"] == "3"
        assert headers["RateLimit-Policy"] == "test-policy"
    
    def test_get_client_rate_limit_info(self):
        """Test extracting client-friendly rate limit info."""
        headers = {
            "X-RateLimit-Limit": "100",
            "X-RateLimit-Remaining": "25",
            "X-RateLimit-Reset": "1640995800",
            "Retry-After": "60"
        }
        
        info = parse_rate_limit_headers(headers)
        
        expected = {
            "limit": 100,
            "remaining": 25,
            "reset": 1640995800,
            "retry_after": 60
        }
        
        assert info == expected
    
    def test_get_client_rate_limit_info_no_headers(self):
        """Test client info extraction with no rate limit headers."""
        headers = {
            "Content-Type": "application/json"
        }
        
        info = parse_rate_limit_headers(headers)
        
        assert info is None


class TestHeaderStyleValidation:
    """Test header style validation."""
    
    def test_valid_header_styles(self):
        """Test creating formatters with valid styles."""
        x_formatter = RateLimitHeaders(HeaderStyle.X_RATELIMIT)
        ietf_formatter = RateLimitHeaders(HeaderStyle.IETF)
        
        assert x_formatter.style == HeaderStyle.X_RATELIMIT
        assert ietf_formatter.style == HeaderStyle.IETF
    
    def test_invalid_header_style(self):
        """Test error with invalid header style."""
        with pytest.raises(ValueError, match="Unknown header style"):
            RateLimitHeaders("invalid-style")


if __name__ == "__main__":
    pytest.main([__file__])