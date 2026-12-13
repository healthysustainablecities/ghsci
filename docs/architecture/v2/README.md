# GHSCI Cloud — Multi-Tenant SaaS on Postgres/PostGIS: Architecture & Implementation Design

> **Update (ADR 0026):** projects, drafts and snapshots are owned by the SQLite control plane in both editions; references below to the global DB/schema holding `projects` describe the pre-0026 design. Postgres keeps only a `projects` anchor row.

**Location:** `docs/architecture/v2/` — the **v2 (cloud multi-tenant) architecture doc set**. The v1 numbered
docs (`01`–`20`) describe the current single-tenant/DuckDB build and remain **unchanged** (Principle 7). This
file is the canonical reference for the cloud edition; add per-subsystem ADRs under `docs/adr/` as phases land,
and split sections out into sibling docs here if they grow.

> **Status:** design document, **corrected after a four-lens adversarial review** (consistency · technical/SOTA
> correctness · fidelity to the real code · feasibility/completeness). **Key corrections folded in:** the
> *domain* is genuinely shared (a new indicator lands in both editions, one PR — verified against the code),
> but the cloud **seams are built in P0, not pre-existing** (`StorageManager` hardcodes duckdb, `RunLauncher`/
> `EventBus` aren't ports yet, `DeploymentConfig` reserves nothing) — so P0 touches ~6–9 *composition* files
> (behavior-preserving, domain untouched); the frontend is a client-only SPA so auth is client-side (§5.4); and
> this is a **multi-month** effort, not a config flip. Newly-surfaced GA requirements (DuckDB↔PostGIS **numeric
> parity**, backups/DR, GDPR-erase, pooling×RLS, the multi-tenant frontend) are in §9.
> **How to use:** the reference the team implements from. **Two editions from one repo:** a shared **`core`**
> (community/self-hosted — keeps **embedded DuckDB**, unchanged behavior) + a **`cloud`** overlay that imports
> it and adds a **Postgres/PostGIS** backend + multi-tenant services (SaaS). A new `@indicator`/loader/report
> lands in `core` → **both editions get it in the same PR** (no merge, no version skew). Follow §7 (roadmap) +
> §8 (rollout gates).

## 0. Purpose & scope

Design the **hosted multi-tenant Observatory** (SaaS) that GHSCI's architecture already *reserves*
(`16_SECURITY_AND_DEPLOYMENT.md` v2): **PostgreSQL/PostGIS for the cloud edition** (the single-machine edition
keeps **embedded DuckDB** — it must install no external database server), user accounts, API tokens, per-tenant
spaces (input + results), per-tier quotas, usage tracking — 2026 SOTA for a geospatial analytics SaaS.
Crucially, it must ship as a **second edition alongside the existing single-machine app without forking the
domain**: a new indicator, loader, or report must appear in **both** editions automatically. The organising
decision is therefore as much about **code topology** (§5.9) as about the cloud components.

**Versioning & docs.** This is the **v2** line (Postgres + two editions). The existing numbered architecture
docs describe **v1** (single-tenant / DuckDB) and stay frozen as that version's record — this work does **not**
edit them (see Principle 7). All v2 specification lives in a **new v2 doc set**.

## 1. Context — keep DuckDB for single-machine; add a Postgres-backed cloud overlay

GHSCI (FastAPI + SvelteKit) analyzes urban-indicator data per city. The current single-tenant/single-machine
app runs on **embedded DuckDB** — chosen precisely because a laptop/self-hosted install must bring up **no
external database server**. Two changes:

1. **Keep embedded DuckDB for the community/self-hosted edition; add a Postgres/PostGIS adapter for the cloud
   edition — both behind the same ports.** The app depends on **19 repository Protocol ports**
   (`src/ghsci/storage/interfaces/`) — plus **5 more Protocols** a full backend must satisfy
   (`GlobalBackend`/`ProjectBackend`/`OrchestrationProgressBackend` + `TaskProgressWriter`/`RunProgressWriter`), **24 in
   total** — never the DB directly (TID251 lint bans `import duckdb` outside `storage/duckdb/**`), with
   geometry crossing ports as WKB-hex. So adding a **second** adapter behind those Protocols is a bounded job,
   not a rewrite. The DuckDB-specific machinery (single-writer `_GLOBAL_LOCK` at
   `storage/duckdb/transactions.py`, app-level FK checks, closure recompute-on-read) **stays with the DuckDB
   adapter**; the new Postgres adapter uses MVCC + real FKs instead.
2. **Add a multi-tenant cloud edition as an overlay** (§5.9). The v2 architecture reserved these as *intent*:
   `project.owner_id TEXT` nullable exists in SQL (`migrations/v1/global/0001_orchestration.sql`); `acl_json`
   is reserved in `16_SECURITY_AND_DEPLOYMENT.md` but **never added to SQL** — the cloud normalizes it to a
   `project_acl` table instead (§5.3). Repositories are tenancy-agnostic by rule ("scope by `project_id`;
   never look up the current user"). **These reservations are design intent, not code seams** — the auth/quota
   surfaces and the backend/queue/event injection points do **not** exist in the code yet; **P0 builds them**
   (§5.9), behavior-preserving for community. The cloud edition then realises the reserved intent.

## 2. Decisions (with rationale)

| # | Decision | Rationale |
|---|---|---|
| D1 | **DuckDB stays for the community/single-machine edition; Postgres/PostGIS is the cloud edition's backend** — both behind the 24 ports | The single-machine app must install no external server → embedded DuckDB is non-negotiable there and stays unchanged. The cloud edition needs multi-tenant RLS, real FKs, native `ST_AsMVT`, and MVCC concurrency → PostGIS. The 24 ports already abstract the DB, but `StorageManager` hardcodes duckdb-or-raise today — P0 makes it pluggable so the composition root can wire either adapter. |
| D2 | **One repo: shared `core` + `cloud` overlay** (Sentry model), **not** a long-lived branch or separate repos | Industry consensus for self-hosted + SaaS from one product (GitLab, Sentry, GrowthBook, Unleash). A new indicator/loader/report in `core` lands in **both** editions in one PR — the coordination requirement, made structural. Long-lived branches/separate repos rot (GitLab abandoned CE/EE branches → "merge hell"). *Chosen by the user after weighing the branch alternative. **Genuinely untouched:** the domain (indicators/loaders/config/orchestration algorithms) — a new `@indicator` lands in both editions in one PR (verified against the code). **What must change:** the composition/seam layer (~6–9 files) — the injection points the v2 architecture reserved conceptually but the code doesn't expose yet; all behavior-preserving for community, gated by the existing suite passing unchanged (§5.9).* |
| D3 | **Shared-schema + Postgres RLS on every tenant table** (cloud edition; both the `orchestration` + `spatial` schemas) | User choice, informed of the trade-off. Uniform tenancy; cheapest infra at scale; RLS enforces isolation at the DB via policies + a per-transaction session var — adapters write normal SQL, RLS auto-filters. (Community/DuckDB has no RLS — single user.) |
| D4 | **Self-hosted `fastapi-users` + Postgres** (cloud overlay only) | Full control, no per-MAU vendor cost/lock-in; FastAPI-native. Community edition has no auth. (Maintenance-mode risk tracked in §9.) |
| D5 | **Quota + tiers now; payment (Stripe) deferred** | Ship a working multi-tenant app first; monetization is a later additive layer (design the hooks, don't build them). |

## 3. Architecture principles (binding)

1. **Core is edition-agnostic; cloud is an overlay.** `core` never imports `cloud`. Everything tenant-, auth-,
   billing-, or object-store-specific lives in `cloud` and plugs into a **core seam** (a port/hook the core
   defines). An `if cloud:` inside a domain handler is an architectural regression. *The one sanctioned
   exception is the **composition root** (the app entrypoint) — edition selection is literally its job; it
   loads the overlay from config, ideally via plugin/entry-point registration so `core` names no `cloud`
   symbol.*
2. **A domain change is a core change → both editions get it.** Indicators, loaders, reports (when built —
   §5.9), config models, orchestration logic, and the **DuckDB adapter** (the community default) all live in
   `core`; the Postgres/PostGIS adapter lives in `cloud`. This is the whole point.
3. **Tenancy = RLS at the DB + a single auth gate at the API.** The overlay resolves the current user → sets
   the RLS session var → delegates to the (unchanged) core ports. An endpoint that bypasses that gate is a
   regression.
4. **Seams, not forks.** New cloud capabilities attach through core-defined ports/hooks the overlay implements
   (the Sentry swappable-backend idea; the *mechanism* is GHSCI's existing ports + a composition root, **not** a
   signal bus). The composition root wires the edition (§5.9).
5. **Adopt libraries, thin glue:** `fastapi-users`, `psycopg3`/`psycopg_pool`, `slowapi`, `Procrastinate`,
   `redis` (Streams), S3 SDK, `jose` — no bespoke auth/queue/cache/metering.
6. **The Tier-3 contract suite is the backend parity net** — the suite the DuckDB adapter already passes, run
   **also** against Postgres, green before the cloud trusts the new adapter. Both backends stay green.
7. **v2 is its own spec set; v1 docs are untouched.** The existing numbered docs
   (`02_DATABASE_ARCHITECTURE.md`, `03_STORAGE_ABSTRACTION.md`, `17_API_DESIGN.md`, …) describe the current
   single-tenant/DuckDB build (v1) and are **read-only context** here — this work does **not** edit them. All
   new specification lives in a **new v2 doc set** — `docs/architecture/v2/` (or new higher-numbered docs such
   as `21_CLOUD_MULTITENANCY.md`) + one ADR per subsystem — in the same house format; loader/indicator spec
   discipline preserved.

## 4. Target architecture (one repo, two editions)

> Diagram = **target shape, not current code.** `core/` is the *logical* community surface — today's `ghsci`
> package, **no forced folder move**; `cloud/` is the **`ghsci_cloud`** overlay package (imports `ghsci`). The
> "seams" are **extracted in P0** — today `StorageManager` hardcodes duckdb, `RunLauncher` is free functions,
> `OrchestrationEventBus` is a concrete class (§5.9, §9).

```
  REPO (single repo, single CI)
  ├── core/   ← community edition (today's `ghsci`), runs standalone on embedded DuckDB
  │     @indicator·@source_loader registries + builtins  (@report: future, M12 — §5.9)
  │     config models · orchestration domain (EventBus + RunLauncher seams — extracted P0)
  │     storage/interfaces (24 Protocols) + storage/duckdb adapter (community default)
  │     migrations/ (MigrationRunner; optional lift — §5.1) · FastAPI app core
  └── cloud/  ← the `ghsci_cloud` overlay package = core + overlay (imports core; never the reverse)
        storage_postgres (PostGIS+RLS adapter) · auth (fastapi-users) · RLS SessionContext
        S3 FileStore · Procrastinate · quota/tiers · billing hooks · tenant/admin/token routes

  ── COMMUNITY (self-hosted) ──          ── CLOUD (SaaS) ──
  SvelteKit ─/api─► FastAPI (core)       Browser ─ SvelteKit node (SSR proxy, 1 origin) ─/api─► FastAPI (core+overlay)
        │                                                                     │ auth gate → RLS session var
        ▼                                        ┌────────────────┬───────────┼──────────────┬───────────┐
   DuckDB (embedded, 1 user)                      ▼                ▼           ▼              ▼           ▼
   local filesystem                          PostGIS ONE CLUSTER  Object store  Redis (SSE   auth schema  Usage/
   local subprocess apply                    schemas: orchestration S3, per-    Streams +    (same        quota
   (no external server)                      + spatial + auth (RLS) tenant space cache)       cluster)     ledger
                                                  ▲   ▲                          │
                                   Procrastinate ─┘   └──── Worker pool ─────────┘
                                  (queue in Postgres)  (per-tier queues + fairness; MVCC for row concurrency;
                                                        one-run-per-project = partial unique index — §5.1)

  Edition select (composition root create_app_from_deployment(deployment), from DeploymentConfig.edition):
    community  → embedded DuckDB, filesystem FileStore, local RunLauncher, no auth
    cloud      → PostGIS+RLS, S3 FileStore, Procrastinate, fastapi-users, quota
```

## 5. Component designs (deep, SOTA-validated, implementation-ready)

> Each subsection: the decision, rationale, key artifacts, and how it maps onto GHSCI's existing ports/seams.
> Reconciliations of cross-source divergences are consolidated in §9.
> **Corrections — read §11 alongside §5.** A code-verified audit (§11) corrects several claims below (the
> run-uniqueness index key, `api_credential_id`, SSE replay, the network/`sample_point` spatial read paths) and
> fills the P0/P1/P5 mechanics a dev needs. Where §5 and §11 differ, **§11 wins**.

### 5.1 Storage: DuckDB (community, unchanged) + a new PostGIS adapter (cloud)

**Decision.** Keep the **DuckDB adapter** (`core/storage/duckdb/`, unchanged — the community/single-machine
backend) and **add a second `cloud/storage_postgres/` adapter** implementing the same **24 backend Protocols**
(19 `*Repository` + `GlobalBackend`/`ProjectBackend`/`OrchestrationProgressBackend` + `TaskProgressWriter`/
`RunProgressWriter`). Driver for the new adapter: **psycopg3 (sync)** + `psycopg_pool.ConnectionPool` — the
ports are synchronous; keep them so (an async rewrite is a separate, large migration that buys nothing for a
per-city analytics workload; heavy work runs in the worker pool). *(The auth stack uses async SQLAlchemy
because fastapi-users is async-native — isolated to the `auth` schema; the data ports stay sync psycopg3. See
§5.3.)*

**Cluster & schemas (cloud/Postgres).** One Postgres cluster, three schemas: `orchestration` (global —
projects, runs, tasks, config snapshots + `draft_config_json`), `spatial` (per-project — sources, features,
observations, indicator results, scenarios, reports; RLS-scoped by `project_id`), `auth` (fastapi-users). The
two per-tier stores become two *schemas* in one cluster — the cross-DB commit-order dance in
`02_DATABASE_ARCHITECTURE.md` becomes an ordinary transaction. **PostGIS from day one** (`CREATE EXTENSION
postgis`). *(The community DuckDB edition keeps its existing two-file, two-tier layout unchanged.)*

**Geometry contract unchanged.** Ports still exchange **WKB-hex**. Adapter does
`ST_GeomFromWKB(decode(:hex,'hex'), 4326)` on write, `encode(ST_AsBinary(geom),'hex')` on read; column is
`geometry(Geometry, 4326)` (typed per layer where fixed); GiST index on every geometry column. `sample_point`'s
metric-CRS storage rule (CLAUDE.md gotcha) carries over as a per-layer SRID.

**Postgres adapter uses native constraints (the DuckDB workarounds don't apply there).** In the Postgres
adapter, real `REFERENCES` FKs with `ON DELETE` do the FK-integrity checks the DuckDB adapter does app-side
(`indicator_result.feature_id`, `feature_relationship.{parent,child}`); a **partial unique index**
`… WHERE is_current` does current-version uniqueness; the containment closure is a **recursive CTE** (same
recompute-on-read semantics; no materialized closure table). *(The DuckDB adapter keeps its app-level FK checks
+ recompute-on-read — those are DuckDB's needs and stay.)*

**Vector tiles — the real MVT pipeline (Postgres adapter).** `read_layer_tile` uses native PostGIS, but MVT is
defined in **Web Mercator tile space**, so the pipeline is:
`ST_AsMVT( ST_AsMVTGeom( ST_Transform(geom, 3857), ST_TileEnvelope(z,x,y) ), …)`, with an **index-eligible
bbox pre-filter in 4326** (`geom && ST_Transform(ST_TileEnvelope(z,x,y), 4326)`) so the GiST index is used.
**`sample_point` is stored in a metric CRS**, not 4326 — its tile path must `ST_Transform` from that per-layer
SRID to 3857 like every other layer (never assume 4326, never leave it in native metres). Hard-coding 4326 for
`sample_point` would reintroduce the same silent-204 class of failure the DuckDB path already guards against.
*(The DuckDB adapter keeps its existing app-side MVT path.)*

**Concurrency.** The **community DuckDB adapter keeps its single-writer `_GLOBAL_LOCK`** — correct and
sufficient for a single-machine install. The **Postgres adapter uses MVCC** — applies run concurrently without
corrupting each other, no global lock. **But "at most one active run per project" is a uniqueness invariant
MVCC does not enforce** — under multiple API replicas, two requests can both read "none in flight" and both
insert (check-then-act TOCTOU → double-enqueue). Enforce it at the DB with a **partial unique index**:
`CREATE UNIQUE INDEX one_active_run_per_project ON runs (project_id, COALESCE(scenario_id,'<base>')) WHERE
status IN ('pending','running')` — keyed on **`(project_id, scenario_id)`** (not `project_id` alone, which would
forbid concurrent scenarios), with the `COALESCE` sentinel so two base-project applies can't co-exist;
`pending`/`running` are the non-terminal statuses (complement of `succeeded`/`partial_success`/`failed`/`cancelled`; see §11-C). The
existing app-level guard — `find_in_flight(project_id, scenario_id)` +
`open_run_if_none_in_flight` (the run repository at the time, since removed) — stays as the **fast-path** 409
(common case, no constraint hit), but the index is the source of truth: a unique-violation maps to 409. No
advisory locks, no lock tables. (`find_any_in_flight` is the separate *global* maintenance/factory-reset guard
— unchanged.) `transactions.atomic()` is today a per-thread **depth counter** (no SQL savepoints); mapping it
onto psycopg3's `with conn.transaction():` *adds* real nested SAVEPOINTs — a semantic upgrade the DuckDB path
never had — while preserving the outermost-owns-COMMIT reentrancy contract.

**Migrations — lift the runner out of the adapter so it can drive both backends.** `MigrationRunner` currently
lives *inside* the DuckDB adapter (`storage/duckdb/migrations.py`, imports duckdb, TID251-exempt) and runs on a
duckdb connection. **P0 lifts it into `core/migrations/`** (DB-driver-agnostic) so it can run **both** migration
sets. The DuckDB SQL stays in `core` (`core/migrations/duckdb/{global,project}/`); P1 adds the Postgres SQL
**in the overlay** at `cloud/storage_postgres/migrations/{global,project}/`, and the core runner loads
whichever set the active backend registers through the storage seam (so `core` never imports `cloud`). **Not
Alembic** for the data schemas (the project owns an ordered-SQL runner; a second migration system is avoidable
coupling). *Exception:* the `auth` schema is SQLAlchemy-native → Alembic, isolated to `cloud/auth/migrations/`.

**Parity gate (Principle 6).** The Tier-3 contract suite runs against an ephemeral Postgres (testcontainers)
and must be green — alongside the DuckDB run it already passes — before the cloud trusts the new adapter.

### 5.2 Multi-tenancy: shared-schema + Row-Level Security (cloud only, both schemas)

**Decision D3.** Shared-schema + Postgres **RLS on every tenant-scoped table in both the `orchestration` and
`spatial` schemas**. One set of tables; `owner_id UUID` (+ `project_id` on spatial rows); RLS filters by the
authenticated user. The community (DuckDB) edition has **no RLS** at all — single user, and DuckDB has no such
feature; this section is entirely a cloud/Postgres concern.

**Mechanism** (migration `0006_rls_roles_policies.sql` implements the first slice; deltas noted inline).
- Every tenant-scoped table: `ENABLE ROW LEVEL SECURITY`. `FORCE ROW LEVEL SECURITY` (FORCE ⇒ even the
  table owner is filtered) is the **multi-user go-live flip**, not applied yet: current single-tenant
  deployments connect as the owning role and would go dark under FORCE. `ghsci_app` is a non-owner, so
  ENABLE already fully filters it. Serving views carry `security_invoker = true` so a view query runs as
  the querying role rather than the RLS-exempt owner.
- **DB roles:** the privileged role that runs bootstrap IS the migrator (a migration cannot mint a login
  role's password, so migrator provisioning stays a deploy step); `ghsci_app` (runtime pool role,
  `NOSUPERUSER NOBYPASSRLS`, no DDL, subject to RLS) is created by 0006. The app pool connects as
  `ghsci_app` via `storage.app_dsn`.
- **Per-transaction tenant GUC:** the adapter runs
  `SELECT set_config('ghsci.principal', %s, true)` as the **first statement inside the port's
  transaction** (`_connection.py`). `is_local = true` ⇒ transaction-scoped, cleared at COMMIT/ROLLBACK — the
  critical distinction from session-level, which leaks across pooled connections (psycopg3's pool does
  **not** `DISCARD ALL` on return). **Hard invariant:** every RLS-scoped port call runs inside an explicit
  transaction with the GUC as its first statement; **autocommit is forbidden on the app pool** (an
  implicit-transaction path silently defeats `is_local`).
- **Failure-closed, and blank-safe:** policies use
  `(SELECT NULLIF(current_setting('ghsci.principal', true), ''))` — the scalar subquery makes it one
  InitPlan evaluation per statement; unset (missing_ok `true` → NULL) *or* empty string both yield NULL →
  `owner_id = NULL` is never true → **zero rows** (deny by default). Principals are TEXT (auth user ids),
  matching `projects.owner_id TEXT CHECK (length = 36)` — no `::uuid` cast, no `22P02`.
- **Policy shape (global `projects`):** `USING (owner_id = <guc> OR (owner_id IS NULL AND <guc> IS NOT
  NULL))` — unowned disabled-auth-era rows stay adoptable by any authenticated principal
  (`adopt_unowned_projects`), invisible to a principal-less connection; `WITH CHECK` mirrors `USING`
  exactly, so a principal can neither write rows it could not read back nor stamp another principal's
  `owner_id` — ownership transfer (`transfer_owner_and_draft`) stays a privileged-role operation under
  `app_dsn`. A `project_acl` EXISTS arm joins the policy when shared projects land (go-live).
  Every other tenant table scopes by `project_id IN (SELECT id FROM projects)` — policy subqueries run as
  the querying role, so the `projects` policy is the whole tenancy decision; `tasks` (no `project_id`)
  scopes through `runs`.
- **Background authority is explicit (ADR 0018):** trusted reconciliation/deletion uses a separate
  maintenance backend/login; workers receive the actual project owner's principal and runtime-only
  credentials. Restricted startup verifies migration history without DDL; schema migration runs
  offline. See [the activation contract](../POSTGRES_RUNTIME_ROLES.md). Owner compatibility mode
  remains available. Cross-store fencing and active-job revocation are still separate work.
- **Core repositories stay tenancy-agnostic:** they never look up "the current user"; the overlay resolves the
  user and sets the GUC; the SQL is unchanged; RLS does the filtering. This is why the *same* core ports run in
  both editions and RLS is an overlay concern the core is oblivious to.

### 5.3 Authentication & API security (cloud overlay)

**Library (D4): `fastapi-users`, self-hosted.** Owns register / verify / reset / login; the overlay owns ACL,
PATs, the RLS handoff, quota. Thin, auditable (~2 kloc) — do **not** push the tenancy/ACL model into it.
*(Maintenance-mode status + fallback: §9.)*

**Auth schema (SQLAlchemy/Alembic-native — the one place async SQLAlchemy is idiomatic):** `auth.user` (+
`token_version INT` bulk-revocation gate), `auth.oauth_account` (reserved OIDC), `auth.refresh_token` (custom
— `token_hash BYTEA` = SHA-256, `family_id`, `expires_at`, `revoked`; rotation + reuse-detection),
`auth.personal_access_token` (`token_hash BYTEA`, `prefix`, `scopes TEXT[]`, `expires_at`, `revoked`).

**Tokens & cookies.**
- **Access JWT — RS256, 15 min**, `aud=ghsci:api`, claims `sub`/`tv`/`verified`. Delivered to the SPA as the
  **`ghsci_session`** httpOnly cookie (`SameSite=Lax`, `Secure`, `Path=/api`); API clients send it as
  `Authorization: Bearer`. RS256 (not HS256) so the BFF + every API replica verify with the *public* key
  without the signing secret. Near-instant revocation via `tv` vs `auth.user.token_version` (60 s Redis cache).
- **Refresh token — 7 d, httpOnly `ghsci_refresh` cookie** (`Path=/api/v1/auth/refresh`, `SameSite=Strict`),
  **rotated every use**; a revoked token in a family revokes the whole family (theft signal). SHA-256-hashed
  at rest (`auth.refresh_token.token_hash`).
- **PATs** for CLI/notebook/CI: `ghsci_p_<32·base62>_<crc6>` (GitHub-style, secret-scanner-detectable, offline
  CRC pre-check), **hashed at rest with HMAC-SHA256 under a server-side pepper** (not bcrypt — 190-bit tokens
  don't need slow hashing; a single indexed lookup, and the pepper is cheap defense-in-depth if the table
  leaks), 12-char plaintext `prefix` for listing, scopes `projects:read|write`, `runs:read|write`,
  `uploads:write`, `admin`.
- **Resolution:** two fastapi-users backends share the JWT strategy — **cookie** (SPA) + **bearer** (API).
  `get_current_principal` tries Bearer JWT → APIKey PAT → `ghsci_session` cookie JWT → `401`. Quota + audit key
  on `user.id` uniformly; `runs.api_credential_id` (reserved) records the PAT when a PAT drove the run.

**Authorization (ACL / RBAC).** **User-as-tenant now; org-as-tenant a later additive migration** (GHSCI =
1–5-person city teams). One `owner_id` + normalized
`orchestration.project_acl(project_id, user_id, permission ∈ {read,write,admin})` (the ACL mechanism; there is
no reserved `acl_json` — this table *is* it; NULL/absent in community). **Single authz gate = a FastAPI
`Depends` factory** `ProjectPermission("read"|"write"|"admin")`, not middleware, not scattered checks. Owner ⇒
all; superuser ⇒ bypass; else ACL lookup. GET ⇒ read; apply / draft / indicators-run / upload / delete / reset
⇒ write; ACL-grant ⇒ admin. **Information hiding:** no read access ⇒ **404, not 403** (403 leaks existence).

**API-security hardening.** RFC 9457 subclasses on the existing `ProblemError`
(`AuthenticationError`/`InvalidTokenError`/`InsufficientScopeError`/`RateLimitExceededError`);
`WWW-Authenticate` on 401; OpenAPI security schemes + Swagger Authorize; **CORS locked** to the SPA origin
(`allow_credentials=True`); **CSRF double-submit cookie** (`ghsci_csrf` non-httpOnly + `X-CSRF-Token`) for the
cookie flow only (Bearer/PAT exempt); COOP/CORP headers; **slowapi + Redis** rate limits keyed on `user.id` (IP
fallback), heavy per-endpoint caps on apply / indicator-run.

### 5.4 Frontend auth/session integration (SvelteKit — client-only SPA, cloud)

**The app is a client-only SPA (`ssr = false`, adapter-static) — deliberately** (SSR previously broke persisted
UI state).

> **Superseded by the v1 static migration.** `hooks.server.ts` and the whole
> adapter-node layer are **gone**: the app is built with `adapter-static` and
> FastAPI serves it. There is no Node process to host a BFF, so the plan below
> does not "reuse an existing proxy" — see the revised bullet. So auth must **not** be designed around SSR page loads or `event.locals` (an earlier draft did — it
was wrong for this frontend). Correct model:
- **Tokens in httpOnly cookies only** (`ghsci_session` access, `ghsci_refresh` refresh) — no
  localStorage/in-memory token (XSS posture: a map app loading third-party tiles + user data is a higher-XSS
  surface). Cookies work independent of SSR.
- **The refresh endpoint belongs to FastAPI, not to a Node layer.** The v1 migration deleted `hooks.server.ts`
  and the adapter-node server with it, so there is no BFF to extend and reintroducing one would mean a second
  place to get auth wrong. `POST /api/v1/auth/refresh` reads the httpOnly refresh cookie server-side and sets
  the new `ghsci_session` cookie; the refresh token never reaches client JS, which was the whole requirement.
  FastAPI is the resource server and the authoritative check on every call regardless, so this removes a hop
  rather than adding a component. **No SSR JWT verification** — there is no SSR to optimize.
- **Auth gating is client-side:** on load the client calls `GET /api/v1/auth/me` (cookie auto-sent); `401` →
  redirect to `/login?next=…`. A root-layout client guard + a client `requireAuth` helper wrap protected routes
  (**not** `+page.server.ts`). Public route group `(auth)/` (login/register/verify/forgot-password/
  reset-password).
- **Silent refresh:** ~13-min client interval → `POST /auth/refresh`; plus 401-intercept-and-retry-once in the
  API-client wrapper.
- `authStore` (Svelte 5 rune) hydrated from `/api/v1/auth/me`. In the community edition these auth routes/
  guards are absent (edition build), so the self-hosted SPA has no login wall.
- **Scope note (this is only the entry):** the multi-tenant frontend also needs per-user project scoping, the
  Explore/Results/Data pages behind auth, a token-management UI, and an admin/superuser surface — a real
  frontend slice across P3–P4, not just the login page (tracked in §9).

### 5.5 User spaces & object storage (`FileStore` port)

**Decision.** New **`FileStore` port** in `core` with its **filesystem** adapter (community — current
behavior); the **S3-compatible** adapter lives in the `cloud` overlay (`cloud/storage_s3/`; MinIO dev,
Cloudflare R2 / S3 prod). In the cloud edition, uploads *and* generated results (rasters, PMTiles, exports)
move off local disk into per-tenant object space; the community edition writes to local disk as today.

- **Per-tenant key layout:** `tenants/{owner_id}/projects/{project_id}/{zone}/{artifact}` (`zone` ∈
  raw/standardized/curated/serving). Prefix isolation enforced in *both* the adapter (prepends the tenant
  prefix; never trusts a caller-supplied absolute key) and bucket policy (defense in depth).
- **Uploads become presigned, but validation stays server-side.** The current `uploads.py` staging flow
  (`stage_source_file` + vector-suffix and path-traversal guards) is **re-implemented as the cloud FileStore
  path** (the community `uploads.py` is unchanged): the browser/CLI uploads **directly to object storage** via
  a presigned request the API issues *after a quota pre-check*; the API never proxies bytes. **The presign is
  advisory, not an enforced byte cap** (a presigned PUT cannot bound size), so hard enforcement is: **presigned
  POST with a `content-length-range` policy condition** (caps per-object size at the policy level) + a **cap on
  concurrent in-flight multipart uploads per tenant** + an **S3-event post-upload reconcile** (verify actual
  bytes against remaining quota → reject/delete + fail the run if over). The suffix/type validation is
  preserved as a server-side check on the completion callback.
- **`materialize_to_scratch(key) → local path`:** loaders/indicators needing a real local file (osmium/OSMnx,
  rasterio, GDAL) get a cached local materialization; the community filesystem adapter = identity.
- **`source_fingerprint` continuity:** external-file loaders fingerprint over object ETag/size/key instead of
  local bytes — the idempotency contract is preserved.
- **Durable caches route through the FileStore / a shared tier.** The existing two-tier artifact cache
  (`caching.py` + `loaders/_artifact_cache.py`) and the population auto-fetch download cache
  (`loaders/builtins/_population_fetch.py`, ~90 MB content-addressed files) are **local-`Path`-based with
  atomic-rename promote** — no analogue on ephemeral/multi-replica workers. In cloud: Tier-1 cross-project
  downloads (OSM extracts, population rasters) live in a **shared cache** (a shared volume or an
  `infra/`-prefixed bucket, **not** under any tenant prefix), the atomic promote becomes an object-store
  copy/put, and these bytes are **exempt from `tenant_usage.storage_bytes`** (they're infrastructure, not
  tenant data). Tier-2 per-project derivations follow the tenant prefix.

### 5.6 Quota, usage metering & subscription tiers (cloud overlay)

**Decision D5.** Quota + tiers now; **Stripe deferred** — design the hooks, don't build billing.

- **`plan_catalog`** (code-seeded): tier → limits (`storage_bytes`, `projects_max`, `apply_runs_per_month`,
  `compute_seconds_per_month`, rate-limit tier). Free / Pro / Team.
- **Maintained-counter quota** (not scan-on-write): `tenant_usage(owner_id, storage_bytes, projects_count,
  compute_seconds_month, …)` updated transactionally when artifacts are written/deleted and runs finish.
  **`QuotaEnforcer` port** (core seam; NoOp in community): `check(owner_id, resource, delta)` before an upload
  presign / project-create / apply-enqueue → `402`/`429` with the RFC 9457 body carrying the tier limit in
  `context`. O(1) read.
- **Storage quota enforcement backstop (not just drift).** Because presign can't hard-cap bytes (§5.5), the
  **S3-event post-upload reconcile is the enforcement mechanism**, not merely counter-drift correction: it
  compares actual object bytes to remaining quota and rejects/deletes + fails the run on overage. The periodic
  full reconcile against the object store (source of truth) additionally corrects counter drift.
- **`UsageReporter` port** (NoOp in community): fire-and-forget usage events → ledger. **Billing hook** = swap
  NoOp for a Stripe-metering reporter later, zero call-site change.

### 5.7 Compute dispatch: job queue & worker architecture

**Decision.** **Procrastinate** (Postgres-native job queue) in the cloud overlay. Same Postgres — enqueue is
transactional with the run row (no separate broker to keep consistent), durable, cancellable, multi-worker,
via `SELECT … FOR UPDATE SKIP LOCKED` + `LISTEN/NOTIFY` (wakeups only). Maintained/production-grade in 2026.
(arq/Celery/Dramatiq rejected — a second datastore for the queue when Postgres already has the primitives.)

- **Behind a `RunLauncher` port extracted in P0** — today `launch/run_launcher.py` is concrete free functions
  coupled to `worker_supervisor.spawn`; there is **no seam yet**, so P0 extracts an interface + a
  local-subprocess adapter. Then `queue_backend: "local"` (subprocess — community, early cloud) vs
  `"procrastinate"` (cloud at scale). **Procrastinate is not a drop-in:** the current *synchronous*
  `dispatch_and_wait` / `Prefer: wait` semantics become enqueue-and-poll — budget real work for this in P5, not
  a config flip.
- **Separate worker pool** runs applies/indicator-runs so the API stays responsive; **per-tier queues**
  (`free`/`pro`) with fairness so a free-tier bulk apply can't starve paid tenants.
- **Cancellation + resume:** the existing SSE cancel + orphaned-run-resume semantics map onto Procrastinate
  job cancellation + the run/task state machine already in `orchestration/`.
- **Concurrency:** row-level via MVCC; the "one active run per project" invariant is the **partial unique index
  from §5.1** (the app-level 409 alone races across replicas). No advisory locks, no lock tables. *(Postgres-
  queue throughput is bounded by Postgres — ample at single-city job volumes; revisit only if job rate grows,
  per §9.)*

### 5.8 Real-time progress at scale (Redis Streams, SSE — cloud)

- `OrchestrationEventBus` (`orchestration/events.py`) is today a **concrete class instantiated in `create_app`**
  (`app.state.event_bus = OrchestrationEventBus()`), not a port — it self-documents "v2 multi-process needs
  Redis pub/sub". P0 extracts an `EventBus` interface so a **Redis Streams** adapter can replace it: workers
  `XADD` run/task events; each API replica's SSE endpoint `XREAD`-tails the run stream and fans out to its
  browsers. Survives multi-replica; Streams (not bare pub/sub) give **replay/last-id** so a reconnecting client
  resumes without gaps. Community keeps the in-memory bus.
- **Why not Postgres `LISTEN/NOTIFY` (avoiding the Redis dep)?** It doesn't cover this case: **8 KB payload
  cap, at-most-once (a briefly-disconnected listener loses events — no replay), and serialization on commit
  under load**. Replay/last-id is a hard requirement here → Redis Streams.
- **Redis earns its keep across three consumers:** SSE Streams + slowapi rate-limits + the `tv`/PAT caches.
  (Procrastinate uses Postgres `LISTEN/NOTIFY` for worker wakeups — a different, tolerant use.)
- **Same public SSE contract** (`/runs/{id}/events`, same event schema) — only the bus backend changes.

### 5.9 Shared core + cloud overlay — the code-sharing architecture (headline)

**This is the load-bearing decision (D2).** Industry SOTA for one product across a self-hosted and a cloud
edition is **one repository, a shared core, and a thin cloud overlay that imports it** — the **Sentry model**
(`getsentry` imports the `sentry` core, adds billing/routes/models, and registers swappable backends +
subscribes to Django signals; self-hosted runs pure `sentry`). GitLab reached the same endpoint from the
opposite direction — it **abandoned** separate CE/EE repos/branches for a **single codebase** with the
enterprise overlay in an `ee/` subdirectory, because divergent repos made CE→EE changes "merge hell" (the exact
rot to avoid). GrowthBook and Unleash run the same core for self-hosted and managed cloud. *(We adopt the
topology idea; GHSCI's mechanism is its existing ports + a composition root, not a signal bus.)*

**Structure (the *logical* model — one repo, single CI; the physical `core/` split is *optional*, the cloud
overlay just imports the existing `ghsci` package — see the safety note below):**

```
core/  (package: the community/self-hosted edition; runs standalone; no cloud imports)
  indicators/  loaders/                  ← @indicator / @source_loader + builtins + registries
  reports/                               ← @report + report_registry  (NOT YET BUILT — milestone M12;
                                            the topology reserves its home so it lands in both editions)
  settings/                              ← ProjectConfig / DeploymentConfig models
  orchestration/                         ← runs, tasks, DAG, resolver, OrchestrationEventBus (seam),
                                            RunLauncher (seam; today at launch/run_launcher.py — moves here)
  storage/interfaces/ + storage/duckdb/  ← the 24 Protocols + the DuckDB adapter (community default)
  migrations/                            ← MigrationRunner (lifted out of the adapter) + DuckDB SQL
  filestore/  (port + filesystem adapter)
  api/                                   ← FastAPI app core (routes, middleware)
  quota.py / usage.py                    ← QuotaEnforcer / UsageReporter PORTS (NoOp defaults)

cloud/ (package: SaaS edition = core + overlay; imports core, never the reverse)
  storage_postgres/ ← PostGIS+RLS adapter (24 Protocols) + Postgres migration SQL
  auth/          ← fastapi-users, PAT, ACL, RLS SessionContext hook
  storage_s3/    ← S3 FileStore adapter
  queue/         ← Procrastinate RunLauncher adapter + worker entrypoint
  events_redis/  ← Redis Streams OrchestrationEventBus adapter
  quota_pg/      ← QuotaEnforcer + UsageReporter adapters + plan_catalog
  billing/       ← Stripe hooks (later)
  routes/        ← tenant, admin, token, billing routes
  compose_app.py ← composition root: create_app_from_deployment(deployment) + register cloud adapters into core seams
```

**Why it satisfies the requirement.** Indicators/loaders/(reports when built)/config/orchestration/storage
live in `core`. A new `@indicator` is **one PR to `core`**; both editions import `core`, so **both get it
immediately** — no release dance, no version skew, atomic cross-cutting changes, one test run. Coordination is
structural, not procedural.

**The seams (core-defined, overlay-implemented):** `StorageBackend` (DuckDB community | PostGIS cloud),
`FileStore` (fs | S3), `RunLauncher` (local subprocess | Procrastinate), `OrchestrationEventBus` (memory |
Redis Streams), `QuotaEnforcer` + `UsageReporter` (NoOp | Postgres), and a new **`SessionContext`** hook (no-op
| RLS `set_config` + current-user resolution). The **composition root** `create_app_from_deployment(deployment: DeploymentConfig)`
wires the edition: community = core with default adapters; cloud = `compose_app` registering the overlay
adapters. **Profile = wiring, not `if`s in handlers.**

**Config.** `DeploymentConfig` grows typed, `GHSCI_`-prefixed, strict groups consumed by the composition root:
`edition` (`community|cloud`), `storage.{backend, path|dsn, pool}` (community: DuckDB `path`; cloud: Postgres
`dsn`+`pool`), `auth`, `tenancy`, `quota`, `object_storage`, `queue`, `observability`, `redis`. Community
defaults keep current behavior.

**What this touches, honestly (safety).** The **domain is genuinely untouched** — indicators, loaders, config
models, and the orchestration algorithms are *imported*, not edited; a new `@indicator` lands in both editions
in one PR (verified against the real code). The Postgres adapter, auth, RLS, S3, queue, and quota are **new
files** the community edition never imports. **But** the code does **not yet expose the seams** the overlay
needs: today `storage/manager.py` hardcodes `if backend != "duckdb": raise`; `RunLauncher` is free functions;
`OrchestrationEventBus` is a concrete class instantiated in `create_app`; `DeploymentConfig` reserves none of
the auth/quota/edition groups; there is no auth `Depends`. So the honest touch to inherited code is **~6–9
composition/seam files** — `api/app.py` (edition hook + router-level auth deps + bus/backend wiring),
`settings/deployment.py` (new config groups + widen `storage.backend`), `storage/manager.py` (make the backend
pluggable), `api/dependencies.py` (current-user + authz deps), the transaction boundary (`atomic()` / a
per-request adapter, for the RLS session var), and later `run_launcher.py`/`events.py` (extract the queue +
event-bus ports). **These are the composition/seam layer, not the domain.** Every change is **behavior-
preserving when `edition=community`** (the seams are *widened*, community stays the default path) and **gated by
the existing test suite passing unchanged** — that is the real safety guarantee, and it rides on current test
coverage being solid. Done on a PR, CI-gated, revertible. A physical `core/`/`cloud/` folder split is
*optional* — the overlay works by importing the existing `ghsci` package; `core/` in the diagrams is the
*logical* community surface, not a required folder move.

**Licensing (decide at P0, not blocking).** Open-core norm: `core` open source (as today); `cloud/` overlay
proprietary or source-available (Sentry uses an FSL/BSL-style "open after N years"). A separate `LICENSE` for
the `cloud/` tree (same open-core discipline as GitLab/Sentry).

### 5.10 Deployment & infrastructure (cloud)

- **Managed-first, no Docker-orchestration complexity** (deployment-simplicity constraint): **Fly.io** (or
  equivalent) for API replicas + worker pool + the SvelteKit node; **Neon** (managed Postgres + PostGIS) or Fly
  Postgres; **Upstash Redis**; **Cloudflare R2** (S3 API, zero egress) for object storage; **Pulumi** (typed
  IaC).
- Two process types — `web` (uvicorn API, serving the static SPA, behind edge TLS) and `worker` (Procrastinate) —
  scale independently. Community edition = one process + **embedded DuckDB** (no external server, no Redis/S3/
  queue required).
- Secrets via the platform store: RS256 keypair, DB DSN, Redis URL, S3 creds, PAT pepper injected as env.

### 5.11 Observability & audit

- **structlog** (JSON logs) + **OpenTelemetry** traces (FastAPI + psycopg instrumentation) + **Sentry**
  (errors). Every log/span carries `request_id` (already stamped by `RequestContextMiddleware`,
  `api/middleware/observability.py`), `owner_id`, `project_id`, `run_id` — extend the middleware with tenant
  context (cloud).
- **Audit log** (append-only Postgres table, cloud): auth events (login/refresh/revoke), ACL grants, applies,
  deletes, PAT create/revoke — who / what / when / from-where.
- **Run-level OpenLineage** stays (`orchestration/lineage.py`), but its **on-disk JSON sink moves to object
  storage** (HTTP transport still reserved); enrich events with tenant. `code_version.py` stamping is unchanged.

### 5.12 Security & threat model

- **OWASP-aligned controls:** RLS failure-closed + `NULLIF` blank-safe (tenant isolation) · httpOnly cookies +
  CSRF (session hijack) · HMAC-SHA256+pepper PATs + secret-scanner format (token leakage) · rate limits
  (abuse) · presigned-POST `content-length-range` + per-tenant prefixes + post-upload reconcile (cross-tenant /
  oversize object access) · transaction-local, UUID-validated `set_config` GUC, no autocommit (no injection /
  pool leakage) · refresh rotation with reuse-detection (theft) · partial-unique-index run guard (no
  double-enqueue).
- **GDPR:** per-tenant export + erase are bounded operations (owner_id-scoped rows + the tenant key prefix);
  data-processing records; EU-region residency option.
- First superuser bootstrapped via CLI (`ghsci admin create-superuser`), **never** an API endpoint.

### 5.13 Testing strategy (multi-tenant, RLS, auth, quota, load)

- **The Tier-3 contract suite is the backend parity net** (Principle 6): the same port-contract tests run
  against **both** the DuckDB adapter (already green) **and** an ephemeral Postgres (testcontainers) — parity
  proven before the cloud trusts the new adapter. The suite lives in `core`; both backends stay green.
- **Numeric parity (not just API shape) — a distinct, load-bearing gate.** The contract suite proves the
  *interface* matches; it does **not** prove DuckDB and PostGIS compute the **same indicator numbers** (spatial
  predicates, projection, floating-point, ordering can diverge). Add a **golden-value parity test:** run the
  full indicator sweep on a reference city (e.g. Las Palmas) through **both** backends and assert per-indicator
  values match within a documented tolerance; investigate every diff before trusting the Postgres numbers.
  This is the **P1d** gate — the single biggest correctness risk in the migration.
- **New cloud suites:** RLS isolation (user A cannot read/write user B — cross-tenant queries return **0 rows
  at the DB**, incl. the blank-GUC and unset-GUC cases), run-uniqueness (concurrent enqueue → one wins, one
  409, via the partial index), auth flows (register→verify→login→refresh→revoke; PAT create→use→revoke; ACL
  404-not-403), quota (limit → 402/429; oversize-upload reconcile rejects), CSRF (missing/wrong token → 403).
- **Edition matrix in CI:** run the `core` suite (community) **and** the `core+overlay` suite (cloud) on every
  PR — this mechanically proves a core change didn't break either edition. Include the **catalog byte-identical
  snapshot guard** (`tests/unit/test_rollup_catalog_snapshot.py`) in *both* editions so the indicator/rollup
  manifest can't diverge. Map onto the existing six-tier pyramid; `make_project_config` + stub-chain seams gain
  an optional `current_user`. Tier-5 E2E (Playwright) walks the browser auth journey; a load test (per-tier
  queue fairness, SSE fan-out, RLS query cost) gates P6.

## 6. Cross-cutting

- **New Postgres data model (cloud):** `auth.user` / `oauth_account` / `refresh_token` / `personal_access_token`;
  `orchestration.project_acl`; `plan_catalog`; `tenant_usage`; `owner_id`/`project_id` + RLS policies on
  existing tables; the `one_active_run_per_project` partial unique index; append-only audit table.
- **Config surface (`DeploymentConfig`):** `edition`, `storage.{backend, path|dsn, pool}`, `auth`, `tenancy`,
  `quota`, `object_storage`, `queue`, `observability`, `redis`.
- **The layers manifest (cloud only).** Today's materialized layers manifest served from the *global* DB
  (`api/routes/layers.py`, `migrations/v1/global/0004…`) is a DuckDB single-writer-lock workaround (serve a
  cached manifest "without opening the possibly-locked per-project DB" + a `project_db_locked` fallback). In
  the **cloud/Postgres** edition that lock is gone (MVCC), so the manifest can collapse into direct reads, and
  where it's kept for speed the manifest row becomes an RLS-scoped surface. The **community DuckDB** edition
  keeps the manifest workaround unchanged (the single-writer lock still applies there).

## 7. Implementation roadmap (phased)

- **P0 — Build the seams + overlay scaffold (behavior-preserving; a real refactor, not a one-liner).** Extract
  the injection points the overlay needs, each keeping the community path as the default: make
  `storage/manager.py` backend-pluggable (register an adapter instead of the hardcoded `if duckdb`); extract a
  `RunLauncher` port from today's free functions + an `EventBus` port from `OrchestrationEventBus`; add a
  current-user / `SessionContext` dependency seam; add the `edition` flag + `auth`/`quota`/`object_storage`/
  `queue`/`redis`/`tenancy` groups to `DeploymentConfig` (widen `storage.backend` + add `dsn`/`pool`); add
  `create_app_from_deployment(deployment)` + the guarded overlay-load hook in `create_app`. Add the `ghsci_cloud/` overlay
  package (imports `ghsci`) + ADR + v2 doc set (`21_CLOUD_MULTITENANCY.md`). **Community stays byte-for-byte**
  (default path unchanged), **proven by the existing suite passing unchanged**, and the **edition-matrix CI**
  (community + cloud legs) starts here. *This is ~6–9 composition/seam files — behavior-preserving, but not a
  one-line hook. The domain is untouched. The `MigrationRunner` "lift" is optional — the overlay can ship its
  own Postgres migration applier.*
- **P1 — Postgres/PostGIS adapter (the biggest phase; realistically 2–4 sub-steps, `cloud`).** A second
  adapter (`cloud/storage_postgres/`) implementing the 24 Protocols. Sequence it: **(P1a)** schema + migrations
  + plain repository/CRUD ports against Postgres, parity-green; **(P1b)** spatial — geometry round-trip, the
  `ST_AsMVT`/`ST_TileEnvelope` tile pipeline, the recursive-CTE closure; **(P1c)** real FKs + the
  `one_active_run_per_project` partial index + the layers-manifest read path; **(P1d)** the DuckDB↔Postgres
  **numeric parity** validation (§5.13). **DuckDB stays untouched.** *This is not one sprint — budget
  accordingly. No DuckDB deletion, no forced data migration.*
- **P2 — Tenancy/RLS (`cloud`).** owner_id/project_id + RLS policies (`NULLIF`-guarded) + roles; the
  `SessionContext` hook; `project_acl` + `ProjectPermission` gate. *(Not user-facing without P3 — see §8.)*
- **P3 — Auth (`cloud`).** fastapi-users + PATs (HMAC+pepper) + auth middleware + **client-side** frontend
  login/session (§5.4) + a minimal `hooks.server.ts` `/auth/refresh` proxy if absent; auth-flow + CSRF gates
  join the edition-matrix CI (which runs from **P0**). **Redis is needed here** (auth rate-limit + token cache),
  not only P5.
- **P4 — User space + quota (`cloud`).** `FileStore`/S3 + presigned-POST uploads + reconcile enforcement +
  shared/non-tenant caches; `QuotaEnforcer`/`UsageReporter` + tier catalog.
- **P5 — Compute queue (`cloud`).** Procrastinate worker pool behind `RunLauncher`; SSE → Redis Streams.
- **P6 — Cloud deploy + hardening.** Managed services (Neon/Upstash/R2/Fly), Pulumi IaC, audit, security
  review, load test.
- **Later** — Stripe billing (additive; hooks designed in P4).

P0 carves the repo (no behavior change); P1 delivers the Postgres adapter (the community edition stays on
DuckDB, untouched); **P2+P3 together** deliver a **working multi-tenant hosted app** (P2 alone sets an RLS GUC
nothing resolves — not shippable as a product on its own); P4–P6 SaaS hardening. The `core` (community, DuckDB)
CI stays green throughout — proof the overlay never leaked into core.

## 8. Rollout & migration

- **No forced data migration; DuckDB stays for single-machine.** Community installs keep running on embedded
  DuckDB indefinitely — nothing to migrate. A community project can *optionally* **graduate to the cloud** via
  a one-time importer that reads its DuckDB through the ports and writes through the Postgres adapter (assigning
  `owner_id` at import). The importer reuses the port contract, so it's a thin read-one-write-other loop.
- **Greenfield cloud tenants** — no migration burden; the SaaS is a new deployment target.
- **Gates (each suite → its phase):** Tier-3 parity gates **P1**; RLS-isolation + run-uniqueness gate **P2**;
  auth-flow + CSRF gate **P3**; quota + oversize-reconcile gate **P4**; the load test gates **P6**. The edition
  matrix runs every PR from P0. No phase merges past a red gate.
- **"Shippable" = mergeable to a green `main` in both editions**, behind the `edition` flag + phase toggles —
  not necessarily deployable as a standalone product (P2 is the exception, above). `main` is always releasable
  in the community edition and, from P3, in the cloud edition.

## 9. Risks & open questions

**Reconciled during synthesis + review:**
- **DuckDB kept vs retired** → **kept for the community/single-machine edition** (embedded, no external server
  — the reason DuckDB was chosen); Postgres/PostGIS **added** as the cloud edition's backend, behind the same
  24 ports (D1). Both backends coexist; the composition root selects.
- **Topology (one-repo vs branch vs separate repos)** → **one repo, shared `core` + `cloud` overlay** (D2,
  §5.9) — chosen by the user after weighing an independent-branch alternative. Rejected: a long-lived cloud
  branch (GitLab's abandoned anti-pattern; ongoing merge cost) and separate repos (version skew). Kept
  low-risk — the overlay imports the existing code; the only current-app edit is a small guarded entrypoint
  hook (§5.9), no forced restructure.
- **"MVCC handles all concurrency"** → corrected: in the **Postgres** adapter, MVCC handles row concurrency but
  one-active-run-per-project needs a **partial unique index** (the app-level 409 races across replicas). The
  **DuckDB adapter keeps its `_GLOBAL_LOCK`** (single-machine); the partial index is the Postgres equivalent
  (§5.1/§5.7).
- **Sync vs async DB** → sync psycopg3 ports (data) + async SQLAlchemy isolated to the `auth` schema only.
- **GUC** → single canonical `set_config('app.current_user_id', :uid, true)`; `NULLIF`-guarded, no autocommit.
  (Later renamed: shipped as `ghsci.principal` — see §5.2.)
- **Queue now vs later** → Procrastinate target, gated behind `RunLauncher` so the local subprocess ships
  first.
- **Doc-vs-code corrections (from the code-fidelity review)** → 24 Protocols (not 19); **the seams are not
  pre-existing** — `RunLauncher` is free functions, `OrchestrationEventBus` is a concrete class, `StorageManager`
  hardcodes duckdb, `DeploymentConfig` reserves no cloud groups → **P0 builds them** (behavior-preserving);
  per-project guard is `find_in_flight`/`open_run_if_none_in_flight`; `acl_json` was reserved *on paper* in
  `16_SECURITY_AND_DEPLOYMENT.md` but never in SQL → normalized to `project_acl`; `@report` is unbuilt (M12);
  the frontend is a **client-only SPA (`ssr=false`)** → auth is client-side, not SSR (§5.4).

**Open (decide before/within the relevant phase):**
- **`fastapi-users` is in maintenance mode (2026)** — security/dep fixes only. Accept (stable, ~2 kloc,
  auditable) with a **fallback plan**: the surface is thin enough to vendor or replace with Authlib + a custom
  user model if it goes unmaintained. Revisit at P3.
- **RLS performance at scale** — validate index coverage (`owner_id`, `project_id`, ACL join) + plan cost under
  the P6 load test. Low risk at single-city per-project volumes, but measure.
- **PostGIS adapter parity gaps** — behavior the DuckDB adapter does app-side (closure recompute, MVT, FK
  checks) must be reproduced natively by the Postgres adapter and match under the parity suite; budget P1 time
  for what it surfaces.
- **Procrastinate throughput** is bounded by Postgres — ample at our job volume; revisit only if job rate
  grows.
- **Edition licensing** — `core` vs `cloud/` overlay license; decide at P0 (separate `LICENSE` per tree).
- **Email provider** (verify/reset) — SES (recommended deliverability) vs SMTP; `AuthSettings.email_smtp_*`
  covers both. Decide at P3.
- **Org-tenancy timing** — ships user-as-tenant + `project_acl`; promote to org-as-tenant only for a real
  multi-lab customer (additive migration, designed-for).
- **Per-project PAT scoping** deferred to v3 (v2 PAT scopes global over owned projects).
- **Managed-service cost model** (Neon + Upstash + R2 + Fly) — size against target concurrent tenants before
  committing IaC in P6.

**Surfaced by the review — real v2/GA requirements the earlier draft omitted:**
- **DuckDB↔PostGIS numeric divergence** — the single biggest correctness risk; gated by the golden-value
  parity test (§5.13, P1d). The contract suite alone does **not** cover it.
- **Backups / PITR / DR** — *none* was specified. Add managed-Postgres PITR + object-store versioning + a
  written restore runbook (tested) before GA (P6).
- **GDPR erase runbook** — the "bounded operation" claim needs concrete mechanics: an `owner_id`-scoped cascade
  delete + object-prefix purge + the audit-log retention exception; design at P2/P4, not hand-waved.
- **Connection-pooling mode × RLS** — with a transaction-pooler (PgBouncer / Neon pooled endpoint), confirm the
  transaction-local `set_config(..., true)` GUC is safe in **transaction**-pooling mode and **forbid**
  session-level GUCs; validate at P2 (a wrong pooling mode silently breaks tenant isolation).
- **Managed PostGIS availability** — confirm the chosen host provides the required PostGIS version/extensions
  (Neon supports PostGIS; verify version) **before** committing IaC in P6.
- **Auth-endpoint rate limits** — tighter brute-force limits on `login`/`register`/`refresh` specifically,
  beyond the general limiter (P3).
- **Email deliverability lead time** — the verify/reset provider + domain warm-up can block P3 signup; start
  provisioning early.
- **Cost ceilings + alerting** — spend caps + alerting (only telemetry is specced today); P6.
- **Multi-tenant frontend scope** — per-user project scoping, Explore/Results/Data behind auth, a token UI, an
  admin surface (§5.4 scope note) — a real P3–P4 frontend slice, not just the login page.
- **Effort honesty** — this is a **multi-month** effort. P1 alone is 2–4 sub-steps; the queue rework and the
  frontend are substantial; only the *domain-sharing* (a new indicator in both editions, one PR) is genuinely
  cheap. Nothing here is a "config flip."
- **Scope trim for single-city scale** — per-tier queue *fairness*, org-tenancy, and arguably RS256-over-HS256
  may be over-built for one-region-per-project; keep only with justification, else defer. Candidates to cut
  from v2.0.

## 10. Glossary & references

**Glossary.** *Core / overlay* — the shared community edition (`core`) and the cloud edition = core + a thin
overlay that imports it (Sentry model). *Edition / version* — the product shipped from a build (community =
core alone; cloud = core + overlay), selected by the composition root from `DeploymentConfig.edition`. *Seam* —
a core-defined port/hook the overlay implements (FileStore, RunLauncher, OrchestrationEventBus, SessionContext,
QuotaEnforcer). *RLS* — Postgres Row-Level Security. *GUC* — a `set_config`/`current_setting` variable, here the
transaction-local tenant id. *BFF* — Backend-for-Frontend (in v1 the SvelteKit node proxy; removed by the
static migration, its cookie-handling role folded into FastAPI). *PAT* — Personal Access
Token. *Presigned POST* — a signed, size-bounded (`content-length-range`) direct-to-bucket upload. *Medallion
zones* — raw/standardized/curated/serving. *Procrastinate* — a Postgres-native (no broker) durable job queue.
*MVT* — Mapbox Vector Tile (Web Mercator tile space). *Composition root* — the single place (`compose_app.py`)
that wires adapters to ports per edition.

**Code-topology (the D2 evidence):**
- [Why GitLab moved to a single codebase for CE & EE](https://about.gitlab.com/blog/a-single-codebase-for-gitlab-community-and-enterprise-edition/)
- [Sentry vs. getsentry — core + overlay, signals & swappable backends](https://develop.sentry.dev/application-architecture/sentry-vs-getsentry/)
- [Open Core Ventures — open-core licensing discipline](https://www.opencoreventures.com/blog/building-venture-scale-open-core)
- [Thoughtworks — monorepo vs multi-repo](https://www.thoughtworks.com/insights/blog/agile-engineering-practices/monorepo-vs-multirepo)

**Component references (SOTA, verified in review):**
- PostGIS RLS multi-tenancy: [RLS deep dive — Imfeld](https://imfeld.dev/notes/postgresql_row_level_security) ·
  [RLS for rock-solid multi-tenancy — Fritzsche](https://ricofritzsche.me/mastering-postgresql-row-level-security-rls-for-rock-solid-multi-tenancy/) ·
  [psycopg3 pools](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)
- Auth: [fastapi-users](https://fastapi-users.github.io/fastapi-users/latest/) ·
  [GitHub token formats](https://github.blog/engineering/platform-security/behind-githubs-new-authentication-token-formats/) ·
  [bcrypt vs fast-hash for high-entropy tokens](https://cybersierra.co/blog/bcrypt-performance-issues-api/) ·
  [RFC 9700 — OAuth 2.0 Security BCP](https://datatracker.ietf.org/doc/rfc9700/) ·
  [OWASP CSRF Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
- Queue / SSE / storage / infra: [Procrastinate](https://procrastinate.readthedocs.io/en/stable/discussions.html) ·
  [Postgres LISTEN/NOTIFY limits](https://pgdog.dev/blog/scaling-postgres-listen-notify) ·
  [Redis Streams](https://redis.io/docs/latest/develop/data-types/streams/) ·
  [ST_AsMVTGeom](https://postgis.net/docs/ST_AsMVTGeom.html) ·
  [Dynamic vector tiles from PostGIS — Crunchy](https://www.crunchydata.com/blog/dynamic-vector-tiles-from-postgis) ·
  [S3 POST content-length-range](https://docs.aws.amazon.com/AmazonS3/latest/API/sigv4-HTTPPOSTConstructPolicy.html) ·
  [advisory locks vs races](https://www.postgresql.org/docs/current/explicit-locking.html) ·
  [Cloudflare R2](https://developers.cloudflare.com/r2/) · [Neon](https://neon.tech/docs) ·
  [slowapi](https://github.com/laurentS/slowapi) · [jose](https://github.com/panva/jose)
- Internal **v1 blueprints referenced as read-only context** (they document the current single-tenant build
  and are **not modified** by this work — v2 specs live in the new v2 doc set, Principle 7):
  `docs/architecture/16_SECURITY_AND_DEPLOYMENT.md` (which already *reserves* these v2 surfaces),
  `02_DATABASE_ARCHITECTURE.md`, `03_STORAGE_ABSTRACTION.md`, `17_API_DESIGN.md`.

## 11. Implementation-readiness addendum (from the code-verified audit)

> A 10-agent audit (5 coherence × 5 implementability) verified this doc against the real code. **Verdict:
> ready-with-gaps** — the architecture holds and **P0 is startable**, but **P1/P5 need the specifics below**
> before a dev can build them without guessing, and a few §5 claims are corrected here. These are
> specification-completeness fixes, **not redesigns**. Where §5 and §11 differ, **§11 wins**.

**A. The parity net is an artifact to BUILD, not reuse (blocker — P0/P1a).** Principle 6 / §5.13 / §8 assume a
backend-agnostic Tier-3 suite, but **all 24 `tests/contract/` files hardwire `duckdb_backend()`** — no
`params=[duckdb,postgres]` fixture, no `tests/contract/conftest.py` parametrization, and the docstrings still
say "Parametrized over [memory, duckdb]" (stale — the memory adapter was removed per ADR 0001). **P0/P1a task:**
add a backend-factory fixture (params `duckdb|postgres`; the Postgres leg testcontainers-gated, skipped when
absent) in a new `tests/contract/conftest.py` and route every `duckdb_backend()` call through it; fix the stale
docstrings. Until this exists, "run the suite against Postgres" is not runnable.

**B. Two spatial read paths the `geometry(Geometry,4326)` DDL doesn't cover (blocker — P1b).**
- **Network tile layer** reads an **on-disk GeoParquet** via `edges_path` + `ST_MakeLine`
  (`storage/duckdb/tile.py:166-210`) — *not* a geometry column, and the file is **absent on ephemeral/
  multi-replica cloud workers**. Cloud path: either materialize edges into a real spatial `geometry` table at
  ingest, or route `edges_path` through `FileStore.materialize_to_scratch` + a parquet→MVT encoder.
- **`sample_point` SRID is runtime-resolved** from the network sentinel's `target_crs`, so a fixed
  `geometry(…,4326)` column **rejects its UTM geometry on insert**. Store it as **`geometry(Geometry,0)`** with
  the SRID carried in the value: `ST_SetSRID` at write, `ST_Transform` **from** the resolved SRID on read — for
  **both** the MVT path **and** `ST_AsGeoJSON list_current_features_geojson` (add the GeoJSON reader to the
  spatial-port checklist; same per-layer-CRS rule as CLAUDE.md's `_layer_geometry_crs`).

**C. One-active-run index — correct key + literal predicate (corrects §5.1/§5.7).** The real guard keys on
`(project_id, scenario_id)` — a `project_id`-only index would forbid two *scenarios* of one project running
concurrently (which is permitted). Non-terminal statuses are exactly `pending`, `running` (there is **no
`queued`**); the terminal statuses `{succeeded, partial_success, failed, cancelled}` are the
complement. DDL:
`CREATE UNIQUE INDEX one_active_run_per_project ON runs (project_id, COALESCE(scenario_id,'<base>')) WHERE
status IN ('pending','running')` — the `COALESCE`-to-sentinel stops two base-project applies co-existing.

**D. SSE replay is a wire + client change, not just a bus swap (corrects §5.8).** Drop "only the bus backend
changes." The current endpoint (`api/routes/runs.py`) emits `ServerSentEvent(event=…, data=…)` with **no `id:`
field** and never reads `Last-Event-ID`; reconnect re-snapshots from the DB. P5 must: add a monotonic `id:`
(the Redis Stream entry id) to each SSE frame, honor `Last-Event-ID` (EventSource auto-reconnect) to `XREAD`
from that id, define stream retention (`MAXLEN`/per-run TTL), and update the frontend `activeRun` SSE consumer.

**E. `OrchestrationEventBus` is three responsibilities, not one port (corrects §5.8/§5.9 — P0).** It bundles
(1) run-id pub/sub fanout, (2) per-run **cancellation flags** the orchestrator polls
(`request_cancel`/`is_cancelled`), and (3) loop-bound `asyncio.Queue`-per-subscriber (`subscribe(run_id,
loop)`); and the apply worker publishes over an **fd-3 IPC pipe** republished to the in-process bus (never the
bus directly), so "workers `XADD`" is a different data path and the Procrastinate worker (separate host, no
fd-3) has no republish channel. **P0:** split the port — pub/sub/tail separate from cancellation; in cloud
**cancellation becomes a `runs.cancel_requested` DB/queue read**, not a bus flag; feed the per-subscriber
`asyncio.Queue` from a per-replica `XREAD` tailer; and have the Procrastinate worker construct the `EventBus`
adapter from `DeploymentConfig` (retiring the fd-3 bridge in the queue path).

**F. P0 composition mechanics — name the concrete shapes (corrects §5.9).**
- The composition root is the existing `create_app_from_deployment(deployment)` **extended**, calling the
  existing `create_app(backend)` (current tests stay unchanged); the overlay-load hook lives in it.
- The RLS-GUC transaction seam is **not** `atomic()` (DuckDB-adapter-internal, TID251-banned outside
  `storage/duckdb/`) — it is the Postgres adapter's **`unit_of_work()`**. **READ paths run no transaction
  today**, so RLS-scoped reads must be **retrofitted to run inside an explicit transaction** for `set_config`
  to be their first statement.
- `StorageManager` gains a **name→factory registry** (a dict seeded with `duckdb`; the overlay registers
  `postgres`) — this is what lets `core` name no `cloud` symbol.
- **`SessionContext` is two things:** a request-scoped `CurrentUser` FastAPI dependency (`api/dependencies.py`;
  `None` in community) **plus** an adapter-facing carrier the `unit_of_work` reads for `set_config`. Because
  `app.state.backend` is a **process singleton**, the user id propagates via a **contextvar** (per-request
  binding), not a per-user backend.

**G. Tenant GUC into the apply worker + principal threading (high — P2).** Applies run in a **separate OS
process** whose `WorkerJob` IPC payload carries only `project_id` + `config_snapshot_id` — **no user identity**
— so under `FORCE ROW LEVEL SECURITY` the worker's canonical writes have no tenant GUC. And every run today is
opened with `created_by='api'` (6 sites) with no `owner_id` stamped. **P2 deliverable:** add
`owner_id`/`current_user_id` to the `WorkerJob` payload (or resolve from `project_id` in the worker, or grant
the worker a `BYPASSRLS` role scoped by explicit `project_id` — pick one and state it); thread the principal
into `open_apply_atomic(created_by=…)`; stamp `owner_id` at project-create (name the
`apply_service`/`indicators`/`projects` sites that must stop using the literal `'api'`).

**H. Object storage + quota specifics (med — P4).** Name the endpoints: `POST /uploads/presign` (quota
pre-check) + a completion/confirm callback (or S3-event) that runs suffix validation + registers a
`file_asset`; and change the apply path from a local `Path` to an object key. Object stores have **no atomic
dir rename** (today's `get_or_build` relies on it) — substitute a temp-prefix write + a last-written
marker/manifest object readers check; decide shared-volume vs re-materialize for the ~90 MB population file on
cold workers. Enumerate the **transactional quota sites:** run-finalize → `compute_seconds`; `file_asset`
register/delete → `storage_bytes`; project create/delete → `projects_count`.

**I. Numeric-parity harness — a real starting point (high — P1d, the self-named top risk).** Specify: a **Las
Palmas** reference fixture seeded identically into both backends; the full indicator sweep through each;
per-indicator assertions within a **documented tolerance** (e.g. relative `1e-6` for continuous metrics, exact
for counts); a dual-backend seed+diff harness that lists every divergence for triage.

**J. Smaller corrections to §5.**
- **`api_credential_id` does not exist** in code (verified — same status as `acl_json`). §5.3's "reserved"
  claim is wrong: it is a **NEW cloud column**.
- **CORS default** is actually `allow_origins=['*']`, `allow_credentials=False` (Starlette rejects
  wildcard+credentials). Cloud sets `allow_origins=[spa-origin]` + `allow_credentials=True` and must reject
  wildcard+credentials (P3).
- **`_GLOBAL_LOCK` serializes ALL DuckDB work (reads + writes)** — the spatial extension's process-global
  GEOS/GDAL/PROJ state, not "single-writer" — which is *why* the §6 layers-manifest workaround exists; PostGIS/
  MVCC removes read-serialization too. The DuckDB MVT path is **already native `ST_AsMVT`/`ST_AsMVTGeom`** (not
  "app-side"); the Postgres delta is only the explicit `ST_Transform(…,3857)`/`ST_TileEnvelope` framing + the
  4326 GiST pre-filter.
- **`owner_id` is `TEXT` in community / `UUID` in cloud** — the graduation importer maps/validates the
  free-text label to a real user UUID.
- **Silent-refresh cadence** derives from the TTL (~80% of the 15-min access TTL ≈ 12 min), not a magic 13.
- **`hooks.server.ts` no longer exists** — the v1 static migration removed it along with the adapter-node
  server. P3 therefore adds a FastAPI route (`POST /api/v1/auth/refresh`) that writes `Set-Cookie`, not a
  SvelteKit `+server.ts`: adapter-static strips server routes, so one could not run even if written.

**K. Existing-doc coherence (v1 docs stay frozen — Principle 7 — but note the supersessions).**
- **`03_STORAGE_ABSTRACTION.md` reserves the 2nd backend at `storage/postgres/` inside core**; this doc places
  it in the overlay (`cloud/storage_postgres/`) — this doc **supersedes** that slot.
- **`16_SECURITY_AND_DEPLOYMENT.md`'s `acl_json` column + "per-project DB = per-tenant"** are **superseded**
  here by the `project_acl` table + shared-schema RLS.
- **"v2" is overloaded in the repo** — `15_TESTING.md`/`07` use "v2"/"deferred to v2" for the *next-phase
  DuckDB* build, and `CLAUDE.md` calls the *current* DuckDB build "a working v2 implementation (M9–M10)". **In
  this doc, "the cloud edition" (glossary term) is the precise name for the Postgres multi-tenant SaaS**; treat
  bare "v2" in the numbered docs as next-phase DuckDB, not this.
- **Roadmap schemes:** CLAUDE.md uses M-milestones, `20_MIGRATION_STRATEGY.md` uses Phase 1–11 (no cloud
  phase), this doc uses P0–P6 — the cloud **P-track begins after the current M9–M10 / Phase-11 build and is
  strictly additive**. A one-line pointer is added to `CLAUDE.md`.
- **Flag for separate cleanup (stale in-code, not this doc's job):** `02_DATABASE_ARCHITECTURE.md:106`
  describes the lock as a per-connection `WeakKeyDictionary` RLock (real code is one process-wide
  `_GLOBAL_LOCK`); `src/ghsci/storage/interfaces/__init__.py:4` still says "M4 ships memory + DuckDB adapters
  for all 16 ports" (wrong count; memory adapter removed per ADR 0001).
