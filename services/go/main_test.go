package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const example = `{"request_id":"req-000001","conversation_id":"conv-000001","messages":[{"role":"user","content":"Summarise the following text"}],"metadata":{"tenant":"tenant-a","trace":true},"workload":{"mode":"minimal","duration_ms":5,"payload_kb":4}}`

func do(t *testing.T, h http.Handler, method, path, body string) (int, string) {
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest(method, path, strings.NewReader(body)))
	b, _ := io.ReadAll(w.Body)
	return w.Code, string(b)
}

func TestMessages(t *testing.T) {
	h := newHandler()
	code, body := do(t, h, "POST", "/v1/messages", example)
	want := `{"request_id":"req-000001","status":"completed","message":{"role":"assistant","content":"Processed message"},"usage":{"input_units":8,"output_units":5}}` + "\n"
	if code != 200 || body != want {
		t.Fatalf("example: %d %s", code, body)
	}
	cases := map[string]int{
		`"mode":"minimal","duration_ms":5,`:    200,
		`"mode":"cpu","duration_ms":5,`:        400,
		`"mode":"minimal","duration_ms":5.0,`:  200,
		`"mode":"minimal","duration_ms":5.5,`:  400,
		`"mode":"minimal","duration_ms":"5",`:  400,
		`"mode":"minimal","extra":1,`:          400,
		`"mode":"alloc","cyclic":true,`:        200,
		`"mode":"alloc","cyclic":false,`:       200,
		`"mode":"alloc","cyclic":1,`:           400,
		`"mode":"alloc","cyclic":null,`:        400,
		`"mode":"minimal","duration_ms":null,`: 400,
	}
	for repl, wantCode := range cases {
		b := strings.Replace(example, `"mode":"minimal","duration_ms":5,`, repl, 1)
		if code, body := do(t, h, "POST", "/v1/messages", b); code != wantCode {
			t.Errorf("%s: got %d %s", repl, code, body)
		}
	}
	if code, _ := do(t, h, "POST", "/v1/messages", example+"{}"); code != 400 {
		t.Errorf("trailing data: %d", code)
	}
	if code, _ := do(t, h, "POST", "/v1/messages", "{not json"); code != 400 {
		t.Errorf("malformed: %d", code)
	}
	if _, body := do(t, h, "GET", "/metrics", ""); !strings.Contains(body, `http_request_duration_seconds_bucket{method="POST",route="/v1/messages",status="200",le="0.0005"}`) {
		t.Errorf("metrics missing bucket:\n%s", body)
	}
}
