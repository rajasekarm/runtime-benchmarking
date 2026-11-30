# Observability: Prometheus + Grafana board for the Python app under k6 load

## Goal

Run `docker compose up -d`, drive the app with `make load-1k`, `make load-10k` or `make load-50k`, and watch throughput, latency, errors, CPU, RAM and GC move live on a Grafana board.

## Context

Input (user, chat 2026-11-28): "docker compose, k6, grafana and prom. Grafan with memory, cpu and GC board", "k6 should have 1k, 10k, 50k req/sec config", and for the board "throughput, latency, cpu, error, p50, 95, 99. RAM, GC view". Already works: the app serves Prometheus metrics at `GET /metrics` (`services/python/app/main.py:129`): `http_request_duration_seconds{method,route,status}` (`services/python/app/metrics.py:8`), `python_gc_pause_seconds{generation}` (`metrics.py:14`), `python_allocated_blocks` (`metrics.py:20`), plus the prometheus_client defaults `process_cpu_seconds_total`, `process_resident_memory_bytes` (Linux only, so inside the container), `python_gc_collections_total`, `python_gc_objects_collected_total`. The image listens on 8001 with one worker (`services/python/Dockerfile:7-8`). A compose service and k6 script existed before and were removed (D11 of `docs/plans/python-baseline/plan.md`); they are recoverable from commit `10f0e6d^` on branch `plan/python-baseline`. Out of scope: profiling, written experiment reports, alerting, k6's own metrics inside Grafana, streaming, Node/Go/Rust.

## Requirements

- R1: `docker compose up -d` starts the app (1 CPU, 1 GiB), Prometheus and Grafana; Prometheus scrapes the app's `/metrics` every 1 s and shows the target `up` — Assumed
  - app stopped → target `down`; Grafana panels show "No data", not errors
- R2: Grafana at `http://localhost:3002` opens with no login, with the Prometheus data source and the board already provisioned from files in the repo — Assumed
  - `docker compose down` then `up -d` → data source and board still there
  - no request to Grafana needs credentials (D2)
- R3: one board shows, for `POST /v1/messages`: throughput, errors, latency P50/P95/P99, CPU, RAM and GC — Assumed
  - Throughput: completed requests per second (the achieved rate, not k6's offered rate)
  - Errors: non-2xx responses per second
  - Latency: P50, P95, P99 from `http_request_duration_seconds`
  - CPU: cores used (`rate(process_cpu_seconds_total)`) and CPU ms per request
  - RAM: RSS (`process_resident_memory_bytes`) and live heap (`python_allocated_blocks`)
  - GC: collections per second by generation, objects collected per second, pause P99 from `python_gc_pause_seconds`, GC time share (pause seconds / CPU seconds)
  - `/metrics` scrapes and `/health` are excluded from throughput, errors and latency
- R4: one k6 script drives the app at a constant arrival rate with knobs `RPS`, `DURATION`, `MODE` (`minimal`/`cpu`/`io`/`alloc`), `PAYLOAD_KB`, `CYCLIC`, and the board's panels move during the run — Assumed
  - `MODE=alloc PAYLOAD_KB=64 CYCLIC=true` → objects collected per second clearly higher than the same run with `CYCLIC=false`
- R5: `make load-1k`, `make load-10k` and `make load-50k` run that script at 1,000, 10,000 and 50,000 requests per second — Assumed
  - 1k: the app kept up in the earlier baseline (about 0.54 of a core, 0 dropped), so throughput on the board ≈ 1,000/s
  - 10k and 50k: one worker on one CPU saturates; k6 reports dropped iterations and timeouts, throughput on the board stays far below the offered rate, latency climbs
  - k6 never exceeds about 2,000 virtual users and each request times out after 5 s (D3), so k6 does not run out of memory under overload
  - k6 may itself be the limit at 50k (it shares the Mac's cores); its summary (dropped iterations, achieved iterations/s) is what shows that

- R6: a second board, "Memory & GC", shows live heap climbing and dropping at each GC collection, at 1-second resolution, on the same timeline as collection markers (user, chat 2026-11-29: "I wanted to see memory and how GC cleans it", "can you make a new board only for that?") — Assumed
  - Panels: live heap (`python_allocated_blocks`, auto-scaled y-axis) with a marker per collection; objects freed per collection; RSS against live heap; GC pause per collection
  - Defaults: last 5 minutes, refresh 5 s, queries at 1 s steps; the existing "Python runtime" board is unchanged
  - Observed 2026-11-29 at 5 req/s, 16 KiB, cyclic: heap climbs ~850 blocks/s and drops ~2,000–2,500 blocks every ~3–4 s, at the same seconds the collections counter ticks
- R7: `make load-gc` runs a slow cyclic alloc load (5 req/s, `MODE=alloc`, `PAYLOAD_KB=16`, `CYCLIC=true`) so collections are seconds apart and each one is visible on the R6 board — Assumed
  - `make load-gc CYCLIC=false` → objects freed per collection and collected per second clearly lower than the cyclic run (only framework cycles remain)
  - at 1k req/s collections run ~27/s, faster than a 1 s scrape can separate, which is why the preset is slow

## Graph

M1/T1 → M1/T2 → M2/T1 → M3/T1

## M1: The stack runs and the board shows live app data

**Demo:** `docker compose up -d`, send some requests with `curl`, open `http://localhost:3002` without logging in, and the board shows non-empty throughput, latency, CPU, RAM and GC panels; `curl -s localhost:9090/api/v1/targets` shows the app target `"health":"up"`.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Compose file with the app (1 CPU, 1 GiB), Prometheus scraping it every 1 s, and Grafana; pinned image tags | R1 | `docker-compose.yml` (new), `observability/prometheus/prometheus.yml` (new) | None | `docker compose up -d` → three containers running; `docker inspect` on the app shows NanoCpus 1000000000 and Memory 1073741824; `curl -s localhost:9090/api/v1/targets` → app target `"health":"up"` with `scrapeInterval` `1s`; `docker compose stop python` → target `"health":"down"` within a few seconds; `curl -s localhost:3002/api/health` → 200 | Done |
| T2 | Provision the Prometheus data source and one dashboard with rows Traffic (throughput, errors, P50/P95/P99), CPU, RAM, GC; anonymous access | R2, R3 | `observability/grafana/provisioning/` (new), `observability/grafana/dashboards/` (new), `docker-compose.yml` | T1 | With the stack up and ~200 `curl` requests sent: `curl -s localhost:3002/api/datasources` (no credentials) lists the Prometheus source; `curl -s 'localhost:3002/api/search?type=dash-db'` lists the board; every panel expression in the dashboard JSON, with `$__rate_interval` replaced by `1m`, returns a non-empty result from `localhost:9090/api/v1/query`; throughput and latency expressions match only `route="/v1/messages"`; `docker compose down && docker compose up -d` → data source and board still listed | Done |

### M1/T1 notes

- **Reuse:** the app service from `git show 10f0e6d^:docker-compose.yml` (build `services/python`, port 8001, `cpus: 1`, `mem_limit: 1g`, `CPU_ITERS_PER_MS`, `LAB_GC_TRACE` passthrough with the `runs/` bind mount).
- **Constraints:** Prometheus and Grafana images pinned to exact version tags; no limits on them (they are not the system under test); Prometheus reaches the app by its compose service name.
- **Constraints:** ports 8001 (app), 9090 (Prometheus), 3002 (Grafana, mapped to the container's 3000) on localhost only.

### M1/T2 notes

- **Contract:** dashboard queries, all scoped to `route="/v1/messages"` where the metric has a route: throughput `sum(rate(http_request_duration_seconds_count[..]))`; errors the same with `status!~"2.."`; latency `histogram_quantile(q, sum by (le) (rate(http_request_duration_seconds_bucket[..])))` for 0.5, 0.95, 0.99; CPU cores `rate(process_cpu_seconds_total[..])`; CPU ms/request = CPU rate × 1000 / throughput; GC time share `sum(rate(python_gc_pause_seconds_sum[..])) / rate(process_cpu_seconds_total[..])`.
- **Approach:** files under `observability/grafana/provisioning/` mounted into Grafana, so the board survives `down`/`up` and is reviewed as code.
- **Constraints:** anonymous access with the Viewer role is enough to see the board; refresh every 5 s, default range last 15 minutes.
- **Edge cases:** live heap is in blocks, not bytes; the panel says so and draws RSS on its own axis.

## M2: Load presets drive the board

**Demo:** with the stack up and the board open, `make load-1k` shows throughput ≈ 1,000/s with P99 in the single-digit-to-tens of milliseconds; `make load-10k` shows throughput far below 10,000/s, latency climbing and k6 reporting dropped iterations; `make load-1k MODE=alloc PAYLOAD_KB=64 CYCLIC=true` shows GC objects collected per second rising over the `CYCLIC=false` run.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | k6 constant-arrival-rate script with the R4 knobs, a VU cap and 5 s request timeout, and `make load-1k`, `load-10k`, `load-50k` | R4, R5 | `load/k6/messages.js` (new), `Makefile` | M1/T2 | `make load-1k DURATION=30s` → k6 summary 0 failed requests, 0 dropped iterations, and the Prometheus throughput query ≈ 1,000/s (±5%); `make load-10k DURATION=20s` → k6 finishes without crashing, reports dropped iterations > 0, max VUs ≤ the cap, throughput query < 10,000/s; `make load-50k DURATION=15s` → k6 finishes, VUs ≤ the cap; the objects-collected-per-second query during `make load-1k DURATION=30s MODE=alloc PAYLOAD_KB=64 CYCLIC=true` is higher than during the same run with `CYCLIC=false` | Done |

### M2/T1 notes

- **Reuse:** `git show 10f0e6d^:load/k6/messages.js` (constant-arrival-rate, spec example body without the streaming fields per D8 of the baseline plan, env knobs); drop the summary-file writing, which only fed the removed README.
- **Approach:** `preAllocatedVUs` sized for the rate up to the cap, `maxVUs` = the cap (about 2,000), request `timeout: '5s'` (D3); a short warm-up is optional, not required.
- **Constraints:** k6 runs on the host against `localhost:8001` (D5); the Make targets pass `MODE`, `PAYLOAD_KB`, `CYCLIC` and `DURATION` through (D1).
- **Edge cases:** at overload k6 may print threshold or dropped-iteration warnings; the Make target must still exit after the run, and its exit code must not hide that the run happened.

## M3: A Memory & GC board shows the collector clearing the heap

**Demo:** with the stack up, `make load-gc` while `http://localhost:3002/d/memory-gc` is open: the live-heap line climbs and drops at each collection marker every few seconds while RSS stays flat; `make load-gc CYCLIC=false` shows much smaller objects freed per collection.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Provision the "Memory & GC" dashboard (live heap with GC markers, objects freed per collection, RSS vs live heap, GC pause per collection) and add `make load-gc` | R6, R7 | `observability/grafana/dashboards/memory-gc.json` (new), `Makefile` | M2/T1 | `curl -s 'localhost:3002/api/search?type=dash-db'` (no credentials) lists both boards; during `make load-gc DURATION=60s`, a 1 s `query_range` over 40 s of `python_allocated_blocks` and `sum(python_gc_collections_total)` shows ≥ 5 drops in live heap, each within ±1 s of a second where the collections counter increases (the counter lags the heap gauge by up to one scrape); every expression in `memory-gc.json` (template variables replaced) returns a non-empty result; `sum(rate(python_gc_objects_collected_total[30s]))` right after the cyclic run is clearly higher than right after `make load-gc DURATION=60s CYCLIC=false` | Done |

### M3/T1 notes

- **Reuse:** the dashboard provider already loads every file in `observability/grafana/dashboards/` (M1/T2); no provisioning change. `make load-gc` reuses `load/k6/messages.js` and the M2 Make variables.
- **Approach:** panel query interval / step of 1 s and `maxDataPoints` high enough that 5 minutes keeps 1 s points; collection markers from `python_gc_collections_total` increases (Grafana annotations or a bar series on the same time axis).
- **Contract:** dashboard uid `memory-gc`; objects freed per collection = increase of `python_gc_objects_collected_total` / increase of `python_gc_collections_total` over a short window; pause per collection = `rate(python_gc_pause_seconds_sum)` / `rate(python_gc_pause_seconds_count)`.
- **Edge cases:** live heap is in blocks, not bytes; the y-axis is not zero-based, so the ~1% sawtooth is visible, and the panel says so.

## Done when

- [x] M1 and M2 demos pass and are accepted.
- [x] M3 demo passes and is accepted.
- [x] R1 `docker compose up -d` starts app, Prometheus and Grafana; Prometheus scrapes `/metrics` every 1 s.
- [x] R2 Grafana opens with no login, data source and board provisioned from repo files.
- [x] R3 the board shows throughput, errors, P50/P95/P99, CPU, RAM and GC for `/v1/messages`.
- [x] R4 one k6 script drives the app with the listed knobs and the panels move.
- [x] R5 `make load-1k`, `load-10k`, `load-50k` run, with overload visible and k6 capped.
- [x] R6 a Memory & GC board shows live heap dropping at each collection, at 1 s resolution.
- [x] R7 `make load-gc` runs the slow cyclic preset; the acyclic variant frees clearly less per collection.

## Decisions

- D1: the presets are Make targets `make load-1k`, `make load-10k`, `make load-50k`, passing `MODE`, `PAYLOAD_KB` and `CYCLIC` through (user, 2026-11-28).
- D2: Grafana needs no login: anonymous access enabled, local machine only (user, 2026-11-28; resolves Q3).
- D3: k6 caps virtual users (about 2,000) and uses a 5 s request timeout, so overload at 10k and 50k shows as dropped iterations and timeouts instead of k6 running out of memory (user, 2026-11-28; resolves Q4).
- D4: the board has Traffic (throughput, errors, P50/P95/P99), CPU, RAM and GC rows (user, 2026-11-28: "throughput, latency, cpu, error, p50, 95, 99. RAM, GC view"; resolves Q2).
- D6: Grafana is published on host port 3002, because the `productlens` stacks already hold `localhost:3000` (`productlens-web-1`) and `localhost:3001` (`productlens-tracing-web-1`), and both stacks should run side by side (user asked to change the port, 2026-11-29; 3001 was first chosen without checking it).
- D5: k6 runs on the host Mac, not in compose, so at 10k/50k it does not take CPU from the Docker VM that holds the app (suggested 2026-11-28 when the user asked for a suggestion; not objected to; resolves Q1).

- D8: heap drops are matched to collections within ±1 s, not the same second, because the collections counter and the heap gauge are read at slightly different moments in a scrape and the counter can land one 1 s step later (user delegated the choice, 2026-11-30: "what ever required").
- D7: the Memory & GC view is a separate dashboard with its own slow preset, because at load-test rates collections are faster than the 1 s scrape (user, 2026-11-29).

## Open questions

None. Before the 10k/50k runs, stop other containers in the same Docker VM (the `productlens` stacks) so they do not compete for CPU; that is the user's call.

## Progress

- 2026-11-29 M1/T1 Done — `docker compose up -d` → grafana, prometheus, python running; `docker inspect` → NanoCpus=1000000000 Memory=1073741824; Prometheus targets → `python up 1s`, after `docker compose stop python` → `python down`, after start → `up`; `curl localhost:3002/api/health` → 200; `docker compose down` → 0 left, 11 productlens containers untouched (committed)
- 2026-11-29 M1 branch plan/observability/m1 → main, PR https://github.com/rajasekarm/runtime-benchmarking/pull/3
- 2026-11-29 M1/T2 Done — after 200 cyclic alloc requests: `curl localhost:3002/api/datasources` (no credentials) → Prometheus, uid prometheus, default; `/api/search?type=dash-db` → python-runtime; all 13 panel expressions (`$__rate_interval`→`1m`) return non-empty results from Prometheus (GC pause P99: 2 of 3 generations had collections); all 6 request expressions scoped to `route="/v1/messages"`; after `docker compose down && up -d` data source and board still listed (committed)
- 2026-11-29 M1 Demo passed — `docker compose up -d`, 300 cyclic alloc requests via curl, opened `http://localhost:3002/d/python-runtime` with no login: Traffic, CPU, RAM and GC panels all show data; Prometheus target `up`; accepted by user 2026-11-29 ("Start M2")
- 2026-11-29 PR #3 was squash-merged with only M1/T1 (merge 5ba2945) while still a draft; M1/T2 and the M1 demo moved to branch plan/observability/m1-board → main for a follow-up PR
- 2026-11-29 M2/T1 Done — `make load-1k DURATION=20s` → 20001 reqs at 1000/s, 0 failed, p99 5.89 ms, Prometheus throughput 982/s; `make load-10k DURATION=15s` → 2963 req/s achieved, 103,904 dropped, VUs max 2000, 9.7% failed (5 s timeouts), throughput 2813/s; `make load-50k DURATION=10s` → 3265 req/s achieved, 467,051 dropped, VUs max 2000, k6 finished; alloc 64 KiB at 1k: objects collected/s 39,881 acyclic vs 287,209 cyclic (7.2×) (committed)
- 2026-11-29 M2 Demo passed — the checks above are the Demo's three runs (1k steady at ~1000/s; 10k saturates at ~3k/s with dropped iterations and climbing latency; cyclic alloc raises GC objects collected/s 7.2× over acyclic); accepted by user 2026-11-30 ("resolve the conflict. and merge")
- 2026-11-30 PR #5 rebased onto main (dropped M1/T2 commits already squash-merged in #4) and squash-merged
- 2026-11-29 M3/T1 paused — `memory-gc.json` and `make load-gc` written (uncommitted), not verified: the Mac slept mid-run and Docker (OrbStack) stopped responding (`docker info` hangs; app, Grafana and Prometheus ports give no answer); needs OrbStack restarted, then Verify
- 2026-11-30 M3/T1 Done — `/api/search?type=dash-db` (no credentials) → memory-gc, python-runtime; `make load-gc DURATION=60s` → 301 reqs, 0 failed; 1 s `query_range` over the last 40 s → 11 live-heap drops, 11 within ±1 s of a collections-counter increase (check loosened from same-second, D8); all 6 `memory-gc.json` expressions non-empty; `sum(rate(python_gc_objects_collected_total[30s]))` 437/s cyclic vs 193/s after `CYCLIC=false` (2.3×; the acyclic remainder is framework cycles, ~1,866 objects per collection) (committed)
- 2026-11-30 M3 Demo passed — the cyclic and acyclic `make load-gc` runs above are the Demo; accepted by user 2026-11-30 ("merge PR 6 and run the plan")
