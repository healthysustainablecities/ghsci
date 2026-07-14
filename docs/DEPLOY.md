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
- `deploy/deploy.sh` + `.github/workflows/deploy.yml` — **auto-deploy**: a GitHub Actions **self-hosted runner**
  on the box runs `deploy.sh` (pull → build → restart → health-check) on every push to `main`.

**Body-size — three layers, or uploads silently `413`:** `BODY_SIZE_LIMIT=Infinity` (adapter-node, default
512 KB) + `GHSCI_SERVER__BODY_SIZE_LIMIT_MB=1024` (API, default 10) + `client_max_body_size 1024m` (nginx).
The `/api` proxy also disables undici's 300 s timeout (`svelte/src/hooks.server.ts`) so long SSE runs + big
uploads aren't severed.

**One-time bootstrap** (on the server): install Python 3.12+ / Node 22+ / nginx / git; `useradd -r -m -d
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
