# GHSCI v2 test targets — see docs/architecture/15_TESTING.md
# Tier model: 1 (decorator) + 2 (unit) + 3 (contract) + 4 (integration)
# + 5 (e2e) + 6 (data-quality, runtime).

.PHONY: help shard-weights
.PHONY: test-decorator test-unit test-contract test-integration test-network test-e2e test-reports
.PHONY: test-fast test-pre-merge test-all test-scaling test-perf test-perf-compare test-perf-certify test-perf-certify-compare
.PHONY: lint type-check install-dev py shell build-previews reset-data rebaseline clean-test-schemas
.PHONY: build dev run stop mail-dev migration-checksums dump-openapi generate-api test-web-e2e check-api-port
.PHONY: network-deployment-preflight network-recovery-drill network-deployment-gate
.PHONY: migration-lint restore-drill restore-drill-plan backup-status

# Run every Python tool through the project venv (DuckDB 1.5.2+). Bare
# `pytest`/`ruff`/`mypy` may resolve to a different interpreter whose DuckDB
# renders a different system schema and fails the version-sensitive schema
# baseline. See docs/architecture/02_DATABASE_ARCHITECTURE.md.
# Local dev runs through the project venv (DuckDB 1.5.2+, not the framework
# python's older DuckDB). Overridable so CI — which `pip install`s into the
# runner's python, not a `.venv` — can run the same targets with `PY=python`.
PY ?= .venv/bin/python
# The import-linter console script next to $(PY); CI overrides it to the
# runner-installed `lint-imports` the same way it overrides PY (no .venv there).
LINT_IMPORTS ?= $(dir $(PY))lint-imports
# uv.lock is the one Python lock. CI (install-locked), release.sh and the
# Dockerfile each render it with its hashes (`uv export`) and install that with
# --require-hashes, so there is no second file to drift and Dependabot's uv
# ecosystem updates everything it needs to.
UV ?= uv
# The API port, pinned the way Vite's 5180 is (svelte/vite.config.ts strictPort).
API_PORT ?= 8000
PYTEST_ARGS ?=
PYTEST_PARALLEL ?= -n auto --dist=worksteal -p no:benchmark
# Per test, in the tiers CI gates on: a hung test fails by name after five
# minutes instead of running its job into timeout-minutes, which reports only
# "cancelled". The thread method, because a hang inside DuckDB or GEOS never
# returns to the interpreter for a signal to interrupt it. Under xdist it ends
# the worker, which xdist replaces, so the rest of the run goes on; serial runs
# print every thread's stack and stop. Each gate job's whole run takes four to
# eight minutes. Not on the deliberately long targets (scaling, perf, network),
# which their workflows time instead.
PYTEST_TIMEOUT ?= --timeout=300 --timeout-method=thread
# SKIP_SLOW=1 leaves out the tests marked `slow` (pyproject.toml), which only the
# nightly run takes. The every-push gate sets it; a bare `make test-e2e` runs all.
SLOW_FILTER = $(if $(SKIP_SLOW), and not slow,)
# SKIP_PIPELINE=1 leaves out the tests marked `pipeline` (pyproject.toml): the
# reference project and real feeds computed end to end. ci.yml sets it unless
# the change reaches the computation (scripts/ci_changes.py); nightly runs them.
PIPELINE_FILTER = $(if $(SKIP_PIPELINE), and not pipeline,)

help:
	@echo "GHSCI test targets (see docs/architecture/15_TESTING.md):"
	@echo ""
	@echo "  test-fast        Tier 1+2+3"
	@echo "  test-pre-merge   + Tier 4"
	@echo "  test-all         + Tier 5 (CI runs all five on every push, across its jobs)"
	@echo ""
	@echo "  test-decorator   Tier 1 only — decorator/sync validation"
	@echo "  test-unit        Tier 2 only — kernel-only unit tests"
	@echo "  test-contract    Tier 3 only — repository contract tests"
	@echo "  test-integration Tier 4 only — loader integration tests"
	@echo "  test-network     live upstream smoke tests (explicit / scheduled)"
	@echo "  test-reports     report PDFs against veraPDF (PDF/UA-1, PDF/A-2a)"
	@echo "  test-e2e         Tier 5 only — apply smoke / E2E"
	@echo "  test-perf        performance / benchmark tests"
	@echo "  test-web-e2e     frontend Playwright suite (local dev, or GHSCI_E2E_BASE_URL=https://... for a deployment)"
	@echo ""
	@echo "  lint             ruff + check formatting"
	@echo "  type-check       mypy"
	@echo "  build-previews   regenerate the checked-in template previews"
	@echo "  clean-test-schemas  drop the schemas killed test runs left in the Postgres test database"
	@echo "  network-deployment-gate  host capacity preflight + parent-death drill"
	@echo "  migration-lint   every destructive migration declared (rollback safety)"
	@echo "  restore-drill-plan  dry run of the restore drill: every step, nothing touched"
	@echo "  restore-drill    restore the latest off-host backup into scratch (root, on the box)"
	@echo "  backup-status    age of the newest backup of each kind, against its thresholds"
	@echo "  install-dev      pip install -e .[test]"
	@echo ""
	@echo "  py               run the project venv Python (REPL, or make py ARGS='-c ...')"
	@echo "  shell            open a subshell with the venv activated"
	@echo ""
	@echo "  build            build the SPA into svelte/build (prerequisite for run)"
	@echo "  dev              API (auto-reload) + Vite dev server (http://localhost:5180)"
	@echo "  run              built API serving the SPA too (http://localhost:8000)"
	@echo "  stop             kill the dev/run stack (uvicorn + vite) + orphaned workers"
	@echo "  mail-dev         loopback SMTP that captures invitations instead of sending them"

network-deployment-preflight:
	$(PY) -m ghsci.tools.network_deployment_gate preflight

network-recovery-drill:
	$(PY) -m ghsci.tools.network_deployment_gate recovery-drill

network-deployment-gate: network-deployment-preflight network-recovery-drill

# Rollback safety of both migration trees (docs/DEPLOY.md, "Writing migrations
# that roll back"). Fails on any destructive statement that neither declares
# itself in its migration's header nor is history listed in
# deploy/migration-lint-baseline.txt. Standard library only.
migration-lint:
	$(PY) deploy/migration_lint.py check

# The restore drill (deploy/restore_drill.py). The plan is a dry run that
# needs nothing but a backup.env; the drill itself restores the newest
# off-host backup into a scratch cluster and must run as root on the box:
#   sudo make restore-drill PY=python3
# DRILL_ARGS passes options through (e.g. --keep-scratch, --scratch-dir DIR).
DRILL_ARGS ?=
restore-drill-plan:
	$(PY) deploy/restore_drill.py plan $(DRILL_ARGS)

restore-drill:
	$(PY) deploy/restore_drill.py run $(DRILL_ARGS)

backup-status:
	$(PY) deploy/backup_config.py status

# --- per-tier targets -------------------------------------------------------

test-decorator:
	$(PY) -m pytest -q -p no:benchmark $(PYTEST_TIMEOUT) -m decorator tests/decorator $(PYTEST_ARGS)

# xdist parallelizes across cores, amortizing the per-test ephemeral-DuckDB
# setup. Work stealing matters because native geospatial tests have a much
# longer tail than pure unit tests; the default scheduler left one worker
# processing raster cases after the other had gone idle. Each test still gets
# a unique tmp_path and workers are separate processes, so temp-file backends
# and module-global registries remain isolated. The benchmark plugin is loaded
# only by test-perf: loading it under xdist emits warnings and adds no coverage.
# test-decorator stays serial because it is too small to beat worker startup.
test-unit:
	$(PY) -m pytest -q $(PYTEST_PARALLEL) $(PYTEST_TIMEOUT) -m "unit$(PIPELINE_FILTER)" tests/unit $(PYTEST_ARGS)

test-contract:
	$(PY) -m pytest -q $(PYTEST_PARALLEL) $(PYTEST_TIMEOUT) -m "contract and not scaling$(PIPELINE_FILTER)" tests/contract $(PYTEST_ARGS)

# Write-path scaling contracts: minutes each, so not on every push — indicator-cert.yml
# runs them nightly and by hand.
test-scaling:
	$(PY) -m pytest -q -m scaling tests/contract $(PYTEST_ARGS)

test-integration:
	$(PY) -m pytest -q $(PYTEST_PARALLEL) $(PYTEST_TIMEOUT) -m "integration and not network$(SLOW_FILTER)$(PIPELINE_FILTER)" tests/integration $(PYTEST_ARGS)

# Live upstream availability is not a deterministic code-correctness gate. Keep
# it explicit and serial to avoid multiplying large downloads or load against
# public providers; the scheduled network workflow exercises it independently.
# Named files, not every `network` test: the others validate the heat and green
# methods on seven cities, take over an hour, and are run by hand
# (GHSCI_NET_TESTS=1 pytest <file>). The signal method, unlike the gates' thread one,
# lets the other providers still be checked after one hangs.
test-network:
	GHSCI_NET_TESTS=1 $(PY) -m pytest -q -p no:benchmark --timeout=300 --timeout-method=signal \
		tests/integration/test_osm_auto_fetch.py \
		tests/integration/test_population_fetch_integration.py \
		tests/integration/test_report_basemap_live.py $(PYTEST_ARGS)

test-e2e:
	$(PY) -m pytest -q $(PYTEST_PARALLEL) $(PYTEST_TIMEOUT) -m "e2e$(SLOW_FILTER)$(PIPELINE_FILTER)" tests/e2e $(PYTEST_ARGS)

# Tiers 4 and 5 in one session, for CI, so their workers share one queue. CI runs
# it in four shards (GHSCI_TEST_SHARD=i/n, tests/conftest.py).
test-integration-e2e:
	$(PY) -m pytest -q $(PYTEST_PARALLEL) $(PYTEST_TIMEOUT) -m "(e2e or integration) and not network$(SLOW_FILTER)$(PIPELINE_FILTER)" tests/e2e tests/integration $(PYTEST_ARGS)

# GHSCI_TEST_SHARD splits files by their seconds in tests/shard_weights.json.
# Refresh it from a green CI run when the shards drift apart:
#   make shard-weights RUN=<run id>   (gh run list --workflow ci.yml)
shard-weights:
	@test -n "$(RUN)" || { echo "usage: make shard-weights RUN=<ci run id>"; exit 2; }
	rm -rf .shard-times
	gh run download $(RUN) --pattern 'shard-times-*' --dir .shard-times
	$(PY) scripts/shard_weights.py .shard-times tests/shard_weights.json
	rm -rf .shard-times

test-perf:
	@mkdir -p reports/benchmarks
	$(PY) -m pytest -q -m performance tests/perf \
	  --benchmark-only \
	  --benchmark-columns=min,median,mean,stddev,rounds \
	  --benchmark-sort=mean \
	  --benchmark-json=reports/benchmarks/$(shell date +%Y%m%d_%H%M%S).json

# Compare any two committed benchmark JSON files. Usage:
#   make test-perf-compare A=reports/benchmarks/20260101.json B=reports/benchmarks/20260201.json
test-perf-compare:
	$(PY) -m pytest_benchmark compare $(A) $(B)

# Production-shaped execution-class certification.  The fixture is reusable so
# BASELINE and CANDIDATE must run against identical canonical UUIDs and rows.
# Start small locally; a scheduled runner sets CERT_SCALE=melbourne.
CERT_SCALE ?= small
CERT_DIR ?= reports/certification
# duckdb (default) certifies the embedded edition against a fixture file;
# postgres certifies the server edition against a fixture SCHEMA in the
# cluster named by GHSCI_TEST_POSTGRES_DSN (ADR 0007 invariant 5: each
# edition carries its own certification).
CERT_BACKEND ?= duckdb
ifeq ($(CERT_BACKEND),postgres)
CERT_FIXTURE ?= $(CERT_DIR)/$(CERT_SCALE)_pg
else
CERT_FIXTURE ?= $(CERT_DIR)/$(CERT_SCALE).duckdb
endif
# The slug is part of the output name: the mean and weighted classes are
# different certificates and collided on one filename without it.
CERT_SLUG ?= local_walkability
CERT_OUTPUT ?= $(CERT_DIR)/$(CERT_SCALE)-$(CERT_BACKEND)-$(CERT_SLUG)-$(shell git rev-parse --short HEAD).json
CERT_TRIALS ?= 3
# improvement: certify one optimization (demands the class speedup; the SAME
# commit fails, by design).  regression: gate an unrelated change (parity
# passes, a slowdown does not).  CI wants regression.
CERT_MODE ?= regression

test-perf-certify:
	@mkdir -p $(CERT_DIR)
	@test -f $(CERT_FIXTURE)$(if $(filter postgres,$(CERT_BACKEND)),.manifest.json) || $(PY) -m tests.perf.certify_indicator_execution prepare --backend $(CERT_BACKEND) --scale $(CERT_SCALE) --fixture $(CERT_FIXTURE)
	$(PY) -m tests.perf.certify_indicator_execution run --fixture $(CERT_FIXTURE) --output $(CERT_OUTPUT) --trials $(CERT_TRIALS) --indicator-slug $(CERT_SLUG)

test-perf-certify-compare:
	$(PY) -m tests.perf.certify_indicator_execution compare $(BASELINE) $(CANDIDATE) --mode $(CERT_MODE)

# --- cadence targets --------------------------------------------------------

# Every commit locally: tier 1+2+3. CI runs the independent unit and contract
# gates concurrently and targets a sub-10-minute critical path.
test-fast: test-decorator test-unit test-contract

# Pre-merge: + tier 4, ≤ 15 min.
test-pre-merge: test-fast test-integration

# Nightly / release: + tier 5, ≤ 30 min.
test-all: test-pre-merge test-e2e

# --- quality gates ----------------------------------------------------------

lint:
	@# Every Python tree, not only the package and its tests: scripts/, bench/ and
	@# deploy/ carry Python that CI runs too.
	$(PY) -m ruff check src tests scripts bench deploy
	$(PY) -m ruff format --check src tests scripts bench deploy
	@# The import-layering contracts ([tool.importlinter] in pyproject.toml):
	@# nothing below the delivery layer imports ghsci.api, and storage never
	@# imports the workflow engine.
	$(LINT_IMPORTS)
	@# A preview that outlived the template it depicts looks exactly like a
	@# fresh one, so the build says so instead of the reader having to notice.
	$(PY) -m ghsci.templates.build_preview --check
	$(MAKE) lock-check

# uv.lock must match pyproject (no forgotten `uv lock`). Every installer renders
# uv.lock itself, so this one check covers the release, CI and the image.
.PHONY: lock-check
lock-check:
	$(UV) lock --check

# Every lock against known vulnerabilities, with expiring exceptions in
# .github/vulnerability-allowlist.toml (scripts/audit_dependencies.py). Not part
# of `make lint`: it needs PyPI's advisory feed, and a new advisory turns it red
# on a commit that changed nothing.
.PHONY: audit
audit:
	$(PY) scripts/audit_dependencies.py

type-check:
	@# Both trees: an overlay excluded from the type gate is an adapter whose
	@# conformance to the ports is never checked, which is the one thing the
	@# gate exists to prove (ADR 0007).
	$(PY) -m mypy src/ghsci src/ghsci_server

install-dev:
	@# The pins CI installs (.github/actions/install-locked): uv from the
	@# hash-checked build requirements, then uv.lock rendered with its hashes and
	@# both extras. A plain `pip install -e .[test]` re-resolved the tree and left
	@# out the server extra, so `make type-check` failed locally on psycopg.
	$(PY) -m pip install --quiet --require-hashes -r build-requirements.lock.txt
	@mkdir -p .tmp
	$(PY) -m uv export --locked --quiet --format requirements.txt --no-emit-project \
		--no-dev --extra server --extra test -o .tmp/requirements-dev.lock.txt
	$(PY) -m uv pip install --python $(PY) --quiet --require-hashes \
		-r .tmp/requirements-dev.lock.txt
	$(PY) -m uv pip install --python $(PY) --quiet --no-deps --no-build-isolation -e .

# Access the project venv's interpreter directly (DuckDB 1.5.2+, pandas 3.0+) —
# avoids the framework `python`/`pip` your shell resolves to by default.
#   make py                           # REPL
#   make py ARGS="-c 'import duckdb'"  # run a one-off
py:
	@$(PY) $(ARGS)

# Open an interactive subshell with the venv activated (python/pip = the venv's).
shell:
	@. .venv/bin/activate && exec $${SHELL:-bash}

# Regenerate the checked-in template previews (`make lint` runs the --check).
# The built-in example fixture needs no target: the API reconciles it to the
# code on every start.
build-previews:
	@$(PY) -m ghsci.templates.build_preview

# Weekly closed-beta report over the SQLite control plane (see FEEDBACK.md).
# Read-only and WAL-safe, so it runs against a live instance:
#   make beta-report BETA_ARGS="--data-dir /opt/ghsci/data"
beta-report:
	@$(PY) -m scripts.beta_report $(BETA_ARGS)

# Reconcile a local database with a migration baseline you EDITED — the normal
# way to change schema before release, and what otherwise refuses to open with
# `MigrationChecksumMismatch`. Reports by default; changes nothing without
# --apply, and REFUSES outright rather than rebuild a table that holds rows:
#   make rebaseline REBASELINE_ARGS="--apply"
# A table with data in it means a real numbered migration, or `reset-data`.
rebaseline:
	@$(PY) -m ghsci.storage.sqlite.rebaseline $(REBASELINE_ARGS)

# Drop the Postgres schemas a KILLED test run left behind: its teardown never ran,
# and four schemas per test stay until something removes them. Every run already
# does this once at the start; this is for doing it by hand. Touches only the
# names the fixtures generate, and nothing while another connection is open on the
# test database.
clean-test-schemas:
	@$(PY) -m tests._support.schema_sweep

# Offline PHYSICAL reset — delete ALL persisted storage (global DB file, project
# DBs, artifacts, downloads, scratch, staging, uploads, lineage) while the API +
# workers are STOPPED. Irreversible. Dry-runs without args; pass --yes to proceed:
#   make reset-data RESET_ARGS="--yes"
reset-data:
	@$(PY) scripts/reset_data.py $(RESET_ARGS)

# --- run / deploy (vertical-slice walking skeleton) -------------------------
# Prereqs: an active venv (`pip install -e .`) and Node on PATH.
# `dev`/`run` create .env from the template on first run, load it, ensure the
# data dirs exist, run the processes, and stop them together on Ctrl-C.

# First-run bootstrap: a local .env from the committed template.
.env:
	@cp .env.example .env && echo "Created .env from .env.example — edit as needed."

# Refuse to start when the API port is taken, mirroring Vite's strictPort on 5180.
# Without this, `dev` half-starts: uvicorn dies with EADDRINUSE while Vite comes up
# regardless, so you get a UI whose every request fails and a `make dev` that still
# looks healthy. Probes 127.0.0.1 specifically — the address uvicorn binds and the
# proxy targets — so an unrelated IPv6-only listener on the port is not a false alarm.
check-api-port:
	@$(PY) -c "import socket,sys; s=socket.socket(); sys.exit('port $(API_PORT) is already in use. Stop it, or run: make stop') if s.connect_ex(('127.0.0.1',$(API_PORT)))==0 else s.close()"

# Build the SPA into svelte/build — what `run` serves. Kept separate from `run`
# rather than made a prerequisite: a rebuild is seconds of Vite you don't want on
# every restart, and `run` already fails loudly on a missing build
# (GHSCI_SERVER__SERVE_FRONTEND=true), so a forgotten build cannot pass silently.
build:
	npm --prefix svelte run build

# Fast dev inner loop: API (auto-reload) + Vite dev server (proxies /api). No
# build needed — open the Vite URL it prints (http://localhost:5180; the port is
# pinned with strictPort in svelte/vite.config.ts so a clash fails loudly rather
# than drifting to another project's dev server). The API reloads on a change to
# src/, and waits for a running analysis first (scripts/dev_api.py): a `git pull`
# under a plain `uvicorn --reload` ended the run.
dev: .env check-api-port
	@set -a; . ./.env; set +a; \
	mkdir -p "$${GHSCI_STORAGE__DATA_DIR:-./data}" "$${GHSCI_STORAGE__UPLOADS_DIR:-./data/uploads}"; \
	trap 'kill 0' EXIT; trap 'exit 0' INT TERM; \
	$(PY) scripts/dev_api.py --port $(API_PORT) & \
	npm --prefix svelte run dev & \
	wait

# Built run: ONE process. FastAPI serves the built SPA as well as the API, so
# there is no Node server and no proxy hop. Run `make build` first, then open
# http://localhost:8000.
#
# SERVE_FRONTEND=true makes a missing or unbuilt frontend a startup failure
# rather than a healthy API with no UI — which is what you want from a target
# whose entire purpose is to serve the UI.
run: .env check-api-port
	@set -a; . ./.env; set +a; \
	mkdir -p "$${GHSCI_STORAGE__DATA_DIR:-./data}" "$${GHSCI_STORAGE__UPLOADS_DIR:-./data/uploads}"; \
	trap 'kill 0' EXIT; trap 'exit 0' INT TERM; \
	GHSCI_SERVER__FRONTEND_DIR=svelte/build GHSCI_SERVER__SERVE_FRONTEND=true \
	$(PY) -m uvicorn ghsci.api:create_app_from_deployment --factory --host 127.0.0.1 --port $(API_PORT) & \
	wait

# Stop a running dev/run stack AND any orphaned apply workers (which otherwise
# keep the per-project DuckDB write lock and block the next start). Killing uvicorn
# is usually enough — each worker watches its parent and self-exits — but nuke any
# straggler too. The worker pattern is ANCHORED to the real `-m …worker`
# invocation (cmdline ends with the module): a bare `ghsci.orchestration.worker`
# substring would also match this very recipe / shells that merely mention it.
stop:
	@pkill -f 'ghsci\.orchestration\.worker$$' 2>/dev/null || true
	@pkill -f 'uvicorn ghsci.api' 2>/dev/null || true
	@pkill -f 'scripts/dev_api\.py' 2>/dev/null || true
	@pkill -f 'svelte/node_modules/.bin/vite' 2>/dev/null || true
	@pkill -f 'aiosmtpd -n -l localhost' 2>/dev/null || true
	@pkill -x mailpit 2>/dev/null || true
	@echo "Stopped ghsci dev stack + apply workers."

# A loopback SMTP server that CAPTURES what it receives instead of relaying it.
# Run it in its own terminal alongside `make dev` whenever GHSCI_MAIL__MODE=smtp
# is set locally, or every invitation records `failed` — which is honest, and
# not what you want while testing.
#
# Mailpit when it is installed (`brew install mailpit`): its defaults are the
# 1025 this expects, and its web inbox on :8025 renders the message with the
# invite link clickable — which matters, because the token lives in the URL
# FRAGMENT and copying it out of a terminal is easy to get wrong.
#
# aiosmtpd otherwise: no install beyond pip, prints to stdout. Deliberately NOT
# in [test] — nothing in the suite needs it (the unit tests inject a fake
# transport), and a dev convenience is a poor reason to put a package in
# everybody's install. -u so messages appear as they land.
#
# Neither sends anything anywhere. Real delivery needs a real relay AND an
# HTTPS public_base_url (auth/deployment_security.py): an invitation link is a
# credential, so it is never emailed over plain HTTP.
mail-dev:
	@if command -v mailpit >/dev/null 2>&1; then \
		echo "mailpit: SMTP on :1025, inbox at http://localhost:8025"; \
		exec mailpit; \
	elif .venv/bin/python -c 'import aiosmtpd' 2>/dev/null; then \
		exec .venv/bin/python -u -m aiosmtpd -n -l localhost:1025; \
	else \
		echo "Install one: brew install mailpit   (or) .venv/bin/pip install aiosmtpd"; \
		exit 1; \
	fi

# Independent validation of the routing engine (tests/validation): answers
# derived by hand, an independent shortest-path implementation, and — only when
# the optional `validation` extra and a JDK that can load R5 are both present —
# a third-party engine. The third-party tier SKIPS with its reason otherwise,
# so this target is meaningful on a community install with no Java at all.
test-validation:
	$(PY) -m pytest tests/validation -m validation

# The report PDFs in every language whose fonts ship, against veraPDF for the
# two standards they claim, PDF/UA-1 and PDF/A-2a (tests/reports). Needs Java
# and veraPDF ($$VERAPDF or `verapdf` on PATH): CI's `python` job installs it;
# locally, `brew install verapdf`.
test-reports:
	$(PY) -m pytest -q $(PYTEST_TIMEOUT) -m reports tests/reports $(PYTEST_ARGS)

# Record NEW migrations into every series' CHECKSUMS.txt. Append-only: the
# recorder refuses to restamp an edited row or drop a recorded one — that
# refusal is the point (tests/unit/storage/test_migration_checksums.py). The
# old inline regenerator rewrote the whole manifest from the files, which made
# edit-and-restamp a one-command bypass; #293 used exactly that.
migration-checksums:
	@$(PY) scripts/record_migration_checksums.py

# Dump the OpenAPI contract to ./openapi.json (no server; reproducible).
# The canonical ENFORCED surface (21_MULTI_USER.md §4.0): auth routes are
# conditionally mounted, so the published schema comes from the hermetic
# documentation app, never from whatever mode the developer's env is in.
# Python opens the file only once the schema is built, so a failure leaves the
# committed contract as it was (a shell `> openapi.json` empties it first).
dump-openapi:
	$(PY) -c "import json,pathlib; from ghsci.api.docs_app import build_documentation_app; pathlib.Path('openapi.json').write_text(json.dumps(build_documentation_app().openapi(), indent=2)+chr(10))"

# Regenerate the committed contract + the frontend typed client from it.
generate-api: dump-openapi
	npm --prefix svelte run generate:api

test-web-e2e:
	@# Live frontend tier (docs/architecture/18_FRONTEND_ARCHITECTURE.md). Needs the
	@# API and one analysed project; missing release evidence is a failure.
	npm --prefix svelte run test:e2e:live
