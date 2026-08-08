-- Identity tier, baseline. See docs/architecture/21_MULTI_USER.md §7 and
-- docs/adr/0004-multi-user-auth.md.
--
-- Own file (data/auth.sqlite), own migration series, own `_migration` ledger:
-- identity survives every data reset by construction (§5.2), so it must not
-- share a file — or a migration series — with anything a reset touches.
--
-- Conventions, frozen in storage/sqlite/_serde.py, identical to the control
-- plane:
--   * UUIDs are lowercase hex TEXT with dashes.
--   * Timestamps are UTC ISO-8601 TEXT with exactly six fractional digits, so
--     lexical order equals chronological order.
--   * Booleans are INTEGER 0/1 — STRICT tables have no boolean type.
--   * Secrets are never stored raw: session ids, invite tokens and recovery
--     codes land as SHA-256; ip/user-agent and browser-binding values as
--     HMAC-SHA256 under GHSCI_AUTH__SECRET_KEY; TOTP secrets as AEAD
--     ciphertext under the GHSCI_AUTH__TOTP_ENCRYPTION_KEYS ring (§4.9) —
--     the one value that must be recoverable, so the one that is encrypted
--     rather than hashed.
--
-- Every table is STRICT. No triggers — the migration splitter cannot parse a
-- CREATE TRIGGER body (storage/sqlite/migrations.py:16-17). Never edit this
-- file after it has been applied anywhere; the ledger checksum will refuse it.

CREATE TABLE auth_user (
    id                   TEXT    NOT NULL PRIMARY KEY,
    -- Display form as entered; every lookup and uniqueness rule uses the
    -- normalized form (EmailStr validation, then strip().lower() — §7).
    email                TEXT    NOT NULL,
    email_normalized     TEXT    NOT NULL,
    email_verified       INTEGER NOT NULL CHECK (email_verified IN (0, 1)),
    display_name         TEXT,
    -- Nullable: a Google/GitHub-only account has no password.
    password_hash        TEXT,
    role                 TEXT    NOT NULL DEFAULT 'member'
        CHECK (role IN ('admin', 'member')),
    status               TEXT    NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disabled')),
    created_at           TEXT    NOT NULL,
    password_changed_at  TEXT,
    last_login_at        TEXT
) STRICT;

CREATE UNIQUE INDEX ux_auth_user_email ON auth_user (email_normalized);

CREATE TABLE auth_invite (
    id                TEXT NOT NULL PRIMARY KEY,
    email_normalized  TEXT NOT NULL,
    -- Raw token shown exactly once at creation; only its SHA-256 lands here.
    token_hash        TEXT NOT NULL UNIQUE,
    role              TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    -- Onboarding vs password recovery (§4.5) — same machinery, distinct audit.
    purpose           TEXT NOT NULL DEFAULT 'invite'
        CHECK (purpose IN ('invite', 'account_recovery')),
    invited_by        TEXT REFERENCES auth_user(id) ON DELETE SET NULL,
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL,
    accepted_at       TEXT,
    -- What lets an expired-but-unaccepted invite be atomically replaced
    -- instead of blocking its address forever (§4.5).
    revoked_at        TEXT,
    accepted_user_id  TEXT REFERENCES auth_user(id) ON DELETE SET NULL
) STRICT;

-- One LIVE pending invite per address; accepted or revoked rows drop out of
-- the index, so revoke-and-replace is one transaction, not a constraint fight.
CREATE UNIQUE INDEX ux_auth_invite_pending
    ON auth_invite (email_normalized)
    WHERE accepted_at IS NULL AND revoked_at IS NULL;

CREATE INDEX ix_auth_invite_expires ON auth_invite (expires_at);

CREATE TABLE auth_session (
    -- SHA-256 of the 256-bit random value; the raw value exists only in the
    -- cookie (§4.2).
    id                   TEXT    NOT NULL PRIMARY KEY,
    user_id              TEXT    NOT NULL
        REFERENCES auth_user(id) ON DELETE CASCADE,
    -- pending_mfa: an administrator between primary auth and TOTP (§4.9);
    -- accepted only by the mfa_challenge / session_any route classes.
    state                TEXT    NOT NULL DEFAULT 'active'
        CHECK (state IN ('active', 'pending_mfa')),
    -- Compared against auth_meta's store-wide generation; the supported
    -- restore command bumps that, invalidating every earlier session (§12).
    generation           INTEGER NOT NULL,
    created_at           TEXT    NOT NULL,
    last_used_at         TEXT    NOT NULL,
    expires_at           TEXT    NOT NULL,
    absolute_expires_at  TEXT    NOT NULL,
    -- Backs the recent-MFA requirement on sensitive admin mutations (§4.9).
    mfa_verified_at      TEXT,
    -- HMAC-SHA256 under the server secret, NOT bare hashes: 2^32 IPv4
    -- addresses and a few thousand common user agents are exhaustible (§4.8).
    user_agent_hash      TEXT,
    ip_hash              TEXT,
    revoked_at           TEXT
) STRICT;

CREATE INDEX ix_auth_session_user ON auth_session (user_id);
CREATE INDEX ix_auth_session_expires ON auth_session (expires_at);

CREATE TABLE auth_oauth_account (
    -- Closed provider allowlist at schema level, not just config (§4.7).
    provider             TEXT NOT NULL CHECK (provider IN ('google', 'github')),
    provider_account_id  TEXT NOT NULL,
    user_id              TEXT NOT NULL
        REFERENCES auth_user(id) ON DELETE CASCADE,
    email_at_link        TEXT NOT NULL,
    linked_at            TEXT NOT NULL,
    PRIMARY KEY (provider, provider_account_id)
) STRICT;

CREATE INDEX ix_auth_oauth_account_user ON auth_oauth_account (user_id);

-- One row per OAuth flow — durable single-use per RFC 9700 (§4.6a). Consumed
-- atomically at the callback BEFORE the provider exchange; a replay finds
-- consumed_at set and dies regardless of whether the exchange succeeded.
CREATE TABLE auth_oauth_transaction (
    state_hash            TEXT NOT NULL PRIMARY KEY,
    provider              TEXT NOT NULL CHECK (provider IN ('google', 'github')),
    browser_binding_hmac  TEXT NOT NULL,
    pkce_verifier         TEXT NOT NULL,
    oidc_nonce            TEXT,
    invite_id             TEXT REFERENCES auth_invite(id) ON DELETE CASCADE,
    next_path             TEXT,
    created_at            TEXT NOT NULL,
    expires_at            TEXT NOT NULL,
    consumed_at           TEXT
) STRICT;

CREATE INDEX ix_auth_oauth_transaction_expires
    ON auth_oauth_transaction (expires_at);

CREATE TABLE auth_totp_credential (
    user_id              TEXT    NOT NULL PRIMARY KEY
        REFERENCES auth_user(id) ON DELETE CASCADE,
    -- AEAD ciphertext under the versioned key ring — recoverable for
    -- verification, unreadable without the key (§4.9).
    secret_ciphertext    BLOB    NOT NULL,
    key_version          TEXT    NOT NULL,
    confirmed_at         TEXT,
    -- Written transactionally on every accepted code: the same time step can
    -- never verify twice (§4.9 anti-replay).
    last_used_time_step  INTEGER,
    created_at           TEXT    NOT NULL
) STRICT;

CREATE TABLE auth_recovery_code (
    id          TEXT NOT NULL PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES auth_user(id) ON DELETE CASCADE,
    code_hash   TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    used_at     TEXT
) STRICT;

CREATE INDEX ix_auth_recovery_code_user ON auth_recovery_code (user_id);

-- The one-time probe → OAuth-start handoff (§4.5): the invite token itself
-- never appears in any URL the server sees; this row + an HttpOnly cookie
-- carry the association instead.
CREATE TABLE auth_invite_flow (
    id           TEXT NOT NULL PRIMARY KEY,
    invite_id    TEXT NOT NULL REFERENCES auth_invite(id) ON DELETE CASCADE,
    flow_hmac    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    consumed_at  TEXT
) STRICT;

CREATE INDEX ix_auth_invite_flow_expires ON auth_invite_flow (expires_at);

-- Two keys matter: 'activation' mirrors the filesystem sentinel (§4.0 —
-- diagnostics; the sentinel is authoritative) and 'session_generation' is the
-- store-wide value auth_session.generation is checked against (§12).
CREATE TABLE auth_meta (
    key         TEXT NOT NULL PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
