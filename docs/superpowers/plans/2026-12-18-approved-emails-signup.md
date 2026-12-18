# Approved emails: create an account — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An approved colleague types email + password once on **Create account**, clicks the confirmation email, presses **Confirm my account**, and is signed in. Non-approved submissions become ordinary access requests.

**Architecture:** One new auth table `auth_pending_signup` (hashed password + hashed token, tied to one approval). `POST /auth/signup` always answers the same 202, always hashes, and sends mail from a background task through the existing `InvitationDelivery` (new `purpose`). `POST /auth/signup/confirm` creates the user, redeems the approval and issues a session in one transaction, mirroring `accept_invite`. The login page shows **Sign in** + **Create account** when mail works, else **Sign in** + today's **Request access**.

**Tech Stack:** FastAPI, SQLite (auth store), Argon2id `PasswordService`, stdlib SMTP delivery, SvelteKit (Svelte 5 runes, shadcn-svelte, paraglide messages, vitest).

**Spec:** `docs/superpowers/specs/2026-12-18-approved-emails-signup-design.md`

## Global Constraints

- Worktree `/Users/rschifan/Desktop/projects/ghsci-approved-emails`, branch `feat/approved-emails-signup`; run Python via `.venv/bin/python` / `.venv/bin/pytest`.
- Run only the tests you touch while working (no full suite per task).
- Stage files by path; never `git add -A`.
- `POST /api/v1/auth/signup` answers **202 `{"status":"accepted"}`** for every input except: 404 when sign-up is unavailable (checked first), 400 for a weak password (existing password problem), 429 from the IP/global limiters.
- The password is **always** hashed (`runtime.passwords.hash`) after validation, whatever the address.
- Mail is sent **only** from a FastAPI `BackgroundTasks` task, never inline in the handler.
- Confirmation link: `{public_base_url}/signup/confirm#token=<raw>` (fragment); lifetime **24 hours**; the raw token never enters a log.
- Per-address limit: **3** confirmation emails per address per hour; exceeding it → same 202, no mail (my call: a visible 429 keyed on an attacker-typed address adds nothing).
- IP and global limits: reuse `access_request_max_per_ip_per_hour` and the access-request global value, separate buckets, policy name `signup`.
- A pending signup redeems exactly the approval whose `invite_id` it stores; any other approval state → `signup_link_invalid`.
- Problem `signup_link_invalid`, status 404, copy: "This link has expired or was already used. If you already confirmed, sign in with your email and password. Otherwise, create your account again."
- `/signup/confirm` makes **no** request on load; only the **Confirm my account** button POSTs.
- Login page shows exactly two tabs: **Sign in** + **Create account** when `signup=true`, **Sign in** + **Request access** when `signup=false`.
- Create-account hint copy: "Invited? You'll get an email to confirm. Not invited yet? An administrator will review your request."
- Check-your-email copy: "If {email} can join this portal, we've sent it a link to confirm your account. Otherwise an administrator will review your request."
- Welcome toast: title "Welcome to GHSCI", description "Your account is ready. You're signed in as {email}."
- Confirmation email wording: exactly spec §4a (subject, heading, body, button, expiry, fallback, ignore line, footer).

## Review Focus

- **Account created by Google between request and click** → confirm fails with `signup_link_invalid`, no second user (Task 3 test `test_confirm_after_google_account_refused`).
- **Two requests for the same address** → every link works, none evicted; a confirm cancels the rest (changed by the adversarial review: `test_add_never_evicts`, `test_links_from_many_sources_all_stay_live`, `test_older_link_still_works_after_new_request`, `test_confirm_cancels_sibling_links`).
- **Mixed-case / spaced email** (`" Ada@Example.org "`) → treated as the approval's normalized address (Task 3 `test_signup_normalizes_email`).
- **Approval revoked then re-issued** → old link refused (Task 3 `test_reissued_approval_kills_old_link`).
- **Double-press / scanner already confirmed** → second confirm 404, user can sign in with password (Task 3 `test_confirm_twice`).

---

### Task 1: Pending sign-up storage

**Files:**
- Create: `src/ghsci/migrations/v1/auth/0007_pending_signup.sql`
- Modify: `src/ghsci/storage/interfaces/identity.py` (model + Protocol methods), `src/ghsci/storage/sqlite/repositories/identity.py` (implementation + `sweep_expired`), migration-checksum ledger via `make migration-checksums`
- Test: `tests/unit/storage/test_pending_signup.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class PendingSignup: id: str; email_normalized: str; invite_id: AuthInviteId; password_hash: str; token_hash: str; created_at: datetime; expires_at: datetime; consumed_at: datetime | None = None`
  - `IdentityRepository.upsert_pending_signup(signup: PendingSignup) -> None` — deletes any unconsumed row for the same `email_normalized`, inserts the new one, in one `transaction()`.
  - `IdentityRepository.get_pending_signup_by_token_hash(token_hash: str) -> PendingSignup | None`
  - `IdentityRepository.consume_pending_signup(signup_id: str, *, at: datetime) -> bool` — `UPDATE … WHERE id=? AND consumed_at IS NULL`; True iff one row changed.
  - `sweep_expired(now)` also deletes rows with `expires_at < now` or `consumed_at IS NOT NULL`.

- [ ] **Step 1: Write failing tests** — `test_upsert_and_get_by_token_hash`, `test_upsert_replaces_pending` (second upsert for same email → first token hash returns None), `test_consume_once` (True then False), `test_sweep_removes_expired_and_consumed`. Use the existing SQLite auth-store fixture used by other `tests/unit/storage` auth tests.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/storage/test_pending_signup.py -v` → FAIL (import error).
- [ ] **Step 3: Migration** — table exactly as in the spec §1 (`id TEXT PRIMARY KEY`, `email_normalized`, `invite_id`, `password_hash`, `token_hash TEXT NOT NULL UNIQUE`, `created_at`, `expires_at`, `consumed_at`), plus `CREATE UNIQUE INDEX ux_auth_pending_signup_live ON auth_pending_signup(email_normalized) WHERE consumed_at IS NULL`. Timestamps stored like the other auth tables. Then `make migration-checksums`.
- [ ] **Step 4: Implement** model + three Protocol methods + SQLite adapter + sweep, following `auth_invite` row-mapping conventions.
- [ ] **Step 5: Run** the new test plus `tests/unit/storage/test_migration_checksums.py` → PASS.
- [ ] **Step 6: Commit** `feat(auth): pending sign-up table and repository`.

### Task 2: Confirmation email

**Files:**
- Modify: `src/ghsci/auth/mail.py`
- Test: `tests/unit/auth/test_mail.py`

**Interfaces:**
- Produces:
  - `Invitation.purpose` accepts `"signup_confirmation"`.
  - `signup_confirm_url(settings: AuthSettings, raw: str) -> str` → `{prefix}/signup/confirm#token={raw}` (same prefix rule as `invite_url`; export in `__all__`).
  - For `signup_confirmation` the SMTP message is **multipart/alternative**: plain-text part + HTML part (`message.add_alternative(html, subtype="html")`), wording exactly spec §4a, `{public_name}` where the spec says GHSCI, `{host}` from `public_base_url`. HTML: inline styles, one table-free centred block, a button-styled `<a>`, **no `<img>`, no external CSS/fonts/URLs other than the confirm link**; all interpolated values `html.escape`d. Subject "Confirm your email address for {public_name}". Expiry stated as "24 hours", not a timestamp. Other purposes unchanged (plain text).

- [ ] **Step 1: Failing tests** — `test_signup_confirm_url_uses_fragment`, `test_render_signup_confirmation_wording` (every §4a sentence in both parts, URL in both), `test_signup_html_has_no_remote_resources` (no `<img`, no `src=`, exactly one `http` URL = the confirm link), `test_signup_html_escapes_email`, `test_invitation_mail_still_plain_text`, `test_smtp_subject_for_signup_confirmation` (using the existing fake-SMTP seam in `test_mail.py`).
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/auth/test_mail.py -v` → new tests FAIL.
- [ ] **Step 3: Implement** in `mail.py`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(auth): confirmation email for account sign-up`.

### Task 3: Sign-up and confirm endpoints

**Files:**
- Modify: `src/ghsci/settings/deployment.py` (`AuthSettings.signup_max_per_address_per_hour: int = 3`), `src/ghsci/api/auth_dependencies.py` (`AuthRuntime.signup_enabled: bool` = `mail.mode == "smtp"`; limiters `limiter_signup`, `limiter_signup_global`, `limiter_signup_address`), `src/ghsci/api/routes/auth.py` (`ProvidersResponse.signup: bool`; two routes), `src/ghsci/auth/audit.py` (actions `auth.signup.request`, `auth.signup.confirm`, `auth.signup.mail`), `tests/_support/route_policy.py` (both routes PUBLIC; add to the no-maintenance list as `/auth/access-requests` is), `docs/errors.md`, `docs/architecture/21_MULTI_USER.md` (§4.5 changed stance with the owner's decision and bounds, §9.4 routes, §12 "mail must be configured for Create account"), `CHANGELOG.md`, regenerated `openapi.json` + `svelte/src/lib/api/schema.d.ts` (`make generate-api`)
- Test: `tests/e2e/test_signup.py`

**Interfaces:**
- Consumes: Task 1 repository methods; Task 2 `signup_confirm_url`, `Invitation(purpose="signup_confirmation")`; existing `validate_new_password`, `new_token`, `hash_token`, `normalize_email`, `charge`, `admit_access_request`, `list_invites_for_email`, `redeem_invite(..., flow_started_at=None)`, `create_user`, `_session_state_for`, `_establish_session`, `_seed_example_for_new_account`, `audit`.
- Produces:
  - `POST /api/v1/auth/signup` body `SignupBody{email: EmailStr, password: str, company: str | None = None}` → 202 `{"status":"accepted"}`.
  - `POST /api/v1/auth/signup/confirm` body `SignupConfirmBody{token: str}` → 200 `UserOut` + session cookie; failure → problem `signup_link_invalid` (404).
  - `GET /api/v1/auth/providers` → `{providers: [...], signup: bool}`.

Signup handler order (exact): 404 if `not runtime.signup_enabled` → `charge(policy="signup", limiter=limiter_signup, key=client_source, global_limiter=limiter_signup_global)` → honeypot → `validate_new_password` → `password_hash = runtime.passwords.hash(...)` → normalize → inside one `repo.transaction()`: user exists → nothing; first live approval from `list_invites_for_email` with `purpose=="invite"`, `role=="member"`, unaccepted, unrevoked, unexpired → (per-address limiter allows → `upsert_pending_signup` with `expires_at = now + 24h`, schedule mail) ; else if `access_requests_enabled` → `admit_access_request(note=None, max_pending=…)` → return 202. Audit `auth.signup.request` with `outcome` in `pending|requested|ignored|rate_limited`.

Background mail task: builds `Invitation(email, signup_confirm_url(...), purpose="signup_confirmation", expires_at)`, calls `runtime.invitations.deliver(...)` (never raises), audits `auth.signup.mail` with `outcome=report.outcome` and `target_id=invite_id`. Mark in `mail.py`'s docstring that this is the one background caller and why (timing).

- [ ] **Step 1: Failing tests** in `tests/e2e/test_signup.py`, using a client whose runtime is `replace(runtime, signup_enabled=True, invitations=Recording())` (pattern from `tests/e2e/test_admin_access_requests.py:170`), with approvals created via `POST /api/v1/admin/invites/approvals`:
  - `test_approved_address_gets_one_mail` (202; one recorded invitation, purpose `signup_confirmation`, URL contains `/signup/confirm#token=`)
  - `test_unknown_address_becomes_access_request` (202; no mail; admin queue has one item with `note is None`)
  - `test_unknown_address_with_requests_disabled_leaves_nothing`
  - `test_existing_member_gets_nothing`; `test_admin_or_recovery_invite_gets_nothing`; `test_expired_or_revoked_approval_gets_nothing`
  - `test_weak_password_is_400`; `test_signup_disabled_is_404` (runtime default, mail manual); `test_honeypot_no_mail`
  - `test_per_address_limit_silently_stops_mail` (4th request in the hour → 202, still 3 mails); `test_ip_limit_429`
  - `test_signup_normalizes_email`
  - `test_mail_sent_from_background_task` (patch `BackgroundTasks.add_task` or assert `deliver` called after response via a recorder that notes it ran outside the handler — simplest: monkeypatch the route's mail function and assert it was passed to `add_task`)
  - `test_providers_reports_signup_flag`
  - `test_confirm_creates_member_and_signs_in` (200; cookie set; `/auth/me` ok; role member; invite accepted; then password login with the same password works)
  - `test_confirm_twice` (second → 404 `signup_link_invalid`); `test_expired_link_refused` (freeze/advance clock past 24 h); `test_older_link_dead_after_new_request`
  - `test_reissued_approval_kills_old_link`; `test_confirm_after_google_account_refused` (create the user directly via repo between request and confirm; assert one user)
- [ ] **Step 2: Run** `.venv/bin/pytest tests/e2e/test_signup.py -v` → FAIL.
- [ ] **Step 3: Implement** settings, runtime fields, limiters, providers flag, both routes, audit actions, route policy entries.
- [ ] **Step 4: Run** the new file plus `tests/e2e/test_access_requests.py tests/e2e/test_auth_flow.py tests/e2e/test_auth_enforcement_gate.py tests/unit/test_route_policy*.py` → PASS.
- [ ] **Step 5: Docs** — `docs/errors.md` row, `21_MULTI_USER.md` edits, CHANGELOG entry, `make generate-api`; rerun the error-catalogue and OpenAPI drift tests.
- [ ] **Step 6: Commit** `feat(auth): approved emails create an account with email and password`.

### Task 4: Pages

**Files:**
- Create: `svelte/src/lib/components/auth/CreateAccountForm.svelte` + `.svelte.test.ts`, `svelte/src/routes/(auth)/signup/confirm/+page.svelte` + `page.svelte.test.ts`
- Modify: `svelte/src/routes/(auth)/login/+page.svelte` (tabs), `svelte/messages/en.json`, `svelte/src/lib/components/admin/ApproveEmailsForm.svelte` (colleague message) + its test
- Test: the files above

**Interfaces:**
- Consumes: Task 3 endpoints and `providers.signup` (typed via regenerated `schema.d.ts`).

- [ ] **Step 1: Failing tests**:
  - CreateAccountForm: renders Email, "Choose a password", "At least 15 characters.", Create account button and the hint copy; empty/invalid email or <15 chars → inline error, no request; 202 → Check-your-email panel with the email in the text; 400 → shows the server password problem.
  - Login page: `signup=true` → tabs "Sign in" and "Create account", no "Request access"; `signup=false` → "Sign in" and "Request access".
  - Confirm page: **no fetch on mount** (assert fetch mock not called); button POSTs `{token}` read from `location.hash`; 200 → `toast.success("Welcome to GHSCI", {description: "Your account is ready. You're signed in as <email>."})` then `goto('/')`; 404 → `signup_link_invalid` copy with links to Sign in and Create account; missing token → same failure copy, button absent.
  - ApproveEmailsForm: message reads "Sign in at {origin} with the email address this message was sent to — with Google, or by creating an account with that address."
- [ ] **Step 2: Run** `cd svelte && npx vitest run <those files>` → FAIL.
- [ ] **Step 3: Implement** the form, the tab switch (state `panel: 'sign-in' | 'create-account' | 'request-access'`, second tab chosen by `providers.signup`), the confirm page (clear the hash from the URL after reading, as `/invite` does), the success notice as a `toast.success` (the app's existing sonner toast, as `svelte/src/lib/admin/issuedInvites.svelte.ts` uses) fired before `goto('/')`, messages.
- [ ] **Step 4: Run** vitest on touched files, `npm run check`, `npm run lint` → clean.
- [ ] **Step 5: Commit** `feat(web): Create account tab and confirmation page`.
