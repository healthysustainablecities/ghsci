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
- Node 20+ (`node`, `npm` on PATH).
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
