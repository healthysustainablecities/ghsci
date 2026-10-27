# API module review — 2026-10-27

Scope: `src/ghsci/api` (77 modules, ~23.7k lines): the FastAPI composition root,
middleware, error catalogue, dependencies, services and every router. The goal was
to remove repetition and raise modularity **without changing behaviour or the HTTP
contract**. The committed `openapi.json` is byte-identical before and after.

## Verdict

The package is in good health. It has a typed RFC 9457 error catalogue, one
handler serving every `ProblemError` by MRO, a documented route ↔ service ↔
repository rule, import-layering contracts, and tests that pin the contract.
Comments record *why* code looks the way it does, and this review respected them.

The debt was of one kind: **the same small decision written in several places**.
Examples are a `Retry-After` header, a cache policy, "get the auth runtime or
503", "load the project and check its owner", and the walk from a phase's current
output to the snapshot that produced it. Each copy is a chance for one route to
drift. The largest single smell was the composition root: `build_app` alone was
~830 lines of nested closures, with a lifespan that hand-wrote the same fail-open
block six times.

This change consolidates each repeated decision into one owner, and splits the
composition root by responsibility. The net line count is roughly flat
(23,684 → 23,669), because the helpers carry the docstrings the copies lacked.
What shrank is the number of places a rule lives.

## What changed

### 1. Composition root split (`app.py` 1,542 → 678 lines)

| Module | Responsibility |
|---|---|
| `app.py` | `create_app` (middleware order, handlers, router mounts) and a short `build_app` that composes the parts below |
| `startup_checks.py` | `validate_deployment()`: every production startup invariant (uploads sandbox, SPA presence, auth secret and TOTP key ring) as one testable function |
| `lifespan.py` | `build_lifespan()`: startup convergence, background upkeep and teardown. The six hand-written `try / to_thread / log` blocks are now `_fail_open()`, the two hand-rolled 900-second timers are `_Every`, and the stop-wait loop is `_stopped()` |
| `workflow_wiring.py` | `install_workflow()`: control plane, phase registry, publisher, incident recording, engine, reconcilers, deletion services, preflight |
| `auth_dependencies.AuthRuntime.for_settings()` | Replaces the 75-line inline construction in `create_app`. The six hourly limiters are now `per_hour(...)`, built next to the dataclass they populate |

Logger names, log messages, the order of startup steps, the evaluation-inside-`try`
semantics of every fail-open step, and the teardown order are all preserved. The
workflow wiring keeps its function-local imports, so `import ghsci.api.app` does
not load the engine. `tests/unit/test_imports_and_threads.py` still passes.

### 2. One owner per cross-cutting rule

| Rule | Before | After |
|---|---|---|
| `Retry-After` on a transient problem | 8 `problem_headers()` overrides | `ProblemError.retry_after_s` attribute (per instance for `RateLimitedProblem`) |
| `Cache-Control` policies | 9 module constants, 3 distinct values | `etag.PRIVATE_REVALIDATE`, `PRIVATE_IMMUTABLE`, `PUBLIC_SHORT` |
| 304 handling in `/templates` | own `_unchanged` / `_not_modified` / inline 304 | `etag.not_modified()`, as layers and reports already did |
| Mutating methods (guard ↔ contract) | 2 definitions that had to agree | `origin_guard.MUTATING_METHODS`, re-exported by `openapi` |
| `Idempotency-Key` header parameter | 3 hand-written `Header(alias=...)` | `idempotency.IdempotencyKeyHeader` |
| Auth runtime or 503 | `_runtime_or_503`, `_runtime`, `runtime_for` | `auth_dependencies.require_auth_runtime()` |
| Client address | `_client_source`, two `_client_ip` | `auth_dependencies.client_source()` |
| `no-store` | two `no_store` helpers and 3 inline assignments | `auth_errors.no_store()` |
| `app.state.deployment` / `.control_plane` | 32 `getattr(..., None)` sites and two private wrappers | `dependencies.get_deployment()` / `get_control_plane()` (the accessors the module docstring promised) |
| Owner id of the request | hand-derived in `projects.py` (3) and `workflow.py` | `request_owner_id()` |

### 3. Domain helpers

- **Ownership gates** (`dependencies.py`). "Load the project, then enforce
  ownership" was written four times and is now `_owned_project()`. The three
  indirect gates (incident, workflow run, run) are each a one-function resolver
  over a shared `_require_owner_of()`. Names, signatures and `@answers` markers are
  unchanged, so the route-policy coverage test sees the same dependencies.
- **Publication chain** (`workflow.publication.current_publication`). The walk
  from current state to output, phase and workflow was hand-written in
  `map_generation`, `attribution`, `indicator_service`, `builtin_examples` and
  `analysis_state`. It is now one read helper. Each caller keeps its own snapshot
  read and error policy, which really do differ: `NotFoundError`, any `Exception`,
  or none.
- **In-flight phase statuses**. `("ready", "running", "cancelling")` was written
  six times across `api` and `workflow`. It is now
  `IN_FLIGHT_PHASE_STATUSES`, next to the `TERMINAL_*` sets.
- **`AnalysisStateService.over(backend, plane, registry)`** replaces three
  identical constructions.

### 4. Route-level duplication

- **`layers.py`**
  - `_layer_or_404()` replaces four copies.
  - `_requested_generation()` replaces two copies.
  - `_manifest_cache_miss()` checks each cache condition once. Before, every
    miss re-ran the whole-manifest validation and the tile-directory listing just
    to name the reason.
- **`indicator_results.py`**
  - `_unprocessable()` replaces six hand-built 422s.
  - `_in_scope()` replaces two scope filters.
  - The `(payload, status)` tuple whose status was never read is gone.
- **`gtfs.py`**
  - `_check_slot()` is a context manager replacing two `acquire` / `try` /
    `finally` blocks.
  - `_FEED_ID_PATTERN` replaces three copies of the regex.
  - `_iso_days()` replaces three conversions.
  - `_DownloadOwner` is a NamedTuple replacing a tuple read by index
    (`owned[0]`, `owned[2]`, `owned[:2]`).
- **Admin**
  - `translate_invite_errors()` replaces four `except` chains.
  - `fresh_invite_expiry()` replaces two copies of the formula.
  - `keyset_page()` replaces two copies of the "fetch one extra row" logic.
- **`incidents.py`**
  - `_failed_steps()` replaces two loops.
  - The module docstring said the app has "no authentication boundary of any
    kind", which stopped being true when owner gates were added. It is corrected.
- **Templates**: the route-level `X-Content-Type-Options` is removed, because the
  security middleware sets it on every response.
- **Dead code removed**
  - `JsonParseError.code` was never read and named the wrong wire code.
  - A no-op `__init__`.
  - Unreachable `else` branches in the DB gate's timing.
  - An unused logger in `assets.py`.
  - A duplicate of `_aware()` in `assets.py`.
  - `_NullLease`, replaced by `contextlib.nullcontext()`.
  - A dead `except RegionResolutionError: raise`.
  - Redundant `FileNotFoundError` entries next to `OSError`.
- **Docs**: the `17_API_DESIGN.md` cache table now matches the code
  (`max-age=0`, as the code's own comment explains).

## Found, not changed — decisions for the owners

These are behaviour issues the review confirmed by reading the code. Fixing them
would change behaviour, so they are left for an explicit decision.

1. **`/indicator-results/{id}/export` skips `_reject_compute_intermediate`.**
   `/values` refuses an ephemeral sample-grain result set with a 404. The export
   returns an empty 200 for it, which is exactly the case the guard was written to
   prevent.
2. **`POST /auth/password` checks `current_password` with no rate limit.** Login,
   TOTP and token re-authentication all reserve the sign-in budget. A stolen
   session can therefore guess the password here without limit, and the 429 the
   route declares can never occur.
3. **The identity store being down answers 500 on some admin routes and 503 on
   others.** `AuthStoreUnavailableError` (a `RuntimeError`) has no app-level
   handler. It becomes 503 only where a route translates it (create, resend,
   convert), and 500 on list invites, revoke invite, list and update access
   requests, and user patch. A handler on the admin router, or an app-level
   mapping, would make it uniformly 503. That is a contract change.
4. **Project reset leaves `report_generation` current.**
   - `reset_project_data` and `clear_all_indicator_results` invalidate only
     `data_preparation` and `indicator_computation`.
   - The reset also deletes `artifacts/` except diagnostics.
   - So the workspace can list report PDFs that then 404.
   - Invalidating the registry's descendants, as `workflow_service` does, would
     fix it.
5. **The template preview's CSP never reaches the client.** The route sets
   `default-src 'none'; style-src 'unsafe-inline'`, but `SecurityHeadersMiddleware`
   overwrites `Content-Security-Policy` on every `/api` response. Either the
   middleware should `setdefault` the header, or the route line is dead. It is
   left in place so the intent stays visible.
6. **The upload quota and the admin usage page measure differently.**
   `uploads._used_bytes` counts symlinks' own size and tolerates only
   `FileNotFoundError`. `maintenance_service.dir_size`, used for the admin usage
   page, skips symlinks and tolerates any `OSError`. The quota you enforce and
   the usage you display should agree.

## Recommended next steps (not done here)

Ordered by value over risk.

1. **Use `ReadableProjectBackendDep` where it was meant to be used.** About ten
   routes still hand-roll `project_db_locked → PipelineRunningError →
   open_project_backend_or_404`. Moving them to the dependency adds documented
   409/404/503 responses to their operations, which changes `openapi.json`. Do it
   as a deliberate contract PR, or add a plain sync `open_readable(request, id)`
   for use inside the existing gate closures.
2. **A download-response helper.** `Content-Disposition` is built by hand in six
   routes, and the GeoJSON-with-`attribution` collection in two. A
   `downloads.attachment(body, media_type, filename)` helper would put filename
   quoting in one place.
3. **Charging a quota with a global ceiling.** "Report both quotas, then record
   both" appears in public auth, access requests, invite minting and GTFS checks.
   A `ratelimit.charge(...)` helper should keep each caller's error translation
   explicit, which is why it was not done here.
4. **A sign-in budget helper** for login, TOTP and token re-authentication. Keep
   each site's reservation order: it decides which 429 wins.
5. **Typed application state.** `app.state` is an untyped bag read through
   `getattr`. A frozen `AppServices` dataclass, set once by the factory and read
   through one accessor, would let mypy check the composition root end to end.
   This is the 2026 FastAPI norm (typed lifespan state). The accessors added here
   are a step towards it.
6. **Smaller items**
   - `maintenance_service.build_reset_manifest` could be table-driven.
   - `region_service` builds `FileSpec` and `PlaceSpec` twice each.
   - `gtfs.py` reads the deployment eight times per request; a per-request
     context would remove that.
   - Both pure-ASGI guards hard-code the problem `type` URI. A dependency-free
     `problem_wire` module would keep their encode-once design.

## Verification

- `ruff check`, `ruff format --check` (all trees), `mypy src/ghsci src/ghsci_server`
  and `lint-imports` (4 contracts kept) all pass.
- **`openapi.json` is byte-identical.** It was regenerated from the code and
  compared with `cmp` against the committed file, which the base commit also
  reproduces byte for byte.
- **Test suite**: the unit, integration, e2e and contract tiers (`not slow`, `not
  scaling`, `not network`) were run against the base commit and against this
  change. The same tests pass and fail on both. The failures on both sides come
  from the sandbox, which cannot download DuckDB's `spatial` extension.
- **Production composition root.** `build_app` was booted with its lifespan,
  served a request, answered a conditional GET with 304, and shut down. The
  behaviour matched the base commit exactly. For this check only, spatial loading
  was stubbed out.
- **New helpers** were checked directly:
  - `Retry-After` values, class and instance;
  - invite-error mapping, including `InviteNotLiveProblem` keeping its state;
  - `keyset_page` cursors;
  - every missing link of `current_publication`;
  - the `_fail_open`, `_Every` and `_stopped` semantics;
  - the order of the auth-sweep log lines.
