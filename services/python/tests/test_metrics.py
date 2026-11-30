import csv
import gc
import re
import sys

from starlette.testclient import TestClient

from app.main import alloc_work, app

client = TestClient(app)

BODY = {
    "request_id": "req-metrics-0001",
    "conversation_id": "req-conv-0001",
    "messages": [{"role": "user", "content": "hi"}],
    "metadata": {"tenant": "req-tenant-0001"},
    "workload": {"mode": "alloc", "payload_kb": 64, "cyclic": True},
}


def scrape() -> str:
    r = client.get("/metrics")
    assert r.status_code == 200
    return r.text


def total(text: str, name: str) -> float:
    return sum(float(v) for v in re.findall(rf"^{name}(?:{{[^}}]*}})? (\S+)$", text, re.M))


def test_latency_histogram_buckets_and_labels():
    client.post("/v1/messages", json=BODY)
    text = scrape()
    lines = [l for l in text.splitlines() if l.startswith('http_request_duration_seconds_bucket{') and 'route="/v1/messages"' in l and 'status="200"' in l]
    les = [re.search(r'le="([^"]+)"', l).group(1) for l in lines]
    assert [float(x) for x in les if x != "+Inf"] == [0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10]
    labels = re.findall(r"(\w+)=", lines[0].split("{", 1)[1])
    assert sorted(labels) == ["le", "method", "route", "status"]


def test_unmatched_route():
    assert client.get("/nope").status_code == 404
    assert re.search(r'http_request_duration_seconds_count\{method="GET",route="unmatched",status="404"\} [1-9]', scrape())


def test_health_and_metrics_routes_counted():
    client.get("/health")
    scrape()
    text = scrape()
    assert 'route="/health"' in text and 'route="/metrics"' in text


def test_no_request_ids_in_labels():
    client.post("/v1/messages", json=BODY)
    for line in scrape().splitlines():
        if not line.startswith("#"):
            assert "req-" not in line, line


def test_defaults_and_allocated_blocks_present():
    text = scrape()
    for name in ("python_gc_collections_total", "python_gc_objects_collected_total"):
        assert name in text
    if sys.platform == "linux":  # ProcessCollector reads /proc; emits nothing on macOS
        assert "process_cpu_seconds_total" in text and "process_resident_memory_bytes" in text
    assert total(text, "python_allocated_blocks") > 0


def test_gc_trace_csv_and_counters_rise(tmp_path, monkeypatch):
    path = tmp_path / "gc.csv"
    monkeypatch.setenv("LAB_GC_TRACE", str(path))
    before = scrape()
    for _ in range(200):
        assert client.post("/v1/messages", json=BODY).status_code == 200
    alloc_work(64, True)
    gc.collect()
    after = scrape()
    assert total(after, "python_gc_pause_seconds_count") > total(before, "python_gc_pause_seconds_count")
    assert total(after, "python_gc_objects_collected_total") > total(before, "python_gc_objects_collected_total")

    with open(path) as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["ts", "generation", "duration_s", "collected", "blocks_before", "blocks_after"]
    assert any(int(r[5]) < int(r[4]) for r in rows[1:])
