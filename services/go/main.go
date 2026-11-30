package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"regexp"
	"runtime"
	"strconv"
	"time"
	"unicode/utf8"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

const reply = "Processed message"

var idRe = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// Pointers detect missing (or null = absent) optional fields. The workload numbers and
// cyclic stay raw so explicit null is a 400 and their checks run in rule order; numbers
// go through float64 because encoding/json rejects 5.0 into an int.
type message struct {
	Role    *string `json:"role"`
	Content *string `json:"content"`
}

type request struct {
	RequestID      *string    `json:"request_id"`
	ConversationID *string    `json:"conversation_id"`
	Messages       *[]message `json:"messages"`
	Metadata       *struct {
		Tenant *string `json:"tenant"`
		Trace  *bool   `json:"trace"`
	} `json:"metadata"`
	Workload *struct {
		Mode       *string         `json:"mode"`
		DurationMs json.RawMessage `json:"duration_ms"`
		PayloadKb  json.RawMessage `json:"payload_kb"`
		Cyclic     json.RawMessage `json:"cyclic"`
	} `json:"workload"`
}

type work struct {
	requestID  string
	alloc      bool
	payloadKb  int
	cyclic     bool
	inputUnits int
}

// field returns raw decoded into v; absent leaves v at its default, null or a wrong type fails.
func field(raw json.RawMessage, v any) bool {
	return raw == nil || (string(raw) != "null" && json.Unmarshal(raw, v) == nil)
}

func intIn(raw json.RawMessage, max float64) (int, bool) {
	var v float64
	return int(v), field(raw, &v) && v == math.Trunc(v) && v >= 0 && v <= max
}

// parse applies the shared rule list (plan M1/T2 notes) in order; the first failure wins.
// DisallowUnknownFields and the typed decode catch unknown keys and wrong types at every level.
func parse(body io.Reader) (w work, err error) {
	var r request
	dec := json.NewDecoder(body)
	dec.DisallowUnknownFields()
	if err = dec.Decode(&r); err != nil {
		var te *json.UnmarshalTypeError
		if errors.As(err, &te) && te.Field != "" {
			return w, fmt.Errorf("%s: must not be a JSON %s", te.Field, te.Value)
		}
		return w, errors.New("body: " + err.Error())
	}
	if _, e := dec.Token(); e != io.EOF {
		return w, errors.New("body: trailing data after JSON value")
	}
	if r.RequestID == nil {
		return w, errors.New("request_id: required")
	}
	if !idRe.MatchString(*r.RequestID) {
		return w, errors.New("request_id: must match ^[A-Za-z0-9._-]{1,128}$")
	}
	if r.ConversationID != nil && !idRe.MatchString(*r.ConversationID) {
		return w, errors.New("conversation_id: must match ^[A-Za-z0-9._-]{1,128}$")
	}
	if r.Messages == nil || len(*r.Messages) < 1 || len(*r.Messages) > 64 {
		return w, errors.New("messages: must be an array of 1-64 items")
	}
	for i, m := range *r.Messages {
		if m.Role == nil || (*m.Role != "user" && *m.Role != "assistant") {
			return w, fmt.Errorf("messages.%d.role: must be user or assistant", i)
		}
		if m.Content == nil || len(*m.Content) > 65536 {
			return w, fmt.Errorf("messages.%d.content: must be a string of at most 65536 UTF-8 bytes", i)
		}
		w.inputUnits += 1 + (len(*m.Content)+3)/4
	}
	if md := r.Metadata; md != nil && md.Tenant != nil && utf8.RuneCountInString(*md.Tenant) > 128 {
		return w, errors.New("metadata.tenant: must be a string of at most 128 characters")
	}
	wl := r.Workload
	if wl == nil {
		return w, errors.New("workload: required object")
	}
	if wl.Mode == nil || (*wl.Mode != "minimal" && *wl.Mode != "alloc") {
		return w, errors.New("workload.mode: must be one of minimal, alloc")
	}
	var ok bool
	if _, ok = intIn(wl.DurationMs, 1000); !ok {
		return w, errors.New("workload.duration_ms: must be an integer 0-1000")
	}
	if w.payloadKb, ok = intIn(wl.PayloadKb, 1024); !ok {
		return w, errors.New("workload.payload_kb: must be an integer 0-1024")
	}
	if !field(wl.Cyclic, &w.cyclic) {
		return w, errors.New("workload.cyclic: must be a bool")
	}
	w.requestID, w.alloc = *r.RequestID, *wl.Mode == "alloc"
	return w, nil
}

type node struct {
	payload []byte // fresh 200-byte heap slice; with the 32 B struct ≈ 256 B per object
	next    *node
}

// Package-level sink: storing head here makes the chain escape, so escape analysis
// cannot keep the nodes on the stack (verify: go build -gcflags=-m → "&node{...} escapes to heap").
// Cleared before returning so the chain is garbage.
var sink *node

func allocWork(payloadKb int, cyclic bool) {
	n := payloadKb * 4
	if n == 0 {
		return
	}
	last := &node{payload: make([]byte, 200)}
	head := last
	for i := 1; i < n; i++ {
		head = &node{payload: make([]byte, 200), next: head}
	}
	if cyclic {
		last.next = head
	}
	sink = head
	sink = nil
}

type text struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type usage struct {
	InputUnits  int `json:"input_units"`
	OutputUnits int `json:"output_units"`
}

type success struct {
	RequestID string `json:"request_id"`
	Status    string `json:"status"`
	Message   text   `json:"message"`
	Usage     usage  `json:"usage"`
}

type apiError struct {
	Type    string `json:"type"`
	Message string `json:"message"`
}

type errorBody struct {
	Type  string   `json:"type"`
	Error apiError `json:"error"`
}

var health = []byte(`{"status":"ok"}` + "\n")

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(v)
}

func messages(w http.ResponseWriter, req *http.Request) {
	wk, err := parse(req.Body)
	if err != nil {
		writeJSON(w, 400, errorBody{"error", apiError{"invalid_request_error", err.Error()}})
		return
	}
	if wk.alloc {
		allocWork(wk.payloadKb, wk.cyclic)
	}
	writeJSON(w, 200, success{wk.requestID, "completed", text{"assistant", reply}, usage{wk.inputUnits, (len(reply) + 3) / 4}})
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (s *statusWriter) WriteHeader(code int) { s.status = code; s.ResponseWriter.WriteHeader(code) }

func newHandler() http.Handler {
	reg := prometheus.NewRegistry()
	duration := prometheus.NewHistogramVec(prometheus.HistogramOpts{
		Name:    "http_request_duration_seconds",
		Help:    "HTTP request latency",
		Buckets: []float64{0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10},
	}, []string{"method", "route", "status"})
	reg.MustRegister(
		collectors.NewGoCollector(collectors.WithGoCollectorRuntimeMetrics(collectors.MetricsScheduler)),
		collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}),
		duration,
	)

	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/messages", messages)
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.Write(health)
	})
	mux.Handle("GET /metrics", promhttp.HandlerFor(reg, promhttp.HandlerOpts{}))

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sw := &statusWriter{w, 200}
		mux.ServeHTTP(sw, r)
		route := r.URL.Path
		if route != "/v1/messages" && route != "/health" && route != "/metrics" {
			route = "unmatched"
		}
		duration.WithLabelValues(r.Method, route, strconv.Itoa(sw.status)).Observe(time.Since(start).Seconds())
	})
}

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8003"
	}
	// Go 1.25+ derives GOMAXPROCS from the cgroup CPU limit (1 under cpus: 1).
	log.Printf("listening on 0.0.0.0:%s GOMAXPROCS=%d", port, runtime.GOMAXPROCS(0))
	log.Fatal(http.ListenAndServe("0.0.0.0:"+port, newHandler()))
}
