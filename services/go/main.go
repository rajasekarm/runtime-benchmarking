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

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

const reply = "Processed message"

var idRe = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// Pointers detect missing required fields; float64 for the integers because
// encoding/json rejects 5.0 into an int (and json.Number would accept "5").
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
		Mode       *string  `json:"mode"`
		DurationMs *float64 `json:"duration_ms"`
		PayloadKb  *float64 `json:"payload_kb"`
		Cyclic     bool     `json:"cyclic"`
	} `json:"workload"`
}

func intIn(name string, v *float64, max float64) (int, error) {
	if v == nil {
		return 0, nil
	}
	if *v != math.Trunc(*v) || *v < 0 || *v > max {
		return 0, fmt.Errorf("workload.%s: must be an integer in 0..%v", name, max)
	}
	return int(*v), nil
}

// parse validates the body (R1) and returns it with payload_kb and input_units.
func parse(body io.Reader) (r request, payloadKb, inputUnits int, err error) {
	dec := json.NewDecoder(body)
	dec.DisallowUnknownFields()
	if err = dec.Decode(&r); err != nil {
		return
	}
	if _, e := dec.Token(); e != io.EOF {
		err = errors.New("trailing data after JSON value")
		return
	}
	switch {
	case r.RequestID == nil || !idRe.MatchString(*r.RequestID):
		err = errors.New("request_id: required, must match ^[A-Za-z0-9._-]{1,128}$")
	case r.ConversationID != nil && !idRe.MatchString(*r.ConversationID):
		err = errors.New("conversation_id: must match ^[A-Za-z0-9._-]{1,128}$")
	case r.Messages == nil || len(*r.Messages) < 1 || len(*r.Messages) > 64:
		err = errors.New("messages: required, 1..64 items")
	case r.Metadata != nil && r.Metadata.Tenant != nil && len([]rune(*r.Metadata.Tenant)) > 128:
		err = errors.New("metadata.tenant: at most 128 characters")
	case r.Workload == nil || r.Workload.Mode == nil:
		err = errors.New("workload.mode: required")
	case *r.Workload.Mode != "minimal" && *r.Workload.Mode != "alloc":
		err = errors.New("workload.mode: must be minimal or alloc")
	}
	if err != nil {
		return
	}
	if _, err = intIn("duration_ms", r.Workload.DurationMs, 1000); err != nil {
		return
	}
	if payloadKb, err = intIn("payload_kb", r.Workload.PayloadKb, 1024); err != nil {
		return
	}
	for _, m := range *r.Messages {
		if m.Role == nil || (*m.Role != "user" && *m.Role != "assistant") {
			err = errors.New("messages.role: required, user or assistant")
			return
		}
		if m.Content == nil || len(*m.Content) > 65536 {
			err = errors.New("messages.content: required, at most 65536 UTF-8 bytes")
			return
		}
		inputUnits += 1 + (len(*m.Content)+3)/4
	}
	return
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

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(v)
}

func messages(w http.ResponseWriter, req *http.Request) {
	r, payloadKb, inputUnits, err := parse(req.Body)
	if err != nil {
		writeJSON(w, 400, map[string]any{"type": "error", "error": map[string]string{"type": "invalid_request_error", "message": err.Error()}})
		return
	}
	if *r.Workload.Mode == "alloc" {
		allocWork(payloadKb, r.Workload.Cyclic)
	}
	writeJSON(w, 200, map[string]any{
		"request_id": *r.RequestID,
		"status":     "completed",
		"message":    map[string]string{"role": "assistant", "content": reply},
		"usage":      map[string]int{"input_units": inputUnits, "output_units": (len(reply) + 3) / 4},
	})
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
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) { writeJSON(w, 200, map[string]string{"status": "ok"}) })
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
