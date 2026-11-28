import asyncio
import math
import os
import time
from typing import Annotated, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from app.metrics import REQUEST_DURATION

# Measured on the dev Mac (Apple M4 Pro) with `make calibrate-python`.
CPU_ITERS_PER_MS = float(os.environ.get("CPU_ITERS_PER_MS", "5.37"))

ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")]
REPLY = "Processed message"


def _integral_float(v):
    # Accept 5.0 as 5; strict int then rejects strings, bools and 5.5.
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _int(lo: int, hi: int):
    return Annotated[int, BeforeValidator(_integral_float), Field(ge=lo, le=hi)]


def _max_utf8(v: str) -> str:
    if len(v.encode()) > 65536:
        raise ValueError("content exceeds 65536 UTF-8 bytes")
    return v


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Message(Strict):
    role: Literal["user", "assistant"]
    content: Annotated[str, AfterValidator(_max_utf8)]


class Metadata(Strict):
    tenant: Annotated[str, Field(max_length=128)] | None = None
    trace: bool | None = None


class Workload(Strict):
    mode: Literal["minimal", "cpu", "io", "alloc"]
    duration_ms: _int(0, 1000) = 0
    payload_kb: _int(0, 1024) = 0
    cyclic: bool = False


class MessagesRequest(Strict):
    request_id: ID
    conversation_id: ID | None = None
    messages: Annotated[list[Message], Field(min_length=1, max_length=64)]
    metadata: Metadata | None = None
    workload: Workload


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


app = FastAPI()


@app.middleware("http")
async def record_latency(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    REQUEST_DURATION.labels(request.method, route.path if route else "unmatched", str(response.status_code)).observe(
        time.perf_counter() - start
    )
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(_, exc: RequestValidationError):
    e = exc.errors()[0]
    loc = ".".join(str(p) for p in e["loc"])
    return JSONResponse(
        status_code=400,
        content={"type": "error", "error": {"type": "invalid_request_error", "message": f"{loc}: {e['msg']}"}},
    )


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/v1/messages")
async def messages(req: MessagesRequest):
    w = req.workload
    if w.mode == "cpu" and w.duration_ms:
        cpu_work(round(w.duration_ms * CPU_ITERS_PER_MS))
    elif w.mode == "io" and w.duration_ms:
        await asyncio.sleep(w.duration_ms / 1000)
    elif w.mode == "alloc":
        alloc_work(w.payload_kb, w.cyclic)
    return {
        "request_id": req.request_id,
        "status": "completed",
        "message": {"role": "assistant", "content": REPLY},
        "usage": {
            "input_units": sum(1 + math.ceil(len(m.content.encode()) / 4) for m in req.messages),
            "output_units": math.ceil(len(REPLY.encode()) / 4),
        },
    }


if __name__ == "__main__":
    cpu_work(20)  # warm up
    n = 500
    t = time.process_time()
    cpu_work(n)
    ms = (time.process_time() - t) * 1000
    print(f"CPU_ITERS_PER_MS={n / ms:.3f}  ({n} iterations in {ms:.1f} ms CPU)")
