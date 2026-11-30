import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { after, test } from 'node:test'
import { handler } from '../app.js'

const server = createServer(handler).listen(0)
await new Promise((r) => server.once('listening', r))
after(() => server.close())
const base = `http://127.0.0.1:${server.address().port}`

const EXAMPLE = {
  request_id: 'req-000001',
  conversation_id: 'conv-000001',
  messages: [{ role: 'user', content: 'Summarise the following text' }],
  metadata: { tenant: 'tenant-a', trace: true },
  workload: { mode: 'minimal', duration_ms: 5, payload_kb: 4 },
}
const raw = (body) => fetch(`${base}/v1/messages`, { method: 'POST', body })
const post = (workload, extra = {}) => raw(JSON.stringify({ ...EXAMPLE, ...extra, workload: { ...EXAMPLE.workload, ...workload } }))

test('example', async () => {
  const r = await post({})
  assert.equal(r.status, 200)
  assert.equal(r.headers.get('content-type'), 'application/json')
  assert.deepEqual(await r.json(), {
    request_id: 'req-000001',
    status: 'completed',
    message: { role: 'assistant', content: 'Processed message' },
    usage: { input_units: 8, output_units: 5 },
  })
})

test('cpu, io, unknown field, 5.5 -> 400', async () => {
  for (const r of [await post({ mode: 'cpu' }), await post({ mode: 'io' }), await post({}, { extra: 1 }), await post({ duration_ms: 5.5 })]) {
    assert.equal(r.status, 400)
    assert.equal((await r.json()).error.type, 'invalid_request_error')
  }
})

test('5.0 is accepted (raw JSON text)', async () => {
  const body = JSON.stringify(EXAMPLE).replace('"duration_ms":5', '"duration_ms":5.0')
  assert.match(body, /5\.0/)
  assert.equal((await raw(body)).status, 200)
})

test('alloc cyclic true/false -> 200', async () => {
  for (const cyclic of [true, false]) assert.equal((await post({ mode: 'alloc', payload_kb: 64, cyclic })).status, 200)
})

test('metrics has the 0.0005 bucket', async () => {
  const body = await (await fetch(`${base}/metrics`)).text()
  assert.match(body, /http_request_duration_seconds_bucket\{le="0.0005".*route="\/v1\/messages"/)
})
