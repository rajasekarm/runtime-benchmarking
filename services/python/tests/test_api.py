import copy
import gc
import time

import pytest
from starlette.testclient import TestClient

from app.main import alloc_work, app

client = TestClient(app)

# Spec §3.1 example with mode "minimal"; stream_chunks/chunk_interval_ms dropped (not in R1, unknown fields rejected).
EXAMPLE = {
    "request_id": "req-000001",
    "conversation_id": "conv-000001",
    "messages": [{"role": "user", "content": "Summarise the following text"}],
    "metadata": {"tenant": "tenant-a", "trace": True},
    "workload": {"mode": "minimal", "duration_ms": 5, "payload_kb": 4},
}


def req(**workload):
    body = copy.deepcopy(EXAMPLE)
    body["workload"].update(workload)
    return body


def test_health():
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_example():
    r = client.post("/v1/messages", json=EXAMPLE)
    assert r.status_code == 200
    assert r.json() == {
        "request_id": "req-000001",
        "status": "completed",
        "message": {"role": "assistant", "content": "Processed message"},
        "usage": {"input_units": 8, "output_units": 5},
    }


def _without_request_id():
    b = copy.deepcopy(EXAMPLE)
    del b["request_id"]
    return b


def _with(**top):
    b = copy.deepcopy(EXAMPLE)
    b.update(top)
    return b


MSG = {"role": "user", "content": "hi"}


@pytest.mark.parametrize(
    "body",
    [
        req(duration_ms=1001),
        req(mode="stream"),
        _without_request_id(),
        _with(extra=1),
        req(stream_chunks=20),
        _with(messages=[MSG] * 65),
        _with(messages=[]),
        _with(messages=[{"role": "user", "content": "é" * 32769}]),  # 65538 bytes, 32769 chars
        _with(request_id="bad id"),
        req(duration_ms="5"),
        req(duration_ms=5.5),
        req(cyclic=1),
    ],
    ids=["duration1001", "stream", "no_request_id", "unknown_top", "unknown_workload", "65_messages",
         "0_messages", "content_bytes", "bad_request_id", "str_int", "nonintegral_float", "int_as_bool"],
)
def test_invalid_400(body):
    r = client.post("/v1/messages", json=body)
    assert r.status_code == 400
    j = r.json()
    assert set(j) == {"type", "error"} and j["type"] == "error"
    assert set(j["error"]) == {"type", "message"}
    assert j["error"]["type"] == "invalid_request_error" and isinstance(j["error"]["message"], str)


def test_malformed_json_400():
    r = client.post("/v1/messages", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"


def test_64_messages_ok():
    r = client.post("/v1/messages", json=_with(messages=[MSG] * 64))
    assert r.status_code == 200
    assert r.json()["usage"]["input_units"] == 64 * 2


def test_integral_float_accepted():
    assert client.post("/v1/messages", json=req(duration_ms=5.0)).status_code == 200


def test_cpu_50ms():
    client.post("/v1/messages", json=req(mode="cpu", duration_ms=1))  # warm up
    t = time.process_time()
    r = client.post("/v1/messages", json=req(mode="cpu", duration_ms=50))
    cpu_ms = (time.process_time() - t) * 1000
    assert r.status_code == 200
    assert 40 <= cpu_ms <= 60, cpu_ms


def test_io_50ms():
    client.post("/v1/messages", json=req(mode="io", duration_ms=1))  # warm up
    w, c = time.perf_counter(), time.process_time()
    r = client.post("/v1/messages", json=req(mode="io", duration_ms=50))
    wall_ms = (time.perf_counter() - w) * 1000
    cpu_ms = (time.process_time() - c) * 1000
    assert r.status_code == 200
    assert wall_ms >= 50, wall_ms
    assert cpu_ms < 5, cpu_ms


@pytest.mark.parametrize("cyclic", [True, False])
def test_alloc_gc(cyclic):
    gc.collect()
    gc.disable()
    try:
        alloc_work(64, cyclic)
        collected = gc.collect()
    finally:
        gc.enable()
    assert (collected > 0) if cyclic else (collected == 0), collected


def test_alloc_mode_http():
    assert client.post("/v1/messages", json=req(mode="alloc", payload_kb=64, cyclic=True)).status_code == 200
