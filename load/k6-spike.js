import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate, Counter, Trend } from 'k6/metrics';

// Custom metrics
export let errorRate = new Rate('errors');
export let rateLimitedRequests = new Counter('rate_limited_requests');
export let retryAfterTime = new Trend('retry_after_seconds');

// Test configuration
export let options = {
  stages: [
    { duration: '30s', target: 50 },    // Ramp up to 50 users
    { duration: '1m', target: 100 },    // Spike to 100 users
    { duration: '2m', target: 200 },    // Higher spike to 200 users
    { duration: '1m', target: 50 },     // Scale back down
    { duration: '30s', target: 0 },     // Ramp down to 0
  ],
  thresholds: {
    http_req_duration: ['p(95)<2000'],      // 95% of requests under 2s
    http_req_failed: ['rate<0.5'],          // Error rate under 50% (allowing for rate limiting)
    rate_limited_requests: ['count>0'],     // Expect some rate limiting
    retry_after_seconds: ['p(95)<60'],      // 95% of retry-after values under 60s
  },
};

// Configuration
const BASE_URL = __ENV.API_URL || 'http://localhost:8080';
const LOCAL_RPS = parseInt(__ENV.LOCAL_RPS) || 400;
const ACTORS = parseInt(__ENV.ACTORS) || 5000;

// Generate test data
const API_KEYS = [];
const USER_IDS = [];
const JWT_TOKENS = [];

// Generate API keys
for (let i = 0; i < Math.min(ACTORS, 1000); i++) {
  API_KEYS.push(`api-key-${i.toString().padStart(4, '0')}`);
}

// Generate user IDs and corresponding JWT tokens (simplified)
for (let i = 0; i < Math.min(ACTORS, 1000); i++) {
  const userId = `user-${i.toString().padStart(4, '0')}`;
  USER_IDS.push(userId);
  
  // Create a simple JWT-like token for testing (not cryptographically secure)
  const payload = Buffer.from(JSON.stringify({
    sub: userId,
    iat: Math.floor(Date.now() / 1000),
    exp: Math.floor(Date.now() / 1000) + 3600
  })).toString('base64');
  
  JWT_TOKENS.push(`header.${payload}.signature`);
}

// Test scenarios
const scenarios = [
  {
    name: 'ip_based_echo',
    weight: 30,
    endpoint: '/api/echo',
    method: 'GET',
    headers: {}
  },
  {
    name: 'jwt_based_orders',
    weight: 25,
    endpoint: '/api/orders',
    method: 'GET',
    headers: () => ({
      'Authorization': `Bearer ${JWT_TOKENS[Math.floor(Math.random() * JWT_TOKENS.length)]}`
    })
  },
  {
    name: 'api_key_data',
    weight: 25,
    endpoint: '/api/data',
    method: 'GET',
    headers: () => ({
      'X-Api-Key': API_KEYS[Math.floor(Math.random() * API_KEYS.length)]
    })
  },
  {
    name: 'heavy_endpoint',
    weight: 10,
    endpoint: '/api/heavy',
    method: 'GET',
    headers: {},
    params: '?delay=0.2'
  },
  {
    name: 'burst_endpoint',
    weight: 10,
    endpoint: '/api/burst',
    method: 'GET',
    headers: {}
  }
];

function selectScenario() {
  const rand = Math.random() * 100;
  let cumWeight = 0;
  
  for (let scenario of scenarios) {
    cumWeight += scenario.weight;
    if (rand <= cumWeight) {
      return scenario;
    }
  }
  
  return scenarios[0]; // fallback
}

function parseRateLimitHeaders(response) {
  const headers = response.headers;
  const rateLimitInfo = {};
  
  // Try X-RateLimit-* style
  if (headers['X-Ratelimit-Limit']) {
    rateLimitInfo.limit = parseInt(headers['X-Ratelimit-Limit']);
    rateLimitInfo.remaining = parseInt(headers['X-Ratelimit-Remaining']);
    rateLimitInfo.reset = parseInt(headers['X-Ratelimit-Reset']);
  }
  
  // Try IETF RateLimit-* style
  if (headers['Ratelimit-Limit']) {
    rateLimitInfo.limit = parseInt(headers['Ratelimit-Limit'].split(';')[0]);
    rateLimitInfo.remaining = parseInt(headers['Ratelimit-Remaining']);
    rateLimitInfo.reset = parseInt(headers['Ratelimit-Reset']);
  }
  
  // Retry-After header
  if (headers['Retry-After']) {
    rateLimitInfo.retryAfter = parseInt(headers['Retry-After']);
  }
  
  return rateLimitInfo;
}

export default function() {
  const scenario = selectScenario();
  
  // Build request headers
  let headers = typeof scenario.headers === 'function' ? scenario.headers() : scenario.headers;
  
  // Add some request variation
  headers['User-Agent'] = `k6-spike-test-vu-${__VU}`;
  headers['X-Request-ID'] = `req-${__VU}-${__ITER}-${Date.now()}`;
  
  // Build URL
  const url = `${BASE_URL}${scenario.endpoint}${scenario.params || ''}`;
  
  // Make request
  let response;
  const startTime = new Date();
  
  if (scenario.method === 'POST') {
    const body = JSON.stringify({
      test: 'spike',
      vu: __VU,
      iter: __ITER,
      timestamp: startTime.toISOString()
    });
    headers['Content-Type'] = 'application/json';
    response = http.post(url, body, { headers });
  } else {
    response = http.get(url, { headers });
  }
  
  // Parse rate limit headers
  const rateLimitInfo = parseRateLimitHeaders(response);
  
  // Check response
  const isSuccess = response.status === 200;
  const isRateLimited = response.status === 429;
  const isValidResponse = isSuccess || isRateLimited || response.status === 401;
  
  check(response, {
    [`${scenario.name}: valid status`]: () => isValidResponse,
    [`${scenario.name}: has rate limit headers`]: () => {
      return rateLimitInfo.limit !== undefined || response.status === 401;
    },
    [`${scenario.name}: retry-after on 429`]: () => {
      return response.status !== 429 || rateLimitInfo.retryAfter !== undefined;
    }
  }) || errorRate.add(1);
  
  // Record rate limiting metrics
  if (isRateLimited) {
    rateLimitedRequests.add(1);
    
    if (rateLimitInfo.retryAfter) {
      retryAfterTime.add(rateLimitInfo.retryAfter);
    }
    
    // Log occasional rate limit details
    if (Math.random() < 0.01) { // 1% sampling
      console.log(`Rate limited: ${scenario.name}, Retry-After: ${rateLimitInfo.retryAfter}s, Remaining: ${rateLimitInfo.remaining}`);
    }
  }
  
  // Log rate limit info occasionally
  if (isSuccess && Math.random() < 0.005) { // 0.5% sampling
    console.log(`${scenario.name}: Limit=${rateLimitInfo.limit}, Remaining=${rateLimitInfo.remaining}, Reset=${rateLimitInfo.reset}`);
  }
  
  // Variable sleep based on scenario and rate limiting
  let sleepTime = 0.1; // Base sleep
  
  if (isRateLimited && rateLimitInfo.retryAfter) {
    // Respect retry-after with some jitter
    sleepTime = Math.min(rateLimitInfo.retryAfter * (0.8 + Math.random() * 0.4), 10);
  } else if (scenario.name === 'heavy_endpoint') {
    sleepTime = 0.5; // Longer sleep for heavy endpoints
  } else {
    sleepTime = 0.05 + Math.random() * 0.15; // Random between 50-200ms
  }
  
  sleep(sleepTime);
}

export function handleSummary(data) {
  const rateLimitedCount = data.metrics.rate_limited_requests?.count || 0;
  const totalRequests = data.metrics.http_reqs?.count || 0;
  const rateLimitedPercentage = totalRequests > 0 ? (rateLimitedCount / totalRequests * 100) : 0;
  
  return {
    'spike-test-results.json': JSON.stringify(data, null, 2),
    stdout: `
Spike Test Summary:
===================
Total Requests: ${totalRequests}
Request Rate: ${data.metrics.http_reqs?.rate?.toFixed(2) || 0}/s
Failed Requests: ${data.metrics.http_req_failed?.count || 0} (${((data.metrics.http_req_failed?.rate || 0) * 100).toFixed(2)}%)
Rate Limited: ${rateLimitedCount} (${rateLimitedPercentage.toFixed(2)}%)

Response Times:
- Average: ${data.metrics.http_req_duration?.avg?.toFixed(2) || 0}ms
- 95th Percentile: ${data.metrics.http_req_duration?.['p(95)']?.toFixed(2) || 0}ms
- 99th Percentile: ${data.metrics.http_req_duration?.['p(99)']?.toFixed(2) || 0}ms

Rate Limiting Analysis:
- Retry-After Average: ${data.metrics.retry_after_seconds?.avg?.toFixed(2) || 0}s
- Retry-After 95th: ${data.metrics.retry_after_seconds?.['p(95)']?.toFixed(2) || 0}s
- Expected rate limiting: ${rateLimitedPercentage > 5 ? 'YES' : 'NO'} (${rateLimitedPercentage.toFixed(1)}%)

Test Status: ${data.metrics.checks?.rate >= 0.8 ? 'PASSED' : 'FAILED'}
Recommendations:
${rateLimitedPercentage < 5 ? '- Consider lowering rate limits to test effectiveness' : ''}
${data.metrics.http_req_duration?.['p(95)'] > 1000 ? '- High response times detected, check system performance' : ''}
${data.metrics.http_req_failed?.rate > 0.3 ? '- High error rate, investigate failures' : ''}
`,
  };
}

export function setup() {
  console.log('Starting spike test with configuration:');
  console.log(`- Target RPS: ${LOCAL_RPS}`);
  console.log(`- Simulated actors: ${ACTORS}`);
  console.log(`- Base URL: ${BASE_URL}`);
  console.log(`- API Keys generated: ${API_KEYS.length}`);
  console.log(`- User tokens generated: ${JWT_TOKENS.length}`);
}