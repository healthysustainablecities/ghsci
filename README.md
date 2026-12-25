# GHSCI — Global Healthy and Sustainable City Indicators

Open-source software for measuring and comparing spatial urban indicators of
healthy, sustainable cities, from open or custom data. It supports participation
in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)'
[1000 city challenge](https://www.healthysustainablecities.org/1000cities).

Point it at a city, give it a population raster and an OpenStreetMap extract, and
it builds a routable pedestrian network, samples origins across it, and computes
indicators — walkability, access to fresh food, public-transport service,
open space, population and intersection density — at sample-point, grid-cell and
whole-city scale, with the lineage to say where every number came from.

```
place name ──▶ region ──▶ population grid ──▶ OSM extract ──▶ street network
                                                    │              │
                                              destinations    sample points
                                                    └──────┬───────┘
                                                   169 indicators ──▶ maps + values
```

---

## Status

**Working full-stack application, in closed beta.** A FastAPI service with a
durable server-owned workflow (survives a closed tab, resumes after a restart), a
169-slug indicator catalog, and a SvelteKit frontend. The population,
OpenStreetMap, network, transit and accessibility pipelines run end to end — from
a place-name search to ingested map layers and computed indicators.

**Not built yet**, so you will not find them: scenario modelling and city-to-city
comparison.

Accounts are built ([ADR 0004](docs/adr/0004-multi-user-auth.md),
[`21_MULTI_USER.md`](docs/architecture/21_MULTI_USER.md)): sign-up by invitation,
password or Google/GitHub login, administrator TOTP, and private projects with
one owner each. They are off by default (`GHSCI_AUTH__MODE=disabled`): an
install then has one shared workspace, and anyone who can reach the server has
full access to every project on it. Turning them on is a cutover, not a setting
— see [docs/DEPLOY.md](docs/DEPLOY.md).

---

## Install

Full instructions, both routes, in **[INSTALL.md](INSTALL.md)**.

**From source** — the supported path, and what deployment and development assume.
Needs Python 3.12+ and a current Node LTS (CI builds with 24):

```bash
git clone https://github.com/healthysustainablecities/ghsci.git
cd ghsci
python3 -m venv .venv && source .venv/bin/activate
make install-dev
npm --prefix svelte ci         # `ci`, not `install` — see INSTALL.md
cp .env.example .env           # selects PostgreSQL; INSTALL.md says how to use DuckDB instead
make dev                       # http://localhost:5180
```

**With Docker** — a convenience for trying it without a Python and Node
toolchain. Not the deployed shape, and no TLS:

```bash
docker compose up --build      # http://localhost:8000
```

Either way, the landing page offers a built-in Las Palmas example: a real region,
fully configured and ready to run, so your first analysis needs no setup — open it
and press **Run analysis**. A few minutes later you have real indicator values. The
example ships configured, not computed; the numbers are yours to produce. A larger
city takes longer — budget up to 15 minutes.

For a server with HTTPS, systemd and atomic releases, see
**[docs/DEPLOY.md](docs/DEPLOY.md)**.

---

## How it is put together

One web-serving process. FastAPI serves both the API and the built SPA, so the
browser is same-origin: no CORS to configure, no proxy hop, no Node at runtime.

```
browser ──▶ uvicorn ──┬── /api/*  FastAPI
                      └── /*      the SvelteKit SPA (static files)
                            │
                            ├── global.sqlite      the control plane: projects, workflows, incidents
                            ├── global.duckdb      the layers manifest
                            └── projects/*.duckdb  one spatial database per project
```

Four ideas explain most of the code:

- **DuckDB-first, storage-abstracted.** Application code depends on repository
  interfaces, never on DuckDB SQL directly, which keeps PostgreSQL/PostGIS a
  live option. Only the adapter under `src/ghsci/storage/duckdb/` may import
  `duckdb`, and a lint rule enforces it.
- **Two configuration layers.** `DeploymentConfig` is the machine — env vars,
  storage paths, concurrency. `ProjectConfig` is the analysis — region, sources,
  indicators — and is snapshotted immutably at apply time so a result stays
  reproducible after someone edits the project.
- **Loaders in, indicators out.** Loaders bring external data to a canonical
  feature/observation model. Indicators are pure kernels over that model,
  registered by decorator, so adding one does not touch the pipeline.
- **Applies run in a subprocess.** The geospatial native stack is heavy and
  fragile; isolating it means a crash fails one run instead of the server.

The full architecture is 26 numbered documents in
[`docs/architecture/`](docs/architecture/), read in order.

---

## Documentation

| | |
|---|---|
| [INSTALL.md](INSTALL.md) | Both install routes, configuration, verification, troubleshooting |
| [docs/DEPLOY.md](docs/DEPLOY.md) | Server deployment: systemd, nginx, TLS, immutable releases, rollback, watchdog |
| [docs/architecture/](docs/architecture/) | How it works — 26 numbered documents, in order |
| [docs/architecture/CONFIGURATION_REFERENCE.md](docs/architecture/CONFIGURATION_REFERENCE.md) | Every configuration field, with type and default |
| [docs/architecture/LOADER_CONFIGURATION.md](docs/architecture/LOADER_CONFIGURATION.md) | Recipe-oriented cookbook for configuring data sources |
| [docs/architecture/08_INDICATOR_AUTHORING.md](docs/architecture/08_INDICATOR_AUTHORING.md) | Adding or changing an indicator |
| [docs/architecture/15_TESTING.md](docs/architecture/15_TESTING.md) | Test tiers and what belongs in each |
| [docs/architecture/23_VECTORIZED_LOADER_ARCHITECTURE.md](docs/architecture/23_VECTORIZED_LOADER_ARCHITECTURE.md) | Required 2026 architecture for performant vector loaders |
| [docs/adr/](docs/adr/) | Architecture decision records |
| [TESTING.md](TESTING.md) | What we ask of closed-beta evaluators (not the developer test guide) |
| [CHANGELOG.md](CHANGELOG.md) | One line per deployed build, keyed by `code_version` |

---

## Development

```bash
make help             # the common targets, with what they are for
make dev              # API + Vite dev server (fast inner loop)
make build            # build the SPA into svelte/build
make run              # built run, one process, http://localhost:8000
make stop             # stop the stack and any orphaned analysis workers
```

**Tests** — five tiers, run by cadence (see
[15_TESTING.md](docs/architecture/15_TESTING.md)):

```bash
make test-fast        # tiers 1-3 (~60s)  — every commit
make test-pre-merge   # + tier 4          — before merging
make test-all         # + tier 5          — nightly / release
```

**Quality gates** — both are mandatory in CI:

```bash
make lint             # ruff check + format check
make type-check       # mypy --strict
make generate-api     # regenerate openapi.json + the typed frontend client
```

Run `make generate-api` whenever the API surface changes: `openapi.json` is
committed, and the frontend's typed client is generated from it.

**Frontend** (SvelteKit, in `svelte/`): `npm run dev`, `npm run check`,
`npm run lint`, `npm run build`. The build is static files with no runtime
dependencies.

### Working practices

- **Tests ship with the code.** Tiers 1–3 are mandatory in the same PR as the
  feature; tiers 4–5 gate releases.
- **No backward-compatibility layer.** Legacy v0 code is deleted, not kept
  alongside. Where a metric can be computed the legacy or the modern way, that is
  a per-indicator parameter defaulted to the published methodology — not a
  separate indicator.
- **Ported algorithms, fresh structure.** Modules and contracts are written new;
  the algorithm content (OSM tag rules, accessibility maths, indicator formulas)
  comes from the predecessor project's published methodology.

---

## Reporting problems

Beta testers: **Help (?) → Report a problem** in the app, or **Report this
failure** on a failed analysis. Both open a report prefilled with the app version
and the ids needed to trace it. See [TESTING.md](TESTING.md) for what we are
asking of evaluators and [FEEDBACK.md](FEEDBACK.md) for how the feedback is used.

---

## License

MIT — see [LICENSE](LICENSE).
