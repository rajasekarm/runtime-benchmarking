# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib"]
# ///
"""Plot live heap (gc-trace blocks) against RSS per run, and print the README numbers.

Usage: uv run profiling/scripts/plot-gc.py <runs dir with acyclic/ and cyclic/>
Writes heap.png next to the runs dir. Time axis: seconds from k6 start (setup_data.start_ms).
"""
import csv
import json
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

RUNS = Path(sys.argv[1])
NAMES = ("acyclic", "cyclic")


def rows(path):
    with open(path) as f:
        return [{k: float(v) for k, v in r.items() if v} for r in csv.DictReader(f)]


def load(name):
    d = RUNS / name
    k6 = json.loads((d / "k6.json").read_text())
    t0 = k6["setup_data"]["start_ms"] / 1000
    load_s = k6["state"]["testRunDurationMs"] / 1000
    return t0, load_s, rows(d / "gc-trace.csv"), rows(d / "sampler.csv"), k6


def stats(name, t0, load_s, trace, samples, k6):
    win = [r for r in trace if t0 <= r["ts"] <= t0 + load_s]
    in_load = [s for s in samples if s["ts"] <= t0 + load_s]
    hits = [r for r in win if r["collected"] > 0]
    m = k6["metrics"]
    dur = m["http_req_duration{scenario:measured}"]["values"]
    reqs = m["http_reqs{scenario:measured}"]["values"]["count"]
    print(f"== {name}  (load window {load_s:.1f} s from k6 start)")
    print(f"  k6 measured: reqs {reqs:.0f}, failed {m['http_req_failed{scenario:measured}']['values']['passes']:.0f}, "
          f"dropped {m['dropped_iterations{scenario:measured}']['values']['count']:.0f}, "
          + " / ".join(f"{p} {dur[p]:.2f}" for p in ("p(50)", "p(95)", "p(99)", "p(99.9)")) + " ms")
    for g in (0, 1, 2):
        n = sum(1 for r in win if r["generation"] == g)
        print(f"  gen{g}: {n} collections, {n / load_s:.2f}/s")
    print(f"  collections/s all gens: {len(win) / load_s:.2f}")
    print(f"  mean collected per collection: {statistics.mean(r['collected'] for r in win):.1f}")
    print(f"  total collected: {sum(r['collected'] for r in win):.0f}")
    print(f"  collections with collected>0: {len(hits)}, of which blocks_after<blocks_before: "
          f"{sum(r['blocks_after'] < r['blocks_before'] for r in hits)}")
    if hits:
        print(f"  mean blocks freed per collected>0 collection: "
              f"{statistics.mean(r['blocks_before'] - r['blocks_after'] for r in hits):.0f}")
    pauses = sorted(r["duration_s"] for r in win)
    print(f"  pause P50 {statistics.median(pauses) * 1e3:.3f} ms, P99 {statistics.quantiles(pauses, n=100)[98] * 1e3:.3f} ms, "
          f"max {pauses[-1] * 1e3:.3f} ms")
    cpu = in_load[-1]["cpu_seconds"] - in_load[0]["cpu_seconds"]
    print(f"  CPU {cpu / (in_load[-1]['ts'] - in_load[0]['ts']):.2f} cores over load window")
    print(f"  RSS steady {in_load[-1]['rss_bytes'] / 2**20:.2f} MiB, idle {samples[-1]['rss_bytes'] / 2**20:.2f} MiB "
          f"({samples[-1]['ts'] - t0 - load_s:.1f} s after k6 end)")
    return sum(r["collected"] for r in win)


fig, axes = plt.subplots(len(NAMES), 1, figsize=(12, 7), sharex=True)
totals = {}
for ax, name in zip(axes, NAMES):
    t0, load_s, trace, samples, k6 = load(name)
    totals[name] = stats(name, t0, load_s, trace, samples, k6)
    # Sawtooth: blocks rise between collections, drop from blocks_before to blocks_after at each one.
    xs, ys = [], []
    for r in trace:
        xs += [r["ts"] - t0] * 2
        ys += [r["blocks_before"] / 1e3, r["blocks_after"] / 1e3]
    ax.plot(xs, ys, lw=0.5, color="tab:blue", label="live heap, gc-trace (k blocks)")
    ax.plot([s["ts"] - t0 for s in samples], [s["allocated_blocks"] / 1e3 for s in samples],
            lw=1, color="tab:blue", alpha=0.35, ls="--", label="live heap, 1 s sampler (k blocks)")
    hits = [r for r in trace if r["collected"] > 0]
    ax.scatter([r["ts"] - t0 for r in hits], [r["blocks_after"] / 1e3 for r in hits],
               s=4, color="tab:red", alpha=0.4, lw=0, label="collection with collected > 0")
    ax.axvspan(0, load_s, color="grey", alpha=0.08)
    ax.set_ylabel("k blocks")
    ax.set_title(f"{name}: {len(hits)} collections with collected > 0 (whole trace); axes not zero-based")
    rss = ax.twinx()
    rss.plot([s["ts"] - t0 for s in samples], [s["rss_bytes"] / 2**20 for s in samples], color="tab:orange", lw=1.5,
             label="RSS (MiB)")
    rss.set_ylabel("RSS MiB")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = rss.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="lower right", fontsize=7)
axes[-1].set_xlabel("seconds from k6 start (grey = k6 load: warm-up + measured; after it, idle)")
fig.tight_layout()
out = RUNS.parent / "heap.png"
fig.savefig(out, dpi=120)
print(f"acyclic/cyclic total collected ratio: {totals['acyclic'] / totals['cyclic']:.4f}")
print(f"wrote {out}")
