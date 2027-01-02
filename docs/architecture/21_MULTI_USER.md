# 21. Multi-user support — accounts, private project spaces, per-user isolation

**Status: implemented** ([ADR 0004](../adr/0004-multi-user-auth.md)), and off by default (`GHSCI_AUTH__MODE=disabled`; §4.0 covers turning it on). This document specifies multi-user support for the current build: people register by invitation, log in with a password or with Google/GitHub, and own private project spaces that nobody else can see or modify.

## 0. Recommendation

**Build the authentication layer on FastAPI's own security primitives, with Authlib for the OAuth/OIDC protocol work, argon2-cffi for password hashing, pyotp for administrator TOTP, and cryptography for TOTP-secret encryption at rest. Adopt no authentication framework, no identity-provider server, and no JavaScript auth library.** Four new dependencies total — `cryptography` is declared direct because application code imports it for AEAD, even though Authlib already installs it transitively.

| Concern | Choice | Why this and not the alternative |
|---|---|---|
| **Session model** | Opaque 256-bit id, SHA-256 at rest, in an `HttpOnly` + `Secure` + `SameSite=Lax` cookie (`__Host-`-prefixed in production, §4.2) | OWASP advises against tokens in `localStorage`; for a first-party same-origin SPA an opaque id is at least as secure as a JWT and revokes with a `DELETE`. JWT's payoff is stateless verification across services this deployment does not have. Independently forced anyway: MVT tiles are fetched by a **Web Worker**, PMTiles by a protocol handler, exports by `<a download>` — none can carry a JS-held bearer token (§2.4). |
| **Cookie scheme** | `fastapi.security.APIKeyCookie` — built into FastAPI, not a plugin | Emits OpenAPI `securitySchemes` + per-operation `security` automatically, so `npm run generate:api` propagates auth into the typed client instead of the current "50 paths, no security" lie. Swagger gains an Authorize control (§2.6). |
| **Password hashing** | Argon2id via `argon2-cffi`, m=47104 KiB / t=1 / p=1 | OWASP's top recommendation at its published web-application profile. |
| **OAuth 2.0 / OIDC** | **Authlib ≥1.7.2**, server-side redirect flow started from a link, over a durable server-side transaction store | Standard Python OAuth/OIDC library, actively released (1.7.2, May 2026 — the tested security floor, hence the pin), uses the already-present `httpx`. Redirect-from-a-link needs **zero CSP change**; a form POST or a provider JS SDK would both be blocked by the existing strict CSP (§4.4). Each flow is a single-use `auth_oauth_transaction` row (PKCE, OIDC nonce, browser binding) per RFC 9700 (§4.6a). |
| **Admin MFA** | **TOTP in-app** via `pyotp`, secrets AEAD-encrypted with a versioned key ring (`cryptography`) | An internet-facing administrator can disable users, reset credentials and factory-reset the application; password-only admin login is below current practice (OWASP MFA guidance). In-app TOTP is self-contained — it works for downstream self-hosters, unlike a VPN restriction or an institutional OAuth tenant. Full lifecycle in §4.9. |
| **Operating mode** | Tristate `disabled → bootstrap → enforced`, cut over by an **explicit offline activation command**, latched by a restore-proof filesystem sentinel | A boolean flag has undefined dark-launch semantics and lets an operator "temporarily disable auth" after private data exists. The tristate + sentinel make pre-auth semantics unreachable after cutover except through a documented break-glass procedure (§4.0). |
| **Auth framework** | **None** — declined `fastapi-users` and AuthX | `fastapi-users` is a genuine close call (actively released; `DatabaseStrategy` + `CookieTransport` *is* this session model) but replaces the easy ~150 lines while invite-only signup, verified-email linking, ownership and worker attribution stay hand-written regardless — and its async adapters would invert this codebase's synchronous storage convention. AuthX is JWT plus a Redis blocklist. Full reasoning and the revisit condition: §2.2, §2.6(a). |
| **Identity provider** | **None** — declined Keycloak/Zitadel/Authentik and Auth0/Clerk/WorkOS | Each self-hosted IdP adds a second server, database and deployment to a one-process application; each hosted IdP adds per-MAU cost, an external dependency on an on-prem VM, and CSP changes — and is not installable by downstream self-hosters. Named tripwires for revisiting: §2.7. |
| **Frontend** | **No Svelte auth library** — an `authStore` rune plus one `openapi-fetch` middleware | Better Auth is the 2026 SvelteKit standard and requires `hooks.server.ts`; this SPA is `adapter-static` with `ssr = false` and has no server runtime. Even with one, FastAPI is the resource server and would still validate every request — two runtimes, two user stores (§2.5). |
| **Identity storage** | One dedicated `data/auth.sqlite`, own migration series | SQLite WAL gives concurrent readers a snapshot independent of the writer; DuckDB is one-process-exclusive. A *separate* file means accounts survive `reset-db.sh`, session reads never queue behind workflow transactions, and credentials get their own permissions and backup cadence (§3 D1). |

**Is this 2026 best practice?** The primitives are standard and nothing is invented — §2.7 states the position against the "don't roll your own auth" rule directly, including the one accepted risk (a hand-written session layer has no upstream CVE response) and the three commitments that bound it. Every control has a named test in §11.

**Effort: ~24–33 engineer-days across seven phases** (§10), on one uvicorn worker.

---

**Scope boundary — no PostgreSQL.** This design stays entirely on the existing stack. No new database *server*, no new service in the deployment. Four new Python dependencies, one new SQLite file, one new migration directory for identity plus one further control-plane migration for the isolation records (§7.2).

**The storage shape.** Four tiers, and the distinction matters:

| Tier | Cardinality | File | Holds |
|---|---|---|---|
| **Identity** — *new* | **exactly one, global** | `data/auth.sqlite` | users, invites, sessions, OAuth links, personal access tokens |
| Control plane | one, global | `data/global.sqlite` | projects, drafts, config snapshots (ADR 0026), workflow runs, phases, tasks, cache catalog |
| Global tier | one, global | `data/global.duckdb` | layers manifest only (`project_layers_manifest`) |
| Project spatial | **one per project** | `data/projects/<uuid>/project.duckdb` | features, observations, indicator results |

Identity is deliberately **its own file**, not tables added to the control plane — see §3 D1.

**What this does not deliver: more than one uvicorn worker.** That is a property of the storage engine, not of authentication, and it is out of scope here. §8 documents the constraint precisely, states what concurrency *is* achievable on the current stack, and records the options for later — so the question can be answered from evidence when it is asked rather than re-investigated.

**How to read it.** §0 is the recommendation in one screen. §1–§3 are requirements and the decisions behind it. §4–§6 are the design — authentication, authorization, isolation. §7 is the schema. §8 is the honest concurrency picture. §9 is the exact file inventory and the API contract (§9.4). §10 is the phased work breakdown. §11–§12 are verification and operations. **If you read one section, read §0; if you read two, add §2.7** (where this stands against "don't roll your own auth").

**Where it sits.** Doc **21** in the numbered architecture set — it extends the current build (docs 01–20), it does not describe a different product. Decisions are in `docs/adr/0004-multi-user-auth.md` and `docs/adr/0005-single-worker-api-retained.md`.

It changes two of the existing numbered docs:

| Doc | What changes |
|---|---|
| `16_SECURITY_AND_DEPLOYMENT.md` | *"Authentication \| None. The API trusts its caller"* and *"one user, or a small co-located team that already trusts each other"* no longer describe this deployment. §4–§6 replace that posture. Its `acl_json` reservation is dropped — §6 uses `projects.owner_id`, which already exists. |
| `18_FRONTEND_ARCHITECTURE.md` | its API-client rule (`:125`) that the wrapper handles "auth header injection" is stale twice over — a cookie design has no auth header, and the session attaches with no client code. The frontend auth surface it never specified is now §9.3. |

`02_DATABASE_ARCHITECTURE.md` is **unchanged** — the two-tier DuckDB + SQLite layout stays exactly as it is.

---

## 1. Context and requirements

`ghsci.hpc4ai.unito.it` runs one shared, unauthenticated instance. `TESTING.md:24` tells testers so: *"There is no login, and everyone shares one workspace. You can see, edit and delete everyone else's projects."* `16_SECURITY_AND_DEPLOYMENT.md:15` records the posture: *"Authentication | None. The API trusts its caller."*

| # | Requirement | Status here |
|---|---|---|
| R1 | Users register and log in | delivered |
| R2 | Identity: local email+password **and** Google + GitHub via OAuth2/OIDC, with account linking | delivered |
| R3 | Each user has their own project space; projects are **private**, exactly one owner, no sharing | delivered |
| R4 | Signup is **admin-invite only** | delivered |
| R5 | SOTA / industry standard as of 2026 | delivered — §2 |
| R6 | N concurrent uvicorn workers (8, 12, …) | **out of scope — §8** |

**Three things make the delivered scope cheap:**

1. **`projects.owner_id TEXT` already exists**, nullable, in the control plane's `projects` table (`control_sqlite/0001_control_plane.sql:28`) and on the DTO (`storage/interfaces/project_config.py:29`). It is selected on every read and never written. The column we need is already plumbed.
2. **Isolation is already physical.** Every project is its own DuckDB *file* at `data/projects/<project_uuid>/project.duckdb` (`storage/duckdb/backend.py:113-114`) with its own artifact tree (`storage/project_lifecycle.py:47-55`). There is no shared row-space to partition — ownership is a metadata question, not a data-layout one.
3. **The check costs nothing.** `_owned_project` (`api/dependencies.py`) already loads the project record — carrying `owner_id` — on every project-scoped request. Ownership is a comparison on data already in hand, **zero extra queries**.

---

## 2. Market analysis

### 2.1 The landscape for a Python API + SPA, 2026

| Category | Options | Verdict |
|---|---|---|
| **Hosted IdP (SaaS)** | Auth0, Clerk, WorkOS, PropelAuth, Kinde, Stytch | **Rejected.** Per-MAU cost and lock-in for a publicly-funded academic tool; an external network dependency on an on-prem VM; their client SDKs all require loosening a strict CSP (§4.4). GHSCI also ships as self-hostable software — a hosted IdP is not something a downstream institution can install. |
| **Self-hosted IdP server** | Keycloak, Authentik, Zitadel, Authelia, Ory Kratos | **Rejected now; revisit for federation.** Keycloak is the feature-complete heavyweight (SAML, LDAP); Authentik has the best UI (~300 MB RAM, multi-container); Zitadel is one Go binary + Postgres (~100 MB, AGPL since 2025). Each adds a second server, a second database and a second deployment to an application whose stated shape is one process (`Dockerfile:37-40`). Correct if GHSCI later needs **eduGAIN / Shibboleth federation** for university SSO — and this design does not block it: both speak OIDC, which `auth/oauth.py` already consumes. |
| **FastAPI auth framework** | `fastapi-users` | **Rejected — §2.2.** |
| **Protocol library + own glue** | **Authlib** + `argon2-cffi` | **Chosen.** Authlib is the standard Python OAuth 1.0/2.0/OIDC library, actively maintained, full PKCE and OIDC-discovery support, integrates with `httpx` (already a dependency, `pyproject.toml:44`). It owns the OAuth dance and nothing else — the right boundary. |

### 2.2 `fastapi-users` — a close call, decided on the impedance mismatch

This is the strongest alternative to the design in this document and the decision is genuinely close. Getting the facts right first, because two commonly-repeated claims about it are false:

| Claim | Fact (PyPI, checked 2026-08-07) |
|---|---|
| "It's end-of-life" | **No.** v15.0.1 Oct 2025 · 15.0.2/15.0.3 Dec 2025 · 15.0.4 Feb 2026 · **15.0.5 Mar 2026**. Maintenance mode means no *new features*; releases ship roughly every two months. Classifiers cover Python 3.10–3.14, Development Status: Production/Stable. |
| "It only does JWT" | **No.** `DatabaseStrategy` stores an **opaque token server-side** in a table you own, and `CookieTransport` puts it in an httpOnly cookie. That is exactly the model §2.3 selects. |

It also brings Argon2 via `pwdlib[argon2]`, OAuth via the `httpx-oauth` extra, and a CVE history with fixes actually shipped (v15.0.2 fixed a CSRF hole in the OAuth2 flow) — a review capability a hand-written layer does not have.

**Three costs decide it against adoption here. None is fatal; together they outweigh the benefit.**

1. **Async-native adapters over synchronous storage.** Every `UserDatabase` and `AccessTokenDatabase` method is `async def`. This codebase's storage layer is synchronous raw SQL by design, and `tests/unit/test_no_sync_db_on_loop.py` exists specifically because putting sync DB work on the event loop wedges it. A custom adapter must therefore be `async def` wrappers that `run_in_threadpool` into the sync repository — inverting the convention every other repository follows, in the one subsystem where a mistake is a security incident rather than a slow request.
2. **Six dependencies instead of two.** `pwdlib[argon2,bcrypt]`, `pyjwt[crypto]`, `makefun`, `python-multipart`, `email-validator`, plus `httpx-oauth`. `pyjwt[crypto]` pulls `cryptography` for a token model this design does not use.
3. **It replaces the easy 150 lines, not the hard 200.** This is the deciding argument. `fastapi-users` gives session issue/lookup/expiry and a password-hash wrapper — the most mechanical, most test-covered part of the work. It does **not** give invite-only signup (its register router is open registration; you disable it and write §4.5 yourself), the verified-email account-linking policy including GitHub's private/unverified-email case (§4.7), per-project ownership (§5), worker attribution (§6.2), or the admin surface. **Those remain hand-written either way** — and they are where the design risk actually lives.
4. **Feature-frozen cuts the other way on MFA.** Maintenance mode means MFA, WebAuthn and passkeys will *never* arrive upstream. This inverts the usual argument for adopting a library: with a hand-written layer, adding TOTP (`pyotp`) or passkeys (`py_webauthn`) is an additive change to code you own, on your schedule. With a frozen dependency it is a fork or a migration. If MFA is plausible within the life of this deployment, hand-written is the *more* future-proof option, not the less.

**When this decision should be revisited:** if the invite-only constraint is dropped in favour of open or domain-allowlisted registration, cost 3 collapses — its register/verify/reset routers would then do real work — and adoption becomes the better choice. Likewise if the storage layer ever goes async. Record the outcome in ADR 0004 either way; a reader will ask.

### 2.3 Sessions, not JWT

OWASP recommends against tokens in `localStorage`/`sessionStorage`, favouring `HttpOnly; Secure; SameSite` cookies or a BFF. For a **first-party, same-origin** SPA the current consensus is that an opaque session id in a cookie is at least as secure as a JWT and materially easier to revoke; Google uses opaque server-side session ids in HttpOnly cookies for browser sessions, not JWTs.

JWT's advantage is stateless verification across services. GHSCI is **one API** in **one process** with SQLite already open in every request path. A session lookup is one indexed read on a hot table. JWT would buy nothing and cost RS256 key management, short expiry, refresh rotation, family reuse-detection, a `token_version` column and a cache to make revocation less than 15 minutes slow.

**Chosen: opaque server-side sessions.** 256-bit random id, SHA-256 at rest, HttpOnly + Secure + SameSite=Lax cookie. Instant revocation, no key management, ~150 lines.

### 2.4 The transport decision is forced by the frontend anyway

Three traffic classes cannot carry a JS-held bearer token:

| Path | Why | Source |
|---|---|---|
| MVT vector tiles | fetched by MapLibre from a **Web Worker**, which cannot read the app's JS token store | `lib/components/explore/MvtLayer.svelte:30-36` |
| PMTiles range reads | MapLibre protocol handler, same constraint | `lib/components/explore/pmtilesProtocol.ts` |
| CSV / GeoJSON export | plain `<a href=… download>` — browser navigation, no fetch, no headers | `lib/components/analysis/panels/GroupedDownloads.svelte` |

Cookies are sent on all three. This independently forecloses bearer tokens *for the SPA*. Scripts and notebooks are the other way round — they hold no cookie jar a person signed in to — and get personal access tokens of their own (§4.10), which the SPA never sees or sends.

### 2.5 Why no Svelte authentication library

The frontend is SvelteKit 3 + Svelte 5 runes. The obvious question is which of the ecosystem's auth libraries to use. The answer is none, and it is decided by a hard constraint rather than preference.

| Library | Status, 2026 | Usable here |
|---|---|---|
| **Better Auth** | The ecosystem's answer. Absorbed Auth.js, ~28.5k stars and ~3.08M weekly downloads, and shipped as an official Svelte CLI add-on (`npx sv add better-auth`). | **No** |
| **Auth.js** (`@auth/sveltekit`) | Security-only maintenance mode; still widely installed. | **No** |
| **Lucia** | **Deprecated March 2025**; the project is now a "build your own auth" learning resource. SvelteKit's own docs issue tracks removing it from the auth guide. | No |

Better Auth's SvelteKit integration requires mounting its handler in **`hooks.server.ts`**, plus a database adapter (Drizzle/Prisma/Kysely) that owns its own user schema. Auth.js has the same shape.

**This app has no server runtime.** `svelte/vite.config.ts:38` uses `adapter-static` with `fallback: 'index.html'`; `src/routes/+layout.ts:12,16` sets `ssr = false` and `prerender = false`; there is **no `hooks.server.ts`, no `+page.server.ts`, no `+server.ts`** anywhere in `src/routes/**`. FastAPI serves the built SPA (`api/app.py:433-434`), and `Dockerfile:32` states the posture: *"Node appears only as a build stage; nothing at runtime executes JavaScript."*

Adopting Better Auth therefore means reintroducing `adapter-node` (reversing commit `fd82e8c`), running a Node process beside uvicorn, giving Better Auth its own user database, and then still writing FastAPI-side validation — because FastAPI is the resource server and must authorize every request regardless. **Two runtimes, two user stores, two places to get auth wrong.**

**What the frontend gets instead:** an `authStore` rune (`$state`, ~40 lines) hydrated from `GET /api/v1/auth/me`, and one `openapi-fetch` `.use()` middleware in the existing 10-line `lib/api/client.ts` that turns a 401 into a redirect. That is the entire client-side auth surface, because the session lives in an HttpOnly cookie the browser attaches automatically — there is no token for JavaScript to manage, which is the same property that makes §2.4's Web Worker and `<a download>` paths work.

This is not a downgrade forced by an unusual setup. **When the backend is not Node, auth belongs to the resource server**; a JS auth library would be duplicating a responsibility FastAPI cannot delegate. The client-only-SPA + separate-API-owns-auth shape is a documented, standard SvelteKit pattern.

### 2.6 The FastAPI side: use the framework's own security primitives

Authentication is entirely FastAPI's job. Two separate questions follow, and they have different answers.

**(a) Should a third-party FastAPI auth package own it?** The candidates:

| Package | 2026 status | Fit |
|---|---|---|
| `fastapi-users` | **actively released** (15.0.5, Mar 2026); maintenance mode = no new features. Does opaque cookie sessions via `DatabaseStrategy` + `CookieTransport`. | **Close call, decided against** — §2.2 |
| **AuthX** (`yezz123/authx`) | actively maintained, ~1.2k stars, Python 3.9+, Pydantic 2 | **No** — see below |

AuthX is the strongest actively-maintained candidate and deserves a real answer rather than a dismissal. It is a **JWT toolkit**: access/refresh tokens, multiple token locations, token freshness, a blocklist, and a scope policy engine. Three things make it the wrong tool here:

1. **It is JWT-shaped, and §2.3 chose opaque sessions deliberately.** Adopting AuthX means adopting the token model this design rejected for a single-API deployment.
2. **Its revocation story is a blocklist, which needs a store** — `authx-extra` supplies a Redis session store and cache. That is a new service, which D1 exists to avoid. Opaque sessions revoke with a `DELETE` on a table already open.
3. **It does not cover the parts that are actually work.** Password hashing, the user/invite schema, invite redemption, verified-email account linking (§4.7), the admin surface — all still hand-written. AuthX would replace `sessions.py` (~150 lines) with JWT plumbing plus a blocklist plus Redis. Net negative.

Keep Authlib for the OAuth/OIDC protocol work and write the session layer. Revisit if the announced `fastapi-users` successor ships with a first-class opaque-session model and no store requirement.

**(b) Which FastAPI primitives should the hand-written layer use?** This one has a clear, framework-native answer that is easy to skip: **`fastapi.security`**, which is part of FastAPI itself rather than a plugin. Declare the session cookie as a real security scheme:

```python
from fastapi.security import APIKeyCookie

# auto_error=False: FastAPI 0.141 would otherwise raise a bare HTTPException,
# and this API's error contract is RFC 9457 problem+json (api/errors.py).
# The name comes from settings: "__Host-ghsci_session" in production, plain in dev (§4.2).
session_cookie = APIKeyCookie(name="ghsci_session", auto_error=False)
```

`require_session` then takes `token: str | None = Depends(session_cookie)` and raises `AuthRequiredError` itself. What this buys, none of which a hand-rolled `request.cookies.get(...)` gives you:

- **`openapi.json` gains `securitySchemes`** — `{"type": "apiKey", "in": "cookie", "name": "ghsci_session"}` — and every protected operation gains `security`, automatically. Today all 50 paths declare none. Without this the generated `schema.d.ts` and Swagger both keep claiming the API is unauthenticated, and `npm run generate:api` propagates that lie into the typed client.
- **Swagger UI renders an Authorize control**, so `enable_docs=true` on a dev box stays usable.
- The `auto_error=False` variant is the idiomatic way to express optional authentication if any endpoint ever needs it.

For reference, FastAPI 0.141's `auto_error=True` path raises **401** with a `WWW-Authenticate: APIKey` challenge (`fastapi/security/api_key.py:31-43`) — the historically-reported 403 is fixed. We still use `auto_error=False`, only so the body is problem+json like every other error in this API.

**Why not Starlette's built-in `SessionMiddleware`.** It is a *client-side* session: the data lives in the cookie, signed with `itsdangerous`. That means a ~4 KB ceiling, no server-side revocation (a stolen cookie is valid until it expires), and re-signing on every request whether or not the session was touched. It solves a different problem. **`FastSession`** and similar packages do provide server-side sessions but default to an in-memory store, which this deployment cannot use: `deploy/deploy.sh` ships an immutable release and flips a symlink on every push to `main`, so an in-memory store logs every user out on every deploy. Sessions must be durable, which means a table.

### 2.7 "Don't roll your own auth" — where this design stands

That rule is real and this design partly touches it, so it deserves a direct answer rather than an assertion.

**What is *not* rolled — no custom cryptography and no custom protocol:**

| Concern | Provided by |
|---|---|
| Password hashing | `argon2-cffi` (the reference Argon2 binding) at OWASP's published web-app profile |
| OAuth 2.0 / OIDC, PKCE, `state`, discovery, ID-token validation | Authlib |
| MAC and digest | stdlib `hmac` / `hashlib`, compared with `secrets.compare_digest` |
| Entropy | `secrets.token_urlsafe` |
| Cookie scheme + OpenAPI declaration | `fastapi.security.APIKeyCookie` (§2.6) |
| Cookie flags, CSRF posture, session-fixation rule, 404-not-403 | OWASP cheat sheets, followed rather than re-derived |

**What *is* written here:** session issue/lookup/expiry, the user and invite tables, invite redemption, and the account-linking rules. That is application logic over a database — the same category as any other repository in this codebase — not cryptography.

**The framing that makes this a real decision, not a rationalisation:** in Django this layer *is* the framework (`contrib.auth` + `contrib.sessions`, opaque session id in a cookie, server-side store — the most-deployed Python auth in existence). Rails and Laravel ship the same shape. **FastAPI ships no equivalent**, so on this stack somebody writes it: you, or a package.

Of the 2026 packages, **one does match the model** — `fastapi-users` with `DatabaseStrategy` + `CookieTransport` — and §2.2 records why it is still declined here, along with the condition that would reverse that. The others do not: AuthX is JWT plus a Redis blocklist, `FastSession` is in-memory and would log everyone out on each deploy, and Starlette's `SessionMiddleware` is a signed client-side cookie with no revocation. **So the honest statement is not "nothing fits" — it is "one fits, and it was weighed and declined on three specific costs."**

The published guidance on when custom authentication is defensible names three conditions — a custom user model, data-sovereignty/compliance constraints, and requirements a vendor cannot meet. **All three hold**: ownership spans `auth.sqlite` and the DuckDB `projects` tier with no FK between them; the data is on-premises academic research data under GDPR; and the invite-only, no-SMTP, single-process, strict-CSP constraints are not something a hosted IdP accommodates.

**The honest cost, with evidence.** Hand-written auth has a defect surface, and this document is the proof: a single structured review pass against OWASP found **five** security defects in an earlier draft — no server secret at all despite claiming a signed `state`; `ip_hash` as a reversible bare hash; no session rotation on privilege change; no login timing equalisation; and rate limiting demoted to an operations footnote. Every one is now fixed (§4.8), but a package would have shipped them correct on day one.

Three things keep that cost bounded, and they are commitments, not hopes:

1. **The surface is small and enumerable** — ~600 lines across the `auth/` files listed in §9.1 (the growth over the original ~350 is the review-driven TOTP lifecycle and the durable OAuth transaction store), each file with a single responsibility.
2. **Each control has a named test** (§11) — session rotation, HMAC-not-hash, startup-fails-without-secret, rate-limit backoff, dummy-verify timing. A control without a test is not implemented.
3. **The repo already mandates adversarial review** before merge (`CLAUDE.md`, implementation posture 4). Auth is exactly the change class that exists for. Treat the OWASP Authentication and Session Management cheat sheets as the review checklist.

**When to stop hand-writing it.** Switch to a self-hosted IdP (Keycloak, Zitadel, Authentik — §2.1) the moment any of these becomes true, and note the design does not block it since all three speak OIDC and `auth/oauth.py` already consumes OIDC:

- eduGAIN / Shibboleth / SAML federation is required for university SSO;
- more than one relying application needs the same accounts;
- the deployment stops being a single trusted institution.

**MFA is deliberately *not* on that list.** TOTP via `pyotp` or passkeys via `py_webauthn` are additive changes to `auth/` — a second factor checked after the password verify, plus a credentials table. That is a normal feature, not a reason to adopt a second service, and it is one of the few places where owning the code is genuinely cheaper than depending on a package (§2.2, cost 4).

**Verdict: conformant, with one accepted risk.** Every primitive is standard and nothing is invented. The session layer is written because FastAPI has no `contrib.sessions` and no 2026 package fits the constraints — which is a defensible reason, not an absent one. The risk is real and is bounded by the three commitments above.

---

## 3. Decisions

| # | Decision | Rationale |
|---|---|---|
| **D1** | **One identity database, in its own SQLite file** — `data/auth.sqlite`. Not a new server, and not tables bolted onto the control plane. | SQLite is the right engine (WAL gives concurrent readers a snapshot independent of the writer, which is exactly what a per-request session lookup needs; DuckDB is one-process-exclusive). A **separate file** rather than `global.sqlite` buys three things, each of which would otherwise be a documented special case: (1) `deploy/reset-db.sh:96-99` removes `global.sqlite` — identity inside it means a data reset deletes every account; a separate file survives *by construction*; (2) `storage/sqlite/transaction.py:40` locks **per connection**, so sharing the control plane would queue session reads behind `create_workflow`'s `BEGIN IMMEDIATE` (`routes/workflow.py:512`) — its own file removes the contention rather than working around it; (3) credentials get their own file permissions (`chmod 600`) and their own backup and retention policy, separate from the run ledger. |
| **D2** | **Opaque server-side sessions** in an HttpOnly cookie, not JWT | §2.3. |
| **D3** | **Authlib (≥1.7.2) + argon2-cffi + pyotp + cryptography**; not `fastapi-users`, not an IdP server | §2.1–2.2. Four new dependencies; `httpx` and `pydantic[email]` already present. `cryptography` is a direct declaration because `auth/totp.py` imports it (AEAD), independent of Authlib's transitive install. |
| **D4** | **Server-side redirect OAuth**, started from a link, not a client-side IdP SDK | Keeps the strict CSP untouched (§4.4); no third-party JS in a map app; provider tokens never reach the browser; password and social login converge on one session cookie. |
| **D5** | **`projects.owner_id` is the authorization model**; one `Depends` gate; no read access ⇒ **404, not 403** | R3. No ACL table — additive later if sharing is ever wanted. This also drops `16_SECURITY_AND_DEPLOYMENT.md`'s reserved `acl_json`, which was never added to SQL. |
| **D6** | **Admins get no implicit access to others' projects** | Keeps "exactly one owner" exceptionless, makes `workflow.created_by == project.owner_id` a true invariant (which makes §6.2 free), and is the right default for research data. Support path is ownership **transfer**, not impersonation. |
| **D7** | **Argon2id**, m=47104 KiB / t=1 / p=1 | OWASP top recommendation, standard web-application profile. |
| **D8** | **The API stays single-worker.** Multi-worker is deferred, not designed around | §8. Nothing in this design makes it harder later. |
| **D9** | **Tristate operating mode with an explicit, latched activation** — `disabled` / `bootstrap` / `enforced`, cut over only by `python -m ghsci.auth.activate`, guarded by a restore-proof filesystem sentinel | §4.0. A boolean `enabled` has undefined semantics while routers carry auth dependencies, and — worse — permits disabling authentication after private multi-user data exists. The sentinel makes that impossible by accident. |
| **D10** | **Administrators require TOTP** (in-app, `pyotp`), with a `pending_mfa` session state between primary authentication and TOTP verification | §4.9. Password-only admin login is below current practice for an internet-facing admin surface (OWASP MFA guidance). In-app TOTP keeps the deployment self-hostable — no VPN or institutional-tenant dependency. |
| **D11** | **Ownership transfer is a durable, resumable operation that includes referenced uploads**, refused while a workflow is active | §6.5. Transferring only `owner_id` would leave the project referencing files under the previous owner's upload root — either broken or an indirect path into another user's storage. |

---

## 4. Authentication

### 4.0 Operating modes, activation and the cutover latch

`GHSCI_AUTH__MODE` is a tristate, not a boolean — because once routers carry auth dependencies, "auth disabled" needs *defined* semantics, and because the cutover to multi-user must be irreversible by accident:

| Mode | Auth routes | Project APIs | Admin operations | Sentinel absent | Sentinel present |
|---|---|---|---|---|---|
| `disabled` | unmounted | legacy shared access | CLI only | starts | **refuses** |
| `bootstrap` | mounted | **503 Service Unavailable**, reads and writes | authenticated bootstrap/admin only | starts | **refuses** |
| `enforced` | mounted | authenticated + owner-scoped | authenticated admin (TOTP-confirmed) | **refuses** | starts |

The startup check is **symmetric** — `enforced` without the sentinel refuses just as `disabled` with it does — so an operator cannot reach enforcement by editing an env var and skipping the activation validations. A unit test covers all six combinations.

**`disabled` answers its own machine only.** Its admin gate (`require_admin_gate`) passes every caller, so the `/system` surface — factory reset included — is open to whoever is let in. Two layers decide who that is (plan SEC-1, `tests/unit/api/test_unauthenticated_exposure.py`): the §4.3 `Origin`/`Sec-Fetch-Site` check runs in every mode, and in `disabled` a request whose client address is not loopback is refused with `403 unauthenticated_network_access_refused` unless `auth.allow_unauthenticated_network_access` is set (`api/network_guard.py`). `bootstrap` and `enforced` skip the second layer: their routes carry real session gates, and remote administrators must keep reaching them.

**`bootstrap` is not legacy mode.** It exists for exactly one purpose: the cutover maintenance window. Project APIs return 503 for reads *and* writes, so no project can be created with a NULL owner, nothing can be edited while adoption runs, and no upload or workflow can happen unattributed. The bootstrap CLI and the admin identity surfaces are the only things that work. `require_admin` demands a real, TOTP-confirmed administrator in **every** mode — an admin endpoint is never bypassed.

**The latch is two markers, and the filesystem one is authoritative.** Activation writes an external sentinel **outside `data_dir`, outside every reset target, and outside database backups** — `/opt/ghsci/.auth-enforced` on the production layout — owned by the service account, not writable by web or worker processes. A mirrored row in `auth_meta` exists for diagnostics. Rules:

- `disabled`/`bootstrap` refuse to start if **either** marker indicates activation.
- `enforced` requires the external sentinel.
- Sentinel present but `auth_meta` marker absent (the post-restore-of-an-old-backup shape) → **fail closed** with a repair instruction; the supported restore command re-mirrors the marker and bumps the session generation (§12).
- Restore and reset operations never remove the sentinel; `deploy/switch.sh` reads the sentinel, not the database.

Restoring a pre-activation `auth.sqlite` backup therefore can never silently reopen shared unauthenticated access — which is the property "irreversible" actually requires, and which a database-only marker does not have.

**Activation is an explicit offline command, not a first-boot side effect:**

```bash
python -m ghsci.auth.activate \
  --expected-release-manifest <sha256> \
  --ownership-snapshot <path> \
  --backup <path>
```

A partially failed first boot must not be able to latch the deployment, and "check the API is stopped" alone is a time-of-check/time-of-use race. The command closes it by reusing the storage tier's existing cross-process mechanism, `storage/lifecycle_lock.py` — the API holds a shared `flock` for its whole lifespan; offline operations take it exclusively:

1. Enable the admission barrier; drain; stop the API.
2. `LifecycleLock.acquire_exclusive()` — held until activation completes. If the API is still running, this blocks/fails; no race.
3. Verify no active per-project worker leases (not merely no `running` workflow rows).
4. Validate: release manifest matches `--expected-release-manifest`; zero `owner_id IS NULL` projects; **every `owner_id` resolves to an existing identity**; at least one active, TOTP-confirmed administrator exists; the uploads migration (§6.1a) reports complete; the `--backup` file verifies.
5. Write the sentinel and the `auth_meta` mirror; `fsync` the file **and its containing directory**; release the lock.

`deploy/release.sh` stamps each release manifest with `supports_auth_enforcement=true` from phase 6 on; once the sentinel exists, `deploy/switch.sh` refuses to activate a release whose manifest lacks it. Emergency rollback therefore means rolling to another auth-capable release — or putting nginx in deny-all first — never "turn auth off" (§12).

**Canonical OpenAPI under conditional mounting.** Because auth routes are unmounted in `disabled` and a real `enforced` app requires the sentinel, secrets, TOTP keys and an identity store, the published schema comes from a dedicated **documentation app factory**: it builds the canonical `enforced` route surface against a temporary sentinel and a temporary identity database, with deterministic non-production secrets, performs no persistent writes, and cannot read production environment credentials. `make dump-openapi` (and therefore `npm run generate:api`) always uses it, independent of the developer's environment. Tests pin all three surfaces: `disabled` (auth routes absent), `bootstrap` (auth routes present, project routes 503 at runtime), canonical `enforced` (the complete published schema, cookie security scheme included, with 401/429/503 documented on the auth operations).

### 4.1 Where it attaches — and the blocker to avoid

**Do not use `FastAPI(dependencies=[Depends(require_session)])`.** It locks everyone out permanently.

The SPA is not a Starlette `Mount`. `app.frontend()` builds a `_FrontendRouteGroup` **constructed with the router's dependency list** (verified at `.venv/…/fastapi/routing.py:2706`):

```python
self._frontend_routes = _FrontendRouteGroup(
    dependencies=self.dependencies,
    dependency_overrides_provider=self.dependency_overrides_provider,
)
```

and solves them on every match (`routing.py:2192`). So an app-wide auth dependency gates `GET /` — the SPA shell itself — plus `/favicon.svg` and every non-hashed asset. `/login` becomes unreachable, with no recovery but a redeploy.

**Correct:** `dependencies=[Depends(require_session)]` on the protected `app.include_router(...)` calls — 19 today at `api/app.py:381-399`, of which 18 are protected (all but `health_router`) — plus the new `admin_router`, omitting the new `auth_router`.

**Ordering fix, same change:** move `require_shared_maintenance_lease` out of `FastAPI(dependencies=…)` (`app.py:240`) into the same per-router lists, ordered `[require_session, require_shared_maintenance_lease]`. FastAPI merges app-router deps first (`routing.py:2930-2945`), so leaving it there means an unauthenticated mutating request **takes a shared maintenance lease before receiving its 401**. Moving it also stops that dependency being solved on every static-asset request.

**Enforcement:** the §5.1a route-policy registry and its structural test — every `/api/v1/` route must carry a policy class consistent with its attached dependencies, and the `public` class is a closed, reviewed list. A new router that forgets auth fails CI on a missing registry entry; one that misdeclares fails on the dependency-conflict check.

> `/openapi.json`, `/docs`, `/redoc` register via `Starlette.add_route`, not `add_api_route`, so router dependencies do not reach them either way. `enable_docs=False` in production already covers them.

### 4.2 Session mechanics, and what they must not touch

- 256-bit id from `secrets.token_urlsafe(32)`; **SHA-256 stored**, raw value only ever in the cookie.
- Cookie: `HttpOnly`, `Secure` (settable — Safari historically rejects `Secure` on `http://localhost`, and dev is `http://localhost:5180` proxying `/api`), `SameSite=Lax`, **no `Domain`** (host-only is correct for both the Vite-proxied dev origin and production), `Path=/`.
- **`SameSite=Lax`, not `Strict`** — `Strict` is not sent on the cross-site redirect back from Google/GitHub, so the post-login navigation renders as logged-out. `Lax` is also what makes `<a download>` exports work.
- **Production names the cookie `__Host-ghsci_session`.** The `__Host-` prefix makes the *browser itself* refuse the cookie unless `Secure`, `Path=/` and no `Domain` all hold — user-agent enforcement of the flags above, free, and the current best-practice default. Dev keeps a plain name via the `cookie_name` setting: `__Host-` requires `Secure`, which `http://localhost` cannot carry.
- **TTL defaults: `session_idle_ttl_s` 7 days, `session_absolute_ttl_s` 30 days**, both settable. Long enough that a weekly-use research tool does not nag; bounded so a stolen cookie has a hard ceiling regardless of activity. The idle clock advances via the coarse ≥15 min refresh below. **Administrator sessions are shorter — idle 12 h, absolute 7 d** — and sensitive admin mutations additionally require *recent* authentication (§4.9).
- **Sessions carry a state and a generation.** `state` is `active` or `pending_mfa` (§4.9 — issued to an administrator between primary authentication and TOTP verification; reaches only the MFA-challenge endpoints). `generation` is compared against the store-wide auth generation in `auth_meta`; the supported backup-restore command bumps it, so a restore invalidates every session that predates it (§12).

**Resolution rule, so every implementer writes the same one:** SHA-256 the cookie value → one primary-key lookup → reject if `revoked_at` is set, `expires_at` or `absolute_expires_at` is past, the session `generation` is stale, or the joined user's `status != 'active'` — all failures with the same 401 problem. A `pending_mfa` session resolves, but only the `mfa_challenge` and `session_any` route classes accept it (§5.1a). A disabled account therefore dies at its next request even if §12's revoke-on-disable were forgotten, and a disabled account's *login* attempt pays the same dummy-verify cost and returns the same generic 401 as a wrong password (§4.8).

**Session reads do NOT go through `DbExecutionGate`.** The gate bounds **DuckDB**, which `_GLOBAL_LOCK` serializes process-wide. Routing auth through it would:

- consume one of `db_max_pending_requests=16` slots per request *before* the handler's own `gate.run(...)`, roughly halving effective capacity and doubling the 503 rate testers already report (`TESTING.md:61-63`);
- couple authentication to DuckDB liveness — a wedged DuckDB would turn every request into `503 db_unavailable`, including `/api/v1/auth/logout`, precisely when it is needed;
- violate the gate's documented single-acquisition contract (`api/db_gate.py:73-76`).

**Auth reads go to `data/auth.sqlite`, its own file and its own connections** (D1). This is why the split matters operationally rather than aesthetically: `SqliteControlPlane` opens exactly one connection (`storage/sqlite/backend.py:60`) and `storage/sqlite/transaction.py:40` locks **per connection** — so route handlers, gate worker threads and the workflow dispatch thread all contend on one `RLock`, held for the whole `BEGIN IMMEDIATE` body of e.g. `create_workflow`. Had identity shared that file, every session lookup would queue behind workflow transactions. With a separate file the contention does not exist.

**The auth store does *not* mirror the control plane's single-connection shape.** One shared connection would forfeit WAL's independent-reader snapshots and let a read accidentally join another thread's open transaction. `auth_store.py` owns a **bounded pool**: one dedicated connection for migrations and bootstrap at startup, plus up to 4 short-lived pooled connections with a 5 s checkout timeout, each opened via `storage/sqlite/connection.open_connection` (WAL + `busy_timeout` already set there) with `PRAGMA foreign_keys=ON` added, closed at lifespan shutdown. Writes use `BEGIN IMMEDIATE`. Pool exhaustion or database failure surfaces as **503 `auth_unavailable`**, never as a misleading 401 — an operator must be able to tell "the identity store is down" from "wrong password". The file is pre-created `chmod 600` with ownership verified before first use (WAL/SHM companions inherit the mode).

**`require_session` is a plain `def`, not `async def`.** FastAPI runs sync dependencies in a threadpool automatically — off the event loop, zero custom code. (`test_no_sync_db_on_loop.py` would not catch a mistake here: its `_DB_ATTR_ROOTS` names only DuckDB entrypoints. Extend it to cover the new repo.)

**No `last_seen_at` write per request.** Not for lock contention — the separate file removed that — but because a write per request turns every page view into a WAL append and a `fsync`-class cost on a table that is otherwise read-only in the hot path. Absolute expiry + a **coarse** idle refresh: rewrite `expires_at` only if >15 min has elapsed. Auth writes then stay at roughly login frequency.

**No session cache, deliberately.** The obvious optimisation is an in-process TTL cache of session-id → user. Skip it: the lookup is a single primary-key hit on a table with one row per active session (tens, not millions), on a WAL-mode connection with no writer contention — microseconds, against request handling measured in milliseconds and dominated by DuckDB. A cache would add a staleness window on revocation, which is the one property §2.3 chose opaque sessions *for*. Revisit only with a measurement showing the lookup on the profile.

**Argon2 also must not run on the loop.** m=47104 KiB / t=1 is ~50–100 ms CPU and 46 MiB RAM per hash. Login / invite-accept / change-password handlers are plain `def` too (house-consistent — `routes/workflow.py:381` is already sync `def`).

### 4.3 CSRF, CORS

Same-origin SPA + `SameSite=Lax` (which blocks cross-site POST cookie attachment outright) + a strict `Origin` / `Sec-Fetch-Site` check on mutating methods. **No double-submit token** — it would add a cookie, a header (which would then need adding to `_ALLOW_HEADERS`) and a rotation story, against a threat `SameSite=Lax` already closes on every browser this deployment supports.

The check's exact semantics, so the §11 matrix has one source of truth: reject a mutating request when `Sec-Fetch-Site` is present and not `same-origin`/`none`; otherwise reject when `Origin` is present and differs from the deployment's own origin (`public_base_url` when set, else the request `Host`); a request carrying neither header (curl, tests, server-side clients) passes — CSRF is a browser attack, and every browser this deployment supports sends `Sec-Fetch-Site`.

It is installed in **every** mode, `disabled` included. With no cookie to ride on, a cross-site request in `disabled` needs no session at all, so that is where the check matters most: before it, a page on any site could POST the reset phrase to `localhost`. In `disabled` the comparison is always against the request `Host` — `public_base_url` is dormant and unvalidated there. Browsers send `Sec-Fetch-Site` only to trustworthy origins (HTTPS or localhost), so a plain-HTTP LAN address is judged by `Origin` alone.

One residual is named rather than hidden: `SameSite=Lax` still sends the cookie on cross-site **top-level GET navigations**, and §8.3 documents GET routes that write (the indicator-catalog sync on the SPA's polling endpoint, the layers-manifest build at `layers_service.materialized_manifest`). A hostile page can trigger those writes by navigating to them. Accepted: they are server-derived cache refreshes carrying no attacker-controlled data — byte-identical to what any legitimate poll performs — and every request that changes *user* state uses a mutating method, which the `Origin`/`Sec-Fetch-Site` check covers. Say this in a comment where the check lives, so the next GET-that-writes route gets asked the question.

**Bearer tokens (§4.10) change none of this.** A bearer header is not ambient: a page on another site cannot read a token to send, and cannot add an `Authorization` header to a cross-site request without a CORS preflight, which `allow_origins = []` refuses. So the `Origin` / `Sec-Fetch-Site` check stays exactly as it is and applies to token requests too (a script sends neither header and passes; a cross-site page is refused either way), and a request carrying **both** a token and the session cookie is refused with `400 ambiguous_credentials` by every gate, whichever of the two is valid. Refusing is the unambiguous choice: acting on the cookie would put a token request under the browser's rules, and acting on the token would need the CSRF layer to make an exception for requests a browser's ambient cookie still rides. Neither is needed, because a script never sends the cookie.

**Change neither CORS nor `_ALLOW_HEADERS`.** `allow_origins` defaults to `[]`, the SPA is same-origin, and CORS governs cross-origin only. Same-origin `fetch` sends cookies regardless of `allow_credentials`. Adding `Authorization` to `_ALLOW_HEADERS` (`app.py:170-194`) is misleading in a cookie design, and personal access tokens do not need it: they are for scripts, which CORS does not govern, and keeping it out is what keeps another origin's JavaScript from sending one. If a split-origin deployment ever happens, *that* is the moment to flip `allow_credentials` and pin an explicit origin list — and `tests/e2e/test_cors.py` should gain an assertion that `allow_credentials` and `"*"` are never both set.

### 4.4 OAuth without touching the CSP

The CSP ships hash-mode in a `<meta>` tag (`svelte/vite.config.ts:49-78`): `connect-src ['self','https://tiles.openfreemap.org']` (`:68`), `form-action ['self']` (`:72`), and **no `frame-src`** so it inherits `default-src 'none'` (`:55`). The e2e `cspGuard` fixture fails any test tripping a violation (`svelte/tests/e2e/fixtures.ts:53`).

| Mechanism | Result |
|---|---|
| `<a href="/api/v1/auth/oauth/google/start">` or `location.assign(...)` → 302 to Google | **Works, zero CSP change.** Top-level navigation is governed by no shipping directive (`navigate-to` was removed from CSP3 and never shipped). |
| `<form method="POST" action="…/start">` → 302 to Google | **Blocked.** Chrome and Firefox both apply `form-action` to the *redirect chain*, not just the initial request. |
| Google Identity Services / One Tap JS SDK | **Blocked.** Needs `script-src` + `frame-src` + `connect-src` edits, plus third-party JS in a map app. |
| Password login form | submit via `fetch` (covered by `connect-src 'self'`), **not** a native form submit |

**Rule: start OAuth with a link, never a form POST.**

**Derive `redirect_uri` from config, not the request.** `deploy/systemd/ghsci-api.service` runs uvicorn today with no explicit `--proxy-headers`/`--forwarded-allow-ips` — §4.8 adds them in phase 6 for rate limiting — but an OAuth `redirect_uri` must match the registered value byte-for-byte, and config beats header inference either way. Add `GHSCI_AUTH__PUBLIC_BASE_URL`; fail startup if OAuth is enabled and it is unset.

### 4.5 Bootstrap and invites

**First admin:** `python -m ghsci.auth.bootstrap --email <addr> [--adopt-unowned]`, run on the box against `/opt/ghsci/current/venv`. Reads `DeploymentConfig`, opens `data/auth.sqlite` **directly** — not through the running API, so no privileged endpoint exists to attack. (`--adopt-unowned` additionally opens the control plane and the maintenance backend, so it must not run while the API holds them; run bootstrap before starting the service, or stop it first.)

- If any `role='admin'` exists → prints "an admin already exists", exits 0. Idempotent, safe in a deploy script.
- Otherwise creates the admin **with no password** and prints a **one-time invite URL** — built from `public_base_url` when set, else printed as a path. The operator opens it and chooses password or Google/GitHub — the same flow everyone gets. No password on a command line, nothing in shell history, no default credential.
- `--adopt-unowned` assigns every `owner_id IS NULL` project to that admin, except the built-in example fixture, which stays unowned (§6.4).

Not an env var (a secret in a systemd unit) and not "first signup becomes admin" (a race between deploy and bootstrap).

**Invites:** admin `POST /api/v1/admin/invites {email, role, purpose}` → `secrets.token_urlsafe(32)`, **only its SHA-256 stored**, raw token returned **once**. **Delivery is a mode, and `manual` is the default:** the response carries the URL and the administrator passes it on themselves. Setting `GHSCI_MAIL__MODE=smtp` (plus transport, host, port and `from_address`) sends it over the standard library's `smtplib` — no ESP, no HTML, no new dependency. Either way the outcome is **persisted** on the invite row (`delivery_state`, `delivery_last_attempt_at`, `delivery_error`) so the console can say what happened rather than showing it once and forgetting; a failed send never costs the invite. **Resend rotates the token in place** (`POST /admin/invites/{id}/resend`, §9.4) — the raw token is unrecoverable, so re-sending the same link is impossible by construction. Invites carry a `purpose` — `invite` or `account_recovery` — so storage and the audit trail distinguish onboarding from recovery. Invites expire (7 d default) and are single-use (`accepted_at` set inside the same `atomic()` block that creates the user). One *pending* invite per address via a partial unique index over `WHERE accepted_at IS NULL AND revoked_at IS NULL` — the `revoked_at` column exists precisely so an **expired but unaccepted invite cannot block a replacement forever**: creating a new invite atomically revokes an expired pending one for the same address in the same transaction.

**The raw token never appears in a URL the server sees.** The invite URL is `https://<host>/invite#token=<raw>` — a **fragment**, which browsers do not send to the server, so it cannot reach nginx or uvicorn access logs. The SPA reads the fragment, immediately strips it with `history.replaceState`, and then talks to the API by POST only:

- `POST /api/v1/auth/invites/probe {token}` — rate-limited; returns `{email, role, expires_at, existing_account}` for the accept page and must not distinguish "expired" from "never existed" or "revoked". On success it also creates a **short-lived, single-use invite-flow record** and sets a random HttpOnly invite-flow cookie (only its HMAC stored) — this is how the invite association later reaches OAuth without a token in any URL (§4.6).
- `POST /api/v1/auth/invites/accept {token, password?}` — the password path.
- The OAuth path starts from a plain link; the start endpoint **consumes the invite-flow cookie** and carries only the `invite_id` inside the server-side OAuth transaction (§4.6a). The provider redirect contains nothing invite-related.

**Approving a group of emails — no link needed.** `POST /api/v1/admin/invites/approvals {emails, expires_in_days}` (admin, recent two-factor) creates one ordinary member invitation (`role=member`, `purpose=invite`) per address, sends no mail and discards the raw token. Each colleague then signs in with Google or GitHub under that address, and the callback redeems the invitation by verified email (§4.7). At most 100 addresses per request, each charged as one mint against the shared invite budget; `expires_in_days` is 1–30 (default 30) and never beyond `auth.invite_max_lifetime_s`, the ceiling on how long an unanswered credential may live — an approval that lapses is renewed by approving the address again. A live admin or account-recovery invitation for an address is left untouched and reported as conflicting; neither kind is ever redeemed by address alone. Someone with neither provider creates their own account (next paragraph), or gets a link through the existing Resend action on their row.

**Create account — an approved address with email and password.** When mail is configured (`mail.mode=smtp` and `auth.public_base_url` set, since the mailed link must be absolute), the login page offers **Create account**: `POST /api/v1/auth/signup {email, password}` answers one `202` for every address (only a weak password is a `400`, checked before anything is counted or looked up, and the password is hashed whatever the address). The handler only counts the request, hashes the password and schedules a background task; the task looks the address up, writes whatever the address calls for and sends the mail, so no database write or mail is on the response path. An address with a live member approval and no account gets a pending sign-up row (`auth_pending_signup`: the password hash, the SHA-256 of a fresh token, the approval it will redeem, 24 h lifetime; several links per address can be live at once and none is ever evicted, so a request typed by someone else does not kill the colleague's link) and a confirmation email at `/signup/confirm#token=<raw>`; any other unknown address becomes an ordinary access request (no note); an active existing account is mailed "You already have a GHSCI account" with a link to the sign-in page, under the same per-address limits, and nothing about it changes; a disabled account gets nothing. The confirmation page asks again for the password chosen at sign-up ("Enter the password you chose") and POSTs only when the colleague presses **Confirm my account** — mail link scanners open links — and `POST /api/v1/auth/signup/confirm {token, password}` checks the password against the pending row's hash (an unknown, used or expired link is refused before any Argon2 work: the token is 256-bit random, so there is nothing to hide, and junk tokens must not hold the Argon2 permits), then creates the member (the Argon2 check runs outside the write transaction; the transaction re-reads the row, so a link used meanwhile still fails), redeems **that** approval (a revoked-and-reissued approval is another row, so an older link fails), consumes the row — and the address's other live rows, so a confirm uses one link and cancels the rest — and signs in, in one transaction. Both the request and the confirm apply `allowed_email_domains` like OAuth: outside it, the request is an access request and the link is refused. Every refusal is one `404 signup_link_invalid`; a wrong password is the same `404` and does **not** consume the link, so the colleague can retry, and a link takes 5 wrong passwords before it backs off with `429` (failure count keyed by the token hash, kept only for live links, so junk tokens cannot flush it). Asking for the password again is the owner's decision (2026-12-18): without it, anyone who knows an approved address could sign up with a password of their choosing and wait for the colleague to confirm an account the attacker can sign in to.

**Changed stance, recorded (owner's decision, 2026-12-18).** This document used to rule out "an unauthenticated email-sending primitive keyed on an attacker-supplied address". Create account is one, and the owner chose it over a password-only sign-up that would let anyone who knows an approved address claim it. It is bounded: mail goes only to an address with a live member approval (`role=member`, `purpose=invite`, unaccepted, unrevoked, unexpired) or with an active account; every request is charged once, whatever the address, to its own per-IP bucket (policy `signup`, `auth.signup_max_per_ip_per_hour`, 20 an hour, so a department behind one NAT address is not locked out after five tries; a weak-password `400` is not counted) and to the deployment-wide access-request ceiling shared with `POST /auth/access-requests` — the quota cannot tell an approved address from another; accepted cost: an unknown address typed into Create account still becomes an access request, so one IP can file up to 20 an hour this way instead of 5, bounded by that shared ceiling and the 500-row pending queue; confirmation emails are limited to 3 per hour per (address, client IP) (`auth.signup_max_per_address_per_hour`, so a stranger typing the address cannot spend the colleague's budget) and 20 per hour per address over every client (`auth.signup_max_per_address_all_sources_per_hour`); past either, the same `202` and no mail; and the address lookup, every database write (pending sign-up or access request) and the mail run in a background task after the response, so neither the response nor its timing says whether the address is approved, already has an account, or was queued. Residual risk: someone who knows the address of an approved colleague or of an existing account can make its owner receive up to 20 of these emails an hour, and can deny the colleague a new mail only by sustaining 20 requests an hour from at least 7 client IPs — links already mailed keep working, and the escape hatch is Google/GitHub sign-in by verified email or an invitation link from the administrator.

Browser history retains only `/invite` (fragment stripped), access logs only ever see POST bodies, and session ids and OAuth `state` never appear in URLs either. This removes the logs-are-the-weaker-store problem outright instead of accepting it.

**Forgotten password — a mailed link.** Changed stance (owner's decision, 2026-12-21): this document used to rule out a self-service reset. Where sign-up is on (the same mail and `auth.public_base_url` condition), the sign-in page links to `/reset-password`. `POST /api/v1/auth/password-reset {email}` answers one `202` for every address and does the lookup and the mail in a background task, as sign-up does. An active account is mailed `/reset-password#token=<raw>`, valid 1 hour; anything else gets nothing. `POST /api/v1/auth/password-reset/confirm {token, password}` sets the password, revokes every session, personal access token and live invitation to the address, and signs in. What a password check grants (a session, a new password, an access token) is written only if the account still has the password that was checked, so a sign-in racing the reset gets nothing. Every refused link is one `404 reset_link_invalid`; a password the policy refuses does not use the link up.

- **No table.** The token is `<user id>.<expiry>.<HMAC>` under a key derived from `auth.secret_key` for these links alone (the stored user-agent hash is an HMAC of text the client picks, so a shared key would let a reader of the database forge a link), and the HMAC covers the current password hash (`ghsci.auth.password_reset`). So a link works once, any password change ends every link still in a mailbox, and rotating the secret ends them all. Nothing is stored when a link is asked for, so a stranger who asks cannot cancel the owner's link or an administrator's invitation, as the one-live-invite rule would let them.
- **Administrators.** The new session is `pending_mfa`, so the mailbox alone is not enough. An administrator without a confirmed authenticator is mailed nothing: the reset would let the mailbox's holder enrol one. They need a recovery invitation.
- **Limits.** Both routes count in `public-auth` (per client address and deployment-wide). Reset mails to one address are capped, silently, by the two sign-up mail limits, counted apart from sign-up mails.
- **Accepted cost.** Anyone who controls a member's mailbox can take over the member's account, as with any service that resets by mail, and Google or GitHub sign-in by that address already allowed it. Someone who knows an address can make its owner receive up to 20 reset mails an hour. Someone who already knows the current password can end the owner's links by changing it again; a recovery invitation is the way out.

**Password recovery by an administrator is a re-invite.** An admin issues a fresh invite (`purpose: account_recovery`) to the user's address — delivered by mail when SMTP is configured, handed over otherwise; **accepting an invite whose email matches an existing account sets that account's password instead of creating a user** — same page, same token rules — then rotates the session and revokes all others (§4.8). (The OAuth affordances on that page simply link and log in per §4.7, redeeming the invite.) The invite's `role` is **ignored** for an existing account — role changes go through `PATCH /admin/users/{id}`, never through a token a user redeems. It is the way back in where mail is off, and for an administrator who lost the authenticator; the runbook line is in §12. Stated plainly for the threat model: **recovery deliberately trusts administrators** — whoever can mint invites can take over an account's password; that is the same trust the invite-only model already grants, and D6 keeps admins out of project *data* regardless.

### 4.6 Choosing password vs Google vs GitHub

One accept page, three affordances:

- **Password** — form posted via `fetch` → `POST /invites/accept {token, password}`. User created with `email` from the **invite**, not user input; `email_verified=1` (the admin vouched, and possession of the token proves delivery); session cookie set. For an existing account the same POST resets the password instead (§4.5).
- **Google / GitHub** — `<a href="/api/v1/auth/oauth/{provider}/start">`, a **link** per §4.4, shown only after the probe succeeded. The start endpoint **consumes the invite-flow cookie** (§4.5) and copies its `invite_id` into the OAuth transaction (§4.6a), so the callback knows this is an acceptance, not a login, and redeems it — with no invite material in any URL.

**The invariant that makes this safe: the account's email is always the invite's email.** A provider identity whose verified email differs is rejected — *"Sign in with the account for `x@y.z`, or accept with a password."* This closes the obvious attack: accepting someone else's invite with your own Google account.

### 4.6a OAuth transactions — durable, single-use, browser-bound

A signed `state` cookie alone is not reliably one-shot and handles concurrent tabs poorly, so each OAuth flow is a row in **`auth_oauth_transaction`**: `state_hash` (PK), `provider`, `browser_binding_hmac`, `pkce_verifier`, `oidc_nonce`, `invite_id?`, `next_path?`, `created_at`, `expires_at`, `consumed_at`. This is the RFC 9700 shape — transaction-specific PKCE and OIDC nonce, bound to the user agent.

**Start** (`GET /oauth/{provider}/start`, link-triggered): reject cross-site navigation via `Sec-Fetch-Site`; validate `next` as an application-relative path (reject absolute URLs, schemes, `//host`, encoded variants, and redirects back into the auth pages); create the transaction; set the **binding cookie** — a random 256-bit value whose HMAC is stored on the row; `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, short expiry (10 min), cleared on success and on terminal failure. Concurrent tabs: the latest transaction wins; an older tab's callback finds its row consumed and lands on `/login?error=restart`.

**Callback sequence — never hold a SQLite transaction open across provider I/O:**

1. Atomically validate and **consume** the transaction (match `state_hash`, provider, binding HMAC; check expiry; set `consumed_at`). Commit.
2. Exchange the authorization code over the network.
3. Validate the provider identity: PKCE S256 result; for Google the ID token's signature, issuer, audience, expiry, `nonce` and `email_verified`; for GitHub the `/user/emails` primary+verified rule (§4.7); provider mix-up protection (the row's `provider` must match the callback route).
4. Atomically link identity / redeem invite / create the session (§4.7 rules).
5. Clear the binding cookie. Provider access and ID tokens are discarded once identity is resolved — nothing provider-issued is stored.

If the exchange fails after step 1, the transaction stays consumed and the user restarts the flow — a retried login costs one click; a replayable transaction is an attack surface. Replay is rejected regardless of whether the earlier exchange succeeded.

### 4.7 Account linking, including GitHub's private/unverified emails

Implemented as a pure function in `auth/linking.py` so it is table-testable:

1. **`(provider, provider_account_id)` already linked → that user.** The provider subject id is the primary key of identity, **not** the email. Emails change; subject ids do not.
2. Otherwise obtain a **verified** email:
   - **Google** — the ID token's `email` with `email_verified == true`. Reject if false.
   - **GitHub** — `/user`'s `email` may be `null` (private) **or** unverified. **Do not trust it.** Call `GET /user/emails` with the `user:email` scope and take `primary == true && verified == true`. If none exists, **refuse to link and refuse to create**: *"GitHub has no verified primary email for this account; verify one on GitHub, or use a password."* Never fall back to `login@users.noreply.github.com`.
3. Look up by `email_normalized`:
   - **found** → link, log in. This satisfies "same email → same account", and is safe **only** because step 2 refused unverified addresses.
   - **not found** → a signup. Signup is invite-only: it needs a live invite whose email matches — the one the flow carries (a link), or failing that **a live member invitation for the verified email, whether or not the sign-in started from its link** (an *approval*, §4.5). Admin and account-recovery invitations still need the link: an approval never creates an administrator. An approval is looked up and redeemed in the same transaction, so that lookup — not a token generation — is what binds the redemption. Refusals: `invite_required` when the flow's own link is no longer usable and no approval applies; `not_approved` when there is no link and no approval (*"The account you chose isn't approved for this portal…"*). **Never auto-create.**
   - The failure redirect is `/login?error=<slug>`, plus `&provider=google|github` so the page can add provider advice (GitHub matches the primary verified email only). The attempted address never goes in the URL. Google's authorize request carries `prompt=select_account`, so someone already signed into a personal Gmail is asked which account to use.
4. `allowed_email_domains` setting so a stray Gmail account cannot consume an invite meant for `@unito.it`.
5. A user may link both providers and a password. **Removing the last authentication method is refused.**

v1 ships **no linking-management UI**: linking happens implicitly at OAuth sign-in (rule 3), there is no page to view or unlink methods, and the last-method refusal is enforced in the API, where it belongs. If unlink is ever needed it is an admin operation first, a settings page second.

Residual risk in "same email → same account" is a provider that lets an attacker verify an address they do not own. Google and GitHub both do real verification — which is why the provider list is a **closed allowlist enforced in the schema** (`CHECK (provider IN ('google','github'))`), not generic OIDC discovery.

### 4.8 Server secret, session rotation, timing, brute force

Five controls that are easy to leave out and expensive to retrofit.

**A server secret is required — nothing in the rest of this design provides one.** `GHSCI_AUTH__SECRET_KEY`, ≥32 bytes, **startup fails if mode ≠ `disabled` and it is unset or shorter**. Generated once (`python -c "import secrets;print(secrets.token_urlsafe(48))"`) into the systemd `EnvironmentFile`. It is used for exactly five things, all via stdlib `hmac` + `secrets.compare_digest` — no `itsdangerous`, no new dependency:

| Use | Why |
|---|---|
| HMAC for `auth_oauth_transaction.browser_binding_hmac` | binds each OAuth transaction to the browser that started it (§4.6a); the raw binding value lives only in the cookie, like a session id |
| HMAC for `auth_invite_flow.flow_hmac` | same shape for the probe→OAuth invite handoff (§4.5) |
| HMAC for `auth_session.ip_hash` | see below |
| HMAC for `auth_session.user_agent_hash` | see below |
| HMAC for `auth_personal_access_token.secret_hmac`, under a derived subkey | the at-rest form of a personal access token (§4.10): a copy of `auth.sqlite` alone verifies none |

(TOTP secrets are **not** under this key — they use the separate `GHSCI_AUTH__TOTP_ENCRYPTION_KEYS` ring, §4.9, so the two rotate independently.)

Rotating the secret invalidates in-flight OAuth flows (harmless — users retry) and makes existing `ip_hash`/`ua_hash` values incomparable (also harmless — they are diagnostics). It does **not** invalidate sessions, because session ids are random, not derived. It **does** end every personal access token (§4.10), whose stored MAC no longer matches — the kill switch for a leaked `auth.sqlite` plus secret, and a cost to every script, so say it in the runbook. Say so in the runbook so an operator is not afraid to rotate it.

**`ip_hash` and `user_agent_hash` must be HMAC, not a bare hash.** A plain SHA-256 of an IPv4 address is not pseudonymisation: the input space is 2³², exhaustively invertible on a GPU in seconds, so the "hash" is a reversible encoding of the address. User-agent strings are worse — a few thousand common values cover almost all traffic. Both columns therefore store `HMAC-SHA256(secret, value)`. Without the secret the values are useless to anyone who reads the file, which is the property the schema is claiming.

**Rotate the session id on every privilege change.** Issue a *new* session id and delete the old row on successful login, on invite acceptance, and on password change. Without this, an attacker who can set a cookie pre-authentication (session fixation) holds a valid session afterwards. This is an OWASP session-management requirement and it is three lines; forgetting it is the classic mistake in hand-rolled session code. `POST /auth/password` should additionally revoke **all other** sessions for that user and say so in the UI.

**Equalise login timing.** A login for an unknown email must still perform a dummy Argon2 verify against a fixed hash before returning. Otherwise unknown-email returns in microseconds and known-email pays 50–100 ms, which is a reliable user-enumeration oracle — and it defeats the point of the invite-only model, where knowing *who* has an account is itself information. Same treatment for `GET /auth/invites/{token}`: constant-ish response whether the token is unknown, expired or already accepted.

**Bound the password itself.** NFC-normalize the Unicode input **first**, then enforce: minimum **15 characters** (OWASP treats shorter password-only credentials as weak absent MFA; members have no MFA), maximum 128 bytes, checked before hashing — Argon2 pre-hashes its input through BLAKE2b, so an enormous password buys linear hash time ahead of the memory-hard pass; the request-body cap bounds that only loosely, the 128-byte cap closes it outright. No composition rules; paste and password managers must work. Additionally check the normalized password against a **vendored blocklist** of common/compromised passwords (NIST SP 800-63B requirement) — a top-100k list shipped as package data with provenance, licence, checksum and a documented update process; no new dependency and no network call. Enforced at invite-accept and change-password; named tests in §11.

**Bound Argon2 concurrency too.** Each verify costs ~46 MiB; forty concurrent verifications is ~1.8 GiB before rate limiting reacts. All hashing — including the dummy verify, which must be timing-indistinguishable — runs behind one `BoundedSemaphore` (2–4 permits, benchmarked on the production host) with an acquisition timeout that returns a generic 429/503 with `Retry-After`. **Rate-limit reservation happens before the hash**, so an attacker pays the bucket before making the server pay Argon2.

**Brute-force protection is a control, not an ops note.** No Redis exists and none is warranted here; an in-process token bucket is sufficient and standard for a single-worker deployment. Two buckets, both `threading.Lock`-guarded dicts with periodic eviction, applied to `POST /auth/login`, `POST /auth/invites/accept` and `GET /auth/invites/{token}`:

| Bucket | Key | Limit |
|---|---|---|
| Per-account | `email_normalized` | ~10 failures / 15 min, then exponential backoff |
| Per-source | client IP, an IPv6 one by its /64 | ~50 failures / 15 min, catches spraying across many accounts |

**Backoff, not lockout.** A hard account lockout hands any attacker a denial-of-service against a named user; delay-and-cap does not. Successful authentication clears the account bucket. Return `429` with `Retry-After` as an RFC 9457 problem, and never let the response distinguish "wrong password" from "no such account" (§4.8 timing, above).

State lives in process memory, so it resets on deploy. That is acceptable: deploys are infrequent and an attacker cannot trigger one. The maps are **bounded** — per-key expiry plus an LRU cap — because their keys (email strings, source IPs) are attacker-controlled and must not grow memory without limit. If this ever moves multi-worker (§8.3) the buckets move into `auth.sqlite` — a small table, not a new dependency.

**"Client IP" means the real client, which nginx must be told to forward — and forward honestly.** uvicorn sits behind nginx on `127.0.0.1` and `deploy/systemd/ghsci-api.service` passes no `--proxy-headers` — so `request.client.host` is `127.0.0.1` for **every** request, which would key the per-source bucket globally (one attacker's spray backs off everyone — a self-inflicted DoS) and make every `ip_hash` identical. Phase 1 adds `--proxy-headers --forwarded-allow-ips=127.0.0.1` to `ExecStart`, and nginx **overwrites** `X-Forwarded-For` with `$remote_addr` — never appends to a client-supplied chain — since nginx is the only trusted ingress. A spoofed `X-Forwarded-For` from outside must not be able to alter the derived client address (verified through real nginx in §11, not only an in-process client). Dev has no proxy and already sees the real address. Every per-source limit keys an IPv6 client on its /64 (`client_source`), since one host is routinely given a whole /64 and would otherwise get 2⁶⁴ fresh buckets; `ip_hash` keeps the full address (`client_address`). (`redirect_uri` still comes from config — §4.4 — byte-exact beats inference either way.)

### 4.9 Administrator TOTP — the complete lifecycle

Password-only login for an internet-facing administrator — who can disable users, reset credentials via re-invite, transfer ownership and factory-reset the application — is below current practice (OWASP MFA guidance). Administrators therefore carry a second factor, in-app so downstream self-hosters get it too (D10). Members are unaffected.

**The session state machine is the enforcement point, not UI flow.** Primary authentication for an admin — password *or* OAuth — issues a **`pending_mfa`** session. That session resolves (§4.2) but is accepted only by the `mfa_challenge` route class (TOTP enroll, verify, recovery-code redemption) and `session_any` (`/me`, so a page refresh mid-challenge can resume). TOTP verification **rotates** it into a full session (new id, old row deleted — the §4.8 fixation rule applies to this transition too). An administrator whose TOTP is not yet confirmed has **no administrator privileges**: `require_admin` demands a full session *and* a confirmed credential, in every operating mode.

- **Enrollment:** at first admin login (including the bootstrap flow, §4.5) the pending session may fetch a provisioning URI + QR; confirmation requires one valid code. Enrollment responses carry `Cache-Control: no-store` — as do all sensitive auth responses — and the secret, QR URI and recovery codes never appear in logs (named log-hygiene test, §11).
- **Secret storage:** TOTP secrets must be recoverable for verification, so they cannot be hashed. They are AEAD-encrypted (`cryptography`) under `GHSCI_AUTH__TOTP_ENCRYPTION_KEYS` — a **versioned key ring**: exactly one active write key, any number of readable historical keys, so key rotation is decrypt-with-old/encrypt-with-new on next use plus a documented re-encryption and retirement procedure. Deliberately **not** the session HMAC secret — rotating one must not affect the other. Each ciphertext is **bound to its row**: the user id and key version are the AES-GCM associated data, so a ciphertext copied into another user's row, or restored there from an old backup, does not open and the code is refused — without the binding, a write to one column was enough to make an attacker's own authenticator verify for an administrator. Ciphertexts sealed before binding (SEC-8) are re-sealed by the API's start (`TotpService.rewrap_unbound`), keeping confirmation and the replay guard; from then on an unbound ciphertext is refused.
- **Verification:** ±1 time-step clock-skew window; the accepted `last_used_time_step` is recorded **transactionally**, so the same code cannot be replayed inside its validity window; attempts are rate-limited through the §4.8 buckets.
- **Recovery codes:** issued at enrollment — ten codes of 128 random bits, shown as eight groups of four hex digits and accepted however they are typed (hyphens, spaces, case). Single-use, stored hashed like invite tokens (SHA-256, `hash_token`: at 128 bits no hash speed makes a guess feasible, and a slow hash such as Argon2 would only make each attempt cost the server), redemption revokes the used code atomically. The 64-bit codes issued before SEC-8 still redeem until the administrator enrolls again. Losing the *last* administrator's device is the break-glass procedure (§12): offline, on the box, documented — never an API path.
- **Transitions that revoke:** promotion to admin revokes existing sessions and forces enrollment at next login; demotion, disable, password change and account recovery revoke all sessions. Sensitive admin mutations — role/status changes, recovery invites and ownership transfer — additionally require **recent** MFA (a fresh TOTP verification within the configured ordinary window); ordinary read-only admin pages do not re-prompt. Every mutating `/system/*` operation uses the stricter `catastrophic_recent_mfa_window_s` window (10 min by default), and factory reset additionally validates the exact `DELETE EVERYTHING` acknowledgement at the API boundary.


### 4.10 Personal access tokens — scripts and notebooks

A browser session cannot be handed to a script: it lives in an `HttpOnly` cookie the person's browser holds, it is rotated at every privilege change, and an administrator's expires in 12 hours. So a script or a notebook calls the API with a **personal access token** instead, sent as `Authorization: Bearer ghsci_pat_…`. The SPA never holds one (§2.4).

**Shape.** `ghsci_pat_<public id>_<secret>`: a fixed prefix so secret scanners (GitHub's, gitleaks, trufflehog) recognise a token in a commit or a paste; a 12-character base62 public id (71 bits) that locates the row; a 43-character base62 secret (256 bits, `secrets.choice`). Base62 throughout, so the separators are unambiguous and a double click selects the whole token. The public id is not a secret: the token list shows `ghsci_pat_<public id>`, so a leaked token can be matched to the row to revoke.

**At rest.** `auth_personal_access_token` (§7), in `auth.sqlite` beside users and sessions, through the same `IdentityRepository` port. The row keeps `HMAC-SHA256(k, token)`, `k` a subkey of `GHSCI_AUTH__SECRET_KEY` (§4.8) — keyed where a session id is a bare SHA-256, because a token lives for months and is pasted into notebooks, so a copy of the file alone must verify nothing. The token itself is in the creation response and nowhere else, ever: not in the database, not in a log, not in an audit record (`test_personal_access_tokens.py` scans all three).

**Resolution rule** (`auth/tokens.py`): parse → one indexed read by public id, joined to its owner → `hmac.compare_digest` of the MAC → reject if revoked, expired, older than the store's auth generation (a restore ends every token, as it ends every session, §12), or owned by a user whose `status != 'active'`. Every rejection is one `401 invalid_credentials` with `WWW-Authenticate: Bearer error="invalid_token"`; the reason (`malformed`, `unknown`, `mismatch`, `revoked`, `expired`, `superseded`, `inactive`) goes to the audit trail only, with the token's id and its owner's when the public id named a real row — so a guess against a known token shows to its owner and the operator, not to the guesser.

**What a token may do: its user, narrowed by its scopes.**

| Scope | Reaches | Policy classes (§5.1a) it may hold |
|---|---|---|
| `projects:read` | every project read — configuration, results, layers, tiles, PMTiles, exports, reports, snapshots, workflow state — the owner's project list, and the indirect reads (workflow run, run diagnostics and incidents, incident) | `project_read`, `indirect_owner`, `authenticated` (the list) |
| `workflows:run` | `POST /projects/{id}/workflow-runs` and `POST /workflow-runs/{id}/cancel`, nothing else | `project_write`, `indirect_owner` |

The map is a **closed list** in `api/token_scopes.py`, keyed like the route-policy registry by `(method, path template)`, and resolved onto the app's route objects once at construction. An operation it does not name answers `403 token_not_accepted` to every token, so **a route added later is cookie-only until someone classifies it.** `tests/unit/api/test_route_policy_coverage.py` holds the map to the registry, once per credential: no `public`, `optional_session`, `session_any`, `mfa_challenge`, `admin*` or `system*` class, nothing under `/auth`, `/admin` or `/system`, `projects:read` for `GET`s only, `workflows:run` pinned whole, and every project read either granted or in the reviewed `COOKIE_ONLY_PROJECT_READS` — the GTFS settings helpers, which fetch from third parties on the caller's behalf. A scope a token holds that its operation does not need is `403 insufficient_scope`, with `context.required_scope` and the RFC 6750 challenge.

**Enforced in the dependency layer, not per route.** `require_session` is the one gate that resolves a token, and only for an operation the map grants. Every other session gate (`current_user`, `current_identity_any`, `current_identity_pending`, `require_admin` and its variants) authenticates a bearer header and then refuses it with `token_not_accepted` — so a token can never create, list or revoke tokens, change a password, enrol or verify TOTP, read `/me`, or touch administration, whatever a route's own code says. The optional gate (logout, and the session login and invite acceptance rotate) and the public routes ignore the header: they authenticate no one. A token acts as its user with no more than the user has: ownership is the same `owner_id` comparison (§5), so an administrator's token still 404s on someone else's project (D6).

**Both credentials on one request** — refused, `400 ambiguous_credentials` (§4.3).

**Creating one** needs a signed-in browser session (`CurrentUserDep`, which refuses a token) and the re-authentication this app already has, by account:

| Account | Proof | On failure |
|---|---|---|
| administrator | a TOTP verification inside `recent_mfa_window_s` — the §4.9 rule every sensitive administration follows; the SPA's recent-MFA prompt re-verifies and retries | `403 recent_mfa_required` |
| member with a password | the current password in the request, verified behind the login buckets (reserved before Argon2, a wrong one recorded) — the `POST /auth/password` rule | `401 invalid_credentials` |
| member who signs in only with Google or GitHub | none exists: there is no recent re-authentication such an account can give, and a session's age is not one | `403 password_required`: ask an administrator for a recovery link to set a password |

Creations are also counted per account (`access_token_create_max_per_hour`, before the password check), and one account holds at most 50 live tokens (`409 token_limit_reached`, checked inside the inserting transaction).

**Lifetime.** Expiry is required: `access_token_default_ttl_days` (90) when none is asked for, at most `access_token_max_ttl_days` (365; lowerable, never higher); more is refused, not clamped. Revocation (`DELETE /auth/tokens/{id}`) is a conditional write and the next request is refused — no cache stands in between, as with sessions (§4.2). What else ends tokens: disabling the account (revoked, so re-enabling does not resurrect them), deleting it (revoked at freeze, cascaded at finalization), changing the password and redeeming an account-recovery invite (both revoke every token: they are what someone does after a takeover), a restore (the generation), and rotating the server secret. Signing out does **not** end a token — that is what one is for. Revoked and expired rows are swept 30 days after they end.

**Last use** is stamped at most every 15 minutes, by a conditional update, so a busy script costs one write per interval rather than one per request (the §4.2 reasoning for sessions).

**Rate limits and audit, keyed per token and per user.** Every token request is counted against the token (`access_token_rate_limit_per_minute`, 600) and against its user across all their tokens (`access_token_user_rate_limit_per_minute`, 1200), so a second token buys no second budget; `429` + `Retry-After`. Failed tokens are counted per source and back off like login (a separate bucket with the login source thresholds, so a script stuck on a revoked token does not lock its network out of signing in). Browser sessions are not counted: nothing about them changes. The audit trail (`auth/audit.py`) gains `auth.token.create`, `auth.token.revoke` and `auth.token.use`, each with `actor_id` and `token_id`, plus `operation` (`METHOD /path/{template}`) and `project_id` on use: every mutating use and the first read of each 15-minute interval as `success`, refusals of a valid token as `denied` (at most one a minute per token and reason, so a script ignoring its 429s cannot flood the journal), and invalid tokens as `failure`.

**With auth `disabled`** there are no accounts, the token routes are not mounted, and an `Authorization` header is **ignored**, exactly as the session cookie is: the deployment trusts its caller, and a credential names nobody. `bootstrap` answers 503 on the project surface whatever the credential.

**Contract.** `openapi.json` declares an `http` `bearer` scheme, `PersonalAccessToken`, on exactly the operations the map grants, with the scope each needs, beside the cookie scheme; generated from the same map the gate enforces, so the two cannot drift.

**Problem codes:** `ambiguous_credentials` (400), `invalid_credentials` (401, the token variant), `token_not_accepted` (403), `insufficient_scope` (403), `password_required` (403), `token_not_found` (404), `token_limit_reached` (409).

---

## 5. Authorization

### 5.1 The gate

One `Depends` gate, `AuthorizedProjectDep` (`require_project`), built on `_owned_project` (`api/dependencies.py`), which `open_readable_project_backend` also calls before it opens the project database. Because both already load the `ProjectRecord` — which already carries `owner_id` — **the check costs zero extra queries**, and handlers reuse the returned record rather than re-loading. Today read and write are the same owner-only rule — a future sharing model would split them, not behavior.

**Indirect resources get typed dependencies of the same shape** — `AuthorizedWorkflowDep`, `AuthorizedRunDep`, `AuthorizedIncidentDep` — each resolving resource → project → owner. Default-deny must be structural, not a matter of remembering explicit asserts in dozens of handlers; an OpenAPI-driven test can enumerate routes but cannot construct valid workflow/run/incident ids, so the *architecture* carries the guarantee and per-family e2e fixtures verify it (§11).

### 5.1a The route-policy registry

Every `/api/v1/*` route is classified in `tests/_support/route_policy.py`, keyed by **(HTTP method, normalized path template)** — not by route name, which can collide or drift in refactors. Classes:

| Class | Accepts | Members |
|---|---|---|
| `public` | anyone | login, invite probe/accept, OAuth start/callback, provider capabilities, health/ready, the privacy notice |
| `optional_session` | with or without a session | logout (idempotent 204) |
| `session_any` | active **or** `pending_mfa` | `/me` |
| `mfa_challenge` | appropriately scoped `pending_mfa` only | TOTP enroll/verify, recovery-code redemption |
| `authenticated` | active session | password change, TOTP management, the account's own data export and deletion (`/me/export`, `/me/deletion`, `DELETE /me`) |
| `admin` | active + TOTP-confirmed admin | `/admin/*` |
| `project_read` / `project_write` | owner via `AuthorizedProjectDep` | everything under `/projects/{id}` |
| `system_admin` | admin | `/system/*` |

A structural unit test walks `app.routes` and fails on: a route with **no** policy entry, a **duplicate** entry, a **stale** entry (registry names a route that no longer exists), or a **conflict** between the declared class and the dependencies actually attached. Every check runs once per credential — the session cookie, and a personal access token against the closed scope map (§4.10) — and a last test sends every operation each credential and asserts the gate let through exactly what the registry grants it. The comparison is against the routes present in that revision of the code — the registry never carries entries for routes that do not exist yet.

**Historical (before ADR 0026; the authoritative `projects` table is now the SQLite control plane and the mirror below no longer exists):** the authoritative `projects` table was DuckDB, not the SQLite control plane. `get_project_config_repo` (`api/dependencies.py:37-39`) returns `request.app.state.backend.project_config`, and `app.state.backend` is the DuckDB `GlobalBackend`. The SQLite `projects` table is a one-directional mirror created lazily on a project's first workflow (`routes/workflow.py:430-452`). So `owner_id` is written to and read from the **DuckDB** row, while `auth_user` lives in `data/auth.sqlite` — making `projects.owner_id` a cross-store application-level reference with no FK, exactly the convention already documented at `migrations/v1/global/0001_orchestration.sql:12-19`. Carry `owner_id` through the mirror at `routes/workflow.py:443` too, so the two never disagree.

**Deleting a user therefore cannot cascade to their projects** — different files, no FK. Deletion is a two-step operation the admin route owns: reassign or delete the projects first, then delete the account. A user row disappearing while projects still name it leaves those projects unreachable (fail-closed, §5.1), which is safe but confusing; `DELETE /admin/users/{id}` must refuse while the user owns projects, and say which. Prefer `status='disabled'` for the common case: it revokes sessions and blocks login while leaving ownership and run attribution intact — an already-running workflow is allowed to finish (explicit policy, tested), it is the *next request* that dies.

**Reassignment means the transfer operation of §6.5** — a durable, resumable operation that moves referenced uploads with the project, validates the destination user is active, and returns **409 while the project has a non-terminal workflow** (which is also what keeps §6.2's `created_by == owner_id` invariant true). There is exactly one transfer path; it ships whole in phase 5, not as a partial endpoint earlier.

**Rules:**

- No access ⇒ **404, not 403** (403 leaks existence).
- `owner_id IS NULL` ⇒ **fail closed**, 404 for everyone.
- `PUT /projects/{id}/draft?create_if_absent=true` (`routes/projects.py:119-156`) is the one route that must **not** 404 an absent project — it is the create path, and it stamps `owner_id` on INSERT.
- **Listing is owner-scoped in the repository, not the route.** `GET /api/v1/projects` calls a `list_projects_for_owner(owner_id)` port method (both adapters + contract test), so records a caller may not see never leave storage. Filtering in the route hands every row to the handler and trusts a `if` — safer and cheaper to scope the query.
- **Creation takes ownership explicitly — no defaulted parameter.** The port splits into `create_owned_draft(..., owner_id: str)` and `create_legacy_unowned_draft(...)`; the legacy variant is callable only in `disabled` mode and asserts the cutover sentinel is absent. A defaulted `owner_id=None` would let an enforced-mode caller silently mint another unowned — therefore invisible — project.
- Routes that reach `request.app.state.backend` directly (`routes/projects.py:207,227,254,280`; `create_workflow_run` via `BackendDep`) take `AuthorizedProjectDep` like everything else — the registry's conflict check catches a route that skips it.
- **Indirect routes resolve through their typed deps:** `/api/v1/incidents/{id}`, `/api/v1/runs/{id}/diagnostics`, `/api/v1/runs/{id}/incidents`, `/api/v1/workflow-runs/{id}`, `/api/v1/workflow-runs/{id}/cancel` → `AuthorizedIncidentDep` / `AuthorizedRunDep` / `AuthorizedWorkflowDep`.
- `/api/v1/system/*` (`routes/system.py:101-242`) becomes **admin-only** (`system_admin`) — factory reset wipes every project, and `clear_all_indicator_results` iterates every project (`:152`).

### 5.2 Resets never touch accounts

Because identity is its own file (D1), both reset paths leave it alone **by construction** rather than by a documented exception:

- `POST /api/v1/system/reset` wipes DuckDB projects + filesystem. `data/auth.sqlite` is not among the reset targets at all — do not add it to the `ResetTarget` list in `api/maintenance_service.py:162-268`. (For reference: `control_db` there carries only `{"offline_reset"}`, so even `global.sqlite` survives an online reset.)
- `deploy/reset-db.sh:96-99` removes `global.sqlite`. It must **not** be extended to `auth.sqlite`. Add an explicit comment saying so — the next person editing that script is the risk.

Net semantics: an operator can factory-reset all project data and every user still logs in with the same credentials. That is the behaviour you want, and it now needs no warning banner to be true.

The activation sentinel (§4.0) is equally reset-proof — it lives outside `data_dir` entirely, and no reset or restore path removes it. The isolation records the control plane gains in §7.2 have their own per-operation cleanup semantics there.

Bootstrap stays idempotent and re-runnable regardless (§4.5).

---

## 6. Isolation

### 6.1 Uploads — a real hole, fixed by re-rooting

`routes/uploads.py:83-101` writes to one **flat shared** directory as `<uuid4>.<ext>` and **returns the absolute server path to the client**, which then puts it in `region.path`. Any user who learns a path can reference another user's file. This is the most concrete isolation hole in the codebase.

`ghsci/uploads.py:98-180` already validates a client path with `relative_to(uploads_dir)` then walks it component-by-component with `O_NOFOLLOW` — and already supports subdirectories (`relative.parts` is a multi-component walk). So per-user isolation is a per-user **root**, not a new mechanism:

| Site | Change |
|---|---|
| `routes/uploads.py:83-85` | write to `<uploads_dir>/u/<user_id>/<uuid4>.<ext>` |
| `api/region_service.py:253` | pass `<uploads_dir>/u/<user_id>` for preview staging |
| `routes/gtfs.py:194-206` | `_checked_source_path` against the per-user root |
| `launch/run_launcher.py:94` | `resolve_paths(..., owner_id)` → per-user root, flows into `WorkerJob.uploads_dir` |

A path copied from another user then fails `relative_to` and raises the existing, already-hardened `UnresolvableConfigError`. `extra_allowed_paths=example_asset_paths()` still admits the bundled example region.

Returning an absolute server path remains ugly — it leaks the data-dir layout. Replacing it with an opaque handle means changing `region.path` semantics through every resolver. **Out of scope; note it as the future shape.**

**A file's content is a path too.** GDAL picks its driver from the content, not from the name, and some formats name another file or an address, which GDAL then opens. So `stage_source_file` checks every copy it makes (`uploads.content_problem`) before any reader opens it, and the upload route makes the same check:

| Extension | Accepted |
|---|---|
| `.gpkg`, `.fgb` | the format's own first bytes, and GDAL opens it as that format; a GeoPackage has no views, because a view is a query that reading the file would run |
| `.geojson`, `.json` | a JSON object in which any `crs` with a `type` is a named one (`name`, `EPSG`, `OGC`), and GDAL opens it as one of the JSON formats |
| `.tif`, `.tiff` | a TIFF that GDAL's GeoTIFF driver opens and whose overviews are not in another file |

The first bytes are not enough, because a valid JSON or FlatGeobuf opening can be followed by another format. So `ghsci/__init__.py` also turns off, for every process, the GDAL drivers that only point elsewhere (`GDAL_SKIP`) and the SpatiaLite functions that let a GeoPackage table read a file (`SPATIALITE_LOAD=NO`). GDAL reads both when it first loads, so nothing may load it before `ghsci`.

No other extension is checked, so a reader that hands a path to GDAL first requires one of these names: `ensure_single_file_vector_upload` (region, custom areas, report boundaries) and `ensure_raster_upload` (population). Files are checked when staged, so one uploaded before the check existed is covered. Without `uploads_dir` (local development) nothing is staged and nothing is checked.

### 6.1a Existing uploads need a cutover migration — and "read-only legacy" is not it

Re-rooting the resolver breaks every adopted project whose draft or snapshot references a file in today's flat directory. And simply allowing reads from the old flat root — even read-only — is **not** isolation: read-only is an integrity control, not an authorization control; any user could still reference another user's historical file. The cutover therefore runs a real migration, `python -m ghsci.auth.migrate_uploads` (maintenance window, idempotent, dry-run mode with a report):

1. Inventory every uploaded path referenced by adopted projects' drafts and snapshots.
2. Assign each file to the adopting owner and **copy it into that owner's root**.
3. Rewrite mutable drafts to the new paths.
4. Immutable historical snapshots keep their recorded paths, but the resolver honours such a path **only via an exact hit in the `legacy_upload_mapping` catalog** (§7.2) — a row binding that canonical path to that owner *and* that project. Never "any path under the old root". The translation happens where the snapshot is *read*: `workflow/phase_thunks.py` `_config_for` looks the workflow's owner+project up in the catalog and rewrites through `uploads.rewrite_legacy_upload_paths` before the config is validated. A miss leaves the path alone, so the sandbox refuses it exactly as it refuses any other outsider — the catalog can only ever *widen* access by an exact recorded row, never by a prefix.

   The inventory in step 1 therefore has to cover snapshots as well as drafts, and that is not symmetry for its own sake: a file referenced *only* by an old snapshot would otherwise be copied nowhere, catalogued nowhere, and then quarantined by step 6 as unreferenced — silently breaking every historical snapshot naming it, which is the one case this catalog exists to serve.
5. A file referenced by projects of **different** owners is **duplicated** into each owner's root — shared files that are successfully attributable are not an error; the migration **fails** only on a path whose ownership is ambiguous or unresolved, and says which.
6. Unreferenced flat files are **quarantined** outside every worker allowlist.
7. Workers receive only the migrated per-owner path — never the quarantine or legacy root — regardless of what a mapping row says.

Named tests (§11): user B cannot use A's new path, A's historical flat path, a path copied out of an old snapshot, or symlink/traversal/canonicalization variants of any of them.

### 6.2 Identity into the subprocess worker — free

`workflow_runs.created_by` is `TEXT NOT NULL` (`0002_workflow.sql:77`), threaded from `WorkflowRequest.created_by` (`workflow/creation.py:66,134`). `phase_thunks` has `workflow` in scope where it builds the job (`workflow/phase_thunks.py:283-317`), and `WorkerJob` already has both `created_by: str = "api"` (`orchestration/worker_ipc.py:100`) and `uploads_dir: str | None` (`:85`).

So: replace the 7 hardcoded `"api"`/`"workflow"` strings (`routes/workflow.py:504,527`; `phase_thunks.py:122,156,316,362`; `workflow/progress.py:234`) with the authenticated user id, and derive the worker's `uploads_dir` from `workflow.created_by`. **No `WorkerJob` schema change, no new IPC plumbing.** The worker needs no *authorization* — that happened at the API boundary — only *attribution* and a correctly-rooted sandbox.

Requires the invariant **`workflow.created_by == project.owner_id`**, which holds because of D6. Assert it where the thunk builds the job.

### 6.3 The `codename` leak

**Resolved: codenames are unique per OWNER.** `codename` was globally `UNIQUE`, so `free_codename()` appended `_2`, `_3` and a user learned *someone* holds `dublin` — and, worse, wore a permanent suffix over a project they could not see.

The control plane enforces it with two partial indexes on its `projects` table (`owner_id IS NOT NULL` / `IS NULL`, the second because SQL NULLs do not compare equal and unowned rows must still be unique among themselves). It is the only place the rule lives: Postgres keeps no codename and DuckDB no projects table.

Every collision call site (`save_draft` create and rename) runs through the one owner-scoped `_codename_taken_by_other`. The suffix now means "you already have one of these", not "somebody invisible does". Transferring a project into an owner who already holds that codename is `409 destination_codename_conflict`, never a silent rename.

### 6.4 The built-in example: a template, a fixture, and a copy per account

**Resolved: Las Palmas is a catalog template and an unowned fixture row the server seeds, both built from the one frozen factory `las_palmas_template()` (`ghsci.settings.examples`). An account starts with no projects.** #299 gave every account its own copy at creation; that was removed on 2026-12-21, see below.

`ghsci.templates` holds the catalog: a frozen `ProjectConfig` plus the name, description, runtime and storage estimates a visitor needs in order to decide. A template is code, never a project row:

- nothing squats a codename;
- the catalog cannot drift from the code, because it *is* the code;
- the list is **computed, never seeded** — an existing member sees a new template on the next page load, with no backfill and no migration.

`GET /api/v1/templates` and `GET /api/v1/templates/{id}` are PUBLIC and serve dedicated DTOs, never a serialized `ProjectConfig`. **No project, result, tile, layer or workflow endpoint becomes public, and anonymous computation stays forbidden.** `POST /{id}/instantiate` is authenticated and creates a private, owner-stamped project; it starts no workflow.

Opening a template materializes nothing. Instantiation and execution are two separate explicit confirmations. Clone-on-open — the shape Snowflake and Databricks use — was considered and rejected here: deletion is durable and uncancellable, so a stray click must not leave real cleanup work behind.

**The fixture.** `ghsci.api.builtin_examples` seeds one unowned row per built-in example (`las-palmas`, and the pinned reference run `las-palmas-2025-reference`, which is not in the catalog) and reconciles it on every boot **while sign-in is off** (`auth.mode = disabled`): an absent fixture is seeded, an edited draft is overwritten, and materialized data is wiped only when it was built under a different config. The reconcile runs in `create_app_from_deployment`'s lifespan rather than in `create_app`, because the drift check reads the pinned config hash off the control plane. `DELETE /projects/{id}` refuses the row with `403 protected_project`; the guard keys on `owner_id IS NULL` plus the fixture codename, never the codename alone, which every account's copy shares. In `disabled` mode these rows are the examples everyone sees. With sign-in on (`bootstrap`, `enforced`) nothing seeds them: they belong to nobody, so nobody can see them, and seeding them would only recreate rows an operator deleted. Rows seeded before sign-in was turned on stay, unowned and unseen, until an operator deletes them.

**A new account.** Under enforced ownership the fixture belongs to nobody, so no account can see it. The home page of an account with no projects offers the form for its first project and the template beside it; **Use the example** instantiates the template, an ordinary owned project: editable, runnable, deletable.

**Why the per-account copy was removed.** #299 added it because a first sign-in landed on an empty project list. The home page now has a first-project page for exactly that case, and the copies hid it: a new colleague met two projects they had not made, both without a map because a copy is configured and never run, one of them the legacy reference run, with the example offered a third time above them. Copies made before then are their owners' projects and stay.

Still rejected: a read-only global-example exception in the authz gate (a project you can see but cannot run is worse than not seeing it).

**Cutover.** The fixture stays unowned. `--adopt-unowned` (§4.5) skips it and `activate` does not count it as unowned. Both key on the identity the reconcile and the delete guard use: unowned, with a codename in `BUILTIN_EXAMPLE_CODENAMES`. That identity lives in `ghsci.settings.examples`, below the API layer, because the auth commands may not import `ghsci.api`. Adopting the fixture can fail anyway: an administrator who used the example already owns a `las-palmas` project, so the per-owner codename key rejects the update and the whole adoption rolls back. Before this exemption that is what happened, and no deployment could reach `enforced` after #299.

The `las-palmas-example` row a pre-template deployment seeded needs no cleanup command: the cutover's `--adopt-unowned` assigns it to the administrator like every other unowned project (activation refuses while any project is unowned), and the administrator deletes it like any other project.

### 6.5 Ownership transfer moves the uploads too

Transferring only `owner_id` leaves the project's configuration referencing files under the *previous* owner's upload root — the project is either broken (resolver refuses the path) or, worse, an indirect read path into the previous owner's storage. Transfer is therefore a **durable, resumable operation** recorded in `ownership_transfer_operation` (§7.2), because it spans the filesystem, DuckDB and SQLite and cannot be one database transaction:

1. Refuse while any non-terminal workflow exists (409) — this is also what keeps `workflow.created_by == project.owner_id` true (§6.2).
2. Validate the destination user exists and is active.
3. Resolve the complete set of project-referenced uploads; copy them into the destination owner's root.
4. Create destination-bound `legacy_upload_mapping` rows where immutable snapshots require them.
5. Update the editable project configuration to the new paths.
6. Update ownership in the control plane (the only project store, ADR 0026), then ensure the Postgres anchor's `owner_id` where that edition is used.
7. Verify the ownership and path invariants; record a structured audit event.

Each step is idempotent under the operation's recorded state; a crash resumes or compensates (source files are never deleted before verification). (Before ADR 0026 a crash between the DuckDB update and a mirror reconcile was fail-closed on DuckDB as truth; now the plane write is the truth and the anchor write is idempotent and repeated at workflow start.) Crash/resume is a named test (§11).

---

## 7. Schema

**A new migration directory: `src/ghsci/migrations/v1/auth/0001_identity.sql`** — its own tier, its own `_migration` ledger, starting at `0001`. It is deliberately *not* `control_sqlite/0005_identity.sql`: identity has its own file (D1), so it has its own migration series, and the two evolve independently.

`data/auth.sqlite` derives from `data_dir` like every other path, alongside `_derive_db_paths_from_data_dir` (`settings/deployment.py:81-93`), overridable via `GHSCI_STORAGE__AUTH_DB_PATH`. Create it `chmod 600`.

**No store migration needed** — `projects.owner_id TEXT` already exists in the control plane (`control_sqlite/0001_control_plane.sql:28`), and 3 rows need no index.

> **Never edit an applied migration in place.** `MigrationRunner` records a checksum in the `_migration` ledger and refuses to open a DB whose ledger disagrees (`MigrationChecksumMismatch`), which 500s every route that opens a project backend. New work is always a new numbered file.

Conventions to match exactly (from `0001_control_plane.sql:12-21` and `storage/sqlite/_serde.py`): every table `STRICT`; UUIDs lowercase-dashed TEXT; timestamps UTC ISO-8601 TEXT with **exactly six** fractional digits; booleans `INTEGER CHECK (x IN (0,1))`; JSON canonical TEXT. **No triggers** — the migration splitter would mis-split a `CREATE TRIGGER … BEGIN … END;` body (`storage/sqlite/migrations.py:17`).

**`email_normalized`, defined once:** the address after Pydantic `EmailStr` validation, then `.strip().lower()` on the whole string — and nothing else. Deliberately no plus-address folding and no dot-stripping: folding merges addresses providers treat as distinct, and the §4.6/§4.7 invariants compare *this* value, so any cleverness here widens who can redeem an invite. `email` keeps the original for display; every lookup and every uniqueness rule uses `email_normalized`.

| Table | Columns | Notes |
|---|---|---|
| **`auth_user`** | `id` TEXT PK · `email` TEXT NOT NULL · `email_normalized` TEXT NOT NULL (UNIQUE index) · `email_verified` INT CHECK(0,1) · `display_name` TEXT · `password_hash` TEXT **nullable** · `role` TEXT CHECK(`'admin','member'`) DEFAULT `'member'` · `status` TEXT CHECK(`'active','disabled'`) · `created_at` · `password_changed_at` · `last_login_at` | `password_hash` nullable: a Google-only user has none. Store display *and* normalized email — normalized is the lookup and linking key. |
| **`auth_invite`** | `id` TEXT PK · `email_normalized` NOT NULL · `token_hash` TEXT NOT NULL UNIQUE · `role` TEXT CHECK(same enum) · **`purpose` TEXT CHECK(`'invite','account_recovery'`)** · `invited_by` REFERENCES `auth_user(id)` ON DELETE SET NULL · `created_at` · `expires_at` NOT NULL · `accepted_at` · **`revoked_at`** · `accepted_user_id` REFERENCES `auth_user(id)` ON DELETE SET NULL · **`delivery_state` TEXT NOT NULL DEFAULT `'unknown'`** · **`delivery_last_attempt_at`** · **`delivery_error`** · **`rotated_at`** · **`rotation_count` INTEGER NOT NULL DEFAULT 0** | Raw token shown once, never stored. The five delivery columns arrived in `0004_invite_delivery.sql` — the identity series is applied on running deployments, so it migrates forward with additive `ALTER TABLE … ADD COLUMN` rather than restating a baseline. All four per-token fields reset on rotation (a resend mints a new credential, and what happened to the previous one says nothing about this one); `rotation_count` is the trail that spans rotations and doubles as the compare-and-swap version. `delivery_last_attempt_at IS NULL` is how "nothing attempted for this token" is told apart from "attempted, outcome unrecorded" — both read `unknown`. `rotated_at` is what `redeem_invite` checks against the OAuth flow's start, since that path authorises by id. Partial unique index on `email_normalized WHERE accepted_at IS NULL AND revoked_at IS NULL` ⇒ one *live* pending invite per address — and `revoked_at` is what lets an expired pending invite be atomically revoked-and-replaced instead of blocking the address forever (§4.5). Index `expires_at` for the sweeper. |
| **`auth_session`** | `id` TEXT PK = **SHA-256 of the random session id** · `user_id` REFERENCES `auth_user(id)` ON DELETE CASCADE · **`state` TEXT CHECK(`'active','pending_mfa'`)** · **`generation` INTEGER NOT NULL** · `created_at` · `last_used_at` · `expires_at` · `absolute_expires_at` · **`mfa_verified_at`** · `user_agent_hash` · `ip_hash` · `revoked_at` | Raw session value only in the cookie. **`ip_hash` and `user_agent_hash` are `HMAC-SHA256(secret, value)`, not bare hashes** — a plain SHA-256 of an IPv4 address is invertible by exhausting 2³² on a GPU, and common user-agent strings number in the thousands (§4.8). `state` drives the §4.9 MFA machine; `generation` is checked against `auth_meta` so a restore invalidates pre-restore sessions; `mfa_verified_at` backs the recent-MFA rule. Rotated on every privilege change (§4.8). Indexes on `(user_id)`, `(expires_at)`. |
| **`auth_oauth_account`** | `provider` TEXT CHECK(`'google','github'`) · `provider_account_id` TEXT · `user_id` REFERENCES `auth_user(id)` ON DELETE CASCADE · `email_at_link` · `linked_at` · PK `(provider, provider_account_id)` | Provider allowlist is a **schema-level** CHECK, not just config (§4.7). Index `(user_id)`. |
| **`auth_oauth_transaction`** | `state_hash` TEXT PK · `provider` TEXT CHECK(same allowlist) · `browser_binding_hmac` TEXT NOT NULL · `pkce_verifier` TEXT NOT NULL · `oidc_nonce` TEXT · `invite_id` REFERENCES `auth_invite(id)` ON DELETE CASCADE · `next_path` TEXT · `created_at` · `expires_at` NOT NULL · `consumed_at` | One row per OAuth flow — durable single-use per RFC 9700 (§4.6a). Atomically consumed at callback *before* the provider exchange; replay finds `consumed_at` set and dies. Swept with sessions. |
| **`auth_totp_credential`** | `user_id` TEXT PK REFERENCES `auth_user(id)` ON DELETE CASCADE · `secret_ciphertext` BLOB NOT NULL · `key_version` TEXT NOT NULL · `confirmed_at` · `last_used_time_step` INTEGER · `created_at` | Secret must be recoverable for verification ⇒ AEAD-encrypted under the §4.9 key ring, never plaintext, never merely hashed. `last_used_time_step` is written transactionally — same-code replay inside the validity window is rejected. |
| **`auth_recovery_code`** | `id` TEXT PK · `user_id` REFERENCES `auth_user(id)` ON DELETE CASCADE · `code_hash` TEXT NOT NULL UNIQUE · `created_at` · `used_at` | Single-use, hashed like invite tokens; redemption sets `used_at` atomically (§4.9). |
| **`auth_invite_flow`** | `id` TEXT PK · `invite_id` REFERENCES `auth_invite(id)` ON DELETE CASCADE · `flow_hmac` TEXT NOT NULL · `created_at` · `expires_at` NOT NULL · `consumed_at` | The one-time probe→OAuth handoff (§4.5): probe creates it and sets the HttpOnly flow cookie; OAuth start consumes it. Short-lived (minutes), swept with sessions. |
| **`auth_personal_access_token`** | `id` TEXT PK · `public_id` TEXT NOT NULL (UNIQUE index) · `secret_hmac` TEXT NOT NULL · `user_id` REFERENCES `auth_user(id)` ON DELETE CASCADE · `name` TEXT CHECK(1–100 chars) · `scopes` TEXT (canonical JSON) · `generation` INTEGER NOT NULL · `created_at` · `expires_at` NOT NULL · `last_used_at` · `revoked_at` | `0006_personal_access_tokens.sql`. §4.10: the token is never stored, only its keyed MAC; `generation` dies with a restore like a session's. No CHECK on `scopes`, for `0005`'s reason — an applied migration can never widen one. Indexes on `(user_id)`, `(expires_at)`. |
| **`auth_meta`** | `key` TEXT PK · `value` TEXT NOT NULL · `updated_at` | Two rows matter: the mirrored activation marker (§4.0 — diagnostics; the filesystem sentinel is authoritative) and the store-wide **auth generation** the restore command bumps (§12). |

**Deliberately absent: any `project_acl` table.** R3 is one owner, no sharing. `projects.owner_id` is the whole model; adding sharing later is a `CREATE TABLE` plus a widened permission resolver — strictly additive.

### 7.1 Backfilling the 3 existing NULL-owner projects

**Not a migration** — a migration would hard-code a user id that does not exist when it runs, and freeze it in a checksum forever.

The bootstrap CLI's `--adopt-unowned` (§4.5) does `UPDATE projects SET owner_id = ? WHERE owner_id IS NULL`, skipping the built-in example fixture (§6.4), in the control plane (the only project store, ADR 0026), then ensures each adopted project's Postgres anchor through the maintenance backend; there is no mirror. It runs during the cutover window, **after** the first administrator has accepted their invite and confirmed TOTP, so projects are adopted to a real, confirmed identity — not a pending placeholder. Runtime escape hatch: the §6.5 transfer operation, so an operator is not stuck on the box.

Until it runs, all 3 projects are invisible to everyone — the correct fail-closed default (and in `bootstrap` mode the project APIs are 503 anyway, §4.0).

### 7.2 Isolation records — a control-plane migration, not identity tables

The §6.1a upload catalog and the §6.5 transfer ledger are **project operational records**, not identity: they describe files and projects, they participate in project lifecycle (delete/reset), and they must not live in a database whose defining property is surviving every reset. They land as a new immutable control-plane migration, **`migrations/v1/control_sqlite/0005_project_isolation.sql`** (the identity series' `0001_identity.sql` is already applied by then and is never edited):

| Table | Columns (essentials) | Notes |
|---|---|---|
| **`legacy_upload_mapping`** | `id` PK · `project_id` · `owner_id` · `canonical_path` TEXT NOT NULL · `content_sha256` · `created_at` · UNIQUE `(project_id, canonical_path)` | The *only* way a pre-cutover snapshot path resolves (§6.1a): exact hit on owner **and** project. |
| **`ownership_transfer_operation`** | `id` PK · `project_id` · `src_owner_id` · `dst_owner_id` · `state` CHECK(state machine) · `idempotency_key` UNIQUE · `error` · `created_at` · `updated_at` · `completed_at` | The §6.5 resumable ledger. States: `pending → uploads_copied → config_updated → duck_updated → mirrored → verified → done`, plus `failed`/`compensated`. |
| **`ownership_transfer_asset`** | `operation_id` REFERENCES op ON DELETE CASCADE · `src_path` · `dst_path` · `content_sha256` · `copied_at` | Per-file record so resume knows what is already safely copied. |

**Lifecycle semantics** (the online factory reset *retains* `global.sqlite` — `api/maintenance_service.py` — while the offline reset removes it, so each operation is explicit): project deletion removes its mappings and transfer records **after** filesystem cleanup succeeds; online factory reset logically purges all three tables; offline reset drops them with the file; project reset retains only mappings still required by intentionally retained snapshots; terminal operations are swept on a documented retention; orphan reconciliation fails closed. And because these mappings are required to interpret historical snapshots safely, **`global.sqlite` joins the backup procedure** (§12) — or the catalog gets a tested deterministic reconstruction, one or the other. A named test proves a stale mapping cannot authorize anything for a newly created project (§11).

---

## 8. Concurrency — what this delivers, and what it does not

### 8.1 What per-project databases already give you

**Heavy compute is already parallel.** Every analysis run executes in its **own OS subprocess** (`orchestration/worker_runner.py:522-638`) with its own interpreter, its own DuckDB instance and its own copy of the native libraries, writing its own project file. Two users running analyses on their own projects are genuinely concurrent today — no shared lock, no shared file.

**Per-user ownership makes this strictly better.** A's apply can no longer take a project B wants to read, because B's projects are different files.

### 8.2 What stays serialized, and why more databases cannot fix it

`_GLOBAL_LOCK` is not a lock on a database. It is a lock on a shared C++ library inside the one API process. Verbatim, `storage/duckdb/transactions.py:29-37`:

> Why process-wide and not per-connection: the DuckDB **spatial extension** (and its bundled GEOS / GDAL / PROJ) keeps **process-global** native state. Two *different* DuckDB connections running spatial SQL at the same time … race in that shared native state and trip `malloc` heap-corruption / SIGABRT, even though each connection's own cursor state is isolated. **A per-connection lock can't serialize across connections, so it must be a single global lock.**

`threadsafe.py:12-16` says the same from the other direction: *"Per-connection isolation cannot protect process-global native state."* Two users reading two different files are still two threads in one process touching one copy of libgdal. **It is a crash fix, not a tuning knob** — removing it corrupts the native heap.

### 8.3 Why N uvicorn workers is out of scope

More processes would give each worker its own copy of the native libraries and its own lock. That is the right idea and it is blocked by the storage engine, at three independent points (the first describes the pre-ADR 0026 layout; `global.duckdb` now holds only the layers manifest, but still has one read-write opener):

1. **Worker 2 does not boot.** `DuckdbBackend.__init__` opens `global.duckdb` read-write (`storage/duckdb/backend.py:375`). DuckDB permits one process read-write and refuses all other opens; `create_app` fails at construction.
2. **Reads would 409, not queue.** `ProjectDbLease` is `flock(LOCK_EX)` per open file description (`storage/project_lease.py:337-348`). Worker A holding project P makes Worker B's *read* of P raise `ProjectDbBusy` → 409. Under round-robin, **~(N−1)/N of project reads fail — 87% at 8 workers.**
3. **Cross-worker data destruction.** Every first open of a project in any process runs `ingestion_run.reconcile_orphaned()` + `indicator_result.reconcile_orphaned()` — blanket `UPDATE … SET status='failed' WHERE status='running'` **with no predicate on process, host or age** (`storage/duckdb/backend.py:571-573`, gated only by `executor.reconcile_orphaned_at_startup`, default `True`). Worker 2 marks Worker 1's live runs failed. `settings/deployment.py:134-139` already documents this: *"Without leases, a later worker startup can mark another worker's active runs/tasks as `failed`+orphaned mid-write, creating split-brain."*

**"Read-only API workers" does not rescue it — the API writes on GET routes:** `GET /projects/{id}/indicators` issues a 19-column `INSERT … ON CONFLICT DO UPDATE` per definition (`routes/indicators.py:204-205`) and it is the SPA's polling endpoint; `GET /projects/{id}/layers` writes the global tier (`layers_service.materialized_manifest`); `MigrationRunner` issues `CREATE TABLE IF NOT EXISTS _migration` on every first open (`storage/duckdb/migrations.py:53-58,69`). DuckDB also forbids mixing: *"it is not possible to have a read-write connection and a read-only connection connected to the same database file across multiple processes."*

Also in-process and therefore wrong across workers: `MaintenanceCoordinator` leases (`api/maintenance_coordinator.py:30-32`), the `OrchestrationEventBus` cancellation flags (`orchestration/events.py:110`), `DbExecutionGate`'s semaphore, and `WorkerSupervisor.is_tracked()` — the basis of `project_db_locked`.

**Nothing in this document makes any of that harder to fix later.** Authentication is orthogonal to it.

### 8.4 What is achievable now — tune these

| Setting (`settings/deployment.py:203-213`) | Default | Guidance |
|---|---|---|
| `db_max_pending_requests` | 16 | **Raise to 32–48.** This is what beta testers are hitting (`TESTING.md:61-63`). An admission bound, not a resource bound. |
| `db_max_concurrent_execution` | 8 | Raise to 12–16; must stay ≤ pending. A *thread* cap, not the serializer. |
| `db_admission_timeout_s` | 2.0 | Raise to 4–5. A slow layers-manifest build legitimately exceeds 2 s. |
| `executor.indicator_workers` | ≤4 | **Lower to 2** in a multi-user deployment: peak memory is `concurrent applies × indicator_workers`. |

**The gap that was worth closing: no global cap on concurrent applies.** The apply queue admits one apply per project; nothing capped applies **across** projects — `spawn_worker` fired whenever a phase was ready. Five users clicking "Run analysis" was five subprocesses each loading DuckDB-spatial + GDAL + GEOS + PROJ + OSMnx + rasterio, each running up to `indicator_workers` CPU-bound kernels. **That is an OOM, not a slowdown.**

**Shipped in phase 6 as `executor.max_concurrent_applies` (default 3).** Not a semaphore in the launcher, which is where this was first sketched: a launcher that blocks parks the caller, and `launch` is called from workflow creation, from a worker's reaper thread and from startup reconciliation — none of which can afford to wait. Instead the engine consults an **admission callback before promoting a phase to `ready`**, and a declined phase simply stays `pending` — no durable trace, no relaunch attempt spent, workflow status untouched — until the reconciliation sweep (every 2 s) finds a free slot. Queued, not rejected, and no thread parked. The callback is asked per phase: only phases that spawn an apply worker (data preparation, indicators) take a slot, so the in-process report phase is never queued behind other projects' workers.

Counted against live apply *subprocesses* (`WorkerSupervisor.live_count()`: registered + reserved + mid-spawn), because that is the resource that actually costs memory; in-process phases are not capped. Checking before promotion rather than after is load-bearing: a phase promoted to `ready` and then not launched is the "durably ready with no executor" state, which the reconciler treats as an abandoned phase, burns three relaunch attempts on, and eventually fails — turning a queue into an outage.

**One account, one project with a worker at a time.** Within that cap, a phase that would spawn a worker is not admitted while the project's owner has a worker, a reserved launch or a finishing worker for **another** project (`WorkerSupervisor.live_project_ids()`), or the engine is launching one. It waits like a phase on a full box and says why. The same admission check decides it, so nothing is promoted to `ready` and left. The report phase is never held, and projects without an owner (sign-in off) have no such limit. Not covered: a worker that outlived an API restart is unknown to the supervisor, so its owner's other project is admitted until it ends.

**Highest-leverage change is in the frontend.** `GET /projects/{id}/workflow-state` is documented in its own handler as *"the app's most frequent request"*, and TanStack's `staleTime` is 30 s app-wide (`+layout.svelte:19-28`). N users × an always-on poll is N× the `_GLOBAL_LOCK` traffic. **Back the poll off when no workflow is active.**

**Honest operating envelope:** 5–20 registered users is fine; **5–10 simultaneously active** (browsing results, editing config) is the comfort zone with the settings above; **2–3 simultaneous applies** is the ceiling, memory-bound, and should be enforced rather than hoped for. A user mid-apply loses Explore for that project for ~15 min — say so in the UI; the "building" state already exists.

### 8.5 When the question comes back

Two candidates, neither decided here:

- **DuckDB Quack** — DuckDB's own client-server protocol, released May 2026: multiple processes read *and write* one DuckDB, benchmarked above PostgreSQL up to 8 parallel threads. **Beta in v1.5.3, breaking changes expected, production planned with DuckDB v2.0 in fall 2026.** The repo pins `duckdb==1.5.5`, so this would be a version bump rather than a migration. Open question: it solves file locking, but not obviously `_GLOBAL_LOCK`, which is about the spatial extension's process-global state. **Re-evaluate at v2.0 GA.**
- **PostgreSQL/PostGIS** — the fallback if Quack does not deliver. `docs/adr/0003` already names this trigger, and `docs/architecture/v2/README.md` designs it for the cloud edition. Months of work; not needed to ship multi-user.

Recorded in `docs/adr/0005-single-worker-api-retained.md`.

---

## 9. Files

### 9.1 Backend — new

| Path | Purpose |
|---|---|
| `src/ghsci/migrations/v1/auth/0001_identity.sql` | the four tables (§7), own tier, own ledger |
| `src/ghsci/auth/mail.py` | `InvitationDelivery` Protocol + `ManualInvitationDelivery` (default) and `SmtpInvitationDelivery`. Stdlib `smtplib` — no new dependency. Injectable transport, same shape as `OAuthService`. Never raises (the invite has already committed), never logs the token, refuses CR/LF in any header. |
| `src/ghsci/auth/emails.py` | One `normalize_email`. Uniqueness, invite lookup and "do you already have an account" must agree character for character. |
| `src/ghsci/migrations/v1/auth/0002_access_requests.sql` | The public request queue (§4.5). A NEW file, not an edit to 0001: the identity series is already applied on running deployments. |
| `src/ghsci/storage/interfaces/identity.py` | DTOs + `IdentityRepository` Protocol, mirroring `interfaces/project_config.py`; typed errors. Surface: users (create · get by id · get by `email_normalized` · list · set password · set role · set status), invites (create · get by token-hash · list · revoke · redeem — user-upsert and `accepted_at` in one transaction), sessions (issue · resolve · touch · revoke · revoke-all-for-user · sweep), oauth links (get · link · list-for-user) |
| `src/ghsci/storage/sqlite/auth_store.py` | opens `data/auth.sqlite` (pre-created `chmod 600`, ownership verified), runs the `auth/` migration directory on a dedicated startup connection, then serves a **bounded pool** (4 connections, 5 s checkout, WAL + `foreign_keys=ON` each, closed at lifespan shutdown — §4.2); deliberately **not** the single-connection `SqliteControlPlane` shape |
| `src/ghsci/storage/sqlite/repositories/identity.py` | **the only new file allowed to touch `sqlite3`** (TID251 exemption for `storage/sqlite/**` at `pyproject.toml:170`); follows `repositories/project_config.py` |
| `src/ghsci/auth/passwords.py` | argon2id (m=47104, t=1, p=1) behind the §4.8 `BoundedSemaphore` (dummy verify included), NFC → 15-char/128-byte bounds → blocklist ordering, `needs_rehash` on login, `secrets.token_urlsafe(32)` + SHA-256 for session/invite tokens |
| `src/ghsci/auth/data/common-passwords.txt` | vendored blocklist (§4.8) — provenance, licence, checksum and update process recorded alongside |
| `src/ghsci/auth/sessions.py` | issue / resolve / revoke / revoke-all; `pending_mfa` state machine (§4.9); generation check; coarse (≥15 min) sliding refresh; absolute cap; member + admin TTL pairs; recent-auth timestamps |
| `src/ghsci/auth/totp.py` | §4.9 — pyotp verification with transactional `last_used_time_step`, AEAD secret storage under the versioned key ring, recovery codes |
| `src/ghsci/auth/cookies.py` | the one place naming the session, invite-flow and OAuth-binding cookies, their flags, and the clear paths |
| `src/ghsci/auth/oauth.py` | Authlib registry (Google OIDC discovery; GitHub OAuth2 + `/user/emails`) over the `auth_oauth_transaction` store — PKCE, nonce, browser binding, consume-before-exchange (§4.6a) |
| `src/ghsci/auth/linking.py` | §4.7 rules — pure, no I/O, table-testable |
| `src/ghsci/auth/ratelimit.py` | §4.8 token buckets — pure in-memory, `threading.Lock`-guarded, bounded (LRU + expiry), reservation-before-hash |
| `src/ghsci/auth/errors.py` | **domain** errors only — `InvalidCredentials`, `RateLimited`, `AuthUnavailable`, … ; the HTTP `ProblemError` translation lives in the API layer (§9.1a) so `auth/` stays HTTP-free |
| `src/ghsci/auth/bootstrap.py` | `python -m ghsci.auth.bootstrap` — first admin + `--adopt-unowned` |
| `src/ghsci/auth/activate.py` | `python -m ghsci.auth.activate` — the §4.0 cutover command: `LifecycleLock.acquire_exclusive()`, validations, sentinel + `auth_meta` marker, fsync file+dir |
| `src/ghsci/auth/migrate_uploads.py` | `python -m ghsci.auth.migrate_uploads` — the §6.1a cutover migration; idempotent, dry-run + report |
| `src/ghsci/api/auth_dependencies.py` | the `APIKeyCookie` scheme instance (§2.6), `require_session` (sync `def`, **mode-aware** — `bootstrap` answers 503 on project APIs, §4.0), the `session_any` / `mfa_challenge` / `authenticated` variants, `CurrentUserDep`, `require_admin` (full session + confirmed TOTP + recent-MFA helper) — **authentication only.** `require_project` belongs in `api/dependencies.py` beside the loaders it wraps (see below). |
| `src/ghsci/api/auth_errors.py` | the domain-error → RFC 9457 `ProblemError` translation (generic 401 · 429 + `Retry-After` · **503 `auth_unavailable`**), plus the `Cache-Control: no-store` decoration for sensitive auth responses (§9.1a) |
| `src/ghsci/tests/_support/route_policy.py` | the §5.1a registry — (method, path template) → policy class — and nothing else; the structural test imports it |
| `src/ghsci/api/docs_app.py` | the §4.0 documentation app factory — canonical `enforced` surface over a temp sentinel + temp identity DB, deterministic secrets, no persistent writes; `make dump-openapi` uses this |
| `src/ghsci/api/transfer_service.py` | the §6.5 durable transfer operation (beside `region_service.py` / `maintenance_service.py`, which it resembles) |
| `src/ghsci/api/routes/auth.py` | `POST /login` `/logout` · `GET /me` (`session_any`) · `POST /invites/probe` (sets the invite-flow cookie — §4.5) · `POST /invites/accept` (also the password-reset path for an existing account) · `POST /password` · TOTP enroll/verify/recovery (`mfa_challenge`, §4.9) · `GET /oauth/{provider}/start` `/callback` (§4.6a). `GET /me` is the frontend's session probe — it must be cheap and must 401 rather than redirect. |
| `src/ghsci/storage/interfaces/isolation.py` + `storage/sqlite/repositories/isolation.py` | DTOs + Protocol + repository for the §7.2 tables (phase 5) |
| — | the dependency additions in the whole design are `authlib>=1.7.2`, `argon2-cffi`, `pyotp` and `cryptography` (§0); `fastapi.security.APIKeyCookie` is built into FastAPI (§2.6); `hmac`/`hashlib`/`secrets` are stdlib |
| `src/ghsci/api/routes/admin.py` | `POST/GET/DELETE /admin/invites` · `GET/PATCH/DELETE /admin/users` · `POST /admin/projects/{id}/owner` (phase 5, via `transfer_service`) |
| `docs/adr/0004-multi-user-auth.md` | records D1–D4 — already written (Accepted, 2026-08-07) |
| `docs/adr/0005-single-worker-api-retained.md` | records D8 and the §8.3 finding — already written (Accepted, 2026-08-07) |

**Two module-boundary corrections**, both cases of a file drifting into `auth/` because auth prompted it:

- **`user_uploads_root()` is not authentication, it is upload path resolution.** It belongs in the existing `src/ghsci/uploads.py` next to the sandbox validator it parameterises (`uploads.py:98-180`), taking `user_id` as an argument. Putting it in `auth/` would make `uploads.py` import `auth/`, inverting the dependency: uploads is a lower layer.
- **`require_project` belongs in `api/dependencies.py`, not `auth_dependencies.py`.** It resolves the project through `_owned_project`, which lives there beside `open_readable_project_backend`; splitting a project-loading dependency across two modules means a reader chasing "how is a project resolved" reads two files. `auth_dependencies.py` answers *who is calling*; `dependencies.py` answers *what may they touch*. It imports `CurrentUserDep` — one direction, no cycle.

### 9.2 Backend — modified

| Path | Change |
|---|---|
| `settings/deployment.py` | `StorageSettings.auth_db_path`, derived from `data_dir` alongside `_derive_db_paths_from_data_dir` (`:81-93`); `AuthSettings`: **`mode`** (`disabled`/`bootstrap`/`enforced` — §4.0), **`secret_key`** (≥32 bytes, startup failure if mode≠disabled and unset — §4.8), **`totp_encryption_keys`** (versioned ring, same startup rule — §4.9), `sentinel_path` (default `/opt/ghsci/.auth-enforced`), `cookie_name` (`__Host-ghsci_session` in production — §4.2), `cookie_secure`, `session_idle_ttl_s` / `session_absolute_ttl_s` (7 d / 30 d) plus the admin pair (12 h / 7 d), `invite_ttl_s` (7 d), `public_base_url`, `google_client_id/secret`, `github_client_id/secret`, `allowed_email_domains` (empty = no restriction), `login_rate_limit_*`; plus `executor.max_concurrent_applies` |
| `src/ghsci/uploads.py` | add `user_uploads_root(deployment, user_id)` here rather than in `auth/` (§9.1) |
| `openapi.json` / `schema.d.ts` | no hand-editing — declaring `require_session` via **`fastapi.security.APIKeyCookie`** (§2.6) makes FastAPI emit `securitySchemes` + per-operation `security` on its own. Regenerate with `make dump-openapi` → `npm run generate:api`. Today all 50 paths declare none. |
| `storage/manager.py` | `open_auth_store()` alongside `open_global_backend()` / `open_control_plane()` — a third process-singleton handle, same memo pattern (`:46,67`) |
| `storage/sqlite/repositories/__init__.py` | export `SqliteIdentityRepository` |
| `api/app.py` | mode-conditional mounting of `auth_router` (phase 1) + `admin_router` (phase 2) per §4.0; `dependencies=[Depends(require_session)]` on the 18 protected `include_router` calls (of the 19 at `:381-399`, all but `health_router`) plus `admin_router`; move `require_shared_maintenance_lease` (§4.1); startup assertions incl. the symmetric sentinel check (§4.0); wire `app.state.auth_store` / `app.state.sessions` |
| `api/maintenance_service.py` | **no change** — confirm `auth.sqlite` is absent from the `ResetTarget` list (`:162-268`) and add a test asserting it stays absent |
| `api/dependencies.py` | ownership check in `_owned_project`, run inside the `gate.run` calls of `require_project` and `open_readable_project_backend` — no extra round trip |
| `api/routes/projects.py` | list via `list_projects_for_owner` (§5.1); `create_owned_draft` on `create_if_absent`; `AuthorizedProjectDep` on the direct-backend routes `:207,227,254,280` |
| `api/routes/workflow.py` | ownership on `:340,381,638,671`; `created_by` at `:504,527`; carry `owner_id` through the mirror at `:443` |
| `api/routes/system.py` | every route `Depends(require_admin)` |
| `api/routes/incidents.py` | ownership resolution for the indirect routes |
| `api/routes/uploads.py`, `routes/gtfs.py:194`, `api/region_service.py:253`, `launch/run_launcher.py:66,94` | per-user uploads root (§6.1) |
| `workflow/phase_thunks.py:122,156,316,362`, `workflow/progress.py:234` | `created_by` = user id; worker `uploads_dir`; assert the invariant |
| `workflow/launchers.py` | `max_concurrent_applies` semaphore (§8.4) |
| `storage/interfaces/project_config.py` + both adapters | `list_projects_for_owner(owner_id)`; draft creation splits into `create_owned_draft(..., owner_id: str)` / `create_legacy_unowned_draft(...)` — **no defaulted owner parameter** (§5.1); the legacy variant asserts the sentinel is absent and exists only for `disabled` mode |
| `pyproject.toml` | `authlib>=1.7.2`, `argon2-cffi>=25.1`, `pyotp>=2.9`, `cryptography`; package-data gains `migrations/v1/auth/*.sql` and the blocklist file; regenerate `uv.lock` |
| `.env.example`, `docs/DEPLOY.md`, `INSTALL.md`, `17_API_DESIGN.md`, `16_SECURITY_AND_DEPLOYMENT.md` | **required** — `tests/unit/test_docs_parity.py` fails the build on undocumented `/api/v1/*` paths and on `GHSCI_<SECTION>__<FIELD>` names that don't exist |
| `openapi.json` | regenerate (`make dump-openapi`) → `npm run generate:api` |
| `deploy/systemd/ghsci-api.service`, nginx config, `deploy/reset-db.sh` | OAuth secrets via `EnvironmentFile`; `--proxy-headers --forwarded-allow-ips=127.0.0.1` on `ExecStart` **in phase 1** and nginx **overwriting** `X-Forwarded-For` with `$remote_addr` (§4.8); an explicit comment in `reset-db.sh` that `auth.sqlite` is **never** removed (§5.2) |
| `deploy/release.sh`, `deploy/switch.sh` | release manifest gains `supports_auth_enforcement=true` (phase 6); post-sentinel, `switch.sh` refuses a release whose manifest lacks it (§4.0) |

### 9.3 Frontend

**New:** `lib/stores/auth.svelte.ts` (runes singleton, **no import-time fetch**, identity-generation counter so a late response from user A can never populate user B's stores, `visibilitychange` + periodic `/me` revalidation, `pending_mfa` resume — §4.9) · `lib/stores/resetAll.ts` · `routes/(auth)/+layout.svelte` (no top bar, no project guard) · `routes/(auth)/login/+page.svelte` (password → TOTP → recovery-code steps) · `routes/(auth)/invite/+page.svelte` (**no `[token]` param** — the token arrives in the URL fragment, is stripped with `history.replaceState`, and travels by POST — §4.5) · `lib/components/nav/AccountMenu.svelte` · `routes/admin/+page.svelte` · `lib/nav/authPaths.ts`

**Design system: the new surfaces use the existing kit, not a new one.** Everything above is built from the shadcn-svelte primitives already owned in `lib/components/ui/` (bits-ui + tailwind-variants + `@lucide/svelte` — the UI-kit row at `18_FRONTEND_ARCHITECTURE.md:23`), Svelte 5 runes, and the app's Tailwind theme. The `(auth)` group drops the top bar but is **not a separate visual world**: same `button` / `input` / `label` / `inline-message` primitives, same theme behavior. The admin page composes what exists — `status-pill` for user status, `confirm-dialog` for disable / delete / transfer, `sonner` for outcomes, `skeleton` for loading. A primitive the kit lacks (e.g. a table for the user list) is added the shadcn-svelte way — `npx shadcn-svelte add`, copied into `ui/`, owned in-repo — never as a new UI dependency. Provider sign-in buttons are plain links styled as buttons (§4.4) with inline SVG or bundled icons; no provider brand SDKs, no web fonts (CSP, §4.4).

**Modified:**

| Path | Change |
|---|---|
| `lib/api/client.ts` | `.use()` middleware — 401 → `/login?next=…`, exactly once, no loop, **with an explicit exclusion policy**: `/auth/*` responses never redirect (`/auth/me` transitions the store to anonymous; login, invite, password and OAuth errors render in-page), and `next` is validated app-relative. This 10-line file is the single injection point for ~95% of traffic. |
| `routes/+layout.svelte` | session gate before children; `queryClient.clear()` on identity change |
| `routes/+page.svelte:34-85` | the `catch {}` at `:58` swallows a 401 into "stay on the picker" — must distinguish |
| `lib/stores/project.svelte.ts:113-136` | **remove the constructor's `void this.hydrate()`** — an unauthenticated GET fired at module-import time, before any session can exist. Move to `resumeIfAuthenticated()` called by the root layout after the session resolves. |
| `lib/stores/project.svelte.ts:149-156` | `close()` delegates to `resetAllClientState()` |
| `lib/components/nav/AppTopBar.svelte:131-162` | account menu in the existing dropdown |
| `routes/projects/[project_id]/settings/reset/+page.svelte` | admin-gate the system actions |
| `vitest-setup-client.ts` | its comment documenting the import-time `hydrate()` goes stale |
| `svelte/tests/e2e/fixtures.ts:17,25` | calls the API with bare `fetch`, no credentials — starts 401ing at phase 2, not phase 3 |

**`resetAllClientState()` must clear five localStorage keys, four in-memory singletons, and the query cache** — every one leaks across users on a shared browser today:

| Key | Store | Source |
|---|---|---|
| `ghsci_current_project_id`, `ghsci_current_project` | `projectStore` | `stores/project/persistence.ts:11-12`, singleton `project.svelte.ts:470` |
| `ghsci_map_prefs` | `prefsStore` | `preferences.svelte.ts:21`, singleton `:121` |
| `ghsci_onboarding` | `onboardingStore` | `onboarding.svelte.ts:13`, singleton `:64` |
| `ghsci_explore_layers_v2` | module-level | `exploreLayerVisibility.ts:14` |
| — | `workflowActivity` (in-memory) | `lib/workflow/activity.svelte.ts:25` |

Query keys (`lib/api/queryKeys.ts`) are **not** namespaced by user — `queryClient.clear()` on identity change is equivalent and one line, versus churn across ~14 factories and ~20 call sites for no behavioural difference in a SPA that reloads on login.

### 9.4 API contract — the shapes the plan builds to

Errors are RFC 9457 problem+json everywhere (domain errors from `auth/`, translated in `api/auth_errors.py`). "Generic 401" = one `invalid_credentials` problem, byte-identical for unknown email, wrong password and disabled account, with §4.8's timing equalisation. Every auth route can additionally answer **503 `auth_unavailable`** when the identity store is down (§4.2) — documented once here rather than per row — and every sensitive auth response carries `Cache-Control: no-store` (§4.9). This table is also the source for the `17_API_DESIGN.md` update the parity gate forces.

| Route | Auth | Request | Success | Errors |
|---|---|---|---|---|
| `POST /api/v1/auth/login` | public | `{email, password}` | `200` user `{id, email, display_name, role, mfa_required}` + `Set-Cookie` — an **admin** receives a `pending_mfa` session and `mfa_required: true`; TOTP verification completes login (§4.9) | generic `401` · `429` |
| `POST /api/v1/auth/totp/enroll` | mfa_challenge | — | `200 {provisioning_uri, recovery_codes}` — once, `no-store` | `409` already confirmed |
| `POST /api/v1/auth/totp/verify` | mfa_challenge | `{code}` or `{recovery_code}` | `200` user + rotated `Set-Cookie` (full session) | generic `401` (bad/replayed code) · `429` |
| `POST /api/v1/auth/logout` | session | — | `204`, session deleted, cookie cleared; idempotent — no valid session still returns `204` + cleared cookie | — |
| `GET /api/v1/auth/me` | session | — | `200` user | `401`, never a redirect |
| `PATCH /api/v1/auth/me/preferences` | session | `{ui_language}` — an offered app language (`/catalog/languages`) or `null` to follow the browser | `200` user | `400` not offered · `401` |
| `POST /api/v1/auth/me/export` | session, rate-limited per account and in all (`data_export_max_*`) | — | `200` JSON attachment, `no-store`: the account record, sessions (times and state — never the id or the keyed address/browser hashes), OAuth links, personal access tokens (name, scopes and dates, revoked ones until the sweep — never the token, its keyed hash or its public id), access requests from the address, invitations sent and received, projects (names, dates, bytes on disk) and uploads (names, sizes, dates). No password hash, TOTP secret, recovery-code hash or token: the export DTOs have no field for one. Security events are journal lines this process does not read, and the file says so (`audit_log.included: false`) | `401` · `429` |
| `GET /api/v1/auth/me/deletion` | session | — | `200 {projects, reauthentication, reauthenticated, last_admin, backup_retention_days}` — what `DELETE /me` would take and what it will ask for, so the confirmation can say it | `401` |
| `DELETE /api/v1/auth/me` | session + re-authentication | `{confirm_email, current_password?}` | `202` `UserDeletionOut` and a cleared cookie. The **same** freeze `DELETE /admin/users/{id}` performs (`freeze_account`): sessions and personal access tokens revoked, live invites revoked, the account disabled, its projects captured — then the projects, their data and its uploads are deleted on the durable ledger, which the console shows and can resume. Re-authentication: an administrator needs recent MFA (§4.9, the console's prompt); an account with a password types it, behind the login buckets; an account with neither must have signed in within `recent_mfa_window_s` | `400 confirmation_mismatch` · `401` wrong password · `403 recent_mfa_required` · `403 recent_sign_in_required` · `409 last_active_admin` · `409 transfer_in_flight` · `429` |
| `GET /api/v1/privacy` | public, every mode | — | `200` the privacy notice's facts: the operator's `GHSCI_PRIVACY__*` statements (`null` = not stated) and the retention the code enforces (§4.2 TTLs, the 900 s sweep, the access-request and invite sweeps) | — |
| `POST /api/v1/auth/invites/probe` | public, rate-limited | `{token}` (from the URL fragment — §4.5) | `200 {email, role, expires_at, existing_account}` + the one-shot invite-flow cookie; `existing_account` drives the accept page's create-vs-reset heading | `404`, one shape for unknown / expired / revoked / redeemed · `429` |
| `POST /api/v1/auth/invites/accept` | public, rate-limited | `{token, password?}` | `200` user + `Set-Cookie` — creates the account, or resets the existing one's password (§4.5); an admin account proceeds to the TOTP step | `400` invalid-token, one shape · `400` password bounds/blocklist · `429` |
| `POST /api/v1/auth/password` | session | `{current_password?, new_password}` — `current_password` required iff a hash exists (an OAuth-only user sets their first) | `204`; session rotated (new cookie), all others revoked | `401` wrong current · `400` bounds |
| `GET /api/v1/auth/oauth/{provider}/start` | public | optional `next` (validated app-relative); consumes the invite-flow cookie when present (§4.5) | `302` to the provider; transaction row created; binding cookie set (§4.6a) | `404` unknown/unconfigured provider · rejected on cross-site `Sec-Fetch-Site` |
| `GET /api/v1/auth/oauth/{provider}/callback` | public | provider params | `302` to validated `next` or `/` + `Set-Cookie` (admin → `pending_mfa`, §4.9) | `302` to `/login?error=<slug>` for every failure incl. §4.7 refusals and consumed/replayed transactions — a browser is mid-navigation here, JSON would strand it |
| `GET /api/v1/auth/tokens` | session (never a token) | — | `200 {items, scopes, default_expires_in_days, max_expires_in_days, reauthentication}` — `items` are `{id, name, prefix, scopes, created_at, expires_at, last_used_at, expired}`, never the token; `reauthentication` is `authenticator` / `password` / `unavailable`, what creating one will ask for (§4.10) | `401` · `403 token_not_accepted` |
| `POST /api/v1/auth/tokens` | session (never a token), re-authenticated | `{name, scopes, expires_in_days?, current_password?}` | `201` the listed fields + `token` — the raw value, once, `no-store` | `401` wrong password · `403 recent_mfa_required` · `403 password_required` · `400` expiry out of range · `409 token_limit_reached` · `429` |
| `DELETE /api/v1/auth/tokens/{token_id}` | session (never a token) | — | `204`; the token's next request is refused | `404 token_not_found`, one shape for unknown, revoked and another account's |
| `GET /api/v1/auth/providers` | public | — | `200 {providers, signup}` — only **fully configured** providers appear; `signup` is true when mail is configured (`mail.mode=smtp` and `auth.public_base_url` set), so the login page shows Create account, else Request access (§4.5, §4.6a) | — |
| `POST /api/v1/auth/signup` | public, rate-limited per IP (own bucket), globally (shared with access requests) and per address | `{email, password, company?}` (`company` = honeypot) | `202 {"status":"accepted"}` for every address; an approved one is mailed a confirmation link, and an existing account that it exists, from a background task (§4.5) | `400` password bounds · `404` mail not configured · `429` |
| `POST /api/v1/auth/signup/confirm` | public, rate-limited | `{token, password}` (token from the URL fragment; the password chosen at sign-up) | `200` user + `Set-Cookie` — the member account is created and signed in | `404 signup_link_invalid`, one shape for unknown / used / cancelled / expired link, wrong password (link not consumed), approval no longer live, or an account already there · `429` (also after 5 wrong passwords on one link) |
| `POST /api/v1/auth/password-reset` | public, rate-limited per IP and globally, silently per address | `{email}` | `202 {"status":"accepted"}` for every address; an active account is mailed a link from a background task (§4.5) | `404` mail not configured · `429` |
| `POST /api/v1/auth/password-reset/confirm` | public, rate-limited | `{token, password}` (token from the URL fragment) | `200` user + `Set-Cookie`; every other session and access token of the account is revoked | `400` password policy · `404 reset_link_invalid` · `429` |
| `POST /api/v1/admin/invites` | admin, recent-MFA | `{email, role, purpose}` | `201 {id, invite_url, delivery, expires_at}` — the raw token appears here, once; `delivery` is `manual`/`sent`/`failed` and a failed send is still a `201` | `409` pending invite exists · `400` domain not allowed · `429` + `Retry-After` |
| `POST /api/v1/admin/invites/{id}/resend` | admin, recent-MFA | — | `200 {id, invite_url, delivery, expires_at}` — rotates the token on the **same** row and returns the new URL, always: the previous link is already dead, so this response is the only place the working credential exists | `404` · `409` `invite_not_live` with `context.state` ∈ {`accepted`, `revoked`, `superseded`, `expired_beyond_extension`} · `429` + `Retry-After` |
| `GET /api/v1/admin/invites` | admin | — | `200` list — no tokens; hashes never leave the DB | — |
| `DELETE /api/v1/admin/invites/{id}` | admin | — | `204`, pending only | `404` |
| `GET /api/v1/admin/users` | admin | — | `200` list `{id, email, display_name, role, status, created_at, last_login_at}` | — |
| `PATCH /api/v1/admin/users/{id}` | admin, recent-MFA | `{role?, status?}` | `200`; `status='disabled'` revokes all sessions (a running workflow finishes — §5.1); promotion to admin revokes sessions and forces TOTP enrollment | `409` would demote or disable the **last active admin** (checked inside the transaction) |
| `DELETE /api/v1/admin/users/{id}` | admin, recent-MFA | `{confirm_email}` | `202` `UserDeletionOut` — the account and everything it owns, on the durable ledger (§11a) | `400` confirmation mismatch · `409` self-deletion (an account closes itself with `DELETE /auth/me`) · `409` last active admin · `409` transfer in flight |
| `POST /api/v1/admin/projects/{id}/owner` | admin, recent-MFA | `{user_id}` | `202` — starts/resumes the §6.5 durable transfer (phase 5); response carries the operation id | `404` project · `400` target not an active user · `409` non-terminal workflow |

The **last-active-admin guard** is a rule, not a nicety: without it one `PATCH` permanently locks every admin surface — and bootstrap refuses to help, because an admin row still exists (§4.5). Named test in §11.

---

## 10. Phases

Engineer-days for one developer fluent in this codebase, including tests and review.

| Phase | Work | Checkpoint | Days |
|---|---|---|---|
| **0 — Seams** | Move `require_shared_maintenance_lease` to the 18 non-health `include_router` calls (19 at `:381-399` minus `health_router`). Add `AuthSettings` with `mode: "disabled"` (§4.0). Add `tests/_support/route_policy.py` and its structural coverage test (§5.1a) with every route classified legacy-public. | Full suite green, `openapi.json` byte-identical, **zero runtime change**. Separately revertable; de-risks the §4.1 blocker. | 1–2 |
| **1 — Identity core + MFA lifecycle** | `migrations/v1/auth/0001_identity.sql` (all nine §7 tables) · `interfaces/identity.py` · `SqliteIdentityRepository` · pooled `auth_store.py` (§4.2) · `StorageManager.open_auth_store()` · `passwords` (NFC/15/128/blocklist/semaphore) · `sessions` (pending_mfa, generation) · `totp.py` (§4.9, key ring, recovery codes) · `cookies` · **secret + TOTP-key startup assertions, symmetric sentinel check (§4.0), session rotation, dummy-verify timing, `ratelimit.py` (§4.8)** · domain errors + `api/auth_errors.py` translation · `routes/auth.py` (login/logout/me/probe/accept/password/TOTP) · mode-aware `require_session` as sync `def` · bootstrap CLI · `Origin`/`Sec-Fetch-Site` check · **documentation app factory + three-surface schema tests (§4.0)** · `--proxy-headers` + nginx XFF overwrite (§4.8). Mounts `auth_router` only. | `GHSCI_AUTH__MODE=bootstrap` on a dev box; bootstrap an admin; `curl -c` login → TOTP enroll/verify → `/me` → logout. Then `make reset-data` and confirm **the login still works**. Confirm 11 bad passwords back off and a good one clears it; TOTP replay dies; six mode/sentinel startup combinations behave per the §4.0 table. **No route protected yet**; suite passes unchanged in `disabled`. | 7–9 |
| **2 — Authorization** | `AuthorizedProjectDep` in the two loaders · typed indirect deps (§5.1) · `list_projects_for_owner` + `create_owned_draft` split · every route classified for real in the registry · system routes `system_admin` · `admin.py` (**no transfer endpoint** — §6.5 ships whole in phase 5) · `bootstrap`-503 semantics · `--adopt-unowned` backfill · registry `public` set shrinks to exactly the §5.1a list | Two users, two projects; each **404s** on the other's project across the full e2e matrix, including per-family indirect fixtures with the *other* user's valid workflow/run/incident ids. `/system/reset` 403s for a member. `bootstrap` mode answers 503 on project APIs, writes included. | 3–4 |
| **3 — Frontend** | `authStore` (identity generation, revalidation, `pending_mfa` resume) · 401 middleware with the `/auth/*` exclusion policy · `(auth)` group · login + TOTP + invite pages (fragment → `replaceState` → POST probe) · root-layout gate · **fix `ProjectStore` import-time `hydrate()`** · `resetAllClientState()` · account menu · admin page (TOTP status, recent-MFA prompts) · maintenance admin-gate | In a browser: invite → accept → set password (15+) → TOTP (admin) → picker shows only your projects → sign out → every localStorage key gone, `queryClient` empty, back button leaks nothing, fragment absent from history. Staging only — production stays `disabled`. | 4–5 |
| **4 — OAuth** | Authlib registry over `auth_oauth_transaction` (§4.6a) · `/oauth/{provider}/start` + `/callback` with PKCE, nonce, binding cookie, consume-before-exchange · GitHub `/user/emails` handling · linking rules · invite-flow consumption · provider capability endpoint · provider buttons as **links** | Same account reachable by password, Google and GitHub (stubbed provider in CI). Replay, mix-up, nonce and binding-mismatch cases all die. The instrumented pool proves **no SQLite transaction is held across provider I/O**. **`cspGuard` green on the login page** — this is what proves §4.4 in production, not reasoning. | 3–4 |
| **5 — Isolation hardening + cutover data** | `migrations/v1/control_sqlite/0005_project_isolation.sql` (§7.2) · per-user uploads root through all four entry points · **`migrate_uploads` (§6.1a)** · **transfer service + admin endpoint together (§6.5)** · `created_by` = user id at the 7 sites · worker `uploads_dir` + invariant assert · lifecycle integration for the new tables (§7.2) · optional codename randomisation | A uploads a boundary, copies the returned path into B's config → apply fails with `UnresolvableConfigError` naming the sandbox — likewise for A's historical flat path, a path from an old snapshot, and symlink/traversal variants. Transfer survives crash/resume. `workflow_runs.created_by` names a real user. Dry-run migration report on a copy of production data. | 4–6 |
| **6 — Operations** | Docs (parity gate) · **`ghsci.auth.activate` + sentinel + release-manifest/`switch.sh` refusal (§4.0)** · external backup timer + supported restore command (§12) · OAuth secrets in the `EnvironmentFile` · `reset-db.sh` warning · session sweep on the existing 900 s loop · structured audit events + log-hygiene test · lock-out-a-user runbook · **the global concurrent-apply cap (§8.4)** · the §8.4 tuning + operating envelope into `DEPLOY.md` | Operator can lock a user out in one call — the disabled user's next request 401s while auth stays on for everyone else; five simultaneous applies queue instead of OOMing; activation refuses every invalid precondition; `switch.sh` refuses a pre-auth release once the sentinel exists; restore drill invalidates all prior sessions. | 2–3 |

**Total ≈ 24–33 engineer-days (~5–7 weeks).** Phases 0–2 are the security value; 3 the usability value; 4 is a requirement but independently shippable; **5 closes the real isolation hole and must not slip.**

**Production reaches `enforced` only through the §4.0 activation command, after phase 6 and the full cutover sequence below** — never by editing the env var, and never between phases (enabling enforcement before phase 3 would lock every browser out with no login page; before phase 5 it would launch multi-user isolation with the §6.1 uploads hole still open). All phases merge and deploy dark in `disabled`; `bootstrap` exists only inside the cutover maintenance window.

**The production cutover sequence** (rehearsed once on staging, end-to-end, before the real one):

1. Deploy phase 6, `disabled`. 2. Enter the maintenance window. 3. Start in `bootstrap` — project APIs 503. 4. Bootstrap CLI → first admin + invite. 5. Admin accepts, sets password, **confirms TOTP**. 6. Create the remaining invites. 7. `--adopt-unowned` → the confirmed admin. 8. Admission barrier → drain → stop the API. 9. `migrate_uploads` (dry-run, then real). 10. Verify no workflows/worker leases and the ownership invariants. 11. Final pre-cutover backup, verified. 12. `ghsci.auth.activate` (exclusive lifecycle lock; writes the sentinel). 13. `GHSCI_AUTH__MODE=enforced`. 14. Start the API. 15. Deployed isolation + auth smoke tests.

---

## 11. Verification

`tests/conftest.py` defines no fixtures by design; everything is a **context manager in `tests/_support/`**, matching `control_plane.py` / `duckdb_backend.py` / `live_server.py`.

**New support helpers:** `tests/_support/identity.py` — `auth_store(tmp_path)` yielding an identity store over a temp `auth.sqlite` with a seeded admin + member, and `authenticated_client(app, user)` yielding an `httpx.Client` with the session cookie; composes with `live_server` and is **independent of `control_plane(...)`**, which is the point of the split. `tests/_support/auth_http.py` — login/logout/invite helpers, mirroring `workflow_http.py`.

| Tier | Tests |
|---|---|
| **2 unit** | password round-trip + `needs_rehash` · **session id hashed at rest** (assert the raw cookie value never appears in the DB file bytes) · expiry arithmetic incl. the absolute cap · `auth/linking.py` table-driven **including every GitHub private/unverified-email case** · `Origin`/`Sec-Fetch-Site` matrix · **the §5.1a structural route-policy test** (missing/duplicate/stale/conflict — the one that keeps the design honest) · **the six mode×sentinel startup combinations (§4.0)** · **the three-surface OpenAPI test** (§4.0 — `disabled` absent / `bootstrap` present / canonical `enforced` complete) · **§4.8 set: session id changes on login / invite-accept / password-change / TOTP-verify (fixation); `ip_hash` differs under two different secrets (proves HMAC, not bare hash); startup fails when mode≠disabled with no `secret_key` or no TOTP keys; login rate-limit buckets back off, clear on success, evict when bounded; reservation precedes the hash; unknown-email login performs a dummy verify through the same semaphore; semaphore timeout yields 429/503; NFC precedes the 15-char/128-byte bounds; blocklisted passwords rejected** · **§4.9 set: `pending_mfa` reaches only `mfa_challenge`/`session_any`; TOTP same-time-step replay rejected; recovery-code reuse rejected; key-ring decrypts old versions and encrypts with the active one; `no-store` on sensitive responses; caplog scan finds no secret/QR/recovery material** · pool exhaustion → 503 `auth_unavailable`, not 401 · extend `test_no_sync_db_on_loop.py`'s `_DB_ATTR_ROOTS` · `test_docs_parity.py` will fail until docs are updated (intended forcing function) |
| **3 contract** | `test_identity_repository_contract.py` — only SQLite implements `IdentityRepository`, so **not** parameterized over `CONTROL_PLANE_BACKENDS`, but written **against the Protocol, not the class**, so a future second adapter inherits the suite for free |
| **4 integration** | `test_uploads_isolation.py` — A's path in B's config → `UnresolvableConfigError`; the *same* path in A's own config succeeds; **B is also refused A's historical flat path, a path copied from an old snapshot, and symlink/traversal/canonicalization variants (§6.1a)** · `test_uploads_migration.py` — attributable shared files duplicate, ambiguous ownership fails naming the path, idempotent re-run, quarantine excluded from allowlists · `test_ownership_transfer.py` — crash/resume at each state, uploads copied, destination-inactive refused, 409 during a workflow, DuckDB-authoritative reconciliation · **stale-mapping test** — a `legacy_upload_mapping` row from a deleted project authorizes nothing for a new project (§7.2) · `test_worker_job_scoping.py` — a `WorkerJob` built from a workflow carries the owner's `uploads_dir` and `created_by`, and never the quarantine root · **`test_reset_preserves_identity.py`** — run a factory reset **and** the offline reset target list; assert `auth.sqlite` still exists, the seeded user still authenticates, and the sentinel is untouched. This is the regression net for §5.2, and it is the test that stops someone helpfully adding `auth.sqlite` to `ResetTarget` later. · **OAuth transaction boundary** — an instrumented pool asserts no SQLite transaction is open during the stubbed provider exchange (§4.6a) |
| **5 e2e** | `test_auth_flow.py` (bootstrap → invite probe/accept → login → TOTP → me → logout over `live_server`; then re-invite the same address → accept resets the password and revokes every other session; an **expired** pending invite is revoked-and-replaced, not stuck) · **`test_project_isolation_matrix.py`** parameterized over every `/api/v1/projects/{id}/…` path **read from `openapi.json`**, asserting 404 (never 403) for a non-owner — so a project route added later without auth fails automatically · **per-family indirect-resource tests** with the *other* user's valid workflow/run/incident ids (OpenAPI cannot mint those — hand-built fixtures per family, §5.1) · **`test_bootstrap_mode.py`** — project APIs 503 for reads and writes in `bootstrap`; admin identity surfaces work · OAuth stub flows: login-no-invite · invite-bound · expired/revoked invite · binding mismatch · concurrent tabs · invite-flow replay · transaction replay · provider mix-up · bad nonce (§4.6a) · `test_admin_only_system_routes.py` · `test_last_admin_guard.py` — the last active admin can be neither disabled nor demoted, raced concurrently (§9.4) · **`test_api_fallback.py`** — `GET /` with `NAVIGATION_HEADERS` (`tests/_support/spa.py`) returns 200 HTML with no session; the direct regression test for the §4.1 blocker, **required from phase 0** |
| **vitest** | `authStore` transitions · `resetAllClientState()` clears all six keys and all five singletons (assert against a hardcoded key list so a *new* store without a reset entry fails) · 401 middleware redirects exactly once, no loop · `projectStore` no longer fetches at module import (only testable after the constructor fix) |
| **Playwright** | a `session` fixture alongside `cspGuard`, seeding via `context.addCookies` so the existing `project` fixture keeps working · a login-page test relying on the auto-applied `cspGuard` to prove the OAuth buttons trip nothing · a sign-out test asserting `localStorage` is empty afterwards · an invite-page test asserting the fragment is stripped from `location` and absent from history after `replaceState` (§4.5) |

**Manual end-to-end on a dev box:**

```bash
make dev
```

```bash
python -m ghsci.auth.bootstrap --email you@unito.it --adopt-unowned
```

Then in a browser: open the printed invite URL → set a password → land on the picker → confirm the 3 adopted projects appear → open a second browser profile, accept a second invite → confirm it sees **no projects**, only the first-project page (§6.4), and that a direct URL to the first user's project renders the not-found panel, not a 403.

---

## 11a. What account deletion keeps, and what it destroys

The retention contract (§7.2). Deletion is durable, resumable and
**uncancellable** — a half-deleted account cannot be un-deleted, so a cancel
affordance would be a lie.

| Data | Policy |
|---|---|
| Sessions | Revoked at freeze |
| Credentials, OAuth links, TOTP, recovery codes | Removed at finalization (FK cascade from `auth_user`) |
| Project databases, artifacts, uploads under `u/<id>` | Removed during deletion |
| Invitations **addressed to** the target | Live ones revoked at freeze; all deleted at finalization |
| Invitations **issued by** the target to others | Retained with `invited_by = NULL` — revoking would lock out third parties who did nothing wrong |
| Access requests for that address | Anonymized: the queue keeps its shape, the address goes |
| Audit events | Opaque user id and operation id only — never the raw address |
| `created_by` on projects and workflows | Retained as opaque historical ids; the UI renders "Deleted user" |
| Pre-cutover files in the FLAT uploads root | **Not deleted.** Another user's immutable snapshot may reference the same file through `legacy_upload_mapping`, and transfer copies rather than moves |
| Shared cache payloads | Retained under normal cache policy once ownership references are gone |
| Backups | Per backup retention, which the operator states as `GHSCI_PRIVACY__BACKUP_RETENTION_DAYS` and the deletion confirmation quotes. **The UI must not promise immediate removal from historical backups.** A restore of an identity backup taken before the deletion brings the account back; the operator deletes it again (docs/DEPLOY.md, "Requests made by email"). |

The deletion operation itself outlives its target: `auth_user_deletion_operation`
holds no foreign key to `auth_user`, so the status resource stays readable after
the account and its projects are gone.

**Who can start it.** An administrator, for another account
(`DELETE /admin/users/{id}`), or the account itself (`DELETE /auth/me`, from
Preferences → Account). Both call one `freeze_account`, so there is one
deletion, one ledger and one set of refusals; the self-service path adds the
account's own re-authentication (§9.4) and records the account as its own
actor. An administrator may close their own account the same way unless they
are the last active one — the freeze's last-admin guard refuses that, which is
the case where nobody would be left to resume a stuck deletion. The signed-out
account cannot follow the ledger, so the page shows the 202's state through the
same `UserDeletionProgress` the console uses, without polling.

## 12. Operations

- **Rate limits are specified in §4.8**, not here — they are a control, not an operational nicety.
- **Auth events are logged, structured** — each with an event name, actor id, target id, request correlation id and outcome, through the existing logging, no new sink: login success/failure (failure logs `email_normalized` and the bucket state, never a password), invite created/redeemed (with `purpose`), password changed, TOTP enrolled/verified/recovered, sessions revoked, role/status changed, ownership transfer started/completed, activation. Raw email appears only where necessary. This is the trail a brute-force post-mortem and GDPR accountability both read — and the log-hygiene test (§11) proves no secret material rides along.
- **Access logs stay on the box** — good practice regardless, and since §4.5 moved invite tokens into URL fragments and OAuth state into POST-consumed transactions, no auth secret appears in an access log to begin with.
- **`GHSCI_AUTH__SECRET_KEY`** goes in the systemd `EnvironmentFile` alongside the OAuth client secrets, never in the repo. Generate with `python -c "import secrets;print(secrets.token_urlsafe(48))"`. Rotating it invalidates in-flight OAuth flows and makes stored `ip_hash`/`ua_hash` incomparable — **it does not log anyone out** of the browser. It does end every personal access token (§4.10); their owners create new ones. Put both sentences in the runbook so nobody is afraid to rotate it, and nobody is surprised by the scripts that stop.
- **`GHSCI_AUTH__TOTP_ENCRYPTION_KEYS`** is a separate secret with its own rotation story (§4.9): add a new active key, keep the old one readable, re-encrypt on use, retire when no credential names it. Rotating the session secret must never touch TOTP credentials, and vice versa.
- **Break-glass** — losing the last administrator's TOTP device, or recovering from a bad activation — is an offline, on-box, documented procedure (stop the API, operate on the store directly under the lifecycle lock, restart); it is deliberately not an API path.
- **Disable a user:** `PATCH /admin/users/{id}` status → `disabled` + revoke all sessions and personal access tokens. One call. **Prefer this to deletion** — ownership and run attribution stay intact, and `DELETE` refuses while the user owns projects (§5.1).
- **Onboarding a group:** Admin → Invitations → Approve emails, then send the one-line message.
- **Mail must be configured for Create account** — `mail.mode=smtp` **and** `auth.public_base_url` (the confirmation link must be absolute). If either is missing, the login page offers Request access instead, and approved colleagues without Google or GitHub need a link (Resend on their row). A failed confirmation email is audited as `auth.signup.mail` with `outcome=failure`; the colleague simply creates the account again.
- **Locked-out user (forgot password):** where mail is on they use **Forgot password?** themselves. Otherwise, or for an administrator without an authenticator, issue a fresh invite to the same address (§4.5); accepting it sets a new password and revokes every other session. Nothing new to operate.
- **Session sweep** on the existing 900 s periodic loop (`app.py:503`).
- **Provider registration (one-time):** Google Cloud Console + GitHub Developer Settings; callback URL `<public_base_url>/api/v1/auth/oauth/{provider}/callback`, registered byte-exact (§4.4). Scopes: Google `openid email profile` via OIDC discovery; GitHub `read:user user:email` (the `/user/emails` call in §4.7 needs the latter). Client ids and secrets go in the `EnvironmentFile` (§9.2).
- **Backups run outside the serving process.** An in-app `VACUUM INTO` on the request loop is contention in the wrong place and a local copy protects against nothing that matters. A **systemd timer** (or deploy-side command) uses SQLite's online-backup API: write to a temp file → `fsync` the file **and its directory** → `PRAGMA integrity_check` → atomic rename → `chmod 600` → rotate with explicit retention → copy off-host, encrypted. It covers `data/auth.sqlite` (the one file whose loss means re-inviting every user) **and `global.sqlite`** (the §7.2 mapping catalog, required to interpret historical snapshots safely). The backup directory survives resets and is readable by neither web nor worker processes.
- **Restore only via the supported command.** It restores the file, re-mirrors the activation marker from the sentinel (§4.0), and **bumps the auth generation — every session and outstanding OAuth transaction that predates the restore dies.** A raw file copy is explicitly unsupported: it would resurrect old sessions and desynchronize the marker. Drill the restore before cutover and periodically after.
- **Rollback after cutover is constrained, permanently.** The pre-auth releases still on disk would serve every project to anyone. Once the sentinel exists, `deploy/switch.sh` refuses any release whose manifest lacks `supports_auth_enforcement`. Emergency rollback = roll to another auth-capable release, or put nginx in maintenance/deny-all first. **Never "temporarily disable auth"** — the sentinel makes that refuse to start, on purpose.
- **Permissions.** `chmod 600`, owned by the service user. It holds Argon2 hashes and session tokens; nothing else in `data/` has that property.
- **Never delete it.** `auth.sqlite` is absent from `api/maintenance_service.py`'s reset targets and must stay absent; `deploy/reset-db.sh` must not touch it (§5.2). `test_reset_preserves_identity.py` enforces both.
- **GDPR:** the privacy notice (`/privacy`, `GET /api/v1/privacy`) states what the app keeps from these settings and what the operator has configured in `GHSCI_PRIVACY__*`; anything unset is shown as not stated. Access and portability are `GET /auth/me/export`; erasure is the §11a deletion, started by the account itself or by an administrator. `ip_hash`/`user_agent_hash` are keyed hashes by design, not addresses, and leave the store with the session. Log retention and address truncation are host files the operator installs (`deploy/journald`, `deploy/nginx/ghsci-privacy-http.conf`, `deploy/logrotate`); requests by email follow docs/DEPLOY.md, "Privacy".

---

## Sources

**Authentication**
- [FastAPI Users — GitHub](https://github.com/fastapi-users/fastapi-users) · [docs](https://fastapi-users.github.io/fastapi-users/latest/) (maintenance-mode status)
- [AuthX](https://authx.yezz.me/) · [GitHub](https://github.com/yezz123/authx) (JWT toolkit; `authx-extra` Redis store)
- [FastAPI Security reference — `APIKeyCookie`](https://fastapi.tiangolo.com/reference/security/) · [source](https://github.com/fastapi/fastapi/blob/master/fastapi/security/api_key.py)
- [Starlette middleware — `SessionMiddleware`](https://starlette.dev/middleware/) (signed client-side cookie) · [FastSession](https://github.com/qualiteg/FastSession) (server-side, in-memory store)
- [Should you really roll your own auth?](https://dev.to/devlawrence/should-you-really-roll-your-own-auth-4dj) · [Rolling your own CIAM](https://ciamweekly.substack.com/p/rolling-your-own-ciam-bad-idea-or) · [Self-hosted auth platforms in 2026 — SuperTokens](https://supertokens.com/blog/self-hosted-auth-solutions-in-2026)
- [Better Auth](https://www.better-auth.com/docs/integrations/svelte-kit) · [Svelte CLI add-on](https://svelte.dev/docs/cli/better-auth) · [Lucia deprecation — sveltejs/kit#12990](https://github.com/sveltejs/kit/issues/12990)
- [Top 5 authentication solutions for secure FastAPI apps in 2026 — WorkOS](https://workos.com/blog/top-authentication-solutions-fastapi-2026) · [6 Best Auth Platforms for Python Developers in 2026 — PropelAuth](https://www.propelauth.com/post/best-auth-platforms-for-python-developers-fastapi-flask-and-django)
- [Authentik vs Authelia vs Keycloak (2026)](https://blog.elest.io/authentik-vs-authelia-vs-keycloak-choosing-the-right-self-hosted-identity-provider-in-2026/) · [Authentik vs Zitadel (2026)](https://wz-it.com/en/blog/authentik-vs-zitadel-identity-provider-comparison/) · [Open Source Authentication in 2026 — Skycloak](https://skycloak.io/blog/open-source-authentication-comparison-2026/)
- [OWASP Session Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) · [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) · [OWASP CSRF Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
- [Please Don't Use JSON Web Tokens for Browser Sessions](https://ianlondon.github.io/posts/dont-use-jwts-for-sessions/)
- [ZITADEL — securing FastAPI with Authlib, OIDC and PKCE](https://github.com/zitadel/example-auth-fastapi) · [SvelteKit SPA authentication — Turtle Dev](https://turtledev.io/blog/how-to-add-authentication-to-sveltekit-spa)
- [GitHub token formats](https://github.blog/engineering/platform-security/behind-githubs-new-authentication-token-formats/) · [RFC 9700 — OAuth 2.0 Security BCP](https://datatracker.ietf.org/doc/rfc9700/)

**Concurrency (§8, background for the deferral)**
- [DuckDB — Concurrency (official docs)](https://duckdb.org/docs/current/connect/concurrency) · [DuckDB FAQ](https://duckdb.org/faq) · [Concurrent READ_ONLY with one READ_WRITE — discussion #14676](https://github.com/duckdb/duckdb/discussions/14676) · [Connecting from multiple processes — discussion #5946](https://github.com/duckdb/duckdb/discussions/5946)
- [Quack: The DuckDB Client-Server Protocol](https://duckdb.org/2026/05/12/quack-remote-protocol) · [Quack FAQ](https://duckdb.org/quack/faq) · [DuckDB 1.5.3 release notes](https://duckdb.org/2026/05/20/announcing-duckdb-153)
