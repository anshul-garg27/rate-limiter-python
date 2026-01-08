import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate, Counter, Trend } from 'k6/metrics';

// Custom metrics
export let errorRate = new Rate('errors');
export let fairnessViolations = new Counter('fairness_violations');
export let hotKeyDetected = new Counter('hot_key_detected');
export let userRequestCounts = new Counter('user_request_counts');

// Test configuration
export let options = {
  stages: [
    { duration: '30s', target: 100 },   // Ramp up to 100 users
    { duration: '3m', target: 100 },    // Sustained load
    { duration: '30s', target: 0 },     // Ramp down
  ],
  thresholds: {
    http_req_duration: ['p(95)<1000'],     // 95% of requests under 1s
    http_req_failed: ['rate<0.6'],         // Allow for rate limiting
    fairness_violations: ['count<50'],     // Limited fairness violations
    hot_key_detected: ['count>0'],        // Should detect hot keys
  },
};

// Configuration
const BASE_URL = __ENV.API_URL || 'http://localhost:8080';
const KEY_CARDINALITY = parseInt(__ENV.KEY_CARDINALITY) || 1000;
const HOT_KEY_RATIO = parseFloat(__ENV.HOT_KEY_RATIO) || 0.1; // 10% of requests go to hot keys

// Generate diverse user population
const USERS = [];
const API_KEYS = [];
const HOT_KEYS = [];
const REGULAR_KEYS = [];

// Generate users with different patterns
for (let i = 0; i < KEY_CARDINALITY; i++) {
  const userId = `user-${i.toString().padStart(6, '0')}`;
  const apiKey = `api-key-${i.toString().padStart(6, '0')}`;
  
  USERS.push({
    id: userId,
    token: `eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.${Buffer.from(JSON.stringify({sub: userId})).toString('base64')}.sig`,
    apiKey: apiKey,
    behavior: Math.random() < 0.1 ? 'heavy' : 'normal' // 10% heavy users
  });
  
  // Designate some keys as "hot" for testing
  if (i < KEY_CARDINALITY * 0.05) { // 5% hot keys
    HOT_KEYS.push(apiKey);
  } else {
    REGULAR_KEYS.push(apiKey);
  }
}

// User request tracking (simplified - in real test you'd use external storage)
const userStats = {};

function selectUser() {
  // Bias towards hot keys based on HOT_KEY_RATIO
  if (Math.random() < HOT_KEY_RATIO && HOT_KEYS.length > 0) {
    // Select from hot keys
    const hotKey = HOT_KEYS[Math.floor(Math.random() * HOT_KEYS.length)];
    return USERS.find(u => u.apiKey === hotKey);
  } else {
    // Select from all users
    return USERS[Math.floor(Math.random() * USERS.length)];
  }
}

function trackUserRequest(userId, allowed) {
  if (!userStats[userId]) {
    userStats[userId] = { total: 0, allowed: 0, blocked: 0 };
  }
  
  userStats[userId].total++;
  if (allowed) {
    userStats[userId].allowed++;
  } else {
    userStats[userId].blocked++;
  }
  
  userRequestCounts.add(1, { user_id: userId, allowed: allowed });
}

function checkFairness() {
  // Simple fairness check: ensure no user is getting significantly more requests than others
  const userCounts = Object.values(userStats).map(s => s.allowed);
  if (userCounts.length < 10) return; // Need enough data
  
  const avg = userCounts.reduce((a, b) => a + b, 0) / userCounts.length;
  const max = Math.max(...userCounts);
  
  // Flag if any user gets >5x the average (excluding hot keys test)
  if (max > avg * 5) {
    fairnessViolations.add(1);
  }
}

// Test scenarios with different endpoints
const scenarios = [
  {
    name: 'echo_ip_based',
    endpoint: '/api/echo',
    method: 'GET',
    useAuth: false,
    weight: 20
  },
  {
    name: 'orders_jwt_based',
    endpoint: '/api/orders',
    method: 'GET',
    useAuth: 'jwt',
    weight: 30
  },
  {
    name: 'data_api_key_based',
    endpoint: '/api/data',
    method: 'GET',
    useAuth: 'api_key',
    weight: 30
  },
  {
    name: 'orders_post',
    endpoint: '/api/orders',
    method: 'POST',
    useAuth: 'jwt',
    weight: 15,
    body: () => JSON.stringify({
      amount: Math.floor(Math.random() * 1000) + 10,
      item: `item-${Math.floor(Math.random() * 100)}`
    })
  },
  {
    name: 'burst_test',
    endpoint: '/api/burst',
    method: 'GET',
    useAuth: false,
    weight: 5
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
  
  return scenarios[0];
}

export default function() {
  const user = selectUser();
  const scenario = selectScenario();
  
  // Build headers based on auth type
  let headers = {
    'User-Agent': `k6-fairness-test-${user.id}`,
    'X-Test-User-ID': user.id,
    'X-User-Behavior': user.behavior
  };
  
  if (scenario.useAuth === 'jwt') {
    headers['Authorization'] = `Bearer ${user.token}`;
  } else if (scenario.useAuth === 'api_key') {
    headers['X-Api-Key'] = user.apiKey;
  }
  
  // Make request
  let response;
  const url = `${BASE_URL}${scenario.endpoint}`;
  
  if (scenario.method === 'POST' && scenario.body) {
    headers['Content-Type'] = 'application/json';
    response = http.post(url, scenario.body(), { headers });
  } else {
    response = http.get(url, { headers });
  }
  
  // Analyze response
  const isAllowed = response.status === 200;
  const isRateLimited = response.status === 429;
  const isAuth = response.status === 401;
  
  // Track user request
  if (!isAuth) { // Don't count auth failures
    trackUserRequest(user.id, isAllowed);
  }
  
  // Check response quality
  check(response, {
    [`${scenario.name}: valid response`]: () => isAllowed || isRateLimited || isAuth,
    [`${scenario.name}: rate limit headers present`]: () => {
      if (isRateLimited) {
        return response.headers['X-Ratelimit-Limit'] || response.headers['Ratelimit-Limit'];
      }
      return true; // Not rate limited, so this check passes
    },
    [`${scenario.name}: retry-after on 429`]: () => {
      if (isRateLimited) {
        return response.headers['Retry-After'];
      }
      return true;
    }
  }) || errorRate.add(1);
  
  // Hot key detection simulation
  if (HOT_KEYS.includes(user.apiKey) && isRateLimited) {
    hotKeyDetected.add(1);
    
    if (Math.random() < 0.01) { // 1% sampling for logging
      console.log(`Hot key detected: ${user.apiKey}, Scenario: ${scenario.name}`);
    }
  }
  
  // Fairness check (periodically)
  if (__ITER % 50 === 0) {
    checkFairness();
  }
  
  // Adaptive sleep based on user behavior and response
  let sleepTime;
  
  if (isRateLimited) {
    const retryAfter = parseInt(response.headers['Retry-After'] || '1');
    sleepTime = Math.min(retryAfter * (0.5 + Math.random()), 5); // Respect retry-after with jitter
  } else if (user.behavior === 'heavy') {
    sleepTime = 0.05 + Math.random() * 0.1; // Heavy users: 50-150ms
  } else {
    sleepTime = 0.1 + Math.random() * 0.4; // Normal users: 100-500ms
  }
  
  sleep(sleepTime);
}

export function handleSummary(data) {
  // Calculate fairness metrics
  const userCounts = Object.entries(userStats);
  const totalUsers = userCounts.length;
  const allowedCounts = userCounts.map(([_, stats]) => stats.allowed);
  const avgAllowed = allowedCounts.length > 0 ? allowedCounts.reduce((a, b) => a + b, 0) / allowedCounts.length : 0;
  const maxAllowed = allowedCounts.length > 0 ? Math.max(...allowedCounts) : 0;
  const minAllowed = allowedCounts.length > 0 ? Math.min(...allowedCounts) : 0;
  
  // Calculate standard deviation
  const variance = allowedCounts.length > 0 ? 
    allowedCounts.reduce((acc, val) => acc + Math.pow(val - avgAllowed, 2), 0) / allowedCounts.length : 0;
  const stdDev = Math.sqrt(variance);
  
  // Identify top users (potential hot keys)
  const topUsers = userCounts
    .sort(([,a], [,b]) => b.total - a.total)
    .slice(0, 10);
  
  return {
    'fairness-test-results.json': JSON.stringify({
      ...data,
      fairness_analysis: {
        total_users: totalUsers,
        avg_allowed_per_user: avgAllowed,
        max_allowed_per_user: maxAllowed,
        min_allowed_per_user: minAllowed,
        std_deviation: stdDev,
        fairness_coefficient: avgAllowed > 0 ? stdDev / avgAllowed : 0,
        top_users: topUsers
      }
    }, null, 2),
    stdout: `
Fairness Test Summary:
======================
Total Requests: ${data.metrics.http_reqs?.count || 0}
Request Rate: ${data.metrics.http_reqs?.rate?.toFixed(2) || 0}/s
Total Users: ${totalUsers}
Key Cardinality: ${KEY_CARDINALITY}

User Distribution:
- Average requests per user: ${avgAllowed.toFixed(2)}
- Max requests (single user): ${maxAllowed}
- Min requests (single user): ${minAllowed}
- Standard deviation: ${stdDev.toFixed(2)}
- Fairness coefficient: ${(avgAllowed > 0 ? stdDev / avgAllowed : 0).toFixed(3)}

Rate Limiting:
- Rate limited requests: ${data.metrics.rate_limited_requests?.count || 0}
- Hot keys detected: ${data.metrics.hot_key_detected?.count || 0}
- Fairness violations: ${data.metrics.fairness_violations?.count || 0}

Top 5 Most Active Users:
${topUsers.slice(0, 5).map(([userId, stats]) => 
  `- ${userId}: ${stats.total} total (${stats.allowed} allowed, ${stats.blocked} blocked)`
).join('\n')}

Fairness Analysis:
${stdDev / avgAllowed < 0.5 ? '✓ Good fairness - low variation between users' : 
  '⚠ Potential fairness issues - high variation between users'}
${data.metrics.hot_key_detected?.count > 0 ? '✓ Hot key detection working' : 
  '⚠ No hot keys detected - may need adjustment'}
${data.metrics.fairness_violations?.count < 10 ? '✓ Few fairness violations' : 
  '⚠ Many fairness violations detected'}

Test Status: ${data.metrics.checks?.rate >= 0.8 ? 'PASSED' : 'FAILED'}
`,
  };
}

export function setup() {
  console.log('Starting fairness test with configuration:');
  console.log(`- Key cardinality: ${KEY_CARDINALITY}`);
  console.log(`- Hot key ratio: ${HOT_KEY_RATIO}`);
  console.log(`- Hot keys: ${HOT_KEYS.length}`);
  console.log(`- Regular keys: ${REGULAR_KEYS.length}`);
  console.log(`- Base URL: ${BASE_URL}`);
}