# Experiment 03: allocation and the cycle collector, `alloc` mode, 1 CPU / 1 GiB

All numbers here are **relative**. They come from one Mac, with the service in the OrbStack Docker VM and k6 running on the same host. They compare the two runs on this setup and are not absolute figures.

Recorded 2026-11-28 with `make exp-alloc-gc`. Chart and numbers: `uv run profiling/scripts/plot-gc.py experiments/03-allocation-gc/runs` (it prints every number in this README and writes `heap.png`).

Raw files are in `runs/acyclic/` and `runs/cyclic/`:
- `k6.json`: k6 summary
- `sampler.csv`: `/metrics` scraped every 1 s
- `gc-trace.csv`: one row per collection from `LAB_GC_TRACE`

![live heap against RSS, acyclic and cyclic](heap.png)

How to read the chart:
- The blue sawtooth is live heap (`sys.getallocatedblocks()`). At each collection it steps from `blocks_before` down to `blocks_after`. Red dots mark collections with `collected` > 0.
- The orange line is RSS, on the right axis.
- The grey band is k6 load (5 s warm-up + 60 s measured). After it comes 30 s of idle time.
- Neither axis starts at zero, and each panel scales on its own. The RSS axes span only about 3 MiB (acyclic) and 5 MiB (cyclic).
- During idle, the blue trace line is a straight segment between the last collection under load and the next one. The dashed 1 s sampler line shows the real idle heap.

## Environment

| Item | Value |
| --- | --- |
| Host | Apple M4 Pro, macOS 15.6.1, 14 cores; OrbStack Docker context (same as experiment 00) |
| Limits | `cpus: 1`, `mem_limit: 1g` (`docker-compose.yml`) |
| Image | `runtime-lab-python`, id `sha256:55833fc228aa19e5ec7a666253be099770e1736fed5dbd8e3e8697d18ef6e82c` (rebuilt by the target; app code unchanged since experiment 00) |
| Python | 3.13.9, `gc.get_threshold()` = (2000, 10, 10) |
| Server | uvicorn, 1 worker; versions as in experiment 00 |
| Load generator | k6 v2.0.0 on the macOS host, sharing host cores with the VM |

## Method

- Two runs, `acyclic` (`cyclic: false`) then `cyclic` (`cyclic: true`). Each runs in a fresh container with `LAB_GC_TRACE=/runs/gc-trace.csv`, and a stale trace is removed first.
- `load/k6/messages.js` with `MODE=alloc`, `PAYLOAD_KB=64`, 200 RPS constant arrival rate, a **5 s** warm-up, then 60 s measured, then 30 s idle.
  - The warm-up is short on purpose, so the trace covers it too.
  - GC numbers below use the whole 65 s load window (warm-up + measured), measured from k6 `setup_data.start_ms`.
  - Latency uses the measured scenario only.
- Each request builds `64 × 4 = 256` `Node` objects (`__slots__` + a fresh `bytes(200)`) in a chain, then drops it. In the cyclic run, the last node points back to the first.
- Definitions:
  - **collections/s** = trace rows in the load window / 65 s.
  - **mean collected** = mean of `collected` over those rows.
  - **pause P99** = 99th percentile of `duration_s` (`statistics.quantiles`, n=100).
  - **RSS steady** = last sampler row before k6 ended.
  - **RSS idle** = last sampler row, about 30 s later.
- Overrides: `GC_RPS`, `GC_PAYLOAD_KB`, `GC_WARMUP`, `GC_DURATION`, `GC_IDLE`.

## Results

| | acyclic | cyclic |
| --- | ---: | ---: |
| Measured requests / failed / dropped | 12001 / 0 / 0 | 12000 / 0 / 0 |
| P50 / P95 / P99 / P99.9 ms | 1.88 / 4.90 / 10.00 / 24.45 | 2.07 / 7.15 / 27.19 / 315.58 |
| Collections (gen0 / gen1 / gen2) | 287 / 26 / 2 | 1782 / 161 / 15 |
| Collections/s, all gens (gen0 / gen1 / gen2) | 4.85 (4.42 / 0.40 / 0.03) | 30.12 (27.41 / 2.48 / 0.23) |
| Mean objects collected per collection | 1676.0 | 1954.2 |
| Total collected in load window | 527,937 | 3,826,378 |
| Collections with `collected` > 0 that lowered `blocks` | 315 of 315 | 1952 of 1952 |
| Mean blocks freed per such collection | 1719 | 3681 |
| Pause P50 / P99 / max ms | 1.261 / 8.870 / 41.014 | 0.820 / 6.657 / 119.056 |
| CPU (cores, load window) | 0.34 | 0.41 |
| RSS steady → idle MiB | 57.05 → 51.39 | 59.07 → 57.91 |

**Acyclic / cyclic collected ratio: 0.138** (527,937 / 3,826,378). This ratio is reported, not tested against a threshold (D5).

## Why: refcounting, the cycle collector, and pymalloc

- **Acyclic.**
  - When the request handler returns, the head node's refcount hits 0. Each node then frees the next inline, so the 256-node chain never reaches the collector.
  - Collections still run, at 4.4/s gen0. They collect about 1,676 objects each. These are cycles that FastAPI, Starlette and asyncio create per request.
  - That works out to roughly 1676 / (200 / 4.42) ≈ **37 objects per request** that only the collector can free. This is an estimate; which objects they are was not profiled.
- **Cyclic.**
  - The chain keeps itself alive, so 256 more GC-tracked nodes per request survive refcounting.
  - Gen0's threshold is 2000 net tracked allocations, so it fires about 6× as often: 27.4/s, or about every 7.3 requests.
  - Each collection reclaims about 1,954 objects, close to 7.3 × (256 + ~37) ≈ 2,140.
  - Every collection that found garbage lowered live heap, by about 3,700 blocks on average. That is the sawtooth in the lower panel.
- **RSS.**
  - In the cyclic run, live heap swings by thousands of blocks per collection while RSS stays within about 1 MiB under load. pymalloc reuses the freed blocks and keeps its arenas.
  - After 30 s idle, cyclic RSS fell only 1.16 MiB.
  - Acyclic RSS fell 5.66 MiB, in one step about 8 s into idle. The cause (an arena release, or the allocator returning memory) was not measured.
  - So RSS is a poor view of GC activity here, which is why the chart plots live blocks (D4).

## Template (spec §12)

**Experiment:** 03 allocation and GC. `alloc` mode, `payload_kb` 64, acyclic and cyclic chains, at 200 RPS.

**Hypothesis** (written before the runs): in the cyclic run, collections with `collected` > 0 lower live heap, while RSS stays near flat because pymalloc keeps freed arenas. In the acyclic run, refcounting frees each chain, so the collector collects only a small number of framework objects.

**Machine and resource limits:** Apple M4 Pro host, OrbStack Docker VM, container at 1 CPU and 1 GiB, 1 uvicorn worker.

**Runtime/framework versions:** Python 3.13.9, GC thresholds (2000, 10, 10). Framework versions as in experiment 00. k6 v2.0.0.

**Workload and offered RPS:** `alloc`, `payload_kb` 64 (256 nodes/request), `cyclic` false and true, 200 RPS constant arrival rate.

**Duration and repetitions:** 5 s warm-up, 60 s measured, 30 s idle. **1 run each** in a fresh container, so there is no run-to-run spread.

**Observed throughput:** 200 RPS achieved in both runs (12001 and 12000 measured requests), 0 dropped.

**P50 / P95 / P99 / P99.9:**
- acyclic: 1.88 / 4.90 / 10.00 / 24.45 ms
- cyclic: 2.07 / 7.15 / 27.19 / 315.58 ms

The cyclic tail is higher. Its longest collector pause was 119 ms, which does not account for the whole 315 ms P99.9. With one run and k6 on the same host, the tail cannot be attributed further.

**CPU:** 0.34 cores (acyclic) and 0.41 cores (cyclic) over the load window.

**RSS and heap:**
- RSS steady → idle: 57.05 → 51.39 MiB (acyclic) and 59.07 → 57.91 MiB (cyclic).
- Live heap sits at about 260–270 k blocks under load in both runs. In the cyclic run it carries a sawtooth of about 3.7 k blocks per collection.

**Allocation rate:** not measured directly; this estimate comes from the code.
- Per request: 256 × (a ~48 B `Node` + a 233 B `bytes(200)`) ≈ 70 KiB, in 512 pymalloc blocks.
- At 200 RPS: ≈ 14 MiB/s and ≈ 100 k blocks/s, plus framework allocations.

**GC observations:** see Results.
- The cyclic run has 6.2× the collections/s and 7.2× the objects collected.
- Every collection with `collected` > 0 lowered `blocks`, in both runs.
- Acyclic/cyclic collected ratio: 0.138.
- Pause P99: 8.87 ms (acyclic) and 6.66 ms (cyclic).
- The acyclic run has fewer but larger young generations per collection, which may explain why its P50 pause is higher. This was not tested.

**Errors and timeouts:** 0 failed requests in both runs.

**Profile findings:** not measured.

**Conclusion:** the hypothesis holds on this setup.
- Cyclic garbage is freed only by the cycle collector. It shows up as a live-heap sawtooth while RSS stays within about 1 MiB.
- Acyclic chains are freed by refcounting. The collector still reclaims about 37 framework objects per request, about 14% of the cyclic run's total.

**Next controlled change:** repeat each run 3 times to get a spread on pause P99 and the tail. Then vary one knob at a time: `payload_kb`, or the gen0 threshold via `gc.set_threshold`. The second needs an app change and is outside this plan.
