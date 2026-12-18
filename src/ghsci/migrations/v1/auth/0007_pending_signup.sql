-- Pending self-service sign-ups (approved-emails create-account flow).
--
-- One row per emailed link awaiting its confirmation click: the Argon2id hash of
-- the password typed at request time, the hash of the emailed token, and the
-- approval (`invite_id`) it will redeem. Nothing here is a credential: the
-- password is hashed and the token is stored only as a hash.
--
-- A NEW TABLE in a new file (see 0004). `invite_id` is deliberately not a
-- foreign key: the confirm path checks the approval's state itself and answers
-- one uniform "link invalid" for every way it can be wrong.
--
-- Same conventions as 0001: STRICT, UTC ISO-8601 timestamps with six
-- fractional digits.

CREATE TABLE auth_pending_signup (
    id                TEXT NOT NULL PRIMARY KEY,
    email_normalized  TEXT NOT NULL,
    invite_id         TEXT NOT NULL,
    password_hash     TEXT NOT NULL,
    token_hash        TEXT NOT NULL UNIQUE,
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL,
    consumed_at       TEXT
) STRICT;

-- Several live links per address side by side, never evicted, so a request
-- from someone else does not kill the colleague's link (the mail limits bound
-- how many there are); confirming one consumes them all.
CREATE INDEX ix_auth_pending_signup_email
    ON auth_pending_signup (email_normalized);
