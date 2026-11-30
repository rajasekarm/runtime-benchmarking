// All four services at once (R5): one constant-arrival-rate scenario per service, each with its own VU pool.
// Env: RPS (per service), DURATION, MODE, PAYLOAD_KB, CYCLIC, MAX_VUS (per service).
import http from 'k6/http';
import { check } from 'k6';

const RPS = Number(__ENV.RPS || 100);
const MAX_VUS = Number(__ENV.MAX_VUS || 2000);
const TARGETS = { python: 'http://python:8001', node: 'http://node:8002', go: 'http://go:8003', rust: 'http://rust:8004' };

const scenarios = {};
const thresholds = {};
for (const [name, url] of Object.entries(TARGETS)) {
  scenarios[name] = {
    executor: 'constant-arrival-rate', rate: RPS, timeUnit: '1s', duration: __ENV.DURATION || '60s',
    preAllocatedVUs: Math.min(Math.max(50, RPS / 10), MAX_VUS), maxVUs: MAX_VUS, env: { BASE_URL: url },
  };
  // Always-true thresholds: they only make the summary print per-service sub-metrics.
  thresholds[`http_reqs{scenario:${name}}`] = ['rate>=0'];
  thresholds[`http_req_failed{scenario:${name}}`] = ['rate<=1'];
  thresholds[`dropped_iterations{scenario:${name}}`] = ['count>=0'];
  thresholds[`http_req_duration{scenario:${name}}`] = ['p(95)>=0'];
}

export const options = { scenarios, thresholds, summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(95)', 'p(99)'] };

http.setResponseCallback(http.expectedStatuses(200));

// Same request as messages.js.
const body = (id) => JSON.stringify({
  request_id: id,
  conversation_id: 'conv-000001',
  messages: [{ role: 'user', content: 'Summarise the following text' }],
  metadata: { tenant: 'tenant-a', trace: true },
  workload: {
    mode: __ENV.MODE || 'minimal', duration_ms: 5,
    payload_kb: Number(__ENV.PAYLOAD_KB || 4), cyclic: __ENV.CYCLIC === 'true',
  },
});
const params = { headers: { 'Content-Type': 'application/json' }, timeout: '5s' };

export default function () {
  const r = http.post(`${__ENV.BASE_URL}/v1/messages`, body(`req-${__VU}-${__ITER}`), params);
  check(r, { 'status 200': (x) => x.status === 200 });
}
