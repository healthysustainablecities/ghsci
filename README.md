# Global Healthy and Sustainable City Indicators (GHSCI)

An open-source tool for measuring, monitoring, and reporting on policy and spatial urban indicators for healthy, sustainable cities worldwide using open or custom data. Designed to support participation in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)' [1000 city challenge](https://www.healthysustainablecities.org/1000cities).

The software supports comparisons within- and between-cities and across time, benchmarking, analysis and monitoring of local policies, tracking progress, and informing interventions toward healthy, equitable and sustainable cities. It generates resources including maps, figures, and reports in multiple languages so they can be made accessible to local communities and stakeholders as evidence to advocate for change.

## Status: v2 rebuild

This is the **2025+ v2 rebuild** of the GHSCI tool. The legacy v0 codebase has been deleted (find it in the git history of the [legacy repo](https://github.com/healthysustainablecities/global-indicators), or via `git log --before=2026-01-01`).

The v2 implementation is a **working full-stack application**: a FastAPI service with a durable orchestrator (SSE progress streams, lineage emission, cancellation/resume), a complete indicator catalog, and a SvelteKit frontend. The population, OpenStreetMap network, grid, GTFS transit, and accessibility pipelines run end-to-end — from a place-name search to ingested map layers and computed indicators.

## Architecture (read first)

The full target architecture is in [`docs/architecture/`](docs/architecture/) — 20 numbered documents read in order. Start with [`docs/architecture/README.md`](docs/architecture/README.md). [`CLAUDE.md`](CLAUDE.md) is a quick orientation to the codebase.

## Prerequisites

- **Python 3.12+**
- **DuckDB ≥ 1.1** with the spatial extension (auto-installed at runtime)
- **Node.js 20+** (for the SvelteKit frontend)

## Quick start

GHSCI runs as **two processes**: the FastAPI **API** (uvicorn) and the SvelteKit **web** UI. The web server is the single public origin and proxies `/api` to the API, so there is no CORS to configure and no Docker.

```bash
# Clone
git clone https://github.com/healthysustainablecities/ghsci.git
cd ghsci

# Python venv (the Makefile expects it at .venv)
python -m venv .venv
source .venv/bin/activate
make install-dev          # = pip install -e .[test]

# Frontend deps
npm --prefix svelte install

# Run the dev stack: API (auto-reload) + Vite dev server (proxies /api).
# First run creates .env from .env.example; edit it if you need to.
make dev
```

Open the Vite URL it prints (**http://localhost:5173**). If the landing page renders, search for a city and you have a working install. `Ctrl-C` stops both processes; `make stop` clears any orphaned apply workers.

For a built single-origin run and remote/HTTPS deployment (systemd, TLS), see **[`docs/DEPLOY.md`](docs/DEPLOY.md)**.

## Configuration

Copy and edit the environment template (`make dev`/`make run` create it for you on first run):

```bash
cp .env.example .env
```

Everything has a working local default — `.env` is optional for a local run. The two namespaces:

- `GHSCI_*` → the backend/API (`DeploymentConfig`; `GHSCI_<section>__<field>`). `GHSCI_STORAGE__DATA_DIR` (default `./data`) is the single storage location — DuckDB paths and the upload sandbox derive from it.
- bare vars (`PORT`, `ORIGIN`, …) → the web server.

For heavier geocoding set your own Nominatim `User-Agent` with a real contact — see the comments in `.env.example`.

## Common commands

```bash
make help             # list test & quality targets
make dev              # API + Vite dev server (fast inner loop)
make run              # built single-origin run (cd svelte && npm run build first)
make stop             # stop the dev/run stack + orphaned apply workers
```

### Tests (see [`docs/architecture/15_TESTING.md`](docs/architecture/15_TESTING.md))

```bash
make test-fast        # Tier 1+2+3 (~60 s)   — every-commit cadence
make test-pre-merge   # + Tier 4             — pre-merge cadence
make test-all         # + Tier 5             — nightly / release cadence
make test-parity      # Las Palmas legacy-v0 parity (needs the global-indicators checkout)

# Per-tier: make test-decorator | test-unit | test-contract | test-integration | test-e2e
```

### Quality gates

```bash
make lint             # ruff check + ruff format --check
make type-check       # mypy --strict
make generate-api     # regenerate openapi.json + the typed frontend client after API changes
```

### Frontend (SvelteKit, in `svelte/`)

```bash
cd svelte
npm install
npm run dev           # vite dev server
npm run check         # svelte-check (typecheck)
npm run lint          # prettier --check + eslint
npm run build
```

## Implementation posture

1. **Greenfield structure, ported algorithms.** Modules and contracts are written fresh; algorithm content (OSM tag rules, accessibility math, indicator formulas) is ported from the legacy reference and validated against it (see `tests/parity/`).
2. **No parallel-run / no backward compatibility.** The legacy v0 code has been deleted; there is no fallback path. The indicator catalog is one unified set — where a metric can be computed the legacy or the modern way, that choice is a per-slug parameter (defaulted to the published methodology), not a separate slug.
3. **Tests with the code, not after.** Tier 1+2+3 are mandatory in the same PR as features; Tier 4+5 gate releases.
4. **DuckDB-first, storage-abstracted.** Application code depends on repository interfaces, never on DuckDB SQL directly, keeping PostgreSQL/PostGIS as a forward constraint.

## Reference

- Legacy v0 reference: <https://github.com/healthysustainablecities/global-indicators>
- Architecture: [`docs/architecture/`](docs/architecture/)
- Deployment: [`docs/DEPLOY.md`](docs/DEPLOY.md)

## License

See [LICENSE](LICENSE).
