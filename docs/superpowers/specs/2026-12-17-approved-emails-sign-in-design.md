# Approved emails: sign in with Google/GitHub, no invitation link

Date: 2026-12-17 · Status: draft, builder-checked, awaiting owner approval

## Intent

The owner wants to give a group of close collaborators access to the portal
without per-person work and without a shared password. Today every account
needs an individual invitation link, handed over or mailed one by one.

The owner sends **one identical message** to everyone:

> Sign in at https://<site> with the email address this message was sent to.

Each colleague opens the site, clicks **Continue with Google** (or GitHub),
and is in. Nothing else: no link, no password, no form, no second factor.

The owner's hard requirement: **access must be incredibly simple for the
colleague.** Security must not be weaker than today's invite model.

## Goals

- The administrator approves a whole list of emails in one action, in the
  browser (Admin → Invitations).
- A colleague whose **verified** provider email matches a live approval gets a
  member account on first sign-in, with one click on the sign-in page.
- When something goes wrong, the colleague sees one plain sentence saying what
  to do, never a dead end.

## Non-goals

- Emailed one-time sign-in link for addresses with no Google/GitHub account
  (needs SMTP; a later step on top of the same approvals).
- Domain-wide automatic sign-up.
- Any change to project privacy, sessions, admin two-factor, or the password
  path.

## Anti-goals (failure even if it "works")

- Anyone can create an account for an address they do not control.
- A colleague lands on a page with a password form and no idea what to do.
- A second, parallel "who may join" mechanism next to invitations.

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | **Reuse invitations as approvals**; match a provider sign-in to a live invitation by verified email | Few lines; revoke, list, role, audit, expiry already exist; managed in the browser | **Chosen by owner** |
| B | `allowed_emails` list in server config | Least code, but every change needs server access + restart, no audit, two mechanisms decide who joins | Rejected |
| C | New approved-emails table + admin page | Rebuilds roles/revoke/list/audit that invitations already have | Rejected |

## Why this is as secure as today

An invitation link proves one thing: the holder controls that mailbox. A
provider sign-in with a **verified** email proves the same thing, and the code
already refuses unverified provider emails (`auth/linking.py` rule 2). The
approval is for an **exact address**, revocable, expiring, and audited — the
same row as today's invitation.

## Design

### 1. Sign-in rule (backend, `auth/linking.py` + OAuth callback in `api/routes/auth.py`)

Today rule 4 ("signup is invite-only") only sees an invitation when the
sign-in started from that invitation's link (the invite-flow cookie). New
behaviour, in order, all inside the existing callback transaction:

1. Linked provider account → log in (unchanged).
2. No verified email → refuse (unchanged).
3. Domain not allowed → refuse (unchanged).
4. Existing account with that email → link and log in (unchanged).
5. Sign-in started from a **live** invitation link whose email matches →
   existing behaviour (unchanged).
6. **New:** otherwise — no link, or the link's invitation is no longer live,
   or its email differs from the verified one — look up the **live** invitation for the verified email
   (`list_invites_for_email`; the unique index guarantees at most one pending
   row). Use it only if: not accepted, not revoked, not expired,
   `purpose == "invite"`, `role == "member"`. Then create the user and redeem
   it exactly as the link path does (`redeem_invite(..., flow_started_at=None)`
   — "the resolution itself is the binding": lookup and redemption are in one
   transaction). Audit as `auth.invite.accept` with `via="approved_email"`.
7. Otherwise refuse with a **new** code `not_approved` (today it reuses
   `invite_required`, whose copy talks about a link the colleague never had).

   If there is no approval either, the refusal keeps the link path's existing
   code (`invite_required` / `invite_email_mismatch`) when the sign-in came
   from a link, and is `not_approved` otherwise. (Builder-check call: an old
   link plus the right Google account must still get the colleague in.)

`decide()` stays pure: the caller passes the by-email invitation in a separate
`LinkContext` field (`approval`), next to the link's `invite`.

The error redirect gains the provider (`/login?error=not_approved&provider=github`)
so **Try again** restarts the same provider. The provider name is not personal
data; the email never goes in the URL.

**Scope of the change in meaning:** every live member invitation becomes
redeemable by a verified provider sign-in for that address, including ones
already sent as links. Same proof, so no weakening; stated so it is a choice,
not a surprise.

Member-only (my call): an approval never auto-creates an **admin**. Admin
invitations still require the link and then two-factor enrolment.

### 2. Bulk approve (backend, `api/routes/admin/invites.py`)

`POST /api/v1/admin/invites/approvals`, admin with recent two-factor (same
guard as creating an invitation):

```json
{ "emails": ["anna@unito.it", "marco@isi.it"], "expires_in_days": 30 }
```

- Normalises and de-duplicates; rejects malformed addresses per-line, not
  the whole batch.
- Per address, one outcome: `approved`, `already_member`, `already_approved`
  (a live member invitation exists — left **untouched**, its expiry reported;
  extending it would need a token rotation that kills links already sent),
  `conflicting_invitation` (a live admin or account-recovery invitation exists
  — left untouched, never downgraded), `domain_not_allowed`, `invalid`,
  `rate_limited` (see below). An expired-but-pending row is revoked and
  replaced (the unique index counts it as pending).
- A matching **pending access request** is closed and linked to the new
  invitation, as the access-request approval path does
  (`handle_access_request`), so the queue does not keep showing approved people.
- Creates rows as `role="member"`, `purpose="invite"`, **no mail sent**
  (`delivery = manual`). A token hash is stored as for every invitation; the
  raw token is discarded. If the admin later needs a link for someone without
  Google/GitHub, the existing **Resend** action on that row mints one.
- `expires_in_days` 1–30, default 30: bounded by the existing
  `invite_max_lifetime_s` (30 days), the deliberate ceiling on how long an
  unanswered credential may live. Resend's existing rules (now + 7 days,
  capped at created + 30 days) then apply unchanged. A colleague who has not
  signed in within 30 days is simply re-approved by pasting the address again
  (the expired row is replaced).
- At most 100 addresses per request. Each address is charged as one mint
  through `charge_invite_mint` (the shared 200/hour deployment budget). If the
  budget runs out mid-batch, processing stops: already-processed addresses keep
  their outcome, the rest report `rate_limited`, and the page says to retry in
  an hour. No separate budget.
- Returns the per-address outcomes. Audits one `admin.invite.approve_bulk`
  record plus one `admin.invite.create` per created row.

### 3. Admin page (frontend, `svelte/src/routes/admin/invitations`)

An **Approve emails** box above the list:

```
Approve emails
┌───────────────────────────────────────────┐
│ anna@unito.it                             │
│ marco@isi.it, lucia@isi.it                │
└───────────────────────────────────────────┘
Valid for [ 30 ] days        [ Approve ]

✓ 2 approved · 1 already a member · ✗ 1 invalid: "lucia@isi"
```

Accepts newlines, commas, semicolons, spaces. Shows per-address results.
Approved rows appear in the existing list (revoke works as today). The page
shows a ready-to-copy message for the colleagues:

> Sign in at https://<site> with the email address this message was sent to.

### 4. Sign-in page (frontend, `svelte/src/routes/(auth)/login`) — the simplicity part

Today the page leads with an email/password form, with the provider buttons
under it. For an approved colleague the password form is a trap. New order:

```
            GHSCI
 Global Healthy & Sustainable City Indicators
┌──────────────────────────────────────────┐
│  [ G  Continue with Google            ]  │
│  [    Continue with GitHub            ]  │
│                                          │
│  Use the email address your invitation   │
│  was sent to.                            │
│  ─────────────── or ───────────────────  │
│  Email / Password            [Sign in]   │
│                       Request access     │
└──────────────────────────────────────────┘
```

- Provider buttons first and full width; password sign-in below "or".
- Google sign-in sends `prompt=select_account`, so a colleague signed into a
  personal Gmail in the same browser is asked which account to use instead of
  being silently signed in with the wrong one (the most likely failure).
- After the first sign-in the colleague lands on the projects page directly
  (members have no two-factor step; `auth.py:233`).
- `not_approved` message: "The account you chose isn't approved for this
  portal. Sign in again and pick the account with the email address your
  invitation was sent to." with a **Try again** button that restarts the same
  provider (Google: with account selection). For GitHub, which has no account
  picker, the copy adds: "On GitHub, that address must be your primary
  verified email." The attempted address is **not** put in the URL.

### 5. Docs

- `docs/architecture/21_MULTI_USER.md` §4.5/§4.7: rule 4 now reads "a live
  member invitation for the verified email, whether or not the sign-in started
  from its link"; record the member-only and `not_approved` decisions.
- Runbook line: "Onboarding a group: Admin → Invitations → Approve emails,
  then send the one-line message."

## Known limits

- A colleague needs a Google or GitHub account **under the approved address**
  (Google Workspace university addresses such as `@unito.it` work as-is).
  GitHub matches the **primary** verified email only, as today.
- Colleagues with neither get a link via Resend until the emailed sign-in link
  exists.

## Tests (Tier 1–3 with the code)

- `decide()` table: by-email approval creates; expired / revoked / accepted /
  admin-role / recovery-purpose approvals refuse with `not_approved`;
  unverified email refuses before lookup; linked and existing-email paths
  unchanged; link path `invite_email_mismatch` unchanged.
- Callback integration: verified Google identity + live approval → member
  created, invitation marked accepted, session active, audit record present;
  second sign-in logs in without touching the approval; race of two callbacks
  for the same address creates one user (redeem is conditional).
- Bulk endpoint: outcomes per address, expired pending row replaced, live
  member row untouched, admin/recovery row reported as conflicting, 100 cap,
  mid-batch rate limit, access request closed, recent-MFA guard, domain filter.
- Callback: stale or mismatched link + verified email with a live approval →
  signed in; without approval → the old link refusal codes.
- Frontend: login page renders providers first; `not_approved` copy; admin
  bulk box parses separators and renders outcomes.

## Left to the builder

Exact component split in the admin page, response schema field names, and the
audit field names, following the existing patterns in `admin/invites.py`.
