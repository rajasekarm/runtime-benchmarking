import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from '../app.js'

const app = build()
const EXAMPLE = {
  request_id: 'req-000001',
  conversation_id: 'conv-000001',
  messages: [{ role: 'user', content: 'Summarise the following text' }],
  metadata: { tenant: 'tenant-a', trace: true },
  workload: { mode: 'minimal', duration_ms: 5, payload_kb: 4 },
}
const post = (workload, extra = {}) =>
  app.inject({ method: 'POST', url: '/v1/messages', payload: { ...EXAMPLE, ...extra, workload: { ...EXAMPLE.workload, ...workload } } })

test('example', async () => {
  const r = await post({})
  assert.equal(r.statusCode, 200)
  assert.deepEqual(r.json(), {
    request_id: 'req-000001',
    status: 'completed',
    message: { role: 'assistant', content: 'Processed message' },
    usage: { input_units: 8, output_units: 5 },
  })
})

test('cpu, io and unknown field -> 400', async () => {
  for (const r of [await post({ mode: 'cpu' }), await post({ mode: 'io' }), await post({}, { extra: 1 })]) {
    assert.equal(r.statusCode, 400)
    assert.equal(r.json().error.type, 'invalid_request_error')
  }
})

test('alloc cyclic true/false -> 200', async () => {
  for (const cyclic of [true, false]) assert.equal((await post({ mode: 'alloc', payload_kb: 64, cyclic })).statusCode, 200)
})

test('metrics has the 0.0005 bucket', async () => {
  const r = await app.inject('/metrics')
  assert.match(r.body, /http_request_duration_seconds_bucket\{le="0.0005".*route="\/v1\/messages"/)
})
