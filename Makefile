.PHONY: help venv install serve demo curl test lint typecheck conform all clean

PORT ?= 9101
ENDPOINT ?= http://127.0.0.1:$(PORT)
PY := .venv/bin/python

help:
	@echo "make install    - create .venv and install runtime + dev deps"
	@echo "make serve      - run the specialist server on :$(PORT)"
	@echo "make demo       - boot server, run all 4 acts + conformance check"
	@echo "make curl       - raw curl evidence against a running server"
	@echo "make test       - run the full pytest suite (incl. SDK interop)"
	@echo "make conform    - strict schema check against a running server"
	@echo "make lint       - ruff"
	@echo "make typecheck  - mypy"
	@echo "make all        - lint + typecheck + test"

venv:
	python3 -m venv .venv

install: venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -e ".[dev]"

serve:
	A2A_BASE_URL=$(ENDPOINT) $(PY) -m uvicorn specialist.app:app --host 127.0.0.1 --port $(PORT)

demo:
	PYTHON=$(PY) A2A_PORT=$(PORT) bash scripts/demo.sh

curl:
	A2A_ENDPOINT=$(ENDPOINT) bash scripts/curl_send.sh

test:
	$(PY) -m pytest -q

conform:
	$(PY) scripts/conform_check.py --endpoint $(ENDPOINT)

lint:
	$(PY) -m ruff check .

typecheck:
	$(PY) -m mypy specialist orchestrator

all: lint typecheck test

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache **/__pycache__ *.egg-info
