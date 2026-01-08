"""
Demo API server with rate limiting integration.

Provides various endpoints to test different rate limiting scenarios.
"""
import asyncio
import json
import os
import sys
import logging
import time
import random
from typing import Dict, Any
from aiohttp import web
import jwt
from datetime import datetime, timedelta

# Add libs to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', 'libs'))

from middleware import create_rate_limiter, rate_limiter_middleware, setup_rate_limiter_app
from utils import parse_env_bool, parse_env_int


logger = logging.getLogger(__name__)


class DemoAPI:
    """Demo API with various endpoints for testing rate limiting."""
    
    def __init__(self):
        """Initialize demo API."""
        self.start_time = time.time()
        self.request_count = 0
        
        # JWT secret for demo tokens
        self.jwt_secret = "demo-secret-key-for-testing-only"
    
    async def health_check(self, request: web.Request) -> web.Response:
        """
        Health check endpoint.
        
        GET /healthz
        """
        self.request_count += 1
        
        uptime = time.time() - self.start_time
        
        return web.json_response({
            "status": "healthy",
            "uptime_seconds": round(uptime, 2),
            "requests_served": self.request_count,
            "timestamp": datetime.utcnow().isoformat()
        })
    
    async def echo_endpoint(self, request: web.Request) -> web.Response:
        """
        Simple echo endpoint for basic rate limiting tests.
        
        GET/POST /api/echo
        """
        self.request_count += 1
        
        # Get request info
        headers = dict(request.headers)
        query_params = dict(request.query)
        
        # Get body if POST
        body = None
        if request.method == "POST":
            try:
                body = await request.json()
            except:
                body = await request.text()
        
        response_data = {
            "method": request.method,
            "path": request.path,
            "headers": headers,
            "query_params": query_params,
            "body": body,
            "timestamp": datetime.utcnow().isoformat(),
            "client_ip": request.remote
        }
        
        return web.json_response(response_data)
    
    async def heavy_endpoint(self, request: web.Request) -> web.Response:
        """
        Simulated heavy endpoint with artificial delay.
        
        GET /api/heavy?delay=1.0
        """
        self.request_count += 1
        
        # Artificial delay to simulate heavy processing
        delay = float(request.query.get("delay", 1.0))
        delay = max(0, min(10, delay))  # Clamp between 0 and 10 seconds
        
        await asyncio.sleep(delay)
        
        return web.json_response({
            "message": "Heavy processing completed",
            "delay_seconds": delay,
            "timestamp": datetime.utcnow().isoformat()
        })
    
    async def burst_endpoint(self, request: web.Request) -> web.Response:
        """
        Endpoint designed for burst testing.
        
        GET /api/burst
        """
        self.request_count += 1
        
        # Simulate varying response times
        delay = random.uniform(0.01, 0.1)
        await asyncio.sleep(delay)
        
        return web.json_response({
            "message": "Burst endpoint response",
            "request_id": f"req_{int(time.time() * 1000)}_{random.randint(1000, 9999)}",
            "processing_time_ms": round(delay * 1000, 2),
            "timestamp": datetime.utcnow().isoformat()
        })
    
    async def orders_endpoint(self, request: web.Request) -> web.Response:
        """
        Orders endpoint with JWT-based rate limiting.
        
        GET/POST/DELETE /api/orders
        Requires Authorization: Bearer <jwt_token>
        """
        self.request_count += 1
        
        # Extract JWT token
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return web.json_response(
                {"error": "Missing or invalid Authorization header"},
                status=401
            )
        
        token = auth_header[7:]  # Remove "Bearer " prefix
        
        try:
            # Decode JWT (for demo, we don't verify signature)
            payload = jwt.decode(token, options={"verify_signature": False})
            user_id = payload.get("sub", "unknown")
        except Exception:
            return web.json_response(
                {"error": "Invalid JWT token"},
                status=401
            )
        
        # Handle different methods
        if request.method == "GET":
            # List orders
            orders = [
                {"id": i, "user_id": user_id, "amount": round(random.uniform(10, 500), 2)}
                for i in range(1, random.randint(1, 6))
            ]
            return web.json_response({"orders": orders})
        
        elif request.method == "POST":
            # Create order
            try:
                order_data = await request.json()
            except:
                order_data = {}
            
            new_order = {
                "id": random.randint(1000, 9999),
                "user_id": user_id,
                "amount": order_data.get("amount", 100.0),
                "status": "created",
                "timestamp": datetime.utcnow().isoformat()
            }
            return web.json_response(new_order, status=201)
        
        elif request.method == "DELETE":
            # Delete order
            order_id = request.query.get("id", "unknown")
            return web.json_response({
                "message": f"Order {order_id} deleted",
                "user_id": user_id,
                "timestamp": datetime.utcnow().isoformat()
            })
        
        else:
            return web.json_response(
                {"error": f"Method {request.method} not allowed"},
                status=405
            )
    
    async def api_key_endpoint(self, request: web.Request) -> web.Response:
        """
        Endpoint that uses API key for rate limiting.
        
        GET /api/data
        Requires X-Api-Key header
        """
        self.request_count += 1
        
        api_key = request.headers.get("X-Api-Key")
        if not api_key:
            return web.json_response(
                {"error": "Missing X-Api-Key header"},
                status=401
            )
        
        # Simulate data based on API key
        data = {
            "api_key": api_key,
            "data": [
                {"id": i, "value": random.randint(1, 100)}
                for i in range(random.randint(5, 15))
            ],
            "timestamp": datetime.utcnow().isoformat()
        }
        
        return web.json_response(data)
    
    async def create_demo_jwt(self, request: web.Request) -> web.Response:
        """
        Utility endpoint to create demo JWT tokens.
        
        POST /demo/jwt
        {
            "user_id": "user123",
            "expires_in": 3600
        }
        """
        try:
            data = await request.json()
        except:
            data = {}
        
        user_id = data.get("user_id", f"user_{random.randint(1000, 9999)}")
        expires_in = data.get("expires_in", 3600)
        
        # Create JWT payload
        now = datetime.utcnow()
        payload = {
            "sub": user_id,
            "iat": now,
            "exp": now + timedelta(seconds=expires_in),
            "demo": True
        }
        
        # Encode token
        token = jwt.encode(payload, self.jwt_secret, algorithm="HS256")
        
        return web.json_response({
            "token": token,
            "user_id": user_id,
            "expires_in": expires_in,
            "expires_at": (now + timedelta(seconds=expires_in)).isoformat()
        })
    
    async def stats_endpoint(self, request: web.Request) -> web.Response:
        """
        Get API stats.
        
        GET /demo/stats
        """
        uptime = time.time() - self.start_time
        
        return web.json_response({
            "uptime_seconds": round(uptime, 2),
            "requests_served": self.request_count,
            "start_time": datetime.fromtimestamp(self.start_time).isoformat(),
            "current_time": datetime.utcnow().isoformat()
        })


def create_demo_app() -> web.Application:
    """
    Create the demo API application.
    
    Returns:
        Configured aiohttp Application
    """
    app = web.Application(middlewares=[rate_limiter_middleware])
    api = DemoAPI()
    
    # Health check
    app.router.add_get('/healthz', api.health_check)
    
    # Rate limited endpoints
    app.router.add_get('/api/echo', api.echo_endpoint)
    app.router.add_post('/api/echo', api.echo_endpoint)
    app.router.add_get('/api/heavy', api.heavy_endpoint)
    app.router.add_get('/api/burst', api.burst_endpoint)
    
    # JWT-based rate limiting
    app.router.add_get('/api/orders', api.orders_endpoint)
    app.router.add_post('/api/orders', api.orders_endpoint)
    app.router.add_delete('/api/orders', api.orders_endpoint)
    
    # API key-based rate limiting
    app.router.add_get('/api/data', api.api_key_endpoint)
    
    # Demo utilities
    app.router.add_post('/demo/jwt', api.create_demo_jwt)
    app.router.add_get('/demo/stats', api.stats_endpoint)
    
    # Static file serving for simple web interface (if needed)
    # app.router.add_static('/', path='static', name='static')
    
    return app


async def run_demo_api():
    """Run the demo API server."""
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # Get configuration from environment
    port = parse_env_int('API_PORT', 8080)
    host = os.getenv('API_HOST', '0.0.0.0')
    config_path = os.getenv('CONFIG_PATH', '../../../config/policies.yaml')
    
    # Create rate limiter
    with_redis = parse_env_bool('WITH_REDIS', False)
    redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379')
    
    rate_limiter = create_rate_limiter(
        config_path=config_path,
        with_redis=with_redis,
        redis_url=redis_url
    )
    
    # Create demo app
    app = create_demo_app()
    
    # Setup rate limiter
    await setup_rate_limiter_app(app, rate_limiter)
    
    logger.info(f"Starting demo API on {host}:{port}")
    logger.info(f"Rate limiter backend: {'Redis' if with_redis else 'Memory'}")
    logger.info(f"Config path: {config_path}")
    
    # Start the server
    runner = web.AppRunner(app)
    await runner.setup()
    
    site = web.TCPSite(runner, host, port)
    await site.start()
    
    logger.info("Demo API started successfully")
    logger.info("Available endpoints:")
    logger.info("  GET  /healthz           - Health check")
    logger.info("  GET  /api/echo          - Echo endpoint (IP-based rate limiting)")
    logger.info("  POST /api/echo          - Echo endpoint (IP-based rate limiting)")
    logger.info("  GET  /api/heavy?delay=N - Heavy endpoint (leaky bucket)")
    logger.info("  GET  /api/burst         - Burst testing endpoint")
    logger.info("  GET  /api/orders        - Orders (JWT-based rate limiting)")
    logger.info("  POST /api/orders        - Orders (JWT-based rate limiting)")
    logger.info("  DELETE /api/orders      - Orders (JWT-based rate limiting)")
    logger.info("  GET  /api/data          - Data endpoint (API key-based)")
    logger.info("  POST /demo/jwt          - Create demo JWT tokens")
    logger.info("  GET  /demo/stats        - API statistics")
    
    # Keep running until interrupted
    try:
        await asyncio.Future()  # Run forever
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run_demo_api())