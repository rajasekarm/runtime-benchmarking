# Experiment 00: Python baseline, `minimal` mode, 1 CPU / 1 GiB

All numbers here are **relative**. They come from one Mac, with the service in a Docker VM and k6 running on the same host, so they compare runs on this setup and are not absolute capacity figures.

Recorded 2026-11-28 with `make bench-baseline`. Raw files are in `runs/`: `<rate>-<rep>.json` (k6 summary) and `<rate>-<rep>.csv` (1 s `/metrics` samples).

## Environment

| Item | Value |
| --- | --- |
| Host | Apple M4 Pro, macOS 15.6.1, 14 cores |
| Container runtime | Docker 29.8.2 server via the **OrbStack** context (`docker info`: OrbStack 7.2.12 kernel, 14 vCPU, 11.7 GiB VM). The active context is OrbStack, not Docker Desktop. |
| Limits | `cpus: 1`, `mem_limit: 1g` (`docker inspect`: NanoCpus 1000000000, Memory 1073741824) |
| Image | `runtime-lab-python`, id `sha256:13a1794816d07e2fff118c7990cedd0c6c02be522167807223629d0f4adc09e1`, base `ghcr.io/astral-sh/uv:0.9.9-python3.13-bookworm-slim` |
| Python | 3.13.9 (from `python -VV` inside the container) |
| Server | uvicorn 0.55.0 with 1 worker (uvloop 0.23.0, httptools 0.9.0), FastAPI 0.165.0, Starlette 1.10.0, Pydantic 2.14.4, prometheus-client 0.26.0 |
| `CPU_ITERS_PER_MS` | 5.37. It has no effect in `minimal` mode. |
| Load generator | k6 v2.0.0 on the macOS host. It **shares host cores with the Docker VM**. |
| Other load | 11 unrelated idle containers in the same VM, about 5% of one core in total (`docker stats` before the run) |

## Method

- Each run starts a fresh container (`docker compose up -d --force-recreate python`) and waits for `/health`.
- `profiling/scripts/sample.py` scrapes `/metrics` every second (`process_cpu_seconds_total`, `process_resident_memory_bytes`, `python_allocated_blocks`). These are the uvicorn process's own Linux counters. CPU has a 10 ms tick resolution.
- `load/k6/messages.js` drives the load with `constant-arrival-rate`: a 30 s `warmup` scenario, then a 60 s `measured` scenario starting at 30 s.
  - Body: the spec §3.1 example with `mode: "minimal"`, without `stream_chunks` / `chunk_interval_ms` (D8).
  - VUs: preAllocated = max(50, RPS), max = 2 × that.
  - A response counts as successful only if it is a 200.
- After k6 exits, sampling continues for 30 s of idle time.

How each column is derived:

- **Achieved RPS** = `http_reqs{scenario:measured}.count` / 60 s.
- **Dropped** = `dropped_iterations{scenario:measured}.count`.
- **Errors** = `http_req_failed{scenario:measured}.passes`, the number of non-200 responses or transport errors.
- **Percentiles** = `http_req_duration{scenario:measured}` p(50), p(95), p(99), p(99.9), in ms.
- **CPU util** = Δ`cpu_seconds` / Δt between the first and last sampler rows inside the measured window. That window runs from k6 start + 30 s to + 90 s; k6 start is `setup_data.start_ms` in the summary.
- **CPU ms/req** = Δ`cpu_seconds` / (successful measured requests × Δt / 60).
- **RSS steady** = the last sample inside the measured window.
- **RSS idle** = the last sample, about 29.8 s after k6 exits.

Every run had 60 samples in its measured window.

## Results per run

| Rate | Rep | Achieved RPS | Dropped | Errors | P50 ms | P95 ms | P99 ms | P99.9 ms | CPU util (cores) | CPU ms/req | RSS steady MiB | RSS idle MiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1 | 100.02 | 0 | 0 | 2.29 | 4.56 | 8.55 | 18.57 | 0.20 | 1.98 | 49.07 | 49.07 |
| 100 | 2 | 100.00 | 0 | 0 | 2.05 | 4.08 | 7.21 | 26.50 | 0.18 | 1.76 | 55.05 | 52.24 |
| 100 | 3 | 100.00 | 0 | 0 | 2.29 | 4.83 | 8.86 | 21.91 | 0.20 | 2.01 | 56.18 | 48.65 |
| 500 | 1 | 500.00 | 0 | 0 | 1.04 | 4.05 | 12.30 | 255.82 | 0.47 | 0.94 | 62.81 | 62.81 |
| 500 | 2 | 500.00 | 0 | 0 | 1.12 | 3.62 | 7.87 | 20.65 | 0.50 | 1.00 | 63.87 | 57.71 |
| 500 | 3 | 500.00 | 0 | 0 | 1.05 | 3.67 | 8.08 | 21.51 | 0.47 | 0.95 | 60.58 | 55.66 |
| 1000 | 1 | 1000.02 | 0 | 0 | 0.64 | 3.03 | 21.60 | 172.19 | 0.54 | 0.54 | 76.52 | 70.38 |
| 1000 | 2 | 1000.02 | 0 | 0 | 0.61 | 4.30 | 120.62 | 516.24 | 0.52 | 0.52 | 81.35 | 81.35 |
| 1000 | 3 | 1000.02 | 0 | 0 | 0.67 | 2.28 | 6.52 | 26.15 | 0.56 | 0.56 | 76.77 | 68.70 |

## Per-rate medians (of the 3 runs)

| Rate | Achieved RPS | Dropped | Errors | P50 ms | P95 ms | P99 ms | P99.9 ms | CPU util | CPU ms/req | RSS steady MiB | RSS idle MiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 100.00 | 0 | 0 | 2.29 | 4.56 | 8.55 | 21.91 | 0.20 | 1.98 | 55.05 | 49.07 |
| 500 | 500.00 | 0 | 0 | 1.05 | 3.67 | 8.08 | 21.51 | 0.47 | 0.95 | 62.81 | 57.71 |
| 1000 | 1000.02 | 0 | 0 | 0.64 | 3.03 | 21.60 | 172.19 | 0.54 | 0.54 | 76.77 | 70.38 |

## Template (spec §12)

**Experiment:** 00 baseline. Python reference API, `POST /v1/messages` in `minimal` mode, at 100, 500 and 1000 RPS.

**Hypothesis** (written before the runs): latency stays flat while the single core has headroom; 1000 RPS saturates the one core, so achieved RPS falls below the offered rate, dropped iterations appear and tail latency rises sharply.

**Machine and resource limits:** Apple M4 Pro host, OrbStack Docker VM, container limited to 1 CPU and 1 GiB, 1 uvicorn worker. See Environment.

**Runtime/framework versions:** Python 3.13.9, uvicorn 0.55.0 (uvloop, httptools), FastAPI 0.165.0, Pydantic 2.14.4, prometheus-client 0.26.0, k6 v2.0.0.

**Workload and offered RPS:** `minimal` mode with the spec §3.1 example body, offered at 100, 500 and 1000 RPS using constant arrival rate.

**Duration and repetitions:** 30 s warm-up, 60 s measured, then 30 s idle. 3 runs per rate, each in a fresh container.

**Observed throughput:** achieved RPS equalled the offered rate in all 9 runs: 100.00, 500.00 and 1000.02 (medians), with 0 dropped iterations.

**P50 / P95 / P99 / P99.9:** medians in ms are 2.29 / 4.56 / 8.55 / 21.91 at 100 RPS, 1.05 / 3.67 / 8.08 / 21.51 at 500, and 0.64 / 3.03 / 21.60 / 172.19 at 1000.
- P50 fell as load rose.
- The tail is unstable between runs:
  - At 500 RPS, P99.9 ranged from 20.65 to 255.82 ms (rep 1 is the outlier).
  - At 1000 RPS, P99 ranged from 6.52 to 120.62 ms and P99.9 from 26.15 to 516.24 ms.
- With 3 runs, the tail is not stable enough to quote one figure.

**CPU:** median utilisation was 0.20, 0.47 and 0.54 cores at 100, 500 and 1000 RPS.
- CPU per request fell as load rose: 1.98, 0.95 and 0.54 ms (medians).
- Idle CPU after the runs was about 0.01 cores, so idle work does not explain the higher per-request cost at low load.
- The cause is not measured. Candidates are per-wakeup event-loop overhead amortised across more requests per loop iteration, and host scheduling or CPU frequency effects on the VM's vCPU.

**RSS and heap:**
- Median RSS at steady state was 55.05, 62.81 and 76.77 MiB; after 30 s idle it was 49.07, 57.71 and 70.38 MiB.
- RSS grows with load and drops only partly after idle (0 to about 8 MiB). In two runs (100-1 and 1000-2) it did not drop at all.
- Live heap, as `python_allocated_blocks`, is in the CSVs and not analysed here (see M3).

**Allocation rate:** not measured.

**GC observations:** not measured (`LAB_GC_TRACE` was off; GC is covered in experiment 03).

**Errors and timeouts:** 0 non-200 responses and 0 transport errors in all 9 runs (`http_req_failed{scenario:measured}`).

**Profile findings:** not measured (no profiler was run).

**Conclusion:** the hypothesis is not supported at these rates.
- On this setup one uvicorn worker on 1 CPU served 1000 RPS of `minimal` requests with no dropped iterations and no errors, using about 0.54 of a core.
- The single core was not saturated at 1000 RPS, so the CPU limit was never the bottleneck.
- Median P50 and P95 did not rise with load.
- The 1000 RPS P99 / P99.9 median is higher than at the lower rates (21.60 / 172.19 ms), but the spread across runs is wide.
- Because k6 shares host cores with the VM, part of this tail may come from the load generator and the host. It cannot be attributed to the service from this data.

**Next controlled change:** raise the offered rate past 1000 RPS with everything else fixed, to find the rate at which one core saturates and dropped iterations appear (spec experiment 1). Run more repetitions at 1000 RPS to tell whether the tail outliers come from the service or the host.
