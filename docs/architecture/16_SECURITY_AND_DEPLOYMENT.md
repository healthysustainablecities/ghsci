# Security and Deployment

This document states GHSCI's deployment model and security posture explicitly, so future contributors do not assume one and reviewers have a stable target. It addresses what is **deliberately not built in v1** (multi-tenancy, identity providers, rate limiting) and what is **reserved at the surface level** so v2 can ship without forklift.

GHSCI's mission (per `README.md`) is to support "the Global Observatory of Healthy and Sustainable Cities' 1000 city challenge." That implies two distinct future deployment models. The v1 architecture serves the first; reserves the surface for the second.

## v1 deployment model: single-tenant, single-user

V1 is shipped as software users **install and run themselves**: on a laptop or a small server. The model is identical to dbt-core, OSMnx, or pandas — a Python package with a FastAPI process, a SvelteKit frontend, and a DuckDB file under the project directory.

**Containers are not the deployment unit.** The deployed setup is the simplest professional one — a reverse proxy in front of plain processes, per `docs/DEPLOY.md`. The repository does ship a `Dockerfile` (`INSTALL.md`), but as a convenience for evaluating the application locally: it packages the same single process, and adds no isolation boundary that this section's posture depends on. Everything below applies to a container the same way it applies to a venv on a host, because a container running one uvicorn with no authentication in front of it is exactly as open as a venv running one uvicorn with no authentication in front of it. One difference is real: inside a container every connection arrives from Docker's network, so the API's local-callers check (below) cannot tell the host's browser from the LAN. `compose.yaml` therefore publishes the port on `127.0.0.1` **and** sets `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` — safe only together, which `tests/unit/test_compose_binds_loopback.py` pins — and the image sets neither, so a bare `docker run -p 8000:8000` is refused rather than opened to the network.

| Concern | v1 posture |
|---|---|
| Authentication | Built, and off by default (ADR 0004, `21_MULTI_USER.md`). With `GHSCI_AUTH__MODE=disabled`, the default, the auth routes are not mounted and the API trusts its caller: one shared workspace for one user or a small team that already trusts each other. With `enforced`, every project route needs a session: accounts by invitation, password or Google/GitHub login, TOTP for administrators. Scripts and notebooks use a personal access token instead (`Authorization: Bearer ghsci_pat_…`, `21_MULTI_USER.md` §4.10): it acts as its user narrowed by its scopes (reading projects, running their analyses), expires within a year, is stored only as a keyed hash, and never reaches token management, passwords, TOTP or administration. A request with a token and the session cookie is refused. With `disabled` the header is ignored, like the cookie. |
| Network reach with auth off | **Its own machine only.** `disabled` hands every caller every project and the factory reset, so the API refuses a request whose client address is not loopback — `403 unauthenticated_network_access_refused`, naming the way out (`api/network_guard.py`) — unless the operator sets `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true`. Judged per request because uvicorn binds after the app starts and never tells it where; the client is read after uvicorn's trusted-proxy `X-Forwarded-For`, so a browser behind nginx is judged, not nginx. `make dev`/`make run` and the systemd unit bind `127.0.0.1`. Not applied once auth is on, where every route has its own session gate. |
| Cross-site requests | Refused in **every** mode: a mutating request whose `Sec-Fetch-Site` is not `same-origin`/`none`, or whose `Origin` is foreign, gets `403 cross_origin_rejected` (`api/origin_guard.py`, `21_MULTI_USER.md` §4.3), so a web page the local user opens cannot drive the API through their browser. With auth on, `SameSite=Lax` cookies are the first layer. |
| Authorization | With auth `disabled`, none: any caller that is let in can read and modify any project. With `enforced`, each project has one owner, and only the owner can read or change it. The system and admin APIs can additionally be restricted to listed addresses at nginx — opt-in, `docs/DEPLOY.md`. |
| Identity | `created_by` fields on snapshots and runs accept a free-text label (typically the OS username via the FastAPI process environment). It is not a security claim. |
| TLS / transport security | Out of scope of GHSCI itself. If exposing the API beyond localhost, deployers run a reverse proxy (Nginx, Caddy, Traefik) that terminates TLS. |
| Secrets management | Project config may reference external service URLs and tokens (e.g. for OSM extracts behind authenticated endpoints). v1 stores these in environment variables read at startup; the project config snapshot itself never contains plaintext secrets. |
| Rate limiting / quotas | Login, invitation minting and the public auth routes are rate-limited (`21_MULTI_USER.md` §4.8). Personal access tokens are counted per token and per user, failed ones per source, and their creation per account (§4.10). Project work done in the browser has no quotas. |
| Audit log | The `runs` table is the audit log: who triggered which apply, with which config snapshot, with which outcome. Under enforcement, sign-in, account and administration events go to the structured `ghsci.auth.audit` log; a personal access token's creation, revocation, uses and refusals there carry both the token's id and its user's. There is no separate audit subsystem. |
| Data privacy | The analysis data is urban geography; the accounts are personal data. A privacy notice at `/privacy` (GDPR Art. 13) states what the application keeps, why, for how long and who receives it, from the settings the code enforces, and what only the operator knows from `GHSCI_PRIVACY__*` — unset statements are shown as not stated, never guessed. A signed-in user downloads what the app holds about them and closes their own account (Preferences → Account; `21_MULTI_USER.md` §9.4, §11a). Log retention (14 days) and client-address truncation in nginx's access log (/24, /48) are host files the operator installs from `deploy/`; uvicorn writes no access log of its own. Requests by email: `docs/DEPLOY.md`, "Privacy". Deployers remain responsible for any custom uploads they ingest. |
| Backups | A project's state is the project directory tree (config snapshots + DuckDB file + Raw/Standardized/Curated assets). Backup strategy is the deployer's responsibility; document the directory layout and recommend filesystem-level backup. |

This is a deliberate, narrow posture. **The architecture is not hostile to multi-tenancy** — it is single-tenant by default because that is the v1 deployment target.

## v2 deployment model: hosted multi-tenant Observatory

A future hosted deployment serving 1000 cities — the long-term mission — is multi-tenant. The architecture must not preclude this. v1 **reserves the surface** without implementing the behavior:

### Reserved surfaces (v1 has the columns / fields; v2 implements behavior)

| Surface | v1 reservation | v2 behavior |
|---|---|---|
| `created_by` on `runs`, `project_config_snapshots`, `indicator_result_set`, `report_run` | Free-text label. Populated from process environment. | Authenticated user identifier (subject claim from JWT or equivalent). |
| `project.owner_id` (column on the `projects` table) | Reserved nullable in v1; never populated. | Required, references identity-provider subject. |
| `project.acl_json` (column on the `projects` table) | Reserved nullable in v1. | Per-project access control list (read/write/admin per identity). |
| `runs.created_by` and `runs.api_credential_id` | Free text + reserved nullable | Authenticated identity + credential token used to trigger the apply. Under enforcement `created_by` is the user id whether a session or a personal access token started the run; which token did is in the audit trail (`auth.token.use`), not on the run. |
| API surface (`/api/v1/...`) | In `disabled` mode all endpoints accept any caller. | **Shipped** (`21_MULTI_USER.md`): opaque session cookie, structural route-policy registry, owner-scoped projects, published cookie security scheme; personal access tokens with a closed scope map and a published bearer scheme (§4.10). Reached only via `python -m ghsci.auth.activate`. |

### Reserved capabilities (architecturally compatible; not built in v1)

- **OAuth2 / OIDC integration.** FastAPI has first-class support; adding it later is local work behind an authentication middleware.
- **Per-project ACL.** ACL evaluation is a single check at the API layer before delegating to repositories. Repositories themselves are tenancy-agnostic.
- **Quota / rate limiting.** Standard middleware (e.g. `slowapi`) inserted at the API layer; not load-bearing on the canonical model.
- **Tenant isolation at the storage layer.** The two-tier database boundary (`02_DATABASE_ARCHITECTURE.md`) is already per-project. A multi-tenant deployment maps tenants to projects; the spatial DB per project is per-tenant by construction.
- **Audit log enrichment.** Adding `acted_on`, `acted_via`, `requester_ip` columns to `runs` is additive; v1 reservation: nullable columns acceptable.

## What v1 must NOT do (so v2 stays cheap)

| Anti-pattern | Why forbidden |
|---|---|
| Bake "single user" assumptions into repository code | Repositories are tenancy-agnostic. They take project_id as scope; they never look up "the current user" implicitly. |
| Hard-code paths assuming a single project tree | Project paths are derived from project_id; there is one root configurable per deployment. |
| Use globals for configuration that should be per-deployment | Deployment-level config (storage backend choice, transport for OpenLineage events, environment variables) goes through the storage manager and a small `Settings` Pydantic model — not module-level globals. |
| Silently widen API access | Adding endpoints is normal; adding endpoints that bypass project_id scoping is an architectural regression. Reviewers reject those PRs. |
| Persist plaintext secrets in canonical state | Secrets are runtime config; never written into `data_source.metadata_json`, `project_config_snapshot.config_json`, or any other persisted store. |

## Deployment artifacts (v1)

What a v1 GHSCI deployment looks like:

- **One web-serving process** (per `docs/DEPLOY.md`):
  - the **API** — `uvicorn ghsci.api:create_app_from_deployment --factory` (bound to localhost), which **also serves the built SPA** via `app.frontend()` when `server.frontend_dir` is set. The browser is same-origin, so there is no CORS.
  Runs under systemd. Apply workers are subprocesses of it, so this is not a single-*process* claim — it is a single web-serving service.
  A Node SvelteKit server (`@sveltejs/adapter-node`) used to sit in front, but the app is client-only (`ssr = false`) and its only server-side job was forwarding `/api` to this same uvicorn. Node is now build-time only.
- One SQLite file (`global.sqlite`) for the control plane; `global.duckdb` holds only the layers manifest.
- One DuckDB file per project for the project spatial DB.
- A directory tree per project for Raw, Standardized, materializations, and reports.
- Optional beyond localhost: nginx (or a platform LB) terminating TLS in front of uvicorn. It also serves `/_app/immutable/*` from a shared asset store on disk — only nginx can use the precompressed `.gz` the build produces, since Starlette's `StaticFiles` does no content negotiation. The store is append-only and outlives the release that introduced it, so a browser tab holding the previous shell can still resolve its chunks after a deploy.
- Optional, off by default: `deploy/nginx/ghsci-admin-allowlist.conf.example`, an address allowlist (or basic auth) for the system and admin APIs, enabled by copying it into `ghsci-app.d/` (`docs/DEPLOY.md`). Off because administrators of a live deployment may work from anywhere; an allowlist that shipped on would lock them out.
- Interactive API docs (`/docs`, `/redoc`) are **off** in any reachable deployment (`server.enable_docs=false`). Swagger UI's "Try it out" issues real mutating requests from the visitor's browser.
- Optional: an OpenLineage HTTP collector if lineage events are shipped externally; v1 default is the file emitter.

No Redis. No RabbitMQ. No scheduler daemon. Postgres is optional (`GHSCI_STORAGE__BACKEND=postgres`, the production backend); the default is DuckDB files. No external identity provider. No Kubernetes. No object storage.

This is the **install-and-run-on-a-laptop** target. Aligned with the academic and small-team audience.

## Configuration surface

Three layers of configuration, named to avoid confusion:

| Layer | What | Where |
|---|---|---|
| **Deployment config** | Storage backend choice; OpenLineage transport; worker pool sizes; concurrency limits; identity-provider settings (v2). | Environment variables + a small `Settings` Pydantic model. Read once at process start. |
| **Project intent (config snapshot)** | The user's declared project: region, sources, indicators, scenarios, reports. | YAML or web form → typed config model → snapshot. See `04_CONFIGURATION_MANAGEMENT.md`. |
| **Indicator / loader / report parameters** | Per-component runtime parameters declared on decorators and validated by their JSON Schema. | Inline in apply requests or in the snapshot. |

These three layers must remain distinct in code and in docs. v1 does not collapse them; v2 does not need to.

## Operational playbooks (v1)

Three operational concerns that an installer-grade deployment must handle. None require new infrastructure beyond what the architecture already provides; they're documented procedures.

### Backup and restore

GHSCI's persistent state is the project directory tree (per [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md), `projects/<project_name>/`). Two-tier backup, in priority order:

> Projects, drafts and snapshots live in `data/global.sqlite` (ADR 0026), which is backed up hourly and by Litestream; the global DuckDB export below now covers only the layers manifest.

1. **Hot backup (recommended)** — DuckDB's `EXPORT DATABASE 'backup_path'` is consistent with concurrent reads and produces a directory of CSV/Parquet files plus the schema. Recipe:
   ```text
   # global DB
   duckdb global.duckdb "EXPORT DATABASE 'backups/global-2026-05-03/' (FORMAT PARQUET);"
   # per-project DB
   duckdb projects/melbourne/db/project.duckdb "EXPORT DATABASE 'backups/melbourne-2026-05-03/' (FORMAT PARQUET);"
   ```
   Restore via `IMPORT DATABASE 'backup_path'` against a fresh DB file.
2. **Cold backup (simpler)** — when no apply is running, copy the `.duckdb` files (and the project's `data/raw/`, `data/standardized/`, `data/materializations/` trees) to backup storage. DuckDB files are self-contained; rsync or `tar` is sufficient.

The frequency, target, and rotation policy are deployer concerns (cron, restic, borg, S3 versioning — pick the deployer's standard). GHSCI does not ship a backup daemon.

### Cache directory

Server-side caches (`cachelib` file backends — geocoding boundaries, region previews — and the map
tile cache's SQLite database, `map_tiles/tiles.sqlite`) live under `<data_dir>/cache/`, **separate
from the DuckDB state**. It is **disposable** — safe to delete (the next request repopulates it) and
**not** part of backup. It should sit on a persistent volume (not
`/tmp`) so a reload/restart serves a resolved boundary without re-hitting Nominatim — caching is
required by Nominatim's usage policy. Full design + compliance checklist: [`CACHING.md`](CACHING.md).

### Address lookup

An address typed on the Overview leaves the server: `POST …/address-lookup` sends it to the
configured Nominatim service (`geocoding.endpoint`, by default OpenStreetMap's public one). GHSCI
itself does not cache, store or log it, and keeps it out of its own URLs and error messages. A deployment
whose addresses must not reach a third party points `geocoding.endpoint` at its own Nominatim.

### Uploads directory

Client-uploaded files (e.g. a `region.path` boundary) land under `storage.uploads_dir` (the dev
default is `<data_dir>/uploads`). This is the **sandbox root**: `POST /api/v1/uploads` stores files
here under server-chosen uuid names with a per-profile type+size gate (see `17_API_DESIGN.md`), and
the apply path validates every config file path resolves under it (`ghsci.uploads.stage_source_file`,
NOFOLLOW + size checks). Set it to an operator-controlled directory;
`create_app_from_deployment` **refuses to start** unless `uploads_dir` is set or `allow_unrestricted_uploads=True` (dev only).
**Deferred:** GC of orphaned uploads (a file uploaded but never applied lingers) — the directory is
operator-managed; a TTL sweep is a later add.

**No upload lands before its limits are checked** (plan SEC-5). Two layers used to store the whole
body first: nginx buffered it under `/var/lib/nginx` (1 GiB allowed on every path), and FastAPI's
`UploadFile` had Starlette spool it into `/tmp`, so the route's size check counted bytes already on
the root disk. Now:

- nginx admits 10 MiB on every path, the API's JSON limit, and 1025 MiB on `POST /api/v1/uploads`
  only, with `proxy_request_buffering off`, so the body passes through as it arrives.
- The route reads the request stream itself (`ghsci.api.multipart_stream`) and writes the one file
  part straight to its uuid name under the account's upload root, on the data volume. Nothing goes
  to `/tmp`.
- The read stops at the first byte past the profile's size (`413 payload_too_large`), the account's
  `storage.uploads_quota_bytes` (`413 upload_quota_exceeded`), or the volume's free space less
  `storage.uploads_reserve_bytes` (`507 upload_storage_full`). A declared `Content-Length` past one
  of them is refused before any body is read. A refused, interrupted or oversized upload leaves no
  file.
- An account may start `storage.uploads_per_hour` uploads an hour (`429`, `Retry-After`).
- A `.zip` gets the GTFS archive checks (`check_feed_zip`: unpacked size, compression ratio) before
  it is kept, not first when a run opens it.

Two uploads at once each see the same free space and quota; each can overshoot by at most its own
size, and the next upload sees the result.

### Outbound fetches of feed URLs

Every GTFS download goes through `open_public` (`src/ghsci/loaders/_download.py`):
the Mobility Database catalogue lists publishers' own servers, so its links are
not ours to trust.

- **Rules at every hop:** https only, port 443, no credentials in the URL.
- **Address check:** every address the host resolves to must be public (`ipaddress.is_global`, not multicast). An IPv6 address that carries an IPv4 one (IPv4-mapped, NAT64 `64:ff9b::/96`, the deprecated IPv4-compatible `::/96`) is judged by the IPv4 inside, which `is_global` does not look at (OWASP SSRF).
- **Pinning:** the connection goes to the address that was checked, while `Host` and `sni_hostname` keep the name, so the certificate is still verified against it.
- **Redirects** are followed by hand and re-checked, at most 5. Caller headers (a provider key) reach the first host only, except `Range`, which is no credential (RFC 9110) and follows a redirect to a CDN.
- **Range reads:** `RangeFile` reads single zip members through the same guard with HTTP `Range` requests.

Refusals raise `PublicFetchRefused`.

**The optional Mobility Database token** (`gtfs.mobilitydatabase_refresh_token`) stays in the API process: it is a plain `SecretStr` (masked in every dump, the worker transport included) and is sent only to `api.mobilitydatabase.org/v1/tokens`, through `open_public`.

**A pasted link's key stays out of the project.** A publisher's link often carries its key in the query string (`…/datafeeds?api_key=…&operator_id=RG`). The project keeps the link without its query (`settings/gtfs_links.py`, the whole query, since which of its parameters is a secret is the publisher's to say), and the query is sealed in the project's store (`launch/gtfs_link_keys.py`, the control plane's `project_secret` table):
- **Sealing:** AES-256-GCM under `gtfs.link_secret_keys`, a versioned ring in the TOTP ring's format (§4.9 of `21_MULTI_USER.md`). The associated data is the project, the link's `feed_id`, its address and the key version, so a ciphertext copied to another project or kept under a link pointed elsewhere does not open, and the key is never sent to another host.
- **A ring of its own**, not `auth.totp_encryption_keys`: the two protect unrelated secrets, and rotating or retiring one must not touch the other. Rotation: put a new key first and restart; the start re-seals every kept key under it, after which the old key can leave the ring.
- **In:** the draft's save (`PUT /projects/{id}/draft`) seals each link's query before the draft is stored without it, and drops the keys of links the draft no longer has; a project's deletion and a factory reset remove its keys with it. Projects saved before this change are moved out at the API's start, before any request: the key sealed, the project's draft and the control plane's copy of it saved without it (idempotent: a second start rewrites nothing).
- **Out:** only a fetch puts the key back, on the URL of that one request: the settings page's download and days checks, and a run, which gets the keys beside its configuration (`WorkerJob.gtfs_link_queries`, over the worker's stdin like the revealed deployment secrets; the loader's `link_queries` param, in `_SECRET_PARAMS`), so the snapshot, the worker's `config_json`, the canonical params, `ingestion_run.parameters_json`, the reuse key, the cache's manifest (`without_query`) and every export hold the link without it. A snapshot frozen before this change has its links' keys taken out when a run reads it, and its YAML export leaves them out. The fetch path logs no URL with a key: a download error names the URL `without_query`.
- **Without a ring** nothing can be sealed: a new link with a query string is refused when it is saved (`gtfs_link_key_unkept`, and the settings page says so before adding it: `link_keys` in `GET …/gtfs/candidates`). A link saved with its key before stays as it was, with no key lost and no project locked out of its autosave, and each start names its project until a ring is set.

**A project's timetable is pinned to its bytes.** The run that first reads a feed records its SHA-256 in the project's source pin (`cache_project_sources`, one part per feed; [ADR 0024](adr/0024-source-pins.md)), not in the project's settings. Every later run reads that copy, and a download or cached copy with other bytes is refused (`SourcePinUnavailable`, `source_pin_unavailable`) and never promoted into the cache. A poisoned or replaced file therefore cannot reach a run: the owner has to choose "Check for source updates", which moves the pin on purpose. A link's cached copy lives in a slot of its own owner (`link_cache_scope`), so one owner's pin never serves or overwrites another owner's copy of the same link. **Known limit:** an owner who only checked a link on the settings page, with no pin, can have another owner's run served that download from the shared slot. It is bytes the second owner could have fetched with the same URL and key, and it needs a config made by import or the API, or two checks racing; the cost is a stale copy, not a leak.

The settings page's download endpoint (`POST /projects/{id}/gtfs/downloads`) has these limits:
- the body names a catalogue feed, or a pasted link that `open_public` fetches (https, public addresses, re-checked at every redirect) and that is pinned to its SHA-256 by the first run that reads it;
- a new link is never served from the cache, so no user learns what another fetched;
- it answers 202 at once, so the maintenance lease is not held during the transfer;
- each user may start 30 downloads an hour, 10 of them new links (a check of a file already downloaded, after the days change, is not counted; a link not yet pinned is downloaded afresh, so it always counts; a pinned one counts once per link);
- two run at a time, and the check after each runs one at a time;
- a download stops after 30 minutes in all (a pasted link's after `gtfs.link_download_deadline_s`, 10 minutes by default), and 60 s without data, so a server that trickles cannot hold the two threads; every network read is a chunk, so a cancel, the deadline and the size cap apply as bytes arrive;
- a downloaded zip is checked (`check_feed_zip`: size, the compression ratio of each file and of the zip as a whole) before anything reads it; a range-read zip gets the same check (`check_feed_members`), in the row check and in the days route.

A project's configuration names a fetched feed and its copy, nothing more: `force_refetch` (which rebuilds the copy every project shares) comes only from the apply's refresh intent, and the read timeout is the server's. A run's download of a pasted link stops at the same `gtfs.link_download_deadline_s` in all, not only after a read goes quiet (the resolver sends it to the loader as `fetch_link_deadline_s`, for links only).

A deadline (`open_public(deadline=…)`) holds every socket operation of the request to the time left: the connection, the TLS handshake and the response headers as well as the body, through a network backend that gives each read and write only that time. A server that trickles its headers is cut off like one that trickles its body. Name resolution is outside the sockets, so no hop (the first request or a redirect) starts once the deadline has passed. The Mobility Database API client runs under the same deadline and refuses an answer over 16 MB. It reads every reply through a model (a token, a list of datasets), so a reply of another shape is the catalogue being unavailable, never a server error, and it takes its turn (a second between requests) under its lock but waits for it outside, so a request waiting its turn holds no other up.

Reading a remote zip with range requests (`RangeFile`, for the row checks and the days) asks for the bytes as stored (`Accept-Encoding: identity`) and takes at most the bytes each request asked for, whatever the server sends; refuses a file the server says is over 2 GiB and any single read over 64 MiB (a zip's directory states its own size, and the reader asks for that much at once); and stops at the reader's deadline. The days route has one 10 s deadline for the request, whatever the number of timetables, checks the zip directory the same way and leaves calendars over 16 MB compressed for the Add. A calendar is summed per weekday, never walked day by day, and one spanning more than 200 years is refused.

A link is checked when the draft is saved, not only when it is fetched: `PUT /projects/{id}/draft` refuses a GTFS `fetch` of `provider: "url"` that `GtfsFetchSpec` refuses (not https, a name and password in it, another port). Its citation is the address without its query, and download errors name the URL without its query, since a query string often carries a key. `configure_logging` sets the `httpx` and `httpcore` loggers to WARNING, since httpx logs every request's full URL at INFO.

Stored diagnostics and every log line are redacted with one definition (`src/ghsci/redaction.py`, `redact_secrets`):

- by name, in JSON and in `name=value` text: an exact sensitive name (including `x-api-key`, `x-auth-token`, `proxy-authorization`), a name with a sensitive suffix (`_api_key`, `_apikey`, `_token(s)`, `_secret(s)`, `_password`, `_passphrase`), or a `_key`/`_keys` name whose stem names a secret (`secret_key`, `totp_encryption_keys`, `private_key`, `signing_key`). Other `*_key` names are identifiers (`cache_key`, `artifact_key`, `attribute_key`, `idempotency_key`) and stay readable. That covers `transitland_api_key`, `mobilitydatabase_refresh_token` and their environment spelling `GHSCI_GTFS__…`;
- by shape: an `Authorization` header's whole credential, a bearer token, a URL's userinfo (a DSN's password, a token used as the user), an http(s) URL's query string, an OAuth `code` or a signed URL's signature in a bare path's query, and the formats that announce themselves (JWTs, GitHub and `ghsci_pat_` tokens, AWS access key ids, PEM private keys).

`configure_logging` installs `RedactingFilter` on the app's handler and on uvicorn's own handlers, which uvicorn sets up before the app starts and which never reach the root logger: its access log writes every request's path with its query string. Messages, their arguments, string structured fields and tracebacks are all redacted. `tests/unit/test_secret_redaction_corpus.py` holds the shapes, and checks each against stored runs, both log formats and the access log.

**Rotate the Transitland key if one was ever set before the scrub migrations** (project `0017_scrub_gtfs_secret`, Postgres `0020_scrub_gtfs_secret`). They clear the key from stored runs, but DuckDB keeps freed blocks until they are reused, and backups, support bundles and logs taken before them still hold it. The migrations' header comments carry the numbers they had before they were renumbered; they are left as they are, since editing an applied migration changes its checksum.

### DuckDB-file corruption recovery

If a `project.duckdb` file becomes unreadable (disk failure, mid-write process kill, container OOM):

1. The **canonical source of truth is the config snapshot + Raw zone**, not the project DB. Snapshots in the global DB are reproducibly applicable; Raw assets are content-addressed (sha256-validated). The project DB is a *derived* state.
2. **Recovery procedure**:
   1. Move the corrupt `project.duckdb` aside (don't delete; useful for forensics).
   2. Initialize a fresh project DB by re-running per-project migrations.
   3. Re-apply the most recent successful `config_snapshot_id` for the project. The pipeline will reuse Raw assets that already exist (content-hash match) and recompute Standardized + Curated state.
   4. End state: same canonical data, fresh DB file.
3. **Recovery time** depends on the apply duration (typically minutes for a city-scale project). The Raw-asset reuse via content hashing means no external network re-fetch when the original sources are content-stable.

This is the architectural payoff of the medallion-with-snapshots design: the project DB is *replaceable* because the config + Raw zone *suffices* to reconstruct it.

### Structured logging schema

V1 emits **JSON-formatted logs** (`DeploymentConfig.log.format='json'`, default), one line per event. Every log line carries the following stable keys so log aggregators (`jq`, Loki, Elastic) can correlate without parsing free text:

| Key | Source | Required on |
|---|---|---|
| `timestamp` | UTC RFC 3339 | every line |
| `level` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` | every line |
| `logger` | dotted module path | every line |
| `message` | human-readable summary | every line |
| `request_id` | per-HTTP-request UUIDv7 (echoed in `X-Request-ID` response header) | every line emitted while handling an HTTP request |
| `trace_id` | W3C Trace Context trace ID | every line emitted under a traceparent-stamped request |
| `project_id` | UUIDv7 | every line emitted in a project-scoped operation |
| `run_id` | UUIDv7 (`runs.id`) | every line emitted under a project apply |
| `task_id` | UUIDv7 (`tasks.id`) | every line emitted under a task |
| `error_code` | from the closed vocabulary in [`17_API_DESIGN.md`](17_API_DESIGN.md) (and [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) for ingestion-quarantine codes) | every line at `level=ERROR` |
| `code_version` | `<git-sha>[-dirty]/<package-version>` | every line |

Logs lacking any of the *required-on* keys for their context are a bug. The standard library's `logging` module + a thin `JsonFormatter` (or `structlog`) is the implementation; no external log shipper required for v1 (deployers can `tail -f` the log file or pipe stdout to their preferred aggregator).

## Deferred items

Listed for completeness; not v1 work.

| Item | Rationale to defer |
|---|---|
| OAuth2 / OIDC | No multi-tenant deployment yet; introducing authentication before there is a real identity boundary is wasted complexity. |
| OpenTelemetry traces | OpenLineage events cover lineage and per-task observability; OTel traces add value when there is a distributed deployment to trace through. v1 is single-process. |
| Secret manager integration (Vault, AWS Secrets Manager, etc.) | Environment variables are sufficient for v1 deployment shape. |
| Backup automation (scheduled, off-site) | Procedure documented above; scheduling and rotation remain deployer choices. v1 ships the recipe, not the daemon. |
| Attributable audit records | Recorded here so it is not mistaken for done: the audit events reach the journal with their event name and outcome only, because the JSON log formatter keeps allow-listed fields and `audit` is not one — no event can be traced to an account from the log, nor handed to the person it is about. Allowing the field puts account ids, and for invitations addresses, into the journal under its retention, which makes it a decision about personal data and not only a formatter change. |
| Audit-log immutability (append-only DB, write-once storage) | The `runs` table is the audit log. v1 trusts the deployer's database file; v2 may add immutability guarantees if hosted. |

## Cross-references

- `02_DATABASE_ARCHITECTURE.md` — two-tier DB boundary already gives per-project isolation; v2 multi-tenancy maps to it.
- `03_STORAGE_ABSTRACTION.md` — `Settings` Pydantic model is part of the storage manager's deployment configuration.
- `04_CONFIGURATION_MANAGEMENT.md` — distinguishes deployment config from project intent.
- `12_ORCHESTRATION.md` — `runs.created_by` field is the audit-log attribution surface.
- `20_MIGRATION_STRATEGY.md` — security and deployment is not a migration phase in v1; it becomes one if v2 multi-tenancy is pursued.
