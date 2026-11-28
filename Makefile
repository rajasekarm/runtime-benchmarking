PY := services/python
BENCH := experiments/00-baseline/runs
RATES ?= 100 500 1000
REPS ?= 3
WARMUP ?= 30s
DURATION ?= 60s
IDLE ?= 30

.PHONY: run-python test-python calibrate-python bench-baseline exp-alloc-gc

run-python:
	cd $(PY) && uv run uvicorn app.main:app --port 8001

test-python:
	uv run --project $(PY) pytest $(PY)/tests

calibrate-python:
	cd $(PY) && uv run python -m app.main

# Per run: fresh container, sampler on, k6 warm-up + measured, IDLE s of idle sampling.
# Writes $(BENCH)/<rate>-<rep>.json (k6 summary) and .csv (1 s /metrics samples).
bench-baseline:
	docker compose build python
	mkdir -p $(BENCH)
	@set -e; for rate in $(RATES); do for rep in $$(seq 1 $(REPS)); do \
	  run=$(BENCH)/$$rate-$$rep; echo "== $$run"; \
	  docker compose up -d --force-recreate python; \
	  until curl -sf localhost:8001/health >/dev/null; do sleep 0.5; done; \
	  python3 profiling/scripts/sample.py > $$run.csv & pid=$$!; \
	  trap "kill $$pid 2>/dev/null" EXIT; \
	  k6 run -q -e RPS=$$rate -e WARMUP=$(WARMUP) -e DURATION=$(DURATION) -e MODE=minimal \
	    -e SUMMARY=$$run.json load/k6/messages.js; \
	  sleep $(IDLE); kill $$pid; \
	done; done
	docker compose down

GC_RUNS := $(CURDIR)/experiments/03-allocation-gc/runs
GC_RPS ?= 200
GC_PAYLOAD_KB ?= 64
GC_WARMUP ?= 5s
GC_DURATION ?= 60s
GC_IDLE ?= 30

# Acyclic then cyclic `alloc` run, each in a fresh container with LAB_GC_TRACE on.
# Writes $(GC_RUNS)/<name>/{gc-trace.csv,sampler.csv,k6.json}; plot with profiling/scripts/plot-gc.py.
exp-alloc-gc:
	docker compose build python
	@set -e; for name in acyclic cyclic; do \
	  dir=$(GC_RUNS)/$$name; echo "== $$dir"; mkdir -p $$dir; rm -f $$dir/gc-trace.csv; \
	  cyclic=false; [ $$name = cyclic ] && cyclic=true; \
	  RUNS_DIR=$$dir LAB_GC_TRACE=/runs/gc-trace.csv docker compose up -d --force-recreate python; \
	  until curl -sf localhost:8001/health >/dev/null; do sleep 0.5; done; \
	  python3 profiling/scripts/sample.py > $$dir/sampler.csv & pid=$$!; \
	  trap "kill $$pid 2>/dev/null" EXIT; \
	  k6 run -q -e RPS=$(GC_RPS) -e WARMUP=$(GC_WARMUP) -e DURATION=$(GC_DURATION) -e MODE=alloc \
	    -e PAYLOAD_KB=$(GC_PAYLOAD_KB) -e CYCLIC=$$cyclic -e SUMMARY=$$dir/k6.json load/k6/messages.js; \
	  sleep $(GC_IDLE); kill $$pid; \
	done
	docker compose down
