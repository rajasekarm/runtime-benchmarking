import client from 'prom-client'

const REPLY = 'Processed message'
const OUTPUT_UNITS = Math.ceil(Buffer.byteLength(REPLY) / 4)
const ID = /^[A-Za-z0-9._-]{1,128}$/
const TOP_KEYS = new Set(['request_id', 'conversation_id', 'messages', 'metadata', 'workload'])
const WORKLOAD_KEYS = new Set(['mode', 'duration_ms', 'payload_kb', 'cyclic'])
const MODES = new Set(['minimal', 'alloc'])
const JSON_TYPE = { 'content-type': 'application/json' }
const utf8 = new TextDecoder('utf-8', { fatal: true }) // invalid UTF-8 -> invalid JSON, as in Python

const registry = new client.Registry()
client.collectDefaultMetrics({ register: registry })
const duration = new client.Histogram({
  name: 'http_request_duration_seconds',
  help: 'HTTP request latency',
  labelNames: ['method', 'route', 'status'],
  buckets: [0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10],
  registers: [registry],
})

// Module-level sink: the chain escapes here, so TurboFan's escape analysis cannot prove it
// unused and elide (scalar-replace) the allocations. Cleared before returning so it is garbage.
let sink = null

function allocWork(payloadKb, cyclic) {
  const n = payloadKb * 4
  if (n === 0) return
  // Each node: object header + `next`, plus a fresh 25-element array of small ints
  // (25 * 8 B elements + headers ≈ 250 B) on the V8 managed heap. Not a Buffer/ArrayBuffer,
  // whose bytes live off-heap as external memory and would bypass the GC being measured.
  const last = { payload: new Array(25).fill(0), next: null }
  let head = last
  for (let i = 1; i < n; i++) head = { payload: new Array(25).fill(0), next: head }
  if (cyclic) last.next = head
  sink = head
  sink = null
}

const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
const onlyKeys = (o, allowed) => Object.keys(o).every((k) => allowed.includes(k))
// JSON has one number type: 5.0 parses as 5 and passes; 5.5, strings and booleans fail.
const int = (v, lo, hi) => (Number.isInteger(v) && v >= lo && v <= hi ? v : null)

// Shared rule list (plan M1/T2 notes), in order. Returns [workload, null] or [null, '<field>: <reason>'].
export function validate(body) {
  if (!isObj(body)) return [null, 'body: must be a JSON object']
  for (const k in body) if (!TOP_KEYS.has(k)) return [null, `${k}: unknown field`]
  if (!Object.hasOwn(body, 'request_id')) return [null, 'request_id: required']
  for (const k of ['request_id', 'conversation_id']) {
    const v = body[k]
    if ((k === 'request_id' || v != null) && !(typeof v === 'string' && ID.test(v)))
      return [null, `${k}: must match ^[A-Za-z0-9._-]{1,128}$`]
  }
  const msgs = body.messages
  if (!Array.isArray(msgs) || msgs.length < 1 || msgs.length > 64) return [null, 'messages: must be an array of 1-64 items']
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i]
    if (!isObj(m) || !onlyKeys(m, ['role', 'content'])) return [null, `messages.${i}: must be an object with only role and content`]
    if (m.role !== 'user' && m.role !== 'assistant') return [null, `messages.${i}.role: must be user or assistant`]
    if (typeof m.content !== 'string' || Buffer.byteLength(m.content) > 65536)
      return [null, `messages.${i}.content: must be a string of at most 65536 UTF-8 bytes`]
  }
  const md = body.metadata
  if (md != null) {
    if (!isObj(md) || !onlyKeys(md, ['tenant', 'trace'])) return [null, 'metadata: must be an object with only tenant and trace']
    const t = md.tenant
    if (t != null && !(typeof t === 'string' && [...t].length <= 128)) // code points, as Python len()
      return [null, 'metadata.tenant: must be a string of at most 128 characters']
    if (md.trace != null && typeof md.trace !== 'boolean') return [null, 'metadata.trace: must be a bool']
  }
  const w = body.workload
  if (!isObj(w)) return [null, 'workload: required object']
  for (const k in w) if (!WORKLOAD_KEYS.has(k)) return [null, `workload.${k}: unknown field`]
  if (!MODES.has(w.mode)) return [null, 'workload.mode: must be one of minimal, alloc']
  const durationMs = int(Object.hasOwn(w, 'duration_ms') ? w.duration_ms : 0, 0, 1000)
  if (durationMs === null) return [null, 'workload.duration_ms: must be an integer 0-1000']
  const payloadKb = int(Object.hasOwn(w, 'payload_kb') ? w.payload_kb : 0, 0, 1024)
  if (payloadKb === null) return [null, 'workload.payload_kb: must be an integer 0-1024']
  const cyclic = Object.hasOwn(w, 'cyclic') ? w.cyclic : false
  if (typeof cyclic !== 'boolean') return [null, 'workload.cyclic: must be a bool']
  return [{ mode: w.mode, durationMs, payloadKb, cyclic }, null]
}

function messages(raw) {
  let body, work, err
  try {
    body = JSON.parse(utf8.decode(raw))
    ;[work, err] = validate(body)
  } catch {
    err = 'body: invalid JSON'
  }
  if (err) return [400, { type: 'error', error: { type: 'invalid_request_error', message: err } }]
  if (work.mode === 'alloc') allocWork(work.payloadKb, work.cyclic)
  let inputUnits = 0
  for (const m of body.messages) inputUnits += 1 + Math.ceil(Buffer.byteLength(m.content) / 4)
  return [200, {
    request_id: body.request_id,
    status: 'completed',
    message: { role: 'assistant', content: REPLY },
    usage: { input_units: inputUnits, output_units: OUTPUT_UNITS },
  }]
}

export async function handler(req, res) {
  const start = process.hrtime.bigint()
  const { method, url } = req
  let route = url, status = 200, headers = JSON_TYPE, payload
  if (method === 'POST' && url === '/v1/messages') {
    const chunks = []
    for await (const c of req) chunks.push(c)
    let out
    ;[status, out] = messages(Buffer.concat(chunks))
    payload = JSON.stringify(out)
  } else if (method === 'GET' && url === '/health') {
    payload = '{"status":"ok"}'
  } else if (method === 'GET' && url === '/metrics') {
    headers = { 'content-type': registry.contentType }
    payload = await registry.metrics()
  } else {
    route = 'unmatched'
    status = 404
    payload = '{"detail":"Not Found"}'
  }
  res.writeHead(status, headers).end(payload)
  duration.labels(method, route, String(status)).observe(Number(process.hrtime.bigint() - start) / 1e9)
}
