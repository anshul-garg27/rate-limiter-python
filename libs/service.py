"""
Standalone rate limiter service for out-of-process use.

Provides HTTP API for rate limiting decisions and administration.
"""
import json
import logging
import asyncio
import os
from typing import Dict, Any, Optional
from aiohttp import web, ClientSession
from aiohttp.web_response import Response

from middleware import RateLimiter, create_rate_limiter
from metrics import get_metrics
from utils import parse_env_bool, parse_env_int


logger = logging.getLogger(__name__)


class RateLimiterService:
    """
    Standalone rate limiter service.
    
    Provides REST API for rate limiting checks and administration.
    """
    
    def __init__(self, rate_limiter: RateLimiter):
        """
        Initialize rate limiter service.
        
        Args:
            rate_limiter: RateLimiter instance
        """
        self.rate_limiter = rate_limiter
        self.metrics = rate_limiter.metrics
        
    async def check_rate_limit(self, request: web.Request) -> web.Response:
        """
        Handle rate limit check requests.
        
        POST /v1/check
        {
            "route": "/api/orders",
            "method": "POST", 
            "ip": "192.168.1.100",
            "headers": {"Authorization": "Bearer xxx", "X-Api-Key": "key123"},
            "query_params": {"user_id": "123"}
        }
        
        Returns:
        {
            "allowed": true,
            "headers": {"X-RateLimit-Limit": "10", ...},
            "route_config": {...}
        }
        """
        try:
            data = await request.json()
        except Exception:
            return web.json_response(
                {"error": "Invalid JSON in request body"},
                status=400
            )
        
        # Validate required fields
        required_fields = ["route", "method", "ip"]
        for field in required_fields:
            if field not in data:
                return web.json_response(
                    {"error": f"Missing required field: {field}"},
                    status=400
                )
        
        route = data["route"]
        method = data["method"]
        ip = data["ip"]
        headers = data.get("headers", {})
        query_params = data.get("query_params", {})
        
        try:
            allowed, response_headers, route_config = await self.rate_limiter.check_rate_limit(
                route, method, ip, headers, query_params
            )
            
            return web.json_response({
                "allowed": allowed,
                "headers": response_headers,
                "route_config": {
                    "id": route_config.get("id", "default"),
                    "algo": route_config.get("algo", "token"),
                    "rate_per_sec": route_config.get("rate_per_sec", 10),
                    "burst": route_config.get("burst", 30)
                }
            })
            
        except Exception as e:
            logger.error(f"Rate limit check failed: {e}")
            return web.json_response(
                {"error": "Rate limit check failed", "details": str(e)},
                status=500
            )
    
    async def get_policies(self, request: web.Request) -> web.Response:
        """
        Get effective rate limiting policies.
        
        GET /admin/policies
        """
        try:
            config_data = {
                "defaults": self.rate_limiter.config.defaults,
                "routes": self.rate_limiter.config.routes
            }
            return web.json_response(config_data)
        except Exception as e:
            return web.json_response(
                {"error": "Failed to get policies", "details": str(e)},
                status=500
            )
    
    async def reload_policies(self, request: web.Request) -> web.Response:
        """
        Reload policies from configuration file.
        
        POST /admin/reload
        """
        try:
            success = self.rate_limiter.config.reload()
            self.metrics.record_policy_reload(success)
            
            if success:
                return web.json_response({"status": "success", "message": "Policies reloaded"})
            else:
                return web.json_response(
                    {"status": "error", "message": "Failed to reload policies"},
                    status=500
                )
        except Exception as e:
            self.metrics.record_policy_reload(False)
            return web.json_response(
                {"error": "Reload failed", "details": str(e)},
                status=500
            )
    
    async def get_hot_keys(self, request: web.Request) -> web.Response:
        """
        Get hot keys (most active rate limiting keys).
        
        GET /admin/keys/hot?limit=10
        """
        try:
            limit = int(request.query.get("limit", 10))
            limit = max(1, min(100, limit))  # Clamp between 1 and 100
            
            if hasattr(self.rate_limiter.storage, 'get_hot_keys'):
                hot_keys = await self.rate_limiter.storage.get_hot_keys(limit)
            else:
                hot_keys = []
            
            return web.json_response({"hot_keys": hot_keys})
            
        except Exception as e:
            return web.json_response(
                {"error": "Failed to get hot keys", "details": str(e)},
                status=500
            )
    
    async def reset_key(self, request: web.Request) -> web.Response:
        """
        Reset (delete) a specific rate limiting key.
        
        POST /admin/keys/reset
        {
            "key": "route_id:ip:192.168.1.100"
        }
        """
        try:
            data = await request.json()
            key = data.get("key")
            
            if not key:
                return web.json_response(
                    {"error": "Missing required field: key"},
                    status=400
                )
            
            if hasattr(self.rate_limiter.storage, 'reset_key'):
                success = await self.rate_limiter.storage.reset_key(key)
            elif hasattr(self.rate_limiter.storage, 'delete'):
                success = await self.rate_limiter.storage.delete(key)
            else:
                success = False
            
            return web.json_response({
                "status": "success" if success else "not_found",
                "key": key,
                "reset": success
            })
            
        except Exception as e:
            return web.json_response(
                {"error": "Failed to reset key", "details": str(e)},
                status=500
            )
    
    async def toggle_shadow_mode(self, request: web.Request) -> web.Response:
        """
        Toggle shadow mode for a route.
        
        POST /admin/shadow
        {
            "route_id": "orders-user",
            "shadow": true
        }
        """
        try:
            data = await request.json()
            route_id = data.get("route_id")
            shadow = data.get("shadow")
            
            if route_id is None or shadow is None:
                return web.json_response(
                    {"error": "Missing required fields: route_id, shadow"},
                    status=400
                )
            
            # Find and update route configuration
            routes = self.rate_limiter.config.routes
            updated = False
            
            for route in routes:
                if route.get("id") == route_id:
                    route["shadow"] = bool(shadow)
                    updated = True
                    break
            
            if not updated:
                return web.json_response(
                    {"error": f"Route not found: {route_id}"},
                    status=404
                )
            
            return web.json_response({
                "status": "success",
                "route_id": route_id,
                "shadow": bool(shadow)
            })
            
        except Exception as e:
            return web.json_response(
                {"error": "Failed to toggle shadow mode", "details": str(e)},
                status=500
            )
    
    async def get_metrics(self, request: web.Request) -> web.Response:
        """
        Get Prometheus metrics.
        
        GET /metrics
        """
        try:
            metrics_data = self.metrics.get_metrics_data()
            return web.Response(
                body=metrics_data,
                content_type=self.metrics.get_content_type()
            )
        except Exception as e:
            logger.error(f"Failed to get metrics: {e}")
            return web.Response(text="Failed to get metrics", status=500)
    
    async def get_stats(self, request: web.Request) -> web.Response:
        """
        Get rate limiter statistics.
        
        GET /admin/stats
        """
        try:
            storage_stats = await self.rate_limiter.storage.get_stats()
            
            stats = {
                "storage": storage_stats,
                "config": {
                    "routes_count": len(self.rate_limiter.config.routes),
                    "config_path": self.rate_limiter.config.config_path
                }
            }
            
            return web.json_response(stats)
            
        except Exception as e:
            return web.json_response(
                {"error": "Failed to get stats", "details": str(e)},
                status=500
            )
    
    async def health_check(self, request: web.Request) -> web.Response:
        """
        Health check endpoint.
        
        GET /healthz
        """
        try:
            # Check storage health
            storage_healthy = True
            if hasattr(self.rate_limiter.storage, 'health_check'):
                storage_healthy = await self.rate_limiter.storage.health_check()
            
            status = 200 if storage_healthy else 503
            
            return web.json_response({
                "status": "healthy" if storage_healthy else "unhealthy",
                "storage": "healthy" if storage_healthy else "unhealthy",
                "timestamp": asyncio.get_event_loop().time()
            }, status=status)
            
        except Exception as e:
            return web.json_response({
                "status": "unhealthy",
                "error": str(e),
                "timestamp": asyncio.get_event_loop().time()
            }, status=503)


def create_app(rate_limiter: RateLimiter) -> web.Application:
    """
    Create aiohttp application for rate limiter service.
    
    Args:
        rate_limiter: RateLimiter instance
        
    Returns:
        Configured aiohttp Application
    """
    app = web.Application()
    service = RateLimiterService(rate_limiter)
    
    # Rate limiting API
    app.router.add_post('/v1/check', service.check_rate_limit)
    
    # Admin API
    app.router.add_get('/admin/policies', service.get_policies)
    app.router.add_post('/admin/reload', service.reload_policies)
    app.router.add_get('/admin/keys/hot', service.get_hot_keys)
    app.router.add_post('/admin/keys/reset', service.reset_key)
    app.router.add_post('/admin/shadow', service.toggle_shadow_mode)
    app.router.add_get('/admin/stats', service.get_stats)
    
    # Observability
    app.router.add_get('/metrics', service.get_metrics)
    app.router.add_get('/healthz', service.health_check)
    
    # CORS for admin UI (if needed)
    async def cors_middleware(request, handler):
        if request.method == 'OPTIONS':
            headers = {
                'Access-Control-Allow-Origin': '*',
                'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                'Access-Control-Allow-Headers': 'Content-Type',
            }
            return web.Response(headers=headers)
        
        response = await handler(request)
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response
    
    app.middlewares.append(cors_middleware)
    
    return app


async def run_service(config_path: str = "config/policies.yaml",
                     port: int = 8085,
                     host: str = "0.0.0.0"):
    """
    Run the rate limiter service.
    
    Args:
        config_path: Path to policies configuration
        port: Port to listen on
        host: Host to bind to
    """
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # Create rate limiter
    with_redis = parse_env_bool('WITH_REDIS', False)
    redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379')
    
    rate_limiter = create_rate_limiter(
        config_path=config_path,
        with_redis=with_redis,
        redis_url=redis_url
    )
    
    # Connect storage
    if hasattr(rate_limiter.storage, 'connect'):
        await rate_limiter.storage.connect()
    
    # Create and run app
    app = create_app(rate_limiter)
    
    logger.info(f"Starting rate limiter service on {host}:{port}")
    logger.info(f"Storage backend: {'Redis' if with_redis else 'Memory'}")
    logger.info(f"Config path: {config_path}")
    
    runner = web.AppRunner(app)
    await runner.setup()
    
    site = web.TCPSite(runner, host, port)
    await site.start()
    
    # Keep running until interrupted
    try:
        await asyncio.Future()  # Run forever
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        await runner.cleanup()
        if hasattr(rate_limiter.storage, 'disconnect'):
            await rate_limiter.storage.disconnect()


if __name__ == "__main__":
    # Get configuration from environment
    config_path = os.getenv('CONFIG_PATH', 'config/policies.yaml')
    port = parse_env_int('RL_PORT', 8085)
    host = os.getenv('RL_HOST', '0.0.0.0')
    
    # Run the service
    asyncio.run(run_service(config_path, port, host))