import asyncio
import json
import math
import os
import re
import time

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.metrics import REQUEST_DURATION

# Measured on the dev Mac (Apple M4 Pro) with `make calibrate-python`.
CPU_ITERS_PER_MS = float(os.environ.get("CPU_ITERS_PER_MS", "5.37"))

ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
REPLY = "Processed message"
OUTPUT_UNITS = math.ceil(len(REPLY.encode()) / 4)
TOP_KEYS = {"request_id", "conversation_id", "messages", "metadata", "workload"}
WORKLOAD_KEYS = {"mode", "duration_ms", "payload_kb", "cyclic"}
MODES = {"minimal", "alloc", "cpu", "io"}

BUF = bytes(i % 256 for i in range(4096))


def cpu_work(iterations: int) -> int:
    """FNV-1a-64; one iteration hashes the whole 4 KiB buffer once."""
    h = 0xCBF29CE484222325
    for _ in range(iterations):
        for b in BUF:
            h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


class Node:
    __slots__ = ("payload", "next")

    def __init__(self, nxt):
        self.payload = bytes(200)  # fresh 200-byte object, stays in pymalloc (<= 512 B)
        self.next = nxt


def alloc_work(payload_kb: int, cyclic: bool) -> None:
    """payload_kb * 4 objects of ~256 B in a chain, dropped on return."""
    n = payload_kb * 4
    if n == 0:
        return
    last = head = Node(None)
    for _ in range(n - 1):
        head = Node(head)
    if cyclic:
        last.next = head


def _int(v, lo, hi):
    # bool is an int subclass: reject it; accept integral floats such as 5.0.
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if type(v) is not int or not lo <= v <= hi:
        return None
    return v


def validate(body):
    """Shared rule list (plan M1/T2 notes), in order. Returns (workload, None) or (None, "<field>: <reason>")."""
    if not isinstance(body, dict):
        return None, "body: must be a JSON object"
    for k in body:
        if k not in TOP_KEYS:
            return None, f"{k}: unknown field"
    if "request_id" not in body:
        return None, "request_id: required"
    for k in ("request_id", "conversation_id"):
        v = body.get(k)
        if (k == "request_id" or v is not None) and not (isinstance(v, str) and ID.fullmatch(v)):
            return None, f"{k}: must match ^[A-Za-z0-9._-]{{1,128}}$"
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not 1 <= len(msgs) <= 64:
        return None, "messages: must be an array of 1-64 items"
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.keys() - {"role", "content"}:
            return None, f"messages.{i}: must be an object with only role and content"
        if m.get("role") not in ("user", "assistant"):
            return None, f"messages.{i}.role: must be user or assistant"
        c = m.get("content")
        if not isinstance(c, str) or len(c.encode()) > 65536:
            return None, f"messages.{i}.content: must be a string of at most 65536 UTF-8 bytes"
    md = body.get("metadata")
    if md is not None:
        if not isinstance(md, dict) or md.keys() - {"tenant", "trace"}:
            return None, "metadata: must be an object with only tenant and trace"
        t = md.get("tenant")
        if t is not None and not (isinstance(t, str) and len(t) <= 128):
            return None, "metadata.tenant: must be a string of at most 128 characters"
        if md.get("trace") is not None and not isinstance(md["trace"], bool):
            return None, "metadata.trace: must be a bool"
    w = body.get("workload")
    if not isinstance(w, dict):
        return None, "workload: required object"
    for k in w:
        if k not in WORKLOAD_KEYS:
            return None, f"workload.{k}: unknown field"
    if w.get("mode") not in MODES:
        return None, "workload.mode: must be one of minimal, alloc, cpu, io"
    duration_ms = _int(w.get("duration_ms", 0), 0, 1000)
    if duration_ms is None:
        return None, "workload.duration_ms: must be an integer 0-1000"
    payload_kb = _int(w.get("payload_kb", 0), 0, 1024)
    if payload_kb is None:
        return None, "workload.payload_kb: must be an integer 0-1024"
    cyclic = w.get("cyclic", False)
    if not isinstance(cyclic, bool):
        return None, "workload.cyclic: must be a bool"
    return (w["mode"], duration_ms, payload_kb, cyclic), None


async def messages(raw: bytes):
    try:
        body = json.loads(raw)
        work, err = validate(body)
    except ValueError:  # includes UnicodeDecodeError
        work, err = None, "body: invalid JSON"
    if err:
        return 400, {"type": "error", "error": {"type": "invalid_request_error", "message": err}}
    mode, duration_ms, payload_kb, cyclic = work
    if mode == "cpu" and duration_ms:
        cpu_work(round(duration_ms * CPU_ITERS_PER_MS))
    elif mode == "io" and duration_ms:
        await asyncio.sleep(duration_ms / 1000)
    elif mode == "alloc":
        alloc_work(payload_kb, cyclic)
    return 200, {
        "request_id": body["request_id"],
        "status": "completed",
        "message": {"role": "assistant", "content": REPLY},
        "usage": {
            "input_units": sum(1 + math.ceil(len(m["content"].encode()) / 4) for m in body["messages"]),
            "output_units": OUTPUT_UNITS,
        },
    }


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            await send({"type": msg["type"] + ".complete"})  # lifespan.startup/shutdown.complete
            if msg["type"] == "lifespan.shutdown":
                return
    start = time.perf_counter()
    method, path = scope["method"], scope["path"]
    ctype = b"application/json"
    if method == "POST" and path == "/v1/messages":
        route = path
        raw = b""
        more = True
        while more:
            msg = await receive()
            raw += msg.get("body", b"")
            more = msg.get("more_body", False)
        status, out = await messages(raw)
        payload = json.dumps(out).encode()
    elif method == "GET" and path == "/health":
        route, status, payload = path, 200, b'{"status":"ok"}'
    elif method == "GET" and path == "/metrics":
        route, status, payload, ctype = path, 200, generate_latest(), CONTENT_TYPE_LATEST.encode()
    else:
        route, status, payload = "unmatched", 404, b'{"detail":"Not Found"}'
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", ctype)]})
    await send({"type": "http.response.body", "body": payload})
    REQUEST_DURATION.labels(method, route, str(status)).observe(time.perf_counter() - start)


if __name__ == "__main__":
    cpu_work(20)  # warm up
    n = 500
    t = time.process_time()
    cpu_work(n)
    ms = (time.process_time() - t) * 1000
    print(f"CPU_ITERS_PER_MS={n / ms:.3f}  ({n} iterations in {ms:.1f} ms CPU)")
