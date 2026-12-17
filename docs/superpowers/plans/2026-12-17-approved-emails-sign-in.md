# Approved emails sign-in Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An administrator approves a list of emails in one action; a colleague whose verified Google/GitHub email matches a live approval gets a member account with one click, no link, no password.

**Architecture:** Approvals are ordinary member invitations (`auth_invite`, `purpose="invite"`, `role="member"`) created in bulk with no mail. The OAuth callback, when no usable link-invitation applies, looks up the live invitation for the verified email and redeems it in the same transaction. The login page leads with provider buttons.

**Tech Stack:** FastAPI, Pydantic v2, SQLite auth store (`AuthStore`), SvelteKit + Svelte 5 runes, vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-approved-emails-sign-in-design.md`

## Global Constraints

- Work in the worktree `/Users/rschifan/Desktop/projects/ghsci-approved-emails` (branch `feat/approved-emails-sign-in`). Create its own venv once: `python3.12 -m venv .venv && .venv/bin/pip install -e '.[test]'` — the main checkout's venv imports the main checkout's `src`. Frontend: `cd svelte && npm install` (Node 24).
- Run only the touched tests per task; one full run (Task 6) before the PR.
- An approval auto-creates only `role == "member"`, `purpose == "invite"`. Never an admin.
- Only a provider-**verified** email may match (existing `decide()` rule 2 runs first).
- Approval lifetime: `expires_in_days` 1–30, default 30, and never beyond `auth.invite_max_lifetime_s`.
- At most 100 addresses per bulk request; each charged through `charge_invite_mint`.
- No email address ever goes in a URL. The failure redirect may carry `provider` (`google`/`github` only).
- Refusal slug for "no usable approval and no link": `not_approved`.
- Copy (exact): `not_approved` → "The account you chose isn't approved for this portal. Sign in again and pick the account with the email address your invitation was sent to." GitHub addendum → "On GitHub, that address must be your primary verified email." Login hint under the provider buttons → "Use the email address your invitation was sent to." Colleague message on the admin page → "Sign in at {origin} with the email address this message was sent to."
- Stage files by path; never `git add -A`.

## Review Focus

1. A colleague signed into a personal Gmail first: Google must show the account chooser (`prompt=select_account`), and a wrong pick must land on the `not_approved` copy with a working Try again — Task 2 + Task 4 tests.
2. An old/rotated invitation link followed by the right Google account must still sign in via the approval — Task 1 table row + Task 2 e2e test.
3. Two simultaneous first sign-ins for one address create exactly one user — Task 2 test (`redeem_invite` is conditional; the loser must roll back cleanly).
4. Pasted lists with mixed separators, duplicates, uppercase and junk lines must produce one outcome per distinct normalised address — Task 3 + Task 5 tests.
5. An existing pending **admin** or **account_recovery** invitation for a pasted address must stay untouched (`conflicting_invitation`) — Task 3 test.

---

### Task 1: Linking rule accepts an approval by verified email

**Files:**
- Modify: `src/ghsci/auth/linking.py`
- Test: `tests/unit/auth/test_linking.py`

**Interfaces:**
- Produces: `LinkContext.approval: AuthInvite | None = None` (new field, after `invite`); `CreateFromInvite.via_approval: bool = False` (new field); `decide()` may return `Refuse("not_approved", ...)`.

- [ ] **Step 1: Write the failing tests** in `test_linking.py` (reuse the file's existing invite/identity builders):
  - `test_approval_creates_member_without_a_link` — `invite=None`, `approval=` live member invite for the verified email → `CreateFromInvite(approval.id, email, via_approval=True)`.
  - `test_stale_link_falls_back_to_approval` — `invite=` expired invite, `approval=` live → `CreateFromInvite(..., via_approval=True)`.
  - `test_mismatched_link_falls_back_to_approval` — `invite=` live invite for another address, `approval=` live for the verified email → `via_approval=True`.
  - `test_unusable_approval_is_refused` parametrised over: expired, revoked, accepted, `role="admin"`, `purpose="account_recovery"`, approval email ≠ verified email → `Refuse` with code `not_approved` (when `invite=None`).
  - `test_link_refusal_codes_unchanged_without_approval` — stale link + no approval → `invite_required`; mismatched live link + no approval → `invite_email_mismatch`.
  - `test_unverified_email_refused_before_approval` — `email_normalized=None`, live approval → `no_verified_email`.
  - Update `test_unknown_account_without_an_invite_is_refused` to expect `not_approved`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/auth/test_linking.py -q` → new tests FAIL.

- [ ] **Step 3: Implement** in `linking.py`. Order after rule 3 (existing-email link):
  1. live link `invite` whose email matches → `CreateFromInvite(invite.id, email)` (unchanged);
  2. `_approval_is_usable(approval, email, now)` (live per `_invite_is_live`, `purpose=="invite"`, `role=="member"`, email equal) → `CreateFromInvite(approval.id, email, via_approval=True)`;
  3. else if `invite is None` → `Refuse("not_approved", <copy>)`; else existing `invite_required` / `invite_email_mismatch` refusals.
  Update the module docstring rule 4 to describe the approval path.

- [ ] **Step 4: Run** the same command → PASS.

- [ ] **Step 5: Commit** `git add -- src/ghsci/auth/linking.py tests/unit/auth/test_linking.py && git commit -m "feat(auth): sign-in may redeem a member invitation by verified email"`

### Task 2: OAuth callback looks up the approval; Google asks which account

**Files:**
- Modify: `src/ghsci/api/routes/auth.py` (callback ~L885–1011, `_oauth_failure` L767)
- Modify: `src/ghsci/auth/oauth.py` (`ProviderMetadata`, `GOOGLE`, `start()` params)
- Modify: `docs/architecture/21_MULTI_USER.md` §4.5 and §4.7
- Test: `tests/e2e/test_oauth_flow.py`

**Interfaces:**
- Consumes: Task 1 `LinkContext.approval`, `CreateFromInvite.via_approval`.
- Produces: failure redirect `/login?error=<slug>&provider=<google|github>`; `ProviderMetadata.extra_authorize_params: tuple[tuple[str, str], ...] = ()`, `GOOGLE` sets `(("prompt", "select_account"),)`.

- [ ] **Step 1: Write the failing tests** in `test_oauth_flow.py` (use `harness`, `_start`, `_callback`; add `_seed_invite(store, email, token, *, role="member", purpose="invite", expires_in=timedelta(days=7))` keyword args):
  - `test_approved_email_signs_in_without_a_link` — seed invite for `new@x.it`, no probe → callback 302 to `/`; `/me` email `new@x.it`, role `member`; invite `accepted_at` set.
  - `test_stale_link_then_approved_email_signs_in` — probe with a token, then revoke+reseed (new token) for the same address before the callback → signed in.
  - `test_admin_invitation_is_not_redeemed_by_email` — seed `role="admin"`, no probe → location contains `error=not_approved`; no user created.
  - `test_unapproved_email_redirect_names_provider_not_email` — no invite, provider `github` → location `/login?error=not_approved&provider=github`; `"@"` not in location.
  - `test_second_sign_in_does_not_need_the_approval` — approved sign-in, logout, revoke nothing, second sign-in → 302 `/`; still one user.
  - `test_concurrent_approved_sign_ins_create_one_user` — two `_start` flows with separate clients/cookies sharing the store, both callbacks → exactly one `auth_user` row for the email; the loser redirects with an error slug and leaves no oauth link or session.
  - `test_google_start_requests_account_selection` — `_start(client)` location query has `prompt=select_account`; `_start(client, "github")` has no `prompt`.
  - Update `test_signup_without_an_invite_is_refused` to expect `error=not_approved`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/e2e/test_oauth_flow.py -q` → new tests FAIL.

- [ ] **Step 3: Implement.**
  - Callback: when `identity.email_normalized` is set and no user holds it, `approval = next((i for i in repo.list_invites_for_email(email) if i.accepted_at is None and i.revoked_at is None), None)`; pass `approval=` into `LinkContext`. In the `CreateFromInvite` branch pass `flow_started_at=None if decision.via_approval else result.flow_started_at` (lookup and redeem are in one transaction, so the resolution is the binding). Add `via="approved_email"` to the success audit when `via_approval`.
  - `_oauth_failure(runtime, slug, provider: str | None = None)`: append `&provider=<p>` only for `p in ("google", "github")`; pass the route's provider at every call site.
  - `oauth.start()`: merge `meta.extra_authorize_params` into `params`.
  - Docs: §4.7 rule 4 → "a live member invitation for the verified email, whether or not the sign-in started from its link; admin and recovery invitations still need the link"; add `not_approved` to the refusal list; §4.5 one paragraph on bulk approvals (Task 3) and the 30-day ceiling; §12 runbook line: "Onboarding a group: Admin → Invitations → Approve emails, then send the one-line message."

- [ ] **Step 4: Run** `.venv/bin/pytest tests/e2e/test_oauth_flow.py tests/unit/auth -q` → PASS.

- [ ] **Step 5: Commit** the three source files, the test and the doc by path: `git commit -m "feat(auth): Google/GitHub sign-in redeems an approval by verified email"`.

### Task 3: Bulk approve endpoint

**Files:**
- Modify: `src/ghsci/api/routes/admin/invites.py`
- Modify: `tests/_support/route_policy.py` (both lists, next to L221 and L422)
- Test: `tests/e2e/test_admin_approvals.py` (create; build the admin client the way `tests/e2e/test_admin_and_modes.py::test_admin_can_invite_and_list_users` does)

**Interfaces:**
- Produces: `POST /api/v1/admin/invites/approvals`, policy `RoutePolicy.ADMIN_RECENT`.
  - Request `ApprovalsCreate{ emails: list[str] (1..100, raw strings), expires_in_days: int = 30 (ge=1, le=30) }`, `extra="forbid"`.
  - Response 200 `ApprovalsResult{ items: list[ApprovalOutcome] }`, `ApprovalOutcome{ email: str, outcome: Literal["approved","already_member","already_approved","conflicting_invitation","domain_not_allowed","invalid","rate_limited"], expires_at: datetime | None }`. `email` is the normalised address, or the raw line for `invalid`.

- [ ] **Step 1: Write the failing tests** in `test_admin_approvals.py`:
  - `test_approves_new_addresses_as_members_without_mail` — 2 addresses → both `approved`, invitations listed with `role="member"`, `delivery_state` not sent, `expires_at ≈ now + 30 d`.
  - `test_normalises_and_deduplicates` — `["A@x.it", "a@x.it ", "b@x.it"]` → two items.
  - `test_invalid_line_does_not_fail_the_batch` — `["ok@x.it", "nope"]` → `approved`, `invalid`.
  - `test_existing_member_reported` → `already_member`, no invitation created.
  - `test_live_member_invitation_untouched` → `already_approved`, same id, same `expires_at`, same token still probes 200.
  - `test_admin_or_recovery_invitation_reported_as_conflicting` (parametrised) → `conflicting_invitation`, row unchanged.
  - `test_expired_pending_row_is_replaced` → old row revoked, new row `approved`.
  - `test_domain_filter_applies` (deployment with `allowed_email_domains=["x.it"]`) → `domain_not_allowed` for `y.it`.
  - `test_lifetime_beyond_max_is_rejected` — `expires_in_days=31` → 422; deployment with `invite_max_lifetime_s=7d` and `expires_in_days=10` → 422.
  - `test_more_than_100_addresses_rejected` → 422.
  - `test_rate_limit_stops_mid_batch` — deployment `invite_mint_max_per_hour=2`, 3 addresses → `approved, approved, rate_limited`.
  - `test_pending_access_request_is_closed` — create access request for the address, approve → request status `invited`, `invite_id` = new invitation.
  - `test_requires_recent_mfa` — admin session without recent MFA → 403 with the same problem type as `POST /admin/invites`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/e2e/test_admin_approvals.py tests/unit/api/test_route_policy_coverage.py -q` → FAIL.

- [ ] **Step 3: Implement** `approve_invites(body: ApprovalsCreate, request: Request, response: Response, admin: RecentAdminDep) -> ApprovalsResult` in `admin/invites.py`.
  - Reject (422 problem) when `expires_in_days * 86400 > settings.invite_max_lifetime_s`.
  - Per distinct address, in order: validate with a `TypeAdapter(EmailStr)` → `invalid`; `normalize_email`; `domain_allowed` → `domain_not_allowed`; existing user → `already_member`; live pending row: member+invite → `already_approved` (report its `expires_at`), other → `conflicting_invitation`; expired pending row → `revoke_invite` then create. Charge `charge_invite_mint` only before an actual create; on the rate-limit problem mark this and all remaining addresses `rate_limited` and stop.
  - Create exactly as `create_invite` does (`new_token()` hashed, raw discarded, `invited_by=admin.user.id`, `purpose="invite"`, `role="member"`), **no** `send_invite` call. Close each pending access request from `list_access_requests_for_email` with `handle_access_request(..., status="invited", handled_by=admin.user.id, at=now, invite_id=invite.id)` in the same transaction.
  - Audit `admin.invite.create` per created row with `via="approval"`, plus one `admin.invite.approve_bulk` with counts per outcome. `no_store(response)`.

- [ ] **Step 4: Run** the Step 2 command → PASS.

- [ ] **Step 5: Commit** `git commit -m "feat(admin): approve a list of emails in one request"` (the two source files and the new test, by path).

### Task 4: Login page leads with providers; clear refusal with Try again

**Files:**
- Modify: `svelte/src/lib/components/auth/ProviderButtons.svelte` (drop its internal "or continue with" divider; add the hint line)
- Modify: `svelte/src/routes/(auth)/login/+page.svelte`
- Modify: `svelte/src/routes/(auth)/invite/+page.svelte` (keep its current look: add the divider it lost)
- Modify: `svelte/src/lib/auth/oauthErrors.ts`
- Test: `svelte/src/lib/auth/oauthErrors.test.ts`, `svelte/src/routes/(auth)/login/login-page.svelte.test.ts`

**Interfaces:**
- Consumes: Task 2 redirect `?error=not_approved&provider=<p>`.
- Produces: `oauthFailureMessage(slug, provider?: string | null): string | null` (GitHub addendum appended for `not_approved` + `github`).

- [ ] **Step 1: Write the failing tests.**
  - `oauthErrors.test.ts`: `not_approved` → exact copy; with `'github'` → copy + GitHub addendum; `not_approved` is in the closed-set list the file already asserts.
  - `login-page.svelte.test.ts`: providers mocked as `['google','github']` → `oauth-google` link appears before the email input in DOM order, hint text present; with `?error=not_approved&provider=google` → message shown and a "Try again" link whose href is `/api/v1/auth/oauth/google/start?next=%2F`; with an unknown provider value → no Try again link.

- [ ] **Step 2: Run** `cd svelte && npx vitest run src/lib/auth/oauthErrors.test.ts "src/routes/(auth)/login"` → FAIL.

- [ ] **Step 3: Implement.** Login card order: providers (full width) → hint → "or" divider → email/password form; the Sign in / Request access tabs stay above. Try again is a plain link (same reason ProviderButtons uses links). Export `startUrl` from a tiny shared helper only if both files need it; otherwise inline.

- [ ] **Step 4: Run** Step 2 command, plus `npm run check && npm run lint` → PASS.

- [ ] **Step 5: Commit** the five files + two tests by path: `git commit -m "feat(ui): sign-in leads with Google/GitHub and explains an unapproved account"`.

### Task 5: Admin "Approve emails" box

**Files:**
- Create: `svelte/src/lib/components/admin/ApproveEmailsForm.svelte`
- Create: `svelte/src/lib/components/admin/ApproveEmailsForm.svelte.test.ts`
- Modify: `svelte/src/routes/admin/invitations/+page.svelte` (render the form above `InvitationsPanel`, refresh the panel on success)
- Regenerate: `svelte/src/lib/api/schema.d.ts` with the project's existing OpenAPI type script

**Interfaces:**
- Consumes: Task 3 endpoint and types.
- Produces: `parseEmails(text: string): string[]` exported from the component's `<script module>` — split on `/[\s,;]+/`, drop empties, keep order, dedupe case-insensitively.

- [ ] **Step 1: Write the failing tests** in `ApproveEmailsForm.svelte.test.ts`:
  - `parseEmails("a@x.it, b@x.it;\nA@x.it  c@x.it")` → `["a@x.it","b@x.it","c@x.it"]`.
  - Submitting with a mocked 200 renders a summary line counting each outcome (e.g. "2 approved · 1 already a member") and lists `invalid` lines verbatim.
  - A mocked recent-MFA 403 opens `RecentMfaDialog` and retries after it resolves — same pattern `InvitationsPanel.svelte` uses for creating an invitation.
  - The copyable message reads exactly "Sign in at {origin} with the email address this message was sent to." with `origin = location.origin`, and a Copy button writes it to the clipboard.
  - Days input defaults to 30, min 1, max 30.

- [ ] **Step 2: Run** `cd svelte && npx vitest run src/lib/components/admin/ApproveEmailsForm.svelte.test.ts` → FAIL.

- [ ] **Step 3: Implement** with the shadcn `Textarea`, `Input type="number"`, `Button` already used in `InvitationsPanel.svelte`. `rate_limited` items show "Try these again in an hour."

- [ ] **Step 4: Run** Step 2 command, plus `npm run check && npm run lint` → PASS.

- [ ] **Step 5: Commit** the files by path: `git commit -m "feat(ui): approve a list of emails from Admin → Invitations"`.

### Task 6: Full gate

- [ ] **Step 1:** `.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests && .venv/bin/mypy --strict src/ghsci` → clean.
- [ ] **Step 2:** `make test-fast` and `.venv/bin/pytest tests/e2e/test_oauth_flow.py tests/e2e/test_admin_approvals.py tests/e2e/test_admin_and_modes.py tests/e2e/test_auth_enforcement_gate.py -q` → PASS.
- [ ] **Step 3:** `cd svelte && npm run check && npm run lint && npx vitest run` → PASS.
- [ ] **Step 4:** Add a CHANGELOG entry ("Approve a list of emails; approved colleagues sign in with Google or GitHub, no invitation link") and commit it by path.
- [ ] **Step 5:** Adversarial review of the branch by a fresh reviewer subagent focused on `linking.py` and the callback; fix findings with regression tests. Then ask the owner to run `/codex:adversarial-review`.
