"""
Rate limiting middleware for aiohttp applications.

Provides easy integration of rate limiting into aiohttp web applications.
"""
import asyncio
import os
import time
from typing import Dict, Any, Optional, Callable, Union
from aiohttp import web, ClientResponseError
from aiohttp.web_middlewares import _fix_request_current_app
import yaml
import logging

from algorithms import create_algorithm, RateLimitResult
from storage_memory import MemoryStorage
from storage_redis import RedisStorage
from keys import KeyDeriver, Routematcher, create_request_context, extract_real_ip
from headers import RateLimitHeaders, HeaderStyle
from metrics import get_metrics, RateLimiterMetrics
from utils import parse_env_bool, parse_env_int, parse_method_costs


logger = logging.getLogger(__name__)


class RateLimiterConfig:
    """Configuration for rate limiter middleware."""
    
    def __init__(self, config_path: str = "config/policies.yaml"):
        """
        Initialize configuration.
        
        Args:
            config_path: Path to policies configuration file
        """
        self.config_path = config_path
        self.config_data: Dict[str, Any] = {}
        self._load_config()
    
    def _load_config(self):
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, 'r') as f:
                self.config_data = yaml.safe_load(f)
        except Exception as e:
            logger.error(f"Failed to load config from {self.config_path}: {e}")
            # Use minimal default config
            self.config_data = {
                "defaults": {
                    "algo": "token",
                    "rate_per_sec": 10,
                    "burst": 30,
                    "headers_style": "x-ratelimit"
                },
                "routes": []
            }
    
    def reload(self) -> bool:
        """
        Reload configuration from file.
        
        Returns:
            True if reload successful, False otherwise
        """
        try:
            self._load_config()
            return True
        except Exception as e:
            logger.error(f"Failed to reload config: {e}")
            return False
    
    @property
    def defaults(self) -> Dict[str, Any]:
        """Get default configuration."""
        return self.config_data.get("defaults", {})
    
    @property
    def routes(self) -> list:
        """Get route configurations."""
        return self.config_data.get("routes", [])


class PenaltyBox:
    """Manages penalty box (temporary bans) for rate limiting violations."""
    
    def __init__(self, storage):
        """
        Initialize penalty box.
        
        Args:
            storage: Storage backend for tracking violations
        """
        self.storage = storage
    
    async def check_and_update(self, key: str, blocked: bool, config: Dict[str, Any]) -> bool:
        """
        Check penalty box status and update violation count.
        
        Args:
            key: Rate limiting key
            blocked: Whether request was blocked by rate limiting
            config: Penalty box configuration
            
        Returns:
            True if key is in penalty box (should be blocked)
        """
        if not config.get("enabled", False):
            return False
        
        penalty_key = f"penalty:{key}"
        threshold = config.get("fail_threshold", 5)
        ttl_sec = config.get("ttl_sec", 60)
        
        # Check if already in penalty box
        penalty_state = await self.storage.get(penalty_key)
        if penalty_state and penalty_state.tokens >= threshold:
            return True  # In penalty box
        
        # Update violation count if blocked
        if blocked:
            if penalty_state:
                new_violations = penalty_state.tokens + 1
            else:
                new_violations = 1
            
            # Create state to track violations
            from .algorithms import BucketState
            violation_state = BucketState(
                tokens=float(new_violations),
                last_update_time=time.time()
            )
            
            await self.storage.set(penalty_key, violation_state, ttl_sec)
            
            # Check if threshold reached
            if new_violations >= threshold:
                logger.warning(f"Key {key} entered penalty box after {new_violations} violations")
                return True
        
        return False


class RateLimiter:
    """
    Core rate limiter that coordinates algorithms, storage, and policies.
    """
    
    def __init__(self, config: RateLimiterConfig, 
                 storage: Union[MemoryStorage, RedisStorage],
                 metrics: Optional[RateLimiterMetrics] = None):
        """
        Initialize rate limiter.
        
        Args:
            config: Configuration object
            storage: Storage backend
            metrics: Metrics collector (optional)
        """
        self.config = config
        self.storage = storage
        self.metrics = metrics or get_metrics()
        
        self.key_deriver = KeyDeriver()
        self.route_matcher = Routematcher()
        self.penalty_box = PenaltyBox(storage)
        
        # Cache for algorithms (keyed by config hash)
        self._algorithm_cache: Dict[str, Any] = {}
    
    async def check_rate_limit(self, path: str, method: str, ip: str, 
                              headers: Dict[str, str],
                              query_params: Optional[Dict[str, str]] = None) -> tuple:
        """
        Check rate limit for a request.
        
        Args:
            path: Request path
            method: HTTP method
            ip: Client IP address
            headers: Request headers
            query_params: Query parameters (optional)
            
        Returns:
            Tuple of (allowed: bool, headers: dict, route_config: dict)
        """
        # Find matching route configuration
        route_config = self.route_matcher.match_route(path, method, self.config.routes)
        if not route_config:
            # Use defaults if no specific route matches
            route_config = {
                "id": "default",
                "key_derivation": self.config.defaults.get("key_derivation", "ip"),
                **self.config.defaults
            }
        
        route_id = route_config.get("id", "default")
        
        # Check if route is whitelisted
        if route_config.get("whitelist", False):
            return True, {}, route_config
        
        # Create request context
        request_context = create_request_context(ip, headers, path, method, query_params)
        
        # Derive rate limiting key
        key_strategy = route_config.get("key_derivation", "ip")
        try:
            rate_limit_key = self.key_deriver.derive_key(key_strategy, route_id, request_context)
        except Exception as e:
            logger.error(f"Key derivation failed: {e}")
            # Fall back to IP-based key
            rate_limit_key = f"{route_id}:ip:{extract_real_ip(headers, ip)}"
        
        # Get algorithm configuration
        algo_type = route_config.get("algo", self.config.defaults.get("algo", "token"))
        
        if algo_type == "token":
            rate_per_sec = route_config.get("rate_per_sec", self.config.defaults.get("rate_per_sec", 10))
            capacity = route_config.get("burst", self.config.defaults.get("burst", 30))
        else:  # leaky
            rate_per_sec = route_config.get("leak_per_sec", route_config.get("rate_per_sec", 
                                                                           self.config.defaults.get("rate_per_sec", 10)))
            capacity = route_config.get("capacity", route_config.get("burst", 
                                                                   self.config.defaults.get("burst", 30)))
        
        # Calculate request cost
        method_costs = parse_method_costs(route_config.get("method_costs"))
        cost = method_costs.get(method.upper(), route_config.get("cost", 1))
        
        # Check penalty box
        penalty_config = route_config.get("penalty_box", {})
        if await self.penalty_box.check_and_update(rate_limit_key, False, penalty_config):
            # Key is in penalty box
            self.metrics.record_penalty_box(route_id, "block")
            return False, self._create_penalty_headers(route_config), route_config
        
        # Perform rate limit check
        backend_name = "redis" if isinstance(self.storage, RedisStorage) else "memory"
        
        try:
            with self.metrics.time_storage_operation(backend_name, "eval"):
                result = await self._evaluate_rate_limit(
                    rate_limit_key, algo_type, rate_per_sec, capacity, cost
                )
        except Exception as e:
            logger.error(f"Rate limit evaluation failed: {e}")
            self.metrics.record_storage_error(backend_name, "eval", type(e).__name__)
            # Fail open - allow request
            return True, {}, route_config
        
        # Record metrics
        decision = "allow" if result.allowed else "block"
        self.metrics.record_request(
            route_id, decision, algo_type, backend_name,
            result.remaining, result.retry_after_ms
        )
        
        # Handle shadow mode
        shadow_mode = route_config.get("shadow", self.config.defaults.get("shadow", False))
        if shadow_mode and not result.allowed:
            self.metrics.record_shadow_block(route_id, algo_type)
            # In shadow mode, log but don't block
            logger.info(f"Shadow mode: would block {rate_limit_key} on route {route_id}")
            result.allowed = True
        
        # Update penalty box if request was blocked
        if not result.allowed:
            await self.penalty_box.check_and_update(rate_limit_key, True, penalty_config)
        
        # Generate response headers
        headers_style = route_config.get("headers_style", self.config.defaults.get("headers_style", "x-ratelimit"))
        response_headers = self._create_response_headers(result, route_config, headers_style, shadow_mode)
        
        return result.allowed, response_headers, route_config
    
    async def _evaluate_rate_limit(self, key: str, algo_type: str, rate_per_sec: float,
                                  capacity: int, cost: int) -> RateLimitResult:
        """Evaluate rate limit using appropriate storage backend."""
        if isinstance(self.storage, RedisStorage):
            if algo_type == "token":
                return await self.storage.evaluate_token_bucket(key, rate_per_sec, capacity, cost)
            else:  # leaky
                return await self.storage.evaluate_leaky_bucket(key, rate_per_sec, capacity, cost)
        else:
            # Memory storage - use algorithm objects
            algorithm = create_algorithm(algo_type, rate_per_sec, capacity)
            
            def update_func(current_state):
                if current_state is None:
                    current_state = algorithm.create_initial_state()
                result, new_state = algorithm.check_and_consume(current_state, cost)
                return new_state, result
            
            return await self.storage.atomic_update(key, update_func)
    
    def _create_response_headers(self, result: RateLimitResult, route_config: Dict[str, Any],
                                headers_style: str, shadow_mode: bool) -> Dict[str, str]:
        """Create rate limit response headers."""
        header_formatter = RateLimitHeaders(headers_style)
        
        # Get limit value for headers
        algo_type = route_config.get("algo", "token")
        if algo_type == "token":
            limit = route_config.get("burst", 30)
        else:
            limit = route_config.get("capacity", 30)
        
        headers = header_formatter.format_headers(
            result, limit, policy_name=route_config.get("id")
        )
        
        # Add shadow mode headers
        if shadow_mode and not result.allowed:
            headers.update(header_formatter.format_shadow_headers(True))
        
        return headers
    
    def _create_penalty_headers(self, route_config: Dict[str, Any]) -> Dict[str, str]:
        """Create headers for penalty box responses."""
        headers_style = route_config.get("headers_style", "x-ratelimit")
        header_formatter = RateLimitHeaders(headers_style)
        
        # Calculate penalty end time
        penalty_config = route_config.get("penalty_box", {})
        ttl_sec = penalty_config.get("ttl_sec", 60)
        penalty_until = int(time.time()) + ttl_sec
        
        headers = header_formatter.format_penalty_headers(penalty_until)
        headers["Retry-After"] = str(ttl_sec)
        
        return headers


@web.middleware
async def rate_limiter_middleware(request: web.Request, handler: Callable) -> web.Response:
    """
    aiohttp middleware for rate limiting.
    
    Usage:
        app = web.Application(middlewares=[rate_limiter_middleware])
        app['rate_limiter'] = rate_limiter_instance
    """
    # Get rate limiter from app context
    rate_limiter = request.app.get('rate_limiter')
    if not rate_limiter:
        # No rate limiter configured, proceed normally
        return await handler(request)
    
    # Extract request information
    path = request.path
    method = request.method
    ip = extract_real_ip(dict(request.headers), request.remote or "127.0.0.1")
    headers = dict(request.headers)
    query_params = dict(request.query)
    
    # Check rate limit
    try:
        with rate_limiter.metrics.time_request(path, "unknown"):
            allowed, response_headers, route_config = await rate_limiter.check_rate_limit(
                path, method, ip, headers, query_params
            )
        
        if not allowed:
            # Create 429 response with rate limit headers
            response = web.Response(
                status=429,
                text="Rate limit exceeded",
                headers=response_headers
            )
            
            with rate_limiter.metrics.time_request(path, "block"):
                pass  # Just record the timing
            
            return response
        else:
            # Proceed with request and add headers to response
            with rate_limiter.metrics.time_request(path, "allow"):
                response = await handler(request)
            
            # Add rate limit headers to successful response
            for key, value in response_headers.items():
                response.headers[key] = value
            
            return response
            
    except Exception as e:
        logger.error(f"Rate limiter middleware error: {e}")
        # Fail open - allow request to proceed
        return await handler(request)


def create_rate_limiter(config_path: str = "config/policies.yaml", 
                       with_redis: Optional[bool] = None,
                       redis_url: str = "redis://localhost:6379") -> RateLimiter:
    """
    Factory function to create a rate limiter instance.
    
    Args:
        config_path: Path to policies configuration
        with_redis: Use Redis storage (None = auto-detect from env)
        redis_url: Redis connection URL
        
    Returns:
        Configured RateLimiter instance
    """
    # Load configuration
    config = RateLimiterConfig(config_path)
    
    # Determine storage backend
    if with_redis is None:
        with_redis = parse_env_bool('WITH_REDIS', False)
    
    if with_redis:
        storage = RedisStorage(redis_url)
    else:
        storage = MemoryStorage()
    
    # Get metrics instance
    metrics = get_metrics()
    
    return RateLimiter(config, storage, metrics)


async def setup_rate_limiter_app(app: web.Application, rate_limiter: RateLimiter):
    """
    Setup rate limiter for an aiohttp application.
    
    Args:
        app: aiohttp Application instance
        rate_limiter: RateLimiter instance
    """
    app['rate_limiter'] = rate_limiter
    
    # Connect storage on startup
    if isinstance(rate_limiter.storage, RedisStorage):
        await rate_limiter.storage.connect()
    
    # Setup cleanup on shutdown
    async def cleanup_storage(app):
        if isinstance(rate_limiter.storage, RedisStorage):
            await rate_limiter.storage.disconnect()
    
    app.on_cleanup.append(cleanup_storage)