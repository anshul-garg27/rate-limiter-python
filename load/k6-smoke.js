import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate } from 'k6/metrics';

// Custom metrics
export let errorRate = new Rate('errors');

// Test configuration
export let options = {
  stages: [
    { duration: '30s', target: 10 },   // Ramp up to 10 users
    { duration: '1m', target: 10 },    // Stay at 10 users
    { duration: '30s', target: 0 },    // Ramp down
  ],
  thresholds: {
    http_req_duration: ['p(95)<500'],   // 95% of requests under 500ms
    http_req_failed: ['rate<0.1'],      // Error rate under 10%
    errors: ['rate<0.05'],              // Custom error rate under 5%
  },
};

// Configuration
const BASE_URL = __ENV.API_URL || 'http://localhost:8080';
const DEMO_JWT = 'eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIiwiaWF0IjoxNjQwOTk1MjAwLCJleHAiOjE5NTY1NDI4MDAsImRlbW8iOnRydWV9.demo-token';

export default function() {
  let response;
  
  // Test 1: Health check (should not be rate limited)
  response = http.get(`${BASE_URL}/healthz`);
  check(response, {
    'health check status is 200': (r) => r.status === 200,
    'health check has correct content': (r) => r.json('status') === 'healthy',
  }) || errorRate.add(1);
  
  sleep(0.1);
  
  // Test 2: Echo endpoint (IP-based rate limiting)
  response = http.get(`${BASE_URL}/api/echo?test=smoke`);
  check(response, {
    'echo status is 200 or 429': (r) => r.status === 200 || r.status === 429,
    'echo has rate limit headers': (r) => {
      return r.headers['X-Ratelimit-Limit'] !== undefined || 
             r.headers['Ratelimit-Limit'] !== undefined;
    },
  }) || errorRate.add(1);
  
  if (response.status === 429) {
    console.log(`Rate limited on echo endpoint: ${response.headers['Retry-After']}s`);
  }
  
  sleep(0.2);
  
  // Test 3: POST to echo endpoint
  response = http.post(`${BASE_URL}/api/echo`, JSON.stringify({
    test: 'smoke',
    timestamp: new Date().toISOString()
  }), {
    headers: { 'Content-Type': 'application/json' }
  });
  
  check(response, {
    'echo POST status is 200 or 429': (r) => r.status === 200 || r.status === 429,
  }) || errorRate.add(1);
  
  sleep(0.1);
  
  // Test 4: Orders endpoint with JWT (user-based rate limiting)
  response = http.get(`${BASE_URL}/api/orders`, {
    headers: {
      'Authorization': `Bearer ${DEMO_JWT}`
    }
  });
  
  check(response, {
    'orders status is 200, 401, or 429': (r) => r.status === 200 || r.status === 401 || r.status === 429,
  }) || errorRate.add(1);
  
  if (response.status === 429) {
    console.log(`Rate limited on orders endpoint: ${response.headers['Retry-After']}s`);
  }
  
  sleep(0.1);
  
  // Test 5: Heavy endpoint (leaky bucket)
  response = http.get(`${BASE_URL}/api/heavy?delay=0.1`);
  check(response, {
    'heavy endpoint status is 200 or 429': (r) => r.status === 200 || r.status === 429,
  }) || errorRate.add(1);
  
  sleep(0.2);
  
  // Test 6: API key endpoint
  response = http.get(`${BASE_URL}/api/data`, {
    headers: {
      'X-Api-Key': `key-${__VU}-${__ITER}`
    }
  });
  
  check(response, {
    'api data status is 200 or 429': (r) => r.status === 200 || r.status === 429,
  }) || errorRate.add(1);
  
  sleep(0.3);
  
  // Test 7: Burst endpoint
  response = http.get(`${BASE_URL}/api/burst`);
  check(response, {
    'burst endpoint status is 200 or 429': (r) => r.status === 200 || r.status === 429,
  }) || errorRate.add(1);
  
  sleep(Math.random() * 0.5); // Random sleep between 0-500ms
}

export function handleSummary(data) {
  return {
    'smoke-test-results.json': JSON.stringify(data, null, 2),
    stdout: `
Smoke Test Summary:
===================
Total Requests: ${data.metrics.http_reqs.count}
Request Rate: ${data.metrics.http_reqs.rate.toFixed(2)}/s
Failed Requests: ${data.metrics.http_req_failed.count} (${(data.metrics.http_req_failed.rate * 100).toFixed(2)}%)
Avg Response Time: ${data.metrics.http_req_duration.avg.toFixed(2)}ms
95th Percentile: ${data.metrics.http_req_duration['p(95)'].toFixed(2)}ms

Rate Limiting:
- Check for X-RateLimit-* or RateLimit-* headers in responses
- 429 responses should include Retry-After header
- Health check endpoint should not be rate limited

Test Status: ${data.metrics.checks.rate >= 0.95 ? 'PASSED' : 'FAILED'}
`,
  };
}