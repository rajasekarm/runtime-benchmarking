PY := services/python

.PHONY: run-python test-python calibrate-python

run-python:
	cd $(PY) && uv run uvicorn app.main:app --port 8001

test-python:
	uv run --project $(PY) pytest $(PY)/tests

calibrate-python:
	cd $(PY) && uv run python -m app.main
