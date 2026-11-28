# Python reference gateway: contract, harness, baseline

## Goal

Run one command that proves the Python Messages-API gateway matches the written contract across 150+ corpus cases, and one more that produces a recorded, repeatable baseline of its throughput, latency, CPU and RSS at 100, 500 and 1000 RPS, and a third that shows the Python garbage collector reclaiming live heap, drawn against RSS.

## Context

Input (user's spec `runtime-internals-performance-engineering-lab.md`, §1): "Build the same simplified, production-style **Messages API gateway** in four languages … The goal is not to prove Rust is faster. The goal is to find out *when, why, and by how much* one implementation behaves differently from another." Input (user, chat 2026-11-28): seeing the GC reclaim memory is a requirement. This is the lab's first milestone (Part 1 of the two-part structure decided 2026-11-28: the rewrite, then switching it to prod). The base document is Anthropic's post on migrating the Messages API to Rust; its headline gains were CPU and memory per request and median TTFT, and its method was differential verification at stage checkpoints. The repository is empty: nothing exists yet, so no behaviour is cited. The accepted contract defaults (requirement-cases R1 to R7, 2026-11-28) are the source for every Contract line below and get written down in `SPEC.md` first. Out of scope: Rust, Go and Node implementations; Part 2 (shadow router, checkpoint comparison, cutover); the partial-rewrite experiment; Linux VM provisioning; core-scaling and soak experiments; every spec experiment other than the baseline and Experiment 4. Experiment 4 (allocation and GC) is in scope because the user set seeing the collector reclaim memory as a requirement on 2026-11-28.

## Requirements

All Assumed: the repository has no code yet, so nothing is Confirmed. Source is the contract defaults the user accepted on 2026-11-28 (R1 to R7) and the GC requirement added the same evening (R8).

- R1: `POST /v1/messages` validates every request against the contract in fixed order and rejects failures with the contract error body — Assumed
  - integral float `5.0` → accepted as 5; `"5"` → 400 `invalid_request_error`
  - unknown field, invalid UTF-8, lone surrogate, zero-byte content → 400
  - body of 1 MiB + 1 byte, with or without `Content-Length` → 413 `request_too_large`
  - `GET /v1/messages` → 405 contract body with `Allow`; `/nope` → 404 contract body
- R2: workload modes `minimal`, `cpu`, `alloc`, `io`, `mixed` do the pinned work inside the bounds table — Assumed
  - `cpu` checksum equals the pinned value; `io` waits without CPU; `alloc` builds the pinned chain, open or cyclic; `retain` caps at `LAB_RETAIN_CAP` with FIFO eviction
  - `mode: stream` on `/v1/messages` → 400; composite caps exceeded → 400, never clamped
- R3: `POST /v1/messages/stream` emits deterministic SSE chunks from the seeded fake model, paced, with backpressure, disconnect cancellation and a write-stall timeout — Assumed
  - first chunk before any interval wait; `done` event carries `request_id` and usage
  - validation error → 400 JSON, not SSE; client disconnect stops production within one interval
- R4: usage is `input_units` = Σ(1 + ceil(utf8_bytes/4)) per message, `output_units` = ceil(reply bytes/4) non-stream or chunk count for stream — Assumed
  - spec example request → `input_units` 8
- R5: `/metrics` exposes the contract HTTP, stage, stream and runtime series (CPU, RSS, GC pause, cycles, freed), `Server-Timing` under trace, and `LAB_METRICS=off` removes them — Assumed
  - unmatched route labelled `unmatched`; ids never used as labels
- R6: a harness that shares no code with any gateway checks it against recorded expectations and reports mismatches as fingerprints — Assumed
  - Python gateway → `0 mismatches` over ≥ 150 cases; one flipped expectation → `1 mismatch` with `first_diff_byte` and both lengths
  - target down → `unavailable`, not mismatch
- R7: a repeatable baseline records P50/P95/P99/P99.9, CPU and RSS at 100, 500 and 1000 RPS, 3 repetitions each, plus instrumentation overhead and environment, labelled relative — Assumed
  - 1000 RPS saturates one core → dropped iterations and achieved rate recorded, limit not raised
- R8: the Python collector is seen reclaiming live heap, drawn against RSS, for acyclic, cyclic and retain-to-cap allocation, with collections, objects freed, pauses and retention quantified — Assumed
  - acyclic run → no GC-attributed heap drops; cyclic → drop at every collection; RSS after `POST /debug/gc` reported whatever it shows

## Graph

(M1/T1 ∥ M1/T2) → M1/T3; M1/T1 → M1/T4; (M1/T3, M1/T4) → M1/T5 → (M2/T1 ∥ M2/T2) → (M2/T3 ∥ M2/T4); M2/T2 → M2/T5; (M2/T1, M2/T3) → M3/T1 → M3/T3; M2/T2 → M3/T2; (M3/T1, M3/T2, M3/T3) → M3/T4 → M4/T1 → M4/T2

## M1: Contract written, Python gateway validates requests per contract, harness proves it

**Demo:** `make run-python` in one shell, then `make check-python` in another, prints `0 mismatches` over at least 60 validation cases, and `curl` with the spec's example request returns the example response with `input_units` 8.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Write the API contract: endpoints, schema and bounds, validation order, error body and types, SSE framing, usage formula, metric names and buckets, runtime-metric names, fake-model PRNG, alloc shape with `cyclic` flag, CPU loop, debug GC endpoint | R1, R2, R3, R4, R5, R8 | `SPEC.md` (new) | None | Review against the accepted defaults list; `grep -c -E 'splitmix64|FNV-1a|text/event-stream|invalid_request_error|request_too_large|runtime_gc_pause_seconds' SPEC.md` → 6 or more | Ready |
| T2 | Scaffold the Python service as a uv project with FastAPI + Uvicorn, `/health`, Makefile targets `run-python`, `test-python` | R1 | `services/python/pyproject.toml` (new), `services/python/app/` (new), `services/python/tests/test_health.py` (new), `Makefile` (new) | None | `make run-python` then `curl -s -w '%{http_code}' localhost:8001/health` → `{"status":"ok"}200`; `uv run --project services/python pytest services/python/tests/test_health.py` → passes | Ready |
| T3 | Implement request validation, the error contract (400/404/405/413 bodies replacing framework defaults), the non-stream response and usage formula for mode `minimal` | R1, R4 | `services/python/app/`, `services/python/tests/test_validation.py` (new) | T1, T2 | `uv run --project services/python pytest services/python/tests/test_validation.py` → passes with cases: 5.0 accepted as 5, `"5"` rejected, unknown field 400, invalid UTF-8 400, lone surrogate 400, body of 1 MiB + 1 byte 413, `GET /v1/messages` 405 with contract body, `/nope` 404 with contract body, example request 200 with `input_units` 8 | Draft |
| T4 | Build the differential harness CLI: corpus format, `record` and `check` modes, structural JSON compare with header allowlist, error compare on status and type only, fingerprint records | R6 | `harness/pyproject.toml` (new), `harness/harness/` (new), `harness/tests/test_compare.py` (new) | T1 | `uv run --project harness pytest harness/tests/test_compare.py` → passes: key order ignored, error message ignored, `Date`/`Server` ignored, `Content-Type` compared, mismatch yields `first_diff_byte` and both lengths | Draft |
| T5 | Write corpus v1 (every R1 validation case plus the divergence probes), record expected from the Python service, review the recording by hand, add `make check-python` | R1, R6 | `harness/corpus/v1.jsonl` (new), `harness/expected/python.jsonl` (new), `Makefile` | T3, T4 | `make check-python` → `0 mismatches, N cases` with N ≥ 60; copy expected to a temp file, flip one status, run with `--expected <tmp>` → `1 mismatch` with a fingerprint line | Draft |

### M1/T1 notes

- **Contract:** validation order is fixed: body size → UTF-8 validity → JSON parse → lone-surrogate scan → schema (unknown fields, types, enums, bounds) → route and mode rule → composite caps. First failure wins; message text is free, `error.type` is not.
- **Contract:** error body `{"type":"error","error":{"type":<t>,"message":<m>}}`; types: 400 `invalid_request_error`, 404 `not_found_error`, 405 `method_not_allowed_error`, 413 `request_too_large`, 500 `api_error`.
- **Contract:** SSE: `Content-Type: text/event-stream`, `event: chunk` with data `{"index","type","delta"}`, final `event: done` with `request_id` and `usage`; first chunk before any interval wait.
- **Contract:** usage: `input_units` = Σ per message (1 + ceil(utf8_bytes(content)/4)); `output_units` = ceil(bytes(reply)/4) non-stream, = `stream_chunks` for stream. Spec example's `output_units: 3` becomes 5.
- **Contract:** fake model PRNG is splitmix64 seeded with FNV-1a-64 of `request_id`; chunk type = `[text,text,text,thinking,tool_call][x mod 5]`; delta is `chunk_bytes` ASCII chars derived from successive outputs. Pin the exact mapping so other languages reproduce the bytes.
- **Contract:** metrics and 14 histogram buckets (0.0005 to 10 s) exactly as in R5; route label is the template, unmatched → `unmatched`; `Server-Timing` only when `metadata.trace` is true; reserve a `checkpoints` body field under trace for Part 2.
- **Contract:** CPU loop is FNV-1a-64 over a fixed 4 KiB buffer (byte i = i mod 256), iterations = `duration_ms` × `CPU_ITERS_PER_MS`.
- **Contract:** alloc shape per requested KiB: `k` container objects, each holding an `s`-byte payload and a `next` reference to the previous object, with `k` and `s` pinned in SPEC so one object is about 256 bytes; `cyclic: false` (default) leaves the chain open so refcounting frees it inline, `cyclic: true` links the last object back to the first so only the cycle collector can reclaim it; Rust implements the back-link as a weak reference because a strong cycle leaks.
- **Contract:** runtime metrics required from every gateway: `process_cpu_seconds_total`, `process_resident_memory_bytes`; runtimes with a collector add `runtime_gc_pause_seconds{kind}` with buckets `[1e-5, 2.5e-5, 5e-5, 1e-4, 2.5e-4, 5e-4, 1e-3, 2.5e-3, 5e-3, 0.01, 0.025, 0.05, 0.1, 1]`, `runtime_gc_cycles_total{kind}`, and `runtime_gc_freed_objects_total{kind}` or `runtime_gc_freed_bytes_total{kind}` where the runtime reports it; Rust exposes `rust_alloc_*` counters and no GC series; native collectors pass through under their own prefix (`python_*`, `nodejs_*`, `go_*`). Comparable across runtimes: CPU seconds per request, RSS at fixed concurrency, GC time share (`rate(runtime_gc_pause_seconds_sum) / rate(process_cpu_seconds_total)`), allocations per request where counted.
- **Contract:** `POST /debug/gc` runs a full collection and returns 204; it exists only when `LAB_DEBUG=1`, otherwise the route is a contract 404; Rust returns 204 without work.
- **Constraints:** bounds table from R2, body ≤ 1 MiB, messages 1 to 64, content ≤ 64 KiB, ids `^[A-Za-z0-9._-]{1,128}$`, role enum case-sensitive.

### M1/T2 notes

- **Constraints:** `requires-python = ">=3.13,<3.14"`, because 3.14 changes the collector's generations and `kind` is the generation number (D1).

### M1/T3 notes

- **Approach:** Pydantic v2 strict models plus a before-validator that accepts integral floats, because strict mode alone rejects 5.0 and lax mode accepts `"5"`.
- **Approach:** a body-size guard that reads at most 1 MiB + 1 byte so chunked uploads without `Content-Length` still get 413.
- **Edge cases:** invalid UTF-8 must be checked on raw bytes before JSON parsing; lone surrogates are detected by encoding the parsed text; duplicate keys last-wins is the parser default and stays; whitespace-only content is accepted, no trimming anywhere.
- **Edge cases:** Starlette's default 404 and 405 handlers are replaced; 405 keeps the `Allow` header.
- **Constraints:** user content is never echoed or logged; only `request_id` is echoed.

### M1/T4 notes

- **Contract:** corpus line: `{"id","method","path","headers","body_b64","expect":{"status","content_type","body"|"events","error_type"}}`; raw bodies are base64 because probes include invalid UTF-8 and malformed JSON.
- **Contract:** mismatch record: `case_id, stage, json_path|event_index, first_diff_byte, len_a, len_b`; the CLI prints one line per mismatch and a final `N mismatches, M cases`.
- **Approach:** separate uv project with httpx, because the harness must share no code with any system under test.
- **Edge cases:** target unreachable → `unavailable`, not mismatch; per-request timeout 5 s → `timeout`; the run continues after either.

## M2: All workload modes, SSE streaming and metrics pass the full corpus

**Demo:** `make check-python` prints `0 mismatches` over at least 150 cases including stream cases; `curl -N` on the stream endpoint shows paced `event: chunk` lines then `event: done`; `curl localhost:8001/metrics | grep http_request_duration_seconds_bucket` shows the 14 buckets.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Implement modes `cpu`, `alloc` (chain shape, `cyclic` flag, `retain` registry), `io`, `mixed` per SPEC, plus `make calibrate-python` | R2, R8 | `services/python/app/`, `services/python/tests/test_workload.py` (new), `Makefile`, `configs/calibration.md` (new) | M1/T5 | `uv run --project services/python pytest services/python/tests/test_workload.py` → passes: cpu 50 ms consumes ≥ 40 ms `process_time` and checksum equals the pinned value; io 50 ms has ≥ 50 ms wall and < 5 ms CPU; alloc 64 KiB shows ≥ 64 KiB tracemalloc peak; alloc with `cyclic: true` and no retain leaves objects that `gc.collect()` reports as > 0 collected, with `cyclic: false` it reports 0; retain fills to cap then evicts oldest; `mode: stream` on `/v1/messages` → 400; `make calibrate-python` prints an iterations-per-ms figure | Draft |
| T2 | Implement `/v1/messages/stream`: deterministic fake model, per-chunk work, SSE framing and pacing, disconnect cancellation, write-stall timeout | R3, R4 | `services/python/app/`, `services/python/tests/test_stream.py` (new) | M1/T5 | `uv run --project services/python pytest services/python/tests/test_stream.py` → passes: 3 chunks at 100 ms interval give 3 `chunk` + 1 `done`, first chunk under 50 ms, type sequence for `req-000001` equals the pinned sequence, validation error returns 400 JSON not SSE, `done` carries `output_units` 3 | Draft |
| T3 | Add Prometheus metrics, stage timings, `Server-Timing` under trace, the `LAB_METRICS=off` switch, and GC observability: `gc.callbacks` pause/cycles/freed metrics, `python_allocated_blocks` gauge, `LAB_GC_TRACE` per-collection CSV, `POST /debug/gc` under `LAB_DEBUG=1` | R5, R8 | `services/python/app/`, `services/python/tests/test_metrics.py` (new), `services/python/tests/test_gc_observability.py` (new) | T1, T2 | `uv run --project services/python pytest services/python/tests/test_metrics.py` → passes: `/metrics` has the six `http_*`/`stage_*`/`stream_*` names with exact labels and 14 buckets, unmatched route labelled `unmatched`, trace request returns `Server-Timing` with 4 stages, with `LAB_METRICS=off` no `http_` series appear; `uv run --project services/python pytest services/python/tests/test_gc_observability.py` → passes: 200 in-process `cyclic: true` alloc requests raise `runtime_gc_cycles_total{kind="0"}` and `python_gc_freed_blocks_total` above 0, the same 200 with `cyclic: false` add under 1% of that `runtime_gc_freed_objects_total`; with `LAB_GC_TRACE` set the CSV has rows where `blocks_after` < `blocks_before`; `POST /debug/gc` → 204 with `LAB_DEBUG=1`, 404 contract body without; `process_resident_memory_bytes` present on Linux, that assertion skipped on macOS | Draft |
| T4 | Extend the harness with SSE event-list comparison and grow the corpus to all modes, stream and usage cases | R2, R3, R6 | `harness/harness/`, `harness/tests/test_sse.py` (new), `harness/corpus/v1.jsonl`, `harness/expected/python.jsonl` | T1, T2 | `uv run --project harness pytest harness/tests/test_sse.py` → event framing parsed, mismatch reports `event_index`; `make check-python` → `0 mismatches` with N ≥ 150 | Draft |
| T5 | Client-behaviour tests: disconnect mid-stream, slow reader, stalled reader | R3 | `services/python/tests/test_stream_clients.py` (new) | T2 | `uv run --project services/python pytest services/python/tests/test_stream_clients.py` → passes: disconnect after chunk 2 of 100 stops production within one interval and increments `stream_client_disconnects_total`; slow reader never has more than one unread chunk produced ahead; reader stalled past `LAB_WRITE_TIMEOUT_S=0.5` gets the connection closed | Draft |

### M2/T1 notes

- **Approach:** `CPU_ITERS_PER_MS` comes from the environment with the measured value per host recorded in `configs/calibration.md`, because deterministic work per commit was chosen over startup self-calibration; the app carries this Mac's measured value as its default so tests pass on a fresh checkout.
- **Open:** the `cyclic: false` → 0 collected check must call the alloc function directly, or subtract a minimal-mode baseline; through HTTP the framework's own cycles make it non-zero (Q1).
- **Approach:** the loop's checksum is asserted in tests against a pinned value so compiled languages cannot dead-code-eliminate the same work later.
- **Contract:** registry cap `LAB_RETAIN_CAP`, default 10000, FIFO eviction; no clear endpoint.
- **Edge cases:** `duration_ms` 0 skips the stage without sleeping; `mixed` runs alloc → cpu → io; composite caps are validation errors, not clamps.
- **Edge cases:** `cyclic` with `retain` holds the cycle in the registry; FIFO eviction drops the registry reference and the cycle collector reclaims it at its next run, which is the visible "GC clearing memory" case for retained data.

### M2/T2 notes

- **Approach:** the producer awaits each write and flushes per chunk, so a slow reader bounds memory to one chunk plus the socket buffer.
- **Edge cases:** disconnect before first chunk, between chunks, and mid-write all stop the generator and release; nothing is logged at 5xx; internal error after the first byte emits `event: error` then closes.
- **Edge cases:** `chunk_interval_ms` 0 still yields to the event loop between chunks; `stream_chunks` 1 gives one chunk then `done`; delta is ASCII only.
- **Contract:** `LAB_WRITE_TIMEOUT_S` default 30; tests override it.

### M2/T3 notes

- **Constraints:** `prometheus_client` multiprocess mode is required once `LAB_WORKERS` > 1; this plan runs one worker, so leave a note in SPEC and do not build it here.
- **Edge cases:** `/health` and `/metrics` are counted under their own route labels; `request_id`, `conversation_id`, `tenant` never appear as labels.
- **Approach:** a `gc.callbacks` start/stop pair times each collection with `perf_counter` and reads `sys.getallocatedblocks()` on both sides; freed blocks = max(before − after, 0) into `python_gc_freed_blocks_total{kind}`; `info["collected"]` feeds `runtime_gc_freed_objects_total{kind}`; `kind` is the generation as a string.
- **Approach:** `LAB_GC_TRACE=<path>` appends one CSV row per collection: `ts, generation, duration_s, collected, blocks_before, blocks_after, rss_kb` (RSS from `/proc/self/statm` on Linux, blank elsewhere); off by default because gen-0 collections can run tens of times per second under load.
- **Constraints:** `sys.getallocatedblocks()` is assumed to count only pymalloc blocks (≤ 512 bytes); SPEC keeps each chain object under that size, and the first T3 test confirms the assumption.
- **Open:** the acyclic "under 1%" threshold is measured through HTTP, where FastAPI/asyncio cycles add per-request garbage (Q1).
- **Edge cases:** `python_allocated_blocks` is read at scrape time; `LAB_METRICS=off` also removes the runtime series and unregisters the callbacks; the default `process_*` and `python_gc_*` collectors stay registered.

### M2/T5 notes

- **Open:** "never more than one unread chunk produced ahead" cannot hold: uvicorn's producer only blocks once the transport buffer (~64 KiB) and kernel socket buffers fill. Replace with a bound check (Q2).
- **Edge cases:** the stalled-reader test needs chunks large enough to fill those buffers before the write timeout can fire.

## M3: Recorded baseline at 100, 500 and 1000 RPS on one core

**Demo:** `make bench-baseline` runs the k6 matrix against the containerised service and `cat experiments/00-baseline/README.md` shows the spec's experiment template filled with three repetitions per rate, P50/P95/P99/P99.9, CPU seconds, RSS, the instrumentation-off delta, and the environment block labelled as relative Mac/Docker numbers.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Containerise the service with pinned base image, CPU and memory limits, worker count from `LAB_WORKERS`, `LAB_*` env passthrough and a `runs/` bind mount for trace files | R7 | `services/python/Dockerfile` (new), `docker-compose.yml` (new) | M2/T1, M2/T3 | `docker compose up -d python` then `docker inspect` shows NanoCpus 1000000000 and Memory 1 GiB; `curl localhost:8001/health` → 200; container logs show 1 worker; `LAB_GC_TRACE=/runs/t.csv docker compose up -d python` followed by one alloc request leaves `runs/t.csv` on the host | Draft |
| T2 | Write k6 scenarios: constant-arrival-rate minimal mode with warm-up, and a stream scenario, both exporting JSON summaries | R7 | `load/k6/minimal.js` (new), `load/k6/stream.js` (new) | M2/T2 | `k6 run -e RPS=100 -e DURATION=10s load/k6/minimal.js` against the dev server → 0 failed requests, 0 dropped iterations, summary JSON written; `k6 run -e RPS=20 -e DURATION=10s load/k6/stream.js` → `http_req_waiting` p95 reported and 0 failures | Draft |
| T3 | Provision Prometheus scrape config at a 1 s interval and one Grafana dashboard: rate, errors, duration percentiles, CPU per request, RSS, live heap (`python_allocated_blocks`) against RSS, GC freed per second with pause P99, GC time share | R5, R7 | `observability/prometheus/prometheus.yml` (new), `observability/grafana/` (new), `docker-compose.yml` | T1 | `docker compose up -d` then `curl -s localhost:9090/api/v1/targets` shows the python target `"health":"up"`; open Grafana at `localhost:3000`, dashboard `baseline` renders the eight panels during a short k6 run, and the live-heap panel moves while RSS does not during a cyclic alloc burst | Draft |
| T4 | Add the cgroup CPU/RSS sampler and `make bench-baseline` (3 rates × 3 reps, plus one instrumentation-off run), capturing RSS at steady state, after 30 s idle, and after `POST /debug/gc`, then write up `experiments/00-baseline` | R7, R8 | `profiling/scripts/sample-cgroup.sh` (new), `Makefile`, `experiments/00-baseline/README.md` (new), `experiments/00-baseline/runs/` (new) | T1, T2, T3 | `make bench-baseline` → 10 summary JSON files and 10 sampler CSVs under `experiments/00-baseline/runs/`; README has every field of the spec's template filled, P99 values present for all three rates, `rss_steady`, `rss_idle_30s` and `rss_after_gc` for each rate, environment block includes image digest, Python version, `CPU_ITERS_PER_MS`, host, and the word `relative` | Draft |

### M3/T3 notes

- **Open:** keep or cut; R7 and R8 are met by the sampler, k6 summaries and `heap.png` without it, so it only adds live viewing (Q3).

### M3/T4 notes

- **Approach:** each run is 30 s warm-up then 60 s measured; the sampler reads `cpu.stat` usage_usec and `memory.current` inside the container every second via `docker exec`, because `docker stats` smooths and lags.
- **Approach:** the instrumentation-off run repeats 1000 RPS with `LAB_METRICS=off` and the README reports the delta as the instrumentation overhead.
- **Approach:** the three RSS points come from the sampler: the last measured second, 30 s after k6 exits, and 5 s after `POST /debug/gc`; the bench container runs with `LAB_DEBUG=1`, the default image does not.
- **Constraints:** k6 runs on the host and shares cores with the Docker VM; the README states this and labels all numbers relative. Primary numbers come from the Linux VM plan later.
- **Edge cases:** if 1000 RPS saturates one core, record dropped iterations and the achieved rate; do not raise the CPU limit to make it pass.

## M4: The Python collector is seen reclaiming memory, against a flat RSS

**Demo:** `make exp-alloc-gc` runs three 60 s alloc-mode loads (acyclic, cyclic, retain-to-cap) and `open experiments/04-allocation-gc/heap.png` shows: cyclic run, live heap sawtooths with a drop at every GC marker while RSS stays flat; acyclic run, live heap flat with no GC-attributed drops; retain run, live heap climbs to the cap then sawtooths on eviction. `experiments/04-allocation-gc/README.md` explains the three in terms of refcounting, the cycle collector and pymalloc arena retention, with numbers.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Write the k6 alloc scenario (`PAYLOAD_KB`, `CYCLIC`, `RETAIN` env knobs) and `make exp-alloc-gc`: three runs at a fixed rate with `LAB_GC_TRACE` and the cgroup sampler on, each followed by 30 s idle and `POST /debug/gc` | R8 | `load/k6/alloc.js` (new), `Makefile`, `experiments/04-allocation-gc/runs/` (new) | M3/T4 | `make exp-alloc-gc` → three run dirs each holding k6 summary JSON, sampler CSV and `gc-trace.csv`; cyclic trace has rows with `collected` > 0 and the acyclic trace's total `collected` is under 1% of the cyclic total; retain trace shows rows with `collected` > 0 only after the registry reached `LAB_RETAIN_CAP` | Draft |
| T2 | Plot script and write-up: live heap (trace `blocks_before`/`blocks_after` as a sawtooth) against sampler RSS with GC markers, one panel per run, plus the README on the spec template | R8 | `profiling/scripts/plot-gc.py` (new), `experiments/04-allocation-gc/README.md` (new), `experiments/04-allocation-gc/heap.png` (new) | T1 | `uv run profiling/scripts/plot-gc.py experiments/04-allocation-gc/runs` → writes `heap.png`; README states per run: collections per second, mean objects freed per collection, pause P99, RSS steady vs idle vs after `/debug/gc`, and the retention ratio (RSS over live heap); the acyclic panel has zero GC-attributed drops | Draft |

### M4/T1 notes

- **Approach:** one fixed rate (200 RPS, 64 KiB payload) rather than the baseline matrix, because the question is reclamation shape, not throughput; rate and payload are Makefile variables.
- **Open:** the acyclic "under 1%" threshold has the same framework-cycle problem as M2/T3 (Q1).
- **Constraints:** the trace file is written inside the container into the bind-mounted `runs/` directory; the sampler stays at 1 s, GC events carry their own timestamps so the plot aligns them.

### M4/T2 notes

- **Approach:** matplotlib via PEP 723 inline script metadata, resolved by `uv run`, so no project gains a dependency.
- **Edge cases:** if RSS does drop after `/debug/gc`, report it; the expected result is a plateau, but the chart shows whatever the sampler recorded.

## Done when

- [ ] M1, M2, M3 and M4 demos pass and are accepted.
- [ ] R1 requests validated in contract order; failures return the contract error body (400/404/405/413).
- [ ] R2 workload modes do the pinned work inside the bounds; `configs/calibration.md` records the CPU calibration method and value.
- [ ] R3 stream endpoint emits deterministic, paced SSE with backpressure, disconnect cancellation and stall timeout.
- [ ] R4 usage follows the contract formula.
- [ ] R5 `/metrics` exposes the contract HTTP, stage, stream and runtime series; `LAB_METRICS=off` removes them.
- [ ] R6 harness reports `0 mismatches` over ≥ 150 corpus cases including the divergence probes.
- [ ] R7 `experiments/00-baseline/README.md` records three repetitions per rate with percentiles, CPU, RSS, instrumentation overhead and environment, labelled relative.
- [ ] R8 `experiments/04-allocation-gc/heap.png` shows the cycle collector reclaiming live heap against RSS, and its README quantifies collections, objects freed, pauses and retention.

## Decisions

- D1: Python 3.13 managed by uv, FastAPI with `uvicorn[standard]` (uvloop, httptools), Pydantic v2 for validation, stdlib `json` for serialization, because that is the production-typical stack; SPEC documents that pydantic-core parses JSON in Rust, so part of the "Python" parse cost is native.
- D2: the harness is a separate uv project using httpx, because it must share no code with any implementation it checks.
- D3: CPU calibration is a checked-in constant per host, not startup self-calibration, because deterministic work per commit was the accepted default.
- D4: the M3 baseline runs on this Mac in Docker at 1 CPU and 1 worker, labelled relative, because the Linux VM is not provisioned; primary numbers are a later plan.
- D5: observability in this plan is one Prometheus scrape job and one Grafana dashboard, because the spec's eight dashboards add nothing to the baseline question.
- D6: the fake model is a splitmix64 stream seeded by FNV-1a-64 of `request_id`, because every later implementation must reproduce identical bytes without a shared library.
- D7: error types follow the Messages API naming (`invalid_request_error`, `not_found_error`, `request_too_large`, `api_error`) with `method_not_allowed_error` added, because the lab mirrors that API's contract.
- D8: the cross-runtime comparable set is CPU seconds per request, RSS at fixed concurrency, GC time share, and allocations per request; GC internals pass through under native prefixes, because the four memory managers differ too much for one-to-one series.
- D9: "GC clearing memory" is observed at heap level per collection (live blocks before and after, from `gc.callbacks`) with RSS drawn alongside, because pymalloc arenas are rarely returned to the OS and RSS alone would hide the reclamation.
- D10: `cyclic` defaults to false, because the post's named cost is refcount create/free; the flag exists so the cycle collector has garbage to reclaim in Experiment 4.
- D11: `POST /debug/gc` gated by `LAB_DEBUG=1`, same route in every language, because the memory-after-GC number needs a trigger and a signal is not portable across the four runtimes.
- D12: Experiment 4 joins this plan as M4, because the user set seeing the collector reclaim memory as a requirement on 2026-11-28; the other experiments remain later plans.

- D13: the plan gains a Requirements section (R1 to R8) and a Req column so `plan-runner` can run it; R1 to R7 keep the meaning of the accepted defaults, R8 is the GC requirement.
- D14: `runtime_gc_cycles_total` and `runtime_gc_freed_objects_total` repeat `prometheus_client`'s default `python_gc_*` series on purpose, so every runtime uses the same names (D8); only the pause histogram is new data.

## Open questions

- Q1 (Open, user): acyclic GC checks, "`cyclic: false` → 0 collected" and "under 1% of cyclic", count framework cycles when run through HTTP. Options: (a) call the alloc function directly for the strict check and keep HTTP runs threshold-free, reporting the ratio (recommended); (b) subtract a minimal-mode baseline run. Blocks R8: M2/T1, M2/T3, M4/T1.
- Q2 (Open, user): M2/T5 slow-reader check. Options: (a) producer stops advancing once buffers fill, and produced − read stays ≤ (transport + socket buffer) / `chunk_bytes` (recommended); (b) shrink socket buffers in the test to force one-chunk lag. Blocks R3: M2/T5.
- Q3 (Open, user): M3/T3 Prometheus + Grafana. Options: (a) cut it, since the sampler, k6 summaries and `heap.png` cover R7 and R8 (recommended); (b) keep it for live viewing during runs. Blocks R7: M3/T3, M3/T4.
- Linux VM for primary benchmark runs: provider, size, and who provisions it. Blocks nothing in this plan; gates the follow-on benchmark plan.

## Progress

- Not started
