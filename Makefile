PY := services/python
BENCH := experiments/00-baseline/runs
RATES ?= 100 500 1000
REPS ?= 3
WARMUP ?= 30s
DURATION ?= 60s
IDLE ?= 30

.PHONY: run-python test-python calibrate-python bench-baseline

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
