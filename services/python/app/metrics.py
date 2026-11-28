import gc
import os
import sys
import time

from prometheus_client import Gauge, Histogram

REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route", "status"],
    buckets=[0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10],
)
GC_PAUSE = Histogram(
    "python_gc_pause_seconds",
    "Wall time of each GC collection",
    ["generation"],
    buckets=[1e-5, 2.5e-5, 5e-5, 1e-4, 2.5e-4, 5e-4, 1e-3, 2.5e-3, 5e-3, 0.01, 0.025, 0.05, 0.1, 1],
)
Gauge("python_allocated_blocks", "sys.getallocatedblocks()").set_function(sys.getallocatedblocks)

_start = 0.0
_blocks_before = 0


def _on_gc(phase, info):
    global _start, _blocks_before
    if phase == "start":
        _blocks_before = sys.getallocatedblocks()
        _start = time.perf_counter()
        return
    duration = time.perf_counter() - _start
    blocks_after = sys.getallocatedblocks()
    gen = info["generation"]
    GC_PAUSE.labels(str(gen)).observe(duration)
    path = os.environ.get("LAB_GC_TRACE")  # read per collection so it can be toggled without restart
    if path:
        with open(path, "a") as f:
            if f.tell() == 0:
                f.write("ts,generation,duration_s,collected,blocks_before,blocks_after\n")
            f.write(f"{time.time()},{gen},{duration},{info['collected']},{_blocks_before},{blocks_after}\n")


gc.callbacks.append(_on_gc)
