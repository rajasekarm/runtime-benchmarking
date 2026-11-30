# Thin runtimes: the same minimal implementation in Python, Node, Go and Rust

## Goal

Measure the runtimes rather than the frameworks. All four services run the same minimal implementation (the thinnest HTTP layer, the standard JSON library, one hand-written validation function, a directly built response), and CPU per request is re-measured against today's framework numbers.

## Context

Input (user, chat 2026-11-30): "make the implementations same and re-measure", "use minimal library.", "this is to meaure just the runtime". Today the services use different machinery for the same logic (README "Setup"): FastAPI + pydantic (`services/python/app/main.py:39-151`), Fastify + Ajv (`services/node/app.js:9-99`), stdlib `net/http` with a map-built response (`services/go/main.go`), and axum with serde structs and a `json!` response (`services/rust/src/main.rs:85-185`). Framework results are in `README.md` ("Findings"). Contract test: `tests/contract/test_messages.py` (19 cases, `make test-contract`). Out of scope: cpu/io modes in the new services, a GC board for other languages, and lifting the k6 ceiling (Proposed R8 in `docs/plans/multi-runtime/plan.md`).

## Requirements

- R1: every service implements `POST /v1/messages`, `GET /health` and `GET /metrics` with the same minimal pattern — Assumed
  - HTTP: the thinnest server per language. Python is a raw ASGI callable on uvicorn (uvloop + httptools), with no FastAPI or Starlette at runtime. Node is `node:http`. Go is `net/http`. Rust is hyper 1.x with hyper-util on tokio (one worker thread), with no axum.
  - JSON: each language's standard or de facto parser and serializer (`json`, `JSON`, `encoding/json`, `serde_json`).
  - Validation: one hand-written function per language, implementing the shared rule list in M1/T2 notes in the same order. No pydantic, Ajv, JSON schema or validator crate.
  - Response: a plain native structure serialized once. Python dict, JS object, Go struct, Rust `#[derive(Serialize)]` struct. Go and Rust no longer build maps or `json!` trees.
  - Metrics: the same `http_request_duration_seconds` histogram recorded around the handler with a direct timer, no middleware framework, plus `process_cpu_seconds_total` and `process_resident_memory_bytes`. Python keeps its GC metrics (`services/python/app/metrics.py`) for the Memory & GC board.
- R2: all four still pass the unchanged 19-case contract test — Confirmed (`tests/contract/test_messages.py`)
- R3: CPU ms per request is measured for each service at a fixed 3,000 req/s, below saturation for all four, both before (frameworks) and after (thin) — Assumed
  - Method: one service at a time; k6 run with `docker run`, 9 CPUs, on the compose network; 60 s; CPU and request counts from Prometheus over the middle 40 s; k6 summary for failures and latency.
- R4: each service's one-core ceiling is stepped as far as k6 allows. Python at 3,000 / 4,000 / 5,000 / 6,000 req/s, Node at 30k / 40k / 50k, Go and Rust at 50k. Any step where k6 was the limit is stated — Assumed
- R5: the README records thin against framework results, setup and caveats — Assumed

## Graph

M1/T1 → M1/T2 → M1/T3 → M1/T4 → M1/T5 → M1/T6 → M1/T7

## M1: Same minimal implementation, re-measured

**Demo:** `BASE_URL=… make test-contract` passes against all four. The 3,000 req/s table shows CPU ms per request, framework against thin, for each language. README updated.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Baseline: measure the current framework services at 3,000 req/s | R3 | none (results in Progress) | None | Progress has, per service, achieved req/s, failed %, CPU cores and CPU ms/req over 40 s at 3,000 req/s | Done |
| T2 | Python thin: raw ASGI app, stdlib json, hand-written validation, direct timer; tests run without FastAPI | R1, R2 | `services/python/app/main.py`, `services/python/pyproject.toml`, `services/python/uv.lock`, `services/python/tests/`, `services/python/Dockerfile` | T1 | `make test-python` → pass; `fastapi` and `pydantic` absent from the runtime dependencies in `uv.lock`; rebuilt container passes `BASE_URL=http://localhost:8001 make test-contract` (19 passed); `/metrics` still has `python_gc_pause_seconds` and `python_allocated_blocks` | Done |
| T3 | Node thin: `node:http`, `JSON.parse`/`stringify`, hand-written validation, prom-client | R1, R2 | `services/node/` | T2 | `cd services/node && npm test` → pass; `fastify` absent from `package.json`; rebuilt container passes contract (19 passed) on 8002 | Done |
| T4 | Go: typed response structs, same validation order, direct timer | R1, R2 | `services/go/` | T3 | `go vet ./... && go test ./...` → ok; no `map[string]any` in the response path; contract (19 passed) on 8003; `go_sched_gomaxprocs_threads 1` | Done |
| T5 | Rust thin: hyper + hyper-util (no axum), serde Serialize response struct, direct timer | R1, R2 | `services/rust/` | T4 | `cargo test` in Docker → pass; `axum` absent from `Cargo.toml`; contract (19 passed) on 8004; log shows 1 worker thread | Done |
| T6 | Re-measure: 3,000 req/s per service, plus the R4 ceiling steps | R3, R4 | none (results in Progress) | T5 | Progress has the thin 3,000 req/s row per service next to T1's, plus framework Python (main) with `--no-access-log` (D4), and the step results with k6 CPU and a "k6 limit" note where it applies | Done |
| T7 | README: thin-runtime results next to the framework results, setup and caveats | R5 | `README.md` | T6 | README has a "Runtime only (thin)" section with the 3,000 req/s table (framework against thin), the ceilings, and the setup per language; every number matches Progress | Done |

### M1/T2 notes

- **Contract:** the shared validation rule list, the same order in every language. The first failure wins, giving 400 `invalid_request_error`.
  1. The body is valid JSON and a top-level object.
  2. No unknown keys at the top level. `request_id` is required.
  3. `request_id` and `conversation_id` (if present and not null) match `^[A-Za-z0-9._-]{1,128}$`.
  4. `messages` is an array of 1–64 items. Each item is an object with only `role` (`user` or `assistant`) and `content` (a string of at most 65,536 UTF-8 bytes).
  5. `metadata` is an object with only `tenant` (a string of at most 128 characters) and `trace` (a bool).
  6. `workload` is required and is an object with only `mode` (`minimal` or `alloc`; Python also accepts `cpu` and `io`), `duration_ms` (integer 0–1000), `payload_kb` (integer 0–1024) and `cyclic` (a bool). An integral float such as 5.0 is accepted; 5.5, strings and booleans are rejected for integers. Defaults: 0, 0, false.
- **Constraints:** no new libraries beyond the HTTP layer, the JSON library and the Prometheus client. The alloc work stays as it is in each language. Python keeps `cpu` and `io` (its tests cover them). Starlette may remain as a dev-only test dependency for its in-process test client.

## Done when

- [x] M1 demo passes and is accepted.
- [x] R1 all four use the minimal pattern.
- [x] R2 all four pass the unchanged contract test.
- [x] R3 the framework against thin table at 3,000 req/s exists for all four.
- [x] R4 ceilings stepped, with k6 limits stated.
- [x] R5 README updated.

## Decisions

- D1: "same implementation" means the same minimal pattern (R1), to measure the runtime and not the framework (user, 2026-11-30: "use minimal library.", "this is to meaure just the runtime").
- D2: replace the services in place. The framework numbers stay in the README as the "framework stacks" result (default proposed 2026-11-30, not objected to).
- D3: measure at a fixed 3,000 req/s for the equal comparison, because under saturation CPU per request inflates (README finding 1). Ceilings are stepped separately (default proposed 2026-11-30).

- D4: Python runs uvicorn with `--no-access-log`, because uvicorn logged one line per request and no other service logs per request (found during M1/T2 in the container logs). The T1 framework number for Python therefore includes access logging, so T6 also re-measures the framework Python image (built from `main`) with `--no-access-log` (decided by the runner, 2026-11-30).

## Open questions

None.

## Progress

- 2026-11-30 M1/T1 Done — framework services, one at a time, k6 `docker run` 9 CPUs, 3,000 req/s for 60 s, CPU from Prometheus over the middle 40 s: python 3,000 req/s, 0% failed, k6 p95 3.67 ms, 0.669 cores, **0.223 CPU ms/req**; node 3,000, 0%, 1.77 ms, 0.244 cores, **0.081**; go 3,000, 0%, 1.71 ms, 0.182 cores, **0.061**; rust 3,000, 0%, 1.54 ms, 0.100 cores, **0.033** (committed)
- 2026-11-30 M1/T2 Done — `make test-python` → 28 passed; `uv tree --no-dev` → only prometheus-client and uvicorn[standard] (fastapi, pydantic removed from uv.lock); rebuilt container with `--no-access-log` (D4): `BASE_URL=http://localhost:8001 make test-contract` → 19 passed, 0 per-request log lines; `/metrics` still has `python_gc_pause_seconds_count` and `python_allocated_blocks` (committed)
- 2026-11-30 M1/T3 Done — `cd services/node && npm test` → 5 pass; `grep -c fastify services/node/package.json` → 0; rebuilt container: `BASE_URL=http://localhost:8002 make test-contract` → 19 passed; `/metrics` has process_cpu_seconds_total, process_resident_memory_bytes and `le="0.0005"` buckets (committed)
- 2026-11-30 M1/T4 Done — `cd services/go && go vet ./... && go test ./...` → ok; `grep -c "map\[string" services/go/main.go` → 0 (typed `success`/`errorBody` structs, encoded once); rebuilt container: `BASE_URL=http://localhost:8003 make test-contract` → 19 passed; `go_sched_gomaxprocs_threads 1`; value checks follow the shared rule order, but type and unknown-key errors come from the typed decoder in document order (same for Rust); this affects only which 400 message an invalid request gets, not the valid-request path that is measured (committed)
- 2026-11-30 M1/T5 Done — `cargo test --locked` in rust:1.91.1 → 6 passed; `grep -c axum services/rust/Cargo.toml` → 0 (hyper 1.13.0, hyper-util 0.1.21, http-body-util 0.1.5); `json!` only in tests; `#[derive(Serialize)]` response structs; logs `tokio worker threads=1`; `BASE_URL=http://localhost:8004 make test-contract` → 19 passed; `/metrics` has process_* and `le="0.0005"` (committed)
- 2026-11-30 M1/T6 Done — same method as T1. **Thin at 3,000 req/s** (60 s, 0% failed for all): python 0.251 cores, **0.084 CPU ms/req**; node 0.230, **0.077**; go 0.169, **0.056**; rust 0.075, **0.025**. **Framework Python from main with `--no-access-log` (D4)** at 3,000: 0.558 cores, **0.186** (T1 with access log: 0.223). **Ceiling steps (thin, 40 s each):** python 3k–25k all kept up (0% failed; 25k at 0.718 cores, 0.029 ms/req), 30k → 27,169/s, 1.46% failed, 0.933 cores; 35k → 26,586, 40k → 25,504 (2.95% failed) — **python ceiling ≈ 27k/s**; node 30k kept up (0.707 cores), 40k → 39,775/s, 0 failed, 0.919 cores, 50k → 36,237/s, 1.42% failed, 0.961 cores — **node ceiling ≈ 40k/s**; go 50k → 49,689/s, 0% failed, 0.799 cores (not saturated, est. ~62k); rust 50k → 49,906/s, 0% failed, 0.400 cores (not saturated, est. ~125k). k6 CPU at most 475% of 900% in these runs, so k6 was not the limit for python or node; go and rust were not driven to saturation (not a k6 CPU limit at 50k; higher rates not run). Python steps beyond the planned 6k were added because 6k used only 0.31 cores (R4 "as far as k6 allows"). Stack restored: python container is the thin image; contract on 8001 → 19 passed (committed)
- 2026-11-30 M1/T7 Done — README: Setup describes the thin stacks (framework versions kept as the "Framework stacks" reference, code on main 3c61c31); new "Runtime only: the same minimal implementation" section with the 3,000 req/s table, the ceilings table and findings; old section renamed "Findings: framework stacks" with a note that its 25× and per-object conclusions describe FastAPI + pydantic; every number checked against this Progress log (committed)
- 2026-11-30 M1 branch plan/thin-runtimes/m1 → main, PR https://github.com/rajasekarm/runtime-benchmarking/pull/12
- 2026-11-30 M1 Demo passed — `BASE_URL=http://localhost:800{1,2,3,4} make test-contract` → 19 passed on each of the four thin services; README has the "Runtime only" section with the 3,000 req/s framework-vs-thin table (python 0.223/0.186 → 0.084, node 0.081 → 0.077, go 0.061 → 0.056, rust 0.033 → 0.025); accepted by user 2026-11-30 ("merge PR 12")
