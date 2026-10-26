-- Personal access tokens (21_MULTI_USER.md §4.10).
--
-- A token is `ghsci_pat_<public_id>_<secret>`: the public id locates the row
-- (one indexed read), and the whole token is compared in constant time against
-- `secret_hmac`, an HMAC-SHA256 under GHSCI_AUTH__SECRET_KEY. The token itself
-- is shown once, at creation, and exists nowhere at rest — not even hashed
-- without a key, so a copy of this file alone verifies nothing.
--
-- A NEW TABLE in a new file: the series is applied on running deployments, so
-- nothing earlier is touched (see 0004).
--
-- No CHECK on `scopes`, deliberately, for 0005's reason: the vocabulary is
-- closed in Python (ghsci.auth.tokens.TOKEN_SCOPES), and a CHECK is the one
-- thing an applied migration can never widen. A scope the code does not know
-- grants nothing, because the API maps routes to scopes and not the reverse.
--
-- Same conventions as 0001: STRICT, lowercase-dashed UUID TEXT, UTC ISO-8601
-- timestamps with exactly six fractional digits.

CREATE TABLE auth_personal_access_token (
    -- UUIDv7, the resource id the API lists and revokes by.
    id            TEXT    NOT NULL PRIMARY KEY,
    -- The lookup half printed in the token. Not a secret: it appears in the
    -- list so a leaked token can be matched to its row.
    public_id     TEXT    NOT NULL,
    secret_hmac   TEXT    NOT NULL,
    -- CASCADE: deleting the account deletes its tokens with it. Disabling it
    -- revokes them (the admin route) and the resolve join refuses a disabled
    -- owner anyway.
    user_id       TEXT    NOT NULL REFERENCES auth_user(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    -- Canonical JSON array, sorted.
    scopes        TEXT    NOT NULL,
    -- auth_meta's generation when the token was made. The supported restore
    -- bumps it (§12), so a restored backup cannot resurrect a revoked token.
    generation    INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    -- Required: no token outlives auth.access_token_max_ttl_days.
    expires_at    TEXT    NOT NULL,
    -- Written at most every 15 minutes, by a conditional update.
    last_used_at  TEXT,
    revoked_at    TEXT
) STRICT;

CREATE UNIQUE INDEX ux_auth_pat_public_id ON auth_personal_access_token (public_id);
CREATE INDEX ix_auth_pat_user ON auth_personal_access_token (user_id);
CREATE INDEX ix_auth_pat_expires ON auth_personal_access_token (expires_at);
