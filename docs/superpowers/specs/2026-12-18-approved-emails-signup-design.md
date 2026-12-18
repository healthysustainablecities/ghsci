# Approved emails: create an account with email and password

Date: 2026-12-18 · Status: draft, builder-checked, awaiting owner approval · Builds on
`2026-12-17-approved-emails-sign-in-design.md` (PR #1015, merged).

## Intent

PR #1015 lets an approved colleague sign in with Google or GitHub. Colleagues
whose address is neither (Microsoft 365 universities, ordinary providers) still
need a per-person link from the administrator. The owner wants them in with no
work from the administrator and no waiting:

> The colleague opens the portal, types their email and a password once, clicks
> the confirmation email, and is signed in.

The owner's approval is the list already pasted into **Approve emails**; nothing
per person.

## Goals

- **Create account** on the sign-in page: email + password, once.
- A confirmation email to that address; clicking its link creates the account
  **and signs the colleague in** on that browser.
- Only addresses with a live member approval can finish. No administrator
  action per person.

## Non-goals

- Password reset for existing accounts (stays a re-invite, §4.5).
- Accounts for addresses that are not approved: their submission becomes an
  ordinary access request for the administrator (see §2), nothing more.
- Microsoft sign-in.

## Anti-goals

- Anyone can create an account for an address they do not control.
- The form reveals which addresses are approved (enumeration).
- The portal becomes a mail cannon at arbitrary addresses.

## Owner decisions (from the conversation)

- Email confirmation required (owner chose it over "password only, no email
  check", which would let anyone who knows an approved address claim it).
- Password typed together with the email, before the click; the confirmation
  page has a single **Confirm my account** button that signs in (no auto-confirm
  on page load, because of mail link scanners).
- Reuse what exists.
- **One tab for everyone (option A of three mocked):** the sign-in page has
  **Sign in** and **Create account** only; "Request access" is folded into
  Create account, and its optional note is dropped. The system decides from the
  approval list, so nobody can pick the wrong path.

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| 1 | Request-access form mails the existing invitation link; password chosen after the click | Least code, but the colleague picks the password after the click, which is not the flow the owner asked for | Rejected by owner |
| 2 | **Create account form (email + password) → pending sign-up → confirmation link signs in** | One small table and two endpoints; reuses approvals, password rules, mail delivery, rate limiters, session issuing | **Chosen** |
| 3 | Password only, no email check | No mail server needed; an approved address can be claimed by whoever knows it | Rejected by owner |

## Changed security stance (must be recorded)

`21_MULTI_USER.md` §4.5 says there will be no "unauthenticated email-sending
primitive keyed on an attacker-supplied address". This feature is one, bounded:

- mail goes **only** to an address with a live member approval (`auth_invite`,
  `role=member`, `purpose=invite`, unaccepted, unrevoked, unexpired) and no
  account yet; any other address gets the same response and no mail;
- rate-limited per client IP, per address and deployment-wide;
- the response is identical for every input, and the address lookup, every
  database write (pending sign-up or access request) and the mail run **after**
  the response (background task), so timing does not reveal approval, an
  existing account, or a queued request either (adversarial review round 3:
  the fsync of a write on only some branches was itself a timing signal).

So an attacker can at most make an approved colleague receive a few
confirmation emails an hour. §4.5 is updated to say this, citing the owner's
decision.

## Design

### 1. Data (`migrations/v1/auth/0007_pending_signup.sql`)

```
auth_pending_signup(
  id               TEXT PRIMARY KEY,
  email_normalized TEXT NOT NULL,
  invite_id        TEXT NOT NULL,      -- the approval it will redeem
  password_hash    TEXT NOT NULL,      -- hashed at request time, same hasher as today
  token_hash       TEXT NOT NULL UNIQUE,
  created_at       TEXT NOT NULL,
  expires_at       TEXT NOT NULL,      -- created_at + 24 h
  consumed_at      TEXT
)
INDEX on (email_normalized)
```

Live links for one address sit **side by side and are never evicted**
(adversarial review: with one live row, or a cap that drops the oldest,
anyone who knew an approved address could post Create account for it and kill
the colleague's link). `add_pending_signup` is a plain insert; the mail limits
(§2 step 5) bound how many rows exist. A confirm uses one link and consumes
the address's other live rows in the same transaction, so the rest stop
working. Each row keeps its own password hash, so a link only
confirms with the password typed for it. Expired and consumed rows are
swept by the existing sweep. Repository methods go on `IdentityRepository`
(Protocol) and the SQLite adapter, inside `transaction()`.

### 2. `POST /api/v1/auth/signup` (public)

Body `{email, password, company}` (`company` = the existing honeypot field).
Always answers **202 `{"status":"accepted"}`**, whatever happens. Steps:

1. If mail is not configured (`mail.mode != "smtp"`) → 404, first, like
   `access_requests_enabled=false` in `request_access` (the UI hides the tab).
2. `validate_new_password(password)` — a weak password is the **one** visible
   error (400, existing password problem), checked **before** anything is
   counted or looked up, so it reveals nothing and a mistyped password does
   not spend the quota of everyone behind the same NAT address (round 3).
3. Charge the rate limit once, whatever the address: its **own per-IP bucket**
   (policy `signup`, `auth.signup_max_per_ip_per_hour`, 20 an hour) and the
   **deployment-wide access-request ceiling** shared with
   `POST /auth/access-requests` (reported as `signup-all`). Every address
   spends the same buckets, so the quota cannot tell an approved address from
   another. Accepted cost (controller decision, round 3): an unknown address
   still becomes an access request, so one IP can file up to 20 an hour this
   way instead of 5 — bounded by the shared global ceiling and the 500-row
   pending queue. Confirmation mails are limited separately and silently
   (step 5).
4. Honeypot filled → return.
5. **Always hash the password** (Argon2id, existing hasher), whatever the
   address — so an approved address costs the same time as any other
   (builder-check finding: hashing only for approved addresses would leak).
   Then schedule **one background task** with the normalized address and the
   hash; everything below runs there, after the response, in its own
   repository transaction:
   - no account **and** a live member approval **and** the address within
     `allowed_email_domains` (the same `domain_allowed` rule as OAuth) →
     charge the mail limits — 3 per hour per (address, client IP)
     (`auth.signup_max_per_address_per_hour`), so a stranger typing the
     address cannot spend the colleague's budget, and 20 per hour per address
     over every client (`auth.signup_max_per_address_all_sources_per_hour`),
     the ceiling on flooding one mailbox; past either, no mail, audit reason
     `rate_limited` — then add a pending row and, after commit, send the
     confirmation email;
   - no account and **no** usable approval → discard the hash and admit an
     ordinary access request (`admit_access_request`, `note=None`, same
     `max_pending` and enable switch as `POST /auth/access-requests`), so the
     administrator sees it in Admin → Access requests as today;
   - an account already exists → discard the hash, do nothing.
   The task writes `auth.signup.request` (reason recorded server-side only)
   and `auth.signup.mail` with the request id.
6. Return 202.

### 3. `POST /api/v1/auth/signup/confirm` (public)

Body `{token, password}` (the password chosen at sign-up, asked again).

- resolve the pending row by `hash_token(token)`; it must be unconsumed and
  unexpired (a dead or unknown link is refused **without** any Argon2 work and
  without touching the per-link failure limiter: the token is 256-bit random,
  so there is no timing oracle to hide, junk tokens must not hold the Argon2
  permits, and they must not fill the limiter's key cache and push out a real
  link's failure count — round 3);
- only for a live link: reserve the per-link failure limiter (5 wrong
  passwords, keyed by the token hash), then verify the password against the
  row's hash **outside** the write transaction (Argon2 must not hold the
  SQLite writer); a wrong password records a failure and is refused without
  consuming the link;
- then, in one `transaction()`, re-read the row (a link used meanwhile still
  fails) and check again that it is live; the address must still be within
  `allowed_email_domains`; **the same approval** (`invite_id` on the row) must still be live
  — a revoked-then-reissued approval invalidates older links — and no account
  may exist for the address;
- create the user (`role` from the approval, i.e. member; `password_hash` from
  the row; `email_verified=True`), `redeem_invite(approval, flow_started_at=None)`,
  mark the row consumed together with the address's other live rows;
- issue a session exactly as `accept_invite` does (`_establish_session`,
  member → `active`), seed the example project as new accounts do.

Any failure → one 404-shaped problem `signup_link_invalid`: "The password
doesn't match the one you chose, or this link has expired or was already used.
If you already confirmed, sign in with your email and password. Otherwise,
create your account again." (one fixed string for every cause, so it never
says which one failed; wording widened when the password step was added) (covers a mail scanner,
double click or Google sign-in having got there first). Audit
`auth.signup.confirm` with `target_id` = invite id.

If an account already exists for the address at confirm time (the colleague
used Google meanwhile), the link fails with the same problem; the colleague
signs in normally.

### 4. Mail (`auth/mail.py`)

**Sending from a background task** is a deliberate exception to `mail.py`'s
in-request rule, needed so the response time does not depend on approval. The
background task carries the request id and writes the audit record
`auth.signup.mail` (outcome sent / relay_failed, target = invite id) itself; a
failed send is therefore visible to the administrator in the audit log, and the
colleague simply creates the account again. Delivery state is not written to
the invitation row (that row tracks the administrator's link). The SMTP
transport is reused; the `Invitation`-shaped API gets a sibling message type
rather than overloading invitation delivery.

A second message kind next to the invitation (wording in §4a), URL `/signup/confirm#token=<raw>` (token in the
fragment like invitations, never logged). Same SMTP delivery, same retry-once,
same "token never enters a log" rules. `GET /api/v1/auth/providers` gains
`signup: bool` (true when mail mode is `smtp`), so the page shows **Create
account** only when it can work.

### 4a. Confirmation email and welcome copy (owner: professional, modelled on widespread apps)

Modelled on the verification emails of GitHub, Slack and Notion: one heading,
one sentence, one button, a fallback link, expiry, an "ignore it" line, and a
footer saying why it arrived. Sent as **multipart**: a plain-text part (always)
and a simple HTML part with a button. The HTML part has **no images and no
remote resources** (inline styles only), so it keeps `mail.py`'s rule that
nothing in a mail can report an open; this is a deliberate change from the
plain-text-only invitations, which stay as they are.

- Subject: `Confirm your email address for GHSCI`
- Heading: `Confirm your email address`
- Body: `Thanks for creating a GHSCI account. To finish setting it up, confirm
  that {email} is your email address.`
- Button: `Confirm email address` (→ `/signup/confirm#token=…`)
- `This link expires in 24 hours and can be used once.`
- `Button not working? Copy this link into your browser:` + URL
- `If you didn't create a GHSCI account, you can ignore this email. No account
  will be created.`
- Footer: `GHSCI · Global Healthy and Sustainable City Indicators · {host}` /
  `You received this email because {email} was used to create an account.`
- Plain-text part: the same sentences in the same order, URL on its own line.

Welcome after **Confirm my account**: a toast titled `Welcome to GHSCI`, with
the description `Your account is ready. You're signed in as {email}.`

### Owner decision 2026-12-18: password asked again on confirm

The final review found pre-account hijacking: anyone who knows an approved
address could submit Create account with a password of their choosing, and the
colleague — expecting a confirmation mail — would confirm an account whose
password the attacker knows. The owner chose to close it: the confirmation page
asks "Enter the password you chose" next to **Confirm my account**; the confirm
endpoint takes `{token, password}` and verifies it against the pending row's
hash (`passwords.verify`); a mismatch is the same `signup_link_invalid`
(no separate "wrong password" answer) and does **not** consume the link, so the
colleague can retry. Wrong-password attempts are rate-limited per token.

### 5. Pages (SvelteKit)

- `/login`: two tabs, **Sign in** and **Create account** (email, password with
  "At least 15 characters.", Create account button, and the line "Invited?
  You'll get an email to confirm. Not invited yet? An administrator will review
  your request."). After submit: the **Check your email** panel, whose text
  covers both cases. Weak password → inline error.
- When sign-up is unavailable (`signup=false`, mail not configured), the second
  tab is today's **Request access** form instead, unchanged — so strangers can
  still ask when mail is off. The page never shows both.
- `/signup/confirm`: reads the fragment token and shows **one button,
  "Confirm my account"** — it never POSTs on load (owner decision: mail link
  scanners, e.g. Microsoft Safe Links, open links and run scripts, and must not
  use up the token). Pressing the button POSTs the token; on success go to `/`
  with the welcome toast (§4a); on failure show the
  `signup_link_invalid` message with links to Sign in and Create account.
- Admin → Invitations colleague message becomes "Sign in at {origin} with the
  email address this message was sent to — with Google, or by creating an
  account with that address." (exact copy left to the builder, same meaning).

### 6. Docs

`21_MULTI_USER.md` §4.5 (the changed stance above, the bounds, the owner's
decision), §9.4 route list, §12 runbook ("mail must be configured for Create
account"); `docs/errors.md` row for `signup_link_invalid`; CHANGELOG.

## Decisions marked as mine

- Link lifetime **24 hours**; live links are never evicted, and one confirm
  cancels the rest.
- Mail limits: 3 confirmation emails per hour per (address, client IP) and 20
  per hour per address over every client; `/signup` itself spends its own
  per-IP bucket (20 an hour) and the access-request global budget.
- **Residual risk, stated plainly.** Someone who knows an approved address
  can make that colleague receive up to 20 confirmation emails an hour. They
  can deny the colleague a mail only by sustaining 20 requests an hour from
  at least 7 client IPs (3 each), and even then every link already mailed
  keeps working. The colleague's escape hatch is Google/GitHub sign-in by
  verified email, or an invitation link from the administrator.
- Weak-password error is the only non-uniform response.
- The colleague message on the admin page mentions both ways in.

## Tests

- Unit: pending-signup repository (add never evicts; expiry; consume once
  and cancels the siblings).
- E2E signup: approved address → 202 + one mail captured with a token; unknown
  address → same 202, **no** mail, and one pending access request (no note);
  existing member, expired/revoked approval, admin/recovery invitation → same
  202 and **no** mail; access requests disabled → unknown address leaves no
  request; weak password → 400; mail mode manual → 404;
  honeypot → 202, no mail; rate limits per IP/address; a request from another
  IP neither kills the colleague's link nor spends the colleague's mail
  budget; links from many sources all stay live; the all-sources ceiling
  (21st request in the hour sends nothing); Argon2 saturation → 429; address
  outside `allowed_email_domains` → access request, no mail; every `/signup`
  spends exactly one unit of its per-IP bucket and the shared global one,
  approved or not, and none of the access-request per-IP bucket; the
  RateLimit fields on `/signup` and `/auth/access-requests` are identical for
  an approved and an unknown address; a weak password spends no quota; an
  NFD-composed password signs up, confirms and logs in.
- E2E confirm: valid token → user created as member with that password,
  invitation accepted, session cookie set, `/me` works, password login works
  afterwards; reused / expired / cancelled token → `signup_link_invalid`; an
  older link still confirms; a confirm cancels the sibling links; a dead
  token costs no Argon2 and leaves no per-link limiter entry; domain no longer allowed → refused;
  approval revoked between request and click → refused; account created via
  Google in between → refused, no duplicate.
- Timing: the request handler opens no repository and calls no mail
  transport; one background task (`_complete_signup`) does the lookup, the
  writes and the mail, for an approved, unknown and existing address alike,
  and its audit records keep the request id.
- Frontend: two tabs only; Create account when `signup=true`, Request access
  when `signup=false`, never both; Check-your-email panel; confirm page
  makes **no request on load**, POSTs only on the button, success and failure
  states.
