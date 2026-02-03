.PHONY: test-ci
.PHONY: test-smoke
.PHONY: test-performance

test-ci:
	pytest -q tests/api tests/contract

test-smoke:
	pytest -q tests/api/test_status.py tests/api/test_settings.py

test-performance:
	pytest -q -m performance
