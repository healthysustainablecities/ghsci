# Global Healthy and Sustainable City Indicators (GHSCI)

An open-source tool for measuring, monitoring, and reporting on policy and spatial urban indicators for healthy, sustainable cities worldwide using open or custom data. Designed to support participation in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)' [1000 city challenge](https://www.healthysustainablecities.org/1000cities).

The software supports comparisons within- and between-cities and across time, benchmarking, analysis and monitoring of local policies, tracking progress, and informing interventions toward healthy, equitable and sustainable cities. It generates resources including maps, figures, and reports in multiple languages so they can be made accessible to local communities and stakeholders as evidence to advocate for change.

## Status: v2 rebuild in progress

The legacy v0 codebase has been deleted. The repo is currently at **Milestone 0** of the v2 implementation roadmap — only test infrastructure, repository-port stubs, and the architecture documentation set are in place. **There is no working API or frontend yet.** M1 onward rebuilds them per the architecture contracts.

If you are looking for the legacy version, check the git history (`git log --before=2026-01-01`).

## Read this first

The full target architecture is in [`docs/architecture/`](docs/architecture/) — 21 numbered documents read in order. Start with [`docs/architecture/README.md`](docs/architecture/README.md).

The detailed implementation roadmap (14 milestones with runnable acceptance checks) is in `~/.claude/plans/foamy-bubbling-whisper.md`.

Quick orientation in [`CLAUDE.md`](CLAUDE.md).

## Prerequisites

- **Python 3.12+**
- **DuckDB ≥ 1.1** (with the spatial extension; auto-installed at runtime)
- **Node.js 18+** (for the SvelteKit frontend toolchain — frontend buildout in M11)

## Installation (M0)

```bash
# Clone
git clone https://github.com/healthysustainablecities/ghsci.git
cd ghsci

# Python venv
python -m venv venv
source venv/bin/activate

# Install in editable mode with test extras (ruff + mypy + pytest-asyncio)
make install-dev   # = pip install -e .[test]
```

## Common commands

### Backend (Python)

```bash
make help             # list every target

# Tests — see docs/architecture/15_TESTING.md
make test-fast        # Tier 1+2+3 (~60 s)        — every-commit cadence
make test-pre-merge   # + Tier 4 (~15 min)        — pre-merge cadence
make test-all         # + Tier 5 (~30 min)        — nightly / release cadence

# Per-tier:
make test-decorator   # Tier 1 — decorator/sync validation
make test-unit        # Tier 2 — kernel-only unit tests
make test-contract    # Tier 3 — repository contract tests (memory + duckdb)
make test-integration # Tier 4 — loader integration tests
make test-e2e         # Tier 5 — apply smoke / E2E

# Quality gates:
make lint             # ruff check + ruff format --check
make type-check       # mypy --strict
```

There is **no `run-api.sh`** — the FastAPI server lands in M1+. Until then this is a Python library + test harness, not a runnable service.

### Frontend (SvelteKit, in `svelte/`)

`svelte/src/` is a placeholder until M11 (frontend buildout). The toolchain stays alive so M11 has a working `npm run dev` to build on.

```bash
./run-frontend.sh    # = cd svelte && npm run dev (after `npm install`)

# or directly:
cd svelte
npm install
npm run dev          # vite dev server; serves the M0 placeholder
npm run check        # svelte-check (typecheck)
npm run lint         # prettier --check + eslint
npm run build
```

## Implementation posture

1. **Greenfield structure, ported algorithms.** Modules and contracts are written fresh; algorithm content (OSM tag rules, accessibility math, indicator formulas) is ported from legacy git history at milestone-time, not before.
2. **No parallel-run / no backward compatibility.** The legacy v0 code has been deleted. There is no fallback path.
3. **Tests with the code, not after.** Tier 1+2+3 mandatory in same PR as features. Tier 4+5 gate releases.
4. **Per-milestone legacy audit.** Every milestone begins with a "what does the legacy reference repo carry that this milestone must capture?" pass.

## Reference

- Legacy v0 reference: <https://github.com/global-healthy-liveable-cities/global-indicators>
- Software-planning notes: <https://github.com/healthysustainablecities/ghsci-software-planning>
- Architecture: [`docs/architecture/`](docs/architecture/)
- Implementation roadmap: `~/.claude/plans/foamy-bubbling-whisper.md`

## License

See [LICENSE](LICENSE).
