"""
Key derivation for rate limiting based on IP, JWT subject, or header values.

Supports route-scoped keys and various extraction methods.
"""
import re
import json
import base64
from typing import Optional, Dict, Any, Tuple
from urllib.parse import urlparse
import jwt


class KeyDerivationError(Exception):
    """Raised when key derivation fails."""
    pass


class KeyDeriver:
    """
    Handles key derivation for rate limiting.
    
    Supports multiple derivation strategies:
    - ip: Use client IP address
    - jwt.sub: Extract subject from JWT token (no signature verification)
    - header:X-Header-Name: Extract value from specific header
    """
    
    def __init__(self, scope_prefix: str = ""):
        """
        Initialize key deriver.
        
        Args:
            scope_prefix: Optional prefix for all keys (e.g., service name)
        """
        self.scope_prefix = scope_prefix
    
    def derive_key(self, strategy: str, route_id: str, request_data: Dict[str, Any]) -> str:
        """
        Derive a rate limiting key.
        
        Args:
            strategy: Key derivation strategy (ip, jwt.sub, header:X-Name)
            route_id: Route identifier for scoping
            request_data: Request context (ip, headers, etc.)
            
        Returns:
            Derived key string
            
        Raises:
            KeyDerivationError: If key derivation fails
        """
        try:
            if strategy == "ip":
                actor = self._extract_ip(request_data)
            elif strategy == "jwt.sub":
                actor = self._extract_jwt_subject(request_data)
            elif strategy.startswith("header:"):
                header_name = strategy[7:]  # Remove "header:" prefix
                actor = self._extract_header(request_data, header_name)
            else:
                raise KeyDerivationError(f"Unknown key derivation strategy: {strategy}")
            
            if not actor:
                raise KeyDerivationError(f"Failed to extract actor using strategy: {strategy}")
            
            # Build scoped key: [prefix:]route_id:strategy:actor
            key_parts = []
            if self.scope_prefix:
                key_parts.append(self.scope_prefix)
            key_parts.extend([route_id, strategy.replace(":", "_"), actor])
            
            return ":".join(key_parts)
            
        except Exception as e:
            raise KeyDerivationError(f"Key derivation failed for strategy {strategy}: {str(e)}")
    
    def _extract_ip(self, request_data: Dict[str, Any]) -> str:
        """
        Extract IP address from request data.
        
        Checks multiple sources in order:
        1. X-Forwarded-For header (first IP)
        2. X-Real-IP header
        3. Remote address
        """
        headers = request_data.get("headers", {})
        
        # Check X-Forwarded-For (take first IP)
        forwarded_for = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
        if forwarded_for:
            # Take the first IP from comma-separated list
            first_ip = forwarded_for.split(",")[0].strip()
            if self._is_valid_ip(first_ip):
                return first_ip
        
        # Check X-Real-IP
        real_ip = headers.get("x-real-ip") or headers.get("X-Real-IP")
        if real_ip and self._is_valid_ip(real_ip):
            return real_ip
        
        # Fall back to remote address
        remote_addr = request_data.get("remote_addr") or request_data.get("ip")
        if remote_addr and self._is_valid_ip(remote_addr):
            return remote_addr
        
        raise KeyDerivationError("No valid IP address found in request")
    
    def _extract_jwt_subject(self, request_data: Dict[str, Any]) -> str:
        """
        Extract subject from JWT token (no verification).
        
        Looks for JWT in:
        1. Authorization header (Bearer token)
        2. X-JWT header
        3. jwt query parameter (from query_params if available)
        """
        headers = request_data.get("headers", {})
        
        # Check Authorization header
        auth_header = headers.get("authorization") or headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:]  # Remove "Bearer " prefix
            subject = self._decode_jwt_subject(token)
            if subject:
                return subject
        
        # Check X-JWT header
        jwt_header = headers.get("x-jwt") or headers.get("X-JWT")
        if jwt_header:
            subject = self._decode_jwt_subject(jwt_header)
            if subject:
                return subject
        
        # Check query parameters (if provided)
        query_params = request_data.get("query_params", {})
        jwt_param = query_params.get("jwt")
        if jwt_param:
            subject = self._decode_jwt_subject(jwt_param)
            if subject:
                return subject
        
        raise KeyDerivationError("No valid JWT token found or JWT missing subject")
    
    def _extract_header(self, request_data: Dict[str, Any], header_name: str) -> str:
        """Extract value from specific header."""
        headers = request_data.get("headers", {})
        
        # Try exact match first
        value = headers.get(header_name)
        if value:
            return str(value).strip()
        
        # Try case-insensitive match
        for key, val in headers.items():
            if key.lower() == header_name.lower():
                return str(val).strip()
        
        raise KeyDerivationError(f"Header '{header_name}' not found")
    
    def _decode_jwt_subject(self, token: str) -> Optional[str]:
        """
        Decode JWT subject without verification.
        
        This is for rate limiting purposes only - do not use for authentication.
        """
        try:
            # JWT has 3 parts separated by dots
            parts = token.split(".")
            if len(parts) != 3:
                return None
            
            # Decode payload (second part)
            payload_encoded = parts[1]
            
            # Add padding if needed
            padding = 4 - (len(payload_encoded) % 4)
            if padding != 4:
                payload_encoded += "=" * padding
            
            payload_json = base64.b64decode(payload_encoded)
            payload = json.loads(payload_json)
            
            # Extract subject
            subject = payload.get("sub")
            return str(subject) if subject else None
            
        except Exception:
            return None
    
    def _is_valid_ip(self, ip_str: str) -> bool:
        """Basic IP address validation."""
        if not ip_str:
            return False
        
        # Basic IPv4 validation
        parts = ip_str.split(".")
        if len(parts) == 4:
            try:
                return all(0 <= int(part) <= 255 for part in parts)
            except ValueError:
                pass
        
        # Basic IPv6 validation (simplified)
        if ":" in ip_str:
            return len(ip_str) <= 39  # Max IPv6 length
        
        return False


class Routematcher:
    """
    Matches incoming requests to configured routes.
    """
    
    def __init__(self):
        self._compiled_regexes: Dict[str, re.Pattern] = {}
    
    def match_route(self, path: str, method: str, route_configs: list) -> Optional[Dict[str, Any]]:
        """
        Find the first matching route configuration.
        
        Args:
            path: Request path
            method: HTTP method
            route_configs: List of route configurations
            
        Returns:
            Matching route config or None
        """
        for route_config in route_configs:
            if self._matches_route(path, method, route_config):
                return route_config
        
        return None
    
    def _matches_route(self, path: str, method: str, route_config: Dict[str, Any]) -> bool:
        """Check if request matches a specific route configuration."""
        match_config = route_config.get("match", {})
        
        # Check path prefix
        path_prefix = match_config.get("path_prefix")
        if path_prefix and not path.startswith(path_prefix):
            return False
        
        # Check regex pattern
        regex_pattern = match_config.get("regex")
        if regex_pattern:
            pattern = self._get_compiled_regex(regex_pattern)
            if not pattern.match(path):
                return False
        
        # Check HTTP method (if specified)
        allowed_methods = match_config.get("methods")
        if allowed_methods and method.upper() not in [m.upper() for m in allowed_methods]:
            return False
        
        return True
    
    def _get_compiled_regex(self, pattern: str) -> re.Pattern:
        """Get compiled regex pattern (cached)."""
        if pattern not in self._compiled_regexes:
            self._compiled_regexes[pattern] = re.compile(pattern)
        return self._compiled_regexes[pattern]


def create_request_context(ip: str, headers: Dict[str, str], 
                         path: str, method: str, 
                         query_params: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    Create a request context dictionary for key derivation.
    
    Args:
        ip: Client IP address
        headers: Request headers
        path: Request path
        method: HTTP method
        query_params: Optional query parameters
        
    Returns:
        Request context dictionary
    """
    return {
        "ip": ip,
        "remote_addr": ip,
        "headers": headers,
        "path": path,
        "method": method,
        "query_params": query_params or {}
    }


def normalize_header_name(name: str) -> str:
    """Normalize header name for consistent lookups."""
    return name.lower().replace("_", "-")


def extract_real_ip(headers: Dict[str, str], remote_addr: str) -> str:
    """
    Extract the real client IP considering proxies.
    
    Priority:
    1. X-Forwarded-For (first IP)
    2. X-Real-IP
    3. Remote address
    """
    # Normalize headers for lookup
    normalized_headers = {normalize_header_name(k): v for k, v in headers.items()}
    
    # Check X-Forwarded-For
    forwarded_for = normalized_headers.get("x-forwarded-for")
    if forwarded_for:
        first_ip = forwarded_for.split(",")[0].strip()
        if first_ip and first_ip != "unknown":
            return first_ip
    
    # Check X-Real-IP
    real_ip = normalized_headers.get("x-real-ip")
    if real_ip and real_ip != "unknown":
        return real_ip
    
    return remote_addr