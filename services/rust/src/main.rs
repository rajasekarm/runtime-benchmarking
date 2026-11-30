use std::{cell::RefCell, rc::{Rc, Weak}, sync::LazyLock, time::Instant};

use std::convert::Infallible;

use http_body_util::{BodyExt, Full};
use hyper::{body::{Bytes, Incoming}, server::conn::http1, service::service_fn, Method, Request, Response, StatusCode};
use hyper_util::rt::TokioIo;
use prometheus::{register_histogram_vec, HistogramVec, TextEncoder};
use serde::{Deserialize, Serialize};
use tokio::net::TcpListener;

const REPLY: &str = "Processed message";

// Default registry; with the "process" feature it also carries process_cpu_seconds_total
// and process_resident_memory_bytes on Linux.
static DURATION: LazyLock<HistogramVec> = LazyLock::new(|| {
    register_histogram_vec!(
        "http_request_duration_seconds",
        "HTTP request latency",
        &["method", "route", "status"],
        vec![0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]
    )
    .unwrap()
});

// deny_unknown_fields everywhere; non-Option fields are required; serde does no coercion
// ("5" into f64 or 1 into bool fails). Integers are f64 because serde_json rejects 5.0 into u32;
// integrality and range are checked in parse.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MessagesRequest {
    request_id: String,
    conversation_id: Option<String>,
    messages: Vec<Message>,
    #[allow(dead_code)]
    metadata: Option<Metadata>,
    workload: Workload,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Message {
    #[allow(dead_code)]
    role: Role,
    content: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Role { User, Assistant }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Metadata {
    tenant: Option<String>,
    #[allow(dead_code)]
    trace: Option<bool>,
}

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum Mode { Minimal, Alloc } // cpu/io/stream are unknown variants → 400

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Workload {
    mode: Mode,
    // absent → default; explicit null → 400 (f64/bool do not deserialize from null)
    #[serde(default)]
    duration_ms: f64,
    #[serde(default)]
    payload_kb: f64,
    #[serde(default)]
    cyclic: bool,
}

fn valid_id(s: &str) -> bool {
    (1..=128).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

fn int_in(name: &str, v: f64, max: f64) -> Result<usize, String> {
    if v.fract() != 0.0 || !(0.0..=max).contains(&v) {
        return Err(format!("workload.{name}: must be an integer in 0..{max}"));
    }
    Ok(v as usize)
}

/// Validates the body (R1); returns the request, payload_kb and input_units.
fn parse(body: &[u8]) -> Result<(MessagesRequest, usize, usize), String> {
    let r: MessagesRequest = serde_json::from_slice(body).map_err(|e| e.to_string())?;
    if !valid_id(&r.request_id) {
        return Err("request_id: must match ^[A-Za-z0-9._-]{1,128}$".into());
    }
    if r.conversation_id.as_deref().is_some_and(|c| !valid_id(c)) {
        return Err("conversation_id: must match ^[A-Za-z0-9._-]{1,128}$".into());
    }
    if !(1..=64).contains(&r.messages.len()) {
        return Err("messages: 1..64 items".into());
    }
    if r.metadata.as_ref().and_then(|m| m.tenant.as_ref()).is_some_and(|t| t.chars().count() > 128) {
        return Err("metadata.tenant: at most 128 characters".into());
    }
    int_in("duration_ms", r.workload.duration_ms, 1000.0)?;
    let payload_kb = int_in("payload_kb", r.workload.payload_kb, 1024.0)?;
    let mut input_units = 0;
    for m in &r.messages {
        if m.content.len() > 65536 {
            return Err("messages.content: at most 65536 UTF-8 bytes".into());
        }
        input_units += 1 + m.content.len().div_ceil(4);
    }
    Ok((r, payload_kb, input_units))
}

struct Node {
    payload: Box<[u8]>,                // fresh 200-byte heap buffer; with the Rc box ≈ 256 B per object
    next: Option<Rc<Node>>,
    back: RefCell<Weak<Node>>,         // only the last node's is set, when cyclic
}

// Pitfall 1: the default Drop recurses once per node (head drops next, which drops its next, ...),
// so a long chain can overflow the stack. Unlink iteratively instead.
impl Drop for Node {
    fn drop(&mut self) {
        let mut next = self.next.take();
        while let Some(rc) = next {
            match Rc::try_unwrap(rc) {
                Ok(mut n) => next = n.next.take(), // n drops here with next = None: no recursion
                Err(_) => break,                   // still shared elsewhere; its owner frees it
            }
        }
    }
}

fn new_node(next: Option<Rc<Node>>) -> Rc<Node> {
    Rc::new(Node { payload: vec![0u8; 200].into_boxed_slice(), next, back: RefCell::new(Weak::new()) })
}

/// payload_kb * 4 nodes of ~256 B in a chain, dropped on return.
fn alloc_work(payload_kb: usize, cyclic: bool) {
    let n = payload_kb * 4;
    if n == 0 {
        return;
    }
    let last = new_node(None);
    let mut head = last.clone();
    for _ in 1..n {
        head = new_node(Some(head));
    }
    if cyclic {
        // The cycle closes with a Weak: it does not keep head alive, so dropping head frees
        // every node. A strong Rc here would leave each count ≥ 1 forever and leak the chain
        // (Rc has no cycle collector).
        *last.back.borrow_mut() = Rc::downgrade(&head);
    }
    debug_assert_eq!(last.payload.len(), 200);
    drop(last);
    // Pitfall 2: nothing reads the chain, so LLVM may elide the allocations; black_box makes
    // the compiler treat head as used.
    drop(std::hint::black_box(head));
}

#[derive(Serialize)]
struct Reply<'a> { request_id: &'a str, status: &'static str, message: Out, usage: Usage }
#[derive(Serialize)]
struct Out { role: &'static str, content: &'static str }
#[derive(Serialize)]
struct Usage { input_units: usize, output_units: usize }
#[derive(Serialize)]
struct ErrorBody { r#type: &'static str, error: ErrorDetail }
#[derive(Serialize)]
struct ErrorDetail { r#type: &'static str, message: String }

/// POST /v1/messages: status and the JSON body, serialized once.
fn messages(body: &[u8]) -> (StatusCode, Vec<u8>) {
    match parse(body) {
        Err(message) => (
            StatusCode::BAD_REQUEST,
            serde_json::to_vec(&ErrorBody { r#type: "error", error: ErrorDetail { r#type: "invalid_request_error", message } }).unwrap(),
        ),
        Ok((r, payload_kb, input_units)) => {
            if r.workload.mode == Mode::Alloc {
                alloc_work(payload_kb, r.workload.cyclic);
            }
            (StatusCode::OK, serde_json::to_vec(&Reply {
                request_id: &r.request_id,
                status: "completed",
                message: Out { role: "assistant", content: REPLY },
                usage: Usage { input_units, output_units: REPLY.len().div_ceil(4) },
            }).unwrap())
        }
    }
}

fn render_metrics() -> String {
    TextEncoder::new().encode_to_string(&prometheus::gather()).unwrap()
}

async fn handle(req: Request<Incoming>) -> Result<Response<Full<Bytes>>, Infallible> {
    let start = Instant::now();
    let method = req.method().clone();
    let (route, status, ctype, body) = match (&method, req.uri().path()) {
        (&Method::POST, "/v1/messages") => {
            let (s, b) = match req.into_body().collect().await {
                Ok(c) => messages(&c.to_bytes()),
                Err(_) => (StatusCode::BAD_REQUEST, Vec::new()), // client aborted mid-body
            };
            ("/v1/messages", s, "application/json", b)
        }
        (&Method::GET, "/health") => ("/health", StatusCode::OK, "application/json", br#"{"status":"ok"}"#.to_vec()),
        (&Method::GET, "/metrics") => ("/metrics", StatusCode::OK, "text/plain; version=0.0.4", render_metrics().into_bytes()),
        _ => ("unmatched", StatusCode::NOT_FOUND, "application/json", br#"{"detail":"Not Found"}"#.to_vec()),
    };
    let res = Response::builder().status(status).header("content-type", ctype).body(Full::new(Bytes::from(body))).unwrap();
    DURATION.with_label_values(&[method.as_str(), route, status.as_str()]).observe(start.elapsed().as_secs_f64());
    Ok(res)
}

#[tokio::main] // worker threads = std::thread::available_parallelism(), which honours the cgroup CPU quota
async fn main() {
    let port = std::env::var("PORT").unwrap_or_else(|_| "8004".into());
    let listener = TcpListener::bind(format!("0.0.0.0:{port}")).await.unwrap();
    println!("listening on 0.0.0.0:{port} tokio worker threads={}", tokio::runtime::Handle::current().metrics().num_workers());
    loop {
        let Ok((stream, _)) = listener.accept().await else { continue };
        tokio::spawn(async move {
            let _ = http1::Builder::new().serve_connection(TokioIo::new(stream), service_fn(handle)).await;
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    fn handle(body: &[u8]) -> (StatusCode, Value) {
        let (s, b) = messages(body);
        (s, serde_json::from_slice(&b).unwrap())
    }

    const EXAMPLE: &str = r#"{"request_id":"req-000001","conversation_id":"conv-000001",
        "messages":[{"role":"user","content":"Summarise the following text"}],
        "metadata":{"tenant":"tenant-a","trace":true},
        "workload":{"mode":"minimal","duration_ms":5,"payload_kb":4}}"#;

    fn with_workload(w: &str) -> String {
        format!(r#"{{"request_id":"r","messages":[{{"role":"user","content":"hi"}}],"workload":{w}}}"#)
    }

    #[test]
    fn example_exact() {
        let (s, v) = handle(EXAMPLE.as_bytes());
        assert_eq!(s, StatusCode::OK);
        assert_eq!(v, json!({"request_id":"req-000001","status":"completed",
            "message":{"role":"assistant","content":"Processed message"},"usage":{"input_units":8,"output_units":5}}));
    }

    #[test]
    fn rejects() {
        for w in [r#"{"mode":"cpu"}"#, r#"{"mode":"minimal","duration_ms":5.5}"#, r#"{"mode":"minimal","x":1}"#] {
            let (s, v) = handle(with_workload(w).as_bytes());
            assert_eq!(s, StatusCode::BAD_REQUEST, "{w}");
            assert_eq!(v["error"]["type"], "invalid_request_error");
        }
    }

    #[test]
    fn null_workload_fields_rejected() {
        for w in [r#"{"mode":"alloc","cyclic":null}"#, r#"{"mode":"minimal","duration_ms":null}"#, r#"{"mode":"minimal","payload_kb":null}"#] {
            assert_eq!(handle(with_workload(w).as_bytes()).0, StatusCode::BAD_REQUEST, "{w}");
        }
    }

    #[test]
    fn integral_float_ok() {
        assert_eq!(handle(with_workload(r#"{"mode":"minimal","duration_ms":5.0}"#).as_bytes()).0, StatusCode::OK);
    }

    #[test]
    fn alloc_1024_no_stack_overflow() {
        for c in ["true", "false"] {
            let w = format!(r#"{{"mode":"alloc","payload_kb":1024,"cyclic":{c}}}"#);
            assert_eq!(handle(with_workload(&w).as_bytes()).0, StatusCode::OK);
        }
    }

    #[test]
    fn metrics_buckets() {
        DURATION.with_label_values(&["GET", "/health", "200"]).observe(0.0001);
        let m = render_metrics();
        assert!(m.contains(r#"le="0.0005""#));
        assert!(m.contains("process_resident_memory_bytes"));
    }
}
