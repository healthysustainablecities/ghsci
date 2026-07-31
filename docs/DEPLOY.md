# Deploying GHSCI

GHSCI runs as **two processes**: the **API** (FastAPI/uvicorn) and the **web**
UI (SvelteKit, adapter-node). The web server is the single public origin — it
**proxies `/api` to the API** (`svelte/src/hooks.server.ts`), so there is no CORS
and no extra reverse proxy to run locally. No Docker.

```
browser ─▶ node (SvelteKit, :3000)
              ├── /api/* ─▶ proxied to uvicorn (127.0.0.1:8000)
              └── /*     ─▶ served by SvelteKit
            api persists DuckDB + uploads under GHSCI_STORAGE__DATA_DIR (./data)
```

## Prerequisites

- Python venv with the package installed: `python -m venv .venv && . .venv/bin/activate && pip install -e .`
- Node 22+ (`node`, `npm` on PATH).
- Tippecanoe 2.x (`tippecanoe` on PATH) for build-once PMTiles. If it is absent,
  applies remain correct but log a warning and maps use the slower dynamic-MVT
  fallback.
- `cp .env.example .env` and edit (storage paths, geocoding User-Agent).

## Dev inner loop (fast iteration)

No build needed — Vite proxies `/api` to the API:

```bash
make dev          # API (auto-reload) + Vite dev server
```

Open the Vite URL it prints (http://localhost:5173). Ctrl-C stops both.

## Built run (local)

```bash
cd svelte && npm ci && npm run build && cd ..
make run          # uvicorn + node server (reads .env)
```

Open **http://localhost:3000**. The landing page calls `GET /api/v1/catalog/enums`
through the node proxy — if it renders the enum groups, the whole thread works.
Ctrl-C stops both.

## Remote (same two processes, with HTTPS)

On a Linux VM: clone the repo, create the venv, `npm ci && npm run build`, copy
`.env`, set `ORIGIN=https://your.domain.org` (and `API_INTERNAL_URL` only if the
API runs elsewhere). Run the two processes under **systemd** so they restart on
failure and boot. Example (`/etc/systemd/system/ghsci-api.service`):

```ini
[Unit]
Description=GHSCI API
After=network.target

[Service]
WorkingDirectory=/opt/ghsci
EnvironmentFile=/opt/ghsci/.env
ExecStart=/opt/ghsci/.venv/bin/uvicorn ghsci.api:create_app_from_deployment --factory --host 127.0.0.1 --port 8000
Restart=on-failure
User=ghsci

[Install]
WantedBy=multi-user.target
```

Analogous unit for `ghsci-web` (`ExecStart=/usr/bin/node /opt/ghsci/svelte/build`,
`EnvironmentFile` for `PORT`/`ORIGIN`). Then
`systemctl enable --now ghsci-api ghsci-web`. (`PM2` is the common Node-idiomatic
alternative to a systemd unit for the web process.)

**TLS:** terminate HTTPS with whatever your host already uses — e.g. nginx or
the platform's load balancer — in front of the node server. The app needs no
changes; if the TLS proxy forwards under your domain, also set
`PROTOCOL_HEADER=x-forwarded-proto` and `HOST_HEADER=x-forwarded-host` so
adapter-node trusts the forwarded origin (CSRF protection).

## Notes

- **Single origin ⇒ no CORS.** The browser only talks to the node server; client
  code uses relative `/api/...`, so nothing changes moving local → remote.
- **Storage:** `GHSCI_STORAGE__DATA_DIR` is the single storage location — the
  DuckDB paths derive from it. `GHSCI_STORAGE__UPLOADS_DIR` is a required upload
  sandbox. Back up by copying the data dir while no apply is running (see
  `docs/architecture/16_SECURITY_AND_DEPLOYMENT.md`).
- **Migrations** apply automatically when the API starts (`create_app_from_deployment`).
- **OpenAPI contract:** `openapi.json` is committed; regenerate it and the typed
  frontend client with `make generate-api` whenever the API changes.

## Server (hpc4ai) + auto-deploy on merge to main

Committed artifacts under [`deploy/`](../deploy/) turn the above into a specific, auto-updating deployment for
**`ghsci.hpc4ai.unito.it`** (`130.192.212.149`):

- `deploy/systemd/ghsci-api.service`, `deploy/systemd/ghsci-web.service` — the two services.
- `deploy/nginx/ghsci.hpc4ai.unito.it.conf` — nginx vhost (single upstream → node `:3000`; SSE-safe:
  `proxy_buffering off` + `proxy_read_timeout 3600s`; `client_max_body_size 1024m`; wildcard cert or certbot).
- `deploy/.env.production.example` — host `.env` template.
- `deploy/release.sh`, `deploy/switch.sh`, `deploy/deploy.sh` + `.github/workflows/deploy.yml` —
  **auto-deploy** via immutable releases: a GitHub Actions **self-hosted runner** on the box runs
  `deploy.sh` on every push to `main`, which builds a release and switches to it (below).

**Body-size — three layers, or uploads silently `413`:** `BODY_SIZE_LIMIT=Infinity` (adapter-node, default
512 KB) + `GHSCI_SERVER__BODY_SIZE_LIMIT_MB=1024` (API, default 10) + `client_max_body_size 1024m` (nginx).
The `/api` proxy also disables undici's 300 s timeout (`svelte/src/hooks.server.ts`) so long SSE runs + big
uploads aren't severed.

**One-time bootstrap** (on the server): install Python 3.12+ / Node 22+ / nginx / git / tippecanoe; `useradd -r -m -d
/opt/ghsci ghsci`; clone (private repo) to `/opt/ghsci`; `python -m venv .venv && .venv/bin/pip install -e .`;
`cd svelte && npm ci && npm run build`; `cp deploy/.env.production.example /opt/ghsci/.env` and fill it; install
the two units + `systemctl enable --now ghsci-api ghsci-web`; install the nginx vhost (TLS via the `*.hpc4ai`
wildcard or `certbot --nginx -d ghsci.hpc4ai.unito.it`); register the GitHub Actions runner as a systemd
service (`./config.sh --url .../ghsci --labels ghsci,hpc4ai && sudo ./svc.sh install ghsci`, run as the `ghsci`
user). Give `ghsci` a scoped sudoers entry for `systemctl restart ghsci-api ghsci-web` only.

**Verify outbound egress** (HPC often restricts it): the DuckDB **spatial extension** downloads on first run —
a blocked box won't start the API; geocoding + population/OSM data-fetch also need egress. Pre-seed or
allowlist as needed.

*(Verified locally: both processes start and the node→API proxy returns `GET /api/v1/catalog/enums`.)*

## Immutable releases

A deploy no longer mutates the live tree. `deploy/release.sh` builds a complete,
read-only release under `/opt/ghsci/releases/<id>/`, and `deploy/switch.sh` drains
the API and atomically repoints `/opt/ghsci/current` at it.

```
/opt/ghsci/
  releases/<id>/  source/ venv/ duckdb-extensions/ web/
                  ghsci-<version>-py3-none-any.whl
                  release-manifest.json  release.env  pip-freeze.txt
  current -> releases/<id>      # both systemd units run out of this
  source.git/                   # bare clone the builds check out from
  data/  .env                   # host-level, outside every release
  .apply-blocked                # admission marker (path configurable)
  .deploy.lock                  # flock target, serialises release + switch
```

**Why.** The previous deploy ran `git reset --hard` inside the tree the running
API and its in-flight apply workers were importing from — so deploying during a
long apply swapped code underneath a process mid-write, and a failed build left
production on a half-updated checkout with no way back.

**The build is hash-locked and self-sufficiency is proven, not assumed.**
`requirements.lock.txt` and `build-requirements.lock.txt` are committed and
installed with `--require-hashes`; the wheel is built with `--no-build-isolation`
(with isolation *on*, pip fetches the build backend from the network, outside
every hash) and installed `--no-deps --no-index`. The candidate is then smoke-
tested **with `source/` renamed away** — the only thing that actually proves the
wheel and the built frontend do not reach back into the source tree. The DuckDB
geometry probe runs from the *installed wheel* for the same reason: run from
`source/` it would pass even if packaging had dropped it.

**Permissions are applied per file type.** A recursive `chmod 0640` would strip
`+x` from `venv/bin/python` and `venv/bin/uvicorn` and the release would not
start, so directories and executables keep their bit and `release.sh` asserts
`test -x` on both before declaring success.

**`code_version` is authoritative.** An immutable release has no `.git`, so
`git rev-parse` returns `unknown` there and every run and incident row would lose
the deployed revision — the one thing an incident exists to identify. The build
writes `GHSCI_CODE_VERSION` into `releases/<id>/release.env`, both units load it
*after* the host `.env` (later file wins; the `-` prefix keeps a missing file
non-fatal so a rollback still boots), and a candidate that resolves to `unknown`
does not ship. `switch.sh` verifies `/api/v1/health` reports the manifest's value
before it finishes.

### The drain barrier

`switch.sh` creates `/opt/ghsci/.apply-blocked` and waits for quiescence before
stopping anything. While the marker exists the API refuses **new** mutating
requests with `503` — checked inside the maintenance coordinator's state lock,
before the lease is counted, so nothing slips through between the check and the
lease. Reads are unaffected (they take no lease), and existing leases stay
counted, which is what makes the drain terminate.

Three independent signals must all clear, because none alone is sufficient:

| Signal | Answers |
|---|---|
| `GET /api/v1/system/admission` → `shared_lease_count` | mutating requests still in flight |
| in-flight `runs` rows | a run whose worker outlives its request |
| `pgrep -f ghsci.orchestration.worker` | a worker the global DB has not caught up on |

An endpoint rather than a CLI because the lease count lives in the API process's
memory and no other process can read it. This assumes a **single-worker uvicorn**,
which the architecture already requires — the API is the sole writer of the global
database. Configure the marker with
`GHSCI_EXECUTOR__ADMISSION_MARKER_PATH=/opt/ghsci/.apply-blocked`; unset (the
default) the barrier is inert.

`switch.sh` removes the marker and re-enables the watchdog timer on **every** exit
path including failure — a deploy that aborted mid-drain and left the marker
behind would have silently taken applies down, and the abort would be the thing
everyone looked at instead.

### Rollback

```bash
deploy/switch.sh --rollback     # flip current back, restart, health-check
```

Application only. It never restores or overwrites a database, and it is **safe
only while every migration in the candidate is purely additive**: migrations apply
forward on startup and `MigrationRunner` refuses on checksum mismatch, but nothing
reverses them. **A migration that rebuilds or drops a table makes symlink rollback
unsafe and needs a database restore instead** — three existing global migrations
do exactly that, so treat this as a rule when writing new ones.

### One-time migration to this layout

It cannot bootstrap itself: the drain barrier cannot protect the deploy that
introduces it. With no run in flight and no worker alive:

```bash
sudo systemctl stop ghsci-watchdog.timer ghsci-web ghsci-api
git clone --bare <repo> /opt/ghsci/source.git
/opt/ghsci/deploy/release.sh origin/main            # build the first release
/opt/ghsci/deploy/switch.sh <release-id>            # installs the moved units
echo 'GHSCI_EXECUTOR__ADMISSION_MARKER_PATH=/opt/ghsci/.apply-blocked' >> /opt/ghsci/.env
sudo systemctl restart ghsci-api
```

Verify both signals before trusting the barrier: `GET /api/v1/system/admission`
reports `blocked: true` with the marker present and applies are refused `503`,
reads keep serving, and both resume when it is removed.

## Liveness / readiness watchdog

`ghsci-api` runs a **single** uvicorn worker (one event loop). If blocking work ever runs on that loop every
request hangs while the process stays alive, so systemd's crash-only `Restart=` never fires. `deploy/systemd/`
ships a timer (`ghsci-watchdog.timer`, every 30 s) that runs `ghsci-watchdog.sh` with two independent probes:

- **Liveness → `GET /api/v1/health`** (restart signal). Dependency-free — no DB, no shared threadpool — so it
  answers whenever the loop can schedule it. Repeated timeout ⇒ the loop is wedged ⇒ `systemctl restart
  ghsci-api`. It deliberately does **not** hit a DB route: the DB execution gate now returns `503` under
  contention, so a DB probe would restart a **healthy** API mid-analysis.
- **Readiness → `GET /api/v1/ready`** (log-only, **never restarts**). One bounded DB probe through the gate.
  Persistent failure is logged to journald under tag `ghsci-readiness` and nothing else.

**Manual DB-deadlock recovery (temporary).** A readiness failure cannot yet be told apart from a legitimately
busy DB (a long apply holds the process-wide DuckDB lock), so it is **not** auto-restarted. If `/health` is green
but `/ready` fails persistently and no run is making progress, recover by hand:

```
journalctl -t ghsci-readiness -n 20     # confirm persistent readiness failure
journalctl -u ghsci-api -n 100          # look for an in-flight apply / stuck run
systemctl restart ghsci-api             # last resort — may drop in-flight apply work
```

A future change (Part B) adds an independent run-progress signal so DB-deadlock recovery can be automated safely
(restart only on readiness failure **and** verified absence of progress).

**Corrupted global DuckDB.** If the journal shows `database has been invalidated because of a previous fatal
error ... must be restarted` (every write 500s while reads still work), the on-disk `global.duckdb` is corrupt
and a plain restart won't fix it — the file must be replaced. Run the committed reset script on the box:

```
sudo /opt/ghsci/deploy/reset-db.sh            # type-to-confirm; --yes to skip
```

It stops the services, deletes the DuckDB files + derived caches/uploads under `GHSCI_STORAGE__DATA_DIR`, and
restarts; the API rebuilds a fresh DB and re-seeds the example → first-run state. **Irreversible** — all projects,
runs, and uploads are destroyed.
