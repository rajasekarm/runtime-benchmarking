"""Scrape /metrics every second; write CSV ts,cpu_seconds,rss_bytes,allocated_blocks to stdout.

Usage: sample.py [URL] [DURATION_S]   (runs until killed when DURATION_S is omitted)
"""
import sys
import time
import urllib.request

URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8001/metrics"
DURATION = float(sys.argv[2]) if len(sys.argv) > 2 else float("inf")
NAMES = ("process_cpu_seconds_total", "process_resident_memory_bytes", "python_allocated_blocks")


def scrape():
    values = {}
    for line in urllib.request.urlopen(URL, timeout=2).read().decode().splitlines():
        name, _, value = line.partition(" ")
        if name in NAMES:
            values[name] = value
    return [values.get(n, "") for n in NAMES]


print("ts,cpu_seconds,rss_bytes,allocated_blocks", flush=True)
end = time.time() + DURATION
next_tick = time.time()
while time.time() < end:
    try:
        print(",".join([f"{time.time():.3f}", *scrape()]), flush=True)
    except OSError as e:  # one missed scrape must not end the run
        print(f"scrape failed: {e}", file=sys.stderr)
    next_tick += 1
    time.sleep(max(0, next_tick - time.time()))
