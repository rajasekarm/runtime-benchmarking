# Python baseline: build the API, load test it, measure it

## Goal

Run the Python Messages API in a 1-CPU container, load it with k6 at 100, 500 and 1000 RPS, and read a recorded baseline of latency, CPU and RSS, plus a chart of the garbage collector reclaiming live heap against RSS.

## Context

Input (user's spec `runtime-internals-performance-engineering-lab.md`, §14): "Keep the first milestone small: … Implement the Python reference API. Implement the minimal-request and CPU/I/O workload modes. Add correctness tests. Add a k6 baseline test. Add Prometheus metrics … Run a low-load baseline and capture CPU/RSS." Input (user, chat 2026-11-28): "Build API. Run load test. Measure. It should be very simple right?" and seeing the GC reclaim memory is a requirement. The repository is empty; nothing exists to cite. Out of scope (deferred to the plan before Rust, draft kept in `docs/plans/deferred-pre-rust/full-plan-draft.md`): full `SPEC.md`, differential harness and corpus, streaming (Mode F), `mixed` mode, retained registry, Grafana, instrumentation-off run, `/debug/gc`, body-size limit, Node/Go/Rust.

## Requirements

All Assumed: no code exists yet.

- R1: `POST /v1/messages` accepts the spec §3.1 request and returns the spec response shape; any invalid request returns 400 with body `{"type":"error","error":{"type":"invalid_request_error","message":<text>}}` — Assumed
  - Fields: `request_id` string matching `^[A-Za-z0-9._-]{1,128}$` (required); `conversation_id` same pattern (optional); `messages` 1–64 items of `{role: "user"|"assistant", content: string ≤ 65536 UTF-8 bytes}` (required); `metadata` `{tenant: string ≤ 128, trace: bool}` (optional); `workload` `{mode, duration_ms 0–1000, payload_kb 0–1024, cyclic: bool = false}` (required, numbers default 0); unknown fields rejected
  - Response: `{"request_id", "status": "completed", "message": {"role": "assistant", "content": "Processed message"}, "usage": {"input_units", "output_units"}}`
  - Usage: `input_units` = Σ over messages of 1 + ceil(utf8_bytes(content)/4); `output_units` = ceil(utf8_bytes(reply)/4)
  - Spec example request with `mode: "minimal"` → 200, `input_units` 8, `output_units` 5 (the spec's 3 does not follow from any formula; 5 does)
  - `duration_ms` 1001 → 400; `mode: "stream"` → 400; missing `request_id` → 400; 64 messages → 200, 65 → 400
- R2: workload modes `minimal`, `cpu`, `io`, `alloc` each do one kind of work so its cost can be isolated — Assumed
  - `minimal`: no work stage
  - `cpu`: FNV-1a-64 over a fixed 4 KiB buffer (byte i = i mod 256), `duration_ms × CPU_ITERS_PER_MS` iterations; 50 ms → 40–60 ms of `time.process_time()`
  - `io`: `asyncio.sleep(duration_ms / 1000)`; 50 ms → ≥ 50 ms wall, < 5 ms CPU
  - `alloc`: `payload_kb × 4` objects of about 256 bytes each, linked in a chain and dropped at the end of the request; `cyclic: true` links the last object back to the first so only the cycle collector can free it
- R3: `GET /metrics` exposes request latency, process CPU and RSS, and GC activity, with no per-request ids as labels — Assumed
  - `http_request_duration_seconds{method,route,status}` histogram, buckets `[0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10]`; `route` is the path template, unknown paths → `unmatched`
  - `process_cpu_seconds_total`, `process_resident_memory_bytes` (both Linux only; prometheus_client emits neither on macOS), `python_gc_collections_total`, `python_gc_objects_collected_total` (prometheus_client defaults)
  - `python_gc_pause_seconds{generation}` histogram and `python_allocated_blocks` gauge (added)
  - `LAB_GC_TRACE=<path>` appends one CSV row per collection: `ts,generation,duration_s,collected,blocks_before,blocks_after`
- R4: one command records the baseline: 100, 500 and 1000 RPS, 3 runs each, `minimal` mode, 1 CPU and 1 GiB container, into `experiments/00-baseline/README.md` on the spec §12 template — Assumed
  - Each run: k6 constant-arrival-rate, 30 s warm-up then 60 s measured; README gives achieved RPS, dropped iterations, errors, P50/P95/P99/P99.9, CPU seconds per request, RSS at steady state and after 30 s idle
  - Template fields this plan does not measure say `not measured`; environment block names image digest, Python version, `CPU_ITERS_PER_MS`, host, and says the numbers are relative (Mac, Docker, k6 on the same host)
  - 1000 RPS saturating one core → achieved rate and dropped iterations recorded; the CPU limit is not raised
- R5: one command shows the collector reclaiming memory: an acyclic and a cyclic `alloc` run, plotted as live heap (blocks) against RSS with a marker per collection, into `experiments/03-allocation-gc/heap.png` — Assumed
  - Cyclic run: collections with `collected` > 0 show `blocks_after` < `blocks_before`; RSS stays near flat (pymalloc keeps freed arenas)
  - Acyclic run: refcounting frees each chain inline; framework cycles still give a small `collected`, which the README reports as a ratio, not a pass/fail threshold
  - README states per run: collections per second, mean objects collected per collection, pause P99, RSS steady vs after 30 s idle

## Graph

M1/T1 → M1/T2 → M2/T1 → M3/T1

## M1: The API answers per contract and exposes its metrics

**Demo:** `make run-python`, then `curl -s localhost:8001/v1/messages -d @<spec example with mode minimal>` returns the example response with `input_units` 8 and `output_units` 5, and `curl -s localhost:8001/metrics | grep -c http_request_duration_seconds_bucket` is above 0.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | uv project with FastAPI + Uvicorn: `/health`, `POST /v1/messages` with validation, the 400 error body, usage, and the four workload modes; `make run-python`, `make test-python`, `make calibrate-python` | R1, R2 | `services/python/pyproject.toml` (new), `services/python/app/` (new), `services/python/tests/test_api.py` (new), `Makefile` (new) | None | `uv run --project services/python pytest services/python/tests/test_api.py` → passes: example request 200 with 8/5 usage; `duration_ms` 1001, `mode: "stream"`, missing `request_id`, unknown field, 65 messages each 400 with the error body; `cpu` 50 ms takes 40–60 ms process time; `io` 50 ms ≥ 50 ms wall and < 5 ms CPU; `alloc` called directly with `cyclic: true` then `gc.collect()` → > 0, with `cyclic: false` → 0. `make calibrate-python` prints an iterations-per-ms figure | Done |
| T2 | `/metrics` with the latency histogram, `python_gc_pause_seconds`, `python_allocated_blocks`, and the `LAB_GC_TRACE` CSV | R3 | `services/python/app/`, `services/python/tests/test_metrics.py` (new) | T1 | `uv run --project services/python pytest services/python/tests/test_metrics.py` → passes: histogram has the 14 buckets and labels `method,route,status`; `/nope` counted under `route="unmatched"`; no `request_id` in any label; 200 `cyclic: true` alloc requests raise `python_gc_pause_seconds_count` and `python_gc_objects_collected_total`; with `LAB_GC_TRACE` set the CSV has rows with `blocks_after` < `blocks_before` | Done |

### M1/T1 notes

- **Constraints:** Python `>=3.13,<3.14` via uv; dependencies FastAPI, `uvicorn[standard]`, `prometheus_client`; pytest and httpx for tests only.
- **Approach:** override FastAPI's 422 validation response so every validation failure is the R1 400 body.
- **Approach:** Pydantic v2 with `extra="forbid"`; integers accept integral floats (`5.0`) and reject strings (`"5"`).
- **Approach:** `CPU_ITERS_PER_MS` is read from the environment, with this Mac's measured value as the default, so tests pass on a fresh checkout.
- **Edge cases:** `duration_ms` 0 skips the stage; content is never logged or echoed, only `request_id`.

### M1/T2 notes

- **Approach:** a `gc.callbacks` start/stop pair times each collection with `perf_counter` and reads `sys.getallocatedblocks()` on both sides.
- **Constraints:** `sys.getallocatedblocks()` is assumed to count only pymalloc blocks (≤ 512 bytes); the ~256-byte chain objects stay under that. The trace-CSV test confirms the assumption.
- **Edge cases:** the trace is off by default because gen-0 collections can run tens of times per second under load.

## M2: Baseline recorded at 100, 500 and 1000 RPS on one core

**Demo:** `make bench-baseline` finishes and `experiments/00-baseline/README.md` shows the filled template for all three rates with three runs each.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | Dockerfile and compose service (1 CPU, 1 GiB, 1 worker, `runs/` bind mount), k6 arrival-rate script, a 1 s `/metrics` sampler writing CPU and RSS to CSV, `make bench-baseline`, and the README | R4 | `services/python/Dockerfile` (new), `docker-compose.yml` (new), `load/k6/messages.js` (new), `profiling/scripts/sample.py` (new), `Makefile`, `experiments/00-baseline/README.md` (new), `experiments/00-baseline/runs/` (new) | M1/T2 | `docker compose up -d python` then `docker inspect` shows NanoCpus 1000000000 and Memory 1073741824; `k6 run -e RPS=100 -e DURATION=10s load/k6/messages.js` → 0 failed requests and a summary JSON; `make bench-baseline` → 9 k6 summaries and 9 sampler CSVs under `runs/`; README has P99 for all three rates, CPU seconds per request, RSS steady and idle, the environment block, and the word `relative` | Done |

### M2/T1 notes

- **Approach:** the sampler scrapes `process_cpu_seconds_total` and `process_resident_memory_bytes` from `/metrics` every second, because the service already reports them inside its Linux container; no cgroup or `docker exec` sampling.
- **Constraints:** k6 runs on the host and shares cores with the Docker VM; the README says so.

## M3: The collector is seen reclaiming live heap against RSS

**Demo:** `make exp-alloc-gc` finishes and `experiments/03-allocation-gc/heap.png` shows the cyclic run's live heap dropping at collection markers while RSS stays near flat, next to the acyclic run.

| Task | Do | Req | Files | Depends | Verify | Status |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | `make exp-alloc-gc`: acyclic and cyclic `alloc` runs (200 RPS, `payload_kb` 64, 60 s, then 30 s idle) with `LAB_GC_TRACE` and the sampler on; plot script; README | R5 | `Makefile`, `profiling/scripts/plot-gc.py` (new), `experiments/03-allocation-gc/README.md` (new), `experiments/03-allocation-gc/heap.png` (new), `experiments/03-allocation-gc/runs/` (new) | M2/T1 | `make exp-alloc-gc` → two run dirs each with a k6 summary, sampler CSV and `gc-trace.csv`; the cyclic trace has rows with `collected` > 0 and `blocks_after` < `blocks_before`; `uv run profiling/scripts/plot-gc.py experiments/03-allocation-gc/runs` writes `heap.png`; README states collections per second, mean objects collected, pause P99, RSS steady and idle, and the acyclic/cyclic collected ratio | Draft |

### M3/T1 notes

- **Approach:** reuse `load/k6/messages.js` with mode and payload env knobs; matplotlib via PEP 723 inline metadata in the plot script, so no project gains a dependency.
- **Edge cases:** if RSS does drop, report it; the chart shows whatever was recorded.

## Done when

- [ ] M1 and M2 demos pass and are accepted; M3 is user-owned (D9).
- [x] R1 `POST /v1/messages` returns the spec response and the 400 error body for every invalid case listed.
- [x] R2 the four modes do their stated work; `cpu` 50 ms costs 40–60 ms CPU, `io` 50 ms costs under 5 ms CPU.
- [x] R3 `/metrics` exposes latency, CPU, RSS and GC series; `LAB_GC_TRACE` writes per-collection rows.
- [ ] R4 (load-test tooling and results removed, D10, D11) `experiments/00-baseline/README.md` records 3 runs at each of 100, 500 and 1000 RPS, labelled relative.
- [ ] R5 (user-owned, D9) `experiments/03-allocation-gc/heap.png` shows live heap reclaimed against RSS, with the README's numbers.

## Decisions

- D1: Python 3.13 + FastAPI + `uvicorn[standard]` + Pydantic v2 + stdlib `json`, because the spec names FastAPI and asks for one documented JSON choice.
- D2: `CPU_ITERS_PER_MS` is a checked-in default per host, not startup self-calibration, so each commit does the same work.
- D3: the baseline runs on this Mac in Docker at 1 CPU and 1 worker, labelled relative, because no Linux VM exists yet.
- D4: GC reclamation is shown at heap level per collection (`gc.callbacks` + `sys.getallocatedblocks()`) with RSS alongside, because pymalloc rarely returns freed arenas and RSS alone would hide it.
- D5: the strict "acyclic → 0 collected" check calls the alloc function directly; HTTP runs only report the ratio, because FastAPI and asyncio create their own cycles per request.
- D6: experiment folders follow the spec §6 names (`00-baseline`, `03-allocation-gc`).
- D8: the spec §3.1 example's `stream_chunks` and `chunk_interval_ms` stay rejected as unknown fields; the M1 Demo and the k6 body use the example without them (user, 2026-11-28, resolving Proposed R6).
- D9: M3 (the GC experiment, plot script and chart) is removed from this plan's PR; the user runs the measurement and adds it themselves, using the app's GC instrumentation from M1/T2 (user, 2026-11-28).
- D10: `experiments/` (baseline README and raw runs) is removed; results will be viewed in Grafana instead, which needs its own task (user, 2026-11-28).
- D11: the repository keeps only the app (`services/python`, its tests and Dockerfile, and the run/test/calibrate Makefile targets); the k6 script, sampler, compose file and `bench-baseline` target are removed and will come back with the Grafana work (user, 2026-11-28).
- D7: the harness, full contract, streaming, `mixed`, retained registry, Grafana, instrumentation-off run, `/debug/gc` and body-size limit move to the plan written before Rust, because none of them is needed to measure Python alone (user, 2026-11-28).

## Open questions

- Proposed R7: the README's numbers are reproducible from the repo: a summary script under `profiling/scripts/` turns `runs/*.json` + `*.csv` into the per-run and median tables; today they came from a script in the session scratchpad (found during M2/T1).
- Later: the Linux VM for primary numbers (provider, size, who provisions it).

## Progress

- 2026-11-28 M1/T1 Done — `uv run --project services/python pytest services/python/tests/test_api.py` → 22 passed; `make calibrate-python` → CPU_ITERS_PER_MS=5.518 (default 5.37 from 3 subagent runs, within 3%) (c19f9e4)
- 2026-11-28 M1/T2 Done — `uv run --project services/python pytest services/python/tests/test_metrics.py` → 6 passed (test_api.py still 22 passed); sample trace `gc.collect()` collected 256, blocks 197083 → 196432, so `sys.getallocatedblocks()` shows reclamation; process_* series skipped on macOS (65f80a1)
- 2026-11-28 M1 Demo passed — `make run-python`; spec example (mode minimal, streaming fields removed per Proposed R6) → 200 with `input_units` 8, `output_units` 5; `/metrics | grep -c http_request_duration_seconds_bucket` → 30; accepted by user 2026-11-28
- 2026-11-28 M2/T1 Done — subagent ran full `make bench-baseline` → exit 0, 9 json + 9 csv; I re-checked: `docker inspect` → NanoCpus=1000000000 Memory=1073741824, `process_*` present in container, k6 smoke (RPS=100, 10 s) → 0 fails of 1001, P99 6.79 ms, README P99 medians match run JSON (8.55 / 8.08 / 21.6 ms); full bench not re-run by coordinator (would overwrite recorded runs) (8895c4a)
- 2026-11-28 M2 Demo — evidence is the subagent's full run above plus the checks; accepted by user 2026-11-28 ("Lets start M3")
- 2026-11-28 M3/T1 Done — subagent ran `make exp-alloc-gc` → exit 0, both run dirs with k6.json, sampler.csv, gc-trace.csv; I re-checked: cyclic trace 1953 rows with collected > 0, all 1953 have blocks_after < blocks_before; `uv run profiling/scripts/plot-gc.py experiments/03-allocation-gc/runs` → wrote heap.png, ratio 0.1380; baseline runs untouched; no containers left (ee3557f)
- 2026-11-28 M3 Demo passed — heap.png: cyclic live heap sawtooths with drops at collection markers while RSS stays within ~1 MiB under load; acyclic shown alongside; awaiting user acceptance
- 2026-11-28 Full suite `uv run --project services/python pytest services/python/tests` → 1 failed: the bucket test in `test_metrics.py` also matched the status-400 series created by `test_api.py`; fixed by filtering to `status="200"` → 28 passed (test-only change, app unchanged)
- 2026-11-28 M3/T1 reverted at user request (D9) — `make exp-alloc-gc`, `plot-gc.py` and `experiments/03-allocation-gc/` removed; full suite → 28 passed (68fed9c)
- 2026-11-28 `experiments/` removed at user request (D10); `make bench-baseline`, `load/k6/messages.js` and `profiling/scripts/sample.py` kept (df0cbcf)
- 2026-11-28 Non-app tooling removed at user request (D11): `load/`, `profiling/`, `docker-compose.yml`, `bench-baseline`; `make test-python` → 28 passed; `docker build services/python` succeeds (10f0e6d)
