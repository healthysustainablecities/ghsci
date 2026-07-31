# Deploying GHSCI

GHSCI runs as **one web-serving process**: the **API** (FastAPI/uvicorn), which
serves the built SPA as well. Client code calls relative `/api/...`, so the
browser is same-origin and there is no CORS and no proxy hop. No Docker.

```
browser ─▶ nginx (TLS)
             ├── /_app/immutable/* ─▶ shared asset store, straight off disk
             └── /*                ─▶ uvicorn (127.0.0.1:8000)
                                        ├── /api/*  the API
                                        └── /*      the SPA shell + deep links
           uvicorn persists DuckDB + uploads under GHSCI_STORAGE__DATA_DIR (./data)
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
- Tippecanoe 2.x (`tippecanoe` on PATH) for build-once PMTiles. If it is absent,
  applies remain correct but log a warning and maps use the slower dynamic-MVT
  fallback.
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
cd svelte && npm ci && npm run build && cd ..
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

**TLS and static assets:** terminate HTTPS with nginx (or the platform's load
balancer) in front of uvicorn. Two locations, both in
[`deploy/nginx/`](../deploy/nginx/):

- `^~ /_app/immutable/` — served from the shared asset store on disk, with
  `gzip_static`, a one-year `immutable` cache header and `try_files $uri =404`.
  Only nginx can use the `.gz` files the build produced; Starlette's
  `StaticFiles` does no precompressed content negotiation, so routing these
  through uvicorn would ship every asset raw — 2954 KiB instead of 885 KiB.
- `/` — everything else proxied to uvicorn, with the SSE-safe settings in
  `ghsci-proxy.conf` (shared with the transitional config so the two topologies
  cannot drift).

`gzip_static` needs nginx built `--with-http_gzip_static_module`, which — unlike
plain `gzip` — is not universally compiled in. `switch.sh` asserts it before
switching, and CI asserts it too.

**Filesystem permissions.** Releases are hardened to `0750`/`0640`, so nginx
cannot read them — and must not need to. It serves only `/opt/ghsci/assets`,
which holds public web assets at `0755`/`0644`. Do **not** add `www-data` to the
`ghsci` group: that group reads databases, uploads and configuration, none of
which nginx has any business seeing.

## Notes

- **Same origin ⇒ no CORS.** The browser only ever talks to one origin; client
  code uses relative `/api/...`, so nothing changes moving local → remote.
  `CorsSettings.allow_origins` therefore ships **empty**. CORS governs what
  *another* origin's JavaScript may read from a response — it is not a CSRF
  control and should not be described as one.
- **Interactive docs are off in production** (`GHSCI_SERVER__ENABLE_DOCS=false`).
  Swagger UI's "Try it out" issues real mutating requests from the visitor's
  browser, and v1 ships no authentication, so on a reachable host `/docs` is a
  control panel rather than a reference page. It grants nothing the open API does
  not already, but there is no reason to publish it. `/openapi.json` is unaffected.
- **Storage:** `GHSCI_STORAGE__DATA_DIR` is the single storage location — the
  DuckDB paths derive from it. `GHSCI_STORAGE__UPLOADS_DIR` is a required upload
  sandbox. Back up by copying the data dir while no apply is running (see
  `docs/architecture/16_SECURITY_AND_DEPLOYMENT.md`).
- **Migrations** apply automatically when the API starts (`create_app_from_deployment`).
- **Every writable path must be ABSOLUTE under an immutable release.** The
  release directory is `chmod -R a-w`, and `WorkingDirectory=/opt/ghsci/current`,
  so any relative default resolves inside it and fails at startup.
  `GHSCI_LINEAGE__FILE_PATH` is the one that bites — it defaults to the relative
  `logs/openlineage` and takes the API down with
  `PermissionError: [Errno 13] Permission denied: 'logs'`. `data_dir`,
  `uploads_dir` and `cache.dir` are already absolute in the production template
  for the same reason.
- **OpenAPI contract:** `openapi.json` is committed; regenerate it and the typed
  frontend client with `make generate-api` whenever the API changes.

## Server (hpc4ai) + auto-deploy on merge to main

Committed artifacts under [`deploy/`](../deploy/) turn the above into a specific, auto-updating deployment for
**`ghsci.hpc4ai.unito.it`** (`130.192.212.149`):

- `deploy/systemd/ghsci-api.service` — the one web-serving service.
  `ghsci-web@.service` is the legacy adapter-node unit, kept installed but
  disabled only while a pre-static release is still a rollback candidate; it is a
  *template* pinned to a release id, because the old unit ran out of `current`
  and would restart into a loop once that symlink pointed at a static release.
- `deploy/systemd/ghsci-frontend-monitor.{sh,service,timer}` — a public synthetic
  check that **alerts and never restarts**. Every frontend failure (nginx config,
  asset permissions, TLS, a half-applied switch) is one that restarting uvicorn
  cannot repair, and a restart loop would turn a broken page into a broken API.
- `deploy/nginx/ghsci.hpc4ai.unito.it.conf` — the vhost. Assets off disk, the rest
  to uvicorn; SSE-safe (`proxy_buffering off` + `proxy_read_timeout 3600s`);
  `client_max_body_size 1024m`; wildcard cert or certbot. `ghsci-proxy.conf` and
  `ghsci-static.conf` are shared with the transitional config.
- `deploy/migrate-to-static.sh` — the one-time cutover from the two-process
  topology (see below).
- `deploy/.env.production.example` — host `.env` template.
- `deploy/release.sh`, `deploy/switch.sh`, `deploy/deploy.sh` + `.github/workflows/deploy.yml` —
  **auto-deploy** via immutable releases: a GitHub Actions **self-hosted runner** on the box runs
  `deploy.sh` on every push to `main`, which builds a release and switches to it (below).

**Body-size — two layers, or uploads silently `413`:**
`GHSCI_SERVER__BODY_SIZE_LIMIT_MB=1024` (API, default 10) and
`client_max_body_size 1024m` (nginx). There used to be a third — adapter-node's
512 KB `BODY_SIZE_LIMIT` — which went with the Node server, along with the undici
dispatcher that existed purely to stop its 300 s timeout severing SSE streams and
large uploads *through the extra hop*.

**One-time bootstrap** (on the server): install Python 3.12+ / Node 22+ / nginx / git / tippecanoe; `useradd -r -m -d
/opt/ghsci ghsci`; clone (private repo) to `/opt/ghsci`; `python -m venv .venv && .venv/bin/pip install -e .`;
`cd svelte && npm ci && npm run build`; `cp deploy/.env.production.example /opt/ghsci/.env` and fill it; install
the unit + `systemctl enable --now ghsci-api`; create the asset store
(`install -d -m 0755 -o ghsci /opt/ghsci/assets`); install the nginx vhost and its
two includes (TLS via the `*.hpc4ai`
wildcard or `certbot --nginx -d ghsci.hpc4ai.unito.it`); register the GitHub Actions runner as a systemd
service (`./config.sh --url .../ghsci --labels ghsci,hpc4ai && sudo ./svc.sh install ghsci`, run as the `ghsci`
user). Give `ghsci` a scoped sudoers entry for `systemctl restart ghsci-api` only.

**Verify outbound egress** (HPC often restricts it): the DuckDB **spatial extension** downloads on first run —
a blocked box won't start the API; geocoding + population/OSM data-fetch also need egress. Pre-seed or
allowlist as needed.

*(Verified locally: one uvicorn serves the shell, deep links, an asset the shell
names, `GET /api/v1/catalog/enums`, and a `404 application/problem+json` for an
unknown `/api` path under `Accept: */*`.)*

## Immutable releases

A deploy no longer mutates the live tree. `deploy/release.sh` builds a complete,
read-only release under `/opt/ghsci/releases/<id>/`, and `deploy/switch.sh` drains
the API and atomically repoints `/opt/ghsci/current` at it.

```
/opt/ghsci/
  releases/<id>/  source/ venv/ duckdb-extensions/ web/build/   # no node_modules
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

### One-time cutover from the two-process topology

`deploy/migrate-to-static.sh <release-id>`. Not something `switch.sh` can do: it
flips the release *before* nginx would be contracted, so it can never be the
thing that decides Node is safe to stop.

Neither naive order works. Remove Node first and the live nginx points at a dead
`:3000`; install the final nginx first and it proxies everything to a uvicorn
that, in the *old* release, has no frontend mounted. So both serve for one
window and every request prefers the new path:

1. **Pin the legacy unit to its release** — before `current` moves. The old
   `ghsci-web.service` ran out of `current`; after the flip that points at a
   static release with no `index.js`, so a crash or reboot would restart it into
   a loop. `ghsci-web@<id>.service` cannot be invalidated by the flip.
2. **Install the transitional nginx** — `/api` and `/api/*` to uvicorn, assets
   from the store falling back to `@legacy`, everything else to uvicorn falling
   back to `@legacy` on 404.
3. **Publish assets and switch** (`switch.sh`, which does both in that order).
4. **Validate through the public host** — shell, deep link, API, the `Accept: */*`
   guard, a referenced asset with its cache and compression headers, and a
   missing asset returning 404 rather than the shell.
5. **Contract nginx** to the final topology — one line differs, the `try_files`
   fallback.
6. **Validate again.** Until now every check could have been satisfied by the
   legacy server behind `@legacy`; only this pass proves the static path stands
   on its own.
7. **Stop Node**, last.

`--status` reports where a box currently sits. Rollback reads `frontend_runtime`
from the manifest, where **absent means `node`**: every release built before this
predates the field, and defaulting the other way would point nginx at a uvicorn
that cannot serve the SPA. Keep `ghsci-web@.service` installed but disabled until
no adapter-node release remains under `releases/`.

### One-time migration to this layout

It cannot bootstrap itself: the drain barrier cannot protect the deploy that
introduces it. With no run in flight and no worker alive:

```bash
sudo systemctl stop ghsci-watchdog.timer ghsci-api
sudo systemctl stop 'ghsci-web*' 2>/dev/null || true   # legacy, if still present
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
