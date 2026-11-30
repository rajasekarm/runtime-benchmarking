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
| Python | FastAPI 0.165 + pydantic 2.14, uvicorn 0.55, 1 worker | Python 3.13 |
| Node | Fastify 5.12.8, one process | Node 22.12.0 |
| Go | stdlib `net/http`, `client_golang` 1.25, `GOMAXPROCS=1` | Go 1.26.4 |
| Rust | axum 0.8.9 on tokio 1.54 (1 worker thread) | Rust 1.91.1 |

- **Machine:** Apple M4 Pro (10 performance + 4 efficiency cores), OrbStack Docker VM with 14 vCPUs and 12.6 GB.
- **Limits:** `cpus: 1` is a CFS time quota, not a pinned core.
- **Load:** k6 2.0.0, constant arrival rate, 5 s request timeout.
- **Workload:** `minimal` mode. That means validate the JSON strictly, compute usage, and return a fixed reply. The numbers therefore compare **whole stacks** (framework + JSON + validation + runtime), not bare languages.
- **Date:** measured on 2026-11-30.

## Findings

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

- **The true one-core ceilings of Go and Rust.** Reaching them needs ~60k and ~100k req/s offered to one service.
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
