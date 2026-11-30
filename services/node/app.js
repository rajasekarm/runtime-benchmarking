import Fastify from 'fastify'
import client from 'prom-client'

const REPLY = 'Processed message'
const ID = { type: 'string', pattern: '^[A-Za-z0-9._-]{1,128}$' }
const int = (maximum) => ({ type: 'integer', minimum: 0, maximum, default: 0 })
const obj = (properties, required = []) => ({ type: 'object', additionalProperties: false, properties, required })

const bodySchema = obj(
  {
    request_id: ID,
    conversation_id: ID,
    messages: {
      type: 'array',
      minItems: 1,
      maxItems: 64,
      // content's 65536 limit is in UTF-8 bytes (JSON schema maxLength counts code points), checked in the handler
      items: obj({ role: { enum: ['user', 'assistant'] }, content: { type: 'string' } }, ['role', 'content']),
    },
    metadata: obj({ tenant: { type: 'string', maxLength: 128 }, trace: { type: 'boolean' } }),
    workload: obj(
      { mode: { enum: ['minimal', 'alloc'] }, duration_ms: int(1000), payload_kb: int(1024), cyclic: { type: 'boolean', default: false } },
      ['mode'],
    ),
  },
  ['request_id', 'messages', 'workload'],
)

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

const badRequest = (reply, message) =>
  reply.code(400).send({ type: 'error', error: { type: 'invalid_request_error', message } })

export function build() {
  const registry = new client.Registry()
  client.collectDefaultMetrics({ register: registry })
  const duration = new client.Histogram({
    name: 'http_request_duration_seconds',
    help: 'HTTP request latency',
    labelNames: ['method', 'route', 'status'],
    buckets: [0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10],
    registers: [registry],
  })

  // Fastify's default Ajv strips unknown fields (removeAdditional) and coerces types; the contract needs both rejected.
  const app = Fastify({ ajv: { customOptions: { removeAdditional: false, coerceTypes: false, useDefaults: true } } })

  app.addHook('onResponse', async (request, reply) => {
    duration
      .labels(request.method, request.routeOptions.url ?? 'unmatched', String(reply.statusCode))
      .observe(reply.elapsedTime / 1000)
  })

  // Validation errors and malformed/empty JSON (FST_ERR_CTP_*) are all 400 here.
  app.setErrorHandler((err, request, reply) => {
    if (err.validation || err.statusCode === 400) return badRequest(reply, err.message)
    reply.send(err)
  })

  app.get('/health', async () => ({ status: 'ok' }))

  app.get('/metrics', async (request, reply) => {
    reply.type(registry.contentType)
    return registry.metrics()
  })

  app.post('/v1/messages', { schema: { body: bodySchema } }, async (request, reply) => {
    const { request_id, messages, workload } = request.body
    let inputUnits = 0
    for (const m of messages) {
      const bytes = Buffer.byteLength(m.content)
      if (bytes > 65536) return badRequest(reply, 'messages.content exceeds 65536 UTF-8 bytes')
      inputUnits += 1 + Math.ceil(bytes / 4)
    }
    if (workload.mode === 'alloc') allocWork(workload.payload_kb, workload.cyclic)
    return {
      request_id,
      status: 'completed',
      message: { role: 'assistant', content: REPLY },
      usage: { input_units: inputUnits, output_units: Math.ceil(Buffer.byteLength(REPLY) / 4) },
    }
  })

  return app
}
