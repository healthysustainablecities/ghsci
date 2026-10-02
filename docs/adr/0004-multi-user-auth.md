# 4. Multi-user authentication: opaque sessions, Authlib, no framework

- **Status:** Accepted — 2026-08-07 (the `fastapi-users` alternative was weighed
  explicitly and declined; see the three costs below and the stated revisit condition)
- **Date:** 2026-08-07
- **Deciders:** Rossano (owner)
- **Supersedes:** `16_SECURITY_AND_DEPLOYMENT.md`'s "Authentication | None. The API
  trusts its caller." posture
- **Specification:** `docs/architecture/21_MULTI_USER.md` §5

## Context

The deployed instance has no authentication. `16_SECURITY_AND_DEPLOYMENT.md:15`
records the posture — *"None. The API trusts its caller."* — and `TESTING.md:24`
tells the beta cohort in plain language that everyone shares one workspace and can
delete each other's projects.

The requirement is: users register and log in; identity comes from local
email+password **and** from Google and GitHub via OAuth2/OIDC with account
linking; projects are private with exactly one owner; signup is admin-invite only.

This is an addition to the current build, not a different product: the numbered
architecture docs gain a `21_MULTI_USER.md`, and `18_FRONTEND_ARCHITECTURE.md`'s
"Authentication UI — future: login flow" line becomes specified work.

## Decision drivers

1. The codebase is synchronous raw SQL behind hand-written repositories, under
   `mypy --strict`, with `TID251` banning stray DB imports. It has no SQLAlchemy,
   no Alembic, no async DB, no ORM.
2. The SPA is served same-origin by FastAPI. There is one API and one database —
   no service mesh for a stateless token to cross.
3. Three frontend traffic classes cannot carry a JS-held bearer token: MVT tiles
   fetched from a MapLibre **Web Worker** (`MvtLayer.svelte:30-36`), PMTiles range
   reads (`pmtilesProtocol.ts`), and `<a download>` exports
   (`ExportMenu.svelte:16,18`).
4. The CSP ships hash-mode in a `<meta>` tag with `connect-src ['self', …]` and
   `form-action ['self']` and no `frame-src` (`svelte/vite.config.ts:55,68,72`), and
   `cspGuard` (`tests/e2e/fixtures.ts:39-60`) fails any test that trips it.

## Decision

**D1 — One identity database, in its own SQLite file** (`data/auth.sqlite`), with
its own migration series (`migrations/v1/auth/`). Not a new database server, and
deliberately *not* tables added to the workflow control plane. The per-project
DuckDB files are untouched and stay one-per-project.

**D2 — Opaque server-side sessions, not JWT.** A 256-bit random session id,
SHA-256-hashed at rest, delivered as an `HttpOnly` + `Secure` + `SameSite=Lax`
cookie. Absolute expiry plus a coarse (≥15 min) idle refresh so authentication is
not a write per request. Rotated on every privilege change (session fixation).

**D3 — Authlib + argon2-cffi; not `fastapi-users`, not a self-hosted IdP server.**
Authlib owns the OAuth/OIDC dance (PKCE, `state`, discovery) and nothing else.
Argon2id at OWASP's standard web-application profile (m=47104 KiB, t=1, p=1) does
password hashing. The remaining surface — invite-accept, login, logout, `/me`,
change-password, OAuth start/callback — is ~350 lines against the existing
repository patterns.

**D4 — Server-side redirect OAuth, started from a link.** `GET
/api/v1/auth/oauth/{provider}/start` 302s to the provider; the callback exchanges
the code server-side and sets the same session cookie.

**No Svelte authentication library.** Better Auth is the 2026 SvelteKit standard
(it absorbed Auth.js and ships as an official Svelte CLI add-on; Lucia was
deprecated in March 2025), but its SvelteKit integration requires mounting a
handler in `hooks.server.ts` and owning its own user schema via a Drizzle/Prisma/
Kysely adapter. This SPA is `adapter-static` with `ssr = false` and has no server
files at all, so `hooks.server.ts` is never executed. Adopting it means
reintroducing `adapter-node`, running a Node process beside uvicorn, and keeping a
*second* user store that FastAPI — the resource server, which must authorize every
request regardless — would still have to validate against. The client-side surface
here is instead an `authStore` rune plus one `openapi-fetch` middleware, because
the session lives in an HttpOnly cookie the browser attaches on its own.

## Rationale

**Why a separate identity file rather than the control plane.** SQLite is the
right engine either way — WAL gives concurrent readers a snapshot independent of
the writer, which is what a per-request session lookup needs, and DuckDB is
one-process-exclusive. But three things follow from the file being *separate*, and
each would otherwise have been a documented special case:

1. `deploy/reset-db.sh:96-99` removes `global.sqlite`. Identity inside it means a
   data reset deletes every account. A separate file survives by construction.
2. `storage/sqlite/transaction.py:40` locks **per connection**, and
   `SqliteControlPlane` opens exactly one (`storage/sqlite/backend.py:60`), held for
   the whole `BEGIN IMMEDIATE` body of `create_workflow` (`routes/workflow.py:512`).
   Sharing the file would queue every session read behind workflow transactions.
3. Credentials get their own file permissions (`chmod 600`), backup cadence and
   retention, separate from the run ledger.

**Why not JWT.** OWASP recommends against tokens in `localStorage`/
`sessionStorage`, favouring `HttpOnly; Secure; SameSite` cookies or a BFF. For a
first-party same-origin SPA an opaque session id is at least as secure as a JWT
and materially easier to revoke; Google uses opaque server-side session ids for
browser sessions, not JWTs. JWT's advantage is stateless verification across
services, which this deployment does not have. Adopting it would cost RS256 key
management, 15-minute expiry, refresh rotation, family reuse-detection, a
`token_version` column and a Redis cache — all to make revocation *slower* than a
`DELETE` on one row.

**Why not `fastapi-users` — the closest call in this ADR.** Two claims commonly
made against it are false and were **not** the basis of this decision. It is not
end-of-life: PyPI shows 15.0.1 (Oct 2025), 15.0.2/15.0.3 (Dec 2025), 15.0.4 (Feb
2026), 15.0.5 (Mar 2026), Python 3.10–3.14, Production/Stable — "maintenance mode"
means no *new features*, not no releases. And it is not JWT-only:
`DatabaseStrategy` + `CookieTransport` is precisely the opaque-cookie-session model
D2 selects. It also ships Argon2 via `pwdlib`, OAuth via `httpx-oauth`, and a real
CVE-response record (v15.0.2 fixed a CSRF hole in its OAuth2 flow) — assurance
hand-written code does not have.

It is declined on three costs, none fatal alone:

1. **Async-native adapters over synchronous storage.** Every `UserDatabase` /
   `AccessTokenDatabase` method is `async def`; this codebase's storage is
   synchronous by design, with `tests/unit/test_no_sync_db_on_loop.py` enforcing
   that sync DB work stays off the event loop. The adapter would be `async def`
   wrappers threadpooling into sync repositories — inverting the convention every
   other repository follows, in the subsystem where a mistake is a security
   incident rather than a slow request.
2. **Six dependencies instead of two** (`pwdlib`, `pyjwt[crypto]`, `makefun`,
   `python-multipart`, `email-validator`, `httpx-oauth`), including `cryptography`
   pulled in for a token model this design does not use.
3. **It replaces the easy 150 lines, not the hard 200.** Session issue/lookup and
   password hashing are the most mechanical and most test-covered part of the work.
   Invite-only signup (its register router is open registration), the verified-email
   linking policy including GitHub's private/unverified case, per-project ownership,
   worker attribution and the admin surface stay hand-written either way — and that
   is where the design risk actually is.
4. **Feature-frozen cuts the other way on MFA.** Maintenance mode means WebAuthn,
   passkeys and TOTP will never arrive upstream. Adding them here is additive code
   we own (`pyotp`, `py_webauthn`); behind a frozen dependency it is a fork or a
   migration. Where MFA is plausible, hand-written is the more future-proof option.

**Revisit if the invite-only constraint is dropped** in favour of open or
domain-allowlisted registration: cost 3 collapses, its register/verify/reset
routers begin doing real work, and adoption becomes the better choice. Same if the
storage layer ever goes async.

**Why not a self-hosted IdP server** (Keycloak, Authentik, Zitadel, Authelia, Ory
Kratos). Each adds a second server, a second database and a second deployment to
an application whose stated shape is one process
(`Dockerfile:37-40`). Correct if GHSCI later needs eduGAIN/Shibboleth federation
for university SSO — and this decision does not block that, since both speak OIDC,
which `auth/oauth.py` already consumes.

**Why redirect OAuth rather than a provider JS SDK.** Top-level navigation is
governed by no shipping CSP directive (`navigate-to` was removed from CSP3 and
never shipped), so a link-initiated redirect needs **zero** CSP change. A form
POST would be blocked — Chrome and Firefox both apply `form-action` to the redirect
chain. Google Identity Services / One Tap would need `script-src`, `frame-src` and
`connect-src` edits plus third-party JS in a map application.

## Consequences

- Session lookup is one indexed read per request. It must not run on the event
  loop (`require_session` is a plain `def`, which FastAPI threadpools) and must not
  go through `DbExecutionGate`, which exists to bound DuckDB.
- Argon2 at 46 MiB and ~50–100 ms per hash means login-path handlers are sync `def`.
- Authentication attaches at the 18 protected `include_router` calls
  (of the 19 at `api/app.py:381-399`, all but `health_router`), **not** app-wide: `app.frontend()` builds a
  `_FrontendRouteGroup(dependencies=self.dependencies)` (`fastapi/routing.py:2706`),
  so an app-wide dependency would gate the SPA shell and make `/login` unreachable.
  A route-coverage unit test with an explicit `_PUBLIC_ROUTES` allowlist enforces this.
- `SameSite=Lax` rather than `Strict` — `Strict` is not sent on the cross-site
  redirect back from the provider, and would also break `<a download>` exports.
- CSRF is `SameSite=Lax` plus an `Origin`/`Sec-Fetch-Site` check on mutating
  methods. No double-submit token.
- GitHub's `/user` email may be null or unverified; linking must read
  `GET /user/emails` and require `primary && verified`, refusing to link otherwise.
- No SMTP exists in this deployment. Invite URLs are delivered out of band by the
  administrator. Adding email is separate work.
- `data/auth.sqlite` must never appear in `api/maintenance_service.py`'s reset
  targets nor in `deploy/reset-db.sh`. `test_reset_preserves_identity.py` enforces
  it. It is also the one file in `data/` whose loss cannot be recovered by
  re-running anything — back it up separately and test the restore.
- **A server secret becomes a hard startup requirement.** `GHSCI_AUTH__SECRET_KEY`
  (≥32 bytes) signs the OAuth `state` and HMACs `ip_hash`/`user_agent_hash`; startup
  fails when auth is enabled and it is absent. Bare hashes of IP addresses are not
  pseudonymous — 2³² is exhaustible on a GPU — so HMAC is required, not preferred.
  Rotating it invalidates in-flight OAuth flows and makes old hashes incomparable,
  but does **not** log anyone out (session ids are random, not derived).
- Brute-force protection is in-process token buckets keyed on account and on source
  IP, with backoff rather than lockout (lockout hands an attacker a DoS against a
  named user). No Redis. State resets on deploy, which is acceptable at one worker.

## Addendum — 2026-08-08 (four external review rounds, all findings incorporated)

The specification (`21_MULTI_USER.md`) went through four independent deployment
reviews before implementation started. The architecture above stands; the
following decisions were added or amended. Section references are into the spec.

- **D9 — tristate operating mode with a latched, explicit activation** (§4.0).
  `GHSCI_AUTH__MODE` is `disabled` / `bootstrap` / `enforced`, not a boolean.
  `bootstrap` answers **503** on all project APIs (it exists only for the cutover
  window — no NULL-owner writes, nothing unattributed). Enforcement is reached
  only via `python -m ghsci.auth.activate`, which takes the existing
  `LifecycleLock` exclusively (closing the stopped-API TOCTOU race), validates
  ownership/mirror/MFA/uploads-migration/backup preconditions, and writes a
  **restore-proof external sentinel** outside `data_dir` (mirrored in `auth_meta`
  for diagnostics). The startup check is symmetric: `enforced` refuses without
  the sentinel; `disabled`/`bootstrap` refuse with it. Rollback to a pre-auth
  release is refused by `deploy/switch.sh` once the sentinel exists.
- **D10 — administrators require TOTP**, in-app via `pyotp`, with a `pending_mfa`
  session state between primary authentication (password *or* OAuth) and TOTP
  verification (§4.9). Secrets are AEAD-encrypted under a versioned key ring
  (`cryptography`, `GHSCI_AUTH__TOTP_ENCRYPTION_KEYS`) — distinct from the
  session HMAC secret. Single-use hashed recovery codes; transactional
  time-step anti-replay; recent-MFA required for sensitive admin mutations.
- **D11 — ownership transfer is a durable, resumable operation that moves
  referenced uploads with the project** (§6.5), recorded in control-plane tables
  (§7.2), refused while a workflow is active. One transfer path only.
- **Dependencies are four**, not two: `authlib>=1.7.2`, `argon2-cffi`, `pyotp`,
  `cryptography` (direct — application code imports it for AEAD).
- **OAuth flows are durable server-side transactions** (`auth_oauth_transaction`,
  §4.6a): single-use consume-before-exchange, PKCE S256, OIDC nonce, browser
  binding, provider mix-up protection, per RFC 9700. No SQLite transaction is
  ever held across provider I/O. The earlier signed-`state`-cookie design is
  superseded.
- **Invite tokens never appear in a URL the server sees** (§4.5): fragment URL +
  `history.replaceState` + POST probe/accept, with a one-time invite-flow cookie
  bridging probe → OAuth start. The earlier accepted token-in-access-logs risk is
  eliminated rather than accepted.
- **Password policy** (§4.8): NFC → minimum 15 characters → 128-byte cap →
  vendored blocklist; all Argon2 work (dummy verify included) behind one bounded
  semaphore with rate-limit reservation before hashing.
- **The identity store is a bounded connection pool** (§4.2), not the control
  plane's single-connection shape; store failure surfaces as 503
  `auth_unavailable`, never 401.
- **Authorization is structural** (§5.1a): typed deps (`AuthorizedProjectDep`,
  `AuthorizedWorkflowDep`, `AuthorizedRunDep`, `AuthorizedIncidentDep`), an
  owner-scoped `list_projects_for_owner` port, an explicit
  `create_owned_draft`/`create_legacy_unowned_draft` split (no defaulted owner
  parameter), and a (method, path-template)-keyed route-policy registry whose
  structural test fails on missing, duplicate, stale or conflicting entries.
- **Pre-cutover uploads get a real migration** (§6.1a): copy-and-catalog
  (`legacy_upload_mapping`, exact owner+project hit only), duplicate attributable
  shared files, fail on ambiguous ownership, quarantine the rest. "Read-only
  legacy access" was rejected — read-only is not authorization.
- **Backups leave the process** (§12): systemd timer, online-backup API,
  off-host encrypted copies of `auth.sqlite` *and* `global.sqlite`; restore only
  via the supported command, which bumps the auth generation and invalidates all
  prior sessions.
