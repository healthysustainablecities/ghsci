# Deploying GHSCI

GHSCI runs as **one web-serving process**: the **API** (FastAPI/uvicorn), which
serves the built SPA as well. Client code calls relative `/api/...`, so the
browser is same-origin and there is no CORS and no proxy hop.

**This page is the deployment path** — a venv on the host, systemd, nginx, TLS,
immutable releases. The repository also ships a `Dockerfile` (see
[`INSTALL.md`](../INSTALL.md)), but that is a convenience for trying the
application locally: it carries no TLS, no reverse proxy, no release/rollback
machinery and no watchdog. Nothing below is written against it.

```
browser ─▶ nginx (TLS)
             ├── /_app/immutable/* ─▶ shared asset store, straight off disk
             └── /*                ─▶ uvicorn (127.0.0.1:8000)
                                        ├── /api/*  the API
                                        └── /*      the SPA shell + deep links
           uvicorn persists DuckDB + uploads under GHSCI_STORAGE__DATA_DIR
                       (./data locally; /mnt/work/ghsci/data on hpc4ai — the vdb volume)
```

Locally there is no nginx and uvicorn serves everything, assets included: set
`GHSCI_SERVER__FRONTEND_DIR` and a plain `uvicorn` invocation is a complete,
working deployment. Leave it unset for an API-only deployment — that is also how
the whole test suite builds the app.

> **There used to be a second process** — a SvelteKit `adapter-node` server on
> :3000 whose only job was forwarding `/api/*` to this same uvicorn, so nginx
> proxied to a proxy. The app is client-only (`ssr = false`), so it rendered
> nothing. Node is now a **build-time tool only**: Vite, `svelte-check`, vitest
> and `openapi-typescript`. Nothing in a release executes JavaScript, and a
> release carries no `node_modules`.

## Prerequisites

- Python venv with the package installed: `python -m venv .venv && . .venv/bin/activate && pip install -e .`
- Node 22+ (`node`, `npm` on PATH).
- Osmium-tool (`osmium` on PATH) for accelerated buffered-AOI OSM preparation.
  Without it, or below the 6 GiB memory admission floor, applies remain correct
  through the slower pyosmium fallback.
- Tippecanoe 2.x (`tippecanoe` on PATH) for build-once PMTiles. If it is absent,
  applies remain correct but log a warning, and maps read every tile from the
  dynamic route: grid overview tiles from the stored block pyramid, indicator
  values with `?indicator=`.
- `cp .env.example .env` and edit (storage paths, geocoding User-Agent).

## Dev inner loop (fast iteration)

No build needed — Vite proxies `/api` to the API:

```bash
make dev          # API (auto-reload) + Vite dev server
```

Open the Vite URL it prints (http://localhost:5180 — pinned with
`strictPort`, so a clash fails loudly instead of drifting to another project's
dev server). Ctrl-C stops both.

## Built run (local)

```bash
npm --prefix svelte ci
make build        # SPA -> svelte/build
make run          # ONE process: uvicorn serving the API and the SPA (reads .env)
```

Open **http://localhost:8000**. The landing page calls `GET /api/v1/catalog/enums`
same-origin — if it renders the enum groups, the whole thread works. Ctrl-C stops it.

`make run` sets `GHSCI_SERVER__FRONTEND_DIR=svelte/build` and
`GHSCI_SERVER__SERVE_FRONTEND=true`. The second one matters: without it, an
unbuilt frontend gives you a perfectly healthy API with no UI behind it, and no
health check can tell the difference.

## Remote (one process, with HTTPS)

On a Linux VM: clone the repo, create the venv, `npm ci && npm run build`, copy
`.env`. Run the API under **systemd** so it restarts on failure and at boot —
see [`deploy/systemd/ghsci-api.service`](../deploy/systemd/ghsci-api.service) for
the unit this deployment actually uses.

The frontend needs no process of its own. Point the API at the build and assert
that it is really there:

```ini
Environment=GHSCI_SERVER__FRONTEND_DIR=/opt/ghsci/current/web/build
Environment=GHSCI_SERVER__SERVE_FRONTEND=true
```

**TLS and static assets:** terminate HTTPS with nginx in front of uvicorn.
Ownership is split across two files on purpose:

- **certbot owns the vhost.** It rewrites that file on every renewal, so nothing
  the repo cares about may live in it — apart from one `include` line.
- **The repo owns [`deploy/nginx/ghsci-app.conf`](../deploy/nginx/ghsci-app.conf)**,
  installed to `/etc/nginx/ghsci-app.conf` by `switch.sh` and holding
  `client_max_body_size` plus the two locations: `^~ /_app/immutable/` served off
  disk from the shared store, and `/` proxied to uvicorn with the SSE-safe
  settings.

Because they are different files a renewal cannot clobber the app config, and
deploying the app config cannot drop a TLS setting. Both used to live in the
vhost and the repo's copy silently drifted out of sync with the box; this split
is what fixes that, and `switch.sh` installs the file (running `nginx -t` first,
reloading only on change) so it cannot drift again.

**Bootstrap** — add one line inside the vhost's `server` block, once:

```nginx
include /etc/nginx/ghsci-app.conf;
```

Assets are served off disk rather than through uvicorn because only nginx can use
the `.gz` files the build produced — Starlette's `StaticFiles` does no
precompressed content negotiation, so proxying them would ship every asset raw,
2954 KiB instead of 885 KiB. `gzip_static` needs nginx built
`--with-http_gzip_static_module`, which — unlike plain `gzip` — is not
universally compiled in; `switch.sh` asserts it before switching, and CI asserts
it too.

**Filesystem permissions.** Releases are hardened to `0750`/`0640`, so nginx
cannot read them — and must not need to. It serves only `/opt/ghsci/assets`,
which holds public web assets at `0755`/`0644`. Do **not** add `www-data` to the
`ghsci` group: that group reads databases, uploads and configuration, none of
which nginx has any business seeing.

### Restricting the administration API (optional, off by default)

A second lock on the system and admin APIs — `/api/v1/system/*` (storage,
capacity, the cache, scratch and all-results deletes, space reclaim, the factory
reset) and `/api/v1/admin/*` (accounts, invitations, account deletion, project
transfer) — for when administrators work from known addresses. The API already
demands a TOTP-confirmed administrator for all of it, and MFA within ten minutes
for every system mutation; this adds "and from one of these addresses". Project
deletes and resets are not covered: an owner deleting their own project is not
administration.

It ships **off**. Administrators on the beta work remotely through this nginx,
and a list that shipped on would lock them out of their own console. To turn it
on:

```bash
sudo install -d -m 0755 /etc/nginx/ghsci-app.d
sudo cp deploy/nginx/ghsci-admin-allowlist.conf.example \
        /etc/nginx/ghsci-app.d/admin-allowlist.conf
sudoedit /etc/nginx/ghsci-app.d/admin-allowlist.conf   # add the admins' addresses FIRST
sudo nginx -t && sudo systemctl reload nginx
```

As shipped the list holds only loopback, so **add every administrator's address
before reloading**. Basic auth is the alternative for administrators without a
fixed address: the file carries the `auth_basic` lines, commented, and
`satisfy any` accepts either. To undo, delete the file and reload.

- `ghsci-app.conf` includes `ghsci-app.d/*.conf` from inside its `location /`,
  so the allowlist's nested locations inherit every proxy setting there. A glob
  that matches nothing is not an error, which is why the hook costs a host that
  never enables it nothing.
- The file is operator-owned: `switch.sh` installs `ghsci-app.conf` and never
  touches `ghsci-app.d/`, so a deploy cannot overwrite the list.
- Do not add a `proxy_set_header` to it. One would stop every header set in
  `location /` being inherited, `X-Forwarded-For` included, and the API's rate
  limits would then see every request as coming from nginx.
- The deploy drain reads `/api/v1/system/admission` on `127.0.0.1:8000`
  directly, never through nginx, so the list cannot blind it.

CI runs `nginx -t` with and without the file in place;
`tests/unit/test_nginx_admin_allowlist.py` holds its prefixes to the route-policy
registry, so a new administrative route outside them fails the build.

## Notes

- **Earth Engine for green space and urban heat.** The default green method
  (`legacy_ee`, ADR 0023) asks Google Earth Engine for the year's NDVI, and the
  default heat method (`legacy_ee`, ADR 0025) for the hot season, both composites and heat's
  inputs. Set `GHSCI_EARTH_ENGINE__PROJECT` and
  `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE` before deploying it, or every
  project's "NDVI, year" and hot-season steps fail and say which setting is missing
  (the run ends partial; no fallback to open data; a project can set
  `urban_heat.method: legacy_open` to measure heat without Earth Engine). Use a Cloud
  project registered for Earth Engine as noncommercial with **no billing account
  linked**: then nothing can be charged, and over quota Earth Engine only slows
  down. The service account needs the roles Earth Engine Resource Viewer and
  Service Usage Consumer. On hpc4ai the key is `/opt/ghsci/secrets/ee-key.json`
  (directory `700`, file `600`, both owned by `ghsci`); install it from a copy with
  `sudo install -d -o ghsci -g ghsci -m 700 /opt/ghsci/secrets` then
  `sudo install -o ghsci -g ghsci -m 600 ee-key.json /opt/ghsci/secrets/`, and delete
  the copy. `.env` survives deploys, so this is done once.
- **USGS account for heat's open route (optional).** `GHSCI_USGS__USERNAME` and
  `GHSCI_USGS__M2M_TOKEN` (an application token with the Machine-to-Machine scope,
  https://m2m.cr.usgs.gov) let heat's `legacy_open` route read from USGS the
  Landsat 8 scenes Planetary Computer lacks and legacy's top-of-atmosphere albedo.
  Without both, the route names the missing scenes and uses surface-reflectance
  albedo instead. Only projects that set `urban_heat.method: legacy_open` use it.
  The token is masked in every dump but the hand-off to the worker; keep it in
  `.env` only.
- **Same origin ⇒ no CORS.** The browser only ever talks to one origin; client
  code uses relative `/api/...`, so nothing changes moving local → remote.
  `CorsSettings.allow_origins` therefore ships **empty**. CORS governs what
  *another* origin's JavaScript may read from a response — it is not a CSRF
  control and should not be described as one.
- **With sign-in off, the API answers only its own machine.** Under
  `GHSCI_AUTH__MODE=disabled` any caller may change or delete every project, so
  a request whose client address is not loopback gets a `403` naming the way
  out, unless `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true`. Behind
  nginx the client is the browser, not nginx: the unit's `--proxy-headers
  --forwarded-allow-ips=127.0.0.1` takes it from the `X-Forwarded-For` that
  nginx overwrites. Nothing changes once accounts are on. In every mode a
  state-changing request a browser sends for another site is refused
  (`Origin` / `Sec-Fetch-Site`, `21_MULTI_USER.md` §4.3).
- **Interactive docs are off in production** (`GHSCI_SERVER__ENABLE_DOCS=false`).
  Swagger UI's "Try it out" issues real mutating requests from the visitor's
  browser, so on a reachable host `/docs` is a control panel rather than a
  reference page. It grants nothing the API does not already grant the visitor,
  but there is no reason to publish it. `/openapi.json` is unaffected.
- **Storage:** `GHSCI_STORAGE__DATA_DIR` is the single storage location — the
  DuckDB paths derive from it. `GHSCI_STORAGE__UPLOADS_DIR` is a required upload
  sandbox. Back up by copying the data dir while no apply is running (see
  `docs/architecture/16_SECURITY_AND_DEPLOYMENT.md`).

  **On hpc4ai this is `/mnt/work/ghsci/data`, on the vdb volume — not the root
  disk.** Measured over an identical 4 GiB `O_DIRECT` span, both volumes ext4
  `rw,relatime` with barriers on, so this is speed and not weaker durability:

  | | `/` (vda1) | `/mnt/work` (vdb) | |
  |---|---:|---:|---|
  | durable 4 KiB commit | 10170 µs | 1971 µs | 5.2× |
  | sequential write | 64 MB/s | 232 MB/s | 3.6× |
  | random 4 KiB read | 1166 µs | 406 µs | 2.9× |

  **The device is faster; the pipeline is not.** A Las Palmas run measured 437.5 s
  on vdb against 434.1 s on vda — no difference outside noise, despite every
  device number above. The workload is bound by CPU, memory bandwidth and
  serialized DuckDB access, not by storage, and the project DB is small enough
  (~90 MiB) to sit entirely in a 64 GiB page cache once touched. Storage is
  therefore a **capacity** decision here, not a performance one: vdb has ~200 GiB
  free against ~37 GiB on the root disk. Do not expect device benchmarks to
  predict pipeline time on this box — they did not.

  Three things follow, and none are optional:

  - `ghsci-api.service` carries **`RequiresMountsFor=/mnt/work`**. If vdb fails to
    mount, `/mnt/work` is an ordinary empty directory on the root disk, and the API
    would create a database there and re-seed the example — a confidently empty
    instance while the real data sits on the unmounted volume. The unit dependency
    converts that into a refusal to start.
  - **vdb is shared** with other users' research data and its top level is
    world-readable, so `/mnt/work/ghsci` is `ghsci`-owned and `0750`. `reset-db.sh`
    refuses any `DATA_DIR` that is a mount point or is not owned by `ghsci` —
    `/mnt/work` itself holds a `projects/` and a `scratch/` belonging to other
    people, two of the exact names that script deletes.
  - **Availability now depends on a volume you do not control.** It was 90% full
    (200 GiB free of 2 TiB) at the time of the move, and another tenant filling it
    takes GHSCI down. A quota or a dedicated volume is the durable answer.

  `/etc/fstab` should mount vdb by `UUID=`, not `/dev/vdb`: device names can move
  when volumes are attached or reordered in OpenStack, and storage depends on it.

- **Leave `GHSCI_EXECUTOR__INDICATOR_WORKERS` alone.** On a 16 vCPU box it looks
  like free throughput and it is not. Swept on Las Palmas, one full forced
  recompute per point, `data_preparation` carried as a control:

  | workers | indicator phase | `db_wait` | `db_exec` | wait:exec | accum. kernel |
  |---:|---:|---:|---:|---:|---:|
  | 2 | 234.7 s | 56.3 s | 123.7 s | 0.5 | 138.0 s |
  | **3** | **223.6 s** | 130.0 s | 117.8 s | 1.1 | 275.7 s |
  | **4 (default)** | **248.2 s** | 244.8 s | 136.9 s | 1.8 | 431.1 s |
  | 6 | 274.7 s | 517.8 s | 160.6 s | 3.2 | 714.4 s |
  | 8 | 382.4 s | 951.4 s | 157.5 s | 6.0 | 1652.5 s |
  | 12 | 504.8 s | 1667.2 s | 174.2 s | 9.6 | 3635.1 s |

  `db_execute_seconds` barely moves across the whole sweep — that is the
  serialized floor, `_GLOBAL_LOCK` in `storage/duckdb/transactions.py` admitting
  one DuckDB query at a time process-wide. Everything above it is queueing, which
  is why `db_wait` grows 30× while the actual work does not. Accumulated kernel
  time grows superlinearly for identical work as the threads contend for this
  VM's weak memory bandwidth, each rebuilding its own rustworkx graph and KDTree.

  Idle cores are therefore not spare capacity: the phase is lock-bound, and load
  average sat near 1.0 even with twelve workers running.

  **The default is kept deliberately.** 3 measured fastest, but only 24.6 s ahead
  of 4 (~6% end-to-end) on a single run per point, which does not justify an
  override that then has to be maintained and re-validated per workload. Anything
  above 4 is clearly worse. This was swept on Las Palmas; a Turin-sized project
  has 3.5× the sample points and may sit elsewhere on the curve.

  The real ceiling is the global lock, not the thread count — roughly half the
  phase is serialized DB execution no worker setting can parallelize. Revisit
  this knob only if that serialization changes.
- **Migrations** apply automatically when the API starts (`create_app_from_deployment`).
- **Every explicitly configured writable path must be ABSOLUTE under an
  immutable release.** The release directory is `chmod -R a-w`, and
  `WorkingDirectory=/opt/ghsci/current`, so relative overrides resolve inside it.
  Cache and file-lineage defaults follow `storage.data_dir`; `uploads_dir` remains
  an explicit security boundary and the production template sets it absolutely.
- **OpenAPI contract:** `openapi.json` is committed; regenerate it and the typed
  frontend client with `make generate-api` whenever the API changes.

## Server (hpc4ai) + auto-deploy on merge to main

Committed artifacts under [`deploy/`](../deploy/) turn the above into a specific, auto-updating deployment for
**`ghsci.hpc4ai.unito.it`** (`130.192.212.149`):

- `deploy/systemd/ghsci-api.service` — the one web-serving service.
- `deploy/systemd/ghsci-frontend-monitor.{sh,service,timer}` — a public synthetic
  check that **alerts and never restarts**. Every frontend failure (nginx config,
  asset permissions, TLS, a half-applied switch) is one that restarting uvicorn
  cannot repair, and a restart loop would turn a broken page into a broken API.
- `deploy/nginx/ghsci-app.conf` — the app's nginx config (assets off disk, the
  rest to uvicorn, SSE-safe, `client_max_body_size 1024m`), included from the
  certbot-managed vhost and installed by `switch.sh`.
- `deploy/.env.production.example` — host `.env` template.
- `deploy/release.sh`, `deploy/switch.sh`, `deploy/deploy.sh`, `deploy/systemd/ghsci-deploy.{service,timer}`
  + the `promote` job of `.github/workflows/ci.yml` — **auto-deploy** via immutable releases: once every
  CI check has passed on `main`, `promote` moves the `production` branch to that commit, and the box's
  timer pulls it, builds a release and switches to it ([below](#pull-deploy-adr-0013), ADR 0013).
- `deploy/install-backups.sh`, `deploy/backup/`, `deploy/systemd/ghsci-pg-*`,
  `ghsci-litestream.service`, `ghsci-restore-drill.{service,timer}` — **off-host
  backups and the restore drill**, off until provisioned
  ([below](#off-host-backups)).
- `deploy/systemd/ghsci-heartbeat.sh`, `deploy/ops.env.example`,
  `deploy/external-probe.sh` + `deploy/external-probe/` — **alerting**: a dead
  man's switch, and a probe for a second host, off until configured
  ([below](#alerting)).

**Body size.** JSON bodies are capped at 10 MB twice: nginx's server-scope
`client_max_body_size 10m` and the API's `GHSCI_SERVER__BODY_SIZE_LIMIT_MB`
(default 10). File uploads are the exception, in their own nginx location
(`= /api/v1/uploads`: 1025m, `proxy_request_buffering off`); the route streams
them to disk and refuses each at its own type's limit, the account's quota or the
volume's free-space reserve, as the bytes arrive (plan SEC-5). The box's
`/opt/ghsci/.env` set `GHSCI_SERVER__BODY_SIZE_LIMIT_MB=1024` for uploads, which
let any JSON route buffer a gigabyte in memory. Remove that line or set it to 10;
nginx caps JSON at 10m either way once this config is installed. There used to be
a third layer — adapter-node's 512 KB `BODY_SIZE_LIMIT` — which went with the
Node server, along with the undici dispatcher that existed purely to stop its
300 s timeout severing SSE streams and large uploads *through the extra hop*.

**One-time bootstrap** (on the server): install Python 3.12+ / Node 22+ / nginx / git / tippecanoe; `useradd -r -m -d
/opt/ghsci ghsci`; clone (private repo) to `/opt/ghsci`; `python -m venv .venv && .venv/bin/pip install -e .`;
`cd svelte && npm ci && npm run build`; `cp deploy/.env.production.example /opt/ghsci/.env` and fill it; install
the unit + `systemctl enable --now ghsci-api`; create the asset store
(`install -d -m 0755 -o ghsci /opt/ghsci/assets`); install the nginx vhost and its
two includes (TLS via the `*.hpc4ai`
wildcard or `certbot --nginx -d ghsci.hpc4ai.unito.it`); then set up the
[pull deploy](#pull-deploy-adr-0013).

### The CI runners — four of them, deliberately unprivileged

GitHub-hosted minutes are not funded (see
[ADR 0010](adr/0010-self-hosted-ci-compute.md)), so CI runs on our own hardware
too. CI executes whatever is on the branch, so its runners (label `ghsci-ci`)
run as their own user, `ghsci-ci`: no sudo, and no access to `/opt/ghsci`, which
the service user `ghsci` owns. They run `ci.yml`, `indicator-cert.yml`,
`nightly.yml`, `frontend-qualification.yml`, `network-smoke.yml` and
`ops-status.yml`. Production itself has no runner: it pulls its deploys
([ADR 0013](adr/0013-pull-deploy-promoted-ref.md)), so no workflow on any branch
can reach it.

"No sudo" is a rule those workflows must honour, not just a provisioning fact:
nothing in them may `sudo` or `apt-get`. Tools come from the job's own package
channel (`pip install shellcheck-py`, `npx playwright install chromium` —
never `--with-deps`) or from what the box already has (`nginx`,
`systemd-analyze`, `java` for veraPDF), and anything that genuinely needs root is a
one-time host step done by hand — Chromium's system libraries, for instance:
`npx playwright install-deps chromium` as root, once. A workflow that reaches
for `sudo` fails on the password prompt and reads as a red check on every
branch, which is exactly what happened to the frontend and deploy-config checks
until they were rewritten this way.

**Four runners, not one.** CI's jobs run in parallel; a single runner ran them
one after another, behind whatever else was queued: about 24 minutes of jobs per
pull request, and hours of queue in a burst. Each runner gets its own name and directory, all as the one
unprivileged user, and `install-ci-runner.sh` puts each in `ci.slice`:
`CPUWeight=20` against production's 100, first in line for the OOM killer, and
temp files on its own volume. The slice is also memory- and task-capped, all
runners together: `MemoryHigh=32G`, `MemoryMax=40G`, `TasksMax=8192` by default.
Override them with `GHSCI_CI_MEMORY_HIGH`, `GHSCI_CI_MEMORY_MAX` and
`GHSCI_CI_TASKS_MAX` when installing. Re-running the installer rewrites
`/etc/systemd/system/ci.slice`; follow it with `systemctl daemon-reload`.
Deprioritising alone was not enough: the OOM killer chooses only once the box is
already out of memory. A CI runner that fills a disk takes production down with
it, so the directories go on the big volume, not the root disk: the runners, and
the HOME their jobs see (`GHSCI_CI_HOME`), where npm's, pip's and Playwright's
caches live. Each job also caps pytest-xdist at `GHSCI_CI_TEST_WORKERS` (8 by
default), so four jobs share the 16 cores instead of starting 16 workers each:

```bash
df -h / /mnt/work      # want real headroom, not a few GB
sudo install -d -m 0750 -o ghsci-ci -g ghsci-ci /mnt/work/ghsci-ci   # once the user exists
for n in 1 2 3 4; do   # one fresh token per runner; each expires in an hour
  sudo GHSCI_CI_RUNNER_NAME=ghsci-ci-$n GHSCI_CI_RUNNER_DIR=/mnt/work/ghsci-ci/runner-$n \
    GHSCI_CI_HOME=/mnt/work/ghsci-ci/home \
    deploy/install-ci-runner.sh "$(gh api -X POST repos/healthysustainablecities/ghsci/actions/runners/registration-token --jq .token)"
done
```

The installer copies `~/.pgpass` from the user's passwd home into `GHSCI_CI_HOME`
the first time, so the Postgres legs keep working.

The script refuses to install CI as the `ghsci` service user or onto an account
that has sudo. (`gh` is only for minting the token: mint it on a workstation and
paste it if the box has no `gh`.)

Moving from the original single runner (`ghsci-ci` in `/opt/actions-runner-ci`,
which is also `ghsci-ci`'s passwd home, on the root disk): install the four
above first — they pick up the queue while it finishes its job — then retire it
once it is idle and move the passwd home to the big volume, so nothing of CI's
is left on the root disk:

```bash
cd /opt/actions-runner-ci && sudo ./svc.sh stop && sudo ./svc.sh uninstall
sudo -u ghsci-ci ./config.sh remove --token "$(gh api -X POST repos/healthysustainablecities/ghsci/actions/runners/remove-token --jq .token)"
cd / && sudo rm -rf /opt/actions-runner-ci
```

`usermod` refuses to move a home while any process of that user runs, and the
four new runners all run as `ghsci-ci`. So move it while CI is idle — stopping a
busy runner cancels its job — and name the units: `ubuntu` cannot list the
runner directories, so a glob over them expands to nothing. The runners restart
even if `usermod` fails:

```bash
SVCS="$(echo actions.runner.healthysustainablecities-ghsci.ghsci-ci-{1,2,3,4}.service)"
sudo systemctl stop $SVCS && sudo ls -l /mnt/work/ghsci-ci/home/.pgpass \
  && sudo usermod -d /mnt/work/ghsci-ci/home ghsci-ci   # .pgpass is already there
sudo systemctl start $SVCS
getent passwd ghsci-ci   # the home field reads /mnt/work/ghsci-ci/home
```

CI's Postgres legs — Tier 3's contract tests in the contract job, and the
nightly indicator certification — exercise the adapter the server edition
actually runs, so they need a live Postgres. Give CI its own role and database
on the existing cluster (**not** Docker; see ADR 0010 on why a container runtime
does not belong on this host):

```sql
CREATE ROLE ghsci_ci LOGIN PASSWORD '<choose one>';
CREATE DATABASE ghsci_cert OWNER ghsci_ci;
-- Migration 0006's body runs CREATE ROLE ghsci_app unconditionally, and
-- Postgres checks privilege BEFORE existence — so a migrator without
-- CREATEROLE used to get insufficient_privilege (42501) even here, where the
-- role already exists, because 0006 catches only duplicate_object and
-- unique_violation. 0006 is checksum-locked history and cannot be edited, so
-- the bootstrap runner drops that block when the role is already provisioned.
-- Provisioning it once per cluster is therefore all CI needs; ghsci_ci does
-- NOT need CREATEROLE. If ghsci_ci was already granted it, revoking is safe.
CREATE ROLE ghsci_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS LOGIN;
```

Then, in the `ghsci_cert` database (`\c ghsci_cert`, or `psql -d ghsci_cert`):

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
```

Keep the password on the machine, in the runner user's `~/.pgpass`, so it never
enters GitHub at all:

```bash
sudo -u ghsci-ci sh -c 'umask 077; echo "127.0.0.1:5433:ghsci_cert:ghsci_ci:<password>" > ~/.pgpass'
```

Then record the passwordless, loopback DSN as a repository **variable** — it
carries no secret, only an address:

```bash
gh variable set GHSCI_CI_POSTGRES_DSN --repo healthysustainablecities/ghsci \
  --body 'postgresql://ghsci_ci@127.0.0.1:5433/ghsci_cert'
```

Unset, CI's Python jobs fail before their first test, by design: they set
`GHSCI_REQUIRE_POSTGRES=1`, so an unset variable or a stopped cluster cannot
turn the server edition's legs into skips under a green check. Off CI the legs
still skip. Tier 4 + 5 do not use this database: their legs create databases and
act as the app role, so the contract job starts a cluster of its own for them,
socket-only, in the job's temp directory. Contract tests bootstrap uniquely-named schemas
per test and drop their own, so parallel runners do not collide; the
certification's fixture schema has a fixed name, so its steps take a host-wide
lock. Four python jobs at once open 4 × 8 xdist workers' worth of connections
(one job measured 13 at 16 workers), so cap the role well below
`max_connections` (100), leaving production's share untouched:

```sql
ALTER ROLE ghsci_ci CONNECTION LIMIT 48;
``` A Melbourne certification
writes real data, so check `df -h` first.

CI uses the **host's own Node**, not a downloaded one. Install it system-wide so
every runner user and the service user `ghsci`, which builds releases, resolve the same `node`. The CI log prints
which one it found. That binary is the one `release.sh` builds production with,
so CI cannot test a different toolchain from the one that ships, and upgrading
Node is one package upgrade here.

Confirm the runners came up; `CI_RUNNER_LABELS` (`["self-hosted","ghsci-ci"]`)
already routes every CI job to the pool:

```bash
gh api repos/healthysustainablecities/ghsci/actions/runners --jq '.runners[]|{name,status,busy,labels:[.labels[].name]}'
```

**One light runner** keeps ci.yml's two short jobs, `changes` (which jobs a
change reaches) and `promote`, from queueing behind the test jobs: without it
each run waits for the pool twice. Register a fifth runner the same way, with
`GHSCI_CI_RUNNER_LABEL=ghsci-ci-light` (its own name and directory), then route
those two jobs to it; nothing else runs there:

```bash
gh variable set CI_LIGHT_RUNNER_LABELS --repo healthysustainablecities/ghsci \
  --body '["self-hosted","ghsci-ci-light"]'
```

Until the variable is set, both jobs use the pool.

**CI is the only code gate** ([ADR 0010](adr/0010-self-hosted-ci-compute.md),
amended 2026-10-05). `ci.yml`'s `promote` job moves `production` — the only ref
the box deploys — to a `main` commit only after every check in the same run has
passed on it, and only forward, so a re-run of an old run can never roll
production back. A `main` run in progress is never cancelled; only one waits
behind it, because a newer run replaces a still-pending one. CI does not re-run
on PR title or description edits. **After retargeting a PR onto `main`, close
and reopen it** to run CI against `main`. `release.sh` checks only the artifact:
the locked install, a wheel that imports without its source tree, a smoke-tested
server. CI's python job installs the same locks into a fresh venv and runs with
an empty `HOME`, so it is at least as cold as the box the release is built on —
a warm `~/.duckdb` once let CI pass a bug the deploy box caught (#480). To deploy
or roll back by hand, use `deploy.sh <sha>` ([below](#pull-deploy-adr-0013)).

The service user builds releases but runs no tests, so it needs no Postgres
credential: if an earlier setup gave `ghsci` a `~/.pgpass` line for
`ghsci_cert`, remove it.

**What the GitHub plan still leaves open.** On a private repository on the Free
plan, rulesets and branch protection are unavailable (the API answers "Upgrade
to GitHub Pro or make this repository public"). So a PR with a red check can
still be merged, and anyone who can push can push `main` or `production`
directly. `promote` keeps a red `main` from deploying; nothing yet keeps it from
being merged. Once the organisation is on Team, or the repository is public, add
one ruleset:

- on `main`: require the four `ci.yml` checks, a merge queue and signed commits,
  and block force pushes and deletion, with no bypass;
- on `production`: restrict updates to the GitHub Actions app, which `promote`
  pushes as, and block force pushes and deletion.

CODEOWNERS waits for a second maintainer. With one, it requests no review
(GitHub never asks a PR's author), so it would add a file and no check.

The same plan keeps four supply-chain features off. Switch each on with it:

- artifact attestations (SLSA build provenance) for releases. These need a public
  repository or GitHub Enterprise Cloud, and an Actions build to attest:
  releases are built on the box (`release.sh`), so the build moves first;
- code scanning with CodeQL, and secret scanning with push protection (GitHub
  Advanced Security on a private repository);
- private vulnerability reporting and a published OpenSSF Scorecard (public
  repositories only). `SECURITY.md` names the email channel meanwhile.

**Supply chain.** CI's contract job runs `make audit`
(`scripts/audit_dependencies.py`): uv.lock's server and test extras and
`build-requirements.lock.txt` against PyPI's advisories, from their hashes. Any
known vulnerability fails it. Fix one by moving the package to its first fixed
version: security fixes skip Dependabot's cooldown, and the smallest fixed version
takes the least new code. Or accept it, for at most 90 days and with a reason, in
`.github/vulnerability-allowlist.toml`; it fails again the day it expires. The
`python` job, which every change runs, scans the tree with gitleaks
(`.gitleaks.toml`). Each release keeps
`sbom/python.cdx.json`, `sbom/frontend.cdx.json` and `sbom/SHA256SUMS`, written by
`deploy/sbom.sh` from the same locks.

To move gitleaks to a new version, take the layer that holds `usr/bin/gitleaks` (the
largest) from the image's linux/amd64 manifest, and set `LAYER`, `VERSION` and `DEST`
in ci.yml's "Install gitleaks" step:

```bash
tag=v8.30.1; repo=zricethezav/gitleaks
token=$(curl -s "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$repo:pull" | jq -r .token)
index=$(curl -s -H "Authorization: Bearer $token" \
  -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' \
  "https://registry-1.docker.io/v2/$repo/manifests/$tag" | jq -r '.manifests[] | select(.platform.architecture=="amd64") | .digest')
curl -s -H "Authorization: Bearer $token" \
  -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  "https://registry-1.docker.io/v2/$repo/manifests/$index" | jq -r '.layers | max_by(.size) | .digest'
```

**The container image check (optional, rootless podman).** `container.yml`
builds the optional image and smoke-runs it when one of its inputs changes, and
weekly. It runs only once the repository variable `GHSCI_CI_PODMAN` is `1`, and
is skipped until then. Rootless podman is not the Docker that ADR 0010 rejects.
It has no daemon and no privileged group, and it builds and runs as `ghsci-ci`
inside a user namespace, so a container gets no right on the host that the
runner user lacks. It is still the owner's call, because it adds the setuid
`newuidmap`/`newgidmap` helpers and a subordinate ID range to the box. As root,
once, with a range no other line of `/etc/subuid` uses:

```bash
sudo apt-get install -y podman uidmap slirp4netns
sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 ghsci-ci
sudo -u ghsci-ci podman info --format '{{.Host.Security.Rootless}}'   # true
gh variable set GHSCI_CI_PODMAN --repo healthysustainablecities/ghsci --body 1
```

Do not enable lingering for `ghsci-ci`. A user systemd instance would move the
containers into its own slice, out of `ci.slice` and its memory caps. Watch the
first run with `systemd-cgls` to confirm the build stays inside `ci.slice`.
Podman keeps images under the runner user's HOME, on the big volume, and the
workflow removes each run's image.

**Verify outbound egress** (HPC often restricts it): the DuckDB **spatial extension** downloads on first run —
a blocked box won't start the API; geocoding + population/OSM data-fetch also need egress. Pre-seed or
allowlist as needed.

*(Verified locally: one uvicorn serves the shell, deep links, an asset the shell
names, `GET /api/v1/catalog/enums`, and a `404 application/problem+json` for an
unknown `/api` path under `Accept: */*`.)*

## Pull deploy (ADR 0013)

The box deploys itself. CI's `promote` job fast-forwards the `production` branch
to each commit that passed on `main`. `ghsci-deploy.timer` runs
`deploy/deploy.sh` as root every minute. It fetches `main` and `production` with
a **read-only deploy key** and ships `production` when that commit is on `main`
and ahead of what is live ([ADR 0013](adr/0013-pull-deploy-promoted-ref.md)).
Nothing on GitHub can reach the box.

**One-time setup** (as root on the box):

```bash
sudo install -d -m 0700 /etc/ghsci-deploy
sudo install -d -m 0710 -g ghsci /var/lib/ghsci-deploy   # the build runs as ghsci from here
sudo ssh-keygen -t ed25519 -N '' -C ghsci-deploy -f /etc/ghsci-deploy/deploy_key
sudo cat /etc/ghsci-deploy/deploy_key.pub
# Add it in the web UI: repository Settings → Deploy keys → Add deploy key,
# title "ghsci-deploy-pull", "Allow write access" UNTICKED. Not with
# `gh repo deploy-key add`: GitHub ties a key added by the CLI to that CLI
# token, and revoking or re-issuing the token deletes the key — deploys would
# stop silently.
# Pin GitHub's published host keys rather than trusting on first use.
curl -fsS https://api.github.com/meta | python3 -c 'import json,sys; [print("github.com", k) for k in json.load(sys.stdin)["ssh_keys"]]' \
  | sudo tee /etc/ghsci-deploy/known_hosts >/dev/null
sudo git clone --bare \
  -c core.sshCommand="ssh -i /etc/ghsci-deploy/deploy_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/ghsci-deploy/known_hosts" \
  git@github.com:healthysustainablecities/ghsci.git /var/lib/ghsci-deploy/source.git
```

On hpc4ai, `deploy_key` is the repository's existing read-only deploy key,
`hpc4ai-ghsci-deploy`, so no new key was added.

Every deploy installs the release's unit files, so `ghsci-deploy.service` and
`.timer` are already on the box. **Turn it on** (done on hpc4ai on 2026-10-09):

```bash
sudo /opt/ghsci/deploy/deploy.sh --dry-run        # prints live, target and the decision
sudo systemctl enable --now ghsci-deploy.timer
journalctl -fu ghsci-deploy                       # merge a trivial PR and watch it ship
```

**Operating it:**

| What | Command (root) |
|---|---|
| What would it do? | `deploy/deploy.sh --dry-run` |
| Deploy, or roll back to, a commit on `main` | `deploy/deploy.sh <sha> [--drain-timeout 7200]`. It reuses an existing release, and it **pauses the timer**. |
| Ship a release HELD for a destructive migration | `deploy/deploy.sh --approve-destructive` (the promoted commit; the timer keeps running) or `deploy/deploy.sh <sha> --approve-destructive`. Read [what it drops](#writing-migrations-that-roll-back) first. |
| Resume automatic deploys | `systemctl enable --now ghsci-deploy.timer` |
| Pause them | `systemctl disable --now ghsci-deploy.timer` |
| Logs | `journalctl -u ghsci-deploy -u ghsci-api -u ghsci-watchdog -u ghsci-frontend-monitor` |
| Reset all project data | `deploy/reset-db.sh` (irreversible; refuses while a deploy holds the lock) |

A commit that failed to build or switch is not retried every minute; the next
promoted commit is deployed instead. `/var/lib/ghsci-deploy/state` holds the
last `<sha> <phase>`. A killed deploy is retried once, and its admission marker
and stopped watchdog are repaired on the next run. A release held for a
destructive migration records `<sha> held`: it is built once, the timer leaves
it alone, the journal says why (`journalctl -t ghsci-deploy`), and
`ops-status.yml`'s deploy check goes red 30 minutes after the promotion, so the
hold is never silent.

### Signed deploys

`deploy.sh` ships only a commit that a trusted key signed (`verify_signature`).
Every commit merged on GitHub carries GitHub's web-flow signature, so trusting
that key covers the normal flow. A push straight to `main` or `production`, or
one made with CI's token, carries none and is refused before anything is built.
That closes most of what ADR 0013 left open: pushing is no longer deploying.

Until the trust store exists, deploys go on and each one says `commit
signatures are NOT verified`. **Turn it on**, as root, once:

```bash
install -d -m 0700 /etc/ghsci-deploy/trusted-signers/gnupg
curl -fsSL https://github.com/web-flow.gpg -o /tmp/web-flow.gpg
# Compare with GitHub's published fingerprint. The key signing main today has
# the long ID B5690EEEBB952194 (read off a main commit's signature, 2026-10-25).
gpg --homedir /etc/ghsci-deploy/trusted-signers/gnupg --show-keys /tmp/web-flow.gpg
gpg --homedir /etc/ghsci-deploy/trusted-signers/gnupg --import /tmp/web-flow.gpg
# "Good signature from GitHub" on what production points at:
GNUPGHOME=/etc/ghsci-deploy/trusted-signers/gnupg \
  git -C /var/lib/ghsci-deploy/source.git verify-commit origin/production
```

A maintainer who signs commits with an SSH key (a commit pushed by hand, such as a
revert) adds a line for it, `<email> <key type> <public key>`, to
`/etc/ghsci-deploy/trusted-signers/allowed_signers`.

When GitHub rotates its key, import the new one the same way. If a commit signed
with a key the box does not have yet must ship first, `GHSCI_DEPLOY_ALLOW_UNSIGNED=1
deploy/deploy.sh <sha>` ships it, loudly, in the journal too.

## Red means an issue (`ops-status.yml`)

`ops-status.yml` keeps one `[ops] <what> is red` issue, label `ops-alert`, for
each of these:
- the newest finished `main` CI run;
- the newest `nightly`, `network-smoke` and `frontend-qualification` runs on `main`,
  scheduled or started by hand (a manual re-run that proves a fix closes the alert);
  `frontend-qualification` only after two red runs in a row, since its frame
  counts on this shared, GPU-less box go red on load alone;
- the deploy: is the public `/api/v1/health` `code_version` the `production`
  commit, 30 minutes after it was promoted?

It runs whenever one of those workflows finishes on `main`, and every 15 minutes
for the deploy check (GitHub delays and drops scheduled runs under load, so the
schedule alone fired a few times a day). It opens the issue when the thing goes
red, comments when the evidence changes, and closes it when it is green again. It is the only workflow allowed to write
issues. It runs on the CI runners on this box, so it cannot report the box
itself being down. The heartbeats and the probes from outside do that, and the
issues reach people through GitHub's own Slack, Teams or email routing
([Alerting](#alerting)).

## Immutable releases

A deploy no longer mutates the live tree. `deploy/release.sh` builds a complete,
read-only release under `/opt/ghsci/releases/<id>/`, and `deploy/switch.sh` drains
the API and atomically repoints `/opt/ghsci/current` at it.

```
/opt/ghsci/
  releases/<id>/  source/ venv/ duckdb-extensions/ report-fonts/ web/build/   # no node_modules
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
`uv.lock` (rendered with its hashes by `uv export --frozen --extra server`) and
`build-requirements.lock.txt` (which also pins pip and uv) are installed with
`--require-hashes`; the wheel is built with `--no-build-isolation`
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

**The reports' Chinese and Japanese fonts are part of the release.** Typst
refuses a report whose text a font cannot show, and the shipped fonts (DejaVu,
Vazirmatn) have no CJK glyphs, so a report in `ja`, `zh` or `zh-Hant` needs Noto
Sans JP / SC / TC. `release.sh` runs `deploy/install-report-fonts.sh
releases/<id>/report-fonts`. It fetches the six static OTFs (Regular and Bold,
about 38 MB, SIL OFL) and their licence from one noto-cjk commit, checks each
against the sha256 pinned in the script, and caches them in the service user's
`~/.cache/ghsci/report-fonts` so later releases do not download them again.
`release.env` then sets `GHSCI_REPORTING__FONTS_DIR` to that directory. A digest
mismatch fails the build: nothing is switched. To install the fonts by hand for
a local deployment:

```bash
deploy/install-report-fonts.sh /path/to/fonts
```

Then set `GHSCI_REPORTING__FONTS_DIR=/path/to/fonts`.

**GRDI is copied by hand, once.** Under `urban_heat.method: legacy_open` the urban heat
index reads SHDI and IMR from CIESIN's
[GRDI v1](https://doi.org/10.7927/3xxe-ap97), which NASA serves behind a login, so a run
does not fetch it. Download `povmap-grdi-v1_SHDI.tif` and `povmap-grdi-v1_IMR.tif` (110 MB
together, from the two GeoTIFF zips), and put them in `/opt/ghsci/reference/grdi`, readable by
the service user. `GHSCI_STORAGE__REFERENCE_DIR` moves `/opt/ghsci/reference`, which is
outside `data_dir` so that no reset takes it. The next run reads them without any setting,
restart or re-import, and a file with the wrong sha256 fails that run. Without them the run
skips SHDI and IMR and names the missing files in its details. Keep this copy on the server:
the Global Data Lab's terms for the SHDI layer allow non-commercial use, and publishing a copy
needs its own decision (ADR 0019). The default `legacy_ee` reads legacy's own copies of
SHDI and IMR on Earth Engine and needs none of this. `legacy_open` also keeps the
OpenStreetMap water polygons (864 MB) in the download store, so it needs the cache on
(`GHSCI_CACHE__ENABLED`, the default).

### The drain barrier

`switch.sh` creates `/opt/ghsci/.apply-blocked` and waits for quiescence before
stopping anything. While the marker exists the API refuses **new** mutating
requests with `503` — checked inside the maintenance coordinator's state lock,
before the lease is counted, so nothing slips through between the check and the
lease. Reads are unaffected (they take no lease), and existing leases stay
counted, which is what makes the drain terminate.

Three signals must all clear, on two polls in a row, because none alone is
sufficient:

| Signal | Answers |
|---|---|
| `GET /api/v1/system/admission` → `shared_lease_count` | mutating requests still in flight |
| `GET /api/v1/system/admission` → `executing` | phases the API runs: the report phase (in the API process, no worker), and a phase whose worker exited but whose output is still publishing |
| `pgrep -u ghsci -f ghsci.orchestration.worker` | a worker, even one that outlived the API |

While the marker exists the workflow engine also starts **no new phase**: a run
between two phases keeps its next one pending, and the restarted API starts it.
Without that, a deploy passed the barrier in the gap between indicators and the
report and stopped the API one second into the report.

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

**Automatic.** A switch that fails after the API is stopped puts the release
that was serving back by itself:
- it flips `current` back;
- it reinstalls that release's unit files and nginx config;
- it restarts the API and health-checks it;
- it still exits non-zero, so the deploy reports the failure.

A failed health, readiness, `code_version`, frontend or nginx-reload check
triggers it.

A new `ghsci-app.conf` is installed and checked with `nginx -t` **before**
anything stops. A rejected config is put back immediately and the deploy fails
with the old release still serving. A config that passes is reloaded only after
the new release has passed every check. `/opt/ghsci/deploy` is refreshed only
after a successful switch, because root's watchdog runs those files.

**Manual**, to go back to the previous release on purpose:

```bash
deploy/switch.sh --rollback     # flip current back, restart, health-check
```

**Projects live in `global.sqlite` (ADR 0026).** Rolling back to a release from before it
loses every project and draft created or saved since the upgrade, because the old
code reads global tables that are now dropped. After that upgrade, roll back by restoring the
pre-deploy backup of `global.sqlite` (and, on the server edition, of Postgres), not by flipping the symlink.
The release that dropped those tables carries three destructive migrations (DuckDB global/0005,
Postgres 0026, SQLite control 0015), so the deploy is **held** until `deploy.sh --approve-destructive`;
check `backup_config.py status` first.

Both are application only. It never restores or overwrites a database, and it is **safe
only while every migration in the candidate is purely additive**: migrations apply
forward on startup and `MigrationRunner` refuses on checksum mismatch, but nothing
reverses them. **A migration that rebuilds or drops a table makes symlink rollback
unsafe and needs a database restore instead.** That used to be a rule to remember;
it is now checked three times (see
[Writing migrations that roll back](#writing-migrations-that-roll-back)):

- CI fails a destructive migration that does not declare itself
  (`make migration-lint`);
- `deploy.sh` builds a release whose **new** migrations are destructive and then
  **holds** it until a person runs `deploy.sh --approve-destructive`;
- `switch.sh` takes a pre-switch snapshot (an incremental off-host backup and a
  named restore point) of any release that brings migrations the serving release
  has not run, after the drain and before anything stops.

### The shared asset store

Hashed assets do **not** live in the release. `/opt/ghsci/current` flips
atomically but browser sessions do not: a tab holding the previous `index.html`
that lazy-loads a route chunk seconds after the flip asks for a filename the new
release does not contain, gets a 404, and the running UI breaks.

So `switch.sh` publishes `_app/immutable/**` into `/opt/ghsci/assets` — shared,
append-only, and served directly by nginx — *before* the symlink moves. Chunks
from older releases stay resolvable for as long as a tab might still be open.

`ghsci.tools.frontend_assets` owns all of it, and both the build and the switch
run the same implementation so they cannot drift:

```bash
# what release.sh records in the manifest
python -m ghsci.tools.frontend_assets digest  <build-dir>
# what switch.sh does before the flip
python -m ghsci.tools.frontend_assets publish <build-dir> /opt/ghsci/assets --manifest <manifest>
python -m ghsci.tools.frontend_assets verify-store   /opt/ghsci/assets --manifest <manifest>
# what deploy.sh does after pruning
python -m ghsci.tools.frontend_assets gc /opt/ghsci/assets --releases /opt/ghsci/releases --apply
```

Two properties worth knowing:

- **The filename is not the integrity boundary.** Vite names are content-derived,
  but Rollup's hash is truncated and not cryptographic. A file already in the
  store is compared byte-for-byte against the manifest; a mismatch **fails the
  deploy** rather than being skipped the way `cp -n` would. Writes land by
  atomic rename after verification, so a short write cannot become a corrupt
  asset served for a year under an `immutable` header.
- **Collection is mark-and-sweep, never mtime.** A chunk carried unchanged into a
  new build keeps its original mtime, so an age-only sweep would delete a file
  the live release still references. Marking reads the retained releases;
  anything unmarked survives a grace period (`GHSCI_ASSET_KEEP_DAYS`, default 14)
  that must exceed the longest realistic open-tab lifetime.

`deploy.sh` holds **one** lock across build → switch → prune → GC, because
pruning decides which releases are retained and marking reads exactly that set.
Children inherit it via `GHSCI_DEPLOY_LOCK_HELD` instead of taking their own.

### One-time migration to this layout

It cannot bootstrap itself: the drain barrier cannot protect the deploy that
introduces it. With no run in flight and no worker alive:

```bash
sudo systemctl stop ghsci-watchdog.timer ghsci-api
git clone --bare <repo> /opt/ghsci/source.git
# --bare omits remote.origin.fetch, so origin/main would never exist:
git -C /opt/ghsci/source.git config remote.origin.fetch '+refs/heads/*:refs/remotes/origin/*'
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
  Each failure is logged to journald under tag `ghsci-readiness`; fifteen minutes without a success pages.

Each tick then judges the operational conditions (backups, disk, memory pressure,
the TLS certificate) and sends the heartbeats, none of which restarts anything:
see [Alerting](#alerting).

**DB-deadlock recovery.** A readiness failure alone cannot be told apart from a legitimately
busy DB (a long apply holds the process-wide DuckDB lock), so it is **not** an automatic restart signal. Check
the admin-only `GET /api/v1/system/capacity`: active workers expose heartbeat age and resource consumption without
touching DuckDB. If `/health` is green, `/ready` fails persistently, and every active worker heartbeat is stale,
recover by hand:

```
journalctl -t ghsci-readiness -n 20     # confirm persistent readiness failure
journalctl -u ghsci-api -n 100          # look for an in-flight apply / stuck run
systemctl restart ghsci-api             # last resort — may drop in-flight apply work
```

Do not restart merely because every slot is occupied: a full worker pool queues
new phases intentionally. Follow the decision table in
[`runbooks/network-pipeline-operations.md`](runbooks/network-pipeline-operations.md).

**Corrupted global DuckDB.** (It holds only the layers manifest. Projects live in `global.sqlite`; restore that from backup, do not delete it.) If the journal shows `database has been invalidated because of a previous fatal
error ... must be restarted` (every write 500s while reads still work), the on-disk `global.duckdb` is corrupt
and a plain restart won't fix it — the file must be replaced. Run the committed reset script on the box:

```
sudo /opt/ghsci/deploy/reset-db.sh            # type-to-confirm; --yes to skip
```

It stops the services, deletes the DuckDB files + derived caches/uploads under `GHSCI_STORAGE__DATA_DIR`, and
restarts; the API rebuilds a fresh DB and re-seeds the example → first-run state. **Irreversible** — all projects,
runs, and uploads are destroyed.

**Orphaned smoke servers.** `release.sh` starts a real uvicorn to smoke-test each candidate. If one is ever
stranded — a SIGKILLed release, an OOM-killed runner, a reboot mid-deploy — it keeps running against a release
directory that pruning has already unlinked, so that disk is never reclaimed and nothing reports a problem.
Symptom: `pgrep -c uvicorn` far above 1, or `df` disagreeing with `du`. Run:

```
sudo /opt/ghsci/deploy/reap-orphan-smoke-servers.sh --dry-run   # list, kill nothing
sudo /opt/ghsci/deploy/reap-orphan-smoke-servers.sh             # TERM, then KILL survivors
```

It excludes the live server by MainPID (not merely by pattern) and refuses while a deploy holds `.deploy.lock`,
since that deploy's smoke server is not an orphan. Observed once at 23 strays holding 9 GiB of deleted releases,
caused by a missing `exec` in `release.sh` — fixed there, so this is now a safety net rather than routine
maintenance.

## Off-host backups

Until this section is provisioned, the Postgres cluster production runs on has no
backup at all, and the only identity backup is an hourly copy on the same disk. A
lost volume, a bad `DELETE` or a release whose migrations must be undone cannot be
recovered. What follows closes that against the pilot objectives in
[22_PRODUCTION_READINESS.md](architecture/22_PRODUCTION_READINESS.md) §1:
**recovery point ≤ 1 h, recovery time ≤ 4 h**.

| What | How | How often | Kept |
|---|---|---|---|
| The Postgres cluster | pgBackRest to an S3-compatible store, AES-256 encrypted before it leaves the box | a full on Sunday night, a differential the other six (`ghsci-pg-backup-{full,diff}.timer`, 01:47) | 8 fulls and 14 differentials: 8 weekly and 14 daily restore points |
| Every change in between (WAL) | `archive_command` → pgBackRest, asynchronous | continuously; a partly filled segment ships after `archive_timeout` (300 s) | back to the 14th newest backup: any moment of the last two weeks |
| Proof that WAL reaches the store | `pgbackrest check` (`ghsci-pg-archive-check.timer`) | every 15 minutes | — |
| `auth.sqlite` and `global.sqlite` | Litestream v0.3.13 to the same store, age-encrypted (`ghsci-litestream.service`) | continuously, within 10 s | 14 days of snapshots and WAL |
| The same two, on the box | `ghsci-auth-backup.timer`, unchanged | hourly | 14 generations |
| The grid files, `artifacts/<project>/grid/`, and the map's records and masks beside them in `rasters/` | rclone to the same store, encrypted before they leave the box with a passphrase of their own (`ghsci-grid-backup.timer`) | every 30 minutes, new files only | for ever (see below) |
| Proof that a backup restores | `deploy/restore_drill.py` (`ghsci-restore-drill.timer`) | monthly, once a first drill has passed by hand | `/var/lib/ghsci-backup/drills/` |

The values on the grid are in those files, and the database only names them, so a
restored database needs both. The map draws them by its records and masks, which only a
run writes, so they are copied too. A file never changes once written, and the copy
replaces and deletes nothing. A file a project dropped is therefore still there when
the database goes back to a moment of the last 14 days. **Do not give `grid/` a
lifecycle rule that expires objects by age**: it counts from the day a file was sent, so
a file dropped yesterday could be gone today.

Before a release that brings migrations, `switch.sh` adds an incremental backup
and a named restore point ([Rollback](#rollback)).

**Off until provisioned, but never silent.** Each unit above carries a
`ConditionPathExists=` on a file that only `deploy/install-backups.sh` creates, so
on a box without credentials they are skipped (not failed) and no deploy waits on
them. Meanwhile the watchdog logs, once an hour:

```
ghsci-ops: WARN: off-host backups are NOT configured (/etc/ghsci-backup/backup.env is missing): ...
```

and `switch.sh` says the same on every release that brings Postgres migrations.
`make backup-status` (or `python3 /opt/ghsci/deploy/backup_config.py status`)
prints the age of each kind of backup against its thresholds.

### What to provision, in order

Every secret is a **systemd credential**: a root-only file under `/etc/credstore`,
which systemd copies for each unit into a private directory that only the unit's
user can read. Secrets never go in `backup.env`, an `EnvironmentFile`, argv or a
config file. `deploy/systemd/ghsci-with-backup-credentials.sh` (installed as
`/usr/local/lib/ghsci/with-backup-credentials`) turns them into the variables
pgBackRest, Litestream and rclone read, for one process at a time.

1. **A bucket**, on an S3-compatible store that is off this host and off its
   storage (the university's object store or a provider's):
   - no lifecycle rule that expires objects. pgBackRest and Litestream apply their
     own retention, and a store-side expiry deletes WAL or grid files that a restore
     needs;
   - versioning or object lock if the store has them, so a compromised box cannot
     erase its own backups. Pair it with a noncurrent-version expiry of about
     14 days, or deleted backups stay billable for ever;
   - room for roughly the cluster size × 3 (eight weeks of compressed fulls and
     differentials) plus two weeks of WAL, and for every grid file ever made. Measure first:
     `sudo du -sh /var/lib/postgresql/17/main` and
     `sudo du -sch /mnt/work/ghsci/data/artifacts/*/grid`. CI's `ghsci_cert` database is in
     the same cluster, so it is backed up too.
2. **An access key** for that bucket only (list, get, put, delete), ideally only
   for the prefix in `backup.env`.
3. **Two passphrases**, each from `openssl rand -base64 48`: one for the Postgres
   backups and another for the grid files. Their copy runs as `ghsci`, the app's own
   user, who must not be able to read the database backups. Without its passphrase a
   backup is unreadable, so both go in the team's password manager as well as on the
   box.
4. **An age key pair** for the identity replicas: `sudo apt-get install age`, then
   `age-keygen -o identity.txt`. The public key (`age1…`) goes in `backup.env`.
   The private key (`AGE-SECRET-KEY-1…`) is a credential, and also goes in the
   password manager. The box needs it only to restore, never to replicate.
5. **The credentials**, one file each:

   ```bash
   sudo install -d -m 0700 /etc/credstore
   for name in ghsci-backup-s3-key ghsci-backup-s3-secret ghsci-backup-cipher-pass ghsci-backup-grid-pass ghsci-backup-age-identity; do
     echo "paste $name, then Ctrl-D"
     sudo sh -c "umask 077; cat > /etc/credstore/$name"
   done
   sudo ls -l /etc/credstore        # five files, -rw------- root root
   ```

   Ubuntu 22.04's systemd (249) loads these with `LoadCredential=`. On systemd 250
   or later they can also be encrypted at rest (`systemd-creds encrypt`) and
   loaded with `LoadCredentialEncrypted=` from a drop-in for each unit.
6. **The packages.** `sudo apt-get install pgbackrest rclone` (the first from
   apt.postgresql.org, where Postgres 17 already comes from; neither it nor
   Litestream can copy plain files). Litestream is pinned to v0.3.13, whose
   parser the rendered config is tested against (`litestream databases` accepts
   it and refuses a malformed age key). 0.5 changed the on-store format, and the
   age encryption this config relies on is 0.3's, so do not upgrade without
   checking both.

   ```bash
   curl -fLO https://github.com/benbjohnson/litestream/releases/download/v0.3.13/litestream-v0.3.13-linux-amd64.deb
   echo "9b05043523c1fb1c4f9800623adf0015683da7fdd55e19b9fe5d28f63fae96b4  litestream-v0.3.13-linux-amd64.deb" | sha256sum -c
   sudo dpkg -i litestream-v0.3.13-linux-amd64.deb
   sudo systemctl disable --now litestream.service   # the package's own unit; ours is ghsci-litestream
   ```
7. **The settings file.** It holds no secret:

   ```bash
   sudo install -d -m 0755 /etc/ghsci-backup
   sudo install -m 0644 /opt/ghsci/deploy/backup/backup.env.example /etc/ghsci-backup/backup.env
   sudoedit /etc/ghsci-backup/backup.env      # endpoint, bucket, region, prefix, the age1… key
   ```
8. **Install.** `sudo /opt/ghsci/deploy/install-backups.sh` checks the
   credentials and binaries, installs the wrapper, renders
   `/etc/ghsci-backup/{pgbackrest.conf,litestream.yml,rclone.conf}`, the cluster's
   `conf.d/ghsci-archive.conf` and its credentials drop-in, and reloads systemd.
   It restarts and enables nothing. Re-run it after any edit to `backup.env`.
9. **Turn archiving on.** This restarts Postgres, which drops every connection and
   any apply in flight, so pick a quiet moment:

   ```bash
   sudo systemctl restart postgresql@17-main
   sudo -u postgres psql -p 5433 -XAtc 'SHOW archive_mode'   # on
   ```
10. **Create the repository and prove the path.** `deploy/backup-run.sh` runs
    pgBackRest, Litestream or rclone by hand exactly as the units do, as the tool's own
    user with the credentials:

    ```bash
    sudo /opt/ghsci/deploy/backup-run.sh pgbackrest stanza-create
    sudo /opt/ghsci/deploy/backup-run.sh pgbackrest check    # a WAL segment reached the store
    ```
11. **The first full backup, then the schedule.** The full backup takes hours on a
    large cluster.

    ```bash
    sudo systemctl start ghsci-pg-backup-full.service        # journalctl -fu ghsci-pg-backup-full
    sudo /opt/ghsci/deploy/backup-run.sh pgbackrest info
    sudo systemctl enable --now ghsci-pg-backup-full.timer ghsci-pg-backup-diff.timer ghsci-pg-archive-check.timer
    sudo systemctl enable --now ghsci-litestream.service
    sudo systemctl start ghsci-grid-backup.service           # the first copy of the grid files
    sudo systemctl enable --now ghsci-grid-backup.timer
    sudo /opt/ghsci/deploy/backup-run.sh litestream snapshots /mnt/work/ghsci/data/auth.sqlite
    ```
12. **The first restore drill** ([next](#the-first-restore-drill)). Once it has
    passed: `sudo systemctl enable --now ghsci-restore-drill.timer`.

Three things to know once it runs:

- **A broken archive path fills a disk.** If the store is unreachable, WAL waits in
  `pg_wal` (on the root disk). Past `GHSCI_BACKUP_PG_ARCHIVE_QUEUE_MAX` (4 GiB)
  pgBackRest drops WAL rather than let Postgres stop. Recovery to a point in that
  gap is then impossible until the next full backup. The archive check stops
  passing, and the watchdog pages after two hours.
- **Never uninstall pgbackrest with `archive_mode = on`.** Each archive attempt
  would fail, nothing would drop WAL, and `pg_wal` would grow until the disk is full.
  To turn archiving off, comment out `archive_mode` in
  `/etc/postgresql/17/main/conf.d/ghsci-archive.conf` and restart Postgres.
- **Litestream starts a new generation when the API closes a database.** The API
  issues `wal_checkpoint(TRUNCATE)` on close. Nothing is lost, but each restart
  costs one fresh snapshot upload.

### The first restore drill

```bash
sudo python3 /opt/ghsci/deploy/restore_drill.py plan    # dry run: every command, nothing touched
sudo df -h /mnt/work                                     # room for one restored copy of the cluster
sudo python3 /opt/ghsci/deploy/restore_drill.py run     # or: sudo systemctl start ghsci-restore-drill
sudo cat /var/lib/ghsci-backup/drills/latest.json
```

The run restores the newest backup into `/mnt/work/ghsci-restore-drill`, starts a
scratch postmaster on port 5533 with a private socket and no TCP, restores the
grid files and both identity databases beside it, and starts a scratch API from the
serving release against all of them. Production is only read: an anchor
(`pg_current_wal_lsn()`) is taken and `pgbackrest check` is run. The scratch
postmaster has `archive_mode=off` on its command line, which beats anything the
restore brings back in `postgresql.auto.conf`, so it can never push WAL into
production's repository. Everything scratch is removed afterwards, and the logs
are kept in `/var/lib/ghsci-backup/drills/last-logs/`.

The drill **passes** only if every check in the evidence passes:

| Check | Means |
|---|---|
| `restored`, `reached_anchor` | the replay reached the WAL position production was at when the drill started |
| `archiver_healthy`, `rpo_within_objective` | archiving is not failing, so a crash loses at most `archive_timeout` (300 s) of writes: RPO ≤ 1 h |
| `rto_within_objective` | from the start of the drill to a ready API in under 4 h, measured (`rto.seconds`, split into restore, replay and API) |
| `api_ready`, `sample_query` | `/api/v1/ready` answered 200, and `/api/v1/projects` lists as many projects as SQL counts |
| `grid_files_restored` | every grid file the restored database names came back from the store; a file made in the last hour may be missing, and a lost one is named |
| `identity_restored`, `identity_off_host` | both identity databases came back from the off-host store and pass `integrity_check` |

A failed drill names the step and keeps going to clean up. Its evidence is
written all the same, and the watchdog pages on `"status": "fail"`. The first
drill is also the measurement the RTO row of §5 in
[22_PRODUCTION_READINESS.md](architecture/22_PRODUCTION_READINESS.md) asks for:
keep its `latest.json` with the release checklist.

### Restoring the database

Every restore below **stops the API** and replaces the cluster's data, including
CI's `ghsci_cert` (which is harmless). `--delta` restores in place and only rewrites
what differs, which is fastest and needs no second copy of the data. If the disk
has room to keep the broken state, move the data directory aside instead and drop
`--delta`. Anything written after the restore target is lost: tell users which
moment they are going back to.

**Undo a release's migrations.** This is the most likely case, and it is what the
pre-switch restore point is for:

```bash
sudo systemctl disable --now ghsci-deploy.timer ghsci-watchdog.timer
sudo systemctl stop ghsci-api
sudo cat /var/lib/ghsci-backup/pre-switch/<release-id>.json     # the restore point
sudo systemctl stop postgresql@17-main
sudo /opt/ghsci/deploy/backup-run.sh pgbackrest --delta \
    --type=name --target=ghsci-pre-<release-id> --target-action=promote restore
sudo systemctl start postgresql@17-main
sudo -u postgres psql -p 5433 -XAtc 'SELECT pg_is_in_recovery()'   # f once replay is done
sudo /opt/ghsci/deploy/backup-run.sh rclone copy --ignore-existing grid: data:   # the grid files, below
sudo /opt/ghsci/deploy/switch.sh --rollback      # the release that wrote that state
sudo systemctl enable --now ghsci-deploy.timer   # once main no longer carries the bad migration
```

**To a moment** (a bad `DELETE` at 14:03 UTC): the same, with
`--type=time --target="2026-10-25 14:00:00+00"`. **The newest state** (a lost
volume, a new host): install Postgres 17 + PostGIS, pgBackRest, the credentials
and `backup.env`, run `install-backups.sh` and then `backup-run.sh pgbackrest
restore`. After that, follow the bootstrap above.

**The grid files**, after any of these, before the API starts (`switch.sh --rollback`
starts it). It brings back every file the disk no longer has, so also what the database
at that moment names:

```bash
sudo /opt/ghsci/deploy/backup-run.sh rclone copy --ignore-existing grid: data:
```

The next run of each project removes the files it does not name. A deleted project has
no next run: remove its folder in `data/artifacts/` by hand when the database no longer
lists it. A file that is in
neither place is made again by running the project.

**The identity databases**, from Litestream. Stop the API and Litestream, restore
into the archive directory under a new stamp, and let `ghsci.auth.restore` do the
rest. It bumps the session generation and re-mirrors the activation marker, which
copying the files back would not:

```bash
sudo systemctl stop ghsci-api ghsci-litestream
stamp=$(date -u +%Y%m%dT%H%M%SZ)
for db in auth.sqlite global.sqlite; do
  sudo /opt/ghsci/deploy/backup-run.sh litestream restore \
      -o /opt/ghsci/backups/auth/$db.$stamp /mnt/work/ghsci/data/$db   # add -timestamp <RFC3339> for a moment
done
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.restore --stamp $stamp
sudo systemctl start ghsci-api ghsci-litestream
```

### Writing migrations that roll back

Migrations apply when the API starts and nothing reverses them, so **every
migration must leave the previous release working**. A rollback is a symlink flip
only while that holds. A change that breaks it is split into steps over
**separate releases**, called expand and contract:

1. **Expand**: add the new column, table or index next to the old one. The column
   is nullable or has a default, so the old release keeps writing.
2. **Migrate**: a release that writes both and reads the new one, plus a data
   migration that backfills. Rolling back past it is still a flip.
3. **Contract**: once no release on the box (`ls /opt/ghsci/releases`, and
   `.previous-release`) reads the old one, a migration drops it. This is the only
   destructive step, and it ships on its own, a release or more later.

A rename is the same three steps (add the new name, copy, drop the old one).
Tightening to `NOT NULL` is: backfill, then `SET NOT NULL` once no release writes
NULL.

`deploy/migration_lint.py` checks both trees for what breaks a rollback:
`DROP TABLE`, `DROP COLUMN`, `DROP INDEX` or `DROP CONSTRAINT` (unless the same
migration recreates it), dropping a view, function, type or policy, `RENAME`,
`ALTER COLUMN … TYPE`, `ALTER TYPE`, `SET NOT NULL`, `ADD COLUMN … NOT NULL`
without a default, `TRUNCATE`, `DELETE FROM` and `DETACH PARTITION`. CI fails on
any of these unless the migration declares it in its header, naming each rule
and the reason:

```sql
-- migration-lint: destructive drop-column -- contract step of #812; nothing
--     since release 2026-11-02 reads observation.legacy_flag.
ALTER TABLE @curated@.observation DROP COLUMN legacy_flag;
```

Declaring does not make the migration safe. It makes the deploy **hold** the
release: `deploy.sh` builds it, records `<sha> held`, and waits for
`deploy.sh --approve-destructive`. Approve after checking that
`backup_config.py status` is green, so the pre-switch snapshot will succeed.
History (the nine destructive migrations that shipped before the linter) is listed
in `deploy/migration-lint-baseline.txt`, and none of it can hold a deploy, because
every release on the box already ran it. The linter is lexical. It cannot see SQL
built at run time (`EXECUTE format(…)`) and does not judge tightening constraints
such as a new `UNIQUE` or `CHECK`, so review those by hand.

## Alerting

Nothing on this box can report the box being down. The watchdog and the frontend
monitor write to journald, and `ops-status.yml` runs on CI runners on the same
host (its 15-minute schedule fired only 5–8 times a day). Alerting therefore has
two halves: a **dead man's switch** that the box pings, and **probes from
outside**. Both are off until configured, and neither puts a secret in the
repository.

### Heartbeats

Use three checks on a healthchecks.io-compatible service: healthchecks.io itself,
or a self-hosted Healthchecks on another host.

| Check | Setting in `/etc/ghsci/ops.env` | Sent by | Period / grace | Fails when |
|---|---|---|---|---|
| liveness | `GHSCI_HEARTBEAT_URL` | the watchdog, at most once a minute | 1 min / 3 min | `/api/v1/health` did not answer and the API was restarted, or the pings stopped: box, timer or network down |
| ops | `GHSCI_OPS_HEARTBEAT_URL` | the watchdog, every 5 min | 5 min / 10 min | any [condition](#what-pages-and-what-only-warns) pages |
| frontend | `GHSCI_FRONTEND_HEARTBEAT_URL` | the frontend monitor, every 5 min | 5 min / 10 min | the public shell, an asset or the API version check fails |

`ghsci-heartbeat.sh` sends `<url>` for ok and `<url>/fail` for failing, with
what happened in the body. A change of state goes out at once, and an unchanged
one at most once per period. It never fails its caller, and it logs under
`ghsci-heartbeat` only when it cannot reach the endpoint.

1. Create the three checks with the periods above. Give each at least two
   integrations that reach an accountable person (email to the on-call list, and
   the team's chat channel).
2. Install the URLs, root-only (whoever has one can silence its alert):

   ```bash
   sudo install -d -m 0755 /etc/ghsci
   sudo install -m 0600 /opt/ghsci/deploy/ops.env.example /etc/ghsci/ops.env
   sudoedit /etc/ghsci/ops.env          # the three URLs; thresholds if needed
   ```
3. Nothing needs restarting. The next watchdog tick (30 s) and monitor run (5 min)
   read the file. The service should now show the last ping moving every minute.

**During a deploy**, `switch.sh` stops the watchdog from the drain until it
exits: 15 minutes by default, hours with `--drain-timeout`. For that time it keeps
the liveness heartbeat going itself, with "deploy in progress" in the body, and
stops when it exits (or within 20 s if it is killed). A long drain therefore
never looks like the box going down.

**Configure the ops check, not only liveness.** Without `GHSCI_OPS_HEARTBEAT_URL`,
a paging condition fails the liveness check instead, which is louder than nothing.
But then a page that lasts for days, such as a disk at 86%, keeps liveness "down",
and a box that dies during it raises no new alert.

### What pages, and what only warns

Every condition is judged by the watchdog every 30 s and logged under `ghsci-ops`
(`journalctl -t ghsci-ops`). A **warning** is logged at most hourly and rides in
the body of the ops check's ok ping. A **page** is logged at most every five
minutes and fails the ops check, so it reaches the integrations. Nothing here
restarts anything. Thresholds are §8 of
[22_PRODUCTION_READINESS.md](architecture/22_PRODUCTION_READINESS.md), and each
can be overridden in `ops.env`.

| Condition | Warn | Page | Setting |
|---|---|---|---|
| The API's event loop is wedged (`/health`) | — | at once: the API is restarted and liveness fails | — |
| `/api/v1/ready` failing | each tick, journald | after 15 minutes without a success | `GHSCI_WATCHDOG_READY_PAGE_AFTER_S` |
| Recovery point (newest WAL proven off the box) | 1 h | 2 h | [Off-host backups](#off-host-backups) |
| Newest copy of the grid files | 1 h | 2 h | [Off-host backups](#off-host-backups) |
| Base backup / local identity snapshot | 26 h / 2 h | 50 h / 4 h | — |
| Restore drill | 30 days, or never run | 45 days, or the last one failed | — |
| Litestream stopped | — | at once | — |
| Off-host backups not configured | hourly | — | — |
| Disk used, `/` and `/mnt/work` | 70% | 85% | `GHSCI_WATCHDOG_DISKS` |
| Host memory in use | 85% | 95% | `GHSCI_WATCHDOG_MEMORY_PCT` |
| Memory pressure (PSI `full avg60`: every task stalled) | 2% | 10% | `GHSCI_WATCHDOG_MEMORY_PSI` |
| TLS certificate the public URL serves (checked hourly) | < 21 days | < 7 days | `GHSCI_WATCHDOG_TLS_DAYS` |

`/mnt/work` is shared with other tenants and has run near 90%. Check `df -h` before
turning the ops check on. If that level is the norm, raise its numbers in
`GHSCI_WATCHDOG_DISKS` rather than live with a standing page, and treat it as the
reason to get a quota or a dedicated volume.

### Probes from outside

Heartbeats prove that the box can talk. They cannot see what a user sees from the
internet, because the frontend monitor checks the public URL from the box itself.
Probe from somewhere else as well, in one of two ways:

- **A hosted HTTP monitor** (UptimeRobot, Better Stack, the university's
  monitoring) with three keyword checks every minute, and its certificate alert
  at 14 days:

  | URL | Expect | Alert after |
  |---|---|---|
  | `https://ghsci.hpc4ai.unito.it/api/v1/health` | 200, body contains `code_version` | 2 failures |
  | `https://ghsci.hpc4ai.unito.it/api/v1/ready` | 200, body contains `"ready"` | 5 failures (a heavy apply fails it briefly) |
  | `https://ghsci.hpc4ai.unito.it/` | 200, body contains `/_app/immutable/` | 2 failures |

- **A second host you run.** `deploy/external-probe.sh` makes the same three
  checks plus the certificate, and pings its own heartbeat check (period 1 min,
  grace 3 min), so the probe's host dying is noticed too. It needs only bash,
  curl and openssl:

  ```bash
  # on the OTHER host
  sudo install -m 0755 external-probe.sh /usr/local/bin/ghsci-external-probe
  sudo install -m 0644 ghsci-external-probe.service ghsci-external-probe.timer /etc/systemd/system/
  printf 'GHSCI_PROBE_BASE=https://ghsci.hpc4ai.unito.it\nGHSCI_PROBE_HEARTBEAT_URL=https://hc-ping.com/<uuid>\n' \
    | sudo install -m 0600 /dev/stdin /etc/ghsci-external-probe.env
  sudo systemctl enable --now ghsci-external-probe.timer
  ```

  The units are in `deploy/external-probe/`, not `deploy/systemd/`, so `switch.sh`
  never installs them on the box they watch.

### Routing `ops-alert` issues

The issues `ops-status.yml` opens (`[ops] <what> is red`, label `ops-alert`) live
on GitHub, so GitHub can route them while the box is down:

- **Slack**: in the on-call channel, with the GitHub app installed,
  `/github subscribe healthysustainablecities/ghsci issues +label:"ops-alert"`.
  Only those issues are posted, with their comments and when they close.
- **Microsoft Teams**: with the GitHub app,
  `@GitHub subscribe healthysustainablecities/ghsci issues +label:"ops-alert"`.
- **Email**: each person on call watches the repository (Watch → Custom →
  Issues) and filters on `[ops]` in the subject.

None of these needs a secret or a workflow. A workflow that posted to a webhook
would run on this box's runners and go down with it, which is why it is not the
route.

### Verifying it: stopping the box raises an alert within 5 minutes

Do this after setup and after any change to the checks. Record the times with the
release checklist (§5, "Alerts reach an accountable on-call contact").

1. **A silent box.** This is safe at any time. Run
   `sudo systemctl stop ghsci-watchdog.timer; date -u`. The liveness check goes
   "late" after a minute and "down" at most four minutes after its last ping, and
   the notification must arrive within five minutes of the time printed. Then run
   `sudo systemctl start ghsci-watchdog.timer` and wait for the "up" notice.
   While the timer is stopped a wedged API is not restarted, so keep the test to
   those few minutes.
2. **A failing check**, which alerts at once:
   `sudo /opt/ghsci/deploy/systemd/ghsci-heartbeat.sh fail liveness "alert drill, ignore"`.
   The next watchdog tick sends ok again, also at once, because the state changed.
3. **From outside**, in a maintenance window: `sudo systemctl stop nginx` for three
   minutes. The external probe (or the hosted monitor) alerts. Then
   `sudo systemctl start nginx`.
4. **The whole box**: at the next planned reboot, note when it went down and when
   the alert arrived.

## Multi-user cutover (`disabled` → `enforced`)

**Done on hpc4ai.** `ghsci.hpc4ai.unito.it` runs `GHSCI_AUTH__MODE=enforced`
with the activation sentinel armed, so `switch.sh` refuses any release that does
not declare `supports_auth_enforcement`, and the API refuses to start in
`disabled` or `bootstrap` mode there. The sequence below is the record of that
cutover and the procedure for a new deployment.

`21_MULTI_USER.md`. Until the cutover a deployment runs **dark**: the code is
present, `GHSCI_AUTH__MODE=disabled`, and the API answers only its own machine.
Enforcement is a separate, deliberate operation with a maintenance window — not
a config flip.

**Why it cannot be a config flip.** Between "the auth code is deployed" and
"auth is safe to enforce" sit conditions no environment variable can check: are
all projects owned, does every owner id resolve to a real account, has the
uploads cutover run, is there an administrator who can actually get in, is there
a verified backup to go back to. `python -m ghsci.auth.activate` checks all of
them, and is the **only** writer of the activation sentinel.

### The sequence

Run in one maintenance window, on the box, in this order.

```bash
# 1. Deploy the auth-capable release, still dark. Nothing changes for users —
#    except that with sign-in off it answers only its own machine: a box that
#    serves users through nginx before its cutover needs
#    GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true in /opt/ghsci/.env
#    until step 12 (where it stops mattering; delete it then).
deploy/deploy.sh

# 2. Rehearse first. Every check below runs against real data and writes nothing.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.activate --dry-run

# 3. Switch to bootstrap mode and restart. Project APIs now answer 503 —
#    this is the maintenance window proper, keep it short.
#    (GHSCI_AUTH__MODE=bootstrap in /opt/ghsci/.env, plus SECRET_KEY and
#    TOTP_ENCRYPTION_KEYS — see .env.example for how to generate them.)
sudo systemctl restart ghsci-api

# 4. Mint the first administrator. Prints a one-time invite URL; no password
#    ever touches the command line or the shell history.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.bootstrap \
    --email you@your-institution.example

# 5. Open that URL in a browser: choose a password, then ENROLL TOTP and save
#    the ten recovery codes. Do not skip this — an administrator without
#    confirmed TOTP has no administrative privileges, by design.

# 6. Invite everyone else from the admin page (or POST /api/v1/admin/invites).
#    Delivery has two modes and `manual` is the default: the console shows the
#    invite URL and you pass it on yourself. To send it instead, set in
#    /opt/ghsci/.env and restart:
#      GHSCI_MAIL__MODE=smtp
#      GHSCI_MAIL__TRANSPORT=starttls   # or tls on port 465
#      GHSCI_MAIL__HOST=smtp.your-institution.example
#      GHSCI_MAIL__PORT=587
#      GHSCI_MAIL__FROM_ADDRESS=no-reply@your-institution.example
#      GHSCI_MAIL__USERNAME= / GHSCI_MAIL__PASSWORD=   # both, or neither
#    PORT is required EXPLICITLY under smtp, default or not: `tls` wants 465
#    and `starttls` 587, and inheriting the wrong half of that pair hangs until
#    the timeout with nothing in the log to say why.
#    GHSCI_AUTH__PUBLIC_BASE_URL must be set and HTTPS — the link is built from
#    it, and non-loopback HTTP is refused at startup. A HALF-configured mail
#    server fails startup on purpose: the alternative is discovering it at the
#    moment somebody is invited, long after the deploy that broke it. The
#    mirror image also fails: MODE=manual REJECTS transport/host/username/
#    password rather than ignoring them, so a mail server configured under the
#    wrong mode cannot sit there sending nothing.
#
#    USERNAME/PASSWORD belong in a systemd credential, not in .env:
#      systemd-creds encrypt --name=ghsci-smtp - /etc/ghsci/smtp.cred
#    then LoadCredentialEncrypted= in the unit and read it into the environment
#    at start. The password is a pydantic SecretStr, so it cannot be printed by
#    a startup diagnostic, and no API response carries mail configuration — but
#    neither of those protects a world-readable .env. Whatever holds it must be
#    owned by the service account and mode 0600, and it must never reach git.
#
#    Deliverability is the part that actually bites. Use a relay you are
#    authorised to send as, and put `from_address` on a domain whose SPF (and
#    DKIM, if the relay signs) authorises that relay — otherwise institutional
#    filtering silently bins the message. There is NO bounce processing and
#    there will not be: a message accepted by the relay and then discarded by
#    the recipient's filter is indistinguishable from `relay_sent` — which is
#    why the state is named for the relay and nothing here says "delivered".
#    The one signal
#    that does arrive is a hard rejection at RCPT TO, which the console shows
#    as "the mail server rejected that address".
#
#    A failed send never costs the invite: the invitation exists, the outcome
#    is recorded on its row, and the URL is still returned. Resend rotates the
#    token in place (POST /api/v1/admin/invites/{id}/resend) — the old link
#    dies at that moment, so tell anybody mid-signup to use the newest email.

# 7. Assign every existing project to the confirmed administrator. The
#    built-in example fixture stays unowned by design (every account has its
#    own copy), and activate expects that.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.bootstrap \
    --email you@your-institution.example --adopt-unowned

# 8. Stop serving. The next two steps open the databases directly.
touch /opt/ghsci/.apply-blocked      # admission barrier: refuse NEW applies
#    ...wait for in-flight applies to drain...
sudo systemctl stop ghsci-api

# 9. Move uploads under per-user roots. Rehearse, read the report, then commit.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.migrate_uploads --dry-run
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.migrate_uploads

# 10. Take the pre-cutover backup and verify it.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.backup
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.restore --list

# 11. Arm the sentinel. Refuses unless every validation passes.
sudo -u ghsci /opt/ghsci/current/venv/bin/python -m ghsci.auth.activate \
    --backup /opt/ghsci/backups/auth/auth.sqlite.<stamp> \
    --ownership-snapshot /opt/ghsci/backups/auth/ownership-precutover.json

# 12. GHSCI_AUTH__MODE=enforced in /opt/ghsci/.env, then:
rm -f /opt/ghsci/.apply-blocked
sudo systemctl start ghsci-api
sudo systemctl enable --now ghsci-auth-backup.timer
```

Then verify from a browser, signed in as a second, non-admin account: it sees
only its own copy of the built-in Las Palmas example (every account is created
with one), and a direct URL to somebody else's project returns **404**, not
403 — the API never confirms that a project it will not show you exists.

### What activation refuses, and why

| Refusal | What it prevents |
|---|---|
| Anything still holds the lifecycle lock | Validating data an API or worker is concurrently rewriting |
| A project database is leased | A worker mid-apply whose rows are not yet consistent |
| A project has no owner | A project unreachable for everyone once enforcement starts |
| An `owner_id` resolves to no account | The same, and unrepairable from inside the app |
| Files remain in the flat uploads root | A project whose config names a file nobody can read |
| No admin with **confirmed** TOTP | Every administrator locked out, permanently |
| Missing/corrupt backup, or a manifest mismatch | No way back |

Each one is a `FAIL` line in the report with the offending ids named; fix and
re-run. Nothing is written until all of them pass.

### Backups

`ghsci-auth-backup.timer` runs hourly and archives **two** databases:
`auth.sqlite` and `global.sqlite`. The second is not optional — it holds every
project, draft and config snapshot (ADR 0026) and the
legacy upload mapping catalog, which is the only record that can decide whether
a path referenced by a historical snapshot belongs to the person asking for it.
Restore identity without it and those snapshots are either unreadable or, worse,
resolvable by the wrong user.

Snapshots are taken with SQLite's online-backup API (no downtime), verified with
`integrity_check` **before** they are given their final name, and written `0600`
into a `0700` directory outside `data_dir` — a backup contains every password
hash and session fingerprint in the deployment.

These snapshots never leave the box. Off the box, `ghsci-litestream.service`
streams both databases, age-encrypted, to the store the Postgres backups use, and
a Litestream restore lands in this same directory, so `ghsci.auth.restore`
restores it ([Off-host backups](#restoring-the-database)).

```bash
python -m ghsci.auth.restore --list          # complete generations, newest first
python -m ghsci.auth.restore --stamp <stamp> # API and workers must be stopped
```

**Restoring by copying the files back is not supported.** The command does two
things a copy cannot: it bumps the session generation, so every cookie issued
after the backup was taken stops working — those are precisely the sessions of
users who may have been disabled since — and it re-mirrors the activation marker
from the sentinel, without which an activated box comes back refusing to serve.

### Rollback

After activation, `switch.sh` **refuses** any release whose manifest does not
declare `supports_auth_enforcement`. A pre-auth build would serve every project
in the deployment to anyone who can reach the host, and nothing in its own code
would object. Roll back only to auth-capable releases.

If you must go further back, that is the offline break-glass procedure and it
starts by taking the box off the network:

1. Deny all traffic at nginx (`return 444;` in the server block) and reload.
2. Stop `ghsci-api`.
3. Take a backup you have verified (`ghsci.auth.backup`, then `--list`).
4. Remove the sentinel (`/opt/ghsci/.auth-enforced`) — this is the one supported
   reason to touch it by hand, and it re-exposes every project.
5. Switch to the older release, set `GHSCI_AUTH__MODE=disabled`, start the API.
6. Restore nginx **only** once you have confirmed the host is not publicly
   reachable, or that unauthenticated access is acceptable for its audience.
   This check is yours: a pre-auth release has no guard of its own. (A current
   release in `disabled` mode refuses every browser coming through nginx until
   `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` is set.)

## Privacy: the notice, logs and requests about personal data

The app publishes a privacy notice at `/privacy`, readable signed out and linked
from the request-access form and the account menu. It is rendered from
`GET /api/v1/privacy`, which states what the **application** does from the
settings it enforces (session lifetimes, when handled access requests and
expired invitations are swept, which sign-in providers and mail relay can
receive data). What only the **operator** knows comes from the
`GHSCI_PRIVACY__*` settings, and every one left unset is shown as "the operator
of this deployment has not stated …" — the app never fills one in.

Signed-in people download what the app holds about them and close their own
account under Preferences → Account (`GET /api/v1/auth/me/export`,
`DELETE /api/v1/auth/me`; [21_MULTI_USER.md](architecture/21_MULTI_USER.md)
§9.4).

### Owner actions

None of these is needed for a release to run, and none has to happen at a
deploy: with all of them left for later, the app runs as before, the notice
says "not stated" for each operator statement, and the host keeps its logs as
it does now, less uvicorn's second access line per request, which the release's
own unit drops. `deploy/.env.production.example` carries every setting below,
commented out, for when they are done.

**1. State who you are.** In `/opt/ghsci/.env`, then restart `ghsci-api`. These
are statements about the institution running the box, so nothing here suggests
values — write what is true for this deployment, and leave out what does not
apply (a deployment with no data protection officer says so by leaving it unset):

```bash
GHSCI_PRIVACY__CONTROLLER_NAME="…"          # who decides why and how data is processed
GHSCI_PRIVACY__CONTROLLER_CONTACT="…"       # where requests about personal data go
GHSCI_PRIVACY__DPO_CONTACT="…"              # the data protection officer, if there is one
GHSCI_PRIVACY__LEGAL_BASIS="…"              # e.g. the GDPR Art. 6(1) basis you rely on
GHSCI_PRIVACY__HOSTING_PROVIDER="…"         # who runs the machine
GHSCI_PRIVACY__THIRD_COUNTRY_TRANSFERS="…"  # does data leave the EEA, and on what safeguards
GHSCI_PRIVACY__SUPERVISORY_AUTHORITY="…"    # the authority people may complain to
```

**2. Bound the logs, and keep only the network of a visitor's address.** Three
files under `deploy/`, installed by hand because they configure the host, not
the release. Each one's header says what it does and why:

```bash
# The system journal: 14 days, host-wide (journald retains per namespace, not per unit).
sudo install -D -m 0644 deploy/journald/ghsci-retention.conf \
    /etc/systemd/journald.conf.d/ghsci-retention.conf
sudo systemctl restart systemd-journald
systemd-analyze cat-config systemd/journald.conf | grep -E 'MaxRetentionSec|MaxFileSec'

# nginx: a log format with the client address cut to its /24 (IPv4) or /48 (IPv6).
# HTTP-level, so it cannot live in ghsci-app.conf (included inside `server`).
sudo install -m 0644 deploy/nginx/ghsci-privacy-http.conf /etc/nginx/conf.d/ghsci-privacy.conf
# then, in the vhost's server block, after `include /etc/nginx/ghsci-app.conf;`:
#     access_log /var/log/nginx/access.log ghsci_privacy;
sudo nginx -t && sudo systemctl reload nginx
sudo tail -n 3 /var/log/nginx/access.log      # addresses now end in .0 or ::

# nginx's rotation: 14 days, by count and by age. Replaces the distro's file.
diff /etc/logrotate.d/nginx deploy/logrotate/nginx   # expect the header and `maxage 14`
sudo cp /etc/logrotate.d/nginx /etc/logrotate.d/nginx.distro
sudo install -m 0644 deploy/logrotate/nginx /etc/logrotate.d/nginx
sudo logrotate --debug /etc/logrotate.d/nginx
```

Then tell the notice what is now true, and restart the API:

```bash
GHSCI_PRIVACY__LOG_RETENTION_DAYS=14
GHSCI_PRIVACY__ACCESS_LOG_ADDRESSES=network
```

`ghsci-app.conf` deliberately does not name the `ghsci_privacy` format: a box
without the snippet would then fail `nginx -t`, and every deploy with it. The
deploy installs `ghsci-api.service`, which now runs uvicorn with
`--no-access-log` — with `--proxy-headers` its own access line wrote each
visitor's whole address into the journal next to nginx's line for the same
request. Entries written before these changes keep full addresses until they
age out (at most 14 days after installing). nginx's **error** log has no format
to change and still names whole addresses (`client: …`); the rotation above is
its only bound. If you change the 14 days, change the journald drop-in, the
logrotate file and `GHSCI_PRIVACY__LOG_RETENTION_DAYS` together —
`tests/unit/test_privacy_host_files.py` holds the shipped files to one value.

**3. State how long backups keep copies.** An erased account stays in backups
taken before the erasure until they age out; nothing deletes it from them. Set
`GHSCI_PRIVACY__BACKUP_RETENTION_DAYS` to the **longest** any backup that holds
account or project data is kept, and the notice and the account-deletion
confirmation both state it:

| Backups installed | Longest copy | Set |
|---|---|---|
| Only `ghsci-auth-backup.timer` (this release: hourly, 14 generations of `auth.sqlite` and `global.sqlite`) | 14 hours | `1` |
| Plus the off-host Litestream replicas of the same two files, once the off-host backups (ENG-1) are provisioned: 14 days of snapshots and WAL | 14 days | `14` |
| Plus their pgBackRest backups of a Postgres project store: 8 weekly fulls, so a full is kept up to 8 weeks | 56 days | `56` |

Whatever else copies the data — a VM snapshot, the institution's own backup of
the volume — counts too, and only you can see it.

### Requests made by email

An emailed request is answered with the console and the routes below; none
needs a shell on the box. GDPR asks for an answer within a month. Before acting,
check the request comes from the address on the account (a reply from that
address will do).

- **A copy of their data.** If they can sign in, Preferences → Account →
  *Download my data* is the complete answer, and it is the person's own file. If
  they cannot (a disabled account, a lost password), re-invite the address with
  purpose `account_recovery` (21_MULTI_USER.md §4.5) and they download it
  themselves; an
  administrator otherwise sees the account's record and projects in the
  console (`GET /api/v1/admin/users/{user_id}`,
  `GET /api/v1/admin/users/{user_id}/projects`). Someone with no account has at
  most an access request: the console's Access requests page shows it.
- **Security events.** The audit records are lines in the API's journal
  (`journalctl -u ghsci-api`), kept for the journal's retention. In this
  release's log formats they carry the event name and its outcome but not the
  account id — the JSON formatter keeps only allow-listed fields and `audit` is
  not one — so they cannot be picked out per person. Say so in the reply.
- **Correcting the address.** An account's address cannot be edited: invite the
  new address, transfer the projects to it
  (`POST /api/v1/admin/projects/{project_id}/transfer`), then delete the old
  account.
- **Deleting the account.** If they can sign in, Preferences → Account → *Delete
  my account*. Otherwise the console's *Delete account*
  (`DELETE /api/v1/admin/users/{user_id}`, recent MFA). Both are the same
  durable deletion: the account is frozen and signed out at once, then its
  projects, their data and its uploads are deleted, then the identity; the
  console shows it until it finishes, and *Retry* resumes one that stopped.
  Invitations it sent stay valid for their recipients, access requests from its
  address are kept without the address, and the deletion record keeps only ids
  and dates ([21_MULTI_USER.md](architecture/21_MULTI_USER.md) §11a).
- **Someone with only an access request.** Dismiss it in the console
  (`PATCH /api/v1/admin/access-requests/{request_id}`); the sweep deletes it
  `GHSCI_AUTH__ACCESS_REQUEST_RETENTION_DAYS` (90 by default) after it was
  handled. No route deletes it sooner.
- **Logs and backups** are not edited for one person: they expire on the
  schedules above, and the reply should say when. **After restoring an identity
  backup**, any account erased since that backup was taken is back — delete it
  again before reopening the box. Keep the list of erasures you have carried out
  (date, account id, request) for exactly that, and for the accountability GDPR
  asks of you.

## Operating envelope and tuning (multi-user)

`21_MULTI_USER.md` §8.4. The API runs **one** uvicorn worker and one
process-wide DuckDB serializer, so these are the knobs that matter once more
than one person is using the box.

Before switching a release, run `make network-deployment-gate` from its source
tree (or invoke `python -m ghsci.tools.network_deployment_gate` from the installed
wheel). It validates the actual host RAM/data-volume capacity and performs a
non-destructive parent-death recovery drill without contacting external services.

| Setting | Default | Multi-user guidance |
|---|---|---|
| `GHSCI_SERVER__DB_MAX_PENDING_REQUESTS` | `16` | Raise to 32–48. An admission bound, not a resource bound — this is the one beta testers hit first. |
| `GHSCI_SERVER__DB_MAX_CONCURRENT_EXECUTION` | `8` | Raise to 12–16; must stay ≤ pending. A thread cap, not the serializer. |
| `GHSCI_SERVER__DB_ADMISSION_TIMEOUT_S` | `2.0` | Raise to 4–5. A slow layers-manifest build legitimately exceeds two seconds. |
| `GHSCI_EXECUTOR__INDICATOR_WORKERS` | `1` | **Set to 4 on this (PostgreSQL) deployment** — measured 1.24x on London, byte-identical results, and 8 is worse than 4. Leave at 1 on an embedded DuckDB deployment, whose process-wide write lock is what made sequential optimal there. Memory is *not* linear in workers as previously documented: the shared artifact cache dominates and is shared within a run, so 11.51 -> 12.35 GiB, +7.3%. |
| `GHSCI_EXECUTOR__MAX_CONCURRENT_APPLIES` | `3` | The memory ceiling. Each apply peaks near 4 GB; over the cap a phase queues rather than failing. |
| `GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES` | `25769803776` | Hard process-tree RSS limit, 24 GiB. Deliberately loose: it exists to stop a runaway process taking down a shared host, not to police normal work. Raised twice after a real city exceeded it — Rome hit the 12 GiB ceiling at 12.02 GiB. `0` disables. |
| `GHSCI_EXECUTOR__HOST_MEMORY_RESERVE_BYTES` | `2147483648` | Held for API/OS. Installed RAM derives a stricter worker-slot limit automatically. |
| `GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES` | `42949672960` | Hard allocated scratch growth per worker, 40 GiB. The columnar reader spills up to 20x the PBF, more as its memory limit falls, so this trades against the memory ceiling. Free space also limits live worker slots; `0` disables both controls. |
| `GHSCI_EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE` | `configured` | `configured` runs each project's own backend; `legacy_osmnx_xml` is the emergency rollback. The retired `canary` value stops the API from starting. |
| `GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE` | `oracle` | Builder of the `legacy_v4_16` street network: `auto` builds it on arrays (same network bit for bit, far less time and memory) and hands OSMnx what the arrays cannot promise an equal result for; `oracle` builds it with OSMnx. Fold-only: the way back to OSMnx without sending other projects to the slow builder. |

The immutable-release switch applies narrow migrations to the persistent host
`.env` before restarting the API. It upgrades only the retired shipped defaults
for the worker envelope (12→24 GiB memory and 20→40 GiB scratch); absent settings
use the current application defaults, and operator-customized values are never
rewritten. This is required because `/opt/ghsci/.env` intentionally survives
every release and would otherwise pin an obsolete ceiling indefinitely.

**Honest envelope:** 5–20 registered users is fine; **5–10 simultaneously
active** (browsing results, editing config) is the comfort zone with the
settings above; **2–3 simultaneous applies** is the ceiling and it is
memory-bound. On a smaller host the API automatically admits fewer (possibly
zero) workers; inspect `/api/v1/system/capacity` before go-live. A user mid-apply loses Explore for *that* project for roughly
fifteen minutes — the UI shows a "building" state for exactly this.

## Server edition: Postgres/PostGIS storage

The same application with the storage adapter swapped (ADR 0007, ADR 0008).
Selecting it is two settings:

```bash
GHSCI_EDITION=server                  # loads the overlay AND defaults storage to Postgres
GHSCI_STORAGE__DSN=postgresql://ghsci_app@db.internal:5432/ghsci
```

The server edition's storage default IS Postgres — that is what the edition is
for, so it no longer takes a third variable to say the obvious. A
server-edition install that wants the embedded engine says so explicitly
(`GHSCI_STORAGE__BACKEND=duckdb`), and an explicit backend always wins over
the default. Missing the DSN fails at startup with the setting named. The
reverse misconfiguration also fails loudly: `backend=postgres` without the
overlay is an unknown name, refused at startup with the registered names
listed. There is no way to be half-switched.

The DSN carries the password and is therefore never logged. Keep it in the
same 0600 `.env` (or systemd credential) as the auth secrets above.

### Least-privilege runtime role (optional, multi-user preparation)

Migration 0006 creates `ghsci_app` — a login role with row-DML grants only
(no DDL, `NOBYPASSRLS`) that the fail-closed tenant policies apply to. A
single-tenant deployment ignores it: the privileged DSN stays unfiltered
(ENABLE without FORCE) and nothing changes.

The migrator only needs CREATEROLE if `ghsci_app` does not exist yet. Create it
once per cluster as a privileged role and the bootstrap runner skips 0006's
`CREATE ROLE` block, so migrations can run as a least-privileged role — which
is what 0006's own header always promised and, until the runner learned this,
no deployment could actually do:

```sql
CREATE ROLE ghsci_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS LOGIN;
```

If the role is missing and the migrator cannot create one, bootstrap refuses
with that exact statement in the message rather than a bare "permission denied
to create role" from somewhere inside a 200-line migration.

To point the runtime pool at it instead:

```bash
sudo -u postgres psql -d ghsci -c "ALTER ROLE ghsci_app PASSWORD '<generated>'"
# pg_hba: allow ghsci_app from the app host, password auth
GHSCI_STORAGE__APP_DSN=postgresql://ghsci_app:<generated>@db.internal:5432/ghsci
```

Schema bootstrap keeps using the privileged `GHSCI_STORAGE__DSN` (the
migrator); the pool moves to `APP_DSN`. Set it on the **API process only**,
and know the standing limitation before you do:
system-context paths — the deletion reconciler, orphan sweeps, account
deletion — run with no request principal, and under fail-closed RLS their
reads match zero rows, so deletion stages would silently report success with
every row retained. Until the system-principal design lands (architecture v2
§11.G), `APP_DSN` is unsupported for any deployment that deletes projects.

### What the server must already have

- **PostgreSQL 15 or newer.** Not a preference: migration 0002 creates a
  `NULLS NOT DISTINCT` unique index, which does not parse on 14. A 14 cluster
  fails on first bootstrap, not at some later moment.
- **PostGIS 3.4 or newer, built against GEOS 3.8 or newer, already
  created.** The grid's overview blocks dissolve with `ST_CoverageUnion`
  (PostGIS 3.4, GEOS 3.8): on an older PostGIS the function does not exist and
  every overview tile and block-pyramid build fails. Nothing uses
  `ST_CoverageSimplify`, which would need GEOS 3.12; production runs PostGIS
  3.6 on GEOS 3.10. Check with
  `SELECT postgis_full_version();`.

  `CREATE EXTENSION postgis` needs privileges the application role should not
  have, so it is the operator's one-time act, not a migration's:

  ```bash
  sudo -u postgres psql -d ghsci -c "CREATE EXTENSION IF NOT EXISTS postgis"
  ```

- **A database and an ordinary role.** The role needs to create schemas and
  tables in its database and nothing beyond that — no superuser, no
  `CREATEDB`. Everything schema-shaped the application needs, it makes itself.

### What startup does with them

On first open the adapter creates its schemas and applies its migrations
(`0001`…, tracked in a `_migration` ledger), under an advisory lock keyed on
the schema name — two workers starting together do not race, and a second
process opening the same deployment reapplies nothing. There is no separate
migrate step to run or forget: a new release applies what is new at startup,
the same contract the DuckDB edition has.

`GHSCI_STORAGE__SCHEMA_NAME` (default `ghsci`) names the deployment inside
the cluster. Two deployments can share one server precisely because they
cannot both be `ghsci`; everything this deployment owns carries that prefix.
It is a namespace per *deployment*, never per project — every project of one
deployment lives in the same schema set (ADR 0008 D1).

Postgres holds the rows; the filesystem keeps everything else. `data_dir`,
uploads, PMTiles artifacts, worker scratch and the whole executor envelope
above apply unchanged, so the scratch/memory table in the previous section is
still the one to tune. `queue.backend` stays `local`: runs are subprocesses
of this API process, same as the community edition.

### Bringing existing DuckDB projects along

Switching does not have to mean starting over. With the API **stopped**:

```bash
python -m ghsci_server.migrate --data-dir /opt/ghsci/data \
    --dsn "$GHSCI_STORAGE__DSN" --all
# or --project <id>, repeatable. The DSN is the owner/maintenance one, never ghsci_app.
# Add --target-data-dir <folder> when the server's data folder is not --data-dir.
```

It lists projects from the SQLite control plane (`global.sqlite`, the same
file in both editions, so it travels as is; the first open imports any
legacy DuckDB projects), writes each project's anchor row on the target, and
copies every project-scoped table, ids preserved so foreign keys survive, one
transaction per project. Run it as the service user
(`sudo -u ghsci`): it writes `artifacts/` on the server, and the API must be able to
write there afterwards.

The copy reads the source through a read-only connection, and refuses to run while the
API still holds the files. **One write may come first:** a project this release has not
opened yet is upgraded in place, which deletes its grid values and its results. Keep a
copy of its project file if you may go back to the earlier release. A project the tool
refuses, because it is already on the server or not in the control plane, is not touched.

The values on the grid are files, `data/artifacts/<project>/grid/`, and they are
data. The tool checks each one the project uses against its digest, and copies it
when the server has another data folder. A missing or damaged file stops the move
of that project, by name, and nothing of it stays on the server: open the project
on the desktop, repair it in Settings, Maintenance, run it again, and repeat the
move. A run makes only the results of its own travel mode again; for a lost result of
another one, clear the project's results first. The map's records are made on the
server at the end. With another data folder, copy `global.sqlite`, the uploads and
the report files there yourself: nothing else is copied.

Verification is built in and is not a row count: after the copy, the tool
computes the repositories' own content digests on BOTH engines — the same
digests the cross-backend parity suite trusts — and fails loudly on any
disagreement. A project that already exists on the target is refused, never
overwritten; the fix for a partial failure is deleting it there (through the
API's own project deletion) and re-running.

Two translations happen in flight, both invisible when they work: every
feature is stamped with its layer's SRID (the Postgres schema refuses SRID 0,
and `sample_point` lives in the network's metric CRS, not 4326), and DuckDB's
naive-UTC timestamps are made explicitly UTC so the server's `TimeZone`
setting cannot shift them. Derived state is deliberately NOT copied: the
registry-synced catalog tables re-sync from code at startup, and the layers
manifest rebuilds lazily. Migrated in-flight runs sweep as orphaned on first
startup — correctly, since the process that launched them is gone.

### Session and pool guards

Set per physical connection at the adapter's own initiative; the defaults are
the deployed values unless overridden.

| Setting | Default | What it protects |
|---|---|---|
| `GHSCI_STORAGE__POOL__MIN_SIZE` | `1` | Connections kept warm; the first request after idle pays no setup. |
| `GHSCI_STORAGE__POOL__MAX_SIZE` | `10` | Ceiling on this process's concurrent connections. Deliberately small: the failure it prevents is exhausting the server's `max_connections`, which is worse than queueing briefly. Raise it against a known server limit, not speculatively. |
| `GHSCI_STORAGE__POOL__TIMEOUT_S` | `30` | Bounded wait for a free connection. Unbounded would turn pool exhaustion into a hang that looks like a slow database. |
| `GHSCI_STORAGE__POOL__IDLE_IN_TRANSACTION_TIMEOUT_S` | `300` | Kills sessions parked IDLE IN TRANSACTION. An abandoned transaction pins xmin and stops autovacuum across the whole database while nothing in the application looks wrong. `0` disables. |
| `GHSCI_STORAGE__POOL__STATEMENT_TIMEOUT_S` | `0` (off) | The API pool's ceiling. Off deliberately: a timeout short enough to catch a runaway read would kill legitimate long statements. An operator's knob for a deployment that has separated the workloads. |
| `GHSCI_EXECUTOR__STATEMENT_TIMEOUT_S` | `1800` | The apply workers' ceiling: one runaway statement fails after 30 minutes instead of holding its run until the two-hour run ceiling (a London re-run once spent 98 minutes in one query). `0` disables. |

Every session identifies itself from the moment it exists — pooled
connections as `application_name=ghsci-server-api` (or `-worker` in the
apply worker process) — so on a shared cluster `pg_stat_activity` attributes
load, lock waits and runaway queries to this deployment and the process role that caused them,
instead of to an anonymous client.

### Slow-query plans (auto_explain)

`deploy/postgres-auto-explain.sh` makes PostgreSQL log the execution plan of
any statement in the GHSCI database slower than a threshold. Run it on the
server as root; it is idempotent and every setting lives in the script.

```bash
sudo /opt/ghsci/deploy/postgres-auto-explain.sh apply permanent
sudo /opt/ghsci/deploy/postgres-auto-explain.sh verify
```

- **What it does.** It runs `ALTER DATABASE ghsci SET ...`, never
  `ALTER SYSTEM`. This keeps CI's certification database on the same cluster
  out of the log, and the settings in the repository instead of drifting on
  the host.
- **Before applying,** it proves `auto_explain` loads (a library that does not
  would break every new connection) and adds it to the existing
  `session_preload_libraries` instead of replacing them.
- **After changing the preload list,** it opens a new session. If that fails,
  it restores the previous list (from the `postgres` database, which the
  setting does not affect) and stops.
- **`permanent`** logs statements over 60 s, without ANALYZE.
- **`diagnostic`** is for a measured window:
  - statements over 5 s, with ANALYZE (no per-node timing), buffers and WAL;
  - `apply diagnostic 60` reverts itself to `permanent` after 60 minutes;
  - it refuses to start with under 2 GiB free in `/var/log/postgresql`.
- **Never logged:** parameter values (`log_parameter_max_length = 0`). GHSCI
  binds arrays of millions of ids, geometries and JSON documents.
- **When it takes effect:** settings apply to new sessions.
  - The API's pooled connections recycle within an hour or at the next deploy.
  - Restart `ghsci-api` sooner only when no run is in flight, because stopping
    the API kills a running apply worker.
  - Each apply worker connects fresh per run.
  - `verify` checks the settings from a session using the application's own
    DSN, and lists the sessions that predate the change.
- **Where plans go:** to the server log,
  `/var/log/postgresql/postgresql-17-main.log`, rotated weekly with ten
  compressed copies.
- **Limitation:** a plan is logged only when its statement completes. A
  statement that is cancelled or hits the worker's 30-minute ceiling leaves
  only its text in the log; explain it by hand with `EXPLAIN (GENERIC_PLAN)`.
- **Undoing it:** `remove` takes `auto_explain` out of the preload list and
  resets its settings.

### Switching is not migrating

Selecting `postgres` points the application at an empty deployment. Nothing
moves: a project applied under DuckDB does not exist under Postgres, and
switching back finds the DuckDB data exactly where it was. There is no
cross-engine data migration tooling; the supported path for content is to
re-apply projects from their configuration. Rollback is therefore the two
settings reverted and a restart — safe at any moment, because neither store
was ever written by the other engine.

### Verifying a deployment

- The contract suite runs against a real cluster when
  `GHSCI_TEST_POSTGRES_DSN` is set — point it at a scratch database, never at
  the deployment: it creates and drops per-test schemas.
- The performance certification has a server half: the `prepare` step of
  `tests/perf/certify_indicator_execution.py` takes `--backend postgres`
  (ADR 0007 invariant 5; same seeded data as the DuckDB half, comparable row
  for row).
- End to end, the cheap check is the same as every deploy above —
  `curl -fsS localhost:8000/api/v1/health` — and proof the right backend is
  serving it is one query away:

  ```bash
  psql -d ghsci -c "SELECT DISTINCT application_name FROM pg_stat_activity WHERE application_name LIKE 'ghsci%'"
  ```

  Rows appear here only if this application opened them.

### Known limits of the adapter

- `aggregate_by_parent` supports `mean` only — identical to the DuckDB
  baseline's v1 scope, kept identical on purpose.
