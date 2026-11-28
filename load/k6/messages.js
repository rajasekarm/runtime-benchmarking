// Constant-arrival-rate load on POST /v1/messages: a warm-up scenario, then a measured one.
// Env: RPS, DURATION (measured), WARMUP, MODE, PAYLOAD_KB, CYCLIC, SUMMARY, BASE_URL.
import http from 'k6/http';
import { check } from 'k6';

const RPS = Number(__ENV.RPS || 100);
const DURATION = __ENV.DURATION || '60s';
const WARMUP = __ENV.WARMUP || '30s';
const BASE_URL = __ENV.BASE_URL || 'http://localhost:8001';
// Enough VUs that k6 is not the limit: ~1 s of in-flight requests at the offered rate.
const VUS = Math.max(50, RPS);

const scenario = (duration, startTime) => ({
  executor: 'constant-arrival-rate', rate: RPS, timeUnit: '1s', duration, startTime,
  preAllocatedVUs: VUS, maxVUs: VUS * 2,
});

export const options = {
  scenarios: { warmup: scenario(WARMUP, '0s'), measured: scenario(DURATION, WARMUP) },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(95)', 'p(99)', 'p(99.9)'],
  // No-op thresholds so the measured scenario's submetrics appear in the summary.
  thresholds: {
    'http_req_duration{scenario:measured}': ['max>=0'],
    'http_reqs{scenario:measured}': ['count>=0'],
    'http_req_failed{scenario:measured}': ['rate>=0'],
    'dropped_iterations{scenario:measured}': ['count>=0'],
  },
};

http.setResponseCallback(http.expectedStatuses(200));

// Spec §3.1 example without stream_chunks / chunk_interval_ms (D8).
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
const params = { headers: { 'Content-Type': 'application/json' } };

// Wall-clock start (ms) so the sampler CSV can be aligned to the warm-up and measured windows.
export function setup() {
  return { start_ms: Date.now() };
}

export default function () {
  const r = http.post(`${BASE_URL}/v1/messages`, body(`req-${__VU}-${__ITER}`), params);
  check(r, { 'status 200': (x) => x.status === 200 });
}

export function handleSummary(data) {
  return { [__ENV.SUMMARY || 'summary.json']: JSON.stringify(data, null, 2) };
}
