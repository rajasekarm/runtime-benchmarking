// Constant-arrival-rate load on POST /v1/messages.
// Env: RPS, DURATION, MODE, PAYLOAD_KB, CYCLIC, MAX_VUS, BASE_URL.
import http from 'k6/http';
import { check } from 'k6';

const RPS = Number(__ENV.RPS || 100);
const BASE_URL = __ENV.BASE_URL || 'http://localhost:8001';
// VU cap (D3): overload shows as dropped iterations, not k6 running out of memory.
const MAX_VUS = Number(__ENV.MAX_VUS || 2000);

export const options = {
  scenarios: {
    load: {
      executor: 'constant-arrival-rate', rate: RPS, timeUnit: '1s', duration: __ENV.DURATION || '60s',
      preAllocatedVUs: Math.min(Math.max(50, RPS / 10), MAX_VUS), maxVUs: MAX_VUS,
    },
  },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(95)', 'p(99)'],
};

http.setResponseCallback(http.expectedStatuses(200));

// Spec example request without stream_chunks / chunk_interval_ms.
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
  const r = http.post(`${BASE_URL}/v1/messages`, body(`req-${__VU}-${__ITER}`), params);
  check(r, { 'status 200': (x) => x.status === 200 });
}
