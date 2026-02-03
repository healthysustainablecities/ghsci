.PHONY: test-ci
.PHONY: test-performance

test-ci:
	pytest -q tests/api tests/contract

test-performance:
	pytest -q -m performance
