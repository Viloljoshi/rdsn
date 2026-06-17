-- Migration 008: platform users + role-based access control
-- Adds a `users` table so accounts can be created/removed at runtime via the
-- Access Control portal, instead of being hardcoded from env vars.
-- The auth service seeds the default admin/readonly accounts on startup and
-- authenticates against this table; the gateway manages users (admin only).
-- Safe to run on existing volumes; all statements are idempotent.

CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    username      TEXT        NOT NULL,
    org_id        TEXT        NOT NULL,
    password_hash TEXT        NOT NULL,
    role          TEXT        NOT NULL DEFAULT 'readonly'
                              CHECK (role IN ('admin', 'readonly')),
    is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Usernames are unique per organisation.
    CONSTRAINT users_org_username_key UNIQUE (org_id, username)
);

CREATE INDEX IF NOT EXISTS idx_users_org_id ON users (org_id);
