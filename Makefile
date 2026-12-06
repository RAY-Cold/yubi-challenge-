IMAGE ?= yubi-bond-pricer:1.0.0

.PHONY: run build test test-thorough local bench clean

## One command: build the image (runs the test-suite as a build gate) and run the end-to-end demo.
run: build
	docker run --rm $(IMAGE)

build:
	docker build -t $(IMAGE) .

## Local (no Docker): Python >= 3.11
local:
	PYTHONPATH=src python -m bondpricer demo --out out

test:
	PYTHONPATH=src python -m pytest -q --cov=bondpricer --cov-report=term-missing

test-thorough:
	INVARIANT_EXAMPLES=5000 PYTHONPATH=src python -m pytest -q tests/test_invariants.py

bench:
	PYTHONPATH=src python -m bondpricer bench --out out/bench.json

clean:
	rm -rf out .pytest_cache .coverage
