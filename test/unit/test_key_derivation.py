"""
Unit tests for key derivation functionality.
"""
import pytest
import sys
import os

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'libs'))

from keys import KeyDeriver, KeyDerivationError, Routematcher, create_request_context, extract_real_ip


class TestKeyDeriver:
    """Test key derivation from various sources."""
    
    def test_ip_based_key_derivation(self):
        """Test IP-based key derivation."""
        deriver = KeyDeriver("test-service")
        
        request_data = {
            "ip": "192.168.1.100",
            "headers": {},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        assert key == "test-service:test-route:ip:192.168.1.100"
    
    def test_ip_from_x_forwarded_for(self):
        """Test IP extraction from X-Forwarded-For header."""
        deriver = KeyDeriver()
        
        request_data = {
            "ip": "10.0.0.1",  # Internal IP
            "headers": {"X-Forwarded-For": "203.0.113.10, 192.168.1.1"},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        # Should use first IP from X-Forwarded-For
        assert key == "test-route:ip:203.0.113.10"
    
    def test_ip_from_x_real_ip(self):
        """Test IP extraction from X-Real-IP header."""
        deriver = KeyDeriver()
        
        request_data = {
            "ip": "10.0.0.1",
            "headers": {"X-Real-IP": "203.0.113.20"},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        assert key == "test-route:ip:203.0.113.20"
    
    def test_ip_precedence_order(self):
        """Test IP precedence: X-Forwarded-For > X-Real-IP > remote_addr."""
        deriver = KeyDeriver()
        
        request_data = {
            "ip": "10.0.0.1",
            "remote_addr": "10.0.0.2", 
            "headers": {
                "X-Forwarded-For": "203.0.113.10",
                "X-Real-IP": "203.0.113.20"
            },
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        # Should prefer X-Forwarded-For
        assert key == "test-route:ip:203.0.113.10"
    
    def test_jwt_subject_extraction(self):
        """Test JWT subject extraction from Authorization header."""
        deriver = KeyDeriver()
        
        # JWT payload: {"sub": "user123", "iat": 1640995200}
        jwt_token = "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIiwiaWF0IjoxNjQwOTk1MjAwfQ.signature"
        
        request_data = {
            "headers": {"Authorization": f"Bearer {jwt_token}"},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("jwt.sub", "test-route", request_data)
        
        assert key == "test-route:jwt.sub:user123"
    
    def test_jwt_from_x_jwt_header(self):
        """Test JWT extraction from X-JWT header."""
        deriver = KeyDeriver()
        
        jwt_token = "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyNDU2IiwiaWF0IjoxNjQwOTk1MjAwfQ.signature"
        
        request_data = {
            "headers": {"X-JWT": jwt_token},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("jwt.sub", "test-route", request_data)
        
        assert key == "test-route:jwt.sub:user456"
    
    def test_jwt_from_query_param(self):
        """Test JWT extraction from query parameter."""
        deriver = KeyDeriver()
        
        jwt_token = "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyNzg5IiwiaWF0IjoxNjQwOTk1MjAwfQ.signature"
        
        request_data = {
            "headers": {},
            "query_params": {"jwt": jwt_token},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("jwt.sub", "test-route", request_data)
        
        assert key == "test-route:jwt.sub:user789"
    
    def test_invalid_jwt_handling(self):
        """Test handling of invalid JWT tokens."""
        deriver = KeyDeriver()
        
        request_data = {
            "headers": {"Authorization": "Bearer invalid.jwt.token"},
            "path": "/api/test",
            "method": "GET"
        }
        
        with pytest.raises(KeyDerivationError, match="No valid JWT token found"):
            deriver.derive_key("jwt.sub", "test-route", request_data)
    
    def test_missing_jwt_subject(self):
        """Test JWT without subject claim."""
        deriver = KeyDeriver()
        
        # JWT without 'sub' claim
        jwt_token = "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJpYXQiOjE2NDA5OTUyMDB9.signature"
        
        request_data = {
            "headers": {"Authorization": f"Bearer {jwt_token}"},
            "path": "/api/test",
            "method": "GET"
        }
        
        with pytest.raises(KeyDerivationError, match="No valid JWT token found"):
            deriver.derive_key("jwt.sub", "test-route", request_data)
    
    def test_header_based_key_derivation(self):
        """Test header-based key derivation."""
        deriver = KeyDeriver()
        
        request_data = {
            "headers": {"X-Api-Key": "api-key-12345"},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("header:X-Api-Key", "test-route", request_data)
        
        assert key == "test-route:header_X-Api-Key:api-key-12345"
    
    def test_case_insensitive_header_lookup(self):
        """Test case-insensitive header lookup."""
        deriver = KeyDeriver()
        
        request_data = {
            "headers": {"x-api-key": "api-key-67890"},  # lowercase
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("header:X-Api-Key", "test-route", request_data)
        
        assert key == "test-route:header_X-Api-Key:api-key-67890"
    
    def test_missing_header_error(self):
        """Test error when required header is missing."""
        deriver = KeyDeriver()
        
        request_data = {
            "headers": {},
            "path": "/api/test",
            "method": "GET"
        }
        
        with pytest.raises(KeyDerivationError, match="Header 'X-Api-Key' not found"):
            deriver.derive_key("header:X-Api-Key", "test-route", request_data)
    
    def test_unknown_strategy_error(self):
        """Test error for unknown derivation strategy."""
        deriver = KeyDeriver()
        
        request_data = {
            "ip": "192.168.1.1",
            "headers": {},
            "path": "/api/test",
            "method": "GET"
        }
        
        with pytest.raises(KeyDerivationError, match="Unknown key derivation strategy"):
            deriver.derive_key("unknown:strategy", "test-route", request_data)
    
    def test_scope_prefix_handling(self):
        """Test scope prefix is correctly included."""
        deriver = KeyDeriver("my-service")
        
        request_data = {
            "ip": "192.168.1.1",
            "headers": {},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        assert key == "my-service:test-route:ip:192.168.1.1"
    
    def test_empty_scope_prefix(self):
        """Test behavior with empty scope prefix."""
        deriver = KeyDeriver("")
        
        request_data = {
            "ip": "192.168.1.1",
            "headers": {},
            "path": "/api/test",
            "method": "GET"
        }
        
        key = deriver.derive_key("ip", "test-route", request_data)
        
        assert key == "test-route:ip:192.168.1.1"


class TestRouteMatcher:
    """Test route matching functionality."""
    
    def test_path_prefix_matching(self):
        """Test path prefix matching."""
        matcher = Routematcher()
        
        route_config = {
            "id": "api-routes",
            "match": {"path_prefix": "/api/"}
        }
        
        # Should match
        assert matcher._matches_route("/api/users", "GET", route_config) is True
        assert matcher._matches_route("/api/orders/123", "POST", route_config) is True
        
        # Should not match
        assert matcher._matches_route("/health", "GET", route_config) is False
        assert matcher._matches_route("/", "GET", route_config) is False
    
    def test_regex_matching(self):
        """Test regex pattern matching."""
        matcher = Routematcher()
        
        route_config = {
            "id": "orders-routes",
            "match": {"regex": r"^/api/orders(/.*)?$"}
        }
        
        # Should match
        assert matcher._matches_route("/api/orders", "GET", route_config) is True
        assert matcher._matches_route("/api/orders/123", "GET", route_config) is True
        assert matcher._matches_route("/api/orders/123/items", "GET", route_config) is True
        
        # Should not match
        assert matcher._matches_route("/api/users", "GET", route_config) is False
        assert matcher._matches_route("/orders", "GET", route_config) is False
    
    def test_method_filtering(self):
        """Test HTTP method filtering."""
        matcher = Routematcher()
        
        route_config = {
            "id": "post-only",
            "match": {
                "path_prefix": "/api/",
                "methods": ["POST", "PUT"]
            }
        }
        
        # Should match
        assert matcher._matches_route("/api/users", "POST", route_config) is True
        assert matcher._matches_route("/api/users", "PUT", route_config) is True
        
        # Should not match
        assert matcher._matches_route("/api/users", "GET", route_config) is False
        assert matcher._matches_route("/api/users", "DELETE", route_config) is False
    
    def test_method_case_insensitive(self):
        """Test method matching is case insensitive."""
        matcher = Routematcher()
        
        route_config = {
            "id": "test",
            "match": {
                "path_prefix": "/api/",
                "methods": ["post", "get"]  # lowercase
            }
        }
        
        assert matcher._matches_route("/api/test", "POST", route_config) is True
        assert matcher._matches_route("/api/test", "GET", route_config) is True
        assert matcher._matches_route("/api/test", "put", route_config) is False
    
    def test_combined_matching(self):
        """Test combined path and method matching."""
        matcher = Routematcher()
        
        route_config = {
            "id": "specific-route",
            "match": {
                "path_prefix": "/api/orders",
                "methods": ["POST", "DELETE"]
            }
        }
        
        # Should match
        assert matcher._matches_route("/api/orders", "POST", route_config) is True
        assert matcher._matches_route("/api/orders/123", "DELETE", route_config) is True
        
        # Should not match - wrong path
        assert matcher._matches_route("/api/users", "POST", route_config) is False
        
        # Should not match - wrong method
        assert matcher._matches_route("/api/orders", "GET", route_config) is False
    
    def test_match_route_selection(self):
        """Test route selection from multiple configurations."""
        matcher = Routematcher()
        
        routes = [
            {
                "id": "health",
                "match": {"path_prefix": "/health"}
            },
            {
                "id": "api-general",
                "match": {"path_prefix": "/api/"}
            },
            {
                "id": "orders-specific",
                "match": {"regex": r"^/api/orders(/.*)?$"}
            }
        ]
        
        # Should match first applicable route
        result = matcher.match_route("/health", "GET", routes)
        assert result["id"] == "health"
        
        result = matcher.match_route("/api/users", "GET", routes)
        assert result["id"] == "api-general"
        
        result = matcher.match_route("/api/orders/123", "GET", routes)
        assert result["id"] == "api-general"  # First match wins
        
        # No match
        result = matcher.match_route("/unknown", "GET", routes)
        assert result is None


class TestUtilityFunctions:
    """Test utility functions."""
    
    def test_create_request_context(self):
        """Test request context creation."""
        context = create_request_context(
            ip="192.168.1.1",
            headers={"Authorization": "Bearer token"},
            path="/api/test",
            method="POST",
            query_params={"param": "value"}
        )
        
        expected = {
            "ip": "192.168.1.1",
            "remote_addr": "192.168.1.1",
            "headers": {"Authorization": "Bearer token"},
            "path": "/api/test",
            "method": "POST",
            "query_params": {"param": "value"}
        }
        
        assert context == expected
    
    def test_create_request_context_no_query_params(self):
        """Test request context creation without query params."""
        context = create_request_context(
            ip="192.168.1.1",
            headers={},
            path="/api/test",
            method="GET"
        )
        
        assert context["query_params"] == {}
    
    def test_extract_real_ip_x_forwarded_for(self):
        """Test real IP extraction with X-Forwarded-For."""
        headers = {"X-Forwarded-For": "203.0.113.1, 192.168.1.1"}
        
        ip = extract_real_ip(headers, "10.0.0.1")
        
        assert ip == "203.0.113.1"
    
    def test_extract_real_ip_x_real_ip(self):
        """Test real IP extraction with X-Real-IP."""
        headers = {"X-Real-IP": "203.0.113.2"}
        
        ip = extract_real_ip(headers, "10.0.0.1")
        
        assert ip == "203.0.113.2"
    
    def test_extract_real_ip_fallback(self):
        """Test fallback to remote address."""
        headers = {}
        
        ip = extract_real_ip(headers, "192.168.1.100")
        
        assert ip == "192.168.1.100"
    
    def test_extract_real_ip_unknown_values(self):
        """Test handling of 'unknown' values in headers."""
        headers = {
            "X-Forwarded-For": "unknown, 192.168.1.1",
            "X-Real-IP": "unknown"
        }
        
        ip = extract_real_ip(headers, "10.0.0.1")
        
        assert ip == "10.0.0.1"  # Should fall back to remote_addr


if __name__ == "__main__":
    pytest.main([__file__])