# Black-box R1 contract: run against any service with BASE_URL=http://host:port.
import copy
import os

import httpx
import pytest

BASE_URL = os.environ.get("BASE_URL")
if not BASE_URL:
    pytest.exit("BASE_URL is not set, e.g. BASE_URL=http://localhost:8001 make test-contract", returncode=2)

client = httpx.Client(base_url=BASE_URL, timeout=5)

EXAMPLE = {
    "request_id": "req-000001",
    "conversation_id": "conv-000001",
    "messages": [{"role": "user", "content": "Summarise the following text"}],
    "metadata": {"tenant": "tenant-a", "trace": True},
    "workload": {"mode": "minimal", "duration_ms": 5, "payload_kb": 4},
}
MSG = {"role": "user", "content": "hi"}


def req(**workload):
    b = copy.deepcopy(EXAMPLE)
    b["workload"].update(workload)
    return b


def top(**fields):
    b = copy.deepcopy(EXAMPLE)
    b.update(fields)
    return b


def without_request_id():
    b = copy.deepcopy(EXAMPLE)
    del b["request_id"]
    return b


def assert_400(r):
    assert r.status_code == 400
    j = r.json()
    assert set(j) == {"type", "error"} and j["type"] == "error"
    assert set(j["error"]) == {"type", "message"}
    assert j["error"]["type"] == "invalid_request_error" and isinstance(j["error"]["message"], str)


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


@pytest.mark.parametrize(
    "body",
    [
        req(duration_ms=1001),
        req(mode="stream"),
        without_request_id(),
        top(extra=1),
        req(stream_chunks=20),
        top(messages=[MSG] * 65),
        top(messages=[]),
        top(messages=[{"role": "user", "content": "é" * 32769}]),  # 65538 bytes
        top(request_id="bad id"),
        req(duration_ms="5"),
        req(duration_ms=5.5),
        req(cyclic=1),
    ],
    ids=["duration1001", "stream", "no_request_id", "unknown_top", "unknown_workload", "65_messages",
         "0_messages", "content_bytes", "bad_request_id", "str_int", "nonintegral_float", "int_as_bool"],
)
def test_invalid_400(body):
    assert_400(client.post("/v1/messages", json=body))


def test_malformed_json_400():
    assert_400(client.post("/v1/messages", content=b"{not json", headers={"content-type": "application/json"}))


def test_64_messages_ok():
    r = client.post("/v1/messages", json=top(messages=[MSG] * 64))
    assert r.status_code == 200 and r.json()["usage"]["input_units"] == 64 * 2


def test_integral_float_accepted():
    assert client.post("/v1/messages", json=req(duration_ms=5.0)).status_code == 200


@pytest.mark.parametrize("cyclic", [True, False])
def test_alloc_ok(cyclic):
    assert client.post("/v1/messages", json=req(mode="alloc", payload_kb=64, cyclic=cyclic)).status_code == 200
