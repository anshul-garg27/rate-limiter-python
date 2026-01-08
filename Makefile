# Core Rate Limiter Makefile
# Provides convenient commands for development, testing, and deployment

.DEFAULT_GOAL := help
.PHONY: help setup clean test redis-up redis-down up down api rl load-smoke load-spike load-fairness urls

# Configuration
PYTHON := python3
PIP := pip3
VENV := venv
VENV_BIN := $(VENV)/bin
PYTHON_VENV := $(VENV_BIN)/python
PIP_VENV := $(VENV_BIN)/pip

# Environment variables with defaults
API_PORT ?= 8080
RL_PORT ?= 8085
PROM_PORT ?= 9090
GRAFANA_PORT ?= 3000
REDIS_PORT ?= 6379
WITH_REDIS ?= false
DEFAULT_ALGO ?= token
KEY_DERIVATION ?= ip
LOCAL_RPS ?= 400
ACTORS ?= 5000
KEY_CARDINALITY ?= 1000

## Help
help: ## Show this help message
	@echo 'Usage: make <target>'
	@echo ''
	@echo 'Targets:'
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "  %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

## Setup and Dependencies
setup: ## Setup Python virtual environment and install dependencies
	@echo "Setting up Python virtual environment..."
	$(PYTHON) -m venv $(VENV)
	$(PIP_VENV) install --upgrade pip
	$(PIP_VENV) install -r requirements.txt
	@echo "Virtual environment ready! Activate with: source $(VENV_BIN)/activate"

setup-dev: setup ## Setup development environment with additional tools
	$(PIP_VENV) install pytest pytest-asyncio pytest-cov black flake8 mypy

clean: ## Clean up generated files and caches
	@echo "Cleaning up..."
	rm -rf $(VENV)
	rm -rf __pycache__ */__pycache__ */*/__pycache__
	rm -rf .pytest_cache */.pytest_cache */*/.pytest_cache
	rm -rf *.egg-info */*.egg-info
	rm -rf .coverage htmlcov
	rm -rf dist build
	find . -name "*.pyc" -delete
	find . -name "*.pyo" -delete

## Redis Management
redis-up: ## Start Redis container
	@echo "Starting Redis..."
	docker run -d --name rl-redis -p $(REDIS_PORT):6379 redis:7-alpine
	@echo "Redis started on port $(REDIS_PORT)"

redis-down: ## Stop Redis container
	@echo "Stopping Redis..."
	docker stop rl-redis || true
	docker rm rl-redis || true

redis-cli: ## Connect to Redis CLI
	docker exec -it rl-redis redis-cli

## Observability Stack
up: ## Start Prometheus and Grafana
	@echo "Starting observability stack..."
	docker-compose up -d prometheus grafana
	@echo "Prometheus: http://localhost:$(PROM_PORT)"
	@echo "Grafana: http://localhost:$(GRAFANA_PORT) (admin/admin)"

down: ## Stop all Docker services
	@echo "Stopping all services..."
	docker-compose down

up-all: ## Start all services (Redis, Prometheus, Grafana, Rate Limiter, Demo API)
	@echo "Starting all services..."
	docker-compose --profile service --profile demo up -d
	$(MAKE) urls

## Application Services
api: ## Start demo API with rate limiting (memory backend)
	@echo "Starting demo API..."
	@echo "Backend: $(if $(filter true,$(WITH_REDIS)),Redis,Memory)"
	cd apps/demo_api/src && \
	WITH_REDIS=$(WITH_REDIS) \
	DEFAULT_ALGO=$(DEFAULT_ALGO) \
	KEY_DERIVATION=$(KEY_DERIVATION) \
	API_PORT=$(API_PORT) \
	../../../$(PYTHON_VENV) server.py

api-redis: ## Start demo API with Redis backend
	$(MAKE) api WITH_REDIS=true

rl: ## Start standalone rate limiter service
	@echo "Starting rate limiter service..."
	@echo "Backend: $(if $(filter true,$(WITH_REDIS)),Redis,Memory)"
	cd libs && \
	WITH_REDIS=$(WITH_REDIS) \
	DEFAULT_ALGO=$(DEFAULT_ALGO) \
	RL_PORT=$(RL_PORT) \
	../$(PYTHON_VENV) service.py

rl-redis: ## Start rate limiter service with Redis backend
	$(MAKE) rl WITH_REDIS=true

## Testing
test: ## Run all tests
	@echo "Running tests..."
	$(PYTHON_VENV) -m pytest test/ -v

test-unit: ## Run unit tests only
	@echo "Running unit tests..."
	$(PYTHON_VENV) -m pytest test/unit/ -v

test-integration: ## Run integration tests only
	@echo "Running integration tests..."
	$(PYTHON_VENV) -m pytest test/integration/ -v

test-e2e: ## Run end-to-end tests only
	@echo "Running e2e tests..."
	$(PYTHON_VENV) -m pytest test/e2e/ -v

test-cov: ## Run tests with coverage report
	@echo "Running tests with coverage..."
	$(PYTHON_VENV) -m pytest test/ --cov=libs --cov-report=html --cov-report=term-missing

## Load Testing
load-smoke: ## Run smoke test with k6
	@echo "Running smoke test..."
	@echo "Target: http://localhost:$(API_PORT)"
	API_URL=http://localhost:$(API_PORT) k6 run load/k6-smoke.js

load-spike: ## Run spike test with k6
	@echo "Running spike test..."
	@echo "Target: http://localhost:$(API_PORT)"
	@echo "Config: RPS=$(LOCAL_RPS), Actors=$(ACTORS)"
	API_URL=http://localhost:$(API_PORT) \
	LOCAL_RPS=$(LOCAL_RPS) \
	ACTORS=$(ACTORS) \
	k6 run load/k6-spike.js

load-fairness: ## Run fairness test with k6
	@echo "Running fairness test..."
	@echo "Target: http://localhost:$(API_PORT)"
	@echo "Config: Key Cardinality=$(KEY_CARDINALITY)"
	API_URL=http://localhost:$(API_PORT) \
	KEY_CARDINALITY=$(KEY_CARDINALITY) \
	k6 run load/k6-fairness.js

load-all: load-smoke load-spike load-fairness ## Run all load tests

## Code Quality
lint: ## Run code linting
	@echo "Running linter..."
	$(PYTHON_VENV) -m flake8 libs/ apps/ test/ --max-line-length=120

format: ## Format code with black
	@echo "Formatting code..."
	$(PYTHON_VENV) -m black libs/ apps/ test/ --line-length=120

type-check: ## Run type checking with mypy
	@echo "Running type check..."
	$(PYTHON_VENV) -m mypy libs/ --ignore-missing-imports

check: lint type-check ## Run all code quality checks

## Utilities
urls: ## Display service URLs
	@echo ""
	@echo "=== Service URLs ==="
	@echo "Demo API:          http://localhost:$(API_PORT)"
	@echo "Rate Limiter:      http://localhost:$(RL_PORT)"
	@echo "Prometheus:        http://localhost:$(PROM_PORT)"
	@echo "Grafana:           http://localhost:$(GRAFANA_PORT) (admin/admin)"
	@echo "Redis:             localhost:$(REDIS_PORT)"
	@echo ""
	@echo "=== API Endpoints ==="
	@echo "Health:            http://localhost:$(API_PORT)/healthz"
	@echo "Echo:              http://localhost:$(API_PORT)/api/echo"
	@echo "Orders (JWT):      http://localhost:$(API_PORT)/api/orders"
	@echo "Data (API Key):    http://localhost:$(API_PORT)/api/data"
	@echo "Heavy:             http://localhost:$(API_PORT)/api/heavy"
	@echo "Burst:             http://localhost:$(API_PORT)/api/burst"
	@echo ""
	@echo "=== Admin Endpoints ==="
	@echo "Metrics:           http://localhost:$(API_PORT)/metrics"
	@echo "RL Admin:          http://localhost:$(RL_PORT)/admin/policies"
	@echo "Hot Keys:          http://localhost:$(RL_PORT)/admin/keys/hot"
	@echo ""

status: ## Show service status
	@echo "=== Service Status ==="
	@echo -n "Demo API:     "
	@curl -s http://localhost:$(API_PORT)/healthz > /dev/null && echo "✓ Running" || echo "✗ Down"
	@echo -n "Rate Limiter: "
	@curl -s http://localhost:$(RL_PORT)/healthz > /dev/null && echo "✓ Running" || echo "✗ Down"
	@echo -n "Prometheus:   "
	@curl -s http://localhost:$(PROM_PORT)/-/healthy > /dev/null && echo "✓ Running" || echo "✗ Down"
	@echo -n "Grafana:      "
	@curl -s http://localhost:$(GRAFANA_PORT)/api/health > /dev/null && echo "✓ Running" || echo "✗ Down"
	@echo -n "Redis:        "
	@docker exec rl-redis redis-cli ping > /dev/null 2>&1 && echo "✓ Running" || echo "✗ Down"

logs: ## Show Docker logs
	docker-compose logs -f

## Development Shortcuts
dev-start: ## Start development environment (Redis + API + RL service)
	@echo "Starting development environment..."
	$(MAKE) redis-up
	@sleep 2
	@echo "Starting rate limiter service in background..."
	$(MAKE) rl-redis &
	@sleep 3
	@echo "Starting demo API..."
	$(MAKE) api-redis

dev-stop: ## Stop development environment
	@echo "Stopping development environment..."
	pkill -f "server.py" || true
	pkill -f "service.py" || true
	$(MAKE) redis-down

demo: ## Quick demo setup
	@echo "Setting up quick demo..."
	$(MAKE) redis-up
	@sleep 2
	$(MAKE) up
	@sleep 3
	@echo ""
	@echo "Demo ready! In separate terminals, run:"
	@echo "  make api-redis    # Start demo API"
	@echo "  make load-smoke   # Run tests"
	@echo ""
	$(MAKE) urls

## Performance Testing
perf-test: ## Run performance test suite
	@echo "Running performance tests..."
	@echo "This will start services, run load tests, and collect results"
	$(MAKE) demo
	@sleep 5
	$(MAKE) load-all
	@echo "Performance test complete. Check Grafana for results."

## Advanced
build-containers: ## Build Docker containers
	@echo "Building containers..."
	docker build -f Dockerfile.service -t rate-limiter-service .
	docker build -f Dockerfile.demo -t rate-limiter-demo .

release: check test build-containers ## Prepare release (check, test, build)
	@echo "Release preparation complete"

## Configuration
config-show: ## Show current configuration
	@echo "=== Current Configuration ==="
	@echo "API_PORT:         $(API_PORT)"
	@echo "RL_PORT:          $(RL_PORT)"
	@echo "PROM_PORT:        $(PROM_PORT)"
	@echo "GRAFANA_PORT:     $(GRAFANA_PORT)"
	@echo "REDIS_PORT:       $(REDIS_PORT)"
	@echo "WITH_REDIS:       $(WITH_REDIS)"
	@echo "DEFAULT_ALGO:     $(DEFAULT_ALGO)"
	@echo "KEY_DERIVATION:   $(KEY_DERIVATION)"
	@echo "LOCAL_RPS:        $(LOCAL_RPS)"
	@echo "ACTORS:           $(ACTORS)"
	@echo "KEY_CARDINALITY:  $(KEY_CARDINALITY)"

config-env: ## Create .env file from .env.example
	@if [ ! -f .env ]; then \
		cp .env.example .env; \
		echo ".env file created from .env.example"; \
	else \
		echo ".env file already exists"; \
	fi

## Troubleshooting
debug-redis: ## Debug Redis connection
	@echo "Testing Redis connection..."
	docker exec rl-redis redis-cli ping
	docker exec rl-redis redis-cli info replication

debug-metrics: ## Show current metrics
	@echo "=== Rate Limiter Metrics ==="
	@curl -s http://localhost:$(API_PORT)/metrics | grep "rl_" | head -20

debug-policies: ## Show current policies
	@echo "=== Current Policies ==="
	@curl -s http://localhost:$(RL_PORT)/admin/policies | $(PYTHON_VENV) -m json.tool

debug-hot-keys: ## Show hot keys
	@echo "=== Hot Keys ==="
	@curl -s http://localhost:$(RL_PORT)/admin/keys/hot | $(PYTHON_VENV) -m json.tool