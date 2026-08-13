-- "May I have an account?" — the queue behind the public request form (§4.5).
--
-- Identity data, so it lives in the identity database: a row here is an email
-- address someone typed, and it must survive a factory reset for the same
-- reason accounts do. That also puts it in the same database as `auth_invite`,
-- which is what lets converting a request into an invite be ONE transaction
-- rather than a two-database dance with a crash window in the middle.
--
-- A NEW FILE rather than an edit to 0001. The identity series is already
-- applied on running deployments, so 0001 is immutable in a way the
-- disposable control-plane baselines are not — editing it would fail every
-- existing install's checksum check and strand its accounts.
--
-- Same conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits, INTEGER 0/1 booleans.

CREATE TABLE auth_access_request (
    id                TEXT NOT NULL PRIMARY KEY,
    -- Display form as entered; every lookup and uniqueness rule uses the
    -- normalized form, exactly as `auth_user` does.
    email             TEXT NOT NULL
        CHECK (length(email) <= 320),
    email_normalized  TEXT NOT NULL
        CHECK (length(email_normalized) <= 320),
    -- Optional free text: "I work with the X team". Bounded in BOTH characters
    -- and bytes — a 1000-character limit is a 4000-byte limit in the worst
    -- case, and this is an unauthenticated write, so the database states the
    -- ceiling rather than trusting the route to have checked.
    -- `length(CAST(x AS BLOB))` is SQLite's portable byte length.
    note              TEXT
        CHECK (note IS NULL
               OR (length(note) <= 1000 AND length(CAST(note AS BLOB)) <= 4000)),
    status            TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'invited', 'dismissed')),
    created_at        TEXT NOT NULL,
    -- The administrator who acted. SET NULL, not CASCADE: deleting an admin
    -- must not erase the queue they worked through.
    handled_by        TEXT REFERENCES auth_user(id) ON DELETE SET NULL,
    handled_at        TEXT,
    -- The invite this request became, so "what happened to my request" has an
    -- answer. SET NULL for the same reason as `handled_by` — a revoked or
    -- expired invite that is later purged must not take the request with it.
    invite_id         TEXT REFERENCES auth_invite(id) ON DELETE SET NULL
) STRICT;

-- One PENDING request per address. Handled rows drop out of the index, so a
-- person who was dismissed can ask again later, and a duplicate submission
-- while one is pending is absorbed rather than queued twice. Deliberately the
-- same shape as `ux_auth_invite_pending`.
CREATE UNIQUE INDEX ux_auth_access_request_pending
    ON auth_access_request (email_normalized)
    WHERE status = 'pending';

-- The admin queue's default view: pending first, oldest first.
CREATE INDEX ix_auth_access_request_status
    ON auth_access_request (status, created_at);

-- Retention sweeps handled rows by age.
CREATE INDEX ix_auth_access_request_handled_at
    ON auth_access_request (handled_at);
