# API Design

This document is the unified contract for GHSCI's HTTP API. Endpoint specs scattered across other docs (orchestration, indicators, scenarios, reports) reference *this* document for shared conventions: versioning, error shape, pagination, idempotency, SSE, auth hooks, OpenAPI generation. The per-feature docs continue to own their endpoint inventory; this doc owns the cross-cutting rules.

## Status

**Implemented incrementally as backend milestones land** (see `20_MIGRATION_STRATEGY.md`). The conventions here are the architectural commitment; concrete endpoints land per their owning doc. The unified formalization (this doc → openapi.json → SDKs) is the explicit *post-backend-stability* milestone in the implementation roadmap.

## Why one document

GHSCI's frontend, generated TypeScript SDK, Python notebooks, external dashboards, and any future third-party integrators all consume the same API. Without one place that says "this is how errors look, this is how pagination works, this is how versioning happens," each endpoint family invents its own answer. We've already started that drift — endpoint specs live in `12_ORCHESTRATION.md`, `07_INDICATOR_ARCHITECTURE.md`, `14_SCENARIO_ARCHITECTURE.md`, and `13_REPORTS.md`. This doc consolidates without duplicating.

## Foundational decisions

| Concern | Decision |
|---|---|
| Style | Resource-oriented HTTP/JSON. **Not GraphQL** (REST + OpenAPI generates better TS/Python SDKs for our consumers, with no separate query language to learn; resource shapes are well-defined). **Not gRPC** (HTTP/JSON suits browser, notebook, and CLI consumers; no Protobuf toolchain dependency). FastAPI-native. |
| HTTP version | HTTP/2 minimum (transparent multiplexing for SSE; standard ALPN negotiation). HTTP/3 (QUIC) supported when the deployment's reverse proxy enables it. |
| OpenAPI version | **OpenAPI 3.1** explicitly (which uses JSON Schema 2020-12 as the schema language — full alignment with Pydantic v2's schema output). Not 3.0. |
| Schema source | **Pydantic v2 models in the backend** (single-source-of-truth IDL per `08_INDICATOR_AUTHORING.md`). OpenAPI 3.1 is generated; SDKs are generated; nothing is hand-coded. |
| Versioning | URL prefix (`/api/v1/`); additive evolution within v1 forever; breaking changes require `/api/v2/`. Same posture as Stripe / GitHub / most public APIs. |
| Identifiers | **UUIDv7** for newly-issued primary keys (time-sortable, B-tree friendly). UUIDv4 still accepted for backward compatibility with externally-issued IDs. UUIDs serialised as strings (the canonical 36-char hex form). |
| Date / time | **RFC 3339** (the IETF profile of ISO 8601). UTC always (`2026-05-02T14:30:00Z`). No timezone offsets, no naive datetimes. There is no project timezone; the browser renders in the viewer's. |
| Error contract | **RFC 9457 Problem Details for HTTP APIs** (`application/problem+json`). |
| Pagination | Cursor-based, opaque tokens: `limit` (capped) and `page_token` in, `next_page_token` and an RFC 8288 `Link: <…>; rel="next"` out, on every paged list. |
| Filtering / sorting | Closed set per endpoint; flat-equals + range filters; `order=` supports compound ordering. |
| Idempotency for client writes | **`Idempotency-Key` request header** per IETF `draft-ietf-httpapi-idempotency-key-header` (Stripe-style). A key reused for a different request is a 422. |
| HTTP caching | **`ETag` + conditional requests** (`If-None-Match` as RFC 9110 defines it: `*` or a list of tags, compared weakly) on every cacheable GET. `Cache-Control` per endpoint class. HEAD on every GET route. |
| Compression | `gzip` minimum; `br` (Brotli) supported. Negotiated via `Accept-Encoding`. |
| Rate-limit headers | `RateLimit` and `RateLimit-Policy` per IETF `draft-ietf-httpapi-ratelimit-headers-11`, on the routes that charge a quota (sign-in, invites, access requests, timetable checks and downloads). |
| Tracing | **W3C Trace Context** (`traceparent`, `tracestate` request headers; emitted on every response). `X-Request-ID` for human-friendly correlation. |
| Async long-running operations | **202 Accepted + `Location` header** pointing to a status resource; RFC 7240 `Prefer: respond-async` honored where ambiguous. Used by `POST /projects/{id}/workflow-runs`, and planned for report rendering. |
| Real-time | **Server-Sent Events (SSE)** for run progress. WebSockets and WebTransport considered and rejected for v1 — SSE is HTTP/2-multiplexable, simpler, fits our one-way push pattern. |
| CORS | **No origins by default.** The frontend is co-served by this process, so the browser is same-origin and needs no grant. Set explicitly for a split-origin deployment; v2 multi-tenant restricts per project. Not a CSRF control — see "CORS policy". |
| Auth | Per the deployment's auth mode (§ Authentication and authorization below): none in `disabled`; under enforcement a session cookie for the browser, or a personal access token (`Authorization: Bearer`) for scripts. |
| Content negotiation | `application/json` default; `application/problem+json` (errors), `text/event-stream` (SSE), `application/octet-stream` (artifact downloads), `application/pdf` / `text/html` / `image/png` / `image/svg+xml` (rendered reports). Clients negotiate via `Accept`. |
| Charset | **UTF-8 always.** All `Content-Type` responses include `; charset=utf-8` (e.g. `application/json; charset=utf-8`). |
| Input validation | **Pydantic v2 strict mode** for request bodies — no implicit type coercion (`"42"` as `int` is rejected; `42` is accepted). Query/path params use Pydantic's lenient defaults because they're always strings on the wire. |
| Documentation surfaces | FastAPI-native: **Swagger UI at `/docs`, ReDoc at `/redoc`, raw schema at `/openapi.json`** (and committed in repo for diff review). |
| Request body size limit | 10 MB default for `application/json`; 100 MB for multipart uploads. Configurable per endpoint where the canonical resource is naturally larger (e.g. fixture uploads). |
| URL length | 2 KB practical max; if filter combinations exceed, switch to `POST /search` pattern. |

## Route ↔ service ↔ repository layering

**Extract a service module (`*_service.py`) when a route does NON-TRIVIAL domain work; let routes call repositories directly for trivial reads.** A route needs a `*_service.py` when it does ANY of:

- **(a) multi-step geometry / external-IO orchestration** — e.g. `region_service` (ROI resolve → buffer → reverse-geocode → disk cache → temp-file staging);
- **(b) response assembly that joins multiple repositories or computes derived values** — e.g. `layers_service` (feature-count ∩ indicator-registry join → server-side choropleth quantiles → transport-layer promotion).

Otherwise the route reads repositories directly: a single `repo.method()` + Pydantic mapping is **not** a service (projects list/draft/delete, current-region read, indicators list all do this). Do **not** wrap a trivial read in a service module for symmetry — that's the over-abstraction this rule guards against. The split is the *amount of domain work*, not a per-resource convention.

## Versioning policy

- **`/api/v1/` is the only active prefix in v1.** Every endpoint lives under it.
- **Additive changes within v1 are allowed**: new endpoints; new optional request fields with defaults; new optional response fields; new endpoints. Clients ignore unknown response fields by contract.
- **What "additive" specifically excludes** (these require `/api/v2/`): - Removing or renaming any endpoint, request field, response field, error code, or enum value. - Adding a new **enum value** to a response field — this is breaking for clients that don't tolerate unknown values. The mitigation: new enum values land in `/api/v2/`, OR clients are spec-bound to treat unknown enum values as a documented "unknown / future" sentinel category. We commit to the latter via the OpenAPI `x-extensible-enum` annotation on every enum field; clients that use the generated SDK get this for free. - Tightening request validation (rejecting input that previously succeeded). - Changing the meaning of a status code or error code. - Changing default values of optional request fields.
- **Breaking changes require `/api/v2/`**: removed endpoints, changed request/response shapes, changed authentication contracts, changed error code semantics. v2 is announced with a deprecation window (minimum 90 days) on v1 endpoints affected.
- **Deprecation header**: deprecated endpoints emit `Deprecation: true` and `Sunset: <date>` per RFC 8594 / IETF deprecation drafts. Clients log warnings.
- **Compatibility never depends on field ordering or whitespace** in JSON. Clients must parse defensively.

## Resource conventions

Resource-style URLs, plural nouns, no verbs:

**Live in v1** (the routes actually registered by `create_app`):

```text
# Projects + config authoring
GET    /api/v1/projects                               # list
POST   /api/v1/projects/{project_id}                  # create / save intent
DELETE /api/v1/projects/{project_id}                  # 204
GET    /api/v1/projects/{project_id}/draft            # permissive partial draft
PUT    /api/v1/projects/{project_id}/draft            # If-Match: the draft the change was made on; 412 draft_changed if it moved
GET    /api/v1/projects/{project_id}/region
GET    /api/v1/projects/{project_id}/gtfs/candidates   # catalogue timetables for the study area
GET    /api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}  # one feed's facts
GET    /api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets  # its earlier copies (with the deployment's token)
GET    /api/v1/projects/{project_id}/gtfs/days         # the hours and the days the timetables are measured in
POST   /api/v1/projects/{project_id}/gtfs/downloads    # download and check a feed in the background (202 {id})
GET    /api/v1/projects/{project_id}/gtfs/downloads/{download_id}  # where it stands; the full check once ready
GET    /api/v1/projects/{project_id}/snapshots        # (+ /{snapshot_id})
GET    /api/v1/projects/{project_id}/runs
GET    /api/v1/projects/{project_id}/sources          # the sources behind the results (Data page)
GET    /api/v1/projects/{project_id}/rasters/{key}.json  # a value raster's TileJSON (ADR 0027)
GET    /api/v1/projects/{project_id}/rasters/{key}/{z}/{x}/{y}.png  # its value tiles
GET    /api/v1/projects/{project_id}/attribution      # the published figures' data credits (the map's attribution)
POST   /api/v1/projects/{project_id}/workflow-runs    # the one analysis command → 202
GET    /api/v1/projects/{project_id}/workflow-state   # per-phase progress poll
GET    /api/v1/config/schema                          # ProjectConfig JSON Schema (the web app's defaults and limits)
POST   /api/v1/config/validate
POST   /api/v1/config/annotate
# Templates — PUBLIC catalog (packaged code, never project rows). §6.4
GET    /api/v1/templates                              # catalog listing
GET    /api/v1/templates/{template_id}                # one template + inspectable settings
POST   /api/v1/templates/{template_id}/instantiate    # AUTHENTICATED → a private project
# Indicators (ingest/indicator split) + results
GET    /api/v1/projects/{project_id}/indicators       # per-project indicator listing
GET    /api/v1/projects/{project_id}/city-summary     # whole-city figures + 25-city reference
GET    /api/v1/projects/{project_id}/indicator-results/{result_set_id}/values
GET    /api/v1/projects/{project_id}/indicator-results/{result_set_id}/export
# Map layers + tiles (project-scoped)
GET    /api/v1/projects/{project_id}/layers
GET    /api/v1/projects/{project_id}/layers/{type_slug}/geojson
GET    /api/v1/projects/{project_id}/layers/{type_slug}/export
GET    /api/v1/projects/{project_id}/tiles/{type_slug}/{z}/{x}/{y}.mvt
# Runs / orchestration
GET    /api/v1/runs/{run_id}                          # (+ /tasks, /tasks/{task_id})
GET    /api/v1/runs/{run_id}/events                   # SSE
POST   /api/v1/runs/{run_id}/cancel
# Region + uploads + app catalog
POST   /api/v1/regions/place/resolve
POST   /api/v1/regions/place/search
POST   /api/v1/regions/preview
POST   /api/v1/custom-areas/preview                   # a custom-area file read and clipped to a draft region, for display
POST   /api/v1/uploads                                # (+ GET /uploads/profiles)
GET    /api/v1/catalog/enums
GET    /api/v1/catalog/presets
GET    /api/v1/catalog/metrics                        # indicator catalog as metric families across grains
GET    /api/v1/catalog/languages                      # the app languages a user can choose
```

**Planned (not yet routed)** — kept as the target-design inventory:

```text
/api/v1/indicators, /api/v1/indicators/{slug}, .../dependencies   # indicator catalog browse
/api/v1/reports/{slug}, /api/v1/projects/{id}/reports/{slug}      # reports (M12)
/api/v1/file-assets/{asset_id}                                    # artifact download
# Scenario surface PARKED (slice 2c) — data model + serving views remain:
#   /api/v1/projects/{id}/indicators/compare, /api/v1/scenarios/{id}, /api/v1/projects/{id}/scenarios
```

Verbs as actions on resources (not RPC), `POST` always:

```text
POST /api/v1/projects/{project_id}/workflow-runs
POST /api/v1/workflow-runs/{workflow_run_id}/cancel
```

**Sub-resources** for things genuinely nested (`/runs/{id}/tasks`). **Top-level resources** for things globally addressable (`/runs/{id}`, `/scenarios/{id}` — there is exactly one run with a given id across all projects).

## Request / response shapes

- **Pydantic v2 models** generated from the same models that drive internal contracts. The OpenAPI schema is the authoritative surface.
- **Snake-case JSON keys** to match the backend Pydantic conventions. The TypeScript SDK is allowed to map to camelCase at the SDK layer if the frontend prefers (configured via `openapi-typescript` options).
- **ISO 8601 UTC timestamps** for all date-times (`2026-05-02T14:30:00Z`). No tz offsets, no naive datetimes. There is no project timezone; the browser renders in the viewer's.
- **UUIDs as strings**, not `urn:uuid:…`.
- **No HATEOAS hypermedia** — clients construct URLs from typed IDs.
- **Resource envelopes** are bare. We do not wrap responses in `{"data": …, "meta": …}`. Pagination metadata rides in dedicated fields on list responses.
- **Empty list returns `[]`, not `null`.** Empty optional object fields return `null`, not absent (the OpenAPI schema is explicit).

## Error contract (RFC 9457 Problem Details)

All error responses use **`application/problem+json`** with the RFC 9457 shape:

```json
{
  "type": "https://docs.ghsci.org/errors/duplicate_run",
  "title": "Duplicate run for the same fingerprint",
  "status": 409,
  "detail": "A run with input_fingerprint=abc123 is already in status=running for indicator population_per_sqkm.",
  "instance": "/api/v1/runs/8f3...",
  "code": "duplicate_run",
  "context": {
    "indicator_slug": "population_per_sqkm",
    "input_fingerprint": "abc123",
    "existing_run_id": "8f3..."
  },
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "request_id": "01HXY3M0K7E9V0F2CDS8N0XK3R",
  "documentation_url": "https://docs.ghsci.org/errors/duplicate_run"
}
```

| Field | Required | Notes |
|---|---|---|
| `type` | yes | URI identifying the problem class. Stable; documented. |
| `title` | yes | Short human-readable summary. |
| `status` | yes | HTTP status code. |
| `detail` | yes | Human-readable detail of *this* occurrence. |
| `instance` | optional | URI of the resource where the problem occurred. |
| `code` | yes (extension) | Stable machine-readable code. Maps 1:1 to typed Python error classes. |
| `context` | optional (extension) | Extra structured info (typed per error code). A static `detail` may name these values as `{placeholders}`, so a translated detail places the same values. |
| `trace_id` | yes (extension) | W3C trace ID — the same value carried in the `traceparent` response header. Enables one-query log lookups. |
| `request_id` | yes (extension) | Per-request UUID — same as the `X-Request-ID` response header. Human-friendly. |
| `documentation_url` | optional (extension) | Stable URL to the documentation for this error code (mirrors `type`; convenience for clients that don't dereference URIs). |

Mapping from typed Python errors to HTTP problem responses:

| Python error class | `code` | HTTP status |
|---|---|---|
| `DuplicateRunError` | `duplicate_run` | 409 |
| `DuplicateIngestionError` | `duplicate_ingestion` | 409 |
| `CycleDetectedError` | `dependency_cycle` | 422 |
| `ScenarioImmutabilityError` | `scenario_immutable` | 409 |
| `ExpectationSuiteFailed` | `expectation_failure` | 422 |
| `IndicatorDefinitionError` | `indicator_definition_invalid` | 500 (only at startup) |
| `LoaderDefinitionError` | `loader_definition_invalid` | 500 (only at startup) |
| `CatalogSyncError` | `catalog_sync_failed` | 500 |
| Pydantic `ValidationError` | `request_validation_failed` | 400 |
| Repository preconditions failed | `precondition_failed` | 409 |
| Resource not found | `not_found` | 404 |
| `DbAdmissionError` (the DB gate is full) | `db_unavailable` | 503, `Retry-After: 1` |
| Starlette / FastAPI `HTTPException` | `not_found`, `method_not_allowed`, `unprocessable_content`, else `http_<status>` | its own, headers kept (`Allow` on a 405) |

Every code, with its status and what a client does about it, is in the error
catalogue, [`docs/errors.md`](../errors.md); `type` names its row
(`https://docs.ghsci.org/errors/<code>`, anchor `#<code>`). `docs.ghsci.org` does
not serve it yet, so the `type` URIs resolve nowhere until a host publishes
`docs/` there. `tests/unit/api/test_error_catalogue.py` fails on a code the app can
answer that the catalogue does not list, or lists with another status.

There is no second error shape. The DB gate's refusal under load, an
`HTTPException` a route raises, and Starlette's own 404 and 405 used to answer
FastAPI's `{"detail": ...}` JSON; all three are problem documents now, with their
statuses unchanged (`tests/unit/api/test_problem_error_paths.py`). One answer is
deliberately not a problem: `GET /api/v1/ready`'s 503 is a readiness report
(`status: not_ready`), which a load balancer reads, and the contract says so.

### How the contract documents errors

FastAPI documents a handler's success and, for any operation with parameters, a
422 `HTTPValidationError` this API never sends. `ghsci.api.openapi` rewrites the
generated schema so it says what the app answers:

- **`default`** on every operation is the shared `Problem` schema (RFC 9457, with
  `code`, `request_id`, `trace_id` and `context`).
- **400** on every operation that validates parameters or a body; the 422
  `HTTPValidationError` is removed, with its component schemas.
- **What the gates answer**, per operation. Each route gate declares its
  statuses (`@answers(...)` in `auth_dependencies.py` and `dependencies.py`), and
  every dependency an operation solves is read, the router-level ones included:
  401 from the session gates, 403 from the administrator gates, 404 from the
  ownership gates, 409 from the project-database guard, 503 from bootstrap mode,
  the DB gate and the maintenance lease (mutations only). Every mutation also
  documents the origin guard's 403.
- **What only the handler knows**, declared on the route with
  `problem_responses(...)`: 429 on the rate-limited sign-in, invite, access-request
  and timetable routes, the template routes' 404, a tile's 410.
- **One shared response per status** under `components/responses`
  (`Unauthorized`, `NotFound`, `ServiceUnavailable`, …), each with a description,
  an example body and, for 429 and 503, the `Retry-After` header.
  `tests/unit/api/test_openapi_error_model.py` checks every route of the
  route-policy registry (`tests/_support/route_policy.py`) documents what its
  policy class answers. `tests/_support/documented_statuses.py` fails any API or
  end-to-end test that sees a status the contract does not list for the route.

Non-JSON answers name their media type: `application/vnd.mapbox-vector-tile`,
`application/vnd.pmtiles`, `image/png` and `application/pdf` as binary;
`image/svg+xml`, `text/csv`, `application/geo+json` and `application/yaml` as
text. Operation IDs are the handlers' names (`login`, `get_layer_tile`), so the
generated client's `operations` read the same.

#### `ingestion_quarantine` `error_code` vocabulary

Quarantine rows carry an `error_code` field. (The `GET /api/v1/runs/{run_id}/quarantine` endpoint that would surface them is **planned, not yet routed**; today the codes reach clients through run diagnostics.) The closed v1 vocabulary (per [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), "Validation gate"):

| `error_code` | HTTP status when surfaced as an apply-failure problem | Notes |
|---|---|---|
| `geometry_invalid` | 422 | Standardize step's `make_valid` could not repair. |
| `geometry_empty` | 422 | Repaired-empty geometry. |
| `geometry_off_region` | 422 | Outside project region buffer. |
| `crs_mismatch` | 422 | Source CRS not declared / reprojection failed. |
| `null_required_field` | 422 | A column listed in `not_null_columns` is null. |
| `value_out_of_range` | 422 | Outside declared `value_ranges`. |
| `unique_violation` | 422 | Composite-unique tuple violated. |
| `referential_integrity_violation` | 422 | Cross-table FK violation (e.g. GTFS `stop_times.stop_id` ∉ `stops`). |
| `schema_mismatch` | 422 | Required column missing or wrong dtype. |
| `parse_error` | 422 | Input bytes could not be parsed. |
| `loader_specific` | 422 | Catch-all; details in `details_json.message`. |

Per-record quarantine rows do not produce HTTP responses by themselves; they're queryable. The HTTP-status mapping above applies when a *suite-level* failure surfaces an `ExpectationSuiteFailed` problem with `error_code` populated as the dominant failure reason. As shipped, that means one of the loader's `expected_min_*` count floors was violated — the percentage-of-records threshold sketched in `05_DATA_PIPELINE.md` is not implemented, and per-record quarantine has no producers yet.

The `code` vocabulary is closed; new codes are documented additions.

## Pagination

Every paged list pages one way (`ghsci.api.pagination`):

- **Request**: `limit` and `page_token`; the first page is the request without a token.

  ```text
  GET /api/v1/projects/{project_id}/incidents?limit=50&page_token=<opaque>
  ```

- **Response**: the page, and the next page's token, `null` on the last page:

  ```json
  {
    "items": [...],
    "next_page_token": "...",   // null if no more
    "total_estimate": 1234        // optional; backends that can't compute cheaply omit
  }
  ```

- **`Link`** (RFC 8288) names the next page whenever `next_page_token` does: this request again, path-absolute, with its `page_token` replaced, so `limit` and the filters carry over. It is absent on the last page, and there is no `rel="first"`: the first page is the request without a token.

  ```text
  Link: </api/v1/projects/…/incidents?limit=50&page_token=v1.eyJ…>; rel="next"
  ```

- **`limit` has a ceiling on every paged list.** A list of records takes 1 to 200 and defaults to 50 (`MAX_PAGE_SIZE`, `DEFAULT_PAGE_SIZE`). A `limit` above the ceiling is a 400 `request_validation_failed`, never quietly clamped.
- Cursors encode the keyset position (e.g. `created_at + id`); the encoding is opaque to clients.
- **Cursor encoding includes a version byte** (e.g. `v1.<base64-payload>`); if we rotate the encoding scheme, cursors from old versions return `400` with `code=cursor_version_unsupported` and a fresh first-page request is the recovery. Without a version byte, rotation breaks every active cursor silently — so we pay the byte up front.
- **Malformed cursors** return `400` with `code=invalid_cursor`; clients re-issue without a `page_token`.

Clients may consume either the body fields or the headers; both are authoritative.

| Paged list | Order | `limit` default / maximum |
|---|---|---|
| `GET /api/v1/projects/{id}/snapshots` | newest first | 50 / 200 |
| `GET /api/v1/projects/{id}/incidents` | newest first, keyset `(occurred_at, created_at, id)` | 50 / 200 |
| `GET /api/v1/runs/{run_id}/incidents` | the same keyset | 50 / 200 |
| `GET /api/v1/admin/invites` | newest first, keyset `(created_at, id)` | 50 / 200 |
| `GET /api/v1/admin/access-requests` | oldest first, keyset `(created_at, id)` | 50 / 200 |
| `GET /api/v1/projects/{id}/indicator-results/{result_set_id}/values` (`format=json`) | feature id | 50 000 / 50 000 |

The values page is the layer feed's feature cap rather than 200: its entries are numbers (`values` maps `feature_id` to the value), and a result set that fitted the unpaged answer this route gave before still arrives whole. The page is cut after the reporting-scope filter, so each page reads the whole set; what the cap bounds is the answer. `format=summary` is one bounded answer and refuses `limit` and `page_token` with a 422, as it refuses `minimum` outside it.

Not paged, deliberately: `GET /api/v1/admin/users`, whose console searches, sorts and exports the whole set in the browser (the route's docstring says why), and `GET /api/v1/projects`, one user's projects. The catalogues are bounded.

**The contract says so structurally.** Every operation that takes `page_token` documents the `Link` header and an OpenAPI `next` link that feeds `next_page_token` into `page_token`, carrying the path and the query (`ghsci.api.openapi.document_paging`). `tests/unit/api/test_paging_contract.py` fails on a paged operation without them and on any `limit` without a `maximum`. `tests/unit/api/test_paging_conformance.py` runs Schemathesis's state machine over each paged list, with a session and more rows than a page holds: it follows the `next` links and checks every answer against the contract, that `Link` and `next_page_token` name the same page, that no page holds more than its `limit`, and that a page reached through `next` repeats nothing from the page before.

**What changed on the wire, and what still works.**

- The administration lists took `cursor` and answered `next_cursor`. They take `page_token` and answer `next_page_token`. For one release `cursor` is still read (`page_token` wins when both are sent) and `next_cursor` still sent, carrying the same token; the contract marks both `deprecated`, and the next release removes them.
- `GET /api/v1/runs/{run_id}/incidents` answered every incident in one envelope whose `next_page_token` was always `null`. It pages now, 50 to a page by default.
- `/values` (`format=json`) answered every value at once. It pages now, at the 50 000 the layer feed draws; below that a request sees no difference.
- None of the paged lists sent `Link`.

## Filtering and sorting

Query parameters, repeated for multi-valued filters:

```text
GET /api/v1/runs?status=running&status=succeeded&order=created_at:desc,id:asc&since=…
```

- **Filter operators in v1**: flat-equals (`status=running`, repeated for OR), range (`since=`, `until=`, `min_<field>=`, `max_<field>=`). More expressive operator syntax (`filter[status][in]=…`) is v2.
- **`order`** is `<field>:asc|desc`, **comma-separated for compound** ordering. The first field is primary; subsequent fields break ties. All fields must be in the endpoint's orderable set.
- **Filterable / orderable fields** are a closed set per endpoint; unknown fields return `400` with `code=unknown_filter_field`.
- **`bbox`** where a route lists geometry, which today is `GET /api/v1/projects/{id}/layers/{type_slug}/geojson` (`ghsci.api.bbox`). OGC API — Features syntax: `bbox=minx,miny,maxx,maxy` in CRS84, longitude then latitude, keeping the features that intersect the box. A 400 refuses anything else: three or six numbers (no layer has heights), coordinates out of range, `miny > maxy`, and a box across the antimeridian (`minx > maxx`), which no study area needs and the storage envelope cannot wrap. The layer feed is for drawing, not a paged list: past its `limit` (default and maximum 50 000; it took any value before, and above the cap is a 400 now) it says `truncated: true`, and a smaller box or the `/export` download is the way to the rest.

## HTTP caching and conditional requests

Every cacheable `GET` endpoint emits **`ETag`** (an opaque hash of the response body) and, where meaningful, **`Last-Modified`** (RFC 1123 timestamp of the underlying resource's last change).

Clients revalidate cheaply via conditional requests:

```text
GET /api/v1/indicators/population_per_sqkm
If-None-Match: "abc123…"

→ 304 Not Modified         # if etag matches
  ETag: "abc123…"
  Cache-Control: …
```

`If-None-Match` is read as RFC 9110 §13.1.2 defines it (`ghsci.api.etag.etag_matches`): `*`, or a comma-separated list of entity tags, compared **weakly**, so `W/"x"` and `"x"` match each other. A value that is not a list of entity tags matches nothing, and the full answer follows. It used to be compared with the ETag as one exact string, so a browser revalidating with a tag a proxy had weakened, or a cache sending several, got the whole body again. Every route that sends an ETag reads it this way: the JSON reads, the template catalog and its previews, the PMTiles archives and the report PDFs (the last three used to ignore it). A 304 repeats the validators of the 200 it stands for (`ETag`, `Cache-Control`, `Vary`, …).

**HEAD** is answered wherever GET is (`ghsci.api.middleware.head`): the request runs as the GET, and the answer comes back with the GET's status and header fields and no content, `Content-Length` included. FastAPI's routes take only the methods they declare, so a HEAD used to find nothing but the `/api` catch-all and answer 404. Any `Allow` that lists GET lists HEAD beside it. The contract lists no HEAD operations; this paragraph is the promise, and `tests/unit/api/test_http_semantics.py` holds every GET route of the documentation app to it.

Cache-Control directives per endpoint class:

| Endpoint class | `Cache-Control` |
|---|---|
| Catalog reads (`/indicators`, `/indicators/{slug}`, `/feature-types`, `/data-sources`, `/loaders`, `/reports`) | `public, max-age=300, must-revalidate` (5 min) |
| Run / task state during a run (`/runs/{run_id}`, `/runs/{id}/tasks`) | `private, no-cache` (always revalidate; running state is volatile) |
| Run / task state after terminal status | `private, max-age=86400, immutable` (24 h, immutable once succeeded/failed/cancelled) |
| Indicator results (`/values`), and project reads any apply can change (layers manifest, sources, attribution, current region, workspace) | `private, max-age=0, must-revalidate` (the ETag still lets a 304 skip the body; `/values` is filtered through the current reporting scope, which is not yet part of its URL) |
| File-asset downloads | `private, max-age=2592000, immutable` (30 d, content-addressed so immutable) |
| Map tiles and archives addressed by the current generation (`?v=`) | `private, max-age=31536000, immutable` (the URL names the bytes) |
| SSE streams (`/events`) | `no-store` (real-time; no caching meaningful) |
| Health / ready | `no-cache` |

`Vary` headers reflect content negotiation: `Vary: Accept, Accept-Encoding, Accept-Language` on negotiable endpoints.

**Language.** The responses that carry reader copy (`/catalog/metrics`, the country names in `/catalog/enums`, a project's layers manifest) answer in the request's language: an explicit `?lang`, then the signed-in user's saved language, then `Accept-Language`, then English, always among the languages the deployment offers (`ghsci.api.vocabulary`). They send `Content-Language` and `Vary: Accept-Language`, and their ETag differs per language. English stays in the Python code that owns it; another language translates it by key in `src/ghsci/i18n/app/<tag>.json`, and a key missing there reads in English. Country names come from CLDR.

Repository-port reads should expose an `etag` / `last_modified` property so the API layer can populate the headers without re-hashing on every request. For long-format result sets, the etag is the `result_set_id` + completion timestamp.

## Idempotency for client writes

Per IETF `draft-ietf-httpapi-idempotency-key-header-08` (the Stripe pattern, now in IETF standards-track):

Clients retrying a non-idempotent write (`POST /workflow-runs`, `POST /cancel`, `POST /scenarios`) **must** include an `Idempotency-Key` header (UUIDv4 or v7). The server stores the header value keyed to the resulting resource for **24 hours** and returns the same response on retry, even if the original request is still in flight.

**Conflict semantics** (the draft's §2.7, "Error Handling"):

- Same key + same request body → the operation that key started, not a second one (idempotent retry, the happy path). A retry that arrives while the first request is still running receives that same operation, so no surface answers the draft's `409` for a request in flight.
- Same key + different request body → **`422 Unprocessable Content`** with `code=idempotency_key_conflict`: the request is well-formed, and no retry of it can succeed. It was a `409` until this release, which the draft keeps for the in-flight case; a client that branched on the status rather than the `code` reads 422 now. Clients must not reuse keys across logically distinct requests.
- A missing or malformed key where one is required → `400` with `code=invalid_idempotency_key`.

The cache-expiry and response-header rules below are the target design: no surface sends `Idempotent-Replayed` or `Idempotency-Status` yet.

**Generation rules:**

- Clients SHOULD use UUIDv7 (sortable; encodes generation timestamp).
- Server-side cache key is the SHA-256 of `(method + path + idempotency_key)` so the same key for `POST /workflow-runs` and `POST /cancel` doesn't collide.

**Cache expiry semantics:**

- After the **24-hour TTL** elapses, the server treats a re-presented key as a brand-new request — the original response is no longer available, and the request executes from scratch. Clients must handle the case where a long-delayed retry produces a fresh result (rare in practice; idempotency-key reuse beyond 24 hours is itself a client bug).
- Cache eviction under memory pressure is FIFO; the server emits a `Idempotency-Status: cache-evicted` response header on the fresh-execution path so clients can log unexpected reuse.

**Response headers:**

- **`Idempotent-Replayed: true`** is set on every cache-hit response (the body is byte-identical to the original; only the per-request headers like `X-Request-ID` and `traceparent` reflect the *new* request). Clients can use this to surface "this is a retry replay" telemetry.

This complements the *server-side* duplicate-run guard (`indicator_result_set` partial uniqueness on `(slug, fingerprint, scenario_id)`), which protects against same-snapshot replays. The two layers serve different audiences: idempotency-key protects against transport retries; the duplicate-run guard protects against logical replays.

## Tracing and request correlation

Every request and response carries trace-correlation headers per **W3C Trace Context** (https://www.w3.org/TR/trace-context/):

- **`traceparent`** — request header from clients; if absent, server generates one. Format: `00-<trace-id>-<span-id>-<flags>` (32-char trace ID + 16-char span ID).
- **`tracestate`** — request header for vendor-specific extensions; passed through unchanged.
- **`X-Request-ID`** — human-friendly request UUID for log correlation; server-generated if not provided. Echoed in every response (including errors) and in every OpenLineage event the request triggers.

Error responses (`application/problem+json`) include `trace_id` and `request_id` extension fields so log lookups from a problem report are one query.

Server-side request logs include both IDs as structured fields. The log format aligns with the structured logging conventions in `10_INDICATOR_EXECUTION.md`.

## Rate-limit headers

The routes that charge a quota send `RateLimit-Policy` and `RateLimit` on every answer, the 429 included, per IETF `draft-ietf-httpapi-ratelimit-headers-11` (May 2026; the field syntax has held since -08). A route names the quotas a request is subject to where it charges them, and `ghsci.api.middleware.ratelimit` writes each one's state as the response starts, so the fields count the request itself, a failed sign-in included:

```text
RateLimit-Policy: "access-requests";q=5;w=3600
RateLimit: "access-requests";r=4;t=3598
```

`q` requests per `w` seconds; `r` of them left for the next `t` seconds, rounded up so a reset is never reported early.

| Policy | Routes | Counted per | Quota (default) |
|---|---|---|---|
| `sign-in` | `POST /api/v1/auth/login`, `POST /api/v1/auth/totp/verify` | client address | failed attempts: `login_rate_limit_source_attempts` per `login_rate_limit_window_s` (50 per 15 min), then backoff |
| `public-auth` | invite probe and accept, sign-up confirm, password reset request and confirm, both OAuth legs | client address | `public_auth_max_per_ip_per_hour` (120 an hour) |
| `access-requests` | `POST /api/v1/auth/access-requests` | client address | `access_request_max_per_ip_per_hour` (5 an hour); the deployment-wide `access-requests-all` ceiling (`access_request_max_per_hour`) is shared with `signup` |
| `signup` | `POST /api/v1/auth/signup` (charged once per request whatever the address; a weak-password `400` is not charged) | client address | `signup_max_per_ip_per_hour` (20 an hour), plus the shared access-request ceiling, reported as `signup-all`; a sign-up's confirmation mails are also capped, silently, at `signup_max_per_address_per_hour` (3) per (address, client address) and `signup_max_per_address_all_sources_per_hour` (20) per address: past either the same 202 and no mail |
| `invite-mint` | create an invite, issue a new link, invite from an access request | invited address | `invite_mint_max_per_address_per_hour` (5 an hour) |
| `gtfs-checks` | a feed's check, its earlier copies, the timetable days | user | 600 per 10 min |
| `gtfs-downloads`, `gtfs-links` | `POST …/gtfs/downloads` (`gtfs-links` for a pasted link) | user | 30 an hour, of which 10 links |

Only the caller's own share is reported. The deployment-wide quota behind each policy, `<policy>-all`, appears only once it is spent (`r=0`): until then its count is other people's traffic, which a caller cannot act on and should not see. For the same reason `sign-in` reports the client address's quota and not the account's, whose count includes other people's attempts on that account. A 429 carries `Retry-After` as well, never earlier than the `t` of the quota that refused it, and clients honour it first. The 429 of `POST /api/v1/auth/password` comes from the password-hashing concurrency gate, not from a quota, and carries only `Retry-After`.

The quotas are in-process (`ghsci.auth.ratelimit`): per worker, reset by a restart. The shipped nginx config adds no `limit_req` layer. A quota keyed on the client address keys an IPv6 client on its /64 (`ghsci.api.auth_dependencies.client_source`), because one host is routinely given a whole /64 and could otherwise rotate addresses for fresh quotas; an IPv4-mapped address counts as its IPv4 address. The contract documents both fields on each of these routes' success and on the shared 429 (`ghsci.api.openapi.rate_limited`). They replace the `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset` this section used to reserve with sentinel values, which the API never sent.

## Async long-running operations

Operations that may exceed ~1 second of server work return **`202 Accepted` + `Location`** pointing to a status resource the client polls or subscribes to. Used by:

| Operation | Status resource |
|---|---|
| `POST /api/v1/projects/{id}/workflow-runs` | the workflow run; client polls `/api/v1/projects/{id}/workflow-state` |
| `POST /api/v1/projects/{id}/reports/{slug}` *(planned — M12, not routed)* | `Location: /api/v1/reports/runs/{report_run_id}` ; check `status` field |
| `POST /api/v1/workflow-runs/{id}/cancel` | client polls `status` |

Clients may opt into synchronous behavior (when realistic) via **RFC 7240 `Prefer: respond-async`** semantics:

- `Prefer: respond-async` → server always returns `202` + `Location`.
- `Prefer: wait=N` → server may hold the connection up to N seconds before returning `202` + `Location` if work isn't done; if work finishes within N seconds, returns `200` + final response.
- No header → server chooses (defaults to `202` for known long-running ops; `200` for short ones).

Servers reply with `Preference-Applied: <preference>` indicating which preference (if any) was honoured.

The status resource carries enough state for the client to compute progress without polling cancellation: `status`, `started_at`, `completed_at`, and (for runs) `task_counts` aggregates. SSE is the preferred low-latency channel; polling at `≤ 5 s` intervals is the fallback.

## HTTP status code semantics

A consistent mapping per outcome class:

| Code | Used for |
|---|---|
| `200 OK` | Successful read, or successful write returning the resource. |
| `201 Created` | Successful creation; `Location` header points to the new resource. |
| `202 Accepted` | Async operation accepted; `Location` points to status resource. |
| `204 No Content` | Successful operation with no body (e.g. cancellation acknowledgment). |
| `304 Not Modified` | Conditional request matched the cached etag/Last-Modified. |
| `400 Bad Request` | Malformed request (invalid JSON, unknown query param, etc.). Body: `application/problem+json` with `code=request_validation_failed`. |
| `401 Unauthorized` | No valid session or access token (`invalid_credentials`; a token's carries `WWW-Authenticate: Bearer error="invalid_token"`). Only when authentication is enabled. |
| `403 Forbidden` | Authenticated but not allowed: `not_permitted`, `recent_mfa_required`, and for an access token `token_not_accepted` or `insufficient_scope`; or a mutation from another origin (`cross_origin_rejected`). A project the caller may not see is a 404, never a 403. |
| `404 Not Found` | Resource does not exist. |
| `405 Method Not Allowed` | Method not supported on this URL; `Allow` header lists alternatives. |
| `406 Not Acceptable` | Cannot produce a content type the client's `Accept` allows. |
| `412 Precondition Failed` | `If-Match` names a version that is no longer stored (`draft_changed`): read again, then repeat the change. |
| `409 Conflict` | Duplicate (duplicate-run-guard hit; concurrent-modification mismatch). |
| `410 Gone` | Resource intentionally removed (e.g. deprecated/removed indicator). |
| `415 Unsupported Media Type` | Request body content type not supported. |
| `422 Unprocessable Entity` | Request shape valid but semantically invalid (cycle, missing dependency, expectation suite failed, an `Idempotency-Key` reused for a different request). |
| `429 Too Many Requests` | Rate limited (`rate_limited`), on sign-in, invite, access-request and timetable routes; `Retry-After` header. |
| `500 Internal Server Error` | Unexpected server bug. Body: problem+json with `code=internal_error`; trace_id always present. |
| `502 / 503 / 504` | Upstream failures (e.g. external source unreachable, repository connection failed). |

`HEAD` is supported on every `GET` endpoint: the GET's status and header fields, without the content (see "HTTP caching and conditional requests").

## CORS policy

In v1 the API is co-served with the static SvelteKit frontend by the same
process, so the browser is **same-origin** and needs no CORS grant at all.
`CorsSettings.allow_origins` therefore defaults to **empty**, and a request from
a foreign origin gets no `Access-Control-Allow-Origin` back:

```text
(no CORS headers — the browser never needed them)
```

Set it explicitly for a genuinely split-origin deployment, and the configured
surface is:

```text
Access-Control-Allow-Origin: <the configured origin>
Access-Control-Allow-Methods: GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS
Access-Control-Allow-Headers: Content-Type, Idempotency-Key, traceparent, tracestate, X-Request-ID, If-None-Match, If-Modified-Since
Access-Control-Expose-Headers: ETag, Last-Modified, Location, Link, RateLimit, RateLimit-Policy, Deprecation, Sunset, Retry-After, Preference-Applied, X-Request-ID, Idempotent-Replayed
Access-Control-Max-Age: 86400
```

`PATCH` joined the methods in this release: preferences, users and access requests are edited with it, and a split-origin console was refused all three at the preflight.

The default was `*` until the frontend moved into this process. That shipped in
every deployment which never set the variable, and let any web origin's
JavaScript read responses from the mutating API. **Changing it is a compatibility
break for any browser-based external API client** — a non-browser client (curl,
a script, a server) is unaffected, since CORS is enforced by browsers and not by
the server.

> **CORS is not CSRF protection.** It governs what *another* origin's JavaScript
> may read from a response, not whether the request was made or acted upon. A
> same-origin-only CORS policy says nothing about whether a cross-site form post
> would be accepted. Before claiming a CSRF posture, confirm separately that
> mutating endpoints reject browser "simple" content types or carry an explicit
> origin check. v1 ships no authentication at all, so there is no session for
> CSRF to ride on in `disabled` mode — but that is a property of the auth mode, not of this
> setting, and it changes the moment enforcement is switched on. Once it is
> (`21_MULTI_USER.md`), the session cookie is `SameSite=Lax` and every mutating
> route additionally carries an `Origin` / `Sec-Fetch-Site` check — CORS is
> still not doing that work.

`OPTIONS` preflight is handled by FastAPI's `CORSMiddleware`. v2 multi-tenant deployments restrict `Allow-Origin` per project; the header set above is the configured surface.

## Security headers

Every response carries a baseline set of security headers, applied via FastAPI middleware. The headers are uniform across `application/json`, `application/problem+json`, `text/event-stream`, and the `/docs` / `/redoc` HTML surfaces.

```text
Strict-Transport-Security: max-age=31536000; includeSubDomains
X-Content-Type-Options: nosniff
X-Frame-Options: DENY
Referrer-Policy: strict-origin-when-cross-origin
Permissions-Policy: accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), payment=(), usb=()
Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'
```

Notes:

- **HSTS** is emitted only when the deployment terminates TLS (the reverse proxy controls this; the application emits the header unconditionally, the proxy strips it for non-TLS deployments).
- **CSP** is restrictive on JSON/problem+json responses (`default-src 'none'`). The `/docs` and `/redoc` HTML surfaces relax CSP minimally to allow the Swagger UI / ReDoc bundles to execute, with explicit `script-src` / `style-src` directives. Inline scripts are not permitted.
- **`X-Frame-Options: DENY`** prevents the API or its docs from being framed (clickjacking defense).
- **`Server` header is stripped** — we do not advertise that uvicorn / Starlette / FastAPI is in use. Defense in depth against version-specific CVE scanning. Configured via uvicorn's `--no-server-header` flag.
- **No cookies are set** in `disabled` mode (no auth). Under enforcement the session cookie is `SameSite=Lax` behind the origin check (§ CORS policy); a personal access token rides the `Authorization` header, which a page on another site cannot set, and a request carrying both is refused.

## Production hardening

Operational rules for any production deployment of the API. Each applies in v1; none are deferred.

### Error response sanitization

`5xx` errors **must not leak internal details to the client.** The production middleware:

- Catches uncaught Python exceptions and converts them to a problem+json response with `status: 500`, `code: "internal_error"`, `title: "Internal server error"`, and `detail: "An unexpected error occurred. Reference: <request_id>."` — the full traceback and any internal paths are written to the structured server log only, keyed by `request_id` and `trace_id`.
- For `4xx` errors, `detail` may include user-facing context (e.g. "field 'unit' is required") but never internal column names, database error text, or filesystem paths.
- The `context` extension field carries structured data only; values must be safe to render in client UIs (no SQL fragments, no Python reprs).
- Validation errors retain field locations, error types, and messages, but omit
  raw input values and exception context. A malformed configuration may contain
  private dataset URLs or credentials and must not echo those values.
- Security headers also cover origin/network refusals, body-size rejections,
  and the outer unexpected-error handler. Error responses default to `no-store`.
- In-memory downloads use the same encoded filename convention as disk downloads;
  Unicode, quotes, and control characters cannot become response header syntax.

Authentication checks execute off the event loop. After they complete, the async
dependency binds the authenticated storage principal in the request task, so
ownership checks, synchronous endpoints, and later database-gate calls inherit
the same identity. Each request starts with no inherited principal, and concurrent
requests cannot share a binding. Named session/MFA/admin gates retain their
separate authorization policies even where they share identity-resolution code.

Routes translate domain failures through typed problems and the central handlers.
Do not interpolate raw internal exception messages into a client-facing detail.

### Path traversal protection on file-asset endpoints

`GET /api/v1/file-assets/{asset_id}` — **planned, not yet routed** — resolves `asset_id` to a row in `catalog.file_asset`, then **streams the file by its registered path**. The path is **never constructed from client input**; the client supplies an opaque UUID, the server looks up the row, and the stored path (which is itself constructed by the loader under `projects/<project>/data/...` per `05_DATA_PIPELINE.md`) is the only path the streaming code touches.

Defense in depth:

- Resolved paths are checked against the project root (must be a descendant; reject otherwise with `code=path_traversal_detected`).
- Symlinks within project trees are not followed.
- `Content-Disposition: attachment; filename="<safe-name>"` uses a filename derived from `data_source.name` + extension, not the raw filesystem name.

### Mandatory pagination on long-format collections

Endpoints that return rows from long-format canonical tables (`indicator_result`, `observation`, `feature`, `feature_relationship`) **MUST be paginated.** Unpaginated reads of these tables are forbidden — risk of OOM at city-scale (10⁶+ rows).

The lint rule: any FastAPI route function returning `list[IndicatorResultRow]`, `list[ObservationRow]`, etc. must declare `limit` and `page_token` query params; no other return shape over these tables is allowed.

Catalog-style endpoints (`/indicators`, `/feature-types`, `/loaders`) do not require pagination because their cardinality is bounded (~tens to ~hundreds of rows).

As shipped, `/indicator-results/{result_set_id}/values` pages (see "Pagination"). Two reads of these tables are not paged, and say so: the layer feed (`/layers/{type_slug}/geojson`) stops at its `limit` and answers `truncated: true`, and the `/export` downloads are the whole set by design, a file to take away rather than a list to read.

### SSE proxy compatibility

SSE responses include `X-Accel-Buffering: no` to disable nginx's default response buffering, which silently breaks SSE streams. Other proxies (Caddy, Traefik) generally honor `Cache-Control: no-store` on SSE responses; we set both as defense in depth.

```text
Content-Type: text/event-stream
Cache-Control: no-store
X-Accel-Buffering: no
Connection: keep-alive
```

If a deployer fronts the API with a non-standard proxy that buffers despite these headers, SSE will appear to hang. The remediation is proxy configuration, not application change.

### Per-endpoint-class request timeout policy

Server-side request handling timeouts (uvicorn / proxy):

| Endpoint class | Server timeout |
|---|---|
| Catalog reads (`/indicators`, `/loaders`, etc.) | 5 s |
| Run / task state reads | 10 s |
| File-asset downloads (streamed) | 5 minutes |
| `POST /workflow-runs`, `POST /reports/{slug}` (returns 202 quickly; long work runs async) | 30 s for the synchronous handler |
| `POST /scenarios` (validation can be heavy) | 30 s |
| SSE streams | Unlimited (heartbeat keeps connection alive) |

Clients SHOULD set their own request timeouts at or below these values to avoid wasting resources on hung connections.

### Audit logging

Every state-changing request (`POST`, `PUT`, `DELETE`, plus `GET` on `/file-assets/*` for download attribution) is logged as a structured record:

```json
{
  "ts": "2026-05-02T14:30:00Z",
  "request_id": "01HXY3M0K7E9V0F2CDS8N0XK3R",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "method": "POST",
  "path": "/api/v1/projects/<id>/workflow-runs",
  "status": 202,
  "actor": "<created_by attribution>",
  "remote_addr": "...",
  "user_agent": "...",
  "duration_ms": 47,
  "indicator_selection": [...],          // payload-level structured fields where relevant
  "scenario_id": null,
  "result_run_id": "<uuid>"              // populated on success
}
```

Conventions:

- Audit entries are emitted to a separate logger (`ghsci.audit`) configured for permanent retention; orchestration/business logs are separate and rotate.
- **Request bodies are never logged in raw form** — only structured fields specifically extracted into the audit record.
- **Auth tokens, idempotency keys, and other secrets are never logged** even when v2 ships authentication.
- Log records are JSON-Lines so they're trivially queryable by any log aggregator.

The audit log is the human-readable counterpart to OpenLineage events; OpenLineage covers data lineage, the audit log covers HTTP-level activity.

### Trace propagation through to OpenLineage

When a request triggers downstream work (a `POST /workflow-runs` that spawns a run that spawns tasks), the W3C `traceparent` from the original HTTP request **propagates as the parent trace ID** for every OpenLineage event the run emits. The orchestrator stores `traceparent` on the `runs.trace_context` column (added in `migrations/v1/0001`) and emits OpenLineage events with the same trace ID; observability tools see one trace from API request → run → tasks → per-step records.

For requests that do not arrive with a `traceparent`, the API generates one and stamps it on every emitted event.

### Server identification

The API does not advertise its software stack:

- `Server` header is stripped (uvicorn flag).
- The `/docs` and `/redoc` HTML pages do not surface FastAPI version strings.
- `X-Powered-By` and similar headers are absent.
- 4xx/5xx error responses do not include framework strings.

This is defense in depth — if a CVE drops for FastAPI/uvicorn, our unpatched window is invisible to scanners.

### Client retry guidance

The generated SDKs implement retries with these rules; documented here so any hand-written client (rare; lint rule against it) follows the same pattern.

**Retryable status codes:**

- `408 Request Timeout`
- `425 Too Early`
- `429 Too Many Requests` (honor `Retry-After`)
- `500 Internal Server Error`
- `502 Bad Gateway`
- `503 Service Unavailable` (honor `Retry-After` if present)
- `504 Gateway Timeout`
- Network errors (DNS failure, connection reset, TLS handshake failure, socket timeout)

**Not retryable:**

- All other `4xx` (the request itself is wrong; retrying without changes won't help).
- `200`/`201`/`204` — already succeeded.
- `409 Conflict` — handle the conflict (e.g. idempotency-key conflict is a logic bug; duplicate-run is the resource being available).

**Backoff schedule** (exponential with full jitter, per AWS guidance):

```text
attempt 1: immediate
attempt 2: random(0, 1s)
attempt 3: random(0, 2s)
attempt 4: random(0, 4s)
attempt 5: random(0, 8s)
attempt 6+: cap at random(0, 30s)
```

Maximum 5 retries by default; configurable in the SDK. Total budget ~45 s. After exhaustion, the SDK raises a typed exception so calling code can decide.

**`Retry-After` priority:** when the server provides `Retry-After` (e.g. on `429` or `503`), clients use that value verbatim and *ignore* the backoff schedule for that attempt. After the server-instructed wait, the schedule resumes for subsequent retries.

**Idempotency-Key on retries:** the SDK reuses the same `Idempotency-Key` across all retry attempts of one logical request. A different key would defeat the purpose.

**Concurrent SSE connection limits:** clients SHOULD NOT open more than one SSE stream per run. v1 deployments cap concurrent SSE connections at 100 per process; exceeding returns `503` with `code=sse_limit_exceeded`.

## Server-Sent Events (SSE) conventions

> **Superseded — no SSE endpoint exists.** Nothing in the API serves
> `text/event-stream`; `openapi.json` publishes no stream, and the
> `sse-starlette` dependency has been removed. Progress is polled from
> `GET /api/v1/projects/{project_id}/workflow-state` (see
> `12_ORCHESTRATION.md`, "Progress reporting", for why polling won). The
> conventions below are retained as the contract any future stream should
> follow, not as a description of the current API — including the two worked
> example endpoints, neither of which is routed.

- **Content type:** `text/event-stream`.
- **Heartbeat:** comment line `: heartbeat\n\n` every 15 seconds when no other event has been emitted, to keep proxies and load balancers from closing idle connections.
- **Late-subscriber snapshot:** when a client connects mid-run, the first event is a `*_status` snapshot of the current state; live events follow.
- **Stream end:** the server closes the stream when the run reaches a terminal state. Clients see a normal connection close, not an explicit "end" event.
- **Reconnect:** clients may include `Last-Event-ID` to resume from where they left off; servers replay events emitted after that ID if still cached (cache window: 60 seconds, configurable).
- **Event names** are snake_case (`run_status`, `task_status`, `task_completed`, `task_failed`, `expectation_summary`).
- **JSON payloads** in the `data:` field; one logical event per SSE message.

Worked example endpoints — **neither is routed; both are planned shapes only:**
- `GET /api/v1/runs/{run_id}/events` *(planned)* — see `12_ORCHESTRATION.md` for payload shapes per event.
- `GET /api/v1/projects/{project_id}/events` *(planned)* — project-level fanout (covers any apply against the project).

## OpenAPI generation pipeline

```mermaid
flowchart LR
    pyd["Pydantic v2 models<br/>(decorators, requests, responses)"] --> openapi["openapi.json<br/>(OpenAPI 3.1, JSON Schema 2020-12)"]
    openapi --> ts["openapi-typescript<br/>→ TypeScript SDK"]
    openapi --> py["openapi-python-client<br/>→ Python SDK (notebooks)"]
    openapi --> docs["/docs (Swagger UI)<br/>/redoc<br/>/openapi.json"]
    openapi --> ci["CI: diff-review committed openapi.json"]
```

- **OpenAPI 3.1** is the committed version. Pydantic v2's `.model_json_schema()` emits JSON Schema 2020-12 natively; FastAPI 0.103+ generates 3.1-compliant openapi.json.
- The `openapi.json` artifact is **committed to the repo** (at the root) and a CI check compares the live FastAPI-generated schema against the committed file (`tests/unit/api/test_openapi_contract_sync.py`). Drift fails the build. `make dump-openapi` writes it and `make generate-api` regenerates `svelte/src/lib/api/schema.d.ts` from it.
- The contract comes from the **hermetic documentation app** (`ghsci.api.docs_app`): the complete `enforced` surface, built without a database. Its storage opens on first use, so a test that serves the app gets the real DuckDB backend and printing the schema never touches one.
- **The running app is tested against the contract.** `tests/unit/api/test_contract_conformance.py` runs Schemathesis over every operation of the documentation app, without a session, with valid and invalid requests; every status the app answers must be listed for its operation (`default` does not count; 500 is the one exception), and the media type, headers and body must match what is listed. It is in Tier 2, so CI runs it on every push.
- The TypeScript SDK is regenerated on every frontend build (already in `svelte/package.json` via `npm run generate:api`).
- A Python notebook SDK is generated for analytical / scripting use cases (`openapi-python-client`); same generator chain.
- **Hand-written client code that bypasses the SDK is forbidden**; the generated SDKs are the only sanctioned API consumers. Frontend lint rule rejects raw `fetch('/api/...')` outside the SDK wrapper (per `18_FRONTEND_ARCHITECTURE.md`).
- **Documentation surfaces** are FastAPI-native: - `/docs` — Swagger UI (interactive try-it console). - `/redoc` — ReDoc (cleaner read-mode). - `/openapi.json` — raw schema for tooling.

## Authentication and authorization

Depends on the deployment's auth **mode** (`21_MULTI_USER.md`, `CONFIGURATION_REFERENCE.md` §4.11), not on the release:

- **`disabled`** (the default) — the API trusts its caller, single-tenant per `16_SECURITY_AND_DEPLOYMENT.md`. `/api/v1/auth/*` and `/api/v1/admin/*` are not mounted at all, so they 404 rather than 401.
- **`bootstrap`** — auth routes mounted; project APIs answer `503` for reads *and* writes. The cutover window only.
- **`enforced`** — every non-public route requires an active session, and project routes are owner-scoped.

Under enforcement:

- **Opaque server-side sessions in an `HttpOnly` cookie**, not a bearer token: an XSS that can read a token can replay it anywhere, and a cookie the page cannot read cannot be exfiltrated the same way. Stored SHA-256 hashed, so a database disclosure does not yield usable sessions. `Secure`, `SameSite=Lax`, `__Host-`-prefixed in production.
- **Authorization is structural, not per-handler.** `tests/_support/route_policy.py` maps every `(method, path template)` to a policy class, and a test fails the build on a route with no entry — a new endpoint cannot be born unauthenticated by omission.
- **A project you may not see returns `404`, never `403`.** A 403 confirms the resource exists, which is a membership oracle over project ids.
- **`created_by` is an authenticated user id** under enforcement, and remains free-text attribution in `disabled` mode. The `X-User` / `X-Created-By` headers are never security claims in any mode.
- **Administrative routes additionally require confirmed TOTP**, and sensitive mutations require a *recent* verification.
- **Scripts and notebooks use a personal access token** (`21_MULTI_USER.md` §4.10), created in Preferences after re-authenticating and sent as `Authorization: Bearer ghsci_pat_…`. It acts as its user, narrowed by its scopes — `projects:read` (every project read and the project list) and `workflows:run` (start and cancel a run) — on exactly the operations `src/ghsci/api/token_scopes.py` maps; anything else, including `/api/v1/auth/*` and administration, answers `403 token_not_accepted`, and a missing scope `403 insufficient_scope` with `context.required_scope`. A request with both a token and the session cookie is `400 ambiguous_credentials`. Tokens are rate-limited per token and per user (`429` + `Retry-After`); the session is not. `CORSMiddleware`'s allowed headers deliberately exclude `Authorization`: tokens are for clients CORS does not govern.

| Method | Path | |
|---|---|---|
| `GET` | `/api/v1/auth/tokens` | The caller's tokens (never the token itself) and what creating one asks for. |
| `POST` | `/api/v1/auth/tokens` | Create one: `{name, scopes, expires_in_days?, current_password?}` → `201` with the token, shown this once. |
| `DELETE` | `/api/v1/auth/tokens/{token_id}` | Revoke one; its next request is refused. |

The published OpenAPI schema is generated from the canonical `enforced` surface, so it documents the cookie security scheme and the `401` / `429` / `503` responses regardless of the mode the generating box happens to run. It also declares an `http` `bearer` scheme, `PersonalAccessToken`, on exactly the operations a token scope reaches, naming the scope in each security requirement.

## v1 endpoint catalog

Single-source-of-truth list. Detail (request bodies, response shapes, example payloads) lives in the per-feature doc cited; this is the inventory.

### Projects

| Method | Path | Owner doc |
|---|---|---|
| `GET` | `/api/v1/projects` | `04_CONFIGURATION_MANAGEMENT.md` (project list — id/codename/name/created_at; powers the web selector) |
| `PUT` | `/api/v1/projects/{id}/draft` | `04_CONFIGURATION_MANAGEMENT.md` (**create / save intent** — a project comes into existence by saving a draft; there is no `POST /projects/{id}`) |
| `DELETE` | `/api/v1/projects/{id}` | `04_CONFIGURATION_MANAGEMENT.md` (delete project; `204 No Content`) |
| `PUT` | `/api/v1/projects/{id}/draft` | `04_CONFIGURATION_MANAGEMENT.md` (**save draft** — permissive; a partial config object stored verbatim; only `name`/`codename` required) |
| `GET` | `/api/v1/projects/{id}/draft` | `04_CONFIGURATION_MANAGEMENT.md` (current draft, or 404 when none) |
| `GET` | `/api/v1/projects/{id}/region` | `04_CONFIGURATION_MANAGEMENT.md` (resolved region geometry for the map) |
| `GET` | `/api/v1/projects/{id}/gtfs/candidates` | `specs/loaders/gtfs.md` (Mobility Database feeds whose box intersects the draft's study area, ranked by how much of it their box covers, to be checked; the page lists those whose check finds stops in the area; `?q=` searches the whole catalogue; nothing is downloaded) |
| `GET` | `/api/v1/projects/{id}/gtfs/feeds/mobilitydatabase/{feed_id}` | `specs/loaders/gtfs.md` (one feed's modes, dates, stops inside the study area and the confirmed dataset id, read with HTTP range requests; four at a time, rate-limited per user, cached 6 h) |
| `POST` | `/api/v1/projects/{id}/gtfs/downloads` | `specs/loaders/gtfs.md` (download a catalogue feed, optionally one confirmed copy, or a pasted https link, and run the full check in the background; 202 with an id, the same id for the same feed; 30 an hour per user, of which 10 new links) |
| `GET` | `/api/v1/projects/{id}/gtfs/downloads/{download_id}` | `specs/loaders/gtfs.md` (state, bytes so far and the full check: SHA-256, dates, modes, stops in the study area and the stops the run will measure; 404 once the server has forgotten it, and the client starts it again) |
| `GET` | `/api/v1/projects/{id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets` | `specs/loaders/gtfs.md` (a feed's earlier copies from the Mobility Database API, newest first, each with its service dates; `available: false` and no request when the deployment has no token; cached 6 h) |
| `GET` | `/api/v1/projects/{id}/gtfs/days` | `specs/loaders/gtfs.md` (the draft's hours, or the methodology's default ones, and the days picked from its timetables' calendars as the loader picks them: one week for all, or one per timetable when they share none) |
| `GET` | `/api/v1/projects/{id}/sources` | `05_DATA_PIPELINE.md` (the sources behind the results on show, for the Data page; `prepared_at: null` before the first data preparation, `sources: null` for one that kept no record of them) |
| `GET` | `/api/v1/projects/{id}/attribution` | `13_REPORTS.md` (the credits of the data the published figures were computed from, from the one attribution registry the report and the downloads print too: OpenStreetMap with the ODbL notice, the population dataset with its DOI, each timetable with its licence or `licence not stated`; the results map's attribution control reads it; 409 while a run holds the project DB) |
| `POST` | `/api/v1/config/validate` | `04_CONFIGURATION_MANAGEMENT.md` (stateless `ProjectConfig` validation; JSON or YAML, in and out) |
| `POST` | `/api/v1/config/annotate` | `04_CONFIGURATION_MANAGEMENT.md` (YAML round-trip with inline guidance comments) |
| `GET` | `/api/v1/config/schema` | `04_CONFIGURATION_MANAGEMENT.md` (live `ProjectConfig` JSON Schema; the web app's defaults and limits) |
| `POST` | `/api/v1/projects/{id}/workflow-runs` | `adr/0003-server-owned-project-workflow.md` (the one analysis command; the server derives which phases the request implies). **Replaced** the removed `POST …/data-preparation/run` and `POST …/indicators/run`. |
| `GET` | `/api/v1/projects/{id}/workflow-state` | `adr/0003-…` (per-phase status + task counts; the always-on progress poll) |
| `GET` | `/api/v1/projects/{id}/snapshots` | `04_CONFIGURATION_MANAGEMENT.md` |
| `POST` | `/api/v1/projects/{id}/reset` | `12_ORCHESTRATION.md` (drop the project's derived state so it can be rebuilt) |
| `GET` | `/api/v1/projects/{id}/incidents` | `12_ORCHESTRATION.md` (incidents recorded against this project) |
| `GET` | `/api/v1/projects/{id}/curated-integrity` | `06_CANONICAL_DATA_MODEL.md` (curated-tier integrity check) |
| `GET` | `/api/v1/projects/{id}/snapshots/{snapshot_id}` | `04_CONFIGURATION_MANAGEMENT.md` (full snapshot; honors `Accept: application/yaml` for download) |
| `POST` | `/api/v1/projects/{id}/scenarios` *(planned; parked — slice 2c)* | `14_SCENARIO_ARCHITECTURE.md` |
| `POST` | `/api/v1/projects/{id}/reports/{slug}` *(planned — M12)* | `13_REPORTS.md` |

**Draft write granularity (v1 vs forward).** `PUT …/draft` replaces the whole draft document — the web store holds the entire config and ships it on each autosave. Last-write-wins is acceptable at v1's single-user/single-machine scale. **Forward upgrade (next version), kept open deliberately:** switch to a `PATCH …/draft` accepting an [RFC 7386 JSON Merge Patch](https://www.rfc-editor.org/rfc/rfc7386) of only the changed section, deep-merged server-side (the Sanity/Kubernetes idiom — per-section `.set()` rather than replace). This removes cross-tab/device clobber once multi-device editing matters. Until then, PUT-replace is the documented v1 behavior, not an oversight.

### Uploads

| Method | Path | Owner doc |
|---|---|---|
| `POST` | `/api/v1/uploads?kind=<profile>` | multipart file upload → stores under `uploads_dir`, returns the server `path` (for e.g. `region.path`) |
| `GET` | `/api/v1/uploads/profiles` | per-kind accepted file types + size caps (the read-only single source the web upload component configures itself from) |

Constraints are **server-authoritative per upload profile** (`ghsci.api.upload_profiles`): the
extension must be in the profile's allowlist, and the size is enforced **mid-stream** (never from a
spoofable `Content-Length`) → `413` on exceed. The route is exempt from `BodySizeLimitMiddleware`
(which buffers small JSON bodies) and streams to disk under the profile cap. The server names the
file (uuid), so the client filename can't cause traversal. Disabled (`400`) when `uploads_dir` is
unset.

Multipart metadata is bounded independently of file data: at most 16 parts,
32 headers totalling 16 KiB, 64 KiB of text fields, and a 200-byte boundary.
The complete request is capped at the profile's file limit plus 128 KiB of
multipart overhead, and must include its closing boundary. Refused or interrupted
uploads remove their partial file.

Within the single API process, uploads to the same account's directory serialize
from usage measurement through completion or cleanup. Waiting more than two
seconds returns the existing `429` problem with `Retry-After: 1`. Separate
accounts may upload concurrently; disk-space checks and writes serialize in short
sections and flush before the next check. This protects against competing API
uploads, not unrelated processes consuming the volume; disk-full writes return
the existing `507` problem and remove the partial file.

### Runs

ADR 0003 replaced the per-run surface with a workflow one. The previously
specified `GET /runs/{run_id}`, `/runs/{run_id}/tasks`,
`/runs/{run_id}/tasks/{task_id}`, `/runs/{run_id}/events` (SSE) and
`POST /runs/{run_id}/cancel` have all been **removed**. There is no SSE endpoint
anywhere in the API; progress is polled from `…/workflow-state`.

| Method | Path | Owner doc |
|---|---|---|
| `GET` | `/api/v1/workflow-runs/{workflow_run_id}` | `adr/0003-…` (one workflow run + its phase rows) |
| `POST` | `/api/v1/workflow-runs/{workflow_run_id}/cancel` | `adr/0003-…` (cooperative cancellation) |
| `GET` | `/api/v1/runs/{run_id}/diagnostics` | `12_ORCHESTRATION.md` (failure detail for a terminal phase run) |
| `GET` | `/api/v1/runs/{run_id}/incidents` | `12_ORCHESTRATION.md` (incidents recorded against a phase run) |

### Indicators — run + results (**live**)

The ingest/indicator-split trigger and the per-feature result surface are routed
(`routes/indicators.py`, `routes/indicator_results.py`).

| Method | Path | Owner doc |
|---|---|---|
| `GET` | `/api/v1/projects/{id}/indicators` | `10_INDICATOR_EXECUTION.md` (per-project indicator listing + schedulability) |
| `GET` | `/api/v1/projects/{id}/city-summary` | `18_FRONTEND_ARCHITECTURE.md` (every published region result at the analysis region, for the Overview's city profile and Compare; `reference` is the 25-city range the report draws, which the Overview does not show) |
| `POST` | `/api/v1/projects/{id}/address-lookup` | `18_FRONTEND_ARCHITECTURE.md` (the Overview's address card: walking distances from one street address in the study area, read from the published per-point file; each row has its search limit, `horizon_m`, and a null distance means the search ended without a result; 409 while a run holds the project database; what happens to the address: `16_SECURITY_AND_DEPLOYMENT.md`) |
| `DELETE` | `/api/v1/projects/{id}/indicator-results` | `10_INDICATOR_EXECUTION.md` (drop every result set for the project). **`DELETE` only — there is no `GET` on this path.** To enumerate result sets, read `GET /api/v1/projects/{id}/indicators`: each entry carries the slug's `result_set_id`. |
| `GET` | `/api/v1/projects/{id}/indicator-results/{result_set_id}/values` | `10_INDICATOR_EXECUTION.md` (per-feature numeric values as JSON, paged in feature-id order, 50 000 to a page; `?format=summary` is the bounded 101-quantile distribution that classes the results map; `?format=classes&breaks=…` counts the cells and people in each class of the scale built from it, for the legend, and at up to 24 breaks for the distribution of residents — the map's values ride its tiles) |
| `GET` | `/api/v1/projects/{id}/indicator-results/{result_set_id}/export` | `10_INDICATOR_EXECUTION.md` (download a result_set as CSV or GeoJSON; `?format=csv\|geojson`. CSV columns `feature_id,value,methodology,methodology_sha256`; GeoJSON carries a top-level `result_set` member with the methodology identity and the software versions, so two results under one methodology label but different rules differ in the export. Both carry the data's credits: GeoJSON in a top-level `attribution` member, CSV in a `Link` header, each licence as `rel="license"` and `/attribution` as its `rel="describedby"`) |

### Map layers + tiles (**live**)

Project-scoped layer manifest, GeoJSON, and MVT tiles (`routes/layers.py`).

| Method | Path | Owner doc |
|---|---|---|
| `GET` | `/api/v1/projects/{id}/layers` | `18_FRONTEND_ARCHITECTURE.md` (layer manifest + data-state/freshness) |
| `GET` | `/api/v1/projects/{id}/layers/{type_slug}/geojson` | `18_FRONTEND_ARCHITECTURE.md` (one layer as GeoJSON; optional choropleth attribute; `?bbox=` and `?limit=`, at most 50 000, see "Filtering and sorting") |
| `GET` | `/api/v1/projects/{id}/layers/{type_slug}/export` | `18_FRONTEND_ARCHITECTURE.md` (one input layer whole, as a GeoJSON attachment with the data's credits in a top-level `attribution` member; the Analysis Download tool) |
| `GET` | `/api/v1/projects/{id}/tiles/{type_slug}/{z}/{x}/{y}.mvt` | `18_FRONTEND_ARCHITECTURE.md` (Mapbox Vector Tiles for the layer, made on request; contract below) |
| `GET` | `/api/v1/projects/{id}/rasters/{key}.json` | `18_FRONTEND_ARCHITECTURE.md` (a value raster's TileJSON; contract below) |
| `GET` | `/api/v1/projects/{id}/rasters/{key}/{z}/{x}/{y}.png` | `18_FRONTEND_ARCHITECTURE.md` (its value tiles; contract below) |

**Dynamic vector tiles.** A layer whose PMTiles archive exists is read from the archive (`/tile-archives/…`); this route makes the tile on request, from the current tables. The grid (`grid_cell`, transport `raster`) is not served here: it is a value raster (below), and this route answers it 404.

| Query | Meaning |
|---|---|
| `v` | The map generation the manifest names. With it the tile is immutable and cached server-side; without it the tile revalidates within a minute. |
| `scenario_id` | A scenario overlay; never cached. |

| Status | When |
|---|---|
| `200` / `204` | The tile, or no features in it. |
| `404 not_found` | Unknown layer, a layer drawn as a value raster, or a `v` this project never built. |
| `409 pipeline_running` | A run holds the project database, or its data preparation ended and is not published yet, or was interrupted by a restart and waits to resume. |
| `409 precondition_failed` | `v` is the current generation, but a later data preparation stopped part-way or the project was reset, so the tables no longer hold its rows. A tile cached before that is still served, and so are the archives and rasters, which are files. |
| `410 superseded_generation` | `v` names a generation this project built but no longer serves; re-read the manifest. |
| `503 tile_read_timeout` | The read exceeded `storage.pool.tile_statement_timeout_s`; carries `Retry-After`. Never cached. |

A tile addressed by the current `v` is `Cache-Control: private, max-age=31536000, immutable`. The generation is checked before the read and again after it, so rows replaced meanwhile are refused, not cached. `/layers/{type_slug}/geojson` treats its `v` the same way. The server's tile cache keys on the generation and the tile. Errors are never cached. Each tile response carries `Server-Timing`: `db;dur=…` for a read, `cache;desc="hit"` for a cached tile.

**Value rasters** ([ADR 0027](../adr/0027-rasters-are-served-as-value-tiles.md), `routes/rasters.py`). Every lattice on the map is one: each grid indicator result set, the grid's population, and each satellite composite band shown. The workspace's map indicators and the layer manifest give each its TileJSON address (`raster_url`, `null` until the file is written); the browser never builds a key.

- **The key** names a file in the project's raster directory, `{artifact root}/rasters/`: for a grid raster, a record `{key}.json`, `^[0-9a-f]{64}$`, written once at publication, which names the stored grid layer it draws, the population's for a weighted rule, the mask of the reporting scope and the block rule ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md) decision 11); or a composite's layer key, format version and band, `^[0-9a-f]{16,64}\.v[0-9]+\.b[1-9][0-9]?$`, a hard link to the loader's file. Any other key is 404 before the disk is touched. The route reads only those files, never the database, so it answers while a run holds the project (no `ensure_project_readable`); `require_project` gates it as every project route.
- **The TileJSON** (`RasterTileJson`): `tilejson` 3.0.0, `tiles` (one root-relative PNG template), `tileSize` 256, `bounds` (lng/lat), `minzoom` 0, `maxzoom` = `exact_zoom` + 2, and the raster's facts, read from the file on first ask: `vmin`, `step`, `rule` (`peak`, `mean`, `weighted`, or `nearest` for a composite), `crs` (a PROJ string, for proj4js), `transform` (the six-term geotransform), `width`, `height`, `exact_zoom` and 101 `percentiles`. A file with no finite value is 404.
- **A tile** is an RGB PNG with no alpha: each pixel's integer code is `r·65536 + g·256 + b`, code 0 is no data, and a code's value is `vmin + (code − 1)·step` (`step = (vmax − vmin)/(2²⁴ − 2)`, or 1 for a constant raster). From `exact_zoom` up, the first zoom whose pixel is narrower than every cell edge in Web Mercator, a pixel is the cell under it (a `nearest` warp). Below it a grid bins whole cells by centre with its block rule: `peak` the max, `mean` the plain mean, `weighted` Σ(value·w)/Σw, the plain mean where Σw = 0 ([ADR 0015](../adr/0015-grid-block-pyramid-and-indicator-tiles.md) decision 7); a composite stays `nearest`.

| Status | When |
|---|---|
| `200` | The TileJSON, or a tile. |
| `204` | A tile with no value in it, or outside the raster's bounds. |
| `404 not_found` | A malformed key, a key with no file (not written yet, or pruned), a grid layer that is missing or damaged, or a raster with no finite value. |

Every answer is `Cache-Control: private, max-age=31536000, immutable`: a key names a file that is never rewritten. Tiles and TileJSONs are kept in the map tile cache, keyed by project, key and tile. Renders run on threads under `app.state.raster_render_limiter` (four at a time), so a burst of tiles leaves the rest of the API responsive; a client that leaves before its render starts gets an uncached 204.

### Indicator catalog browse — **planned (not yet routed)**

The indicator registry is fully built (169 slugs), but no indicator-catalog *browse*
HTTP route is wired yet; these are the target surface (see the Catalog status note below).

| Method | Path | Owner doc | Status |
|---|---|---|---|
| `GET` | `/api/v1/indicators` | `07_INDICATOR_ARCHITECTURE.md` | **planned** |
| `GET` | `/api/v1/indicators/{slug}` | `07_INDICATOR_ARCHITECTURE.md` | **planned** |
| `GET` | `/api/v1/indicators/{slug}/dependencies` | `07_INDICATOR_ARCHITECTURE.md` | **planned** |

### Scenarios — **parked (slice 2c)**

The scenario data model, overlays, and worker plumbing ship and are tested, but
no scenario HTTP route is live: the per-indicator compare endpoint was removed
and the CRUD/deltas endpoints below were never built. They are retained here as
the unpark target. See `14_SCENARIO_ARCHITECTURE.md` "Status".

| Method | Path | Owner doc | Status |
|---|---|---|---|
| `GET` | `/api/v1/projects/{project_id}/indicators/compare?indicator_slug=…&scenario_id=…` | `14_SCENARIO_ARCHITECTURE.md` | parked |
| `GET` | `/api/v1/scenarios/{scenario_id}` | `14_SCENARIO_ARCHITECTURE.md` | not built |
| `GET` | `/api/v1/scenarios/{scenario_id}/deltas` | `14_SCENARIO_ARCHITECTURE.md` | not built |

### Catalog metadata (Layer A app catalog)

All read-only. ETag + `Cache-Control: public, max-age=300, must-revalidate` (catalog values change only at app release). Owner: [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), "App catalog API endpoints (Layer A2)".

> **Status (v1).** The catalog router (`src/ghsci/api/routes/catalog.py`) currently implements **`/api/v1/catalog/presets`, `/api/v1/catalog/enums`, `/api/v1/catalog/metrics` and `/api/v1/catalog/languages`**. The `/catalog/indicators`, `/catalog/indicators/{slug}`, `/catalog/reports`, `/catalog/feature-types`, and `/catalog/data-sources` rows below (and their top-level `/api/v1/indicators*` etc. aliases) are the **target** surface — not yet implemented.

| Method | Path | Returns | Status | Notes |
|---|---|---|---|---|
| `GET` | `/api/v1/catalog/indicators` | List of `IndicatorDefinition` (filterable by `category`, `result_grain`, `computation_kind`) | **planned** | Would alias `/api/v1/indicators` for backwards compatibility within v1; the `/catalog/` namespace is the canonical form. |
| `GET` | `/api/v1/catalog/indicators/{slug}` | Full `IndicatorDefinition` incl. typed inputs, parameter JSON Schema, materializations, dependencies | **planned** | Would alias `/api/v1/indicators/{slug}`. |
| `GET` | `/api/v1/catalog/languages` | The app languages a user can choose: tag, own name, direction, status (`stable`, `beta`, `preview`) | **live** | `ghsci.i18n.languages`; preview languages only where `i18n.preview_languages` lists them. |
| `GET` | `/api/v1/catalog/metrics` | List of `MetricFamily` — one conceptual metric across its spatial grains (sample_point / grid_cell / region), each with a preferred display grain | **live** | Consumption view of the `_rollups` model; backs the results explorer's family-picker + grain selector. Copy and order in the request's language. |
| `GET` | `/api/v1/catalog/reports` | List of `ReportSpec` | **planned** | Would alias `/api/v1/reports`. |
| `GET` | `/api/v1/catalog/feature-types` | List of registered `feature_type` slugs with `parent_type_slug` | **planned** | Would alias `/api/v1/feature-types`. |
| `GET` | `/api/v1/catalog/data-sources` | List of registered `data_source` providers (incl. bundled reference benchmarks) | **planned** | Would alias `/api/v1/data-sources`. |
| `GET` | `/api/v1/catalog/presets` | Catalog-shipped dataset presets (full schema in [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md)). | **live** | |
| `GET` | `/api/v1/catalog/enums` | **live** | Single endpoint returning all static-lookup vocabularies: `relationship_kinds`, `value_types`, `quality_flags`, `update_frequencies`, `languages`, `countries`, `crs`. Replaces the per-vocabulary endpoints to keep the frontend's catalog-bootstrap to one round-trip. Country names and their order in the request's language. |

### Artifacts and downloads

The project-scoped vector tiles are **live** (see "Map layers + tiles" above):
`GET /api/v1/projects/{id}/tiles/{type_slug}/{z}/{x}/{y}.mvt`. The generic
file-asset download is **planned (not yet routed)** — there is no top-level
`/api/v1/tiles/{layer}/…` service.

| Method | Path | Owner doc | Status |
|---|---|---|---|
| `GET` | `/api/v1/file-assets/{asset_id}` | `06_CANONICAL_DATA_MODEL.md` | planned (not yet routed) |

### Health — **live**

Registered by `create_app` (`routes/health.py`) and published in `openapi.json`.
Both are load-bearing in production: `docs/DEPLOY.md`'s watchdog timer probes
them every 30 s, and `deploy/switch.sh` verifies `/health` reports the release
manifest's `code_version` before a deploy is allowed to finish.

The split matters. **Liveness never touches the database** — no DB, no shared
threadpool — so it answers whenever the event loop can schedule it, and a
repeated timeout means the loop is wedged and the process should be restarted.
**Readiness does** one bounded probe through the DB gate, and is deliberately
*log-only*: the gate returns `503` under legitimate contention, so restarting on
a readiness failure would kill a healthy API in the middle of an analysis.

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/v1/health` | Liveness only. Returns `200 {"status":"ok","code_version":"<sha>"}`. Always returns 200 unless the process is dead. |
| `GET` | `/api/v1/ready` | Readiness — DB pool open, sync complete, repository ports answer. Returns `200 {"status":"ready","checks":{"db":"ok","catalog_sync":"ok"}}` when ready, `503` (problem+json) with `code=not_ready` and per-check status when not. Used by Kubernetes / systemd probes. |

## v1 / v2 line

| Item | v1 | v2 |
|---|---|---|
| Authentication | None in `disabled` (header passthrough; `created_by` as free-text attribution). Under enforcement: the session cookie, personal access tokens with RFC 6750 `WWW-Authenticate` challenges. | OAuth2 / OIDC bearer for third-party clients; per-project ACL at the API layer. |
| Rate limiting / quotas | In-process quotas on sign-in, invites, access requests and timetable checks: `429` with `Retry-After`, and `RateLimit` / `RateLimit-Policy` on every answer of those routes. | Per-tenant token-bucket via middleware, shared across workers. |
| Webhooks | None. | Outbound notifications on run state changes; HMAC-SHA256-signed delivery; replay-protection via timestamp + nonce; configurable subscriptions per project. |
| GraphQL / gRPC | Considered and rejected — REST + OpenAPI generates better SDKs for our consumers (frontend TS, notebooks, scripts). | Re-evaluate only if the SDK pattern proves insufficient for a real third-party integration that needs ad-hoc field selection. |
| Multi-language i18n in error `title` / `detail` | In the request's language where `src/ghsci/i18n/app/<tag>.json` translates the code (`invalid_credentials`, `rate_limited`, `payload_too_large` so far), with `Content-Language`; English otherwise. `code` and `context` are the contract; logs stay English. | Every code a reader sees translated. |
| Compound filter operators (`filter[field][operator]=value`) | Flat-equals + named range params. | Full operator syntax (`in`, `nin`, `gte`, `lte`, `like`, `not_null`). |
| Field projection (`?fields=…` for sparse responses) | Not supported. | Add when payload sizes become a concern. |
| Batch operations (`POST /batch` multiplexing) | Not supported — each operation is its own request. | Add when a real client need emerges (probably never; SDK-side batching covers most cases). |
| HTTP/3 (QUIC) | Optional, deployer's choice. | Mainstream once reverse-proxy support is universal. |
| OpenAPI callbacks / webhook spec extensions | Not used. | Document webhook subscriptions in OpenAPI when v2 ships them. |
| ETag-based optimistic concurrency for writes (`If-Match`) | ETags emitted on reads only. | `If-Match` + `412 Precondition Failed` on writes that race. |

## Cross-references

### Internal cross-references

- `12_ORCHESTRATION.md` — runs / tasks / SSE endpoints (full payloads).
- `07_INDICATOR_ARCHITECTURE.md` — indicator catalog API.
- `14_SCENARIO_ARCHITECTURE.md` — scenario CRUD + comparison endpoint.
- `13_REPORTS.md` — report rendering endpoint.
- `04_CONFIGURATION_MANAGEMENT.md` — project save vs apply semantics.
- `08_INDICATOR_AUTHORING.md` — Pydantic IDL pipeline that generates this API.
- `16_SECURITY_AND_DEPLOYMENT.md` — auth posture, deferred items.
- `18_FRONTEND_ARCHITECTURE.md` — frontend's use of the generated SDK.

### Industry-standard references

- **RFC 9457** — Problem Details for HTTP APIs (error contract).
- **RFC 8594** — The Sunset HTTP Header Field (deprecation header).
- **RFC 8288** — Web Linking (`Link` header for pagination).
- **RFC 7240** — Prefer Header for HTTP (async semantics).
- **RFC 3339** — Date and Time on the Internet (timestamp format).
- **RFC 9110** — HTTP Semantics (HEAD §9.3.2, `If-None-Match` §13.1.2, `Allow` §10.2.1).
- **RFC 9111** — HTTP Caching (`ETag`, `Cache-Control`).
- **OGC API — Features — Part 1: Core** (OGC 17-069r4) — the `bbox` parameter.
- **W3C Trace Context** — distributed tracing headers.
- **OpenAPI 3.1.0** — schema source (uses JSON Schema 2020-12).
- **JSON Schema 2020-12** — schema dialect.
- **`draft-ietf-httpapi-idempotency-key-header-08`** — IETF idempotency-key spec.
- **`draft-ietf-httpapi-ratelimit-headers-11`** — IETF rate-limit-headers spec.
- **`draft-ietf-httpapi-deprecation-header`** — IETF deprecation-header spec (sibling to RFC 8594's Sunset).
