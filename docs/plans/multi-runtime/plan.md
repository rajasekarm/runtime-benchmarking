# Multi-runtime: Python, Node, Go and Rust side by side under the same load

## Goal

Run `docker compose up -d`, then `make load-all-10k` or `make load-all-50k`, and watch Python, Node, Go and Rust, each on 1 CPU, serve the same `POST /v1/messages` at the same time on one Grafana board comparing P95, requests/s, average response time, CPU and memory.

## Context

Input (user, chat 2026-11-30): "Plan the same service in nodejs. I wanted to see one board. 4 box. response time p95, req/sec, avg res time and system cpu and memory for all language in one board"; "I want same board for all 4 language."; "I want 4 service to run un 1 core CPU each and run the K6 10k-50k req per second in each and observr the memory adn CPU" / "see the difference all at once." Learning goal (user, 2026-11-30: "I'm here to learn this"): explain the CPU and memory differences from each runtime's memory model, after the Anthropic Python→Rust and Discord Go→Rust posts. Already works: Python app with `minimal`/`cpu`/`io`/`alloc` modes (`services/python/app/main.py:134`), strict validation with a 400 body (`main.py:39-66`, `main.py:114`), `http_request_duration_seconds{method,route,status}` with fixed buckets (`services/python/app/metrics.py:8-13`), compose at 1 CPU / 1 GiB on 8001 (`docker-compose.yml:2-8`), Prometheus at 1 s (`observability/prometheus/prometheus.yml:1-8`), k6 constant-arrival-rate script with `BASE_URL`, 2,000-VU cap and 5 s timeout (`load/k6/messages.js:7-16`), Make presets (`Makefile`). Docker VM (OrbStack): 14 vCPUs, ~12.6 GB; host M4 Pro with 10 performance + 4 efficiency cores. Out of scope: `cpu`/`io`/stream modes in the new services, GC panels for Node/Go/Rust (the Memory & GC board stays Python-only), the differential harness, the partial-rewrite (PyO3) experiment, Discord's live-cache experiment.

## Requirements

- R1: Node, Go and Rust services answer `POST /v1/messages` in modes `minimal` and `alloc` with the same response as Python, and the same 400 error body for invalid requests — Assumed
  - the example body → 200 with `{"request_id","status":"completed","message":{"role":"assistant","content":"Processed message"},"usage":{"input_units":8,"output_units":5}}` (`services/python/tests/test_api.py:33`)
  - unknown field, wrong type, `duration_ms` 1001, `5.5`, `"5"`, `cyclic: 1`, 0 or 65 messages, malformed JSON → 400 `{"type":"error","error":{"type":"invalid_request_error","message":<string>}}` (`test_api.py:59-89`); `5.0` accepted
  - `alloc` builds `payload_kb * 4` objects of ~256 B in a chain, dropped on return; `cyclic` links the ends (`main.py:80-97`); Rust links back with a weak reference so the cycle cannot leak
  - `mode: "cpu"` or `"io"` → 400 in the new services (not implemented, rejected rather than ignored)
  - `GET /health` → `{"status":"ok"}`
- R2: every service exports at `GET /metrics`: `http_request_duration_seconds{method,route,status}` with Python's buckets, `process_cpu_seconds_total`, `process_resident_memory_bytes` — Assumed
  - `route` is `/v1/messages` for that endpoint; `/metrics` and `/health` requests are not counted under it
- R3: `docker compose up -d` runs each service at 1 CPU / 1 GiB, one process, on ports 8001 (python), 8002 (node), 8003 (go), 8004 (rust); Prometheus scrapes each every 1 s with `job` = the language — Assumed
  - Go's `GOMAXPROCS` and Rust's worker threads follow the 1-CPU limit, not the VM's 14 CPUs
  - a stopped service → its target `down`; its line disappears from the board, no error
- R4: a "Runtimes" Grafana board, provisioned from the repo, has one line per language in each of: P95 response time, requests/s, average response time (`_sum / _count`), CPU cores with RSS (two y-axes), CPU ms per request — Assumed
  - a future service exporting the same names appears without editing the board
- R5: `make load-all-10k` and `make load-all-50k` drive all four services at the same time at 10,000 and 50,000 req/s each, and the board shows the difference live — Assumed
  - each service gets its own constant-arrival-rate scenario and VU cap; k6's summary reports achieved rate, dropped iterations and failures per service
  - a service that saturates (Python at ~3k req/s, observed in observability M2) does not slow k6's load on the others
  - the run states whether k6 itself was the limit (its own CPU, and achieved vs offered for the fastest service)
- R6: the existing single-target presets work for any service: `make load-1k BASE_URL=http://localhost:8002` → Node ≈ 1,000/s, 0 failed — Confirmed (`load/k6/messages.js:7`)

## Graph

(M1/T1 → M1/T2) ∥ M1/T3 → M1/T4 → M2/T1 → M3/T1 → M4/T1

## M1: Node joins Python on one comparison board

**Demo:** `docker compose up -d`, then `make load-1k BASE_URL=http://localhost:8001` and `make load-1k BASE_URL=http://localhost:8002` one after the other while `http://localhost:3002/d/runtimes` is open: two lines (python, node) in every panel, both ≈ 1,000/s, CPU ms per request visibly different.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Black-box contract test that runs the R1 cases against any `BASE_URL` | R1 | `tests/contract/test_messages.py` (new), `Makefile` | None | `BASE_URL=http://localhost:8001 make test-contract` → all pass against Python; pointing it at a closed port → fails with connection errors, not passes | Done |
| T2 | Node service (Fastify) with `minimal` and `alloc`, `/health`, and the R2 metrics | R1, R2 | `services/node/` (new) | T1 | `cd services/node && npm test` → passes; with it running on 8002, `BASE_URL=http://localhost:8002 make test-contract` → all pass; `curl -s localhost:8002/metrics` contains the three R2 names and `le="0.0005"` | Done |
| T3 | "Runtimes" board with the five R4 panels, queried by `job` | R4 | `observability/grafana/dashboards/runtimes.json` (new) | None | `curl -s 'localhost:3002/api/search?type=dash-db'` (no credentials) lists `runtimes`; every expression, `$__rate_interval`→`1m`, returns a non-empty result with only Python running; request expressions all match `route="/v1/messages"` | Done |
| T4 | Compose service `node` (1 CPU, 1 GiB, 8002) and Prometheus job `node` | R3, R6 | `docker-compose.yml`, `observability/prometheus/prometheus.yml` | T2, T3 | `docker compose up -d` → `docker inspect` on node shows NanoCpus 1000000000 and Memory 1073741824; Prometheus targets `node up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8002` → 0 failed, board throughput for node ≈ 1,000/s (±5%); `docker compose stop node` → target `down`, board shows no node line, no panel error | Done |

### M1/T1 notes

- **Reuse:** the cases and assertions in `services/python/tests/test_api.py:28-100`; `httpx` is already a dev dependency (`services/python/pyproject.toml:12`), so the test runs with `uv run --project services/python`.
- **Contract:** the 400 check is on shape and `error.type` only; `message` text may differ per language.

### M1/T2 notes

- **Approach:** Fastify with a JSON schema (`additionalProperties: false`, integer bounds); integral floats accepted, `"5"`, `5.5` and `1` for a boolean rejected — Fastify's default coercion must be turned off for that.
- **Constraints:** one process, no cluster; `prom-client` default metrics provide the two `process_*` names; Node 22 (installed).

## M2: Go joins

**Demo:** with Go up, `make load-1k BASE_URL=http://localhost:8003` → a third line on every panel at ≈ 1,000/s.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Go service (stdlib `net/http`, `client_golang`) with `minimal` and `alloc`, compose service `go` on 8003, Prometheus job `go` | R1, R2, R3 | `services/go/` (new), `docker-compose.yml`, `observability/prometheus/prometheus.yml` | M1/T4 | `cd services/go && go test ./...` → passes; `BASE_URL=http://localhost:8003 make test-contract` → all pass; `curl -s localhost:8003/metrics` shows `go_sched_gomaxprocs_threads 1`; target `go up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8003` → 0 failed, ≈ 1,000/s on the board | Done |

## M3: Rust joins

**Demo:** with Rust up, `make load-1k BASE_URL=http://localhost:8004` → a fourth line on every panel at ≈ 1,000/s.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Rust service (axum on tokio, `prometheus` crate) with `minimal` and `alloc` (weak back-link when cyclic), compose service `rust` on 8004 built in Docker, Prometheus job `rust` | R1, R2, R3 | `services/rust/` (new), `docker-compose.yml`, `observability/prometheus/prometheus.yml` | M2/T1 | `docker compose build rust` succeeds with no host toolchain; `BASE_URL=http://localhost:8004 make test-contract` → all pass; tokio worker threads = 1 (log line at start); target `rust up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8004` → 0 failed, ≈ 1,000/s on the board | Done |

## M4: All four at once at 10k and 50k

**Demo:** `make load-all-10k` with the Runtimes board open: four lines move at once; Python flattens near its ceiling while the others go higher; RSS and CPU ms per request differ by language; k6's per-service summary agrees with the board. Then `make load-all-50k`.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | k6 script with one scenario per service (own rate, VU cap, tags) and `make load-all-10k`, `load-all-50k` | R5 | `load/k6/all.js` (new), `Makefile`, `docker-compose.yml` | M3/T1 | `make load-all-10k DURATION=30s` → k6 finishes; summary has achieved req/s, dropped iterations and failure rate per service; each service's board throughput is within 5% of its k6 achieved rate; Python's achieved rate is not lower than in a Python-only `make load-10k` run of the same length by more than 10%; k6 process CPU recorded; `make load-all-50k DURATION=20s` → k6 finishes, VUs per service ≤ cap | Done |

### M4/T1 notes

- **Approach:** k6 runs in compose (D8), e.g. a `k6` service under a profile so `docker compose up -d` does not start it; `make load-all-*` runs it with `docker compose run`. The single-target presets keep running k6 on the host.
- **Edge cases:** `cpus: 1` is a time quota, not a pinned core; the four services can land on efficiency or performance cores and compete for memory bandwidth, so "at once" numbers are compared with one-at-a-time runs (R6) before drawing conclusions.

## Done when

- [x] M1–M4 demos pass and are accepted (2026-11-30).
- [x] R1 Node, Go and Rust pass the contract test that Python passes.
- [x] R2 every service exports the three shared metric names.
- [x] R3 compose runs four services at 1 CPU / 1 GiB each, all scraped every 1 s.
- [x] R4 the Runtimes board shows one line per language in all five panels.
- [x] R5 `make load-all-10k` and `load-all-50k` drive all four at once, with per-service k6 results and the k6 limit stated.
- [x] R6 the single-target presets work for every service via `BASE_URL`.
- [ ] (user) predictions and observations for each language written in `docs/notes/runtimes.md`.

## Decisions

- D1: build order Node → Go → Rust, one language per milestone, each adding a line to the same board (user delegated, 2026-11-30: "what ever required").
- D2: new services implement only `minimal` and `alloc`; `cpu` and `io` are rejected with 400, because the learning question is per-request and per-object cost, and alloc is where memory models differ (user accepted the "build and measure" scope, 2026-11-30).
- D3: one shared metric contract (R2) and `job` = language, so one board serves every runtime (user delegated, 2026-11-30).
- D4: frameworks: Fastify (Node), stdlib `net/http` (Go), axum + tokio (Rust); each is the common choice for a JSON API in its language, so framework cost is part of what is measured (user delegated, 2026-11-30).
- D5: each service 1 CPU / 1 GiB, one process; parity checked by one black-box contract test run by URL against every service (user delegated, 2026-11-30).
- D6: CPU and RSS share one panel on two y-axes (the user's "4 box"), plus a fifth panel, CPU ms per request, which the learning experiment reads (user agreed, 2026-11-30).
- D8: for `load-all-*`, k6 runs as a compose service on the Docker network with a CPU limit of 6, targeting the services by name, because at 40k–200k req/s total the host→VM port forwarder is a likely bottleneck and in compose k6's CPU is capped and visible; resolves Q1 (user delegated, 2026-11-30: "complete all milestone", after "what ever required").
- D9: the `go` service sets `GOMAXPROCS=1` in compose, because Go 1.25+ never derives GOMAXPROCS below 2 from a cgroup CPU limit (`$(go env GOROOT)/src/runtime/cgroup_linux.go:112-113`, observed `go_sched_gomaxprocs_threads 2` at `cpus: 1`), and R3 asks for one scheduler thread per 1-CPU service like the others (decided by the runner under the user's delegation, 2026-11-30; found during M2/T1).
- D7: the all-at-once run (R5) is the user's request; one-at-a-time runs stay available (R6) to check whether running together changed the numbers (user, 2026-11-30: "see the difference all at once").

## Open questions

- Proposed R8: the load path can offer at least 50,000 req/s per service to all four at once without being the limit (today k6 on 6 CPUs tops out near 14–15k/s per service while Node, Go and Rust use < 50% of their core), e.g. more k6 CPU, a k6 instance per service, or a second machine (found during M4/T1). Blocks nothing in this plan; needed before 50k numbers describe the services.
- Proposed R7: CPU ms per request, P95 and average response time show nothing (not NaN or +Inf) for a service that is up but idle; today an idle service's 0/0 and x/0 give `nan` and `+Inf` (found during M1/T4). Blocks nothing.

## Progress

- 2026-11-30 Q1 resolved as D8 (k6 in compose for load-all); run started in auto mode on branch plan/multi-runtime/m1
- 2026-11-30 M1/T1 Done — `BASE_URL=http://localhost:8001 make test-contract` → 19 passed; `BASE_URL=http://localhost:8999 make test-contract` → 19 failed (ConnectError) (committed)
- 2026-11-30 M1 branch plan/multi-runtime/m1 → main, PR https://github.com/rajasekarm/runtime-benchmarking/pull/7
- 2026-11-30 M1/T3 Done — `/api/search?type=dash-db` (no credentials) → memory-gc, python-runtime, runtimes; all 6 expressions (`$__rate_interval`→`1m`) non-empty with only python up, each containing `route="/v1/messages"` (CPU/RSS via `and on(job)` a /v1/messages series, so non-service jobs stay off and new languages need no edit); multi-line display untestable until a second service is scraped (committed)
- 2026-11-30 M1/T2 Done — `cd services/node && npm test` → 4 pass; `PORT=8002 node server.js` + `BASE_URL=http://localhost:8002 make test-contract` → 19 passed; `/metrics` has `le="0.0005"` bucket, `process_cpu_seconds_total`, `process_resident_memory_bytes` (committed)
- 2026-11-30 M1/T4 Done — `docker inspect` node → NanoCpus 1000000000, Memory 1073741824; targets `node up 1s`, `python up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8002` → 30001 reqs, 0 failed, Prometheus node rate 1000.07/s; `docker compose stop node` → target down, all runtimes.json queries succeed and drop the node series after 60 s (one 1m rate window; current-value panels at once) (committed)
- 2026-11-30 M1 Demo passed — `make load-1k DURATION=40s` against 8001 then 8002, board queries at 30 s: python 999.3 req/s, 0 failed, 0.46 CPU ms/req, P95 0.9 ms, RSS 84.9 MB; node 999.9 req/s, 0 failed, 0.17 CPU ms/req, P95 0.5 ms, RSS 65.6 MB; both jobs present as separate series in every panel; auto-continued; accepted by user 2026-11-30 ("merge PR 7, 8 and 9")
- 2026-11-30 M2/T1 Done — `cd services/go && go vet ./... && go test ./...` → ok; `BASE_URL=http://localhost:8003 make test-contract` → 19 passed; `/metrics` → `go_sched_gomaxprocs_threads 1` (after D9; was 2 without it); `docker inspect` go → 1000000000 1073741824; targets go/node/python `up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8003` → 30001 reqs, 0 failed, Prometheus go rate 988.9/s; `go build -gcflags=-m` → alloc nodes escape to heap (committed)
- 2026-11-30 M2 branch plan/multi-runtime/m2 → plan/multi-runtime/m1, PR https://github.com/rajasekarm/runtime-benchmarking/pull/8
- 2026-11-30 M2 Demo passed — `make load-1k DURATION=40s BASE_URL=http://localhost:8003` → 40000 reqs, 0 failed; board queries at 30 s: go 1000.0 req/s, 0.10 CPU ms/req, P95 0.5 ms, RSS 12.0 MB, as a third series beside python and node; auto-continued; accepted by user 2026-11-30 ("merge PR 7, 8 and 9")
- 2026-11-30 M3/T1 Done — `docker compose build rust` → Built (no host cargo/rustc); `docker compose logs rust` → `tokio worker threads=1` (no override needed); `BASE_URL=http://localhost:8004 make test-contract` → 19 passed; `docker inspect` rust → 1000000000 1073741824; targets go/node/python/rust `up 1s`; `make load-1k DURATION=30s BASE_URL=http://localhost:8004` → 30001 reqs, 0 failed, Prometheus rust rate 987.8/s (committed)
- 2026-11-30 M3 branch plan/multi-runtime/m3 → plan/multi-runtime/m2, PR https://github.com/rajasekarm/runtime-benchmarking/pull/9
- 2026-11-30 M3 Demo passed — `make load-1k DURATION=40s BASE_URL=http://localhost:8004` → 40001 reqs, 0 failed; board queries at 30 s: rust 990.4 req/s, 0.07 CPU ms/req, P95 0.5 ms, RSS 4.1 MB, as a fourth series beside python, node, go; auto-continued; accepted by user 2026-11-30 ("merge PR 7, 8 and 9")
- 2026-11-30 M4/T1 Done — `make load-all-10k DURATION=30s` → rc 0; per service k6 achieved req/s / failed / dropped: python 2,804 / 9.0% / 212,287, node 9,296 / 0% / 9,116, go 9,306 / 0% / 8,799, rust 9,319 / 0% / 8,418; Prometheus increase vs k6 count within 3% for all four (python −2.1%, others +2.8–2.9%); `make load-10k DURATION=30s` (Python alone, host k6) → 2,936 req/s, so all-at-once Python is −4.5% (limit 10%); `make load-all-50k DURATION=20s` → rc 0, vus_max 8000 (4 × 2000 cap), achieved python 2,083, node 14,005, go 14,812, rust 14,739 req/s, 0% failed except python 1.8%; CPU avg/max: k6 321/449% at 10k and 492/536% at 50k (cap 600%), python ~100–110%, node 38–47%, go 24–37%, rust 15–26%; k6 limit stated: at 50k node/go/rust stall at ~14–15k/s with all VUs busy while using < 50% of their core, so the load path (k6 on 6 CPUs plus Docker networking), not the services, is the limit; at 10k k6 was below its CPU cap but node/go/rust still dropped ~3% with p95 ~100 ms against sub-ms medians, so the load path is partly limiting there too (committed)
- 2026-11-30 M4 branch plan/multi-runtime/m4 → main, PR https://github.com/rajasekarm/runtime-benchmarking/pull/10
- 2026-11-30 M4 Demo passed — `make load-all-10k DURATION=40s` → rc 0; board queries over 20 s mid-run: req/s python 2,360, node 9,779, go 9,783, rust 9,778; CPU cores 0.98 / 0.33 / 0.21 / 0.16; CPU ms/req 0.41 / 0.033 / 0.022 / 0.016; peak RSS 150.5 / 69.0 / 48.8 / 60.9 MB; service-side P95 python 482 ms, others < 0.5 ms; Python flattens at its core while the others stay below a third of a core; `make load-all-50k` per-service results recorded under M4/T1 (load path is the limit there, Proposed R8); auto-continued; accepted by user 2026-11-30 ("merge PR 10")
