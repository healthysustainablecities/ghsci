# Installing GHSCI

Two ways in. They are not equivalent, so pick deliberately:

| | **From source** (recommended) | **Docker** |
|---|---|---|
| Who it is for | Anyone running, deploying or developing GHSCI | Someone who wants a look without installing Python and Node |
| You need | Python 3.12+, Node (a current LTS), git | Docker only |
| Get | The whole toolchain — tests, linting, `make dev` hot reload | A running app |
| Analysis speed | Native | Comparable, as long as you keep the named volume — the data then lives inside Docker's Linux VM. A bind mount to a host path on macOS/Windows is what costs you |
| Supported for deployment | Yes — [`docs/DEPLOY.md`](docs/DEPLOY.md) is written against it | Not the deployed shape; no TLS, no nginx, no release/rollback |

**If you are unsure, use the source install.** It is the one the project tests,
deploys and documents. Docker exists as a convenience and is a second-class path.

---

## Option A — from source

### Prerequisites

- **Python 3.12 or newer.** `python3 --version`. Older versions are rejected by
  `pyproject.toml`, not merely untested.
- **Node** (a current LTS release), for the frontend build only. Nothing at
  runtime executes JavaScript.
- **git**.
- **Recommended: `osmium` from
  [osmium-tool](https://osmcode.org/osmium-tool/)** on `PATH`. Large regional
  OpenStreetMap extracts use it to prepare the buffered city PBF roughly 60x
  faster. Without it—or when less than 6 GiB of memory is available—the
  pipeline automatically uses the slower pyosmium fallback with the same
  downstream results.
- **Outbound internet.** DuckDB downloads its spatial extension on first run, and
  geocoding, population and OpenStreetMap fetches all reach public services. On a
  restricted network the API will not start — see [Troubleshooting](#troubleshooting).
- **Optional: [tippecanoe](https://github.com/felt/tippecanoe) 2.x** on `PATH`.
  Without it analysis is still correct; maps fall back to a slower dynamic-tile
  path instead of build-once PMTiles.

Roughly 1.2 GB of dependencies (800 MB Python, 350 MB Node) and 1–2 GB per
analysed city.

### Install

```bash
git clone https://github.com/healthysustainablecities/ghsci.git
cd ghsci

python3 -m venv .venv          # the Makefile expects it at .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
make install-dev               # the hash-locked pins CI installs, both extras

npm --prefix svelte ci         # ci, not install
cp .env.example .env
```

**Choose the database now.** The template selects PostgreSQL with PostGIS, at
`postgresql://127.0.0.1:5432/ghsci_local`. Without a PostgreSQL server the API does not
start: put a `#` before the `GHSCI_EDITION` and `GHSCI_STORAGE__DSN` lines of `.env`, and
GHSCI keeps its data in DuckDB files instead, with nothing else to install.

Use `npm ci`, not `npm install`. `install` re-solves the tree against *your* platform
and rewrites `svelte/package-lock.json` — on macOS it drops the Linux-only optional
deps the Docker build needs, which leaves your clone dirty (every run is then stamped
`<sha>-dirty`) and makes `docker compose up --build` fail on `npm ci`. `ci` installs
the lockfile exactly as committed, and is faster.

### Run it

```bash
make dev
```

This starts two processes — the API with auto-reload on `127.0.0.1:8000`, and the Vite
dev server on **http://localhost:5180**, which proxies `/api` to it. Open the URL it
prints. `Ctrl-C` stops both.

Both ports are pinned, and a clash on either fails before anything starts. Override the
API one with `make dev API_PORT=8010` if you must.

The two-process split is a development convenience: Vite is what gives you hot
reload. A *deployment* is one process (below).

### Or run the built app

One process, no Node, closest to how it is deployed:

```bash
make build     # compiles the SPA into svelte/build
make run       # uvicorn serves the API and the SPA together
```

Open **http://localhost:8000**.

`make build` is deliberately not a prerequisite of `make run` — a rebuild is
seconds of Vite you do not want on every restart. A forgotten build cannot pass
silently: `make run` sets `GHSCI_SERVER__SERVE_FRONTEND=true`, which turns a
missing build into a startup failure.

### Confirm it worked

See [Verifying the install](#verifying-the-install).

---

## Option B — Docker

A single image: uvicorn serving the API and the built SPA. There is no separate
web container, no database container and no reverse proxy — the deployed shape is
one process, and the image matches it.

```bash
git clone https://github.com/healthysustainablecities/ghsci.git
cd ghsci

docker compose up --build
```

Open **http://localhost:8000**. `docker compose down` stops it; the named volume
survives, so your projects are still there next time. Compose publishes the port
on `127.0.0.1` only — this machine, not your network; see
[Reaching it from another machine](#reaching-it-from-another-machine).

Without compose:

```bash
docker build -t ghsci .
docker run --rm -p 127.0.0.1:8000:8000 \
    -e GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true \
    -v ghsci-data:/data ghsci
```

The `-p` and `-e` go together. With sign-in off the API answers only requests
made on its own machine, and inside a container every request arrives from
Docker's network, so the `-e` is what lets your browser in; `127.0.0.1:` is what
keeps everyone else out. Drop the `-e` and you get a `403` saying so; drop the
`127.0.0.1:` and the whole API — the factory reset included — is open to your
network.

Compose and plain `docker run` are **not** interchangeable once you have data. Compose namespaces
everything by project (the directory name): its image is `ghsci-ghsci` and its volume
is `ghsci_ghsci-data`, while the commands above use `ghsci` and `ghsci-data`. Switching
between them looks like a wiped install — it is a different volume. Pick one and stay
on it, or pass `-v ghsci_ghsci-data:/data` to reuse compose's.

The first build takes several minutes, most of it downloading the geospatial
wheel stack. Rebuilds after a code change reuse that layer.

The result is **1.4 GB on disk**, about **310 MB to pull** (layers ship
compressed). Nearly all of it is the geospatial stack — pyarrow, scipy, DuckDB,
and the GDAL/GEOS/PROJ that `rasterio` and `pyogrio` bundle. The image already
drops the libraries' own test suites, `pip` and `setuptools`, so
`docker exec … pip install` does not work inside it; build a derived image
instead, as with tippecanoe below.

### What is deliberately not in the image

Both are fetched later, only if needed, rather than inflating every build:

- **The DuckDB spatial extension** (~70 MB on disk). DuckDB fetches it on first
  use and caches it under `/data`, so it is fetched once per volume — not once per
  container, and not again when you rebuild the image. The **first container start
  therefore needs internet**, and takes an extra few seconds.
- **tippecanoe.** Optional; maps use the slower dynamic-tile path without it. To
  add it, build a derived image:

  ```dockerfile
  FROM ghsci
  USER root
  RUN apt-get update && apt-get install -y --no-install-recommends \
          build-essential git libsqlite3-dev zlib1g-dev \
      && git clone --depth 1 --branch 2.79.0 https://github.com/felt/tippecanoe /t \
      && make -C /t -j"$(nproc)" && make -C /t install PREFIX=/usr/local \
      && rm -rf /t /var/lib/apt/lists/*
  USER ghsci
  ```

### Where your data lives

Everything persistent — databases, uploads, caches, lineage — is under `/data`.
`GHSCI_STORAGE__DATA_DIR` is the single knob: the database paths and cache
directory all derive from it.

Back up by copying the volume while no analysis is running.

**Use a named volume, not a bind mount.** Docker seeds a fresh named volume with
the image's ownership, so the non-root container user can write to it. A bind
mount keeps the *host* directory's ownership, and the container cannot write.
If you need a host path anyway, match the uid:

```bash
docker run --rm -p 127.0.0.1:8000:8000 \
    -e GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true \
    -v "$PWD/ghsci-data:/data" --user "$(id -u):$(id -g)" ghsci
```

### Configuring the container

Any `GHSCI_*` variable works as `-e` or in the compose `environment:` block —
the [configuration reference](docs/architecture/CONFIGURATION_REFERENCE.md) lists
them all. Two worth setting:

```bash
-e GHSCI_SERVER__ENABLE_DOCS=false      # if the host is reachable by anyone else
-e GHSCI_GEOCODING__USER_AGENT="ghsci/0.1 (you@your-real-domain.org)"
```

Mind the spelling: a bad *field* in a real section stops the container at
startup, but a bad *section* name is accepted and does nothing at all.

### What Docker does not give you

No TLS, no nginx, no immutable releases, no rollback, no watchdog. For a real
deployment use the source install plus [`docs/DEPLOY.md`](docs/DEPLOY.md), which
covers systemd, nginx, HTTPS and atomic release switching.

---

## Reaching it from another machine

Out of the box GHSCI answers only the machine it runs on: `make dev` and
`make run` listen on `127.0.0.1`, and compose publishes its port there. That is
deliberate. A local install has no accounts (`GHSCI_AUTH__MODE=disabled`), so
whoever reaches it can change and delete every project, and the admin page's
factory reset deletes everything. The API holds that line itself: with sign-in
off it refuses requests from other machines with a `403` that says what to do,
and it refuses a change that a browser sends on behalf of another website, so a
page you happen to open cannot press those buttons for you.

To use it from elsewhere, safest first:

1. **An SSH tunnel.** Nothing changes on the server. On the other machine run
   `ssh -N -L 8000:127.0.0.1:8000 you@the-server` and open
   http://localhost:8000 there; the request reaches the server on its own
   loopback, so it is answered.
2. **Accounts.** For anything shared beyond a handful of people, or reachable
   from the internet, deploy it: the source install plus
   [`docs/DEPLOY.md`](docs/DEPLOY.md) — HTTPS, sign-in, administrators with
   two-factor authentication.
3. **An open shared workspace, knowingly.** On a network where everyone who can
   reach the address may do everything above, factory reset included:
   - *Docker compose:* `GHSCI_PUBLISH_ADDRESS=0.0.0.0 docker compose up`, or
     one interface's address instead of `0.0.0.0`. The compose file already
     sets `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true`, because inside
     the container the API cannot tell your browser from your network; the
     publish address is the whole decision.
   - *Source:* add `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` and
     `GHSCI_SERVER__ENABLE_DOCS=false` to `.env`, then start the built app on
     every interface instead of `make run`:

     ```bash
     set -a; . ./.env; set +a
     GHSCI_SERVER__FRONTEND_DIR=svelte/build GHSCI_SERVER__SERVE_FRONTEND=true \
       .venv/bin/uvicorn ghsci.api:create_app_from_deployment --factory \
       --host 0.0.0.0 --port 8000
     ```

   The API logs a warning at every start while that setting is on.

---

## Configuration

Every setting has a working local default — configuring anything is optional for
a local run.

`make dev` and `make run` create `.env` from `.env.example` on first use. To do it
by hand:

```bash
cp .env.example .env
```

One namespace: `GHSCI_<section>__<field>` (note the **double** underscore between
section and field), read into `DeploymentConfig`.

| Variable | Does |
|---|---|
| `GHSCI_STORAGE__DATA_DIR` | The single storage location (default `./data`). Database paths and the cache directory derive from it. |
| `GHSCI_STORAGE__UPLOADS_DIR` | Sandbox root for user-supplied file paths. Required in production unless `GHSCI_STORAGE__ALLOW_UNRESTRICTED_UPLOADS=true`. |
| `GHSCI_GEOCODING__USER_AGENT` | Sent to Nominatim. Set a real contact for anything beyond occasional searching — placeholder addresses are blocked. |
| `GHSCI_SERVER__ENABLE_DOCS` | `/docs` and `/redoc`. Turn **off** on any reachable host: Swagger's "Try it out" issues real mutating requests, and the default deployment has no authentication. |
| `GHSCI_AUTH__MODE` | `disabled` (default), `bootstrap` or `enforced`. Multi-user authentication (`21_MULTI_USER.md`); a local install wants the default. Reaching `enforced` is a cutover, not a config change — see `docs/DEPLOY.md`. |
| `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS` | `false` (default): with sign-in off, answer only this machine. `true` serves other machines too, every one of them able to change and delete every project — see [Reaching it from another machine](#reaching-it-from-another-machine). Compose sets it, with a loopback-only port. |
| `GHSCI_SERVER__FRONTEND_DIR` | Where the built SPA is. `make run` sets it. |

A misspelled name is a startup failure that names it, so a typo
cannot quietly un-set a security knob: an unknown field (`GHSCI_STORAGE__DATA_DIRR`),
an unknown section (`GHSCI_LOG__LEVEL`, where the section is `logging`), or one
underscore where two belong (`GHSCI_AUTH_MODE`).

Full field-by-field reference:
[`docs/architecture/CONFIGURATION_REFERENCE.md`](docs/architecture/CONFIGURATION_REFERENCE.md).

---

## Verifying the install

1. **The API is alive.**

   ```bash
   curl http://localhost:8000/api/v1/health
   ```

   Expect `{"status":"ok","code_version":"..."}`. Use port 5180 under `make dev`.

2. **The database works.** `curl http://localhost:8000/api/v1/ready` — this one
   actually touches DuckDB. Expect `{"status":"ready","checks":{"db":"ok"}}`. A
   `503` here with a healthy `/health` means storage is busy or unavailable, not
   that the process is dead.

3. **The UI renders.** Open the app. You should get a welcome screen offering to
   explore the built-in Las Palmas example. If that renders, the whole thread —
   browser, SPA, API, DuckDB — works.

4. **The example opens.** Click into Las Palmas. It is seeded automatically, so
   every source is already configured and the project reads **Ready to run** —
   but it ships configured, not computed, so "Prepared data" and "Indicators"
   both say *Not run*. That is the expected state of a fresh install.

5. **The analysis runs.** Press **Run analysis** on Las Palmas. This is the real
   end-to-end check: it fetches the population grid and the OpenStreetMap
   extract, builds the network, and computes its indicators. On a recent
   laptop the example takes **a few minutes** from cold — roughly a minute and a
   half of data preparation, then a minute of indicators. A bigger region takes
   longer; up to 15 minutes is normal, not a hang.

   When it finishes, pick an indicator — "Population per square km" is a good
   first one — and you get a choropleth, a distribution, and CSV / GeoJSON
   export. That verifies the whole pipeline.

Steps 1–4 need no network beyond the DuckDB extension; step 5 fetches from public
data services. To go further, create a project for a city you know.

---

## Troubleshooting

**`make dev` refuses to start, naming port 5180 or 8000.** Both are pinned
deliberately so a clash fails loudly instead of drifting onto another project's dev
server — or, worse, leaving Vite up and proxying to whatever else holds 8000. Stop
whatever holds the port, or run `make stop` first; for the API port you can also pass
`make dev API_PORT=8010`.

**The API will not start, complaining about the DuckDB spatial extension.**
DuckDB downloads it on first run. On a restricted network, allow egress to
`extensions.duckdb.org`, or pre-seed it:

```bash
.venv/bin/python -c "import duckdb; duckdb.connect(':memory:').execute('INSTALL spatial')"
```

**The API will not start: `PermissionError: ... 'logs'`.** File lineage is written
under `GHSCI_LINEAGE__FILE_PATH`, which follows `GHSCI_STORAGE__DATA_DIR` unless you
set it explicitly — so this means the data directory is not writable. Fix the
permissions on it, or point `GHSCI_STORAGE__DATA_DIR` somewhere writable.

**Startup fails with a validation error naming a `GHSCI_` variable.** Unknown
variables are rejected, so this is usually a typo or a removed setting. Note the
delimiter is a **double** underscore, and the logging section is `GHSCI_LOGGING__*`
— `GHSCI_LOG__*` is not a valid prefix and is silently ignored.

**Analysis fails to start, or the database seems locked.** DuckDB allows one
writer per file, and an analysis worker holds that lock for its whole run. An
orphaned worker from a previous session keeps it:

```bash
make stop      # stops the dev/run stack and any orphaned workers
```

**Place search returns nothing, or 403.** Nominatim blocks placeholder contact
addresses. Set your own `GHSCI_GEOCODING__USER_AGENT` with a real address. The
public endpoint is also capped at one request per second.

**"Service unavailable" / 503 while someone else is working.** The API admits a
bounded number of concurrent database requests and rejects the rest immediately
rather than queueing them. Retry — nothing is lost.

**Maps are slow.** tippecanoe is probably not installed, so tiles are generated
dynamically instead of built once. See the prerequisites.

**`403` — "Sign-in is off, so this server answers only its own machine".** The
request came from another machine, and a local install answers only its own:
see [Reaching it from another machine](#reaching-it-from-another-machine). Under
Docker your own browser gets it too if the image was run without
`-e GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` — use the command in
[Option B](#option-b--docker), port flag included.

**Docker: the container exits immediately.** Check `docker compose logs`. The
usual cause is a `/data` permission problem from a bind mount — see
[Where your data lives](#where-your-data-lives).

---

## Uninstalling and resetting

**Delete all analysis data** (irreversible — every project, run and upload). Stop
the API first; it dry-runs without `--yes`:

```bash
make reset-data                       # shows what it would delete
make reset-data RESET_ARGS="--yes"    # actually deletes
```

The dry run exits non-zero on purpose — nothing was deleted, so it must not read as
success to a script. `make` reports that as an error; the listing above it is the
output you want.

**Remove a source install:** delete the clone. Nothing is installed outside it.

**Remove the Docker install:**

```bash
docker compose down -v       # -v also destroys the data volume
docker image rm ghsci-ghsci  # compose tags <project>-<service>; plain docker build -t ghsci gives you `ghsci`
```

---

## Next

- [`README.md`](README.md) — what GHSCI is and how it is put together
- [`docs/DEPLOY.md`](docs/DEPLOY.md) — running it on a server, with HTTPS
- [`docs/architecture/README.md`](docs/architecture/README.md) — how it works inside
- [`TESTING.md`](TESTING.md) — what we ask of closed-beta evaluators
