-- Invitation delivery observability + token rotation (21_MULTI_USER.md §9).
--
-- A NEW FILE, and additive ALTERs rather than an edit to 0001. Both halves of
-- that are forced:
--
-- * 0001 is applied on every running deployment, so editing it raises
--   MigrationChecksumMismatch and the store refuses to open (storage/
--   _migrations.py). "Author a new numbered migration that performs the
--   additive change you intended" is that error's own instruction.
-- * A rebuild is not available either: rebaseline refuses any table holding
--   rows, and auth_invite holds them wherever this matters.
--
-- This is the first ALTER in the project. The structural check that forbade
-- them (tests/unit/storage/test_migration_runner.py) now permits exactly
-- `ALTER TABLE … ADD COLUMN` under v1/auth and nothing else — the rule it
-- encodes is about DISPOSABLE baselines restating a final shape, and the
-- identity series is the one set that outlives every reset and so can never
-- restate anything.
--
-- FIVE separate statements: SQLite has no multi-column ADD COLUMN
-- (`ALTER TABLE t ADD COLUMN a, ADD COLUMN b` is a syntax error). The runner
-- splits on statement boundaries and commits them with the ledger row as one
-- unit, so a partial application is not reachable.
--
-- Every column is STRICT-safe by ADD COLUMN's rules: a declared type, a
-- constant DEFAULT where NOT NULL, and no UNIQUE/PRIMARY KEY/REFERENCES.
-- Backfill is free — ADD COLUMN is O(1) and the defaults below are the honest
-- values for a row created before any of this existed.
--
-- No CHECK on delivery_state, deliberately. The vocabulary is closed in Python
-- (storage/interfaces/identity.py) where it can still change; a CHECK on an
-- applied migration is the one thing this series cannot widen later.

-- unknown | manual | sent | failed. `unknown` means no outcome was recorded —
-- either this row predates the migration, or the process died between the two
-- writes that bracket a delivery attempt.
ALTER TABLE auth_invite ADD COLUMN delivery_state TEXT NOT NULL DEFAULT 'unknown';

-- NULL means nothing has been attempted FOR THE CURRENT TOKEN: set before each
-- attempt, cleared by a rotation. This is the discriminator the admin console
-- reads, not a counter — see rotation_count.
ALTER TABLE auth_invite ADD COLUMN delivery_last_attempt_at TEXT;

-- A closed error code from auth/mail.py, never the mail server's own text: a
-- persisted field is the same "no secrets in the archive" problem as the audit
-- trail, with a longer retention.
ALTER TABLE auth_invite ADD COLUMN delivery_error TEXT;

-- When the token was last rotated. Redemption by invite_id (the OAuth path)
-- compares the flow's start against this, so a flow begun with a superseded
-- token cannot complete against the row.
ALTER TABLE auth_invite ADD COLUMN rotated_at TEXT;

-- How many times this invitation has been re-sent. Monotonic, so it doubles as
-- the compare-and-swap version that keeps two concurrent resends — and a slow
-- delivery overtaken by a newer one — from overwriting each other.
ALTER TABLE auth_invite ADD COLUMN rotation_count INTEGER NOT NULL DEFAULT 0;
