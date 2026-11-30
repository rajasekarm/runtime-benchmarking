# Runtime benchmarking lab

The same HTTP service, `POST /v1/messages`, implemented in Python, Node, Go and Rust. Each one runs on **1 CPU and 1 GiB**, under the same k6 load, and is watched live on one Grafana board. The goal is to learn, by measuring, how each runtime spends CPU and memory: reference counting, tracing GC, and ownership.

## Run it

```sh
docker compose up -d                              # python :8001, node :8002, go :8003, rust :8004, Prometheus :9090, Grafana :3002
make load-1k BASE_URL=http://localhost:8002       # one service at a time (also load-10k, load-50k), k6 on the host
make load-all-10k                                 # all four at once (also load-all-50k), k6 in compose on 6 CPUs
make load-gc                                      # slow cyclic alloc load for the Memory & GC board
BASE_URL=http://localhost:8004 make test-contract # the same 19 request/response checks against any service
```

Boards (no login): `http://localhost:3002/d/runtimes` (all languages: P95, req/s, average response time, CPU + RSS, CPU ms per request), `/d/python-runtime`, `/d/memory-gc`.

## Setup the numbers below come from

| | Stack | Image |
| --- | --- | --- |
| Python | raw ASGI app on uvicorn 0.55 (uvloop 0.23 + httptools 0.9), 1 worker, `--no-access-log`; stdlib `json` | Python 3.13 |
| Node | `node:http`, `JSON.parse`/`JSON.stringify`, prom-client 15.1.3, one process | Node 22.12.0 |
| Go | stdlib `net/http` + `encoding/json` with typed response structs, `client_golang` 1.25, `GOMAXPROCS=1` | Go 1.26.4 |
| Rust | hyper 1.13 + hyper-util 0.1.21 on tokio 1.54 (1 worker thread), `serde_json` with `#[derive(Serialize)]` responses | Rust 1.91.1 |

All four use one hand-written `validate()` with the same rule order and no validation library. The "Framework stacks" numbers below were measured on the earlier stacks (FastAPI 0.165 + pydantic 2.14, Fastify 5.12.8, axum 0.8.9, Go with map-built responses); their code is on `main` before this change (commit `3c61c31`).

- **Machine:** Apple M4 Pro (10 performance + 4 efficiency cores), OrbStack Docker VM with 14 vCPUs and 12.6 GB.
- **Limits:** `cpus: 1` is a CFS time quota, not a pinned core.
- **Load:** k6 2.0.0, constant arrival rate, 5 s request timeout.
- **Workload:** `minimal` mode. That means validate the JSON strictly, compute usage, and return a fixed reply. The "Framework stacks" numbers therefore compare **whole stacks** (framework + JSON + validation + runtime); the "Runtime only" numbers compare the same minimal implementation.
- **Date:** measured on 2026-11-30.

## Runtime only: the same minimal implementation

### CPU per request at a fixed 3,000 req/s

One service at a time, 60 s, k6 `docker run` with 9 CPUs, CPU from Prometheus over the middle 40 s. 0% failed in every run.

| Service | Framework CPU ms/req | Thin CPU ms/req | Change |
| --- | --- | --- | --- |
| Python | 0.223 (uvicorn access log on) / 0.186 (access log off) | 0.084 | −62% / −55% |
| Node | 0.081 | 0.077 | −5% |
| Go | 0.061 | 0.056 | −8% |
| Rust | 0.033 | 0.025 | −24% |

### One-core ceilings (thin, 40 s steps)

| Service | Ceiling | Evidence | CPU ms/req near the ceiling |
| --- | --- | --- | --- |
| Python | ≈27,000/s | 30k offered → 27,169/s, 1.46% failed, 0.93 cores | 0.029 at 25k |
| Node | ≈40,000/s | 40k offered → 39,775/s, 0 failed, 0.92 cores | 0.024 at 30k |
| Go | ≈55,000/s | 100k offered → 54,696/s, 0 failed, 0.97 cores (50k → 49,689/s at 0.80 cores) | 0.016 at 50k, 0.018 at 100k offered |
| Rust | ≥66,000/s, not saturated (est. ~100,000/s) | 100k offered → 66,211/s, 0 failed, 0.67 cores; k6 was the limit | 0.008 at 50k, 0.010 at 100k offered |

In the 40 s steps k6 used at most 475% of its 900% CPU, so it was not the limit for Python or Node.

### 100,000 req/s offered to each service

Each service alone, 60 s, k6 `docker run` with 9 CPUs and a 6,000-VU cap. CPU from Prometheus over the middle 40 s.

| Service | Completed | Failed | Dropped by k6 | k6 median / p95 | Service CPU | CPU ms/req | Limited by |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Python | 27,684/s | 3.50% | 4,300,980 | 44 ms / 197 ms | 0.96 cores | 0.036 | its core |
| Node | 35,298/s | 1.79% | 3,829,922 | 46 ms / 198 ms | 0.96 cores | 0.027 | its core |
| Go | 54,696/s | 0% | 2,713,478 | 94 ms / 157 ms | 0.97 cores | 0.018 | its core |
| Rust | 66,211/s | 0% | 2,025,449 | 35 ms / 104 ms | 0.67 cores | 0.010 | k6 (664% of 900% CPU, all 6,000 VUs busy) |

- **On one core with the same minimal code, the throughput ranking is:**
  - Rust: ≥ 66k/s
  - Go: ~55k/s, about 2.0× Python
  - Node: ~35–40k/s, about 1.3–1.4× Python
  - Python: ~27k/s
- **Overload costs differ.** Node completed 35.3k/s at 100k offered, below its clean 39.8k/s at 40k, and failed 1.8%. Python held ~27k/s but failed 3.5%. Go and Rust failed nothing.
- **Go's ceiling came in below the estimate** (~62k predicted from 50k, ~55k measured). Its CPU per request rose from 0.016 to 0.018 ms at full load, so estimates from below saturation are approximate.
- **Rust's ceiling is not measured.** At 0.010 ms per request it is about 100k/s, which needs more load than one k6 on this machine can generate.

### Findings

- **Most of Python's earlier cost was the framework stack.** At 3k, the framework stack (FastAPI, Starlette, pydantic) cost ≈ 0.10 ms of the 0.186, and the access log ≈ 0.04 ms. Thin Python is 2.7× cheaper than the logged framework version, and its ceiling went from ~4k to ~27k req/s.
- **Runtime-only gaps are much smaller.** At 3k, Python ≈ 3.4× Rust and close to Node (0.084 vs 0.077). Near the ceiling, Python ≈ 3.6× Rust.
- **Node, Go and Rust barely changed** (−5%, −8%, −24%), because their frameworks were already thin. Rust gained most, from typed responses and dropping axum.
- **Caveat: thin Python still runs its hot path largely in C.** httptools parses HTTP, uvloop runs the event loop, and `json` uses its C accelerator. The Python bytecode per request is mostly `validate()` and the ASGI glue. That is what a minimal Python service looks like in practice, not pure interpreter cost.
- **Past its ceiling, thin Python degrades gently:** 27.2k → 25.5k/s at 40k offered, ~3% failed. The framework version collapsed (finding 3 below).

## Findings: framework stacks

These were measured on the framework versions (see Setup). Finding 1's "Python ~25× Rust" and finding 2's per-object conclusion describe FastAPI + pydantic, not Python itself (see "Runtime only").

### 1. CPU per request, and the one-core ceiling it predicts

CPU ms per request, measured **below saturation**:

| | CPU ms/request | vs Rust | Ceiling on 1 core | How the ceiling was found |
| --- | --- | --- | --- | --- |
| Python | ~0.24 | ~25× | ~4,000/s | 3,500/s clean (0 failed, k6 p95 4.4 ms) at 85% of the core |
| Node | 0.025 | ~2.6× | **~39,500/s** | measured: 50k offered → 39,538/s with the core at 0.96 |
| Go | 0.016 | ~1.7× | ~60,000/s (est.) | 50k offered → 49,865/s, 0 failed, at 0.80 of the core |
| Rust | 0.0096 | 1× | ~100,000/s (est.) | 50k offered → 49,894/s, 0 failed, at 0.48 of the core |

- **Max req/s on one core ≈ 1000 ÷ CPU ms per request.** This predicted Node's ceiling within ~7% (42k predicted, 39.5k measured).
- **Measure the cost below saturation.** Under overload Python's cost rose from 0.24 to 0.41–0.53 ms, because CPU went to queued and timed-out requests. That made my first ceiling estimate (2.4–3k) wrong.

### 2. Python's cost is per object, so it doesn't fall with load

CPU ms per request, at 1k req/s and at 10k req/s (all four at once):

| | at 1k | at 10k |
| --- | --- | --- |
| Python | 0.46 | 0.41 |
| Node | 0.17 | 0.033 |
| Go | 0.10 | 0.022 |
| Rust | 0.07 | 0.016 |

- **Node, Go and Rust got 4–5× cheaper at 10k.** Fixed costs that are paid per unit of time get spread over more requests: event-loop wakeups, timers, background GC work and metrics scrapes.
- **Python barely changed.** Its cost is in every request: bytecode interpretation, pydantic building an object per field, and reference-count updates. That is the per-object overhead the Anthropic post names.

### 3. Overload: a slow runtime collapses, a cheap one queues

| Run | Result |
| --- | --- |
| Python alone, 50k offered, 5 min | 3,389/s completed, **38.7% failed** (5 s timeouts), **~2,080/s succeeded**; k6 median 992 ms; RSS 150 → 191 MiB |
| Python, 25k offered with the other three, 10 min | 1,783/s, 2.2% failed, k6 median 989 ms |
| Node alone, 50k offered, 5 min | 39,538/s, 1.2% failed, k6 median 88 ms |

- **Past capacity, Python's useful throughput fell below half of its clean 3,500/s.** Thousands of queued requests each hold objects, and many time out after CPU has already been spent on them.
- **Node, also past capacity, kept 98.8% success.** Its requests are cheap, so the queue drains quickly.
- **The lesson:** refuse excess requests early instead of queueing them.

### 4. Memory: the runtime's footprint, connection cost, and why RSS isn't live data

| | Idle RSS | RSS under 5,000+ connections (50k run) |
| --- | --- | --- |
| Python | 83 MB | 191 MiB |
| Node | 56 MB | 103 MiB |
| Go | 10 MB | 168 MiB |
| Rust | 4 MB | 143 MiB |

- **Idle RSS is mostly the runtime and framework.** Under load, memory follows open connections: per-connection buffers, plus a goroutine stack per connection in Go.
- **Nothing leaked.** Over 10 minutes and about 10M requests per service, memory levelled off for all four.
- **RSS is not live data.** On the Memory & GC board, Python's live heap rises and falls at each collection while RSS stays flat. The allocator keeps freed pages for reuse.

### 5. Python's GC, observed

- **Reference counting frees acyclic objects immediately; the cycle collector only matters for cycles.**
  - At 1k req/s with 64 KiB of chained objects, GC freed 287,209 objects/s cyclic vs 39,881/s acyclic (7.2×).
  - At 5 req/s with 16 KiB, it freed 437/s cyclic vs 193/s acyclic (2.3×).
- **With no cycles in the work, the GC still frees ~190 objects/s.** Those are cycles created by FastAPI and pydantic.
- **Each heap drop on the board lines up with a collection** (11 of 11 within ±1 s).

### 6. Measurement lessons

- **Offered ≠ achieved.** k6's dropped iterations are the gap between the two.
- **The load generator is often the limit.** With all four at once, Node, Go and Rust all stalled at the same ~16k/s with spare CPU, while k6 sat near its 6-CPU cap. If the services were the limit, Rust would be well ahead.
- **Client latency ≠ server latency.** At 25k, k6 measured a median of ~86 ms while the services measured under 0.5 ms. At Node's ceiling the wait happens before the handler, so only the client sees it.
- **Metrics go dark under overload.** Python's `/metrics` shares the saturated event loop. It missed Prometheus's 800 ms scrape timeout for 9 of 10 minutes. Under overload, trust k6's numbers for Python.
- **The load tester has costs too.** k6's memory grew from 1.7 to 8.4 GB over 30M requests, because it keeps every sample to compute percentiles.
- **"1 CPU" needs checking per runtime.**
  - Go 1.25+ never sets GOMAXPROCS below 2 from a cgroup limit (`runtime/cgroup_linux.go`), so it is pinned to 1 in compose.
  - tokio picked 1 worker thread from the limit on its own.
- **Defaults and optimisers can quietly change the test.**
  - Fastify's default validator strips unknown fields instead of rejecting them.
  - V8 escape analysis and LLVM can remove unused allocations, so the alloc code defeats both on purpose.

## Not measured yet

- **Rust's true one-core ceiling.** At 100k offered it reached 66k/s on 0.67 cores before k6 ran out. The estimate is ~100k/s, and measuring it needs a second load generator or more k6 CPU.
- **The cost per object as a slope.** That means sweeping `MODE=alloc` over `PAYLOAD_KB`.
- **Node and Go GC behaviour.** The Memory & GC board is Python-only.
- **Discord's live-heap effect** (a large cache that stays alive).
- **A partial rewrite** (Python calling Rust per token).
- **The primary method:** a Linux VM with k6 on a second machine. Everything above is from a Mac dev box.

## References

- [Why Discord is switching from Go to Rust](https://discord.com/blog/why-discord-is-switching-from-go-to-rust) (Discord, 2020).
  - A tracing GC's cost depends on **live** data: Go had to scan a large LRU cache, with latency spikes about every 2 minutes from a forced GC, and `GOGC` tuning didn't help.
  - Rust frees an entry when its owner drops it, so cache size stopped costing latency.
- [Migrating our API to Rust](https://www.anthropic.com/research/migrating-api-to-rust) (Anthropic, 2026).
  - Python's overhead is per object ("each time it created an object, freed memory, or handed its work to the next task").
  - Moving to Rust cut CPU per request by ~70%, memory per request by >80%, and median time to first token by ~20%.
  - A partial rewrite gained only 8–10%, because each token crossed the Python↔Rust boundary three times.

Plans and run logs: `docs/plans/` (`observability/plan.md`, `multi-runtime/plan.md`).
