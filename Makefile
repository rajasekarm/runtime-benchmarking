PY := services/python

# k6 load presets; override e.g. `make load-1k MODE=alloc PAYLOAD_KB=64 CYCLIC=true DURATION=30s`
DURATION ?= 60s
MODE ?= minimal
PAYLOAD_KB ?= 4
CYCLIC ?= false
K6 = k6 run -e DURATION=$(DURATION) -e MODE=$(MODE) -e PAYLOAD_KB=$(PAYLOAD_KB) -e CYCLIC=$(CYCLIC)

.PHONY: run-python test-python calibrate-python load-1k load-10k load-50k load-gc test-contract

run-python:
	cd $(PY) && uv run uvicorn app.main:app --port 8001

test-python:
	uv run --project $(PY) pytest $(PY)/tests

# black-box R1 contract against any service: BASE_URL=http://localhost:8001 make test-contract
test-contract:
	uv run --project $(PY) pytest tests/contract

calibrate-python:
	cd $(PY) && uv run python -m app.main

load-1k:
	$(K6) -e RPS=1000 load/k6/messages.js

load-10k:
	$(K6) -e RPS=10000 load/k6/messages.js

load-50k:
	$(K6) -e RPS=50000 load/k6/messages.js

# slow cyclic preset for the Memory & GC board; command-line MODE/PAYLOAD_KB/CYCLIC still win
load-gc: MODE = alloc
load-gc: PAYLOAD_KB = 16
load-gc: CYCLIC = true
load-gc:
	$(K6) -e RPS=5 load/k6/messages.js
