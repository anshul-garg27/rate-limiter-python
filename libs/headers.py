"""
Rate limit header formatting for HTTP responses.

Supports both X-RateLimit-* and IETF RateLimit-* header styles.
"""
from typing import Dict, Optional, Union
from algorithms import RateLimitResult
from utils import format_rate_limit_value, calculate_retry_after


class HeaderStyle:
    """Constants for header styles."""
    X_RATELIMIT = "x-ratelimit"
    IETF = "ietf"


class RateLimitHeaders:
    """
    Generates rate limit headers for HTTP responses.
    
    Supports two header styles:
    1. X-RateLimit-* (traditional)
    2. RateLimit-* (IETF draft style)
    """
    
    def __init__(self, style: str = HeaderStyle.X_RATELIMIT):
        """
        Initialize header formatter.
        
        Args:
            style: Header style ("x-ratelimit" or "ietf")
        """
        if style not in [HeaderStyle.X_RATELIMIT, HeaderStyle.IETF]:
            raise ValueError(f"Unknown header style: {style}")
        
        self.style = style
    
    def format_headers(self, result: RateLimitResult, limit: int, 
                      window_size: Optional[int] = None,
                      policy_name: Optional[str] = None) -> Dict[str, str]:
        """
        Format rate limit headers based on result.
        
        Args:
            result: Rate limit check result
            limit: Rate limit (requests per window)
            window_size: Window size in seconds (optional)
            policy_name: Policy name for identification (optional)
            
        Returns:
            Dictionary of headers to add to response
        """
        headers = {}
        
        if self.style == HeaderStyle.X_RATELIMIT:
            headers.update(self._format_x_ratelimit_headers(result, limit, window_size, policy_name))
        elif self.style == HeaderStyle.IETF:
            headers.update(self._format_ietf_headers(result, limit, window_size, policy_name))
        
        # Add Retry-After for blocked requests (standard across both styles)
        if not result.allowed and result.retry_after_ms is not None:
            retry_after_seconds = max(1, int(result.retry_after_ms / 1000))
            headers["Retry-After"] = str(retry_after_seconds)
        
        return headers
    
    def _format_x_ratelimit_headers(self, result: RateLimitResult, limit: int,
                                   window_size: Optional[int] = None,
                                   policy_name: Optional[str] = None) -> Dict[str, str]:
        """Format X-RateLimit-* style headers."""
        headers = {
            "X-RateLimit-Limit": format_rate_limit_value(limit),
            "X-RateLimit-Remaining": format_rate_limit_value(result.remaining),
        }
        
        # Reset time as Unix timestamp
        reset_timestamp = int(result.reset_time_ms / 1000)
        headers["X-RateLimit-Reset"] = str(reset_timestamp)
        
        # Optional window size
        if window_size is not None:
            headers["X-RateLimit-Window"] = str(window_size)
        
        # Optional policy identification
        if policy_name:
            headers["X-RateLimit-Policy"] = policy_name
        
        # Request cost (if not 1)
        if result.cost_applied != 1:
            headers["X-RateLimit-Cost"] = str(result.cost_applied)
        
        return headers
    
    def _format_ietf_headers(self, result: RateLimitResult, limit: int,
                            window_size: Optional[int] = None,
                            policy_name: Optional[str] = None) -> Dict[str, str]:
        """
        Format IETF RateLimit-* style headers.
        
        Based on: https://datatracker.ietf.org/doc/draft-ietf-httpapi-ratelimit-headers/
        """
        headers = {}
        
        # Main rate limit header
        if window_size is not None:
            headers["RateLimit-Limit"] = f"{limit};w={window_size}"
        else:
            headers["RateLimit-Limit"] = str(limit)
        
        headers["RateLimit-Remaining"] = format_rate_limit_value(result.remaining)
        
        # Reset time as seconds until reset
        now_ms = result.reset_time_ms - (result.retry_after_ms or 0)
        reset_in_seconds = max(0, int((result.reset_time_ms - now_ms) / 1000))
        headers["RateLimit-Reset"] = str(reset_in_seconds)
        
        # Optional policy identification
        if policy_name:
            headers["RateLimit-Policy"] = policy_name
        
        return headers
    
    def format_quota_headers(self, quota_limit: int, quota_remaining: int,
                           quota_reset_timestamp: int) -> Dict[str, str]:
        """
        Format quota headers for longer-term limits (daily, monthly, etc.).
        
        Args:
            quota_limit: Total quota limit
            quota_remaining: Remaining quota
            quota_reset_timestamp: Unix timestamp when quota resets
            
        Returns:
            Dictionary of quota headers
        """
        headers = {}
        
        if self.style == HeaderStyle.X_RATELIMIT:
            headers.update({
                "X-RateLimit-Quota-Limit": str(quota_limit),
                "X-RateLimit-Quota-Remaining": str(quota_remaining),
                "X-RateLimit-Quota-Reset": str(quota_reset_timestamp)
            })
        elif self.style == HeaderStyle.IETF:
            headers.update({
                "RateLimit-Quota-Limit": str(quota_limit),
                "RateLimit-Quota-Remaining": str(quota_remaining),
                "RateLimit-Quota-Reset": str(quota_reset_timestamp)
            })
        
        return headers
    
    def format_penalty_headers(self, penalty_until_timestamp: int) -> Dict[str, str]:
        """
        Format headers for penalty box (temporary bans).
        
        Args:
            penalty_until_timestamp: Unix timestamp when penalty expires
            
        Returns:
            Dictionary of penalty headers
        """
        headers = {}
        
        if self.style == HeaderStyle.X_RATELIMIT:
            headers["X-RateLimit-Penalty-Until"] = str(penalty_until_timestamp)
        elif self.style == HeaderStyle.IETF:
            headers["RateLimit-Penalty-Until"] = str(penalty_until_timestamp)
        
        return headers
    
    def format_shadow_headers(self, would_block: bool) -> Dict[str, str]:
        """
        Format headers for shadow mode (log-only).
        
        Args:
            would_block: Whether request would have been blocked
            
        Returns:
            Dictionary of shadow mode headers
        """
        headers = {}
        
        if would_block:
            if self.style == HeaderStyle.X_RATELIMIT:
                headers["X-RateLimit-Shadow-Block"] = "true"
            elif self.style == HeaderStyle.IETF:
                headers["RateLimit-Shadow-Block"] = "true"
        
        return headers


def parse_rate_limit_headers(headers: Dict[str, str]) -> Optional[Dict[str, Union[int, float]]]:
    """
    Parse rate limit headers from a response.
    
    Args:
        headers: Response headers
        
    Returns:
        Parsed rate limit information or None
    """
    # Normalize header names for lookup
    normalized = {k.lower(): v for k, v in headers.items()}
    
    result = {}
    
    # Try X-RateLimit-* style first
    if "x-ratelimit-limit" in normalized:
        try:
            result["limit"] = int(normalized["x-ratelimit-limit"])
        except ValueError:
            pass
    
    if "x-ratelimit-remaining" in normalized:
        try:
            result["remaining"] = int(normalized["x-ratelimit-remaining"])
        except ValueError:
            pass
    
    if "x-ratelimit-reset" in normalized:
        try:
            result["reset"] = int(normalized["x-ratelimit-reset"])
        except ValueError:
            pass
    
    # Try IETF style
    if "ratelimit-limit" in normalized:
        try:
            limit_header = normalized["ratelimit-limit"]
            # Parse "limit;w=window" format
            if ";" in limit_header:
                limit_part = limit_header.split(";")[0]
                result["limit"] = int(limit_part)
            else:
                result["limit"] = int(limit_header)
        except ValueError:
            pass
    
    if "ratelimit-remaining" in normalized:
        try:
            result["remaining"] = int(normalized["ratelimit-remaining"])
        except ValueError:
            pass
    
    if "ratelimit-reset" in normalized:
        try:
            result["reset"] = int(normalized["ratelimit-reset"])
        except ValueError:
            pass
    
    # Parse Retry-After
    if "retry-after" in normalized:
        try:
            result["retry_after"] = int(normalized["retry-after"])
        except ValueError:
            pass
    
    return result if result else None


def create_rate_limit_response_headers(allowed: bool, limit: int, remaining: int,
                                     reset_time_ms: int, retry_after_ms: Optional[int] = None,
                                     style: str = HeaderStyle.X_RATELIMIT,
                                     policy_name: Optional[str] = None) -> Dict[str, str]:
    """
    Convenience function to create rate limit headers.
    
    Args:
        allowed: Whether request was allowed
        limit: Rate limit
        remaining: Remaining requests
        reset_time_ms: Reset time in milliseconds
        retry_after_ms: Retry after in milliseconds (for blocked requests)
        style: Header style
        policy_name: Policy name
        
    Returns:
        Dictionary of headers
    """
    # Create a mock result
    result = RateLimitResult(
        allowed=allowed,
        remaining=remaining,
        reset_time_ms=reset_time_ms,
        retry_after_ms=retry_after_ms
    )
    
    formatter = RateLimitHeaders(style)
    return formatter.format_headers(result, limit, policy_name=policy_name)


def get_client_rate_limit_info(headers: Dict[str, str]) -> Dict[str, Optional[int]]:
    """
    Extract rate limit information that clients can use for backoff.
    
    Args:
        headers: Response headers
        
    Returns:
        Dictionary with limit, remaining, reset, retry_after
    """
    parsed = parse_rate_limit_headers(headers)
    
    if not parsed:
        return {
            "limit": None,
            "remaining": None,
            "reset": None,
            "retry_after": None
        }
    
    return {
        "limit": parsed.get("limit"),
        "remaining": parsed.get("remaining"),
        "reset": parsed.get("reset"),
        "retry_after": parsed.get("retry_after")
    }